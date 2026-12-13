"""Synthetic cap receipts use the same transaction as the detour agreement."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlmodel import Session, select

from app import geo, rideshare_detour
from app.config import Settings, settings
from app.db import engine
from app.models import Booking
from app.rideshare_detour_cap import DetourCapConfirmation, DetourRate, confirm_detour_cap, make_detour_cap_offer
from app.rideshare_detour_cap_models import DetourCapReceipt
from app.rideshare_detour_cap_receipt import read_detour_cap_receipt, store_detour_cap_after_agreement_under_locks
from app.rideshare_detour_measurement import read_address_measurement_policy
from app.rideshare_detour_route import AddressDetourAnswer, prepare_address_detour_snapshot, select_address_axis
from app.rideshare_detour_snapshot import DETOUR_FREEZE_LEAD, lock_detour_snapshot_ride
from test_rideshare_detour_measurement_answer import ANCHORS, measured_trip, trip  # noqa: F401
from test_rideshare_detour_osrm import _reply, _router


POSTGRES = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL booking serialization")


@pytest.fixture
def cap_scene(request):
    _, _, ride_id, booking_id, point, _ = request.getfixturevalue("measured_trip")
    pin = point["lat"], point["lng"]
    router, _ = _router(
        _reply(ANCHORS, (400, 900, 400), (40, 90, 30)),
        _reply((*ANCHORS[:2], pin, *ANCHORS[2:]), (400, 1200, 1000, 400), (40, 70, 75, 30)),
    )
    road = router.measure_shared_address(ANCHORS[:2], (pin,), ANCHORS[2:], max_extra_seconds=100)
    config = settings.model_copy(update={"rideshare_detour_cap_receipts_enabled": True})
    rate = DetourRate(4, 10)
    with Session(engine) as session:
        ride = lock_detour_snapshot_ride(session, ride_id)
        booking = session.get(Booking, booking_id)
        cutoff = ride.depart_at - DETOUR_FREEZE_LEAD
        shown = cutoff - timedelta(minutes=15)
        now = cutoff - timedelta(minutes=10)
        proposal = json.loads(booking.meet_proposal)
        submitted = shown - timedelta(minutes=1)
        proposal["created_at"] = submitted.isoformat()
        proposal["submission_proof"] = {"submitted_at": submitted.isoformat(), "deadline_at": shown.isoformat()}
        booking.meet_proposal = json.dumps(proposal, sort_keys=True)
        booking.seats = 3
        booking.traveler_count = 2
        policy = read_address_measurement_policy(config)
        catalog = geo.fresh_catalog(session)
        answer = AddressDetourAnswer(ride.driver_id, proposal["proposal_id"], booking.meet_version, True, True)
        snapshot = prepare_address_detour_snapshot(
            ride, booking, answer, axis=select_address_axis(ride, catalog, policy.axes), catalog=catalog,
            agreement_enabled=True, v52_policy_enabled=True,
        )
        offer = make_detour_cap_offer(snapshot, booking, road, rate=rate, shown_at=shown, expires_at=cutoff)
        assert offer is not None and offer.maximum_rubles == 13
        passenger = DetourCapConfirmation(offer.offer_id, booking.passenger_id, offer.maximum_rubles, shown)
        driver = DetourCapConfirmation(offer.offer_id, ride.driver_id, offer.maximum_rubles, now)
        proof = confirm_detour_cap(offer, snapshot, booking, road, rate=rate, passenger=passenger, driver=driver, now=now)
        assert proof is not None
        session.commit()
    return proof, road, now, config


def _locked(session, proof):
    ride = lock_detour_snapshot_ride(session, proof.ride_id)
    booking = session.exec(select(Booking).where(Booking.id == proof.booking_id).with_for_update()).one()
    return ride, booking


def _stage_agreement(booking, proof, road, now, monkeypatch):
    with monkeypatch.context() as clock:
        clock.setattr(rideshare_detour, "utcnow", lambda: now)
        approved = rideshare_detour.approved_terms(
            booking, proof.kind, json.loads(booking.meet_proposal), proof.proposal_version,
            road_measurement=rideshare_detour.road_measurement_proof(road.measurement),
        )
    booking.detour_agreements_json = approved
    booking.meet_proposal = ""
    booking.meet_version += 1


def _read(session, proof):
    return read_detour_cap_receipt(session, proof.booking_id, proof.kind, proof.proposal_version)


def _record(session, ride, booking, proof, road, now, config):
    return store_detour_cap_after_agreement_under_locks(
        session, ride, booking, proof, road=road, now=now, config=config,
    )


def test_explicit_receipt_and_agreement_roll_back_together_then_replay(cap_scene, monkeypatch):
    proof, road, now, config = cap_scene
    with Session(engine) as session:
        ride, booking = _locked(session, proof)
        initial_price, initial_payment = booking.price, booking.pay_amount
        assert _read(session, proof) is None
        assert _record(session, ride, booking, proof, road, now, config) is None
        _stage_agreement(booking, proof, road, now, monkeypatch)
        assert _record(session, ride, booking, proof, road, now, config) == proof
        assert _read(session, proof) == proof
        session.rollback()

    with Session(engine) as session:
        ride, booking = _locked(session, proof)
        assert _read(session, proof) is None and booking.meet_proposal
        _stage_agreement(booking, proof, road, now, monkeypatch)
        assert _record(session, ride, booking, proof, road, now, config) == proof
        session.commit()

    with Session(engine) as session:
        ride, booking = _locked(session, proof)
        assert _record(session, ride, booking, proof, None, proof.expires_at + timedelta(minutes=1), config) == proof
        altered = replace(proof, maximum_rubles=proof.maximum_rubles + 1)
        assert _record(session, ride, booking, altered, None, now, config) is None
        assert _read(session, proof) == proof
        assert read_detour_cap_receipt(session, proof.booking_id, "dropoff", proof.proposal_version) is None
        assert (booking.price, booking.pay_amount) == (initial_price, initial_payment)


@pytest.mark.parametrize("change", ["off", "ride_terms", "road", "expiry", "travelers", "wrong_party", "legacy"])
def test_no_receipt_for_disabled_or_incomplete_approval(cap_scene, monkeypatch, change):
    proof, road, now, config = cap_scene
    with Session(engine) as session:
        ride, booking = _locked(session, proof)
        _stage_agreement(booking, proof, road, now, monkeypatch)
        if change == "off":
            config = Settings(_env_file=None)
            assert not config.rideshare_detour_cap_receipts_enabled
        elif change == "ride_terms":
            ride.terms_version += 1
        elif change == "road":
            road = replace(road, route_fingerprint="f" * 64)
        elif change == "expiry":
            now = proof.expires_at
        elif change == "travelers":
            booking.traveler_count = 1
        elif change == "wrong_party":
            proof = replace(proof, passenger_id=proof.passenger_id + 1)
        elif change == "legacy":
            terms = json.loads(booking.detour_agreements_json)
            terms[proof.kind].pop("road_measurement")
            booking.detour_agreements_json = json.dumps(terms)
        assert _record(session, ride, booking, proof, road, now, config) is None
        assert _read(session, proof) is None
        session.commit()
    with Session(engine) as session:
        assert _read(session, proof) is None


@POSTGRES
def test_two_serialized_approvals_can_replay_one_receipt(cap_scene, monkeypatch):
    proof, road, now, config = cap_scene
    barrier = Barrier(2)

    def approve():
        barrier.wait(timeout=5)
        with Session(engine) as session:
            ride, booking = _locked(session, proof)
            if booking.meet_proposal:
                _stage_agreement(booking, proof, road, now, monkeypatch)
            cap = _record(session, ride, booking, proof, road, now, config)
            session.commit()
            return cap

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(approve) for _ in range(2)]
        assert [future.result(timeout=8) for future in futures] == [proof, proof]
    with Session(engine) as session:
        assert len(session.exec(select(DetourCapReceipt).where(DetourCapReceipt.offer_id == proof.offer_id)).all()) == 1


def test_existing_receipt_protects_migration_and_cascades_with_booking(cap_scene, monkeypatch):
    proof, road, now, config = cap_scene
    with Session(engine) as session:
        ride, booking = _locked(session, proof)
        _stage_agreement(booking, proof, road, now, monkeypatch)
        assert _record(session, ride, booking, proof, road, now, config) == proof
        session.commit()

    alembic = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    revision = ScriptDirectory.from_config(alembic).get_revision("eb_detour_cap_receipt").module
    with engine.connect() as connection, connection.begin():
        with Operations.context(MigrationContext.configure(connection)):
            with pytest.raises(RuntimeError, match="while receipts exist"):
                revision.downgrade()
    with Session(engine) as session:
        session.delete(session.get(Booking, proof.booking_id))
        session.commit()
        assert _read(session, proof) is None
