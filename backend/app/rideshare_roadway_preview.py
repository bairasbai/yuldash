"""Read-only visibility, timetable and version checks for a roadway pin preview."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlmodel import Session

from .errors import herr
from .features import DELIVERY_RIDE_CATEGORIES
from .models import Ride, RideStatus, User
from .rideshare_pilot_route import active_policy
from .rideshare_roadway_catalog import NamedAnchor, active_catalog
from .rideshare_roadway_pin import RideRoadwayAxis, RoadwayAnchor, RoadwayPinError, RoadwayPinQuote, RoadwayStop
from .safety_logic import GENDER_FEMALE, gender_of
from .timeutil import utcnow
from .visibility import visible_rides


@dataclass(frozen=True)
class RoadwayPreviewQuote:
    quote: RoadwayPinQuote
    ride_terms_version: int
    pickup_at: datetime
    dropoff_at: datetime | None
    capacity_from: NamedAnchor
    capacity_to: NamedAnchor
    capacity_from_at: datetime
    capacity_to_at: datetime | None


@dataclass(frozen=True)
class RoadwayPreview:
    ride: Ride
    axis: RideRoadwayAxis
    anchors: tuple[NamedAnchor, ...]

    def anchor(self, point_id: str) -> NamedAnchor:
        return next(point for point in self.anchors if point.id == point_id)

    def anchor_time(self, point: NamedAnchor) -> datetime | None:
        if point is self.anchors[-1]:
            return None  # Ride has departure and boarding times, without a published terminal arrival.
        return self.ride.depart_at + timedelta(minutes=point.minutes_from_departure)

    def stop_time(self, point: RoadwayStop) -> datetime:
        return self.ride.depart_at + timedelta(minutes=point.minutes_from_departure)

    def nearby(self, latitude: float, longitude: float, role: str) -> tuple[RoadwayStop, ...]:
        eligible_ids = set()
        for measurement in self.axis.measurements:
            try:
                self.axis.quote(measurement.pickup_id, measurement.dropoff_id, expected_version=self.axis.version)
            except RoadwayPinError:
                continue
            eligible_ids.add(measurement.pickup_id if role == "pickup" else measurement.dropoff_id)
        return tuple(
            stop for stop in self.axis.nearby(latitude, longitude, role=role) if stop.id in eligible_ids
        )

    def quote(self, pickup_id: str, dropoff_id: str) -> RoadwayPreviewQuote:
        try:
            quote = self.axis.quote(pickup_id, dropoff_id, expected_version=self.axis.version)
        except RoadwayPinError:
            raise herr(409, "Для этих точек пока нет проверенного заезда. Выбери другие точки.",
                       "Был нөктәләр өсөн тикшерелгән өҫтәмә инеү әлегә юҡ. Башҡа нөктәләрҙе һайла.",
                       code="roadway_pin_pair_unavailable") from None
        capacity_from = self.anchor(quote.capacity_from_anchor_id)
        capacity_to = self.anchor(quote.capacity_to_anchor_id)
        # The ordered pair cannot start at the final anchor.
        from_at = self.ride.depart_at + timedelta(minutes=capacity_from.minutes_from_departure)
        to_at = self.anchor_time(capacity_to)
        return RoadwayPreviewQuote(
            quote=quote,
            ride_terms_version=self.ride.terms_version,
            pickup_at=from_at if isinstance(quote.pickup, RoadwayAnchor) else self.stop_time(quote.pickup),
            dropoff_at=to_at if isinstance(quote.dropoff, RoadwayAnchor) else self.stop_time(quote.dropoff),
            capacity_from=capacity_from,
            capacity_to=capacity_to,
            capacity_from_at=from_at,
            capacity_to_at=to_at,
        )


def _visible_market_ride(session: Session, user: User, ride: Ride | None) -> bool:
    if (ride is None or ride.status != RideStatus.active or ride.category in DELIVERY_RIDE_CATEGORIES
            or ride.boarding_closed or ride.actual_departed_at is not None or ride.depart_at <= utcnow()
            or ride.driver_id == user.id or (ride.women_only and gender_of(user) != GENDER_FEMALE)):
        return False
    pilot = active_policy()
    return (pilot is None or pilot.allows_route(ride)) and bool(
        visible_rides([ride], user, session, refresh_trust=False)
    )


def read_roadway_preview(
    session: Session, user: User, ride: Ride | None, *,
    catalog_version: str | None = None, ride_terms_version: int | None = None,
) -> RoadwayPreview:
    catalog = active_catalog()
    if catalog is None:
        raise herr(404, "Подбор безопасных точек пока недоступен.",
                   "Хәүефһеҙ нөктәләр һайлау әлегә мөмкин түгел.", code="roadway_pin_unavailable")
    if not _visible_market_ride(session, user, ride):
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    if catalog_version is not None and catalog_version != catalog.version:
        raise herr(409, "Список безопасных точек изменился. Выбери точку заново.",
                   "Хәүефһеҙ нөктәләр исемлеге үҙгәрҙе. Нөктәне яңынан һайла.", code="roadway_pin_catalog_changed")
    if ride_terms_version is not None and ride_terms_version != ride.terms_version:
        raise herr(409, "Условия поездки изменились. Проверь маршрут и цену ещё раз.",
                   "Сәфәр шарттары үҙгәрҙе. Маршрутты һәм хаҡты яңынан тикшер.", code="roadway_pin_terms_changed")
    try:
        axis, anchors = catalog.for_ride(ride)
    except RoadwayPinError:
        raise herr(409, "Для этой поездки пока не получается рассчитать безопасную точку и цену.",
                   "Был сәфәр өсөн хәүефһеҙ нөктәне һәм хаҡты әлегә иҫәпләп булмай.",
                   code="roadway_pin_route_unavailable") from None
    return RoadwayPreview(ride=ride, axis=axis, anchors=anchors)


def verify_roadway_quote(
    session: Session, user: User, ride: Ride | None, *,
    catalog_version: str, ride_terms_version: int, pickup_id: str, dropoff_id: str,
) -> RoadwayPreviewQuote:
    preview = read_roadway_preview(
        session, user, ride, catalog_version=catalog_version, ride_terms_version=ride_terms_version,
    )
    return preview.quote(pickup_id, dropoff_id)
