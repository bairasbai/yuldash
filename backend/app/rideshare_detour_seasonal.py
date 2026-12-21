"""Private seasonal admission for curated address branches."""

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlmodel import Session, select

from .config import Settings
from .errors import herr
from .geo import fold
from .models import Booking, DriverProfile, PickupPoint, Ride, RideCategory
from .ride_stops import stop_point
from .rideshare_detour_measurement import _axes, _object, _reject_constant, _shared_branch_id, _unique_object
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_route import AddressSlot, _point_is_valid, _unavailable


@dataclass(frozen=True, repr=False)
class AddressChoice:
    stop: str
    pin: tuple[float | None, float | None]
    landmark_id: int | None


@dataclass(frozen=True, repr=False)
class ConfirmedPassage:
    driver_id: int
    car: tuple[str, str, str] = field(repr=False)
    confirmed_at: datetime
    valid_until: datetime


def paused_error():
    error = herr(409, "Заезд на эту ветвь приостановлен. Выбери другую точку или уточни место встречи.",
                 "Был юл тармағына өҫтәмә инеү туҡтатылды. Башҡа нөктә һайла йәки осрашыу урынын асыҡла.",
                 code="detour_branch_paused")
    error.headers = {"Cache-Control": "no-store"}
    return error


def choice(stop: str | None, point: tuple | None) -> AddressChoice:
    return AddressChoice(stop or "", (point[0], point[1]) if point else (None, None), point[3] if point else None)


def stored_choices(booking: Booking) -> dict[str, AddressChoice]:
    return {
        "pickup": AddressChoice(booking.pickup_stop or "", (booking.meet_lat, booking.meet_lng), booking.meet_landmark_id),
        "dropoff": AddressChoice(booking.dropoff_stop or "", (booking.alight_lat, booking.alight_lng),
                                 booking.alight_landmark_id),
    }


def proposal_choices(booking: Booking, proposal: dict) -> dict[str, AddressChoice]:
    kind, point = proposal.get("kind"), proposal.get("point")
    if kind not in ("pickup", "dropoff") or not isinstance(point, dict) or point.get("clear") is not False:
        return {}
    stop = booking.pickup_stop if kind == "pickup" else booking.dropoff_stop
    return {kind: AddressChoice(stop or "", (point.get("lat"), point.get("lng")), point.get("landmark_id"))}


def _utc(value: object) -> datetime:
    if not isinstance(value, str):
        raise _unavailable()
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() != timedelta(0):
        raise _unavailable()
    return moment.replace(tzinfo=None)


def _car(plate: str, make: str, model: str) -> tuple[str, str, str]:
    return "".join(plate.split()).casefold(), make.strip().casefold(), model.strip().casefold()


def _passage(raw: object) -> ConfirmedPassage:
    record = _object(raw, {"driver_id", "car_plate", "car_make", "car_model", "confirmed_at", "valid_until"})
    driver_id = record["driver_id"]
    car_fields = record["car_plate"], record["car_make"], record["car_model"]
    if (type(driver_id) is not int or driver_id <= 0
            or any(not isinstance(value, str) or not value.strip() for value in car_fields)):
        raise _unavailable()
    confirmed, expires = _utc(record["confirmed_at"]), _utc(record["valid_until"])
    if confirmed >= expires:
        raise _unavailable()
    return ConfirmedPassage(driver_id, _car(*car_fields), confirmed, expires)


