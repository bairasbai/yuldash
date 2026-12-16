"""Подписка на маршрут «карауль поездку» (F13) — retention-двигатель.

Пользователь подписывается на маршрут (Сибай→Уфа) и получает push + запись в ленте:
- watch_kind="rides" (дефолт, F13) — когда ВОДИТЕЛЬ публикует подходящую поездку
  (матчинг в rides.create_ride → services.notify_route_watchers);
- watch_kind="requests" (G3) — когда ПАССАЖИР создаёт заявку по этому направлению
  (матчинг в requests.create_request → services.notify_request_watchers). Это водительская
  сторона попуток: «есть пассажир на твоём маршруте», бесплатно (ценность, не платная услуга);
- "both" — и то, и то. Новая подписка на поездки по умолчанию разовая.
  Для прежних подписок действует анти-спам 1/сутки. Общий срок — 14 дней.
"""
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlmodel import Session, delete, select

from ..config import settings
from ..db import get_session
from ..errors import herr
from ..features import guard_rideshare
from ..models import DeviceToken, RouteWatch, User, WebPushSubscription
from ..route_watch_models import RouteWatchNotice, RouteWatchOneShot
from ..security import current_user
from ..stop_search import stop_searchable
from ..timeutil import client_dt_to_utc, local_date, local_day_bounds_utc, utcnow

router = APIRouter(tags=["route-watch"])

WATCH_TTL_DAYS = 14              # подписка живёт 14 дней, затем протухает (не матчится, прячется)
MAX_WATCHES_PER_USER = 20       # разумный потолок на пользователя (анти-мусор)


class RouteWatchIn(BaseModel):
    from_city: str = Field(..., max_length=120)
    to_city: str = Field(..., max_length=120)
    watch_date: Optional[datetime] = None                      # опц.: интересует конкретный день
    direction: str = Field("forward", pattern="^(forward|both)$")   # forward | both (туда-обратно)
    # G3 — что караулим: rides (жду поездки — дефолт) / requests (я водитель, жду заявки по
    # направлению) / both. Дефолт rides сохраняет прежнее поведение старого клиента.
    watch_kind: str = Field("rides", pattern="^(rides|requests|both)$")
    notify_once: bool | None = None


class RegisteredPushChannels(BaseModel):
    app: bool
    web: bool


class RouteWatchOut(BaseModel):
    id: int
    from_city: str
    to_city: str
    watch_date: Optional[datetime] = None
    direction: str
    watch_kind: str
    created_at: datetime
    expires_at: datetime
    last_notified_at: Optional[datetime]
    notify_once: bool
    registered_push_channels: RegisteredPushChannels
    quiet_from: int
    quiet_to: int


def _registered_channels(session: Session, user_id: int) -> RegisteredPushChannels:
    app = session.exec(select(DeviceToken.id).where(DeviceToken.user_id == user_id).limit(1)).first()
    web = session.exec(
        select(WebPushSubscription.id).where(WebPushSubscription.user_id == user_id).limit(1)
    ).first()
    return RegisteredPushChannels(app=app is not None, web=web is not None)


def _watch_output(watch: RouteWatch, channels: RegisteredPushChannels, notify_once: bool) -> RouteWatchOut:
    return RouteWatchOut(
        **watch.model_dump(exclude={"user_id"}),
        registered_push_channels=channels,
        notify_once=notify_once,
        quiet_from=settings.quiet_hours_from,
        quiet_to=settings.quiet_hours_to,
    )


def _lock_subscriptions(session: Session, user_id: int) -> None:
    if session.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. A write statement acquires its writer lock before the list read.
        session.execute(update(RouteWatch).where(RouteWatch.id == -1).values(direction=RouteWatch.direction))
    else:
        session.exec(select(User.id).where(User.id == user_id).with_for_update()).one()


