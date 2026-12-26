"""Exercise the writer's two-point authority with real PostgreSQL row locks."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import timedelta
from queue import Queue
from secrets import token_urlsafe
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app import rideshare_detour, rideshare_detour_joint_authority as authority
from app.config import Settings
from app.db import engine
from app.models import Booking, BookingStatus, PickupPoint, Ride, User, UserRole
from app.rideshare_detour_cap_api import read_detour_cap_api_policy
from app.rideshare_detour_cap_models import DetourCapReceipt
from app.rideshare_detour_observation import detour_observation_time
from app.rideshare_detour_route import current_shared_branch_passage
from app.rideshare_detour_scheduled_policy import activate_scheduled_detour_policy
from app.rideshare_detour_snapshot import DETOUR_FREEZE_LEAD
from app.rideshare_detour_snapshot_models import DetourGroupSnapshot, DetourReferenceRevision, DetourScheduledPolicy
from test_rideshare_detour_joint_cap import CUTOFF, OBSERVED, joint_case  # noqa: F401
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


IS_POSTGRES = engine.dialect.name == "postgresql"
postgres = pytest.mark.skipif(not IS_POSTGRES, reason="requires PostgreSQL row locks")


def _config(axis, landmark_ids):
    wire = asdict(axis)
    for slot in wire["slots"]:
        slot["shared_branches"] = [
            {"id": branch["branch_id"], "landmark_ids": [landmark_ids[i] for i in branch["landmark_ids"]]}
            for branch in slot["shared_branches"]
        ]
    for order in wire["shared_visit_orders"]:
        for direction in ("forward", "reverse"):
            order[f"{direction}_landmark_ids"] = [landmark_ids[i] for i in order.pop(direction)]
    return Settings(
        _env_file=None,
        rideshare_enabled=True,
        rideshare_booking_policy_v52=True,
        rideshare_detour_agreement_enabled=True,
        rideshare_detour_address_measurement_enabled=True,
        rideshare_detour_address_axes=json.dumps([wire]),
        rideshare_detour_address_limit_seconds=1800,
        rideshare_detour_osrm_enabled=True,
        rideshare_detour_osrm_url="http://127.0.0.1:5000",
        rideshare_detour_osrm_max_snap_meters=30,
        rideshare_detour_cap_receipts_enabled=True,
        rideshare_detour_cap_http_enabled=True,
        rideshare_detour_cap_rate_generation=4,
        rideshare_detour_cap_rubles_per_km=10,
        rideshare_detour_cap_quote_seconds=120,
    )


@pytest.fixture
def current_joint(joint_case, user_factory, monkeypatch):
    driver = user_factory("Водитель двух точек", role=UserRole.driver, taxi_approved=False)
    passenger = user_factory("Пассажир двух точек")
    other = user_factory("Другой пассажир")
    ride, booking = joint_case["ride"], joint_case["booking"]
    ride.id, ride.driver_id = None, driver["id"]
    booking.id, booking.passenger_id = None, passenger["id"]
    catalog = joint_case["catalog"]
    landmarks = {
        old_id: PickupPoint(**point.model_dump(exclude={"id"}))
        for old_id, point in joint_case["landmarks"].items()
    }
    with Session(engine) as session:
        session.add(ride)
        session.add_all(landmarks.values())
        session.flush()
        ids = {old_id: point.id for old_id, point in landmarks.items()}
        config = _config(joint_case["axis"], ids)
        chosen_axis, = read_detour_cap_api_policy(config).address.axes

        booking.ride_id = ride.id
        pickup, dropoff = landmarks[booking.meet_landmark_id], landmarks[booking.alight_landmark_id]
        booking.meet_landmark_id, booking.alight_landmark_id = pickup.id, dropoff.id
        terms = rideshare_detour.agreements(booking)
        for side, point in (("pickup", pickup), ("dropoff", dropoff)):
            passage = current_shared_branch_passage(
                ride, booking, side, catalog=catalog, axis=chosen_axis, landmark=point,
            )
            assert passage is not None
            terms[side]["shared_branch"] = passage
        booking.detour_agreements_json = json.dumps(terms)
        neighbor = Booking(ride_id=ride.id, passenger_id=other["id"], status=BookingStatus.confirmed, route_detour=True)
        session.add_all((booking, neighbor))
        session.flush()

        for side in ("pickup", "dropoff"):
            values = asdict(joint_case[f"{side}_receipt"])
            rate = values.pop("rate")
            values.update(offer_id=token_urlsafe(18), ride_id=ride.id, booking_id=booking.id,
                          driver_id=driver["id"], passenger_id=passenger["id"],
                          rate_generation=rate["generation"], rubles_per_km=rate["rubles_per_km"])
            session.add(DetourCapReceipt(**values))
        previous_policy = session.get(DetourScheduledPolicy, 1)
        generation, fingerprint = previous_policy.generation, previous_policy.fingerprint
        assert activate_scheduled_detour_policy(session, config, expected_generation=generation)
        rid, bid, other_bid, pickup_id = ride.id, booking.id, neighbor.id, pickup.id
        session.commit()

    clock = [OBSERVED]
    monkeypatch.setattr(authority.geo, "fresh_catalog", lambda _: catalog)
    monkeypatch.setattr(authority, "detour_observation_time", lambda _: clock[0])
    yield SimpleNamespace(ride_id=rid, booking_id=bid, neighbor_id=other_bid, pickup_id=pickup_id,
                          actors={"driver": driver, "passenger": passenger, "other": other},
                          config=config, clock=clock)
    with Session(engine) as session:
        for booking_id in (bid, other_bid):
            session.delete(session.get(Booking, booking_id))
        session.flush()
        session.delete(session.get(Ride, rid))
        for pid in ids.values():
            session.delete(session.get(PickupPoint, pid))
        previous_policy = session.get(DetourScheduledPolicy, 1)
        previous_policy.generation, previous_policy.fingerprint = generation, fingerprint
        session.commit()


def _read(session, case, actor, role, **overrides):
    options = {
        "pickup_proposal_id": "agreement-pickup",
        "pickup_proposal_version": 1,
        "dropoff_proposal_id": "agreement-dropoff",
        "dropoff_proposal_version": 2,
    }
    return authority.lock_current_joint_detour_cap_request(
        session, case.booking_id, session.get(User, case.actors[actor]["id"]), role=role, config=case.config,
        **(options | overrides),
    )


@postgres
@pytest.mark.parametrize("actor,role", [("driver", "driver"), ("passenger", "passenger"),
                                        ("driver", "participant"), ("passenger", "participant")])
def test_returns_both_exact_sides_and_an_immutable_policy(current_joint, actor, role):
    with Session(engine) as session:
        result = _read(session, current_joint, actor, role)
        assert result.booking.id == current_joint.booking_id and result.ride.id == current_joint.ride_id
        assert (result.evidence.pickup.proposal_version, result.evidence.dropoff.proposal_version) == (1, 2)
        assert len(result.evidence.request.members) == 1
        assert result.policy.rate.generation == 4 and result.policy.rate.rubles_per_km == 10
        assert (result.booking.price, result.booking.pay_amount) == (700, 650)


@postgres
@pytest.mark.parametrize("actor,role", [("driver", "passenger"), ("passenger", "driver"), ("other", "participant")])
def test_only_the_requested_role_or_current_participants_have_access(current_joint, actor, role):
    with Session(engine) as session, pytest.raises(HTTPException) as denied:
        _read(session, current_joint, actor, role)
    assert denied.value.status_code == 403


@postgres
@pytest.mark.parametrize("overrides", [
    {"pickup_proposal_id": "agreement-dropoff"}, {"pickup_proposal_version": 2},
    {"dropoff_proposal_id": "old-dropoff"}, {"dropoff_proposal_version": 1},
    {"pickup_proposal_version": True},
])
def test_mismatched_side_is_rejected(current_joint, overrides):
    with Session(engine) as session:
        assert _read(session, current_joint, "passenger", "passenger", **overrides) is None


@postgres
@pytest.mark.parametrize("closed", ["missing_receipt", "policy", "sealed"])
def test_unavailable_authority_never_recreates_a_receipt(current_joint, closed):
    rid, bid = current_joint.ride_id, current_joint.booking_id
    config = current_joint.config
    with Session(engine) as session:
        if closed == "missing_receipt":
            session.delete(session.get(DetourCapReceipt, (bid, "dropoff", 2)))
        elif closed == "policy":
            config.rideshare_detour_address_axes = " " + config.rideshare_detour_address_axes
        else:
            session.add(DetourGroupSnapshot(
                ride_id=rid, ride_terms_version=7, planned_depart_at=session.get(Ride, rid).depart_at,
                cutoff_at=CUTOFF, captured_at=OBSERVED, reason="early_departure",
            ))
        session.commit()
    with Session(engine) as session:
        assert _read(session, current_joint, "driver", "driver") is None


@postgres
def test_only_the_target_booking_stays_locked_until_the_caller_finishes(current_joint):
    bid, neighbor_id = current_joint.booking_id, current_joint.neighbor_id
    with Session(engine) as writer:
        assert _read(writer, current_joint, "driver", "driver") is not None
        with Session(engine) as reader:
            assert reader.exec(select(Booking.id).where(Booking.id == neighbor_id).with_for_update(nowait=True)).one() == neighbor_id
        with Session(engine) as reader, pytest.raises(OperationalError) as locked:
            reader.exec(select(Booking.id).where(Booking.id == bid).with_for_update(nowait=True)).one()
        assert locked.value.orig.pgcode == "55P03"
        writer.rollback()
        with Session(engine) as reader:
            assert reader.exec(select(Booking.id).where(Booking.id == bid).with_for_update(nowait=True)).one() == bid


@postgres
def test_joint_authority_rechecks_seasonal_availability_of_either_agreed_side(current_joint):
    with Session(engine) as session:
        original = _read(session, current_joint, "driver", "driver")
        assert original is not None
        terms = rideshare_detour.agreements(original.booking)
    for side in ("pickup", "dropoff"):
        branch = terms[side]["shared_branch"]["branch_id"]
        current_joint.config.rideshare_detour_seasonal_branches = json.dumps({branch: []})
        with Session(engine) as session, pytest.raises(HTTPException) as denied:
            _read(session, current_joint, "passenger", "participant")
        assert denied.value.detail["code"] == "detour_branch_paused"


@postgres
@pytest.mark.parametrize("change", ["cancel", "cutoff", "rate", "landmark", "policy", "reference"])
def test_waiting_request_rechecks_fresh_booking_clock_and_policy(current_joint, change):
    rid, bid = current_joint.ride_id, current_joint.booking_id
    waiting = Queue()

    def read():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            waiting.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return _read(session, current_joint, "passenger", "passenger")

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if change == "cancel":
            holder.exec(select(Ride).where(Ride.id == rid).with_for_update()).one()
        elif change == "policy":
            policy = holder.exec(select(DetourScheduledPolicy).where(DetourScheduledPolicy.id == 1).with_for_update()).one()
        elif change == "reference":
            reference = holder.exec(select(DetourReferenceRevision).where(DetourReferenceRevision.id == 1).with_for_update()).one()
        else:
            point = holder.exec(select(PickupPoint).where(PickupPoint.id == current_joint.pickup_id).with_for_update()).one()
        future = pool.submit(read)
        try:
            pid = waiting.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                blockers = holder.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one()
                if holder_pid in blockers:
                    break
                assert not future.done()
                sleep(0.02)
            else:
                pytest.fail("The request did not wait for the conflicting row")
            if change == "cancel":
                holder.exec(select(Booking).where(Booking.id == bid).with_for_update()).one().status = BookingStatus.cancelled
            elif change == "cutoff":
                current_joint.clock[0] = CUTOFF
            elif change == "rate":
                current_joint.config.rideshare_detour_cap_rate_generation += 1
            elif change == "policy":
                policy.generation += 1
            elif change == "reference":
                reference.revision += 1
            else:
                point.lat += 0.002
            holder.commit()
        finally:
            holder.rollback()
        assert future.result(timeout=10) is None


@postgres
def test_database_clock_rejects_the_offer_when_lock_wait_crosses_the_actual_cutoff(current_joint, monkeypatch):
    monkeypatch.setattr(authority, "detour_observation_time", detour_observation_time)
    with Session(engine) as session:
        cutoff = detour_observation_time(session) + timedelta(seconds=5)
        ride = session.get(Ride, current_joint.ride_id)
        ride.depart_at = cutoff + DETOUR_FREEZE_LEAD
        session.commit()
    with Session(engine) as session:
        before = _read(session, current_joint, "passenger", "passenger")
        assert before is not None and before.evidence.observed_at < cutoff

    waiting = Queue()

    def capture():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            waiting.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return _read(session, current_joint, "passenger", "passenger")

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        hold_landmark = select(PickupPoint.id).where(PickupPoint.id == current_joint.pickup_id).with_for_update()
        assert holder.exec(hold_landmark).one() == current_joint.pickup_id
        future = pool.submit(capture)
        try:
            contender = waiting.get(timeout=4)
            while detour_observation_time(holder) < cutoff:
                blockers = holder.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": contender}).scalar_one()
                if holder_pid in blockers:
                    break
                assert not future.done()
                sleep(0.02)
            else:
                pytest.fail("The request must be waiting on the landmark before the real cutoff")
            while detour_observation_time(holder) < cutoff:
                sleep(0.02)
            assert not future.done()
        finally:
            holder.rollback()
        assert future.result(timeout=5) is None


@postgres
def test_caller_observes_postgresql_lock_timeout_and_can_retry(current_joint):
    with Session(engine) as holder, Session(engine) as reader:
        holder.exec(select(Ride.id).where(Ride.id == current_joint.ride_id).with_for_update()).one()
        reader.execute(text("SET LOCAL lock_timeout = '100ms'"))
        with pytest.raises(OperationalError) as timed_out:
            _read(reader, current_joint, "driver", "driver")
        assert timed_out.value.orig.pgcode == "55P03"
        reader.rollback()
        holder.rollback()
        assert _read(reader, current_joint, "driver", "driver") is not None


def _untrusted_database_read(session):
    return authority.lock_current_joint_detour_cap_request(
        session, 1, User(id=1), pickup_proposal_id="p", pickup_proposal_version=1,
        dropoff_proposal_id="d", dropoff_proposal_version=2, role="participant", config=Settings(_env_file=None),
    )


@postgres
def test_repeatable_read_is_rejected_before_any_booking_lookup():
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, Session(connection) as session:
        assert _untrusted_database_read(session) is None


@pytest.mark.skipif(IS_POSTGRES, reason="requires SQLite")
def test_sqlite_is_rejected_before_any_booking_lookup():
    with Session(engine) as session:
        assert _untrusted_database_read(session) is None
