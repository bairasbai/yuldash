"""Run bounded scheduled detour maintenance without committing the shared worker session."""

from datetime import datetime
from time import monotonic
from typing import Literal

from sqlalchemy import func, or_, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, select

from .config import Settings, settings
from .logs import log
from .models import Ride, RideStatus
from .rideshare_detour_contribution_scheduler import observe_group_contributions_due
from .rideshare_detour_measurement import read_address_measurement_policy
from .rideshare_detour_observation import (
    detour_observation_time, detour_reference_revision, record_detour_observation_under_ride_lock,
)
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_scheduled_policy import active_scheduled_policy, scheduled_policy_fingerprint
from .rideshare_detour_scheduled_seal import seal_observed_detour_group_under_ride_lock
from .rideshare_detour_snapshot import DETOUR_FREEZE_LEAD, DETOUR_PASSENGER_CATEGORIES
from .rideshare_detour_snapshot_models import (
    DetourGroupObservation, DetourGroupObservationChange, DetourGroupObservationMember, DetourGroupSnapshot,
    DetourSchedulerCursor,
)


Stage = Literal["seal", "observe"]
_BATCH_SIZE = 20
_STAGE_SECONDS = 2.0
_RETRYABLE_SQLSTATES = {"55P03", "57014", "40P01"}


def _bound_statements(session: Session) -> None:
    session.execute(text("SET LOCAL lock_timeout = '200ms'"))
    session.execute(text("SET LOCAL statement_timeout = '750ms'"))


def _eligible_rides(session: Session, stage: Stage, fingerprint: str):
    policy = active_scheduled_policy(session)
    revision = detour_reference_revision(session)
    if policy is None or policy[1] != fingerprint or revision is None:
        return None

    now: datetime = detour_observation_time(session)
    observation = DetourGroupObservation
    change = DetourGroupObservationChange
    member_count = (select(func.count()).select_from(DetourGroupObservationMember)
                    .where(DetourGroupObservationMember.ride_id == Ride.id).correlate(Ride).scalar_subquery())
    query = (select(Ride.id)
             .outerjoin(observation, observation.ride_id == Ride.id)
             .outerjoin(change, (change.ride_id == Ride.id) & (change.generation == observation.generation))
             .outerjoin(DetourGroupSnapshot, DetourGroupSnapshot.ride_id == Ride.id)
             .where(DetourGroupSnapshot.ride_id.is_(None)))

    if stage == "seal":
        # The stored deadline belongs to the observed schedule, even if the ride since moved or ended.
        return query.where(
            observation.cutoff_at <= now, observation.changes_tracked.is_(True),
            observation.policy_generation == policy[0], observation.axes_fingerprint == fingerprint,
            observation.reference_revision == revision, observation.member_count == member_count,
            or_(change.first_change_at.is_(None), change.first_change_at > observation.cutoff_at),
        )

    return query.where(
        Ride.status == RideStatus.active, Ride.actual_departed_at.is_(None),
        Ride.category.in_(DETOUR_PASSENGER_CATEGORIES), Ride.depart_at > now + DETOUR_FREEZE_LEAD,
        Ride.seats_total > 0, Ride.terms_version >= 0,
        or_(
            observation.ride_id.is_(None),
            (observation.cutoff_at > now) & or_(
                observation.changes_tracked.is_(False), observation.policy_generation.is_distinct_from(policy[0]),
                observation.axes_fingerprint != fingerprint, observation.reference_revision.is_distinct_from(revision),
                observation.planned_depart_at != Ride.depart_at, observation.ride_terms_version != Ride.terms_version,
                observation.member_count != member_count, change.first_change_at.is_not(None),
            ),
        ),
    )


def _next_ride(engine: Engine, stage: Stage, fingerprint: str, visited: set[int]) -> int | None:
    with Session(engine) as session, session.begin():
        _bound_statements(session)
        # Commit the position before taking any business locks, including when the ride is busy.
        cursor = session.exec(select(DetourSchedulerCursor).where(DetourSchedulerCursor.stage == stage)
                              .with_for_update(skip_locked=True)).one_or_none()
        if cursor is None:
            return None
        query = _eligible_rides(session, stage, fingerprint)
        if query is None:
            return None
        query = query.where(Ride.id.not_in(sorted(visited))).order_by(Ride.id).limit(1)
        ride_id = session.exec(query.where(Ride.id > cursor.after_ride_id)).first()
        if ride_id is None:
            ride_id = session.exec(query.where(Ride.id <= cursor.after_ride_id)).first()
        if ride_id is not None:
            cursor.after_ride_id = ride_id
        return ride_id


def _process_ride(engine: Engine, stage: Stage, ride_id: int, config: Settings, fingerprint: str) -> bool:
    with Session(engine) as session, session.begin():
        _bound_statements(session)
        ride = session.exec(select(Ride).where(Ride.id == ride_id)
                            .with_for_update(skip_locked=True)).one_or_none()
        if ride is None:
            return False
        query = _eligible_rides(session, stage, fingerprint)
        if query is None or session.exec(query.where(Ride.id == ride_id)).first() is None:
            return False

        action = seal_observed_detour_group_under_ride_lock if stage == "seal" else record_detour_observation_under_ride_lock
        return action(session, ride, config=config) is not None


def _dry_count(engine: Engine, stage: Stage, fingerprint: str) -> int:
    with Session(engine) as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        _bound_statements(session)
        query = _eligible_rides(session, stage, fingerprint)
        return 0 if query is None else len(session.exec(query.order_by(Ride.id).limit(_BATCH_SIZE)).all())


def _run_stage(engine: Engine, stage: Stage, config: Settings, fingerprint: str, dry_run: bool) -> int:
    deadline = monotonic() + _STAGE_SECONDS
    visited: set[int] = set()
    changed = 0
    try:
        if dry_run:
            return _dry_count(engine, stage, fingerprint)
        while len(visited) < _BATCH_SIZE and monotonic() < deadline:
            ride_id = _next_ride(engine, stage, fingerprint, visited)
            if ride_id is None:
                break
            visited.add(ride_id)
            try:
                changed += _process_ride(engine, stage, ride_id, config, fingerprint)
            except DBAPIError as error:
                sqlstate = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
                if sqlstate not in _RETRYABLE_SQLSTATES:
                    raise
                # The transaction rolled back. The checkpoint lets later rides proceed.
    except DBAPIError as error:
        # SQL exceptions can contain private query parameters.
        log.warning("[RIDESHARE] scheduled detour %s failed (%s)", stage, type(error).__name__)
    return changed


def run_due(session: Session, dry_run: bool = False) -> tuple[int, int]:
    """Return counts for sealed and observed rides, or eligible rows in dry run."""
    config = settings.model_copy()
    if not config.rideshare_enabled or not config.rideshare_detour_scheduled_observation_enabled:
        return 0, 0
    bind = session.get_bind()
    engine = bind.engine if isinstance(bind, Connection) else bind
    if engine.dialect.name != "postgresql":
        return 0, 0
    try:
        read_address_measurement_policy(config)
    except DetourMeasurementUnavailable:
        return 0, 0

    with Session(engine) as check:
        if check.connection().get_isolation_level() != "READ COMMITTED":
            return 0, 0
    fingerprint = scheduled_policy_fingerprint(config)
    sealed = _run_stage(engine, "seal", config, fingerprint, dry_run) if config.rideshare_detour_scheduled_seal_enabled else 0
    observed = _run_stage(engine, "observe", config, fingerprint, dry_run)
    if not dry_run:
        observe_group_contributions_due(engine, config=config)
    return sealed, observed
