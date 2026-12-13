"""Check existing rideshare commitments before assigning another driver duty."""

from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from .errors import herr
from .models import Ride, RideStatus, User
from .rideshare_codriver_models import RideCodriverInvitation


SCHEDULE_UNCONFIRMED_CODE = "codriver_schedule_unconfirmed"
SCHEDULE_UNCONFIRMED = (
    409,
    "Не получилось подтвердить, что ты успеешь на оба рейса.",
    "Ике сәфәргә лә өлгөрөүеңде раҫлап булманы.",
)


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
