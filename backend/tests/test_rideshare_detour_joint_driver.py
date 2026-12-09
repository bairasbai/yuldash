"""Exact driver consent, immutable receipts, and their PostgreSQL transaction boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from queue import Queue
from secrets import token_urlsafe
from time import monotonic, sleep

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import Session, select

import test_rideshare_detour_joint_passenger as passenger_tests
from app import rideshare_detour_joint_authority as authority
from app import rideshare_detour_joint_pending as pending
from app.db import engine
from app.models import Booking, BookingStatus, Ride
from app.rideshare_detour_cap_models import DetourCapReceipt
from app.rideshare_detour_joint_cap_models import JointDetourCapReceipt, PendingJointDetourCap
from app.rideshare_detour_joint_driver import (
    JointDetourDriverAnswer,
    JointDetourReceiptStatus,
    PreparedJointDetourDriverAnswer,
    prepare_joint_detour_driver_answer,
    read_joint_detour_receipt,
    store_joint_detour_driver_answer_under_locks,
)
from app.rideshare_detour_observation import detour_observation_time as database_now
from app.rideshare_detour_quote import detour_contribution_rubles
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_measurement import _intent, _measure, _transport
from test_rideshare_detour_joint_passenger import (
    _accept, _actor, _contend, _move_fixture_to_postgres_clock, _original_terms, _stored, _wait_on_holder,
)
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


joint_offer = passenger_tests.joint_offer


def _show_offer(case, intent=None):
    intent = _intent(case) if intent is None else intent
    transport, requests = _transport()
    measured = _measure(case, transport, intent=intent)
    assert measured is not None and len(requests) == 2
    with Session(engine) as session:
        offer = pending.offer_joint_detour_cap_under_locks(
            session, intent, _actor(session, case, "passenger"), measured, config=case.config,
        )
        assert offer is not None and offer.passenger_confirmed_at is None
        session.commit()
    return JointDetourDriverAnswer(intent, offer.offer_id, offer.maximum_rubles), measured


def _consent(case, answer):
    with Session(engine) as session:
        accepted = _accept(session, case, answer.offer_id, answer.maximum_rubles, intent=answer.intent)
        assert accepted is not None and accepted.passenger_confirmed_at is not None
        session.commit()
        return accepted


def _prepare(case, answer, transport, actor="driver"):
    return prepare_joint_detour_driver_answer(
        engine, answer, case.actors[actor]["id"], config=case.config, transport=transport,
    )


def _prepared(case, answer, *, visit=None, failure=None):
    transport, requests = _transport(visit=visit, failure=failure)
    prepared = _prepare(case, answer, transport)
    assert isinstance(prepared, PreparedJointDetourDriverAnswer) and len(requests) == 2
    assert (prepared.measured is None) is (failure == "timeout")
    return prepared


def _store(session, case, prepared, *, actor="driver"):
    return store_joint_detour_driver_answer_under_locks(
        session, prepared, _actor(session, case, actor), config=case.config,
    )


def _read_receipt(session, case, answer, actor="driver"):
    return read_joint_detour_receipt(session, answer.intent.booking_id, _actor(session, case, actor), answer.offer_id)


def _receipts(session, case):
    return session.exec(select(JointDetourCapReceipt).where(JointDetourCapReceipt.booking_id == case.booking_id)).all()


@postgres
def test_driver_measures_only_after_exact_passenger_consent_without_holding_booking_or_offer(joint_offer):
    case = joint_offer
    answer, _ = _show_offer(case)
    transport, requests = _transport()
    assert _prepare(case, answer, transport) is None
    _consent(case, answer)

    invalid = (
        replace(answer, maximum_rubles=answer.maximum_rubles + 1),
        replace(answer, maximum_rubles=True),
        replace(answer, offer_id=token_urlsafe(18)),
        replace(answer, intent=replace(answer.intent, pickup_proposal_id="other-proposal")),
        replace(answer, intent=replace(answer.intent, booking_id=case.neighbor_id)),
    )
    for wrong in invalid:
        assert _prepare(case, wrong, transport) is None
    for actor in ("passenger", "other"):
        with pytest.raises(HTTPException) as denied:
            _prepare(case, answer, transport, actor)
        assert denied.value.status_code == 403
    assert requests == []

    def prove_unlocked(_):
        with Session(engine) as session:
            assert session.exec(select(Ride.id).where(Ride.id == case.ride_id).with_for_update(nowait=True)).one() == case.ride_id
            assert session.exec(select(Booking.id).where(Booking.id == case.booking_id).with_for_update(nowait=True)).one() == case.booking_id
            assert session.exec(select(PendingJointDetourCap.id).where(
                PendingJointDetourCap.id == answer.offer_id,
            ).with_for_update(nowait=True)).one() == answer.offer_id

    prepared = _prepared(case, answer, visit=prove_unlocked)
    with Session(engine) as session:
        assert _store(session, case, prepared, actor="passenger") is None
        assert _receipts(session, case) == []
        assert _stored(session, case).id == answer.offer_id


@postgres
def test_driver_atomically_replaces_offer_with_one_receipt_and_preserves_prior_terms(joint_offer):
    case = joint_offer
    originals = _original_terms(case)
    answer, _ = _show_offer(case)
    case.clock[0] += timedelta(seconds=1)
    accepted = _consent(case, answer)
    prepared = _prepared(case, answer)
    case.clock[0] += timedelta(seconds=1)
    with Session(engine) as writer:
        offered = _stored(writer, case)
        source_ids = offered.pickup_receipt_offer_id, offered.dropoff_receipt_offer_id
        result = _store(writer, case, prepared)
        assert result == JointDetourReceiptStatus(
            answer.offer_id, answer.maximum_rubles, 1, 2,
            accepted.shown_at, accepted.expires_at, accepted.passenger_confirmed_at, case.clock[0],
        )
        assert _read_receipt(writer, case, answer) == result
        assert _stored(writer, case) is None
        with Session(engine) as observer:
            assert _receipts(observer, case) == []
            assert _stored(observer, case).passenger_confirmed_at == accepted.passenger_confirmed_at
        writer.rollback()

    with Session(engine) as writer:
        assert _receipts(writer, case) == [] and _stored(writer, case).id == answer.offer_id
        assert _store(writer, case, prepared) == result
        writer.commit()
    with Session(engine) as observer:
        receipt, = _receipts(observer, case)
        assert (receipt.pickup_receipt_offer_id, receipt.dropoff_receipt_offer_id) == source_ids
        assert _stored(observer, case) is None
        assert _read_receipt(observer, case, answer, "passenger") == result
    assert _original_terms(case) == originals


@postgres
def test_exact_driver_replay_remains_readable_after_expiry_close_and_disable_without_osrm(joint_offer):
    case = joint_offer
    answer, _ = _show_offer(case)
    accepted = _consent(case, answer)
    prepared = _prepared(case, answer)
    with Session(engine) as session:
        result = _store(session, case, prepared)
        assert result is not None
        session.commit()

    transport, requests = _transport()
    assert _prepare(case, answer, transport) == result
    case.clock[0] = accepted.expires_at + timedelta(seconds=1)
    case.config.rideshare_detour_joint_cap_enabled = False
    with Session(engine) as session:
        session.get(Booking, case.booking_id).status = BookingStatus.cancelled
        session.commit()

    assert _prepare(case, answer, transport) == result
    assert _prepare(case, replace(answer, maximum_rubles=answer.maximum_rubles + 1), transport) is None
    wrong_side = replace(answer.intent, dropoff_proposal_version=answer.intent.dropoff_proposal_version + 1)
    assert _prepare(case, replace(answer, intent=wrong_side), transport) is None
    assert _prepare(case, replace(answer, intent=replace(answer.intent, booking_id=case.neighbor_id)), transport) is None
    assert requests == []
    with Session(engine) as session:
        assert _store(session, case, prepared) == result
        assert _read_receipt(session, case, answer, "driver") == result
        assert _read_receipt(session, case, answer, "passenger") == result
        with pytest.raises(HTTPException) as denied:
            _read_receipt(session, case, answer, "other")
        assert denied.value.status_code == 403
        assert len(_receipts(session, case)) == 1


@postgres
def test_same_rounded_maximum_cannot_reuse_passenger_consent_for_a_different_road_fingerprint(joint_offer):
    case = joint_offer
    answer, originally_measured = _show_offer(case)
    consent = _consent(case, answer)
    original_transport, requests = _transport()

    def shortened_route(request):
        payload = original_transport.handle_request(request).json()
        route = payload["routes"][0]
        if len(route["legs"]) == 5:
            route["distance"] -= 1
            route["legs"][3]["distance"] -= 1
            route["legs"][3]["steps"][0]["distance"] -= 1
        return httpx.Response(200, json=payload)

    changed = _prepare(case, answer, httpx.MockTransport(shortened_route))
    assert isinstance(changed, PreparedJointDetourDriverAnswer) and len(requests) == 2
    assert changed.measured is not None
    road = changed.measured.road
    assert road.measurement.extra_meters == originally_measured.road.measurement.extra_meters - 1
    assert road.route_fingerprint != originally_measured.road.route_fingerprint
    assert detour_contribution_rubles(road.measurement, rubles_per_km=changed.measured.policy.rate.rubles_per_km) == answer.maximum_rubles
    with Session(engine) as session:
        assert _store(session, case, changed) is None
        assert _receipts(session, case) == []
        assert _stored(session, case).passenger_confirmed_at == consent.passenger_confirmed_at


@postgres
@pytest.mark.parametrize("second_failure", [None, "timeout"])
def test_two_driver_confirmations_replay_one_receipt_after_a_real_lock_wait(joint_offer, second_failure):
    case = joint_offer
    answer, _ = _show_offer(case)
    consent = _consent(case, answer)
    first = _prepared(case, answer)
    retry = _prepared(case, answer, failure=second_failure)
    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        saved = _store(holder, case, first)
        assert saved is not None
        second = pool.submit(_contend, waiting, lambda session: _store(session, case, retry))
        try:
            _wait_on_holder(holder, holder_pid, waiting, second)
            case.clock[0] = consent.expires_at
            case.config.rideshare_detour_joint_cap_enabled = False
            holder.commit()
        finally:
            holder.rollback()
        assert second.result(timeout=5) == saved
    with Session(engine) as session:
        assert _read_receipt(session, case, answer) == saved
        assert len(_receipts(session, case)) == 1 and _stored(session, case) is None


@postgres
def test_replacing_one_side_requires_new_consent_and_keeps_the_previous_receipt_historical(joint_offer):
    case = joint_offer
    original, measured = _show_offer(case)
    _consent(case, original)
    prepared = _prepared(case, original)
    pickup_id = "replacement-pickup"
    with Session(engine) as session:
        first = _store(session, case, prepared)
        assert first is not None
        assert pending.offer_joint_detour_cap_under_locks(
            session, original.intent, _actor(session, case, "passenger"), measured, config=case.config,
        ) is None
        session.commit()

    with Session(engine) as session:
        booking = session.get(Booking, case.booking_id)
        proposal_version = booking.meet_version + 1
        booking.meet_version = proposal_version + 1
        agreements = json.loads(booking.detour_agreements_json)
        agreements["pickup"].update(proposal_id=pickup_id, proposal_version=proposal_version)
        booking.detour_agreements_json = json.dumps(agreements)
        old_pickup = session.get(DetourCapReceipt, (case.booking_id, "pickup", original.intent.pickup_proposal_version))
        session.add(DetourCapReceipt(**(old_pickup.model_dump() | {
            "offer_id": token_urlsafe(18), "proposal_id": pickup_id, "proposal_version": proposal_version,
        })))
        session.commit()

    replacement_intent = replace(original.intent, pickup_proposal_id=pickup_id, pickup_proposal_version=proposal_version)
    replacement, _ = _show_offer(case, replacement_intent)
    assert replacement.offer_id != original.offer_id and replacement.maximum_rubles == original.maximum_rubles
    transport, requests = _transport()
    assert _prepare(case, replacement, transport) is None
    assert _prepare(case, replace(original, intent=replacement_intent), transport) is None
    assert _prepare(case, original, transport) == first and requests == []
    _consent(case, replacement)
    new_confirmation = _prepared(case, replacement)
    with Session(engine) as session:
        second = _store(session, case, new_confirmation)
        assert second is not None and second.pickup_proposal_version == proposal_version
        assert _read_receipt(session, case, original, "passenger") == first
        assert _read_receipt(session, case, replacement, "passenger") == second
        assert {row.offer_id for row in _receipts(session, case)} == {original.offer_id, replacement.offer_id}
        session.commit()


@postgres
def test_driver_checks_postgresql_clock_after_pending_lock_wait_at_cutoff(joint_offer, monkeypatch):
    # The passenger lease already covers normal expiry. Here the driver's final transaction waits across the real cutoff.
    case = joint_offer
    monkeypatch.setattr(authority, "detour_observation_time", database_now)
    monkeypatch.setattr(pending, "detour_observation_time", database_now)
    _move_fixture_to_postgres_clock(case)
    with Session(engine) as session:
        ride = session.get(Ride, case.ride_id)
        ride.depart_at -= timedelta(minutes=2) - timedelta(seconds=7)
        session.commit()
    answer, measured = _show_offer(case)
    accepted = _consent(case, answer)
    assert accepted.expires_at == measured.evidence.cutoff_at
    prepared = _prepared(case, answer)
    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert holder.exec(select(PendingJointDetourCap.id).where(
            PendingJointDetourCap.id == answer.offer_id,
        ).with_for_update()).one() == answer.offer_id
        late = pool.submit(_contend, waiting, lambda session: _store(session, case, prepared))
        try:
            _wait_on_holder(holder, holder_pid, waiting, late, expires_at=accepted.expires_at)
            deadline = monotonic() + 8
            while database_now(holder) < accepted.expires_at:
                assert monotonic() < deadline, "The PostgreSQL clock did not reach the cutoff"
                sleep(0.02)
        finally:
            holder.rollback()
        assert late.result(timeout=5) is None
    with Session(engine) as session:
        assert _receipts(session, case) == []
        assert _stored(session, case).id == answer.offer_id
