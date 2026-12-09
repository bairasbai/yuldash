"""Recheck a shared OSRM measurement with real PostgreSQL row locks."""

import json
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from sqlmodel import Session, select

from app import rideshare_detour, rideshare_detour_shared_measurement as shared_measurement
from app.config import Settings, settings
from app.db import engine
from app.models import Booking, BookingStatus, PickupPoint, Ride, RideStatus
from app.rideshare_detour_observation import record_detour_observation_under_ride_lock
from app.rideshare_detour_scheduled_policy import activate_scheduled_detour_policy
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride, read_detour_snapshot
from app.rideshare_detour_snapshot_models import DetourScheduledPolicy
from test_rideshare_detour_departure_snapshot import approved_group, measured_trip, trip  # noqa: F401
from test_rideshare_detour_measurement_answer import ANCHORS
from test_rideshare_detour_osrm import _reply


postgres = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires migrated PostgreSQL")


@pytest.fixture
def shared_case(request, monkeypatch):
    _, _, rid, bid, landmark_id, cutoff = request.getfixturevalue("approved_group")
    assert not settings.rideshare_detour_shared_measurement_enabled
    axes = json.loads(settings.rideshare_detour_address_axes)
    slot, = axes[0]["slots"]
    branch, = slot["shared_branches"]
    axes[0]["shared_visit_orders"] = [{
        "edge": slot["edge"],
        "branch_id": branch["id"],
        "forward_landmark_ids": [landmark_id],
        "reverse_landmark_ids": [landmark_id],
    }]
    config = settings.model_copy(update={
        "rideshare_detour_address_axes": json.dumps(axes, ensure_ascii=False),
        "rideshare_detour_scheduled_observation_enabled": True,
        "rideshare_detour_shared_measurement_enabled": True,
    })
    with Session(engine) as session:
        generation = session.get(DetourScheduledPolicy, 1).generation
        assert activate_scheduled_detour_policy(session, config, expected_generation=generation)
        booking = session.get(Booking, bid)
        proof = rideshare_detour.agreements(booking)["pickup"]["shared_branch"]
        pickup_pin = (booking.meet_lat, booking.meet_lng)
        session.commit()
    clock = [cutoff - timedelta(minutes=15)]
    monkeypatch.setattr(shared_measurement, "detour_observation_time", lambda _: clock[0])
    return rid, bid, landmark_id, cutoff, config, (proof["branch_id"], proof["route_fingerprint"], proof["passage"]), pickup_pin, clock


def _transport(pickup_pin, *, update=lambda: None, failure=False, moved_graph=False):
    calls = []
    baseline = _reply(ANCHORS, (400, 1500, 400), (40, 90, 30))
    via = _reply((*ANCHORS[:2], pickup_pin, *ANCHORS[2:]), (400, 1200, 1350, 400), (40, 70, 75, 30))
    if moved_graph:
        via["data_version"] = "another-graph"

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            update()
        if failure and len(calls) == 2:
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        return httpx.Response(200, json=baseline if len(calls) % 2 else via)

    return httpx.MockTransport(respond), calls


def test_shared_measurement_defaults_to_off():
    assert not Settings(_env_file=None).rideshare_detour_shared_measurement_enabled

    class ClientUnused(httpx.BaseTransport):
        def handle_request(self, request):
            pytest.fail("a disabled operation must not contact OSRM")

    assert shared_measurement.measure_current_shared_detour(
        engine, 1, ("east", "a" * 64, 2), config=Settings(_env_file=None), transport=ClientUnused(),
    ) is None


