"""Operator access to the login settings and their change history."""

from datetime import timedelta, timezone

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, StrictBool, StrictInt
from sqlalchemy import func, or_
from sqlmodel import Session, select

from ..card_payments import BANK_PROJECT_UNACCEPTED, CARD_PAYMENTS_SWITCH, card_blockers, reject_card_enable
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..logs import admin_action
from ..models import AppSetting, AppSettingChange, OtpSendAttempt, User, UserRole
from ..owner_switches import (
    LOGIN_KEYS, OWNER_SWITCH_KEYS, PAID_PAUSED, PAID_SWITCH, SWITCH_KEYS,
    login_settings, paid_owner, require_complete_login_settings, stored_on, switch_state,
)
from ..rideshare_bank_runtime import configure_rideshare_test_checkout
from ..security import bearer, lock_authenticated_user, normalize_phone, require_telegram_admin
from ..timeutil import utcnow


router = APIRouter(tags=["admin-switches"])


class SwitchChangeIn(BaseModel):
    value: StrictBool
    confirm: StrictBool = False
    note: str | None = Field(default=None, max_length=300)
    expected_revision: StrictInt | None = Field(default=None, ge=0)


def _owner_revision(session: Session, key: str) -> int | None:
    if key not in OWNER_SWITCH_KEYS:
        return None
    return session.exec(select(func.max(AppSettingChange.id)).where(AppSettingChange.key == key)).one() or 0


def _switch_view(session: Session, row: AppSetting, *, paid_enabled: bool, editable: bool = True,
                 revision: int | None = None, card_test_configured: bool = False) -> dict:
    state = switch_state(row.key, row, paid_enabled=paid_enabled, card_test_configured=card_test_configured)
    author_name = session.exec(select(User.name).where(User.id == row.updated_by)).first() if row.updated_by else None
    history = (select(AppSettingChange, User.name).outerjoin(User, User.id == AppSettingChange.admin_id)
               .where(AppSettingChange.key == row.key))
    if revision is not None:
        history = history.where(AppSettingChange.id <= revision)
    changes = session.exec(history.order_by(AppSettingChange.created_at.desc(), AppSettingChange.id.desc())
                           .limit(50)).all()
    view = {
        "stored": state.stored,
        "effective": state.effective,
        "blockers": card_blockers() if state.blockers == (BANK_PROJECT_UNACCEPTED,) else list(state.blockers),
        "updated_at": row.updated_at.replace(tzinfo=timezone.utc) if row.updated_at else None,
        "updated_by_name": author_name,
        "history": [
            {
                "old_value": change.old_value, "new_value": change.new_value,
                "admin_name": name, "created_at": change.created_at.replace(tzinfo=timezone.utc),
                "note": change.note,
            }
            for change, name in changes
        ],
    }
    if row.key == CARD_PAYMENTS_SWITCH and card_test_configured:
        view["card_test_mode"] = True
    if not editable:
        view["editable"] = False
    if revision is not None:
        view["revision"] = revision
    if row.key == "login.sms":
        view["in_flight"] = session.exec(select(func.count()).select_from(OtpSendAttempt).where(
            OtpSendAttempt.state == "reserved",
            OtpSendAttempt.created_at > utcnow() - timedelta(seconds=settings.otp_ttl_sec),
        )).one()
    return view


def _accounts_losing_login(session: Session, telegram_effective: bool) -> int:
    # Administrator accounts already require Telegram. Only real SMS-login
    # accounts without an alternative can lose a method.
    query = select(func.count()).select_from(User).where(
        User.role != UserRole.admin, User.phone != "",
        ~User.phone.startswith("tg"), ~User.phone.startswith("released:"),
    )
    if telegram_effective:
        query = query.where(or_(User.telegram_id.is_(None), User.telegram_id == ""))
    if settings.review_phone and settings.review_code:
        query = query.where(User.phone != normalize_phone(settings.review_phone))
    return session.exec(query).one()


