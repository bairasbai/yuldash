"""Driver-declared child restraint capacity and explicit booking commitments."""

from hashlib import sha256
import json

from sqlmodel import Session, select, update

from . import ride_seats
from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, DriverProfile, Ride, RideStatus
from .ride_booking_policy import uses_v52_policy
from .schemas import ChildRestraintCount


COMMITTED = (BookingStatus.confirmed, BookingStatus.onboard)


def driver_choice_enabled() -> bool:
    return (settings.rideshare_enabled and settings.rideshare_booking_policy_v52
            and settings.rideshare_child_restraint_booking_enabled
            and settings.rideshare_child_restraint_driver_enabled)


def vehicle_identity(profile: DriverProfile) -> tuple[str, str, str]:
    return ((profile.car_make or "").strip(), (profile.car_model or "").strip(), (profile.car_plate or "").strip())


def _vehicle_signature(profile: DriverProfile | None) -> str | None:
    if profile is None:
        return None
    identity = vehicle_identity(profile)
    if not all(identity):
        return None
    return sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()


def lock_vehicle_profile(session: Session, driver_id: int) -> DriverProfile | None:
    """Acquire the vehicle lock before taking the ride lock, including during stock edits."""
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(DriverProfile).where(DriverProfile.user_id == driver_id)
                        .values(seats=DriverProfile.seats).execution_options(synchronize_session=False))
    return session.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)
                        .with_for_update().execution_options(populate_existing=True)).first()


def require_vehicle_change_allowed(session: Session, driver_id: int) -> None:
    """A confirmed commitment to this vehicle survives switches and profile edits."""
    in_use = session.exec(select(Booking.id).join(Ride, Ride.id == Booking.ride_id).where(
        Ride.driver_id == driver_id, Ride.status == RideStatus.active,
        Booking.child_restraint_mode == "driver", Booking.status.in_(COMMITTED),
    ).limit(1)).first()
    if in_use is not None:
        raise herr(409, "Сначала разреши активные брони, для которых подтвердил кресло.",
                   "Башта балалар ултырғысын раҫлаған әүҙем брондарҙы хәл ит.",
                   code="child_restraint_vehicle_committed")


def _configured_stock(ride: Ride, profile: DriverProfile | None) -> ChildRestraintCount | None:
    signature = _vehicle_signature(profile)
    if signature is None or signature != ride.child_restraint_vehicle_signature:
        return None
    return ChildRestraintCount(seats=ride.child_restraint_stock_seats, boosters=ride.child_restraint_stock_boosters)


def public_stock(ride: Ride, profile: DriverProfile | None) -> ChildRestraintCount | None:
    if not (driver_choice_enabled() and uses_v52_policy(ride) and ride.status == RideStatus.active
            and ride.actual_departed_at is None and not ride.boarding_closed):
        return None
    return _configured_stock(ride, profile)


def request_count(booking: Booking) -> ChildRestraintCount:
    return ChildRestraintCount(
        seats=booking.child_restraint_request_seats, boosters=booking.child_restraint_request_boosters,
    )


def _committed_by_leg(session: Session, ride: Ride) -> list[tuple[int, int]]:
    count = ride_seats.legs_count(ride)
    seats_used = [0] * count
    boosters_used = [0] * count
    rows = session.exec(select(
        Booking.pickup_stop, Booking.dropoff_stop, Booking.child_restraint_request_seats,
        Booking.child_restraint_request_boosters,
    ).where(Booking.ride_id == ride.id, Booking.status.in_(COMMITTED), Booking.child_restraint_mode == "driver")).all()
    for pickup, dropoff, seats, boosters in rows:
        start, end = ride_seats.span(ride, pickup, dropoff)
        if start >= end:
            start, end = 0, count
        for index in range(start, end):
            seats_used[index] += seats
            boosters_used[index] += boosters
    return list(zip(seats_used, boosters_used, strict=True))


def _require_flag(ride: Ride) -> None:
    if not (driver_choice_enabled() and uses_v52_policy(ride)):
        raise herr(409, "Водитель пока не может подтвердить кресло для этой брони.",
                   "Йөрөтөүсе был бронь өсөн балалар ултырғысын әлегә раҫлай алмай.",
                   code="child_restraint_driver_confirmation_unavailable")


