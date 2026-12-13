"""Check existing rideshare commitments before assigning another driver duty."""

from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from .errors import herr
from .models import Ride, RideStatus, User
from .rideshare_codriver_models import RideCodriverInvitation
from .rideshare_pilot_route import codriver_route_allowed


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


def lock_personal_commitments(session: Session, user_id: int) -> None:
    """Serialize commitments with co-driver acceptance under the same User lock."""
    try:
        if session.get_bind().dialect.name == "sqlite":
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


def require_available_for_another_ride(session: Session, user_id: int) -> None:
    """The caller holds the user lock until the new commitment is stored."""
    accepted = select(RideCodriverInvitation.id).join(Ride, Ride.id == RideCodriverInvitation.ride_id).where(
        RideCodriverInvitation.invitee_id == user_id,
        RideCodriverInvitation.status == "accepted",
        Ride.status == RideStatus.active,
    ).limit(1)
    if session.exec(accepted).first() is not None:
        # An active ride has no reliable end time from which to plan a transfer.
        raise herr(*SCHEDULE_UNCONFIRMED, code=SCHEDULE_UNCONFIRMED_CODE)
