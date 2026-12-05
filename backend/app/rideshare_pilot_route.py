"""Validate admission and waypoint order on a configured rideshare pilot corridor."""

from dataclasses import dataclass
from itertools import islice
from typing import Literal

from .config import settings
from .errors import herr
from .geo import snapshot_cached
from .models import Ride, RideCategory
from .ride_stops import _lookup_place, _place_keys, split_raw
from .schemas import RideIn


RouteIssue = Literal["pilot_route_unavailable", "pilot_route_stop_unknown", "pilot_route_backtracking"]
ROUTE_REFUSALS: dict[RouteIssue, tuple[int, str, str]] = {
    "pilot_route_unavailable": (
        403, "Этот маршрут пока не открыт в Попутке. Выбери остановки пилотного маршрута.",
        "Был маршрут Попуткала әлегә асылмаған. Пилот маршрутының туҡталыштарын һайла.",
    ),
    "pilot_route_stop_unknown": (
        400, "Выбери остановку этого маршрута и уточни район, если есть тёзки.",
        "Был маршруттағы туҡталышты һайла. Атама ҡабатланһа, районды күрһәт.",
    ),
    "pilot_route_backtracking": (
        400, "Расставь остановки по ходу поездки, без повторов и возврата назад.",
        "Туҡталыштарҙы юл ыңғайына теҙ. Ҡабатлама һәм кире боролма.",
    ),
}


@dataclass(frozen=True)
class PilotRoute:
    ranks: dict[str, int]
    aliases: dict[str, frozenset[str]]
    catalog: dict
    strict: bool

    def resolve(self, name: str) -> str | None:
        if self.strict and len(_lookup_place(self.catalog, name)) != 1:
            return None
        keys = _place_keys(name, self.catalog)
        matches = [stop for stop, aliases in self.aliases.items() if keys & aliases]
        return matches[0] if len(matches) == 1 else None

    def issue(self, from_city: str, to_city: str, category: RideCategory, waypoints: str = "") -> RouteIssue | None:
        if category in (RideCategory.parcel, RideCategory.cargo):
            return None
        start = self.resolve(from_city)
        end = self.resolve(to_city)
        if start is None or end is None:
            return "pilot_route_unavailable" if self.strict else None

        stops = [start]
        for waypoint in split_raw(waypoints):
            stop = self.resolve(waypoint)
            if stop is None:
                return "pilot_route_stop_unknown"
            stops.append(stop)
        stops.append(end)

        # An adjoining branch shares the rank of its junction.
        positions = [self.ranks[stop] for stop in stops]
        if len(set(stops)) != len(stops) or positions != sorted(positions, reverse=self.ranks[start] > self.ranks[end]):
            return "pilot_route_backtracking"
        return None

    def allows_route(self, route) -> bool:
        return self.issue(route.from_city, route.to_city, route.category, getattr(route, "waypoints", "")) is None


def _build_policy(catalog: dict, strict: bool) -> PilotRoute:
    ranks = settings.rideshare_pilot_stop_order
    aliases = {stop: _place_keys(stop, catalog) for stop in ranks}
    if strict and (any(len(_lookup_place(catalog, stop)) != 1 for stop in ranks)
                   or len(set().union(*aliases.values())) != sum(map(len, aliases.values()))):
        aliases = {}
    return PilotRoute(ranks=ranks, aliases=aliases, catalog=catalog, strict=strict)


def active_policy(catalog: dict | None = None) -> PilotRoute | None:
    """Resolve the same policy once per list request when pilot admission is active."""
    if not settings.rideshare_pilot_only:
        return None
    return _build_policy(catalog if catalog is not None else snapshot_cached(), strict=True)


def market_page(run_query, query, limit: int):
    """Apply the route policy before the public page limit. The ordinary feed keeps its SQL limit."""
    pilot = active_policy()
    if pilot is None:
        return run_query(query.limit(limit)).all()
    rows = run_query(query)
    try:
        return list(islice((route for route in rows if pilot.allows_route(route)), limit))
    finally:
        rows.close()


def require_admitted(issue: RouteIssue | None) -> None:
    if issue is not None:
        raise herr(*ROUTE_REFUSALS[issue], code=issue)


def require_new_route(from_city: str, to_city: str, category: RideCategory, waypoints: str = "") -> None:
    policy = active_policy()
    if policy is not None:
        require_admitted(policy.issue(from_city, to_city, category, waypoints))


def require_stop_order(ride: Ride | RideIn) -> None:
    policy = active_policy()
    if policy is None and settings.rideshare_pilot_stop_order:
        policy = _build_policy(snapshot_cached(), strict=False)
    if policy is not None:
        require_admitted(policy.issue(ride.from_city, ride.to_city, ride.category, ride.waypoints))
