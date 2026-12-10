"""Verify the scheduled detour seal using PostgreSQL evidence and real row locks."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from sqlalchemy import func, text
from sqlmodel import Session, select

from app import geo
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, Settlement
from app.rideshare_detour_observation import (
    first_detour_observation_change, read_detour_observation, record_detour_observation_under_ride_lock,
)
from app.rideshare_detour_scheduled_policy import activate_scheduled_detour_policy, active_scheduled_policy
from app.rideshare_detour_scheduled_seal import seal_observed_detour_group_under_ride_lock
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride, read_detour_snapshot
from app.rideshare_detour_snapshot_models import (
    DetourGroupObservation, DetourGroupObservationChange, DetourGroupSnapshot, DetourScheduledPolicy,
)
from test_rideshare_detour_departure_snapshot import approved_group, measured_trip, trip
from test_rideshare_detour_snapshot import TICK


pytestmark = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires migrated PostgreSQL evidence")


def _record(session, ride_id, when, config=settings):
    return record_detour_observation_under_ride_lock(
        session, lock_detour_snapshot_ride(session, ride_id), clock=lambda: when, config=config,
    )


def _seal(session, ride_id, when, config=settings):
    return seal_observed_detour_group_under_ride_lock(
        session, lock_detour_snapshot_ride(session, ride_id), clock=lambda: when, config=config,
    )


def _other_policy(config):
    axes = json.loads(config.rideshare_detour_address_axes)
    branch = axes[0]["slots"][0]["shared_branches"][0]
    branch["id"] += "-rotated"
    return config.model_copy(update={"rideshare_detour_address_axes": json.dumps(axes, ensure_ascii=False)})


def _set_fixture_change_time(session, ride_id, observation, when):
    session.flush()
    assert first_detour_observation_change(session, ride_id) is not None
    trigger_record = session.get(DetourGroupObservationChange, (ride_id, observation.generation))
    trigger_record.first_change_at = when
    session.commit()
    assert first_detour_observation_change(session, ride_id) == when


def _wait_for_pg_lock(session, owner_pid, waiter_pid, waiting_result):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        blocking = session.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter_pid}).scalar_one()
        if owner_pid in blocking:
            return
        assert not waiting_result.done()
        sleep(0.02)
    pytest.fail("The concurrent seal did not wait for the expected PostgreSQL row lock")


@pytest.fixture
def scheduled_candidate(approved_group, monkeypatch):
    _, _, ride_id, booking_id, _, cutoff = approved_group
    assert not settings.rideshare_detour_scheduled_seal_enabled
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_observation_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_seal_enabled", True)

    with Session(engine) as session:
        previous_generation = session.get(DetourScheduledPolicy, 1).generation
        active = activate_scheduled_detour_policy(session, settings, expected_generation=previous_generation)
        assert active is not None
        session.commit()

        observation = _record(session, ride_id, cutoff - timedelta(minutes=5))
        assert observation is not None
        assert observation.policy_generation == active[0] and observation.reference_revision is not None
        assert observation.changes_tracked and [member.booking_id for member in observation.members] == [booking_id]
        assert read_detour_snapshot(session, ride_id) is None
        session.commit()

    return ride_id, booking_id, cutoff, observation, active


def test_scheduled_seal_persists_frozen_members_and_replays(scheduled_candidate):
    ride_id, booking_id, cutoff, observation, _ = scheduled_candidate
    with Session(engine) as session:
        session.get(Booking, booking_id).meet_note = "Тестовая заметка для пассажира"
        session.commit()
        assert first_detour_observation_change(session, ride_id) is None
        assert _seal(session, ride_id, cutoff - TICK) is None
        assert read_detour_snapshot(session, ride_id) is None

        captured_at = cutoff + timedelta(minutes=5)
        snapshot = _seal(session, ride_id, captured_at)
        assert snapshot is not None and snapshot.reason == "scheduled"
        assert snapshot.captured_at == captured_at
        assert snapshot.cutoff_at == observation.cutoff_at
        assert snapshot.planned_depart_at == observation.planned_depart_at
        assert snapshot.ride_terms_version == observation.ride_terms_version
        assert snapshot.members == observation.members
        session.commit()

    with Session(engine) as session:
        assert read_detour_snapshot(session, ride_id) == snapshot
        assert _seal(session, ride_id, cutoff + timedelta(hours=1)) == snapshot
        assert session.exec(select(func.count()).select_from(DetourGroupSnapshot).where(
            DetourGroupSnapshot.ride_id == ride_id,
        )).one() == 1


@pytest.mark.parametrize("flag", [
    "rideshare_enabled",
    "rideshare_detour_scheduled_observation_enabled",
    "rideshare_detour_scheduled_seal_enabled",
])
def test_disabled_scheduled_feature_cannot_seal(scheduled_candidate, monkeypatch, flag):
    ride_id, _, cutoff, observation, _ = scheduled_candidate
    monkeypatch.setattr(settings, flag, False)
    with Session(engine) as session:
        assert _seal(session, ride_id, cutoff + TICK) is None
        assert read_detour_snapshot(session, ride_id) is None
        assert read_detour_observation(session, ride_id) == observation


@pytest.mark.parametrize(("attribute", "value"), [
    ("policy_generation", None),
    ("reference_revision", None),
    ("changes_tracked", False),
])
def test_legacy_evidence_cannot_seal(scheduled_candidate, attribute, value):
    ride_id, _, cutoff, observation, _ = scheduled_candidate
    with Session(engine) as session:
        setattr(session.get(DetourGroupObservation, ride_id), attribute, value)
        session.commit()
        assert read_detour_observation(session, ride_id).generation == observation.generation
        assert first_detour_observation_change(session, ride_id) is None
        assert _seal(session, ride_id, cutoff + TICK) is None
        assert read_detour_snapshot(session, ride_id) is None


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_first_mutation_boundary_and_original_departure(scheduled_candidate, offset):
    ride_id, booking_id, cutoff, observation, _ = scheduled_candidate
    with Session(engine) as session:
        ride = lock_detour_snapshot_ride(session, ride_id)
        ride.depart_at += timedelta(minutes=20)
        ride.terms_version += 1
        session.get(Booking, booking_id).status = BookingStatus.cancelled
        _set_fixture_change_time(session, ride_id, observation, cutoff + offset * TICK)

        snapshot = _seal(session, ride_id, cutoff + timedelta(minutes=10))
        if offset <= 0:
            assert snapshot is None and read_detour_snapshot(session, ride_id) is None
        else:
            assert snapshot is not None
            assert snapshot.cutoff_at == cutoff
            assert snapshot.planned_depart_at == observation.planned_depart_at
            assert snapshot.ride_terms_version == observation.ride_terms_version
            assert snapshot.members == observation.members
        assert read_detour_observation(session, ride_id) == observation


def test_reference_revision_change_prevents_sealing_unchanged_members(scheduled_candidate):
    ride_id, _, cutoff, observation, _ = scheduled_candidate
    with Session(engine) as session:
        session.add(Settlement(name_ru="Синтетическая проверка редакции для отсечки", lat=54.0, lng=55.0))
        session.commit()
        assert read_detour_observation(session, ride_id) == observation
        assert first_detour_observation_change(session, ride_id) is None
        assert _seal(session, ride_id, cutoff + TICK) is None
        assert read_detour_snapshot(session, ride_id) is None


def test_post_cutoff_member_loss_prevents_a_partial_seal(scheduled_candidate):
    ride_id, booking_id, cutoff, observation, _ = scheduled_candidate
    with Session(engine) as session:
        session.delete(session.get(Booking, booking_id))
        _set_fixture_change_time(session, ride_id, observation, cutoff + TICK)
        assert read_detour_observation(session, ride_id) is None
        assert _seal(session, ride_id, cutoff + 2 * TICK) is None
        assert read_detour_snapshot(session, ride_id) is None


def test_policy_round_trip_does_not_revalidate_an_old_observation(scheduled_candidate):
    ride_id, _, cutoff, observation, policy_a = scheduled_candidate
    config_b = _other_policy(settings)
    with Session(engine) as session:
        policy_b = activate_scheduled_detour_policy(session, config_b, expected_generation=policy_a[0])
        assert policy_b is not None and policy_b[0] > policy_a[0] and policy_b[1] != policy_a[1]
        session.commit()
        assert activate_scheduled_detour_policy(session, settings, expected_generation=policy_a[0]) is None
        assert active_scheduled_policy(session) == policy_b
        assert _seal(session, ride_id, cutoff + TICK) is None

        new_a = activate_scheduled_detour_policy(session, settings, expected_generation=policy_b[0])
        assert new_a is not None and new_a[0] > policy_b[0] and new_a[1] == policy_a[1]
        session.commit()
        assert observation.policy_generation != new_a[0]
        assert _seal(session, ride_id, cutoff + TICK) is None
        assert read_detour_snapshot(session, ride_id) is None


def test_stale_observer_does_not_activate_its_own_policy(scheduled_candidate):
    ride_id, _, cutoff, _, policy_a = scheduled_candidate
    with Session(engine) as session:
        policy_b = activate_scheduled_detour_policy(session, _other_policy(settings), expected_generation=policy_a[0])
        assert policy_b is not None
        session.commit()

        candidate = _record(session, ride_id, cutoff - TICK)
        assert candidate is not None and candidate.policy_generation is None
        session.commit()
        assert active_scheduled_policy(session) == policy_b
        assert _seal(session, ride_id, cutoff + TICK) is None
        assert read_detour_snapshot(session, ride_id) is None


def test_policy_round_trip_during_catalog_read_makes_observation_unbound(scheduled_candidate, monkeypatch):
    ride_id, _, cutoff, observation, policy_a = scheduled_candidate
    config_b = _other_policy(settings)
    catalog = geo.fresh_catalog

    def rotate_after_catalog_read(session):
        result = catalog(session)
        with Session(engine) as writer:
            writer.execute(text("SET LOCAL lock_timeout = '3s'"))
            policy_b = activate_scheduled_detour_policy(writer, config_b, expected_generation=policy_a[0])
            assert policy_b is not None
            writer.commit()
            new_a = activate_scheduled_detour_policy(writer, settings, expected_generation=policy_b[0])
            assert new_a is not None and new_a[1] == policy_a[1] and new_a[0] > policy_b[0]
            writer.commit()
        return result

    with Session(engine) as session:
        monkeypatch.setattr(geo, "fresh_catalog", rotate_after_catalog_read)
        refreshed = _record(session, ride_id, cutoff - TICK)
        assert refreshed is not None and refreshed.generation > observation.generation
        assert refreshed.policy_generation is None and refreshed.members == observation.members
        session.commit()
        assert _seal(session, ride_id, cutoff + TICK) is None


def test_policy_activation_rollback_keeps_the_existing_evidence_valid(scheduled_candidate):
    ride_id, _, cutoff, observation, policy_a = scheduled_candidate
    with Session(engine) as session:
        attempted = activate_scheduled_detour_policy(session, _other_policy(settings), expected_generation=policy_a[0])
        assert attempted is not None and attempted != policy_a
        session.rollback()
        assert active_scheduled_policy(session) == policy_a
        assert read_detour_observation(session, ride_id) == observation
        assert _seal(session, ride_id, cutoff).members == observation.members


@pytest.mark.parametrize("commit_first", [False, True])
def test_parallel_seals_wait_for_one_committed_snapshot(scheduled_candidate, commit_first):
    ride_id, _, cutoff, observation, _ = scheduled_candidate
    delayed_pid = Queue()

    def seal_second():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            delayed_pid.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            result = _seal(session, ride_id, cutoff + 2 * TICK)
            session.commit()
            return result

    with ThreadPoolExecutor(max_workers=1) as workers, Session(engine) as first_session:
        holder_pid = first_session.execute(text("SELECT pg_backend_pid()")).scalar_one()
        first = _seal(first_session, ride_id, cutoff + TICK)
        assert first is not None
        waiting = workers.submit(seal_second)
        try:
            _wait_for_pg_lock(first_session, holder_pid, delayed_pid.get(timeout=5), waiting)
            first_session.commit() if commit_first else first_session.rollback()
        finally:
            first_session.rollback()
        second = waiting.result(timeout=10)

    if commit_first:
        assert second == first
    else:
        assert second is not None and second.captured_at == cutoff + 2 * TICK
    with Session(engine) as session:
        assert read_detour_snapshot(session, ride_id) == second
        assert second.members == observation.members
        assert session.exec(select(func.count()).select_from(DetourGroupSnapshot).where(
            DetourGroupSnapshot.ride_id == ride_id,
        )).one() == 1


def test_seal_detects_pre_cutoff_change_that_commits_while_waiting(scheduled_candidate):
    ride_id, booking_id, cutoff, observation, _ = scheduled_candidate
    delayed_pid = Queue()

    def seal_after_cutoff():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            delayed_pid.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return _seal(session, ride_id, cutoff + TICK)

    with ThreadPoolExecutor(max_workers=1) as workers, Session(engine) as writer:
        writer_pid = writer.execute(text("SELECT pg_backend_pid()")).scalar_one()
        writer.get(Booking, booking_id).status = BookingStatus.cancelled
        writer.flush()
        assert first_detour_observation_change(writer, ride_id) is not None
        writer.get(DetourGroupObservationChange, (ride_id, observation.generation)).first_change_at = cutoff - TICK
        writer.flush()
        waiting = workers.submit(seal_after_cutoff)
        try:
            _wait_for_pg_lock(writer, writer_pid, delayed_pid.get(timeout=5), waiting)
            writer.commit()
        finally:
            writer.rollback()
        assert waiting.result(timeout=10) is None

    with Session(engine) as session:
        assert first_detour_observation_change(session, ride_id) == cutoff - TICK
        assert read_detour_observation(session, ride_id) == observation
        assert read_detour_snapshot(session, ride_id) is None


def test_observation_and_scheduled_seal_default_to_the_database_clock(approved_group, monkeypatch):
    from app import rideshare_detour_observation

    _, _, ride_id, _, _, cutoff = approved_group
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_observation_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_seal_enabled", True)
    monkeypatch.setattr(rideshare_detour_observation, "utcnow", lambda: cutoff + TICK)
    with Session(engine) as session:
        previous = session.get(DetourScheduledPolicy, 1).generation
        active = activate_scheduled_detour_policy(session, settings, expected_generation=previous)
        session.commit()
        assert active is not None
        before = session.execute(text("SELECT clock_timestamp() AT TIME ZONE 'UTC'")).scalar_one()
        ride = lock_detour_snapshot_ride(session, ride_id)
        candidate = record_detour_observation_under_ride_lock(session, ride, config=settings)
        after = session.execute(text("SELECT clock_timestamp() AT TIME ZONE 'UTC'")).scalar_one()
        assert before <= candidate.observed_at <= after < cutoff
        assert candidate.policy_generation == active[0]
        assert seal_observed_detour_group_under_ride_lock(session, ride, config=settings) is None
