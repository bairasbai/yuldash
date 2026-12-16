"""A private invitation does not transfer ownership or control over a ride."""

from datetime import datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from .config import settings
from .errors import herr
from .flood import guard_burst
from .models import Booking, Ride, RideStatus, User
from .ride_reschedule import lock_sqlite_ride
from .ride_seats import LIVE
from .rideshare_codriver_eligibility import crew_has_unresolved_schedule, crew_members_allowed, driver_can_invite
from .rideshare_codriver_models import RideCodriverInvitation
from .rideshare_participation import SCHEDULE_UNCONFIRMED, SCHEDULE_UNCONFIRMED_CODE, lock_personal_commitments
from .rideshare_pilot_route import codriver_route_allowed
from .security import normalize_guardian_phone
from .services import find_user_by_phone
from .timeutil import utcnow
from .visibility import ride_started


_OPEN = ("pending", "declined", "accepted")


def invitation_not_found():
    return herr(404, "Приглашение недоступно.", "Саҡырыу мөмкин түгел.", code="codriver_invitation_unavailable")


def _feature_unavailable():
    return herr(404, "Второй водитель пока недоступен.", "Икенсе йөрөтөүсе әлегә мөмкин түгел.",
                code="codriver_unavailable")


def _lock_ride(session: Session, ride_id: int) -> Ride:
    lock_sqlite_ride(session, ride_id)
    ride = session.exec(select(Ride).where(Ride.id == ride_id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    if ride is None:
        raise invitation_not_found()
    return ride


def _mutable_roster(session: Session, ride: Ride, now: datetime) -> bool:
    if ride.status != RideStatus.active or ride.actual_departed_at is not None or ride.depart_at <= now:
        return False
    booking = select(Booking.id).where(Booking.ride_id == ride.id, Booking.status.in_(LIVE)).limit(1)
    return session.exec(booking).first() is None and not ride_started(session, ride)


def _require_mutable_roster(session: Session, ride: Ride, now: datetime) -> None:
    if not _mutable_roster(session, ride, now):
        raise herr(409, "Состав водителей уже нельзя изменить.", "Йөрөтөүселәр составын үҙгәртеп булмай.",
                   code="codriver_roster_locked")


def _slot(session: Session, ride_id: int) -> RideCodriverInvitation | None:
    return session.exec(select(RideCodriverInvitation).where(
        RideCodriverInvitation.ride_id == ride_id, RideCodriverInvitation.status.in_(_OPEN),
    ).execution_options(populate_existing=True)).first()


def _invitation(session: Session, invitation_id: str) -> RideCodriverInvitation | None:
    return session.get(RideCodriverInvitation, invitation_id, populate_existing=True)


def _reply_open(ride: Ride, invitation: RideCodriverInvitation, now: datetime) -> bool:
    return now < min(ride.depart_at, invitation.expires_at)


def owner_state(session: Session, ride: Ride) -> tuple[bool, RideCodriverInvitation | None]:
    now = utcnow()
    slot = _slot(session, ride.id)
    if slot is not None and slot.status != "accepted" and not _reply_open(ride, slot, now):
        slot = None
    return (slot is None and codriver_route_allowed(ride) and _mutable_roster(session, ride, now)
            and driver_can_invite(session, ride, now)), slot


def _pin_recipient(session: Session, candidate_id: int) -> int | None:
    if session.get_bind().dialect.name == "sqlite":
        return candidate_id
    try:
        with session.begin_nested():
            query = select(User.id).where(User.id == candidate_id).with_for_update(read=True, key_share=True, nowait=True)
            return session.exec(query).first()
    except OperationalError as error:
        sqlstate = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
        if sqlstate != "55P03":
            raise
        return None


def invite(session: Session, ride_id: int, owner_id: int, invitation_id: str, phone: str) -> None:
    ride = _lock_ride(session, ride_id)
    if ride.driver_id != owner_id:
        raise invitation_not_found()
    if _invitation(session, invitation_id) is not None:
        return
    if not codriver_route_allowed(ride):
        raise _feature_unavailable()
    now = utcnow()
    _require_mutable_roster(session, ride, now)
    lock_personal_commitments(session, owner_id)
    if not driver_can_invite(session, ride, now):
        raise _feature_unavailable()

    guard_burst(
        session, RideCodriverInvitation.id, RideCodriverInvitation.created_at,
        RideCodriverInvitation.ride_id.in_(select(Ride.id).where(Ride.driver_id == owner_id)),
        per_minute=settings.flood_create_per_minute,
        ru="Слишком много приглашений. Попробуй чуть позже.",
        ba="Саҡырыуҙар артыҡ күп. Һуңыраҡ ҡабатлап ҡара.",
    )
    slot = _slot(session, ride_id)
    if slot is not None:
        if slot.status == "accepted" or _reply_open(ride, slot, now):
            raise herr(409, "Сначала отзови предыдущее приглашение.", "Тәүҙә алдағы саҡырыуҙы кире ал.",
                       code="codriver_invitation_open")
        slot.status = "expired"
        session.flush()

    candidate = find_user_by_phone(session, phone, read_only=True) if normalize_guardian_phone(phone) else None
    recipient = None
    if (candidate is not None and crew_members_allowed(session, ride, candidate.id, now)
            and not crew_has_unresolved_schedule(session, ride, candidate.id, now)):
        recipient = _pin_recipient(session, candidate.id)
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    row = insert(RideCodriverInvitation).values(
        id=invitation_id, ride_id=ride_id, invitee_id=recipient, status="pending", created_at=now,
        expires_at=ride.depart_at,
    )
    session.execute(row.on_conflict_do_nothing(index_elements=["id"]))


def answer(session: Session, invitation_id: str, invitee_id: int, *, accept: bool,
           expected_terms_version: int | None) -> RideCodriverInvitation:
    invitation = _invitation(session, invitation_id)
    if invitation is None or invitation.invitee_id != invitee_id:
        raise invitation_not_found()
    ride = _lock_ride(session, invitation.ride_id)
    invitation = _invitation(session, invitation_id)
    if invitation is None or invitation.invitee_id != invitee_id:
        raise invitation_not_found()
    desired = "accepted" if accept else "declined"
    if invitation.status == desired:
        return invitation
    now = utcnow()
    if invitation.status != "pending" or not _reply_open(ride, invitation, now):
        raise invitation_not_found()
    if accept:
        _require_mutable_roster(session, ride, now)
        if not codriver_route_allowed(ride) or not crew_members_allowed(session, ride, invitee_id, now, lock=True):
            raise invitation_not_found()
        if expected_terms_version != ride.terms_version:
            raise herr(409, "Условия рейса изменились. Обнови приглашение и проверь их.",
                       "Рейс шарттары үҙгәрҙе. Саҡырыуҙы яңырт та шарттарҙы тикшер.",
                       code="ride_terms_changed")
        if crew_has_unresolved_schedule(session, ride, invitee_id, now):
            raise herr(*SCHEDULE_UNCONFIRMED, code=SCHEDULE_UNCONFIRMED_CODE)
        ride.terms_version += 1
    invitation.status = desired
    return invitation


def revoke(session: Session, ride_id: int, owner_id: int, invitation_id: str) -> None:
    ride = _lock_ride(session, ride_id)
    invitation = _invitation(session, invitation_id)
    if ride.driver_id != owner_id or invitation is None or invitation.ride_id != ride_id:
        raise invitation_not_found()
    if invitation.status == "accepted":
        _require_mutable_roster(session, ride, utcnow())
        ride.terms_version += 1
    if invitation.status in _OPEN:
        invitation.status = "revoked"


def pending_for_invitee(session: Session, item: RideCodriverInvitation, ride: Ride, now: datetime) -> bool:
    return (_reply_open(ride, item, now) and codriver_route_allowed(ride) and _mutable_roster(session, ride, now)
            and crew_members_allowed(session, ride, item.invitee_id, now))
