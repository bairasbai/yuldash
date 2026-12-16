"""Measure at most one ride per worker pass, after observation and outside its transaction."""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, select

from .config import Settings
from .logs import log
from .models import Ride, RideStatus
from .rideshare_detour_cap_api import read_detour_cap_api_policy
from .rideshare_detour_contribution_measurement import measure_detour_contribution
from .rideshare_detour_contribution_models import DetourContributionObservation
from .rideshare_detour_contribution_observation import store_detour_contribution_observation
from .rideshare_detour_group import PassageKey
from .rideshare_detour_observation import detour_observation_time
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_snapshot_models import (
    DetourGroupObservation, DetourGroupObservationChange, DetourGroupObservationMember, DetourGroupSnapshot,
    DetourSchedulerCursor,
)


def _next_pricing_passages(engine: Engine, config: Settings) -> tuple[int, tuple[PassageKey, ...]] | None:
    policy = read_detour_cap_api_policy(config)
    # A branch name can recur on other edges. Inspect each legacy row at most once.
    junction_branches = {order.branch_id for axis in policy.address.axes for order in axis.shared_visit_orders
                         if order.junction_stop is not None}
    obs = DetourGroupObservation
    member = DetourGroupObservationMember
    price = DetourContributionObservation
    change = DetourGroupObservationChange
    with Session(engine) as session, session.begin():
        session.execute(text("SET LOCAL lock_timeout = '200ms'"))
        session.execute(text("SET LOCAL statement_timeout = '750ms'"))
        cursor = session.exec(select(DetourSchedulerCursor).where(DetourSchedulerCursor.stage == "price")
                              .with_for_update(skip_locked=True)).one_or_none()
        if cursor is None:
            return None

        query = (
            select(member.ride_id, member.branch_id, member.route_fingerprint, member.passage)
            .join(obs, obs.ride_id == member.ride_id)
            .join(Ride, Ride.id == member.ride_id)
            .outerjoin(DetourGroupSnapshot, DetourGroupSnapshot.ride_id == obs.ride_id)
            .outerjoin(change, (change.ride_id == obs.ride_id) & (change.generation == obs.generation))
            .outerjoin(price, (price.ride_id == obs.ride_id) & (price.branch_id == member.branch_id)
                       & (price.route_fingerprint == member.route_fingerprint) & (price.passage == member.passage)
                       & (price.composition_generation == obs.generation)
                       & (price.reference_revision == obs.reference_revision)
                       & (price.policy_generation == obs.policy_generation)
                       & (price.confirmed_travelers.is_not(None))
                       & (price.junction_checked.is_(True) | price.fixed_at.is_not(None)
                          | member.branch_id.notin_(sorted(junction_branches)))
                       & (price.rate_generation == policy.rate.generation) & (price.rubles_per_km == policy.rate.rubles_per_km))
            .where(
                obs.cutoff_at > detour_observation_time(session), obs.changes_tracked.is_(True),
                obs.axes_fingerprint == policy.axes_fingerprint, change.ride_id.is_(None),
                DetourGroupSnapshot.ride_id.is_(None), price.id.is_(None), Ride.status == RideStatus.active,
                Ride.actual_departed_at.is_(None),
            ).distinct()
        )
        candidates = query.subquery()
        ride_query = select(candidates.c.ride_id).order_by(candidates.c.ride_id).limit(1)
        ride_id = session.exec(ride_query.where(candidates.c.ride_id > cursor.after_ride_id)).first()
        if ride_id is None:
            ride_id = session.exec(ride_query.where(candidates.c.ride_id <= cursor.after_ride_id)).first()
        if ride_id is None:
            return None
        cursor.after_ride_id = ride_id
        groups = session.exec(query.where(member.ride_id == ride_id).order_by(
            member.passage, member.branch_id, member.route_fingerprint,
        ).limit(2)).all()
        return ride_id, tuple((item.branch_id, item.route_fingerprint, item.passage) for item in groups)


def observe_group_contributions_due(engine: Engine, *, config: Settings) -> None:
    if not (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_shared_measurement_enabled):
        return
    try:
        target = _next_pricing_passages(engine, config)
    except DetourMeasurementUnavailable:
        return
    except DBAPIError as exc:
        log.warning("[RIDESHARE] selecting detour contribution observations failed (%s)", type(exc).__name__)
        return

    if target is None:
        return
    ride_id, passages = target
    for passage in passages:
        try:
            measured = measure_detour_contribution(engine, ride_id, passage, config=config)
            if measured is not None:
                with Session(engine) as session, session.begin():
                    session.execute(text("SET LOCAL lock_timeout = '200ms'"))
                    session.execute(text("SET LOCAL statement_timeout = '750ms'"))
                    store_detour_contribution_observation(session, measured, config=config)
        except DBAPIError as exc:
            log.warning("[RIDESHARE] detour contribution observation failed (%s)", type(exc).__name__)
