"""Direct booking and exact-version consent for a synthetic baggage surcharge."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from threading import Barrier
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import rideshare_detour_fallback, rideshare_detour_fare
from app.baggage_fare_models import BookingBaggageFareAgreement
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, LedgerEntry, Payment, Ride, UserRole
from app.rideshare_bank_models import RideshareBankCheckout
from app.rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from app.rideshare_detour_snapshot_models import DetourGroupSnapshot, DetourGroupSnapshotMember
from app.timeutil import utcnow
from test_flows import _publish
from test_manual_ride_booking import _noon_tomorrow


CREATE = "/bookings/with-baggage-surcharge/commands/v1"
FLAG = "rideshare_baggage_surcharge_enabled"
PRICE = 500
SURCHARGE = 125
TRAVELERS = 2
CAPACITY = 3


@pytest.fixture
def trip(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "env", "dev")
    monkeypatch.setattr(settings, "rideshare_enabled", True)
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "rideshare_booking_traveler_count_enabled", True)
    monkeypatch.setattr(settings, FLAG, True)
    driver = user_factory("Водитель проверки доплаты за багаж", role=UserRole.driver)
    passenger = user_factory("Пассажир проверки доплаты за багаж")
    ride = _publish(client, driver, seats=CAPACITY, price=PRICE, depart_at=_noon_tomorrow())
    payload = {
        "ride_id": ride["id"],
        "seats": TRAVELERS,
        "traveler_count": TRAVELERS,
        "baggage_seats": 0,
        "large_baggage": True,
        "expected_price": PRICE,
        "expected_terms_version": ride["terms_version"],
        "expected_booking_mode": "manual",
        "baggage_surcharge_rubles": SURCHARGE,
        "baggage_fare_accepted": True,
    }
    return driver, passenger, payload


def _key(actor):
    return {**actor["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}


def _left(client, ride_id):
    return client.get(f"/rides/{ride_id}").json()["seats_left"]


def _created(client, passenger, payload):
    response = client.post(CREATE, headers=_key(passenger), json=payload)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _refused(response, code):
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == code


def _record_fixed_pickup(ride_id, booking_id, share):
    passage = {"branch_id": "baggage-fixture", "route_fingerprint": "a" * 64, "passage": 1}
    stamp = utcnow()
    with Session(engine) as session, session.begin():
        ride = session.get(Ride, ride_id)
        booking = session.get(Booking, booking_id)
        ride.actual_departed_at = stamp
        booking.meet_version += 2
        booking.detour_agreements_json = json.dumps({
            "pickup": {"proposal_id": "fixture-pickup", "proposal_version": 1, "shared_branch": passage},
        })
        cutoff = ride.depart_at - timedelta(hours=2)
        session.add(DetourGroupSnapshot(
            ride_id=ride_id, ride_terms_version=ride.terms_version, planned_depart_at=ride.depart_at,
            cutoff_at=cutoff, captured_at=stamp, reason="early_departure",
        ))
        observation = DetourContributionObservation(
            ride_id=ride_id, **passage, ride_terms_version=ride.terms_version, composition_generation=1,
            planned_depart_at=ride.depart_at, cutoff_at=cutoff, observed_at=stamp - timedelta(minutes=1),
            fixed_at=stamp, fixed_reason="early_departure", policy_generation=1, reference_revision=0,
            rate_generation=1, rubles_per_km=10, road_fingerprint="b" * 64, graph_fingerprint="c" * 64,
            proof_fingerprint="d" * 64, total_rubles=share, member_count=1, split_available=True,
            confirmed_travelers=TRAVELERS, minimum_travelers=TRAVELERS,
        )
        session.add(observation)
        session.flush()
        session.add(DetourGroupSnapshotMember(
            ride_id=ride_id, **passage, booking_id=booking_id, traveler_count=TRAVELERS,
            booking_meet_version=booking.meet_version, kind="pickup", proposal_version=1,
        ))
        session.add(DetourContributionObservationMember(
            observation_id=observation.id, booking_id=booking_id, booking_meet_version=booking.meet_version,
            traveler_count=TRAVELERS, cap_offer_id="p" * 24, maximum_rubles=share, amount_rubles=share,
            pickup_proposal_id="fixture-pickup", pickup_proposal_version=1, pickup_receipt_offer_id="p" * 24,
        ))


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL seat and agreement locks")
def test_competing_baggage_confirmations_save_only_the_winning_agreement(client, trip, user_factory):
    driver, passenger, payload = trip
    other_passenger = user_factory("Второй участник гонки за место с багажом")
    bookings = [_created(client, actor, payload) for actor in (passenger, other_passenger)]
    versions = [client.get(f"/bookings/{booking_id}/baggage-fare", headers=driver["auth"]).json()["quote"]["version"]
                for booking_id in bookings]
    headers = [_key(driver) for booking_id in bookings]
    gate = Barrier(2)

    def confirm(index):
        gate.wait(timeout=5)
        return client.post(
            f"/bookings/{bookings[index]}/commands/v1/confirm-baggage-surcharge",
            headers=headers[index], json={"version": versions[index], "capacity_confirmed": True},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        submits = [pool.submit(confirm, index) for index in range(len(bookings))]
        replies = [submit.result(timeout=15) for submit in submits]
    assert sorted(reply.status_code for reply in replies) == [200, 409]
    winner = next(reply.json()["id"] for reply in replies if reply.status_code == 200)
    loser = next(booking_id for booking_id in bookings if booking_id != winner)
    for booking_id in bookings:
        response = client.get(f"/bookings/{booking_id}/baggage-fare", headers=driver["auth"]).json()
        assert (response["receipt"] is not None) == (booking_id == winner)
    with Session(engine) as session:
        assert session.get(Booking, winner).status == BookingStatus.confirmed
        assert session.get(Booking, loser).status == BookingStatus.pending
    assert _left(client, payload["ride_id"]) == CAPACITY - TRAVELERS


@pytest.mark.parametrize(("setting", "value"), [(FLAG, False), ("env", "prod")])
def test_surcharge_is_hidden_and_cannot_be_created_outside_opted_in_dev(client, trip, monkeypatch, setting, value):
    _, passenger, payload = trip
    assert client.get("/bookings/capabilities").json()["baggage_surcharge"] is True
    monkeypatch.setattr(settings, setting, value)

    assert "baggage_surcharge" not in client.get("/bookings/capabilities").json()
    denied = client.post(CREATE, headers=_key(passenger), json=payload)
    assert denied.status_code == 404, denied.text
    assert _left(client, payload["ride_id"]) == CAPACITY
    with Session(engine) as session:
        assert session.exec(select(Booking.id).where(Booking.ride_id == payload["ride_id"])).first() is None


@pytest.mark.parametrize(("agreement_enabled", "fare_enabled"), [(True, False), (False, True)])
def test_combined_request_is_rejected_when_the_detour_fare_is_unavailable(
    client, trip, monkeypatch, agreement_enabled, fare_enabled,
):
    _, passenger, payload = trip
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", agreement_enabled)
    monkeypatch.setattr(rideshare_detour_fare, "fare_quote_enabled", lambda session, config: fare_enabled)
    denied = client.post(CREATE, headers=_key(passenger), json={**payload, "route_detour": True})
    _refused(denied, "baggage_detour_fare_unavailable")
    with Session(engine) as session:
        assert session.exec(select(Booking.id).where(Booking.ride_id == payload["ride_id"])).first() is None


@pytest.mark.parametrize("accompanied_minor", [False, True])
def test_legacy_wire_route_cannot_spend_the_surcharge_create_key(client, trip, accompanied_minor):
    driver, passenger, payload = trip
    if accompanied_minor:
        payload.update(minor_passenger=True, minor_accompanied=True, minor_guardian_name="Тест Взрослый",
                       minor_guardian_phone="+12025550118")
    headers = _key(passenger)
    ride_id = payload["ride_id"]

    wrong_route = client.post("/bookings/commands/v1", headers=headers, json=payload)
    assert wrong_route.status_code == 422, wrong_route.text
    with Session(engine) as session:
        assert session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).first() is None

    created = client.post(CREATE, headers=headers, json=payload)
    assert created.status_code == 200, created.text
    pending = created.json()
    booking_id = pending["id"]
    assert pending["status"] == "pending"
    assert pending["manual_request_expires_at"]
    assert pending["baggage_surcharge_requested"] is True
    assert (pending["seats"], pending["traveler_count"], pending["baggage_seats"]) == (TRAVELERS, TRAVELERS, 0)
    assert pending["price"] == PRICE * TRAVELERS
    assert "baggage_surcharge_rubles" not in pending
    assert _left(client, ride_id) == CAPACITY

    details = client.get(f"/bookings/{booking_id}/details", headers=passenger["auth"])
    assert details.status_code == 200, details.text
    assert details.json()["baggage_surcharge_requested"] is True
    queue = client.get("/driver/bookings", headers=driver["auth"]).json()
    queued = next(row for row in queue if row["booking_id"] == booking_id)
    assert queued["baggage_surcharge_requested"] is True
    assert "baggage_surcharge_rubles" not in queued

    repeated = client.post(CREATE, headers=headers, json=payload)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["id"] == booking_id
    assert client.post("/bookings/commands/v1", headers=headers, json=payload).status_code == 422

    changed = {**payload, "baggage_surcharge_rubles": SURCHARGE + 1}
    _refused(client.post(CREATE, headers=headers, json=changed), "idempotency_key_reused")
    _refused(client.post(CREATE, headers=_key(passenger), json=changed), "baggage_fare_changed")
    legacy_payload = {"ride_id": ride_id, "seats": TRAVELERS, "large_baggage": True}
    _refused(client.post("/bookings/commands/v1", headers=_key(passenger), json=legacy_payload), "baggage_fare_changed")
    assert _left(client, ride_id) == CAPACITY


def test_only_exact_driver_confirmation_reserves_places_and_saves_the_receipt(client, trip, user_factory, monkeypatch):
    driver, passenger, payload = trip
    outsider = user_factory("Посторонний к доплате за багаж")
    ride_id = payload["ride_id"]
    booking_id = _created(client, passenger, payload)
    state_path = f"/bookings/{booking_id}/baggage-fare"
    legacy_path = f"/bookings/{booking_id}/confirm"
    confirm_path = f"/bookings/{booking_id}/commands/v1/confirm-baggage-surcharge"

    read = client.get(state_path, headers=driver["auth"])
    assert read.status_code == 200, read.text
    assert read.headers["Cache-Control"] == "no-store"
    initial = read.json()
    version = initial["quote"]["version"]
    breakdown = {
        "version": version,
        "section_rubles": PRICE * TRAVELERS,
        "detour_rubles": 0,
        "baggage_rubles": SURCHARGE,
        "total_rubles": PRICE * TRAVELERS + SURCHARGE,
    }
    assert initial == {
        "quote": {**breakdown, "passenger_accepted": True, "driver_accepted": False, "can_accept": False},
        "receipt": None,
    }
    ack = {"version": version, "capacity_confirmed": True}
    assert client.get(state_path, headers=outsider["auth"]).status_code == 403
    assert client.post(state_path, headers=outsider["auth"], json={"version": version}).status_code == 403
    assert client.post(confirm_path, headers=_key(outsider), json=ack).status_code == 403
    assert client.post(confirm_path, headers=_key(passenger), json=ack).status_code == 403
    _refused(client.post(state_path, headers=driver["auth"], json={"version": version}),
             "booking_baggage_surcharge_ack_required")

    monkeypatch.setattr(settings, FLAG, False)
    _refused(client.post(legacy_path, headers=driver["auth"]), "booking_baggage_surcharge_ack_required")
    assert client.post(confirm_path, headers=_key(driver), json=ack).status_code == 404
    monkeypatch.setattr(settings, FLAG, True)
    _refused(client.post(f"/bookings/{booking_id}/commands/v1/confirm", headers=_key(driver)),
             "booking_baggage_surcharge_ack_required")
    assert client.post(confirm_path, headers=_key(driver), json={**ack, "capacity_confirmed": False}).status_code == 422
    wrong_version = {**ack, "version": "0" * 64}
    _refused(client.post(confirm_path, headers=_key(driver), json=wrong_version), "baggage_fare_changed")
    assert _left(client, ride_id) == CAPACITY
    assert client.get(state_path, headers=driver["auth"]).json() == initial

    headers = _key(driver)
    for _ in range(2):
        confirmed = client.post(confirm_path, headers=headers, json=ack)
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["id"] == booking_id
        assert confirmed.json()["status"] == "confirmed"
        assert confirmed.json()["price"] == PRICE * TRAVELERS
        assert _left(client, ride_id) == CAPACITY - TRAVELERS
    _refused(client.post(confirm_path, headers=headers, json=wrong_version), "idempotency_key_reused")
    _refused(client.post(confirm_path, headers=_key(driver), json=wrong_version), "baggage_fare_changed")
    for actor in (driver, passenger):
        _refused(client.post(
            f"/bookings/{booking_id}/pay-agreement", headers=actor["auth"],
            json={"pay_amount": breakdown["total_rubles"]},
        ), "booking_baggage_fare_separate")

    for actor in (driver, passenger):
        state = client.get(state_path, headers=actor["auth"]).json()
        agreement = state["receipt"]
        assert state["quote"] is None
        assert agreement["current"] is True
        assert agreement["agreed_at"]
        assert {field: agreement[field] for field in breakdown} == breakdown

    with Session(engine) as session, session.begin():
        booking = session.get(Booking, booking_id)
        assert (booking.price, booking.pay_amount, booking.paid) == (PRICE * TRAVELERS, PRICE * TRAVELERS, False)
        assert booking.baggage_surcharge_rubles == SURCHARGE
        saved = session.exec(select(BookingBaggageFareAgreement).where(
            BookingBaggageFareAgreement.booking_id == booking_id,
        )).one()
        assert saved.breakdown == breakdown
        assert saved.passenger_accepted_at is not None
        assert saved.driver_accepted_at is not None
        booking.status = BookingStatus.done
        booking.done_at = utcnow()

    finished = client.get(f"/trips/{booking_id}/receipt", headers=passenger["auth"])
    assert finished.status_code == 200, finished.text
    assert finished.json()["baggage_fare_agreement"] == {**agreement, "current": False}
    assert (finished.json()["amount"], finished.json()["paid"]) == (PRICE * TRAVELERS, False)
    with Session(engine) as session:
        for model in (Payment, LedgerEntry, RideshareBankCheckout):
            assert session.exec(select(model.id).where(model.booking_id == booking_id)).first() is None


def test_pending_price_change_requires_passenger_to_accept_the_new_snapshot(client, trip):
    driver, passenger, payload = trip
    ride_id = payload["ride_id"]
    booking_id = _created(client, passenger, payload)
    state_path = f"/bookings/{booking_id}/baggage-fare"
    confirm_path = f"/bookings/{booking_id}/commands/v1/confirm-baggage-surcharge"
    initial = client.get(state_path, headers=passenger["auth"]).json()["quote"]

    new_price = PRICE - 50
    edit = client.patch(f"/rides/{ride_id}", headers=driver["auth"], json={"price": new_price})
    assert edit.status_code == 200, edit.text
    fresh = client.get(state_path, headers=passenger["auth"]).json()["quote"]
    assert fresh["version"] != initial["version"]
    assert fresh["total_rubles"] == new_price * TRAVELERS + SURCHARGE
    assert (fresh["passenger_accepted"], fresh["driver_accepted"], fresh["can_accept"]) == (False, False, True)

    ack = {"version": fresh["version"], "capacity_confirmed": True}
    old_ack = {**ack, "version": initial["version"]}
    _refused(client.post(confirm_path, headers=_key(driver), json=old_ack), "baggage_fare_changed")
    _refused(client.post(confirm_path, headers=_key(driver), json=ack), "baggage_fare_changed")
    _refused(client.post(state_path, headers=passenger["auth"], json={"version": initial["version"]}),
             "baggage_fare_changed")
    assert _left(client, ride_id) == CAPACITY

    accepted = client.post(state_path, headers=passenger["auth"], json={"version": fresh["version"]})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["quote"]["passenger_accepted"] is True
    assert accepted.json()["receipt"] is None
    confirmation_key = _key(driver)
    confirmed = client.post(confirm_path, headers=confirmation_key, json=ack)
    assert confirmed.status_code == 200, confirmed.text
    assert _left(client, ride_id) == CAPACITY - TRAVELERS
    final = client.get(state_path, headers=passenger["auth"]).json()
    assert final["quote"] is None
    assert final["receipt"]["version"] == fresh["version"]
    assert final["receipt"]["total_rubles"] == new_price * TRAVELERS + SURCHARGE

    edited_again = client.patch(f"/rides/{ride_id}", headers=driver["auth"], json={"price": new_price - 50})
    assert edited_again.status_code == 200, edited_again.text
    reopened = client.get(state_path, headers=driver["auth"]).json()
    assert reopened["quote"]["version"] != fresh["version"]
    assert reopened["receipt"]["current"] is False
    _refused(client.post(state_path, headers=driver["auth"], json={"version": fresh["version"]}),
             "baggage_fare_changed")
    _refused(client.post(confirm_path, headers=_key(driver), json=ack), "baggage_fare_changed")
    assert client.post(confirm_path, headers=confirmation_key, json=ack).status_code == 200
    assert _left(client, ride_id) == CAPACITY - TRAVELERS

    negotiable = client.patch(f"/rides/{ride_id}", headers=driver["auth"], json={"price": 0})
    assert negotiable.status_code == 200, negotiable.text
    without_known_base = client.get(state_path, headers=passenger["auth"]).json()
    assert without_known_base["quote"] is None
    assert without_known_base["receipt"]["current"] is False
    assert without_known_base["receipt"]["total_rubles"] == new_price * TRAVELERS + SURCHARGE


@pytest.mark.parametrize("confirmed", [False, True])
def test_cancel_returns_only_reserved_passenger_seats(client, trip, confirmed):
    driver, passenger, payload = trip
    booking_id = _created(client, passenger, payload)
    state_path = f"/bookings/{booking_id}/baggage-fare"
    version = client.get(state_path, headers=driver["auth"]).json()["quote"]["version"]
    if confirmed:
        reply = client.post(
            f"/bookings/{booking_id}/commands/v1/confirm-baggage-surcharge", headers=_key(driver),
            json={"version": version, "capacity_confirmed": True},
        )
        assert reply.status_code == 200, reply.text
    cancelled = client.post(f"/bookings/{booking_id}/cancel", headers=passenger["auth"])
    assert cancelled.status_code == 200, cancelled.text
    assert _left(client, payload["ride_id"]) == CAPACITY
    state = client.get(state_path, headers=driver["auth"]).json()
    assert state["quote"] is None
    assert (state["receipt"] is not None) == confirmed
    if confirmed:
        assert state["receipt"]["current"] is False


def test_fixed_detour_after_departure_requires_two_fresh_acceptances(client, trip, monkeypatch):
    driver, passenger, payload = trip
    ride_id = payload["ride_id"]
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_contribution_observation_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_contribution_read_enabled", True)
    if engine.dialect.name == "sqlite":
        monkeypatch.setattr(rideshare_detour_fare, "fare_quote_enabled", lambda session, config: True)
    booking_id = _created(client, passenger, {**payload, "route_detour": True})
    _refused(client.post(CREATE, headers=_key(passenger), json=payload), "baggage_fare_changed")
    state_path = f"/bookings/{booking_id}/baggage-fare"
    confirm_path = f"/bookings/{booking_id}/commands/v1/confirm-baggage-surcharge"
    pending = client.get(state_path, headers=driver["auth"]).json()["quote"]
    assert (pending["detour_rubles"], pending["total_rubles"]) == (None, None)

    ack = {"version": pending["version"], "capacity_confirmed": True}
    confirmed = client.post(confirm_path, headers=_key(driver), json=ack)
    assert confirmed.status_code == 200, confirmed.text
    current = client.get(state_path, headers=passenger["auth"]).json()
    assert current["receipt"] is None
    assert current["quote"]["driver_accepted"] is True
    assert current["quote"]["total_rubles"] is None

    share = 70
    _record_fixed_pickup(ride_id, booking_id, share)

    fresh = client.get(state_path, headers=passenger["auth"]).json()["quote"]
    assert fresh["version"] != pending["version"]
    assert (fresh["detour_rubles"], fresh["total_rubles"]) == (share, PRICE * TRAVELERS + SURCHARGE + share)
    assert (fresh["passenger_accepted"], fresh["driver_accepted"]) == (False, False)
    _refused(client.post(state_path, headers=driver["auth"], json={"version": pending["version"]}),
             "baggage_fare_changed")
    body = {"version": fresh["version"]}
    accepted = client.post(state_path, headers=driver["auth"], json=body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["quote"]["driver_accepted"] is True
    assert accepted.json()["receipt"] is None
    agreed = client.post(state_path, headers=passenger["auth"], json=body)
    assert agreed.status_code == 200, agreed.text
    assert agreed.json()["quote"] is None
    assert agreed.json()["receipt"]["total_rubles"] == fresh["total_rubles"]
    assert _left(client, ride_id) == CAPACITY - TRAVELERS

    # The fallback command clears the terms before switching to the original stop.
    with Session(engine) as session, session.begin():
        booking = session.get(Booking, booking_id)
        booking.detour_agreements_json = ""
        rideshare_detour_fallback.restore_original_stop(booking, "pickup")
        assert booking.route_detour is True
    fallback_state = client.get(state_path, headers=passenger["auth"]).json()
    assert fallback_state["receipt"]["current"] is False
    fallback_quote = fallback_state["quote"]
    assert fallback_quote["version"] != fresh["version"]
    assert fallback_quote["detour_rubles"] == 0
    assert fallback_quote["total_rubles"] == PRICE * TRAVELERS + SURCHARGE
    for actor in (driver, passenger):
        accepted = client.post(state_path, headers=actor["auth"], json={"version": fallback_quote["version"]})
        assert accepted.status_code == 200, accepted.text
    assert accepted.json()["receipt"]["total_rubles"] == PRICE * TRAVELERS + SURCHARGE
    assert _left(client, ride_id) == CAPACITY - TRAVELERS
    with Session(engine) as session, session.begin():
        booking = session.get(Booking, booking_id)
        booking.meet_proposal = json.dumps({"kind": "pickup", "point": {"lat": 52.1, "lng": 58.1}})
    snap = client.get(state_path, headers=passenger["auth"]).json()
    assert snap["receipt"]["current"] is True
    assert snap["receipt"]["detour_rubles"] == 0