def _require_capacity(session: Session, ride: Ride, profile: DriverProfile | None,
                      request: ChildRestraintCount, span: tuple[int, int]) -> None:
    stock = _configured_stock(ride, profile)
    if stock is None:
        raise herr(409, "Водитель ещё не указал кресла для этой машины.",
                   "Йөрөтөүсе был машина өсөн ултырғыстарҙы әлегә күрһәтмәгән.",
                   code="child_restraint_stock_unavailable")
    start, end = span
    if start >= end or any(
        seats_used + request.seats > stock.seats or boosters_used + request.boosters > stock.boosters
        for seats_used, boosters_used in _committed_by_leg(session, ride)[start:end]
    ):
        raise herr(409, "Подходящих свободных кресел или бустеров на этом участке не хватает.",
                   "Был участка яраҡлы буш ултырғыс йәки бустер етмәй.",
                   code="child_restraint_capacity_taken")


def require_driver_request(session: Session, ride: Ride, request: ChildRestraintCount | None,
                           span: tuple[int, int], max_travelers: int) -> ChildRestraintCount:
    _require_flag(ride)
    if request is None or not 1 <= request.seats + request.boosters <= max_travelers:
        raise herr(422, "Укажи нужные кресла и бустеры по числу пассажиров.",
                   "Кәрәкле ултырғыстарҙы һәм бустерҙарҙы юлсылар һанына ҡарап күрһәт.",
                   code="child_restraint_request_count")
    # A request is pending. The acknowledgement locks and re-reads the vehicle again.
    profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == ride.driver_id)).first()
    _require_capacity(session, ride, profile, request, span)
    return request


def require_acknowledgement(session: Session, ride: Ride, booking: Booking, profile: DriverProfile | None) -> None:
    _require_flag(ride)
    request = request_count(booking)
    if request.seats + request.boosters <= 0:
        raise herr(409, "В брони не сохранён запрос на кресло или бустер.",
                   "Брондә ултырғыс йәки бустерға һорау һаҡланмаған.",
                   code="child_restraint_request_missing")
    _require_capacity(session, ride, profile, request, ride_seats.span(ride, booking.pickup_stop, booking.dropoff_stop))


def require_offer_stock(session: Session, ride: Ride, profile: DriverProfile | None,
                        request: ChildRestraintCount, span: tuple[int, int]) -> None:
    _require_flag(ride)
    _require_capacity(session, ride, profile, request, span)


def set_stock(session: Session, ride: Ride, profile: DriverProfile | None, stock: ChildRestraintCount,
              expected_version: int) -> None:
    _require_flag(ride)
    if ride.status != RideStatus.active or ride.actual_departed_at is not None:
        raise herr(409, "Кресла можно указать до выезда активного рейса.",
                   "Ултырғыстарҙы әүҙем рейс юлға сыҡҡанға тиклем күрһәтеп була.",
                   code="child_restraint_stock_closed")
    signature = _vehicle_signature(profile)
    if signature is None:
        raise herr(409, "Сначала укажи автомобиль в профиле.",
                   "Тәүҙә профилдә машинаңды күрһәт.", code="child_restraint_vehicle_required")
    # The same settings after a lost response are already applied.
    if stock == _configured_stock(ride, profile):
        return
    changed = herr(409, "Условия поездки изменились — обнови и попробуй ещё раз",
                   "Сәфәр шарттары үҙгәрҙе — яңырт та тағы кабатла", code="ride_terms_changed")
    if ride.terms_version != expected_version:
        raise changed
    if any(seats > stock.seats or boosters > stock.boosters for seats, boosters in _committed_by_leg(session, ride)):
        raise herr(409, "Для подтверждённых броней уже нужны эти кресла или бустеры.",
                   "Был ултырғыстар йәки бустерҙар раҫланған брондәр өсөн кәрәк.",
                   code="child_restraint_stock_committed")
    if not ride_seats.write_terms(
        session, ride, ride_seats.occupancy_snapshot(session, ride),
        extra_where=(Ride.status == RideStatus.active, Ride.actual_departed_at.is_(None)),
    ):
        raise changed
    ride.child_restraint_stock_seats = stock.seats
    ride.child_restraint_stock_boosters = stock.boosters
    ride.child_restraint_vehicle_signature = signature
    ride.child_seat = stock.seats + stock.boosters > 0
    session.add(ride)