@postgres
def test_shared_measurement_releases_locks_and_rechecks_exact_inputs(shared_case):
    rid, bid, landmark_id, _, config, passage, pin, clock = shared_case
    writable = []

    def updates_while_routing():
        with Session(engine) as session:
            assert session.exec(select(Ride).where(Ride.id == rid).with_for_update(nowait=True)).one().id == rid
            booking = session.exec(select(Booking).where(Booking.id == bid).with_for_update(nowait=True)).one()
            assert session.exec(select(PickupPoint).where(PickupPoint.id == landmark_id)
                                .with_for_update(nowait=True)).one().id == landmark_id
            assert session.exec(select(DetourScheduledPolicy).with_for_update(nowait=True)).one().id == 1
            booking.meet_note = "Синтетическая заметка"
            session.commit()
        writable.append(True)
        clock[0] += timedelta(seconds=1)

    transport, calls = _transport(pin, update=updates_while_routing)
    result = shared_measurement.measure_current_shared_detour(engine, rid, passage, config=config, transport=transport)
    assert len(calls) == 2 and writable == [True]
    assert result.checked_at == clock[0]
    assert result.request.landmark_ids == (landmark_id,)
    assert [(member.booking_id, member.traveler_count) for member in result.request.members] == [(bid, 1)]
    assert result.road.measurement.extra_meters == Decimal(1050)
    assert result.road.measurement.extra_seconds == Decimal(55)
    assert str(pin[0]) not in repr(result)
    with Session(engine) as session:
        assert read_detour_snapshot(session, rid) is None


@postgres
@pytest.mark.parametrize("change", ["travelers", "cancel_booking", "cancel_ride", "resident_reference", "policy", "limit", "flag", "cutoff"])
def test_shared_measurement_rejects_change_while_the_network_is_open(shared_case, change):
    rid, bid, landmark_id, cutoff, config, passage, pin, clock = shared_case

    def updates_while_routing():
        if change == "limit":
            config.rideshare_detour_address_limit_seconds = 1900
        elif change == "flag":
            config.rideshare_detour_shared_measurement_enabled = False
        elif change == "cutoff":
            clock[0] = cutoff
        else:
            with Session(engine) as session:
                if change == "travelers":
                    booking = session.get(Booking, bid)
                    booking.seats = 2
                    booking.traveler_count = 2
                elif change == "cancel_booking":
                    session.get(Booking, bid).status = BookingStatus.cancelled
                elif change == "cancel_ride":
                    session.get(Ride, rid).status = RideStatus.cancelled
                elif change == "resident_reference":
                    # Mutate and restore the curated coordinate in one committed transaction.
                    point = session.get(PickupPoint, landmark_id)
                    old = point.lat
                    point.lat = old + 0.001
                    session.flush()
                    point.lat = old
                elif change == "policy":
                    # Equivalent settings with a different fingerprint, then back to the earlier settings.
                    changed = config.model_copy(update={
                        "rideshare_detour_address_axes": config.rideshare_detour_address_axes + " ",
                    })
                    current = session.get(DetourScheduledPolicy, 1).generation
                    other = activate_scheduled_detour_policy(session, changed, expected_generation=current)
                    assert other and other[0] > current
                    restored = activate_scheduled_detour_policy(session, config, expected_generation=other[0])
                    assert restored and restored[0] > other[0]
                session.commit()

    transport, calls = _transport(pin, update=updates_while_routing)
    assert shared_measurement.measure_current_shared_detour(
        engine, rid, passage, config=config, transport=transport,
    ) is None
    assert len(calls) == 2


@postgres
def test_expired_original_schedule_blocks_router_even_after_postponement(shared_case):
    rid, _, _, cutoff, config, passage, pin, clock = shared_case
    with Session(engine) as session:
        ride = lock_detour_snapshot_ride(session, rid)
        assert record_detour_observation_under_ride_lock(session, ride, config=config, clock=lambda: clock[0])
        ride.depart_at += timedelta(hours=3)
        session.commit()
    clock[0] = cutoff
    transport, calls = _transport(pin)
    assert shared_measurement.measure_current_shared_detour(
        engine, rid, passage, config=config, transport=transport,
    ) is None
    assert not calls


@postgres
def test_router_timeout_and_version_mismatch_can_retry_with_fresh_inputs(shared_case):
    rid, _, _, _, config, passage, pin, _ = shared_case
    for mode in ({"failure": True}, {"moved_graph": True}, {}):
        transport, calls = _transport(pin, **mode)
        result = shared_measurement.measure_current_shared_detour(
            engine, rid, passage, config=config, transport=transport,
        )
        assert (result is None) is bool(mode)
        assert len(calls) == 2
