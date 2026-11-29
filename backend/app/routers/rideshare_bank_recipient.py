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
from ..rideshare_bank_provider import BankOutcomeUnknown
from ..rideshare_bank_runtime import configure_rideshare_test_widget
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
def recipient_bank_runtime(runtime: Annotated[BankRuntime | None, Depends(receipt_bank_runtime)]) -> BankRuntime | None:
    if settings.rideshare_bank_test_widget_enabled and not settings.is_prod:
        return configure_rideshare_test_widget(settings)
    return runtime


Runtime = Annotated[BankRuntime | None, Depends(recipient_bank_runtime)]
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
    mode: Literal["synthetic", "yookassa_test"] = "synthetic"
    version: str | None


class WidgetSetup(RecipientSetup):
    ticket: str


class WidgetTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: Annotated[SecretStr, Field(min_length=1, max_length=2048)]


class WidgetCapture(WidgetTicket):
    token: Annotated[SecretStr, Field(min_length=1, max_length=2048)]


class WidgetOpen(BaseModel):
    shop_id: str | None = None
    capture_ticket: str | None = None
    capture_ready: bool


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


def _can_use_test_recipient(runtime: BankRuntime | None, record: RideshareBankRecipient | None) -> bool:
    return (runtime is None or runtime.test_widget is None or record is None
            or record.token_ciphertext is None or recipient_matches_scope(runtime.cipher, runtime.recipient_scope, record))


def _recipient_state(session: Session, driver: User, runtime: BankRuntime | None) -> RecipientState:
    record = session.get(RideshareBankRecipient, driver.id, populate_existing=True)
    if not _can_use_test_recipient(runtime, record):
        return RecipientState(state="disabled", version=None, can_revoke=False, updated_at=None)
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
        "frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


_SDK_FRAME_HEADERS = {
    **_WIDGET_HEADERS,
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self' https://yookassa.ru https://static.yoomoney.ru; "
        "style-src 'self'; frame-src https://yookassa.ru; connect-src https://yookassa.ru; "
        "frame-ancestors 'self'; base-uri 'none'; form-action https://yookassa.ru"
    ),
}


def _widget_file(runtime: BankRuntime | None, name: str, media_type: str, *, sdk_frame: bool = False) -> FileResponse:
    if (runtime is None or not runtime.test_mode or settings.is_prod
            or (sdk_frame and runtime.test_widget is None)):
        raise _not_found()
    headers = _SDK_FRAME_HEADERS if sdk_frame else _WIDGET_HEADERS
    return FileResponse(_WIDGET_ROOT / name, headers=headers, media_type=media_type)


@router.get("/widget-page", include_in_schema=False)
def recipient_widget_page(runtime: Runtime):
    return _widget_file(runtime, "rideshare_recipient_widget.html", "text/html")


@router.get("/widget-assets/{asset}", include_in_schema=False)
def recipient_widget_asset(asset: Literal["page.js", "page.css", "sdk-frame", "sdk-frame.js"], runtime: Runtime):
    if asset == "sdk-frame":
        return _widget_file(runtime, "rideshare_recipient_sdk_frame.html", "text/html", sdk_frame=True)
    if asset == "sdk-frame.js":
        return _widget_file(runtime, "rideshare_recipient_sdk_frame.js", "text/javascript", sdk_frame=True)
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
    if not _can_use_test_recipient(runtime, record) or version != (record.version if record else None):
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
    if runtime is not None and runtime.test_widget is not None:
        raise _unavailable()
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
    view = _setup_view(attempt)
    if runtime.test_widget is not None:
        view.mode = "yookassa_test"
    result = WidgetSetup(**view.model_dump(), ticket=ticket)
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
    if runtime is not None and runtime.test_widget is not None and attempt.confirmed_at is None:
        raise _unavailable()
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
    return (_can_use_test_recipient(runtime, record)
            and (record.version if record is not None else None) == attempt.expected_version)


