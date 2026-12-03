"""Shared passenger feed ordering after moderated rideshare incidents."""

from datetime import datetime
from hashlib import sha256

from sqlalchemy import and_, case, or_
from sqlmodel import Session

from . import rideshare_disruption, rideshare_overbooking
from .config import settings
from .models import Ride, RideCategory


def snapshot(session: Session, now: datetime) -> tuple[set[int], set[int]]:
    return (
        set(rideshare_overbooking.active_penalties(session, now)),
        set(rideshare_disruption.active_rank_penalties(session, now)),
    )


def _enabled() -> bool:
    return settings.rideshare_overbooking_rank_enabled or rideshare_disruption.enabled()


def passenger_order(base: tuple, overbooked: set[int], disrupted: set[int]) -> tuple:
    affected = []
    if overbooked:
        affected.append(and_(Ride.category != RideCategory.parcel, Ride.driver_id.in_(overbooked)))
    if disrupted:
        affected.append(and_(Ride.category.not_in(rideshare_disruption.NON_PASSENGER_CATEGORIES),
                             Ride.driver_id.in_(disrupted)))
    if not affected:
        return (*base, Ride.id) if _enabled() else base
    boost, departure = base
    penalty = case((or_(*affected), 1), else_=0)
    return boost, penalty, departure, Ride.id


def cache_key(base: str, overbooked: set[int], disrupted: set[int]) -> str:
    if not _enabled():
        return base
    active = [",".join(str(driver) for driver in sorted(ids)) for ids in (overbooked, disrupted)]
    fingerprint = sha256(":".join(active).encode()).hexdigest()
    return f"{base}:rank:{fingerprint}"
