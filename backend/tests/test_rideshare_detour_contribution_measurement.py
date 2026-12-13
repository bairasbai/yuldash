"""Check group contribution evidence on an isolated PostgreSQL database."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue

import httpx
import pytest
from fastapi import Response
from sqlalchemy import text
from sqlmodel import Session, select

from app import geo, rideshare_detour, rideshare_detour_contribution_measurement, rideshare_detour_shared_measurement
from app import rideshare_detour_contribution_observation, rideshare_detour_contribution_scheduler
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, RideStatus, User
from app.ride_departure import prepare_departure_under_ride_lock
from app.routers.meeting import detour_state
from app.rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from app.rideshare_detour_contribution_observation import store_detour_contribution_observation
from app.rideshare_detour_contribution_measurement import (
    measure_detour_contribution, recheck_detour_contribution_under_locks,
)
from app.rideshare_detour_group import _passage_key
from app.rideshare_detour_observation import record_detour_observation_under_ride_lock
from app.rideshare_detour_scheduled_policy import active_scheduled_policy, activate_scheduled_detour_policy
from app.rideshare_detour_scheduled_seal import seal_observed_detour_group_under_ride_lock
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride, read_detour_snapshot
from app.rideshare_detour_snapshot_models import DetourGroupSnapshotMember, DetourReferenceRevision
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import _consent, _prepared, _show_offer, _store, joint_offer  # noqa: F401
from test_rideshare_detour_joint_measurement import _transport
from test_rideshare_detour_joint_passenger import _contend, _original_terms, _wait_on_holder
from test_rideshare_detour_route import B, B_IN_DISTRICT, axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


@pytest.fixture
def contribution_case(joint_offer, monkeypatch):  # noqa: F811
    case = joint_offer
    case.config.rideshare_detour_contribution_observation_enabled = True
    case.config.rideshare_detour_scheduled_observation_enabled = True
    case.config.rideshare_detour_scheduled_seal_enabled = True
    case.config.rideshare_detour_early_departure_snapshot_enabled = True

    def clock(_session):
        return case.clock[0]

    # Early departure reads the cached catalog. Use the same synthetic destinations as measurement.
    monkeypatch.setattr(geo, "_entry", lambda session: geo.fresh_catalog(session))
    monkeypatch.setattr(rideshare_detour_contribution_observation, "detour_observation_time", clock)
    monkeypatch.setattr(rideshare_detour_contribution_scheduler, "detour_observation_time", clock)
    monkeypatch.setattr(rideshare_detour_shared_measurement, "detour_observation_time", clock)
    monkeypatch.setattr(rideshare_detour_contribution_measurement, "detour_observation_time", clock)
    with Session(engine) as session:
        terms = rideshare_detour.agreements(session.get(Booking, case.booking_id))
        case.passage = _passage_key(terms["pickup"]["shared_branch"])
        assert case.passage is not None
    return case


def _set_minimum(case, minimum, *, junction_stop=None, junction_point=None):
    axes = json.loads(case.config.rideshare_detour_address_axes)
    axis_config, = axes
    order, = axis_config["shared_visit_orders"]
    assert order["branch_id"] == case.passage[0]
    order["minimum_travelers"] = minimum
    order["junction_stop"] = junction_stop
    if junction_point is not None:
        anchor, = (item for item in axis_config["anchors"] if item["place"] == junction_stop)
        anchor["point"] = list(junction_point)
    case.config.rideshare_detour_address_axes = json.dumps(axes)
    with Session(engine) as session, session.begin():
        generation, _ = active_scheduled_policy(session)
        assert activate_scheduled_detour_policy(session, case.config, expected_generation=generation)


def _confirm(case):
    answer, _ = _show_offer(case)
    _consent(case, answer)
    prepared = _prepared(case, answer)
    with Session(engine) as session:
        receipt = _store(session, case, prepared)
        assert receipt is not None
        session.commit()
    case.clock[0] += timedelta(seconds=1)
    return receipt


def _measure(case, transport):
    return measure_detour_contribution(engine, case.ride_id, case.passage, config=case.config, transport=transport)


@postgres
def test_joint_receipt_is_the_only_whole_booking_maximum_for_two_agreed_sides(contribution_case):
    case = contribution_case
    original = _original_terms(case)
    transport, calls = _transport()
    assert _measure(case, transport) is None
    assert not calls
    receipt = _confirm(case)

    def assert_network_takes_no_locks(_count):
        with Session(engine) as other:
            other.connection().exec_driver_sql("SET LOCAL lock_timeout = '250ms'")
            other.execute(text("SELECT id FROM ride WHERE id = :id FOR UPDATE"), {"id": case.ride_id})
            other.execute(text("SELECT id FROM booking WHERE id = :id FOR UPDATE"), {"id": case.booking_id})

    transport, calls = _transport(visit=assert_network_takes_no_locks)
    measured = _measure(case, transport)
    assert measured is not None and len(calls) == 2
    with Session(engine) as session:
        valid, quote = recheck_detour_contribution_under_locks(session, measured, config=case.config)
        pledge, = valid.pledges
        assert pledge.booking_id == case.booking_id
        assert pledge.travelers == 2
        assert pledge.pickup.proposal_version == 1 and pledge.dropoff.proposal_version == 2
        assert pledge.cap_offer_id == receipt.offer_id
        assert pledge.maximum_rubles == receipt.maximum_rubles == 10
        assert quote.total_rubles == 10 and quote.shares_rubles == {case.booking_id: 10}
    assert _original_terms(case) == original


@postgres
@pytest.mark.parametrize("change", ["pickup", "dropoff", "rate", "cutoff", "off", "minimum", "junction", "junction_point"])
def test_group_evidence_is_rechecked_after_measurement(contribution_case, change):
    case = contribution_case
    if change in {"junction", "junction_point"}:
        _set_minimum(case, 2, junction_stop=B_IN_DISTRICT)
    _confirm(case)
    transport, calls = _transport()
    observed = _measure(case, transport)
    assert observed is not None and len(calls) == 2

    if change in {"pickup", "dropoff"}:
        with Session(engine) as writer:
            booking = writer.get(Booking, case.booking_id)
            terms = rideshare_detour.agreements(booking)
            terms[change]["proposal_id"] = "fresh-agreement-" + change
            booking.detour_agreements_json = json.dumps(terms)
            writer.add(booking)
            writer.commit()
    elif change == "rate":
        case.config.rideshare_detour_cap_rate_generation += 1
    elif change == "minimum":
        _set_minimum(case, 2)
    elif change == "junction":
        _set_minimum(case, 2, junction_stop="Гамма")
    elif change == "junction_point":
        _set_minimum(case, 2, junction_stop=B_IN_DISTRICT, junction_point=(B[0] + 0.001, B[1]))
    elif change == "cutoff":
        case.clock[0] = observed.capture.cutoff_at
    else:
        case.config.rideshare_detour_contribution_observation_enabled = False

    with Session(engine) as session:
        assert recheck_detour_contribution_under_locks(session, observed, config=case.config) is None


@postgres
def test_disabled_observation_does_not_measure(contribution_case):
    case = contribution_case
    _confirm(case)
    case.config.rideshare_detour_contribution_observation_enabled = False
    transport, calls = _transport()
    assert _measure(case, transport) is None
    assert not calls


def _record_composition(case):
    with Session(engine) as session, session.begin():
        ride = lock_detour_snapshot_ride(session, case.ride_id)
        assert ride is not None
        observed = record_detour_observation_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
        assert observed is not None and observed.changes_tracked
        return observed


@postgres
@pytest.mark.parametrize("reason", ["scheduled", "early_departure"])
def test_detour_contribution_is_fixed_with_snapshot_and_never_repriced(contribution_case, reason):
    case = contribution_case
    original = _original_terms(case)
    _set_minimum(case, 3, junction_stop=B_IN_DISTRICT)
    _confirm(case)
    _record_composition(case)
    transport, _ = _transport()
    measured = _measure(case, transport)
    assert measured is not None
    with Session(engine) as session, session.begin():
        stored = store_detour_contribution_observation(session, measured, config=case.config)
        assert stored is not None and stored.fixed_at is None
        assert stored.member_count == 1 and stored.total_rubles == 10 and stored.split_available
        junction = stored.junction_proof_json
        assert json.loads(junction) == {"place": geo.fold("Бета"), "district": geo.fold("Первый"), "point": list(B)}
        assert str(B[0]) not in repr(stored)
        identifier = stored.id
        first_seen = stored.observed_at
        fingerprint = stored.proof_fingerprint
        saved = session.get(DetourContributionObservationMember, (identifier, case.booking_id))
        assert saved is not None and saved.amount_rubles == 10
        assert saved.traveler_count == 2 and saved.pickup_proposal_version == 1 and saved.dropoff_proposal_version == 2

    case.clock[0] += timedelta(seconds=1)
    with Session(engine) as session, session.begin():
        repeated = store_detour_contribution_observation(session, measured, config=case.config)
        assert repeated is not None and repeated.proof_fingerprint == fingerprint and repeated.observed_at == first_seen

    if reason == "scheduled":
        case.clock[0] = measured.capture.cutoff_at + timedelta(seconds=1)
    with Session(engine) as session, session.begin():
        ride = lock_detour_snapshot_ride(session, case.ride_id)
        assert ride is not None
        if reason == "scheduled":
            assert seal_observed_detour_group_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
        else:
            departed_at, _ = prepare_departure_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
            snapshot = read_detour_snapshot(session, case.ride_id)
            assert snapshot is not None and snapshot.reason == "early_departure"
            assert [(member.booking_id, member.traveler_count) for member in snapshot.members] == [(case.booking_id, 2)]
            ride.actual_departed_at = departed_at

    with Session(engine) as session:
        result = session.get(DetourContributionObservation, identifier)
        assert result.fixed_at == case.clock[0] and result.fixed_reason == reason
        assert result.proof_fingerprint == fingerprint and result.total_rubles == 10
        assert result.confirmed_travelers == 2 and result.minimum_travelers == 3
        assert result.junction_proof_json == junction
        assert store_detour_contribution_observation(session, measured, config=case.config) is None
    assert _original_terms(case) == original


@postgres
@pytest.mark.parametrize("has_junction", [False, True])
def test_scheduler_reads_and_persists_the_group_without_repeating_a_verified_observation(
    contribution_case, monkeypatch, has_junction,
):
    case = contribution_case
    # Metadata-based test startup does not seed the cursor created by the contribution migration.
    with Session(engine) as session, session.begin():
        session.execute(text(
            "INSERT INTO detourschedulercursor (stage, after_ride_id) VALUES ('price', 0) ON CONFLICT DO NOTHING"
        ))
    if has_junction:
        _set_minimum(case, None, junction_stop=B_IN_DISTRICT)
    _confirm(case)
    _record_composition(case)
    transport, calls = _transport()

    def local_measure(db, ride_id, passage, *, config):
        return measure_detour_contribution(db, ride_id, passage, config=config, transport=transport)

    monkeypatch.setattr(rideshare_detour_contribution_scheduler, "measure_detour_contribution", local_measure)
    rideshare_detour_contribution_scheduler.observe_group_contributions_due(engine, config=case.config)
    assert len(calls) == 2
    with Session(engine) as session:
        price = session.exec(select(DetourContributionObservation).where(
            DetourContributionObservation.ride_id == case.ride_id,
        )).one()
        assert price.total_rubles == 10 and price.split_available and price.fixed_at is None
        assert price.confirmed_travelers == 2 and price.minimum_travelers is None
        identifier = price.id
        price.confirmed_travelers = None
        price.proof_fingerprint = "e" * 64
        session.commit()
    rideshare_detour_contribution_scheduler.observe_group_contributions_due(engine, config=case.config)
    assert len(calls) == 4
    with Session(engine) as session:
        refreshed = session.get(DetourContributionObservation, identifier)
        assert refreshed.confirmed_travelers == 2 and refreshed.minimum_travelers is None
        assert refreshed.junction_checked and bool(refreshed.junction_proof_json) == has_junction
        refreshed.junction_checked = False
        refreshed.junction_proof_json = None
        refreshed.proof_fingerprint = "e" * 64
        session.commit()

    rideshare_detour_contribution_scheduler.observe_group_contributions_due(engine, config=case.config)
    expected_calls = 6 if has_junction else 4
    assert len(calls) == expected_calls
    with Session(engine) as session:
        refreshed = session.get(DetourContributionObservation, identifier)
        assert refreshed.junction_checked == has_junction and bool(refreshed.junction_proof_json) == has_junction
    rideshare_detour_contribution_scheduler.observe_group_contributions_due(engine, config=case.config)
    assert len(calls) == expected_calls


@postgres
@pytest.mark.parametrize("minimum", [1, 2, 3])
def test_group_minimum_and_confirmed_people_are_stored_separately(contribution_case, minimum):
    case = contribution_case
    _set_minimum(case, minimum)
    _confirm(case)
    _record_composition(case)
    transport, _ = _transport()
    measured = _measure(case, transport)
    assert measured is not None and measured.capture.request.minimum_travelers == minimum
    with Session(engine) as session, session.begin():
        price = store_detour_contribution_observation(session, measured, config=case.config)
        assert price is not None and price.fixed_at is None and price.split_available
        assert price.member_count == 1 and price.confirmed_travelers == 2 and price.minimum_travelers == minimum
        assert price.junction_proof_json is None


@postgres
def test_price_above_agreed_limits_keeps_every_amount_pending(contribution_case):
    case = contribution_case
    original = _original_terms(case)
    _confirm(case)
    _record_composition(case)
    transport, _ = _transport()

    def more_expensive_road(request):
        response = transport.handle_request(request)
        payload = response.json()
        route = payload["routes"][0]
        if len(route["legs"]) == 5:
            route["distance"] += 1000
            route["legs"][3]["distance"] += 1000
            route["legs"][3]["steps"][0]["distance"] += 1000
        return httpx.Response(200, json=payload)

    measured = _measure(case, httpx.MockTransport(more_expensive_road))
    assert measured is not None
    with Session(engine) as session, session.begin():
        price = store_detour_contribution_observation(session, measured, config=case.config)
        assert price is not None and price.total_rubles == 20 and not price.split_available
        member = session.get(DetourContributionObservationMember, (price.id, case.booking_id))
        assert member.maximum_rubles == 10 and member.amount_rubles is None
    assert _original_terms(case) == original


@postgres
def test_concurrent_price_observers_preserve_one_exact_row(contribution_case):
    case = contribution_case
    _confirm(case)
    _record_composition(case)
    transport, _ = _transport()
    measured = _measure(case, transport)
    assert measured is not None

    def store(session):
        result = store_detour_contribution_observation(session, measured, config=case.config)
        return None if result is None else (result.id, result.observed_at, result.proof_fingerprint)

    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        first = store(holder)
        assert first is not None
        late = pool.submit(_contend, waiting, store)
        try:
            _wait_on_holder(holder, pid, waiting, late)
            case.clock[0] += timedelta(seconds=1)
            holder.commit()
        finally:
            holder.rollback()
        assert late.result(timeout=5) == first

    with Session(engine) as session:
        stored = session.exec(select(DetourContributionObservation).where(
            DetourContributionObservation.ride_id == case.ride_id,
        )).all()
        assert len(stored) == 1 and stored[0].id == first[0]


@postgres
def test_contribution_waiting_for_the_ride_lock_crosses_the_cutoff(contribution_case):
    case = contribution_case
    _confirm(case)
    _record_composition(case)
    transport, _ = _transport()
    measured = _measure(case, transport)
    assert measured is not None

    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert lock_detour_snapshot_ride(holder, case.ride_id) is not None
        late = pool.submit(_contend, waiting, lambda session: store_detour_contribution_observation(
            session, measured, config=case.config,
        ) is not None)
        try:
            _wait_on_holder(holder, pid, waiting, late)
            case.clock[0] = measured.capture.cutoff_at
            holder.commit()
        finally:
            holder.rollback()
        assert late.result(timeout=5) is False

    with Session(engine) as session:
        assert not session.exec(select(DetourContributionObservation).where(
            DetourContributionObservation.ride_id == case.ride_id,
        )).all()


@postgres
@pytest.mark.parametrize("first_reason", ["scheduled", "early_departure"])
def test_scheduled_seal_and_departure_keep_the_first_fixed_amount(contribution_case, first_reason):
    case = contribution_case
    _confirm(case)
    _record_composition(case)
    transport, _ = _transport()
    measured = _measure(case, transport)
    assert measured is not None
    with Session(engine) as session, session.begin():
        price = store_detour_contribution_observation(session, measured, config=case.config)
        assert price is not None
        identifier = price.id

    cutoff = measured.capture.cutoff_at
    case.clock[0] = cutoff - timedelta(seconds=1) if first_reason == "early_departure" else cutoff + timedelta(seconds=1)
    first_time = case.clock[0]

    def seal(session, reason):
        ride = lock_detour_snapshot_ride(session, case.ride_id)
        assert ride is not None
        if reason == "scheduled":
            seal_observed_detour_group_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
        else:
            departed_at, _ = prepare_departure_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
            ride.actual_departed_at = departed_at
        row = session.get(DetourContributionObservation, identifier, populate_existing=True)
        return row.fixed_at, row.fixed_reason, row.total_rubles

    later = "early_departure" if first_reason == "scheduled" else "scheduled"
    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert seal(holder, first_reason) == (first_time, first_reason, 10)
        retry = pool.submit(_contend, waiting, lambda session: seal(session, later))
        try:
            _wait_on_holder(holder, pid, waiting, retry)
            case.clock[0] = cutoff + timedelta(seconds=2)
            holder.commit()
        finally:
            holder.rollback()
        assert retry.result(timeout=5) == (first_time, first_reason, 10)


def _sealed_for_reader(case, monkeypatch, minimum, *, junction_stop=None):
    if minimum is not None:
        _set_minimum(case, minimum, junction_stop=junction_stop)
    _confirm(case)
    _record_composition(case)
    transport, _ = _transport()
    measured = _measure(case, transport)
    assert measured is not None
    with Session(engine) as session, session.begin():
        price = store_detour_contribution_observation(session, measured, config=case.config)
        assert price is not None
        identifier = price.id
    case.clock[0] = measured.capture.cutoff_at + timedelta(seconds=1)
    with Session(engine) as session, session.begin():
        ride = lock_detour_snapshot_ride(session, case.ride_id)
        assert seal_observed_detour_group_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
    monkeypatch.setattr(settings, "rideshare_detour_contribution_observation_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_contribution_read_enabled", True)
    for key in (
        "rideshare_booking_policy_v52", "rideshare_detour_agreement_enabled", "rideshare_detour_address_measurement_enabled",
        "rideshare_detour_address_axes", "rideshare_detour_address_limit_seconds", "rideshare_detour_osrm_enabled",
        "rideshare_detour_osrm_url", "rideshare_detour_osrm_max_snap_meters",
    ):
        monkeypatch.setattr(settings, key, getattr(case.config, key))
    return identifier


def _query_contribution(client, case, role="passenger"):
    auth = case.actors[role]["auth"] if role else {}
    return client.get(f"/bookings/{case.booking_id}/detour", headers=auth)


@postgres
@pytest.mark.parametrize(("minimum", "status", "split", "share"), [
    (None, "unknown", True, None),
    (3, "shortfall", True, None),
    (2, "met", True, 10),
    (1, "met", False, None),
])
def test_contribution_is_private_and_display_amount_requires_a_met_minimum(
    client, contribution_case, monkeypatch, minimum, status, split, share,
):
    case = contribution_case
    original = _original_terms(case)
    identifier = _sealed_for_reader(case, monkeypatch, minimum, junction_stop=B_IN_DISTRICT)
    if not split:
        with Session(engine) as session, session.begin():
            price = session.get(DetourContributionObservation, identifier)
            price.split_available = False
            entry = session.get(DetourContributionObservationMember, (identifier, case.booking_id))
            entry.amount_rubles = None

    expected = [{
        "sides": ["pickup", "dropoff"], "confirmed_travelers": 2, "minimum_travelers": minimum,
        "minimum_status": status, "total_rubles": 10, "maximum_rubles": 10,
        "split_available": split, "share_rubles": share,
    }]
    for role in ("passenger", "driver"):
        response = _query_contribution(client, case, role)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.json()["contributions"] == expected
        assert "junction" not in response.text and json.dumps(B, separators=(",", ":")) not in response.text
    assert _query_contribution(client, case, "other").status_code == 403
    assert _query_contribution(client, case, None).status_code == 401

    monkeypatch.setattr(settings, "rideshare_detour_contribution_read_enabled", False)
    legacy = _query_contribution(client, case)
    assert legacy.status_code == 200 and "contributions" not in legacy.json()
    assert _original_terms(case) == original


@postgres
@pytest.mark.parametrize("change", ["pickup_id", "dropoff_version", "snapshot", "departed", "legacy", "route"])
def test_contribution_hides_unavailable_evidence(client, contribution_case, monkeypatch, change):
    case = contribution_case
    identifier = _sealed_for_reader(case, monkeypatch, 2)
    assert _query_contribution(client, case).json()["contributions"]
    with Session(engine) as session, session.begin():
        if change in ("pickup_id", "dropoff_version"):
            booking = session.get(Booking, case.booking_id)
            terms = rideshare_detour.agreements(booking)
            if change == "pickup_id":
                terms["pickup"]["proposal_id"] = "changed"
            else:
                terms["dropoff"]["proposal_version"] += 1
            booking.detour_agreements_json = json.dumps(terms)
        elif change == "snapshot":
            member = session.exec(select(DetourGroupSnapshotMember).where(
                DetourGroupSnapshotMember.booking_id == case.booking_id,
            )).one()
            session.delete(member)
        elif change == "legacy":
            proof = session.get(DetourContributionObservation, identifier)
            proof.minimum_travelers = None
            proof.confirmed_travelers = None
        elif change == "route":
            ride = session.get(Ride, case.ride_id)
            ride.waypoints = "Битә"
            ride.terms_version += 1
        else:
            session.get(Ride, case.ride_id).actual_departed_at = case.clock[0]
    response = _query_contribution(client, case)
    assert response.status_code == 200 and response.json()["contributions"] == []


@postgres
@pytest.mark.parametrize("terminal", ["cancelled_booking", "done_ride", "boarded"])
def test_contribution_does_not_offer_actions_after_its_active_phase(client, contribution_case, monkeypatch, terminal):
    case = contribution_case
    _sealed_for_reader(case, monkeypatch, 2)
    assert _query_contribution(client, case).json()["contributions"]
    with Session(engine) as session, session.begin():
        if terminal == "done_ride":
            session.get(Ride, case.ride_id).status = RideStatus.done
        else:
            booking = session.get(Booking, case.booking_id)
            if terminal == "cancelled_booking":
                booking.status = BookingStatus.cancelled
            else:
                booking.status = BookingStatus.onboard
                booking.onboard_at = case.clock[0]

    response = _query_contribution(client, case)
    if terminal == "cancelled_booking":
        assert response.status_code == 404 and "contributions" not in response.json()
    else:
        assert response.status_code == 200 and response.json()["contributions"] == []


@postgres
def test_cancelling_a_neighbour_does_not_recalculate_the_frozen_contribution(client, contribution_case, monkeypatch):
    case = contribution_case
    identifier = _sealed_for_reader(case, monkeypatch, 3)
    with Session(engine) as session, session.begin():
        price = session.get(DetourContributionObservation, identifier)
        price.member_count = 2
        price.confirmed_travelers = 3

        original = session.get(DetourContributionObservationMember, (identifier, case.booking_id))
        values = original.model_dump()
        values.update(booking_id=case.neighbor_id, traveler_count=1, amount_rubles=0)
        session.add(DetourContributionObservationMember(**values))

        sealed = session.exec(select(DetourGroupSnapshotMember).where(
            DetourGroupSnapshotMember.booking_id == case.booking_id,
        )).one()
        values = sealed.model_dump()
        values.update(booking_id=case.neighbor_id, traveler_count=1)
        session.add(DetourGroupSnapshotMember(**values))
    before = _query_contribution(client, case).json()["contributions"]
    assert len(before) == 1 and before[0]["confirmed_travelers"] == 3

    reply = client.post(f"/bookings/{case.neighbor_id}/cancel", headers=case.actors["other"]["auth"],
                        json={"reason": "plans_changed"})
    assert reply.status_code == 200 and reply.json()["status"] == "cancelled"
    with Session(engine) as session:
        assert session.get(Ride, case.ride_id).terms_version > session.get(DetourContributionObservation, identifier).ride_terms_version

    assert _query_contribution(client, case).json()["contributions"] == before


@postgres
@pytest.mark.parametrize("change", ["fresh_catalog", "revision"])
def test_fixed_amount_does_not_trust_an_outdated_geometry_after_seats_change(
    client, contribution_case, monkeypatch, change,
):
    case = contribution_case
    _sealed_for_reader(case, monkeypatch, 2)
    original = geo.fresh_catalog

    def replace_catalog(session):
        if change == "fresh_catalog":
            return {}
        value = original(session)
        with Session(engine) as writer, writer.begin():
            writer.get(DetourReferenceRevision, 1, with_for_update=True).revision += 1
        return value

    assert _query_contribution(client, case).json()["contributions"]
    with Session(engine) as session, session.begin():
        session.get(Ride, case.ride_id).terms_version += 1

    monkeypatch.setattr(geo, "_entry", original)
    monkeypatch.setattr(geo, "fresh_catalog", replace_catalog)
    assert _query_contribution(client, case).json()["contributions"] == []


@postgres
def test_contribution_http_read_waits_for_the_actual_departure(contribution_case, monkeypatch):
    case = contribution_case
    _sealed_for_reader(case, monkeypatch, 2)
    waiting = Queue()

    def read(session):
        user = session.get(User, case.actors["passenger"]["id"])
        return detour_state(case.booking_id, Response(), user, session)["contributions"]

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        ride = lock_detour_snapshot_ride(holder, case.ride_id)
        assert ride is not None
        request = pool.submit(_contend, waiting, read)
        try:
            _wait_on_holder(holder, pid, waiting, request)
            ride.actual_departed_at = case.clock[0]
            holder.commit()
        finally:
            holder.rollback()
        assert request.result(timeout=5) == []