@router.get("/admin/switches")
def get_switches(admin: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    owner = paid_owner(admin)
    keys = SWITCH_KEYS if owner else LOGIN_KEYS
    revisions = {}
    if owner:
        revision = (select(func.max(AppSettingChange.id)).where(AppSettingChange.key == AppSetting.key)
                    .correlate(AppSetting).scalar_subquery())
        snapshot = session.exec(select(AppSetting, revision).where(AppSetting.key.in_(keys))).all()
        rows = {row.key: row for row, _ in snapshot}
        revisions = {row.key: value or 0 for row, value in snapshot if row.key in OWNER_SWITCH_KEYS}
    else:
        rows = login_settings(session)
    require_complete_login_settings(rows)
    paid_enabled = stored_on(rows, PAID_SWITCH)
    card_test_configured = owner and configure_rideshare_test_checkout(settings) is not None
    return {"switches": {
        key: _switch_view(session, rows[key], paid_enabled=paid_enabled, editable=owner or not _requires_owner(key),
                          revision=revisions.get(key), card_test_configured=card_test_configured)
        for key in keys if key in rows
    }}


def _requires_owner(key: str) -> bool:
    return key in OWNER_SWITCH_KEYS or (key == "login.sms" and settings.sms_provider != "mock")


def _check_disable_sms(session: Session, rows: dict[str, AppSetting], confirm: bool) -> None:
    alternatives = {
        key for key in LOGIN_KEYS if key != "login.sms"
        and switch_state(key, rows[key], paid_enabled=False).effective
    }
    if not alternatives:
        raise herr(409, "Оставь хотя бы один способ входа.", "Кәм тигәндә бер инеү ысулын ҡалдыр.",
                   code="switch_last_login_method")
    if not confirm:
        affected = _accounts_losing_login(session, "login.telegram" in alternatives)
        if affected:
            raise herr(409, "У части пользователей пропадёт доступ. Подтверди отключение SMS.",
                       "Ҡайһы бер ҡулланыусылар инә алмаясаҡ. SMS-ты һүндереүҙе раҫла.",
                       code="switch_needs_confirm", affected=affected)


@router.post("/admin/switches/{key}")
def set_switch(key: str, body: SwitchChangeIn, admin: User = Depends(require_telegram_admin),
               cred: HTTPAuthorizationCredentials = Depends(bearer), session: Session = Depends(get_session)):
    if key not in SWITCH_KEYS:
        raise herr(404, "Настройка не найдена.", "Көйләү табылманы.", code="switch_not_found")
    actor, _ = lock_authenticated_user(cred, session)
    require_telegram_admin(actor)
    if _requires_owner(key) and not paid_owner(actor):
        raise herr(403, "Эту настройку меняет владелец.", "Был көйләүҙе хужа үҙгәртә.",
                   code="switch_owner_required")
    card_test_configured = key == CARD_PAYMENTS_SWITCH and configure_rideshare_test_checkout(settings) is not None
    if key == CARD_PAYMENTS_SWITCH and body.value and not card_test_configured:
        raise reject_card_enable()
    rows = login_settings(session, lock="update")
    require_complete_login_settings(rows)
    row = rows.get(key)
    if row is None:
        raise herr(503, "Настройка пока недоступна.", "Көйләү әлегә эшләмәй.",
                   code="switch_storage_unavailable")
    paid_enabled = stored_on(rows, PAID_SWITCH)
    state = switch_state(key, row, paid_enabled=paid_enabled, card_test_configured=card_test_configured)
    revision = _owner_revision(session, key)
    if revision is not None and body.expected_revision is None:
        raise herr(422, "Обнови список настроек.", "Көйләүҙәр исемлеген яңырт.",
                   code="switch_revision_required")
    if key == "login.telegram" and not body.value:
        raise herr(409, "Telegram нужен для входа администратора.",
                   "Администратор инеү өсөн Telegram кәрәк.", code="switch_telegram_required")
    if body.value == row.value:
        return _switch_view(session, row, paid_enabled=paid_enabled, revision=revision,
                            card_test_configured=card_test_configured)
    if revision is not None and body.expected_revision != revision:
        raise herr(409, "Настройка уже изменилась. Проверяем текущее состояние.",
                   "Көйләү үҙгәргән. Әлеге торошто тикшерәбеҙ.", code="switch_revision_conflict")
    if body.value and state.blockers and state.blockers != (PAID_PAUSED,):
        raise herr(409, "Этот способ входа ещё не готов.", "Был инеү ысулы әле әҙер түгел.",
                   code="switch_blocked", blockers=list(state.blockers))
    sms_enabled = switch_state("login.sms", rows["login.sms"], paid_enabled=paid_enabled).effective
    pauses_sms = key == "login.sms" or (key == PAID_SWITCH and settings.sms_provider != "mock")
    if not body.value and sms_enabled and pauses_sms:
        _check_disable_sms(session, rows, body.confirm)
    old_value = row.value
    when = utcnow()
    row.value, row.updated_by, row.updated_at = body.value, actor.id, when
    session.add(AppSettingChange(
        key=key, old_value=old_value, new_value=body.value, admin_id=actor.id,
        created_at=when, note=body.note.strip() or None if body.note else None,
    ))
    session.flush()
    result = _switch_view(session, row, paid_enabled=stored_on(rows, PAID_SWITCH),
                          revision=_owner_revision(session, key), card_test_configured=card_test_configured)
    actor_id = actor.id
    session.commit()
    admin_action(actor_id, "switch.update", target=key, previous=old_value, value=body.value)
    return result
