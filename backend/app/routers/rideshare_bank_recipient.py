"""Manage the current driver's consent to use a payout recipient."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
from pathlib import Path as FilePath
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Response
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import delete
from sqlmodel import Session, select

from ..config import settings
from ..db import get_session
from ..errors import herr
from ..models import AuthSession, User, UserRole
from ..rideshare_bank_booking import BankCheckoutUnavailable, BankRuntime, BankSwitchRevision, bank_switches
from ..rideshare_bank_models import RideshareBankRecipient, RideshareBankRecipientSetup
from ..rideshare_bank_recipient import (
    BANK_RECIPIENT_RECEIPT_WINDOW, BankRecipientUnavailable, WidgetLogin, open_widget_token,
    read_widget_ticket, recipient_matches_scope, save_bank_recipient, seal_widget_token,
)
from ..security import bearer, current_user, is_placeholder_phone, lock_authenticated_user, lock_refresh_user
from ..timeutil import utcnow
from .rideshare_bank import receipt_bank_runtime

router = APIRouter(prefix="/driver/bank-recipient", tags=["rideshare-bank"])

_SETUP_DURATION = timedelta(minutes=10)
_VERSION_PATTERN = r"^[a-f0-9]{32}$"
SetupId = Annotated[str, Path(pattern=_VERSION_PATTERN)]
Runtime = Annotated[BankRuntime | None, Depends(receipt_bank_runtime)]
Database = Annotated[Session, Depends(get_session)]
Credentials = Annotated[HTTPAuthorizationCredentials, Depends(bearer)]


class RecipientState(BaseModel):
    state: Literal["disabled", "unconfigured", "configured", "requires_reconnect"]
    version: str | None
    updated_at: datetime | None
    can_revoke: bool


class ExpectedRecipient(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Annotated[str, Field(pattern=_VERSION_PATTERN)] | None


class RecipientSetup(BaseModel):
    setup_id: str
    expires_at: datetime
    mode: Literal["synthetic"] = "synthetic"
    version: str | None


class WidgetSetup(RecipientSetup):
    ticket: str


class WidgetCapture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: Annotated[SecretStr, Field(min_length=1, max_length=2048)]
    token: Annotated[SecretStr, Field(min_length=1, max_length=2048)]


class WidgetConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: Annotated[bool, Field(strict=True)]


class RecipientConsent(WidgetConsent):
    token: Annotated[SecretStr, Field(min_length=1, max_length=2048)]


class RecipientConfirmation(BaseModel):
    version: str
    confirmed_at: datetime


class RecipientReceipt(BaseModel):
    confirmation: RecipientConfirmation | None


class WidgetReceipt(RecipientReceipt):
    capture_ready: bool


def _driver_only(user: User) -> None:
    if user.role != UserRole.driver:
        raise herr(403, "Настройка доступна водителю.", "Көйләү водителгә асыҡ.", code="bank_recipient_driver_required")


def _locked_driver_login(credentials: Credentials, session: Database) -> tuple[User, str]:
    driver, active_session = lock_authenticated_user(credentials, session)
    _driver_only(driver)
    if not active_session:
        raise herr(401, "Войди заново, чтобы продолжить.", "Дауам итер өсөн яңынан ин.",
                   code="bank_recipient_session_required")
    return driver, active_session


def _login_fingerprint(sid: str) -> str:
    return sha256(sid.encode()).hexdigest()


def _authenticated_driver(credentials: Credentials, session: Database) -> tuple[User, str]:
    driver, sid = _locked_driver_login(credentials, session)
    return driver, _login_fingerprint(sid)


def _setup_switches(session: Session, runtime: BankRuntime | None, driver: User, *,
                    lock: bool = False) -> BankSwitchRevision | None:
    if runtime is None or not driver.verified:
        return None
    try:
        runtime.require_writes()
        return bank_switches(session, lock=lock)
    except BankCheckoutUnavailable:
        return None


def _unavailable():
    return herr(409, "Подключение выплаты недоступно.", "Түләүҙе тоташтырып булмай.", code="bank_recipient_disabled")


def _stale():
    return herr(409, "Обнови реквизит и начни подключение заново.",
                "Реквизитты яңырт һәм яңынан тоташтыр.", code="bank_recipient_changed")


def _recipient_state(session: Session, driver: User, runtime: BankRuntime | None) -> RecipientState:
    record = session.get(RideshareBankRecipient, driver.id, populate_existing=True)
    has_recipient = record is not None and record.token_ciphertext is not None
    if _setup_switches(session, runtime, driver) is None:
        state = "disabled"
    elif not has_recipient:
        state = "unconfigured"
    elif recipient_matches_scope(runtime.cipher, runtime.recipient_scope, record):
        state = "configured"
    else:
        state = "requires_reconnect"
    return RecipientState(
        state=state, version=record.version if record else None, can_revoke=has_recipient,
        updated_at=record.updated_at.replace(tzinfo=timezone.utc) if record else None,
    )


_WIDGET_ROOT = FilePath(__file__).resolve().parent.parent
_WIDGET_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


def _widget_file(runtime: BankRuntime | None, name: str, media_type: str) -> FileResponse:
    if runtime is None or not runtime.test_mode or settings.is_prod:
        raise _not_found()
    return FileResponse(_WIDGET_ROOT / name, headers=_WIDGET_HEADERS, media_type=media_type)


@router.get("/widget-page", include_in_schema=False)
def recipient_widget_page(runtime: Runtime):
    return _widget_file(runtime, "rideshare_recipient_widget.html", "text/html")


@router.get("/widget-assets/{asset}", include_in_schema=False)
def recipient_widget_asset(asset: Literal["page.js", "page.css"], runtime: Runtime):
    if asset == "page.js":
        return _widget_file(runtime, "rideshare_recipient_widget.js", "text/javascript")
    return _widget_file(runtime, "rideshare_recipient_widget.css", "text/css")


@router.get("", response_model=RecipientState)
def bank_recipient_state(response: Response, session: Database, runtime: Runtime,
                         driver: User = Depends(current_user)) -> RecipientState:
    _driver_only(driver)
    response.headers["Cache-Control"] = "no-store"
    return _recipient_state(session, driver, runtime)


def _begin_setup(session: Session, driver: User, fingerprint: str, version: str | None,
                 runtime: BankRuntime | None, *, via_widget: bool = False) -> RideshareBankRecipientSetup:
    switches = _setup_switches(session, runtime, driver, lock=True)
    if runtime is None or switches is None:
        raise _unavailable()
    record = session.get(RideshareBankRecipient, driver.id, populate_existing=True)
    if version != (record.version if record else None):
        raise _stale()
    now = utcnow()
    session.exec(delete(RideshareBankRecipientSetup).where(
        RideshareBankRecipientSetup.user_id == driver.id,
        RideshareBankRecipientSetup.confirmed_at.is_(None),
        RideshareBankRecipientSetup.expires_at <= now,
    ))
    attempt = session.exec(select(RideshareBankRecipientSetup).where(
        RideshareBankRecipientSetup.user_id == driver.id,
        RideshareBankRecipientSetup.session_fingerprint == fingerprint,
        RideshareBankRecipientSetup.test_mode == runtime.test_mode,
        RideshareBankRecipientSetup.provider_account_id == runtime.provider_account_id,
        RideshareBankRecipientSetup.expected_version == version,
        RideshareBankRecipientSetup.via_widget == via_widget,
        RideshareBankRecipientSetup.paid_revision == switches.paid,
        RideshareBankRecipientSetup.card_revision == switches.card,
        RideshareBankRecipientSetup.confirmed_at.is_(None),
        RideshareBankRecipientSetup.expires_at > now,
    )).one_or_none()
    if attempt is None:
        attempt = RideshareBankRecipientSetup(
            user_id=driver.id, session_fingerprint=fingerprint, test_mode=runtime.test_mode,
            provider_account_id=runtime.provider_account_id, expected_version=version, via_widget=via_widget,
            paid_revision=switches.paid, card_revision=switches.card, expires_at=now + _SETUP_DURATION,
        )
        session.add(attempt)
    return attempt


def _setup_view(attempt: RideshareBankRecipientSetup) -> RecipientSetup:
    return RecipientSetup(setup_id=attempt.id, expires_at=attempt.expires_at.replace(tzinfo=timezone.utc),
                          version=attempt.expected_version)


@router.post("/setup", response_model=RecipientSetup)
def begin_recipient_setup(body: ExpectedRecipient, response: Response, session: Database,
                          runtime: Runtime, credentials: Credentials) -> RecipientSetup:
    driver, fingerprint = _authenticated_driver(credentials, session)
    result = _setup_view(_begin_setup(session, driver, fingerprint, body.version, runtime))
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/setup/widget", response_model=WidgetSetup)
def begin_widget_setup(body: ExpectedRecipient, response: Response, session: Database,
                       runtime: Runtime, credentials: Credentials) -> WidgetSetup:
    driver, sid = _locked_driver_login(credentials, session)
    if runtime is None:
        raise _unavailable()
    attempt = _begin_setup(session, driver, _login_fingerprint(sid), body.version, runtime, via_widget=True)
    ticket = WidgetLogin.current(driver, sid).issue_widget_ticket(runtime.cipher, attempt.id)
    result = WidgetSetup(**_setup_view(attempt).model_dump(), ticket=ticket)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


def _not_found():
    return herr(404, "Подключение выплаты не найдено.", "Түләүҙе тоташтырыу табылманы.",
                code="bank_recipient_setup_not_found")


def _owned_attempt(session: Session, driver: User, fingerprint: str, setup_id: str, *,
                   via_widget: bool = False) -> RideshareBankRecipientSetup:
    attempt = session.get(RideshareBankRecipientSetup, setup_id, populate_existing=True)
    if (attempt is None or attempt.user_id != driver.id or attempt.via_widget != via_widget or
            (attempt.test_mode and settings.is_prod) or not hmac.compare_digest(attempt.session_fingerprint, fingerprint)):
        raise _not_found()
    return attempt


def _receipt(attempt: RideshareBankRecipientSetup, now: datetime) -> RecipientConfirmation | None:
    if not attempt.confirmed_at or not attempt.result_version or now >= attempt.confirmed_at + BANK_RECIPIENT_RECEIPT_WINDOW:
        return None
    return RecipientConfirmation(version=attempt.result_version,
                                 confirmed_at=attempt.confirmed_at.replace(tzinfo=timezone.utc))


@router.get("/setup/{setup_id}", response_model=RecipientConfirmation | None)
def recipient_confirmation(setup_id: SetupId, response: Response, session: Database,
                           credentials: Credentials) -> RecipientConfirmation | None:
    driver, fingerprint = _authenticated_driver(credentials, session)
    attempt = _owned_attempt(session, driver, fingerprint, setup_id)
    response.headers["Cache-Control"] = "no-store"
    return _receipt(attempt, utcnow())


@router.get("/setup/{setup_id}/receipt", response_model=RecipientReceipt)
def recipient_setup_receipt(setup_id: SetupId, response: Response, session: Database,
                            credentials: Credentials) -> RecipientReceipt:
    return RecipientReceipt(confirmation=recipient_confirmation(setup_id, response, session, credentials))


@router.post("/setup/{setup_id}/confirm", response_model=RecipientConfirmation)
def confirm_recipient_setup(setup_id: SetupId, body: RecipientConsent, response: Response, session: Database,
                            runtime: Runtime, credentials: Credentials) -> RecipientConfirmation:
    driver, fingerprint = _authenticated_driver(credentials, session)
    attempt = _owned_attempt(session, driver, fingerprint, setup_id)
    token = body.token.get_secret_value()
    if not body.consent or not re.fullmatch(r"synthetic-[a-f0-9]{32}", token):
        raise herr(422, "Подтверди реквизит для выплат.", "Түләү реквизитын раҫла.", code="bank_recipient_consent_required")
    digest = hmac.new(settings.jwt_secret.encode(), f"rideshare-recipient:{setup_id}:{token}".encode(), sha256).hexdigest()
    now = utcnow()
    response.headers["Cache-Control"] = "no-store"
    if attempt.confirmed_at is not None:
        result = _receipt(attempt, now)
        if result is None or not hmac.compare_digest(attempt.command_digest or "", digest):
            raise _stale()
        return result
    switches = _setup_switches(session, runtime, driver, lock=True)
    if runtime is None or switches is None:
        raise _unavailable()
    if not _matches_setup(attempt, runtime, switches, utcnow()):
        raise _stale()
    return _save_recipient_confirmation(session, driver, attempt, runtime, token, digest)


def _matches_setup(attempt: RideshareBankRecipientSetup, runtime: BankRuntime, switches: BankSwitchRevision,
                   now: datetime) -> bool:
    return (attempt.expires_at > now and attempt.test_mode == runtime.test_mode
            and attempt.provider_account_id == runtime.provider_account_id
            and (attempt.paid_revision, attempt.card_revision) == (switches.paid, switches.card))


def _save_recipient_confirmation(session: Session, driver: User, attempt: RideshareBankRecipientSetup,
                                 runtime: BankRuntime, token: str, digest: str | None = None) -> RecipientConfirmation:
    try:
        saved = save_bank_recipient(session, driver.id, token, expected_version=attempt.expected_version,
                                    cipher=runtime.cipher, scope=runtime.recipient_scope)
    except BankRecipientUnavailable:
        raise _stale() from None
    now = utcnow()
    result = RecipientConfirmation(version=saved.version, confirmed_at=now.replace(tzinfo=timezone.utc))
    attempt.confirmed_at = now
    attempt.command_digest = digest
    attempt.result_version = result.version
    attempt.widget_token_ciphertext = None
    session.add(attempt)
    session.commit()
    return result


def _widget_scope_current(session: Session, driver: User, attempt: RideshareBankRecipientSetup,
                          runtime: BankRuntime | None, *, lock: bool = False) -> bool:
    switches = _setup_switches(session, runtime, driver, lock=lock)
    if runtime is None or switches is None or not _matches_setup(attempt, runtime, switches, utcnow()):
        return False
    record = session.get(RideshareBankRecipient, driver.id, populate_existing=True)
    return (record.version if record is not None else None) == attempt.expected_version


def _discard_widget(session: Session, attempt: RideshareBankRecipientSetup) -> None:
    session.delete(attempt)
    session.commit()


@router.post("/setup/{setup_id}/widget-capture", status_code=204)
def capture_widget_token(setup_id: SetupId, body: WidgetCapture, response: Response, session: Database,
                         runtime: Runtime) -> None:
    if runtime is None:
        raise _not_found()
    login = read_widget_ticket(runtime.cipher, setup_id, body.ticket.get_secret_value(), _SETUP_DURATION)
    if login is None:
        raise _not_found()
    driver = lock_refresh_user(session, login.user_id)
    if driver is None:
        raise _not_found()
    attempt = _owned_attempt(session, driver, _login_fingerprint(login.sid), setup_id, via_widget=True)
    if attempt.confirmed_at is not None:
        raise _not_found()
    active = session.get(AuthSession, login.sid, populate_existing=True)
    if (active is None or active.user_id != driver.id or active.revoked_at is not None or
            WidgetLogin.current(driver, login.sid) != login or driver.role != UserRole.driver or
            is_placeholder_phone(driver.phone)):
        _discard_widget(session, attempt)
        raise _not_found()
    current_scope = _widget_scope_current(session, driver, attempt, runtime, lock=True)
    if not current_scope or active.access_expires_at <= utcnow():
        _discard_widget(session, attempt)
        raise _stale()
    token = body.token.get_secret_value()
    if not re.fullmatch(r"synthetic-[a-f0-9]{32}", token):
        raise herr(422, "Реквизит не подтверждён.", "Реквизит раҫланмаған.", code="bank_recipient_widget_invalid")
    if attempt.widget_token_ciphertext is None:
        attempt.widget_token_ciphertext = seal_widget_token(runtime.cipher, attempt, token)
        session.add(attempt)
    else:
        try:
            existing = open_widget_token(runtime.cipher, attempt)
        except BankRecipientUnavailable:
            _discard_widget(session, attempt)
            raise _stale() from None
        if not hmac.compare_digest(existing, token):
            raise _stale()
    session.commit()
    response.headers["Cache-Control"] = "no-store"


@router.get("/setup/{setup_id}/widget", response_model=WidgetReceipt)
def widget_setup_status(setup_id: SetupId, response: Response, session: Database, runtime: Runtime,
                        credentials: Credentials) -> WidgetReceipt:
    driver, fingerprint = _authenticated_driver(credentials, session)
    attempt = _owned_attempt(session, driver, fingerprint, setup_id, via_widget=True)
    now = utcnow()
    confirmation = _receipt(attempt, now)
    capture_ready = (attempt.confirmed_at is None and attempt.widget_token_ciphertext is not None
                     and _widget_scope_current(session, driver, attempt, runtime))
    response.headers["Cache-Control"] = "no-store"
    return WidgetReceipt(confirmation=confirmation, capture_ready=capture_ready)


@router.post("/setup/{setup_id}/widget-confirm", response_model=RecipientConfirmation)
def confirm_widget_setup(setup_id: SetupId, body: WidgetConsent, response: Response, session: Database,
                         runtime: Runtime, credentials: Credentials) -> RecipientConfirmation:
    driver, fingerprint = _authenticated_driver(credentials, session)
    attempt = _owned_attempt(session, driver, fingerprint, setup_id, via_widget=True)
    if not body.consent:
        raise herr(422, "Подтверди реквизит для выплат.", "Түләү реквизитын раҫла.",
                   code="bank_recipient_consent_required")
    response.headers["Cache-Control"] = "no-store"
    if attempt.confirmed_at is not None:
        result = _receipt(attempt, utcnow())
        if result is None:
            raise _stale()
        return result
    if runtime is None or not _widget_scope_current(session, driver, attempt, runtime, lock=True):
        _discard_widget(session, attempt)
        raise _stale()
    if attempt.widget_token_ciphertext is None:
        raise herr(409, "Виджет ещё не передал реквизит.", "Виджет реквизитты әле тапшырманы.",
                   code="bank_recipient_widget_not_ready")
    try:
        token = open_widget_token(runtime.cipher, attempt)
    except BankRecipientUnavailable:
        _discard_widget(session, attempt)
        raise _stale() from None
    return _save_recipient_confirmation(session, driver, attempt, runtime, token)


@router.delete("/setup/{setup_id}/widget", status_code=204)
def cancel_widget_setup(setup_id: SetupId, response: Response, session: Database, credentials: Credentials) -> None:
    driver, fingerprint = _authenticated_driver(credentials, session)
    attempt = _owned_attempt(session, driver, fingerprint, setup_id, via_widget=True)
    if attempt.confirmed_at is not None:
        raise _stale()
    _discard_widget(session, attempt)
    response.headers["Cache-Control"] = "no-store"


@router.post("/revoke", response_model=RecipientState)
def revoke_recipient(body: ExpectedRecipient, response: Response, session: Database, runtime: Runtime,
                     credentials: Credentials) -> RecipientState:
    driver, _ = _authenticated_driver(credentials, session)
    try:
        save_bank_recipient(session, driver.id, None, expected_version=body.version)
    except BankRecipientUnavailable:
        raise _stale() from None
    result = _recipient_state(session, driver, runtime)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return result