def _policy(config: Settings) -> tuple[dict[str, tuple[ConfirmedPassage, ...]], tuple[AddressSlot, ...]]:
    raw = json.loads(config.rideshare_detour_seasonal_branches,
                     object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if not isinstance(raw, dict):
        raise _unavailable()
    confirmations = {}
    for branch, passages in raw.items():
        if not isinstance(passages, list):
            raise _unavailable()
        confirmations[_shared_branch_id(branch)] = tuple(_passage(item) for item in passages)
    if not confirmations:
        return {}, ()

    edges: dict[tuple, list[AddressSlot]] = {}
    controlled_edges: dict[str, tuple] = {}
    for axis in _axes(config.rideshare_detour_address_axes):
        anchors = {fold(anchor.place): anchor.point for anchor in axis.anchors}
        for slot in axis.slots:
            edge = tuple(sorted((fold(place), anchors.get(fold(place))) for place in slot.edge))
            if any(point is None for _, point in edge):
                raise _unavailable()
            edges.setdefault(edge, []).append(slot)
            for branch in slot.shared_branches:
                label = branch.branch_id
                if label in confirmations and controlled_edges.setdefault(label, edge) != edge:
                    raise _unavailable()
    if controlled_edges.keys() != confirmations.keys():
        raise _unavailable()
    return confirmations, tuple(slot for edge in set(controlled_edges.values()) for slot in edges[edge])


def _branch_at(
    session: Session, pin: tuple, landmark_id: int | None, slots: tuple[AddressSlot, ...], *, lock: bool,
) -> str | None:
    # A curated landmark must still name this pin. Conflicting branch labels at the
    # same point cannot establish that a vehicle will take the open road.
    members = {}
    for slot in slots:
        if slot.area is not None and slot.area.contains(pin):
            for branch in slot.shared_branches:
                for identifier in branch.landmark_ids:
                    members.setdefault(identifier, set()).add(branch.branch_id)
    if type(landmark_id) is not int or landmark_id not in members:
        return None
    query = select(PickupPoint.id).where(
        PickupPoint.is_seed.is_(True),
        PickupPoint.lat == pin[0], PickupPoint.lng == pin[1],
    )
    if lock and session.exec(query.where(PickupPoint.id == landmark_id).with_for_update(read=True)).one_or_none() is None:
        return None
    matching = session.exec(query.where(PickupPoint.id.in_(members))).all()
    if landmark_id not in matching:
        return None
    branch_ids = {branch for identifier in matching for branch in members[identifier]}
    return next(iter(branch_ids)) if len(branch_ids) == 1 else None


def paused_sides(
    session: Session, ride: Ride, choices: dict[str, AddressChoice], *, config: Settings, now: datetime,
    lock: bool = False,
) -> set[str]:
    if not config.rideshare_detour_seasonal_branches or ride.category in (RideCategory.cargo, RideCategory.parcel):
        return set()
    custom = {kind: item for kind, item in choices.items() if _point_is_valid(item.pin)}
    if not custom:
        return set()
    try:
        confirmations, slots = _policy(config)
    except (DetourMeasurementUnavailable, ValueError, RecursionError):
        return set(custom)

    controlled_landmarks = {
        item for slot in slots for branch in slot.shared_branches
        if branch.branch_id in confirmations for item in branch.landmark_ids
    }
    paused = set()
    confirmed_car = None
    for kind, item in custom.items():
        on_managed_id = type(item.landmark_id) is int and item.landmark_id in controlled_landmarks
        if not on_managed_id and not any(slot.area is not None and slot.area.contains(item.pin) for slot in slots):
            continue
        fallback = stop_point(ride, item.stop or (ride.from_city if kind == "pickup" else ride.to_city))
        if not on_managed_id and fallback is not None and item.pin == (fallback.lat, fallback.lng):
            continue
        branch = _branch_at(session, item.pin, item.landmark_id, slots, lock=lock)
        if branch is None:
            paused.add(kind)
            continue
        if branch not in confirmations:
            continue
        eligible = [
            evidence for evidence in confirmations[branch]
            if evidence.driver_id == ride.driver_id and evidence.confirmed_at <= now
            and max(now, ride.depart_at) < evidence.valid_until
        ]
        if not eligible:
            paused.add(kind)
            continue
        if confirmed_car is None:
            query = select(DriverProfile.car_plate, DriverProfile.car_make, DriverProfile.car_model).where(
                DriverProfile.user_id == ride.driver_id,
            )
            current = session.exec(query.with_for_update(read=True) if lock else query).one_or_none()
            confirmed_car = _car(*current) if current is not None else ("", "", "")
        if not any(evidence.car == confirmed_car for evidence in eligible):
            paused.add(kind)
    return paused


def require_available(
    session: Session, ride: Ride, choices: dict[str, AddressChoice], *, config: Settings, now: datetime,
) -> None:
    if paused_sides(session, ride, choices, config=config, now=now, lock=True):
        raise paused_error()


def proposal_is_paused(session: Session, ride: Ride, booking: Booking, proposal: dict, *,
                       config: Settings, now: datetime) -> bool:
    return bool(paused_sides(session, ride, proposal_choices(booking, proposal), config=config, now=now))


def require_stored_side(session: Session, ride: Ride, booking: Booking, kind: str, *, config: Settings,
                        now: datetime) -> None:
    require_available(session, ride, {kind: stored_choices(booking)[kind]}, config=config, now=now)