@router.post("/route-watch", response_model=RouteWatchOut)
def create_route_watch(
    body: RouteWatchIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Создать подписку или вернуть активную подписку на те же места, направление, вид и день."""
    if not settings.parcels_enabled:
        guard_rideshare()
    frm, to = body.from_city.strip(), body.to_city.strip()
    if any(not stop_searchable(place) or sum(ch.isalpha() for ch in place) < 2 for place in (frm, to)):
        raise herr(400, "Укажи название населённого пункта", "Ауыл йәки ҡала исемен яҙ",
                   code="watch_place_invalid")
    user_id = user.id
    date_utc = client_dt_to_utc(body.watch_date)
    day = local_date(date_utc)
    if body.notify_once is not None and body.watch_kind != "rides":
        raise herr(400, "Выбор режима доступен для уведомлений о поездках",
                   "Режимды сәфәрҙәр тураһындағы хәбәрҙәр өсөн һайлап була", code="watch_mode_invalid")
    if body.notify_once is False and day is None:
        raise herr(400, "Выбери дату для повторных уведомлений",
                   "Ҡабат хәбәрҙәр өсөн көндө һайла", code="watch_repeat_date_required")
    notify_once = body.watch_kind == "rides" and body.notify_once is not False
    _lock_subscriptions(session, user_id)
    now = utcnow()
    expires = now + timedelta(days=WATCH_TTL_DAYS)

    existing = session.exec(
        select(RouteWatch).where(RouteWatch.user_id == user_id, RouteWatch.expires_at > now)
        .order_by(RouteWatch.id)
    ).all()
    for w in existing:
        if (w.from_city.strip().casefold() == frm.casefold()
                and w.to_city.strip().casefold() == to.casefold()
                and w.direction == body.direction
                and w.watch_kind == body.watch_kind
                and local_date(w.watch_date) == day):
            existing_once = session.get(RouteWatchOneShot, w.id) is not None
            if body.notify_once is not None and existing_once != notify_once:
                raise herr(409, "Удали подписку, чтобы выбрать другой режим",
                           "Башҡа режим һайлау өсөн яҙылыуҙы юй", code="watch_mode_conflict")
            output = _watch_output(w, _registered_channels(session, user_id), existing_once)
            session.rollback()
            return output

    if len(existing) >= MAX_WATCHES_PER_USER:
        raise herr(400, "Слишком много подписок — удали ненужные", "Яҙылыуҙар артыҡ күп — кәрәкмәгәнен бетер")

    if body.notify_once is False:
        start, end = local_day_bounds_utc(day)
        if end <= now or start >= expires:
            raise herr(400, "Выбери дату в пределах ближайших 14 дней",
                       "Алдағы 14 көн эсендә көн һайла", code="watch_repeat_date_outside_window")
        expires = min(expires, end)

    watch = RouteWatch(
        user_id=user_id,
        from_city=frm,
        to_city=to,
        watch_date=date_utc,
        direction=body.direction,
        watch_kind=body.watch_kind,
        created_at=now,
        expires_at=expires,
    )
    session.add(watch)
    session.flush()
    if notify_once:
        session.add(RouteWatchOneShot(watch_id=watch.id))
    output = _watch_output(watch, _registered_channels(session, user_id), notify_once)
    session.commit()
    return output


@router.get("/route-watch", response_model=List[RouteWatchOut])
def my_route_watches(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Мои активные подписки (непротухшие), свежие — первыми."""
    now = utcnow()
    watches = session.exec(
        select(RouteWatch)
        .where(RouteWatch.user_id == user.id, RouteWatch.expires_at > now)
        .order_by(RouteWatch.created_at.desc())
    ).all()
    if not watches:
        return []
    channels = _registered_channels(session, user.id)
    one_shot_ids = set(session.exec(select(RouteWatchOneShot.watch_id).where(
        RouteWatchOneShot.watch_id.in_([watch.id for watch in watches]),
    )))
    return [_watch_output(watch, channels, watch.id in one_shot_ids) for watch in watches]


@router.delete("/route-watch/{watch_id}")
def delete_route_watch(
    watch_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Удалить свою подписку. Чужую — 404 (не раскрываем существование)."""
    watch = session.get(RouteWatch, watch_id)
    if not watch or watch.user_id != user.id:
        raise herr(404, "Подписка не найдена", "Яҙылыу табылманы")
    if session.get_bind().dialect.name == "sqlite":
        # The local server can run with foreign keys disabled and reuse watch IDs.
        session.exec(delete(RouteWatchOneShot).where(RouteWatchOneShot.watch_id == watch_id))
        session.exec(delete(RouteWatchNotice).where(RouteWatchNotice.watch_id == watch_id))
    session.delete(watch)
    session.commit()
    return {"ok": True}
