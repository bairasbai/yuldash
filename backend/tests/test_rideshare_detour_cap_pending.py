"""Exact pending detour offers are replayable and expire on the server clock."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from queue import Queue
from threading import Barrier

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app import cleanup, geo
from app.db import engine
from app.models import Booking
from app.rideshare_detour_cap import DetourCapConfirmation, DetourRate, confirm_detour_cap, make_detour_cap_offer
from app.rideshare_detour_cap_models import PendingDetourCap
from app.rideshare_detour_cap_pending import (
    accept_detour_cap_under_locks, load_accepted_detour_cap_under_locks, offer_detour_cap_under_locks,
)
from app.rideshare_detour_measurement import read_address_measurement_policy
from app.rideshare_detour_route import AddressDetourAnswer, prepare_address_detour_snapshot, select_address_axis
from test_rideshare_detour_cap_receipt import _locked, cap_scene, measured_trip, trip  # noqa: F401
from test_rideshare_detour_scheduled_seal import _wait_for_pg_lock


POSTGRES = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")


@pytest.fixture
def pending_scene(request):
    proof, road, now, config = request.getfixturevalue("cap_scene")
    return proof, road, now, config


def _offer(session, scene, *, rate=None, road=None, expires=None):
    proof, original_road, now, config = scene
    ride, booking = _locked(session, proof)
    policy = read_address_measurement_policy(config)
    catalog = geo.fresh_catalog(session)
    answer = AddressDetourAnswer(ride.driver_id, proof.proposal_id, booking.meet_version, True, True)
    snapshot = prepare_address_detour_snapshot(
        ride, booking, answer, catalog=catalog, axis=select_address_axis(ride, catalog, policy.axes),
        agreement_enabled=True, v52_policy_enabled=True,
    )
    offer = make_detour_cap_offer(
        snapshot, booking, original_road if road is None else road, rate=rate or proof.rate,
        shown_at=now, expires_at=expires or now + timedelta(minutes=3),
    )
    assert offer is not None
    return ride, booking, offer


def _save(session, scene, *, rate=None, road=None, user_id=None):
    proof, _, now, config = scene
    ride, booking, offer = _offer(session, scene, rate=rate, road=road)
    row = offer_detour_cap_under_locks(
        session, ride, booking, offer, user_id=proof.passenger_id if user_id is None else user_id,
        config=config, clock=lambda: now,
    )
    return ride, booking, offer, row


def _accept(session, scene, ride, booking, snapshot, row, *, at=None, user=None, amount=None, offer_id=None, clock=None):
    proof, _, now, config = scene
    return accept_detour_cap_under_locks(
        session, ride, booking, snapshot, offer_id=row.id if offer_id is None else offer_id,
        maximum_rubles=row.maximum_rubles if amount is None else amount,
        user_id=proof.passenger_id if user is None else user,
        config=config, clock=(lambda: at or now) if clock is None else clock,
    )


def _load(session, scene, ride, booking, snapshot, row, *, road=None, at=None, user=None, rate=None):
    proof, original_road, now, config = scene
    return load_accepted_detour_cap_under_locks(
        session, ride, booking, snapshot, original_road if road is None else road,
        rate=proof.rate if rate is None else rate, offer_id=row.id,
        user_id=proof.driver_id if user is None else user, config=config, clock=lambda: at or now,
    )


def test_offer_replays_with_one_consent_and_rehydrates_for_the_driver(pending_scene):
    proof, road, now, config = pending_scene
    with Session(engine) as session:
        ride, booking, offer, row = _save(session, pending_scene)
        assert row is not None and row.maximum_rubles == proof.maximum_rubles
        assert row.passenger_confirmed_at is None
        assert _load(session, pending_scene, ride, booking, offer.snapshot, row) is None
        first = _accept(session, pending_scene, ride, booking, offer.snapshot, row)
        assert first is not None and first.confirmed_at == now
        original_id, expires_at = row.id, row.expires_at
        stored_values = row.model_dump()
        assert "raw_proposal" not in stored_values and "snapshot" not in stored_values and "pin" not in stored_values
        assert "Синтетическая личная заметка" not in str(stored_values)
        session.commit()

    later = now + timedelta(minutes=1)
    replay = (proof, road, later, config)
    with Session(engine) as session:
        ride, booking, preview, row = _save(session, replay)
        assert preview.offer_id != original_id
        assert (row.id, row.expires_at, row.passenger_confirmed_at) == (original_id, expires_at, now)
        assert _accept(session, replay, ride, booking, preview.snapshot, row) == first
        assert _load(session, replay, ride, booking, preview.snapshot, row, user=proof.passenger_id) is None
        accepted = _load(session, replay, ride, booking, preview.snapshot, row)
        assert accepted.offer.offer_id == original_id and accepted.passenger == first
        driver = DetourCapConfirmation(row.id, proof.driver_id, row.maximum_rubles, later)
        confirmed = confirm_detour_cap(accepted.offer, preview.snapshot, booking, road, rate=proof.rate,
                                        passenger=accepted.passenger, driver=driver, now=later)
        assert confirmed is not None and confirmed.maximum_rubles == proof.maximum_rubles


@pytest.mark.parametrize("change", ["road", "duration", "profile", "version", "waypoints", "rate", "composition", "expiry"])
def test_replacement_gets_a_new_offer_and_requires_new_consent(pending_scene, change):
    proof, road, now, config = pending_scene
    with Session(engine) as session:
        ride, booking, original, first = _save(session, pending_scene)
        assert _accept(session, pending_scene, ride, booking, original.snapshot, first) is not None
        old_id, expiry = first.id, first.expires_at
        next_tick, rate, new_road = now + timedelta(seconds=1), proof.rate, road
        if change == "road":
            new_road = replace(road, route_fingerprint="a" * 64)
        elif change == "duration":
            new_road = replace(road, baseline_seconds=road.baseline_seconds + Decimal("0.1"))
        elif change == "profile":
            new_road = replace(road, routing_profile="synthetic-new-profile")
        elif change == "version":
            new_road = replace(road, data_version="synthetic-new-graph")
        elif change == "waypoints":
            new_road = replace(road, waypoints_fingerprint="b" * 64)
        elif change == "rate":
            rate = DetourRate(proof.rate.generation + 1, proof.rate.rubles_per_km)
        elif change == "composition":
            booking.traveler_count = 1
        else:
            next_tick = expiry
        session.flush()
        config_copy = config.model_copy()
        if change == "waypoints":
            assert _load(session, pending_scene, ride, booking, original.snapshot, first, road=new_road) is None
            return  # The offer factory refuses proof for different waypoints.
        updated = (proof, new_road, next_tick, config_copy)
        ride, booking, fresh, current = _save(session, updated, rate=rate)
        assert current.id != old_id and current.passenger_confirmed_at is None
        assert _accept(session, updated, ride, booking, fresh.snapshot, current, offer_id=old_id) is None
        assert _load(session, updated, ride, booking, fresh.snapshot, current, rate=rate) is None
        assert _accept(session, updated, ride, booking, fresh.snapshot, current) is not None
        assert session.get(PendingDetourCap, old_id) is None
        session.rollback()

    with Session(engine) as session:
        assert session.get(PendingDetourCap, old_id) is None


def test_other_amount_role_expiry_cutoff_and_wrong_version_leave_offer_unaccepted(pending_scene):
    proof, _, now, config = pending_scene
    with Session(engine) as session:
        _, _, _, no_offer = _save(session, pending_scene, user_id=proof.driver_id)
        assert no_offer is None
        ride, booking, offer, row = _save(session, pending_scene)
        for arguments in (
            {"amount": row.maximum_rubles + 1}, {"amount": str(row.maximum_rubles)}, {"amount": True},
            {"user": proof.driver_id}, {"at": row.expires_at}, {"offer_id": "other-offer"},
        ):
            assert _accept(session, pending_scene, ride, booking, offer.snapshot, row, **arguments) is None
        assert row.passenger_confirmed_at is None
        booking.meet_version += 1
        assert _accept(session, pending_scene, ride, booking, offer.snapshot, row) is None
        booking.meet_version -= 1
        config.rideshare_detour_cap_receipts_enabled = False
        assert _accept(session, pending_scene, ride, booking, offer.snapshot, row, at=now) is None
        assert row.passenger_confirmed_at is None


@POSTGRES
def test_concurrent_creation_and_consent_share_one_active_offer(pending_scene):
    _, _, now, _ = pending_scene
    barrier = Barrier(2)

    def run(at):
        barrier.wait(timeout=5)
        with Session(engine) as session:
            ride, booking, offer, row = _save(session, pending_scene)
            consent = _accept(session, pending_scene, ride, booking, offer.snapshot, row, at=at)
            session.commit()
            return consent

    # One timestamp for both callers. Only the first write changes the row.
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, now) for _ in range(2)]
        first, second = [future.result(timeout=6) for future in futures]
    assert first == second and first.confirmed_at == now
    with Session(engine) as session:
        rows = session.exec(select(PendingDetourCap).where(PendingDetourCap.id == first.offer_id)).all()
        assert len(rows) == 1


@POSTGRES
def test_expiry_is_rechecked_after_waiting_for_the_offer_row(pending_scene):
    _, _, now, _ = pending_scene
    with Session(engine) as session:
        _, _, _, row = _save(session, pending_scene)
        offer_id, expiry = row.id, row.expires_at
        session.commit()
    tick = [now]
    pids = Queue()

    def confirm():
        with Session(engine) as session:
            ride, booking, offer = _offer(session, pending_scene)
            pids.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            pending = session.get(PendingDetourCap, offer_id)
            result = _accept(session, pending_scene, ride, booking, offer.snapshot, pending, clock=lambda: tick[0])
            session.commit()
            return result

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as held:
        pid = held.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert held.exec(select(PendingDetourCap).where(PendingDetourCap.id == offer_id).with_for_update()).one()
        task = pool.submit(confirm)
        other_pid = pids.get(timeout=5)
        _wait_for_pg_lock(held, pid, other_pid, task)
        tick[0] = expiry
        held.commit()
        assert task.result(timeout=6) is None
    with Session(engine) as session:
        assert session.get(PendingDetourCap, offer_id).passenger_confirmed_at is None


def test_pending_cleanup_expires_exactly_at_deadline_and_cascades(pending_scene):
    proof, _, _, _ = pending_scene
    with Session(engine) as session:
        _, _, _, row = _save(session, pending_scene)
        offer_id, expiry = row.id, row.expires_at
        session.commit()
    for current in (expiry - timedelta(microseconds=1), expiry):
        _, table, where, params = next(rule for rule in cleanup._rules(current) if rule[1] == "pendingdetourcap")
        where += " AND id = :offer_id"
        parameters = {**params, "offer_id": offer_id}
        query = cleanup._retention_statement(f"SELECT count(*) FROM {table} WHERE {where}", table)
        with engine.connect() as conn:
            assert conn.execute(query, parameters).scalar_one() == int(current == expiry)
        cleanup._delete_batched(table, where, parameters)
        with Session(engine) as session:
            assert (session.get(PendingDetourCap, offer_id) is None) is (current == expiry)
    with Session(engine) as session:
        _, _, _, row = _save(session, pending_scene)
        fresh = row.id
        session.commit()
    with Session(engine) as session:
        session.delete(session.get(Booking, proof.booking_id))
        session.commit()
        assert session.get(PendingDetourCap, fresh) is None

def test_pickup_and_dropoff_keep_separate_offers_on_same_booking(pending_scene):
    proof, road, now, config = pending_scene
    with Session(engine) as session:
        ride, booking, pickup, pickup_row = _save(session, pending_scene)
        assert _accept(session, pending_scene, ride, booking, pickup.snapshot, pickup_row) is not None
        pickup_offer_id = pickup_row.id

        axes = json.loads(config.rideshare_detour_address_axes)
        slot, = axes[0]["slots"]
        axes[0]["slots"].append({**slot, "kind": "dropoff"})
        both = config.model_copy(update={"rideshare_detour_address_axes": json.dumps(axes)})
        proposal = json.loads(booking.meet_proposal)
        proposal_id = "synthetic-dropoff-cap"
        booking.pickup_stop, booking.dropoff_stop = "", booking.pickup_stop
        booking.meet_version += 1
        proposal.update(kind="dropoff", proposal_id=proposal_id, detour_fallback=booking.dropoff_stop)
        booking.meet_proposal = json.dumps(proposal, sort_keys=True)
        session.flush()

        dropoff_scene = replace(proof, proposal_id=proposal_id), road, now, both
        ride, booking, dropoff, row = _save(session, dropoff_scene)
        assert row.kind == "dropoff" and row.id != pickup_offer_id
        assert _accept(session, dropoff_scene, ride, booking, dropoff.snapshot, row, offer_id=pickup_offer_id) is None
        assert _load(session, dropoff_scene, ride, booking, dropoff.snapshot, row) is None
        assert _accept(session, dropoff_scene, ride, booking, dropoff.snapshot, row) is not None
        assert session.get(PendingDetourCap, pickup_offer_id).kind == "pickup"
