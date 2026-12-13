"""Check existing rideshare commitments before assigning another driver duty."""

from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from .config import settings
from .errors import herr
from .models import Ride, RideStatus, User
from .rideshare_codriver_models import RideCodriverInvitation
from .rideshare_pilot_route import codriver_route_allowed
from .timeutil import utcnow


SCHEDULE_UNCONFIRMED_CODE = "codriver_schedule_unconfirmed"
SCHEDULE_UNCONFIRMED = (
    409,
    "Не получилось подтвердить, что ты успеешь на оба рейса.",
    "Ике сәфәргә лә өлгөрөүеңде раҫлап булманы.",
)
CODRIVER_BOOKING_UNAVAILABLE = (403, "Бронь недоступна.", "Бронь мөмкин түгел.")
CODRIVER_CONFIRMATION_REQUIRED = (
    409,
    "Проверь, кто будет за рулём, и подтверди бронь снова.",
    "Кем йөрөтәсәген тикшер ҙә бронде ҡабат раҫла.",
)


def accepted_codriver(session: Session, ride_id: int) -> RideCodriverInvitation | None:
    return session.exec(select(RideCodriverInvitation).where(
        RideCodriverInvitation.ride_id == ride_id,
        RideCodriverInvitation.status == "accepted",
    ).execution_options(populate_existing=True)).first()


def require_codriver_consent(session: Session, ride: Ride, passenger_id: int, version: int | None) -> None:
    codriver = accepted_codriver(session, ride.id)
    if codriver is None and version is None:
        return
    if codriver is not None and (
        codriver.invitee_id is None or codriver.invitee_id == passenger_id or not codriver_route_allowed(ride)
    ):
        raise herr(*CODRIVER_BOOKING_UNAVAILABLE, code="codriver_booking_unavailable")
    if codriver is None or version != ride.terms_version:
        raise herr(*CODRIVER_CONFIRMATION_REQUIRED, code="codriver_confirmation_required")
    _require_crew_clearance(session, ride, codriver, passenger_id)


def require_existing_codriver_clearance(session: Session, ride: Ride, passenger_id: int) -> None:
    codriver = accepted_codriver(session, ride.id)
    if codriver is not None:
        _require_crew_clearance(session, ride, codriver, passenger_id)


def _require_crew_clearance(session: Session, ride: Ride, codriver: RideCodriverInvitation, passenger_id: int) -> None:
    from .rideshare_codriver_eligibility import crew_members_allowed

    if codriver.invitee_id is None or not crew_members_allowed(
        session, ride, codriver.invitee_id, utcnow(), lock=True, passenger_id=passenger_id,
    ):
        raise herr(*CODRIVER_BOOKING_UNAVAILABLE, code="codriver_booking_unavailable")


def require_codriver_schedule_unchanged(session: Session, ride_id: int) -> None:
    if accepted_codriver(session, ride_id) is not None:
        raise herr(409, "У рейса есть второй водитель. Его расписание менять нельзя.",
                   "Рейстың икенсе йөрөтөүсеһе бар. Уның расписаниеһын үҙгәртеп булмай.",
                   code="codriver_schedule_locked")


def lock_personal_commitments(session: Session, user_id: int) -> None:
    """Serialize commitments with co-driver acceptance under the same User lock."""
    try:
        if session.get_bind().dialect.name == "sqlite":
            # With invitations closed no new commitment can appear on this SQLite stand.
            # Callers still read existing obligations, without taking the writer lock before the seat CAS.
            if not settings.rideshare_codriver_enabled:
                return
            from .rideshare_disruption import lock_driver

            lock_driver(session, user_id)
            return
        with session.begin_nested():
            query = select(User.id).where(User.id == user_id).with_for_update(nowait=True)
            if session.exec(query).first() is None:
                raise herr(404, "Профиль недоступен.", "Профиль мөмкин түгел.")
    except OperationalError as error:
        state = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
        sqlite_error = getattr(error.orig, "sqlite_errorname", None) or ""
        if state != "55P03" and not sqlite_error.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
            raise
        raise herr(503, "Не получилось проверить поездки. Попробуй ещё раз.",
                   "Сәфәрҙәрҙе тикшереп булманы. Тағы бер тапҡыр һынап ҡара.",
                   code="codriver_schedule_retry") from error


def active_codriver_commitments():
    return select(RideCodriverInvitation).join(Ride, Ride.id == RideCodriverInvitation.ride_id).where(
        RideCodriverInvitation.status == "accepted",
        Ride.status == RideStatus.active,
    )


def require_available_for_another_ride(session: Session, user_id: int) -> None:
    """Check existing obligations under the user lock when new invitations can be accepted."""
    query = active_codriver_commitments().where(RideCodriverInvitation.invitee_id == user_id)
    if session.exec(query.limit(1)).first() is not None:
        # An active ride has no reliable end time from which to plan a transfer.
        raise herr(*SCHEDULE_UNCONFIRMED, code=SCHEDULE_UNCONFIRMED_CODE)