def _discard_widget(session: Session, attempt: RideshareBankRecipientSetup) -> None:
    session.delete(attempt)
    session.commit()


def _active_widget_attempt(session: Session, runtime: BankRuntime, setup_id: str, ticket: str, *,
                           lock: bool) -> tuple[RideshareBankRecipientSetup, WidgetLogin]:
    login = read_widget_ticket(runtime.cipher, setup_id, ticket, _SETUP_DURATION,
                               verified_shop=lock and runtime.test_widget is not None)
    if login is None:
        raise _not_found()
    driver = (lock_refresh_user(session, login.user_id) if lock
              else session.get(User, login.user_id, populate_existing=True))
    if driver is None:
        raise _not_found()
    attempt = _owned_attempt(session, driver, _login_fingerprint(login.sid), setup_id, via_widget=True)
    if attempt.confirmed_at is not None:
        raise _not_found()
    active = session.get(AuthSession, login.sid, populate_existing=True)
    if (active is None or active.user_id != driver.id or active.revoked_at is not None or
            WidgetLogin.current(driver, login.sid) != login or driver.role != UserRole.driver or
            is_placeholder_phone(driver.phone)):
        if lock:
            _discard_widget(session, attempt)
        raise _not_found()
    current_scope = _widget_scope_current(session, driver, attempt, runtime, lock=lock)
    if not current_scope or active.access_expires_at <= utcnow():
        if lock:
            _discard_widget(session, attempt)
        raise _stale()
    return attempt, login


@router.post("/setup/{setup_id}/widget-open", response_model=WidgetOpen)
def open_test_widget(setup_id: SetupId, body: WidgetTicket, response: Response, session: Database,
                     runtime: Runtime) -> WidgetOpen:
    if runtime is None or runtime.test_widget is None or settings.is_prod:
        raise _not_found()
    attempt, _ = _active_widget_attempt(session, runtime, setup_id, body.ticket.get_secret_value(), lock=False)
    ready = attempt.widget_token_ciphertext is not None
    session.rollback()
    response.headers["Cache-Control"] = "no-store"
    if ready:
        return WidgetOpen(capture_ready=True)
    try:
        runtime.test_widget.verify_shop()
    except BankOutcomeUnknown:
        raise herr(503, "Не удалось подтвердить тестовый магазин.", "Һынау магазинын раҫлап булманы.",
                   code="bank_recipient_test_shop_unverified") from None
    attempt, login = _active_widget_attempt(session, runtime, setup_id, body.ticket.get_secret_value(), lock=False)
    if attempt.widget_token_ciphertext is not None:
        return WidgetOpen(capture_ready=True)
    ticket = login.issue_widget_ticket(runtime.cipher, setup_id, verified_shop=True)
    return WidgetOpen(shop_id=runtime.test_widget.shop_id, capture_ticket=ticket, capture_ready=False)


@router.post("/setup/{setup_id}/widget-capture", status_code=204)
def capture_widget_token(setup_id: SetupId, body: WidgetCapture, response: Response, session: Database,
                         runtime: Runtime) -> None:
    if runtime is None:
        raise _not_found()
    attempt, _ = _active_widget_attempt(session, runtime, setup_id, body.ticket.get_secret_value(), lock=True)
    token = body.token.get_secret_value()
    synthetic = re.fullmatch(r"synthetic-[a-f0-9]{32}", token) is not None
    if runtime.test_widget is None:
        valid = synthetic
    else:
        valid = not synthetic and re.fullmatch(r"[!-~]{1,2048}", token) and not token.isdecimal()
    if not valid:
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
    current = session.get(RideshareBankRecipient, driver.id, populate_existing=True)
    if not _can_use_test_recipient(runtime, current):
        raise _stale()
    try:
        save_bank_recipient(session, driver.id, None, expected_version=body.version)
    except BankRecipientUnavailable:
        raise _stale() from None
    result = _recipient_state(session, driver, runtime)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return result
