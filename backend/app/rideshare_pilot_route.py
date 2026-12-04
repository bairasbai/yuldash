"""Validate waypoint order on an explicitly configured rideshare pilot corridor."""

from .config import settings
from .errors import herr
from .geo import snapshot_cached
from .models import Ride, RideCategory
from .ride_stops import _place_keys, split_raw
from .schemas import RideIn


def _resolve(name: str, configured_keys: dict[str, frozenset[str]], catalog: dict) -> str | None:
    keys = _place_keys(name, catalog)
    matches = [stop for stop, aliases in configured_keys.items() if keys & aliases]
    return matches[0] if len(matches) == 1 else None


def require_stop_order(ride: Ride | RideIn) -> None:
    ranks = settings.rideshare_pilot_stop_order
    if not ranks or ride.category in (RideCategory.parcel, RideCategory.cargo):
        return

    catalog = snapshot_cached()
    configured_keys = {stop: _place_keys(stop, catalog) for stop in ranks}
    start = _resolve(ride.from_city, configured_keys, catalog)
    end = _resolve(ride.to_city, configured_keys, catalog)
    if start is None or end is None:
        return

    stops = [start]
    for waypoint in split_raw(ride.waypoints):
        stop = _resolve(waypoint, configured_keys, catalog)
        if stop is None:
            raise herr(400, "Выбери остановку этого маршрута и уточни район, если есть тёзки.",
                       "Был маршруттағы туҡталышты һайла. Атама ҡабатланһа, районды күрһәт.",
                       code="pilot_route_stop_unknown")
        stops.append(stop)
    stops.append(end)

    # A branch has the rank of its junction. A trip may enter and leave that branch
    # without reversing its progress along the corridor.
    positions = [ranks[stop] for stop in stops]
    if len(set(stops)) != len(stops) or positions != sorted(positions, reverse=ranks[start] > ranks[end]):
        raise herr(400, "Расставь остановки по ходу поездки, без повторов и возврата назад.",
                   "Туҡталыштарҙы юл ыңғайына теҙ. Ҡабатлама һәм кире боролма.",
                   code="pilot_route_backtracking")
