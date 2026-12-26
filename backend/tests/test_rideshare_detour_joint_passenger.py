"""Private display and exact passenger consent for the two-point maximum."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
from queue import Queue
from secrets import token_urlsafe
from time import monotonic, sleep

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import Session, select

from app import rideshare_detour_joint_authority as authority
from app import rideshare_detour_joint_pending as pending
from app import rideshare_detour_seasonal as seasonal
from app.config import Settings
from app.db import engine
from app.models import Booking, DriverProfile, Ride, User
from app.rideshare_detour_cap_models import DetourCapReceipt
from app.rideshare_detour_joint_cap_models import PendingJointDetourCap
from app.rideshare_detour_joint_measurement import JointDetourCapIntent
from app.rideshare_detour_observation import detour_observation_time as database_now
from app.rideshare_detour_snapshot import DETOUR_FREEZE_LEAD
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_measurement import _intent, _measure, _transport
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


@pytest.fixture
def joint_offer(current_joint, monkeypatch):  # noqa: F811
    current_joint.config.rideshare_detour_joint_cap_enabled = True
    current_joint.config.rideshare_detour_shared_measurement_enabled = True
    monkeypatch.setattr(pending, "detour_observation_time", lambda _: current_joint.clock[0])
    return current_joint


def _actor(session, case, role):
    return session.get(User, case.actors[role]["id"])


def _measured(case, *, actor="passenger", zero=False):
    transport, requests = _transport()
    result = _measure(case, transport, actor=actor, role=actor)
    assert result is not None and len(requests) == 2
    if not zero:
        return result
    road = result.road
    return replace(result, road=replace(
        road, measurement=replace(road.measurement, extra_meters=Decimal(1000)),
        shared_meters=road.baseline_meters + Decimal(1000), route_fingerprint="0" * 64,
    ))


def _show(session, case, measured, *, actor="passenger"):
    return pending.offer_joint_detour_cap_under_locks(
        session, _intent(case), _actor(session, case, actor), measured, config=case.config,
    )


def _show_and_commit(case, measured):
    with Session(engine) as session:
        offer = _show(session, case, measured)
        assert offer is not None
        session.commit()
        return offer


def _read(session, case, *, actor="passenger", offer_id=None, intent=None):
    return pending.read_joint_detour_cap_under_locks(
        session, _intent(case) if intent is None else intent, _actor(session, case, actor),
        config=case.config, offer_id=offer_id,
    )


def _accept(session, case, offer_id, maximum, *, actor="passenger", intent=None):
    return pending.accept_joint_detour_cap_under_locks(
        session, _intent(case) if intent is None else intent, _actor(session, case, actor),
        config=case.config, offer_id=offer_id, maximum_rubles=maximum,
    )


def _stored(session, case):
    return session.exec(select(PendingJointDetourCap).where(
        PendingJointDetourCap.booking_id == case.booking_id,
    )).one_or_none()


def _original_terms(case):
    with Session(engine) as session:
        booking = session.get(Booking, case.booking_id)
        receipts = session.exec(select(DetourCapReceipt).where(
            DetourCapReceipt.booking_id == case.booking_id,
        ).order_by(DetourCapReceipt.kind)).all()
        return booking.price, booking.pay_amount, booking.detour_agreements_json, [row.model_dump() for row in receipts]


@postgres
def test_exact_quote_and_consent_replays_keep_timestamps_and_do_not_accept_for_driver(joint_offer):
    case = joint_offer
    original = _original_terms(case)
    first = _show_and_commit(case, _measured(case))
    assert first.maximum_rubles == 10 and first.passenger_confirmed_at is None
    assert first.shown_at == case.clock[0] and first.expires_at == first.shown_at + timedelta(seconds=120)
    case.clock[0] += timedelta(seconds=2)
    assert _show_and_commit(case, _measured(case)) == first
    with Session(engine) as session:
        assert _read(session, case, offer_id=first.offer_id) == first
        assert _read(session, case, actor="driver") is None
    case.clock[0] += timedelta(seconds=2)
    with Session(engine) as session:
        approved = _accept(session, case, first.offer_id, first.maximum_rubles)
        assert approved == replace(first, passenger_confirmed_at=case.clock[0])
        session.commit()

    case.clock[0] += timedelta(seconds=2)
    with Session(engine) as session:
        assert _read(session, case, actor="driver", offer_id=first.offer_id) == approved
        assert _accept(session, case, first.offer_id, first.maximum_rubles) == approved
        session.commit()
    assert _show_and_commit(case, _measured(case)) == approved
    with Session(engine) as session, pytest.raises(HTTPException) as denied:
        _accept(session, case, first.offer_id, first.maximum_rubles, actor="driver")
    assert denied.value.status_code == 403
    assert _original_terms(case) == original


@postgres
def test_pause_keeps_joint_passenger_consent_readable_and_refuses_new_consent(joint_offer):
    case = joint_offer
    offer = _show_and_commit(case, _measured(case))
    pickup = json.loads(_original_terms(case)[2])["pickup"]
    paused = json.dumps({pickup["shared_branch"]["branch_id"]: []})
    case.config.rideshare_detour_seasonal_branches = paused
    with Session(engine) as session, pytest.raises(HTTPException) as denied:
        _accept(session, case, offer.offer_id, offer.maximum_rubles)
    assert denied.value.detail["code"] == "detour_branch_paused"

    case.config.rideshare_detour_seasonal_branches = ""
    with Session(engine) as session:
        saved = _accept(session, case, offer.offer_id, offer.maximum_rubles)
        assert saved is not None and saved.passenger_confirmed_at is not None
        session.commit()
    case.config.rideshare_detour_seasonal_branches = paused
    with Session(engine) as session:
        assert _read(session, case, actor="driver", offer_id=offer.offer_id) == saved
        assert _accept(session, case, offer.offer_id, offer.maximum_rubles) == saved


@postgres
def test_only_the_booking_passenger_can_show_and_consent_and_outsiders_cannot_read(joint_offer):
    case = joint_offer
    driver_measurement = _measured(case, actor="driver")
    with Session(engine) as session:
        assert _show(session, case, driver_measurement, actor="driver") is None
        assert _stored(session, case) is None
    first = _show_and_commit(case, _measured(case))
    with Session(engine) as session, pytest.raises(HTTPException) as read_denied:
        _read(session, case, actor="other", offer_id=first.offer_id)
    assert read_denied.value.status_code == 403
    with Session(engine) as session, pytest.raises(HTTPException) as accept_denied:
        _accept(session, case, first.offer_id, first.maximum_rubles, actor="other")
    assert accept_denied.value.status_code == 403
    with Session(engine) as session:
        assert _stored(session, case).passenger_confirmed_at is None


@postgres
def test_consent_requires_the_exact_id_and_a_strict_integer_even_at_zero(joint_offer):
    case = joint_offer
    first = _show_and_commit(case, _measured(case, zero=True))
    assert first.maximum_rubles == 0
    wrong_id = token_urlsafe(18)
    with Session(engine) as session:
        for offer_id, maximum in ((wrong_id, 0), (first.offer_id, False), (first.offer_id, 0.0),
                                  (first.offer_id, "0"), (first.offer_id, 1)):
            assert _accept(session, case, offer_id, maximum) is None
        assert _read(session, case, offer_id=wrong_id) is None
        assert _stored(session, case).passenger_confirmed_at is None
        assert _accept(session, case, first.offer_id, 0).passenger_confirmed_at == case.clock[0]
        session.commit()


@postgres
@pytest.mark.parametrize("swap", ["neighbor_receipt", "stored_versions", "intent_versions"])
def test_swapped_versions_and_a_receipt_from_another_booking_are_not_authority(joint_offer, swap):
    case = joint_offer
    first = _show_and_commit(case, _measured(case))
    intent = _intent(case)
    with Session(engine) as session:
        row = _stored(session, case)
        if swap == "neighbor_receipt":
            original = session.get(DetourCapReceipt, (case.booking_id, "pickup", 1))
            wrong = DetourCapReceipt(**(original.model_dump() | {
                "offer_id": token_urlsafe(18), "booking_id": case.neighbor_id, "passenger_id": case.actors["other"]["id"],
            }))
            session.add(wrong)
            session.flush()
            row.pickup_receipt_offer_id = wrong.offer_id
        elif swap == "stored_versions":
            row.pickup_proposal_version, row.dropoff_proposal_version = row.dropoff_proposal_version, row.pickup_proposal_version
        else:
            intent = replace(intent, pickup_proposal_version=2, dropoff_proposal_version=1)
        session.commit()
    with Session(engine) as session:
        assert _read(session, case, intent=intent) is None
        assert _accept(session, case, first.offer_id, first.maximum_rubles, intent=intent) is None
        assert _stored(session, case).passenger_confirmed_at is None


@postgres
def test_different_road_with_the_same_maximum_requires_fresh_consent_and_rolls_back(joint_offer):
    case = joint_offer
    original = _original_terms(case)
    measured = _measured(case)
    with Session(engine) as session:
        assert _show(session, case, measured) is not None
        session.rollback()
        assert _stored(session, case) is None

    first = _show_and_commit(case, measured)
    case.clock[0] += timedelta(seconds=1)
    with Session(engine) as session:
        assert _accept(session, case, first.offer_id, first.maximum_rubles).passenger_confirmed_at is not None
        session.rollback()
        assert _stored(session, case).passenger_confirmed_at is None
        approved = _accept(session, case, first.offer_id, first.maximum_rubles)
        assert approved.passenger_confirmed_at == case.clock[0]
        session.commit()

    changed = replace(measured, road=replace(measured.road, route_fingerprint="f" * 64))
    case.clock[0] += timedelta(seconds=1)
    with Session(engine) as session:
        replacement = _show(session, case, changed)
        assert replacement.offer_id != first.offer_id and replacement.maximum_rubles == first.maximum_rubles
        assert replacement.passenger_confirmed_at is None
        session.rollback()
        assert _read(session, case, actor="driver") == approved

    fresh = _show_and_commit(case, changed)
    with Session(engine) as session:
        assert fresh.offer_id != first.offer_id and fresh.passenger_confirmed_at is None
        assert _read(session, case, actor="driver") is None
        assert _accept(session, case, first.offer_id, first.maximum_rubles) is None
        assert _accept(session, case, fresh.offer_id, fresh.maximum_rubles).passenger_confirmed_at == case.clock[0]
        session.commit()
    assert _original_terms(case) == original


@postgres
@pytest.mark.parametrize("flag", ["rideshare_detour_joint_cap_enabled", "rideshare_detour_shared_measurement_enabled"])
def test_either_switch_prevents_show_read_and_accept_without_mutating_the_offer(joint_offer, flag):
    case = joint_offer
    measured = _measured(case)
    first = _show_and_commit(case, measured)
    setattr(case.config, flag, False)
    with Session(engine) as session:
        assert _show(session, case, measured) is None
        assert _read(session, case, offer_id=first.offer_id) is None
        assert _accept(session, case, first.offer_id, first.maximum_rubles) is None
        assert _stored(session, case).passenger_confirmed_at is None
        session.commit()


@postgres
@pytest.mark.parametrize("setting", ["rideshare_detour_cap_quote_seconds", "rideshare_detour_cap_rate_generation"])
def test_old_offer_cannot_be_confirmed_after_its_pricing_policy_changes(joint_offer, setting):
    case = joint_offer
    original = _show_and_commit(case, _measured(case))
    setattr(case.config, setting, getattr(case.config, setting) + 1)
    with Session(engine) as session:
        assert _read(session, case, offer_id=original.offer_id) is None
        assert _accept(session, case, original.offer_id, original.maximum_rubles) is None
        assert _stored(session, case).passenger_confirmed_at is None
    refreshed = _show_and_commit(case, _measured(case))
    assert refreshed.offer_id != original.offer_id
    assert refreshed.maximum_rubles == original.maximum_rubles
    assert refreshed.passenger_confirmed_at is None


def _contend(waiting, action):
    with Session(engine) as session:
        session.execute(text("SET LOCAL lock_timeout = '12s'"))
        waiting.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
        result = action(session)
        session.commit()
        return result


def _wait_on_holder(holder, holder_pid, waiting, future, *, expires_at=None):
    contender = waiting.get(timeout=4)
    deadline = monotonic() + 4
    while monotonic() < deadline:
        blockers = holder.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": contender}).scalar_one()
        if holder_pid in blockers:
            if expires_at is not None:
                assert database_now(holder) < expires_at
            return
        assert not future.done(), "The contender must still be waiting"
        sleep(0.02)
    pytest.fail("The contender did not wait for the expected PostgreSQL lock")


@postgres
def test_concurrent_first_quotes_wait_and_replay_one_record(joint_offer):
    case = joint_offer
    measured = _measured(case)
    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert _stored(holder, case) is None
        first = _show(holder, case, measured)
        assert first is not None
        retry = pool.submit(_contend, waiting, lambda session: _show(session, case, measured))
        try:
            _wait_on_holder(holder, holder_pid, waiting, retry)
            holder.commit()
        finally:
            holder.rollback()
        assert retry.result(timeout=5) == first
    with Session(engine) as session:
        assert _stored(session, case).id == first.offer_id


@postgres
def test_two_concurrent_passenger_consents_keep_the_first_confirmation(joint_offer):
    case = joint_offer
    offer = _show_and_commit(case, _measured(case))
    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        case.clock[0] += timedelta(seconds=1)
        first = _accept(holder, case, offer.offer_id, offer.maximum_rubles)
        assert first.passenger_confirmed_at == case.clock[0]
        retry = pool.submit(_contend, waiting, lambda session: _accept(
            session, case, offer.offer_id, offer.maximum_rubles,
        ))
        try:
            _wait_on_holder(holder, holder_pid, waiting, retry)
            case.clock[0] += timedelta(seconds=1)
            holder.commit()
        finally:
            holder.rollback()
        assert retry.result(timeout=5) == first
    with Session(engine) as session:
        assert _stored(session, case).passenger_confirmed_at == first.passenger_confirmed_at


@postgres
def test_an_accept_waiting_behind_a_replacement_cannot_agree_to_its_new_id(joint_offer):
    case = joint_offer
    measured = _measured(case)
    original = _show_and_commit(case, measured)
    changed = replace(measured, road=replace(measured.road, route_fingerprint="e" * 64))
    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        newer = _show(holder, case, changed)
        assert newer.offer_id != original.offer_id and newer.maximum_rubles == original.maximum_rubles
        late = pool.submit(_contend, waiting, lambda session: _accept(
            session, case, original.offer_id, original.maximum_rubles,
        ))
        try:
            _wait_on_holder(holder, holder_pid, waiting, late)
            holder.commit()
        finally:
            holder.rollback()
        assert late.result(timeout=5) is None
    with Session(engine) as session:
        current = _stored(session, case)
        assert current.id == newer.offer_id and current.passenger_confirmed_at is None


def _move_fixture_to_postgres_clock(case):
    with Session(engine) as session:
        now = database_now(session)
        ride = session.get(Ride, case.ride_id)
        ride.depart_at = now + DETOUR_FREEZE_LEAD + timedelta(minutes=2)
        booking = session.get(Booking, case.booking_id)
        terms = json.loads(booking.detour_agreements_json)
        submitted = now - timedelta(minutes=6)
        for receipt in session.exec(select(DetourCapReceipt).where(DetourCapReceipt.booking_id == booking.id)):
            agreed_at = now - timedelta(minutes=4 if receipt.kind == "pickup" else 3)
            terms[receipt.kind].update(
                confirmed_at=agreed_at.isoformat(),
                submission_proof={"submitted_at": submitted.isoformat(), "deadline_at": submitted.isoformat()},
            )
            receipt.shown_at = agreed_at - timedelta(minutes=1)
            receipt.expires_at = agreed_at + timedelta(minutes=1)
            receipt.passenger_confirmed_at = receipt.shown_at
            receipt.driver_confirmed_at = agreed_at
        booking.detour_agreements_json = json.dumps(terms)
        session.commit()


@postgres
@pytest.mark.parametrize("lock", ["offer", "car"])
def test_postgres_checks_real_expiry_after_waiting_for_the_offer_or_car(joint_offer, joint_case, monkeypatch, lock):
    case = joint_offer
    monkeypatch.setattr(authority, "detour_observation_time", database_now)
    monkeypatch.setattr(pending, "detour_observation_time", database_now)
    case.config.rideshare_detour_cap_quote_seconds = 3
    _move_fixture_to_postgres_clock(case)
    if lock == "car":
        monkeypatch.setattr(seasonal, "settlements_snapshot", lambda _: joint_case["catalog"])
        driver_id = case.actors["driver"]["id"]
        with Session(engine) as session:
            now = database_now(session).replace(tzinfo=timezone.utc)
            profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)).one_or_none()
            if profile is None:
                profile = DriverProfile(user_id=driver_id)
            profile.car_plate, profile.car_make, profile.car_model = "QA-010", "QA", "Winter"
            session.add(profile)
            session.commit()
        pickup = json.loads(_original_terms(case)[2])["pickup"]
        case.config.rideshare_detour_seasonal_branches = json.dumps({pickup["shared_branch"]["branch_id"]: [{
            "driver_id": driver_id, "car_plate": "QA-010", "car_make": "QA", "car_model": "Winter",
            "confirmed_at": (now - timedelta(hours=1)).isoformat(), "valid_until": (now + timedelta(hours=4)).isoformat(),
        }]})
    first = _show_and_commit(case, _measured(case))
    assert first.expires_at == first.shown_at + timedelta(seconds=3)
    waiting = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if lock == "car":
            holder.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id).with_for_update()).one()
        else:
            holder.exec(select(PendingJointDetourCap.id).where(
                PendingJointDetourCap.id == first.offer_id,
            ).with_for_update()).one()
        late = pool.submit(_contend, waiting, lambda session: _accept(
            session, case, first.offer_id, first.maximum_rubles,
        ))
        try:
            _wait_on_holder(holder, holder_pid, waiting, late, expires_at=first.expires_at)
            deadline = monotonic() + 5
            while database_now(holder) < first.expires_at:
                assert monotonic() < deadline, "The PostgreSQL clock did not reach the offer expiry"
                sleep(0.02)
            assert not late.done()
        finally:
            holder.rollback()
        assert late.result(timeout=5) is None
    with Session(engine) as session:
        assert _stored(session, case).passenger_confirmed_at is None


@pytest.mark.skipif(engine.dialect.name != "sqlite", reason="checks SQLite with no joint authority")
def test_switch_default_and_sqlite_do_not_open_an_offer():
    config = Settings(_env_file=None)
    assert not pending.joint_detour_cap_enabled(config)
    config.rideshare_detour_joint_cap_enabled = True
    config.rideshare_detour_shared_measurement_enabled = True
    config.rideshare_enabled = True
    assert pending.joint_detour_cap_enabled(config)
    intent = JointDetourCapIntent(1, "p", 1, "d", 2)
    with Session(engine) as session:
        assert pending.read_joint_detour_cap_under_locks(session, intent, User(id=1), config=config) is None
