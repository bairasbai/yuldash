"""Fallback changes must preserve a live booking, consent, and replay semantics."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import rideshare_detour, rideshare_detour_fallback
from app.config import Settings, settings
from app.db import engine
from app.models import Booking, BookingStatus, LedgerEntry, Payment, Ride
from app.ride_stops import VILLAGE_KINDS, stop_point
from app.routers import bookings, meeting, rides
from app.timeutil import utcnow
from test_rideshare_detour_agreement import _agree, _propose
from test_rideshare_detour_emergency import _depart, agreed_trip as agreed_fixture, trip as trip_fixture


agreed_trip = agreed_fixture
trip = trip_fixture


@pytest.fixture
def enabled(agreed_trip, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_detour_fallback_enabled", True)
    return agreed_trip


def _path(booking_id):
    return f"/bookings/{booking_id}/detour/fallback-offer"


def _proposal(booking_id, kind="pickup", offer_id="fallback-choice-1", *, expected_revision=0):
    with Session(engine) as session:
        term = rideshare_detour.agreements(session.get(Booking, booking_id))[kind]
    return {"offer_id": offer_id, "kind": kind, "agreement_id": term["proposal_id"],
            "agreement_version": term["proposal_version"], "expected_revision": expected_revision}


def _decision(proposal, decision="accept"):
    return {key: value for key, value in proposal.items() if key != "expected_revision"} | {
        "revision": proposal["expected_revision"] + 1, "decision": decision,
    }


def _propose_fallback(client, driver, booking_id, proposal=None):
    return client.post(_path(booking_id), headers=driver["auth"], json=proposal or _proposal(booking_id))


def _answer(client, actor, booking_id, decision):
    return client.post(_path(booking_id) + "/answer", headers=actor["auth"], json=decision)


def _snapshot(booking_id):
    with Session(engine) as session:
        stored = session.get(Booking, booking_id)
        ride = session.get(Ride, stored.ride_id)
        return {
            "status": stored.status, "seats": stored.seats, "price": stored.price,
            "method": stored.pay_method, "pay": stored.pay_amount, "leg_free": ride.leg_free,
        }


def _financial_snapshot():
    # Earlier tests may have committed unrelated rows to the shared test database.
    with Session(engine) as session:
        payments = session.exec(select(Payment).order_by(Payment.id))
        ledger_entries = session.exec(select(LedgerEntry).order_by(LedgerEntry.id))
        return {
            "payments": [payment.model_dump() for payment in payments],
            "ledger": [entry.model_dump() for entry in ledger_entries],
        }


def _term(booking_id, kind):
    with Session(engine) as session:
        return rideshare_detour.agreements(session.get(Booking, booking_id)).get(kind)


def _require_response(response, code=200):
    assert response.status_code == code, response.text
    return response.json()


def test_missing_flag_leaves_original_detour_alone(client, agreed_trip):
    driver, _, _, bid = agreed_trip
    assert Settings(_env_file=None).rideshare_detour_fallback_enabled is False
    _require_response(client.get(_path(bid), headers=driver["auth"]), 404)
    _require_response(_propose_fallback(client, driver, bid), 404)
    assert _term(bid, "pickup")


def test_actor_roles_and_private_projection(client, enabled, user_factory):
    driver, passenger, _, bid = enabled
    unrelated = user_factory("Посторонний участник")
    body = _proposal(bid)

    _require_response(client.get(_path(bid), headers=unrelated["auth"]), 403)
    driver_view = _require_response(client.get(_path(bid), headers=driver["auth"]))
    assert driver_view["can_propose"] and driver_view["pending"] is None
    assert driver_view["targets"] == [
        {"kind": "pickup", "agreement_id": body["agreement_id"],
         "agreement_version": body["agreement_version"], "fallback": "Ургаза"}
    ]
    passenger_view = _require_response(client.get(_path(bid), headers=passenger["auth"]))
    assert not passenger_view["can_propose"] and not passenger_view["can_accept"] and passenger_view["targets"] == []
    _require_response(_propose_fallback(client, passenger, bid, body), 403)
    receipt = _propose_fallback(client, driver, bid, body)
    assert receipt.headers["cache-control"] == "no-store"
    assert _require_response(receipt) == {"offer_id": body["offer_id"], "revision": 1}

    for actor, can_propose in ((driver, False), (passenger, False)):
        state = client.get(_path(bid), headers=actor["auth"])
        assert state.headers["cache-control"] == "no-store"
        assert state.json()["can_propose"] is can_propose
        assert state.json()["can_accept"] is (actor is passenger)
        assert state.json()["targets"] == []
        assert state.json()["pending"]["fallback"] == "Ургаза"
        assert {"lat", "lng", "note", "landmark_id", "driver_id", "passenger_id"}.isdisjoint(state.json()["pending"])

    details = _require_response(client.get(f"/bookings/{bid}/details", headers=passenger["auth"]))
    assert "detour_fallback_offers_json" not in details
    assert body["offer_id"] not in str(details)
    _require_response(_answer(client, driver, bid, _decision(body)), 403)
    _require_response(_answer(client, passenger, bid, _decision(body, "withdraw")), 403)
    _require_response(_answer(client, unrelated, bid, _decision(body)), 403)
    assert _term(bid, "pickup")


def test_role_scoped_receipt_stays_minimal_after_departure_and_never_changes_state(client, enabled, user_factory):
    driver, passenger, rid, bid = enabled
    unrelated = user_factory("Другой пассажир")
    body = _proposal(bid)
    params = {"offer_id": body["offer_id"]}
    assert _require_response(client.get(_path(bid), headers=driver["auth"], params=params)) == {"receipt": None}
    offered = _require_response(_propose_fallback(client, driver, bid, body))
    assert _require_response(client.get(_path(bid), headers=passenger["auth"], params=params)) == {"receipt": offered}
    decided = _require_response(_answer(client, passenger, bid, _decision(body, "decline")))
    _depart(client, driver, rid)

    for actor in (driver, passenger):
        result = client.get(_path(bid), headers=actor["auth"], params=params)
        assert result.headers["cache-control"] == "no-store"
        assert _require_response(result) == {"receipt": decided}
        unknown = client.get(_path(bid), headers=actor["auth"], params={"offer_id": "unrelated-offer"})
        assert unknown.headers["cache-control"] == "no-store"
        assert _require_response(unknown) == {"receipt": None}
    _require_response(client.get(_path(bid), headers=unrelated["auth"], params=params), 403)
    _require_response(client.get(_path(bid), params=params), 401)
    assert _term(bid, "pickup")


def test_rollout_switch_between_read_write_and_answer(client, enabled, monkeypatch):
    driver, passenger, _, bid = enabled
    body = _proposal(bid)
    assert _require_response(client.get(_path(bid), headers=driver["auth"]))["targets"]
    monkeypatch.setattr(settings, "rideshare_detour_fallback_enabled", False)
    _require_response(_propose_fallback(client, driver, bid, body), 404)
    params = {"offer_id": body["offer_id"]}
    assert _require_response(client.get(_path(bid), headers=driver["auth"], params=params)) == {"receipt": None}
    monkeypatch.setattr(settings, "rideshare_detour_fallback_enabled", True)
    _require_response(_propose_fallback(client, driver, bid, body))
    monkeypatch.setattr(settings, "rideshare_detour_fallback_enabled", False)
    view = _require_response(client.get(_path(bid), headers=passenger["auth"]))
    assert view["can_accept"] and view["pending"]["offer_id"] == body["offer_id"]
    accepted = _require_response(_answer(client, passenger, bid, _decision(body)))
    assert _require_response(client.get(_path(bid), headers=driver["auth"], params=params)) == {"receipt": accepted}


@pytest.mark.parametrize(("kind", "unchanged"), [("pickup", "dropoff"), ("dropoff", "pickup")])
def test_accept_changes_only_agreed_point_and_preserves_seats_fare_and_other_detour(client, enabled, kind, unchanged):
    driver, passenger, rid, bid = enabled
    with Session(engine) as session:
        drop = stop_point(session.get(Ride, rid), "Бурибай")
        booking = session.get(Booking, bid)
        booking.arriving_at = utcnow()
        booking.driver_phase = "arriving"
        booking.arrival_verified = True
        booking.control_call_at = booking.arriving_at
        booking.control_call_epoch = 4
        session.add(booking)
        session.commit()
    point = {"lat": drop.lat, "lng": drop.lng, "note": "Синий знак рядом"}
    assert _propose(client, passenger, bid, point, version=2, proposal_id="detour-drop",
                    fallback="Бурибай", kind="dropoff").status_code == 200
    assert _agree(client, driver, bid, version=3, proposal_id="detour-drop").status_code == 200

    before = _snapshot(bid)
    financial_before = _financial_snapshot()
    body = _proposal(bid, kind)
    other = _term(bid, unchanged)
    _require_response(_propose_fallback(client, driver, bid, body))
    assert _snapshot(bid) == before and _term(bid, kind)
    assert _financial_snapshot() == financial_before

    answer = _decision(body)
    assert _require_response(_answer(client, passenger, bid, answer))["decision"] == "accept"
    assert _snapshot(bid) == before
    assert _financial_snapshot() == financial_before
    assert _term(bid, kind) is None and _term(bid, unchanged) == other
    with Session(engine) as session:
        stored = session.get(Booking, bid)
        prefix = "meet_" if kind == "pickup" else "alight_"
        preserved = "meet_" if unchanged == "pickup" else "alight_"
        assert [getattr(stored, prefix + key) for key in ("lat", "lng", "note", "landmark_id")] == [None, None, "", None]
        assert getattr(stored, preserved + "lat") is not None
        assert stored.meet_version == 5
        assert stored.pickup_stop == "Ургаза" and stored.dropoff_stop == "Бурибай"
        if kind == "pickup":
            assert stored.arriving_at is stored.control_call_at is None
            assert not stored.driver_phase and not stored.arrival_verified and stored.control_call_epoch == 5
        else:
            assert stored.arriving_at == stored.control_call_at
            assert stored.driver_phase == "arriving" and stored.arrival_verified and stored.control_call_epoch == 4

    assert _require_response(_answer(client, passenger, bid, answer))["decision"] == "accept"
    assert _financial_snapshot() == financial_before
    with Session(engine) as session:
        assert session.get(Booking, bid).meet_version == 5


@pytest.mark.parametrize("decision", ["decline", "withdraw"])
def test_decline_or_withdraw_leaves_agreement_and_replay_does_not_spend_limit(client, enabled, monkeypatch, decision):
    driver, passenger, _, bid = enabled
    monkeypatch.setattr(settings, "meeting_point_max_changes", 1)
    body = _proposal(bid)
    agreement = _term(bid, "pickup")
    before = _snapshot(bid)
    receipt = _require_response(_propose_fallback(client, driver, bid, body))
    actor = driver if decision == "withdraw" else passenger
    saved = _require_response(_answer(client, actor, bid, _decision(body, decision)))
    assert _require_response(_answer(client, actor, bid, _decision(body, decision))) == saved
    assert _require_response(_propose_fallback(client, driver, bid, body)) == receipt

    new = _proposal(bid, offer_id="fallback-choice-2", expected_revision=1)
    assert _require_response(_propose_fallback(client, driver, bid, new), 409)["detail"]["code"] == "detour_fallback_limit"
    assert _term(bid, "pickup") == agreement and _snapshot(bid) == before


def test_departure_blocks_new_choice_but_original_receipts_stay_replayable(client, enabled):
    driver, passenger, rid, bid = enabled
    body = _proposal(bid)
    original_offer = _require_response(_propose_fallback(client, driver, bid, body))
    saved = _require_response(_answer(client, driver, bid, _decision(body, "withdraw")))
    next_body = _proposal(bid, offer_id="fallback-after-withdraw", expected_revision=1)
    _require_response(_propose_fallback(client, driver, bid, next_body))
    _depart(client, driver, rid)

    assert _require_response(_propose_fallback(client, driver, bid, body)) == original_offer
    assert _require_response(_answer(client, driver, bid, _decision(body, "withdraw"))) == saved
    _require_response(_answer(client, passenger, bid, _decision(body, "accept")), 409)
    assert _require_response(_answer(client, passenger, bid, _decision(next_body)), 409)["detail"]["code"] == "detour_fallback_stage"
    assert _term(bid, "pickup")


def test_failed_choice_keeps_offer_and_agreement_then_works_after_flag_off(client, enabled, monkeypatch):
    driver, passenger, _, bid = enabled
    body = _proposal(bid)
    _require_response(_propose_fallback(client, driver, bid, body))
    with Session(engine) as session:
        stored = session.get(Booking, bid)
        stored.meet_proposal = '{"proposal_id":"ordinary-in-progress"}'
        session.add(stored)
        session.commit()
    refusal = _require_response(_answer(client, passenger, bid, _decision(body)), 409)
    assert refusal["detail"]["code"] == "detour_fallback_meeting_pending"
    assert _term(bid, "pickup")
    view = _require_response(client.get(_path(bid), headers=passenger["auth"]))
    assert view["pending"]["decision"] is None and not view["can_accept"]
    with Session(engine) as session:
        stored = session.get(Booking, bid)
        stored.meet_proposal = ""
        session.add(stored)
        session.commit()
    monkeypatch.setattr(settings, "rideshare_detour_fallback_enabled", False)
    assert _require_response(_answer(client, passenger, bid, _decision(body)))["decision"] == "accept"
    assert _term(bid, "pickup") is None


def test_new_exact_agreement_invalidates_prior_offer_without_changing_the_new_point(client, enabled, monkeypatch):
    driver, passenger, rid, bid = enabled
    body = _proposal(bid)
    _require_response(_propose_fallback(client, driver, bid, body))
    with Session(engine) as session:
        stop = stop_point(session.get(Ride, rid), "Ургаза")
    point = {"lat": stop.lat, "lng": stop.lng, "note": "Новая встреча у знака"}
    _require_response(_propose(client, passenger, bid, point, version=2, proposal_id="new-detour"))
    _require_response(_agree(client, driver, bid, version=3, proposal_id="new-detour"))
    refusal = _require_response(_answer(client, passenger, bid, _decision(body)), 409)
    assert refusal["detail"]["code"] == "detour_fallback_stale"
    assert _term(bid, "pickup")["proposal_id"] == "new-detour"
    fresh = _proposal(bid, offer_id="fresh-choice", expected_revision=1)
    _require_response(_propose_fallback(client, driver, bid, fresh))
    monkeypatch.setattr(rideshare_detour_fallback.ride_stops, "stop_point", lambda *_, entry=None: None)
    _require_response(_answer(client, passenger, bid, _decision(fresh)), 409)
    assert _term(bid, "pickup")["proposal_id"] == "new-detour"


@pytest.mark.parametrize("stage", [BookingStatus.onboard, BookingStatus.cancelled, BookingStatus.done])
def test_later_booking_stages_keep_old_agreement_and_dont_apply_new_terms(client, enabled, stage):
    driver, passenger, _, bid = enabled
    body = _proposal(bid)
    _require_response(_propose_fallback(client, driver, bid, body))
    prior = _term(bid, "pickup")
    with Session(engine) as session:
        stored = session.get(Booking, bid)
        stored.status = stage
        if stage == BookingStatus.onboard:
            stored.onboard_at = utcnow()
        session.add(stored)
        session.commit()
    refusal = _require_response(_answer(client, passenger, bid, _decision(body)), 409)
    assert refusal["detail"]["code"] == "detour_fallback_stage"
    assert _term(bid, "pickup") == prior


def test_an_exact_receipt_can_replay_after_done_but_changed_payload_cannot(client, enabled):
    driver, passenger, _, bid = enabled
    body = _proposal(bid)
    _require_response(_propose_fallback(client, driver, bid, body))
    assert _require_response(_propose_fallback(client, driver, bid, body | {"expected_revision": 1}), 409)
    response = _require_response(_answer(client, passenger, bid, _decision(body)))
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.status = BookingStatus.done
        booking.done_at = utcnow()
        session.add(booking)
        session.commit()

    assert _require_response(_answer(client, passenger, bid, _decision(body))) == response
    _require_response(_answer(client, passenger, bid, _decision(body, "decline")), 409)
    _require_response(_answer(client, passenger, bid, _decision(body) | {"kind": "dropoff"}), 409)
    _require_response(client.get(_path(bid), headers=driver["auth"]), 409)


def _competing_calls(first, second, install_pause):
    first_locked, second_at_lock, release = Event(), Event(), Event()

    def pause():
        first_locked.set()
        if not release.wait(timeout=12):
            raise TimeoutError("competing detour operation never reached the ride lock")

    def observe_lock(conn, cursor, statement, parameters, context, executemany):
        query = " ".join(statement.lower().split())
        if first_locked.is_set() and " from ride where ride.id " in query and query.endswith(" for update"):
            second_at_lock.set()

    install_pause(pause)
    event.listen(engine, "before_cursor_execute", observe_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_call = pool.submit(first)
            try:
                assert first_locked.wait(timeout=12)
                second_call = pool.submit(second)
                assert second_at_lock.wait(timeout=12)
                assert not second_call.done()
            finally:
                release.set()
            return first_call.result(timeout=24), second_call.result(timeout=24)
    finally:
        event.remove(engine, "before_cursor_execute", observe_lock)


def _pause_first_fallback_lock(monkeypatch, pause):
    lock = meeting._lock_fallback_booking
    started = Event()

    def lock_then_pause(*args):
        result = lock(*args)
        if not started.is_set():
            started.set()
            pause()
        return result

    monkeypatch.setattr(meeting, "_lock_fallback_booking", lock_then_pause)


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_receipt_can_be_missing_while_exact_post_is_still_running(client, enabled, monkeypatch):
    driver, _, _, bid = enabled
    body = _proposal(bid)
    params = {"offer_id": body["offer_id"]}

    def repeat_after_read():
        lookup = client.get(_path(bid), headers=driver["auth"], params=params)
        assert _require_response(lookup) == {"receipt": None}
        return _propose_fallback(client, driver, bid, body)

    first, retry = _competing_calls(
        lambda: _propose_fallback(client, driver, bid, body), repeat_after_read,
        lambda pause: _pause_first_fallback_lock(monkeypatch, pause),
    )
    receipt = _require_response(first)
    assert receipt == {"offer_id": body["offer_id"], "revision": 1}
    assert _require_response(retry) == receipt
    assert _require_response(client.get(_path(bid), headers=driver["auth"], params=params)) == {"receipt": receipt}
    assert _require_response(client.get(_path(bid), headers=driver["auth"]))["revision"] == 1


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("peer_first", [False, True], ids=["accept-first", "peer-first"])
@pytest.mark.parametrize("peer_action", ["withdraw", "propose"])
def test_accept_serializes_with_withdraw_or_replacement_offer(client, enabled, monkeypatch, peer_first, peer_action):
    driver, passenger, _, bid = enabled
    body = _proposal(bid)
    _require_response(_propose_fallback(client, driver, bid, body))
    replacement = _proposal(bid, offer_id="competing-replacement", expected_revision=1)

    def accept():
        return _answer(client, passenger, bid, _decision(body))

    def compete():
        if peer_action == "withdraw":
            return _answer(client, driver, bid, _decision(body, "withdraw"))
        return _propose_fallback(client, driver, bid, replacement)

    calls = (compete, accept) if peer_first else (accept, compete)
    first, second = _competing_calls(*calls, lambda pause: _pause_first_fallback_lock(monkeypatch, pause))
    accept_result, peer_result = (second, first) if peer_first else (first, second)
    expected = "withdraw" if peer_first and peer_action == "withdraw" else "accept"
    assert sorted([accept_result.status_code, peer_result.status_code]) == [200, 409]
    assert _require_response(accept_result if expected == "accept" else peer_result)["decision"] == expected
    receipt = _require_response(client.get(_path(bid), headers=driver["auth"], params={"offer_id": body["offer_id"]}))
    assert receipt["receipt"]["decision"] == expected
    assert (_term(bid, "pickup") is None) == (expected == "accept")


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("departure_first", [False, True], ids=["fallback-first", "departure-first"])
@pytest.mark.parametrize("operation", ["propose", "accept", "withdraw"])
def test_departure_and_fallback_operations_serialize_in_both_orders(client, enabled, monkeypatch, departure_first, operation):
    driver, passenger, rid, bid = enabled
    body = _proposal(bid)
    if operation != "propose":
        _require_response(_propose_fallback(client, driver, bid, body))

    def depart():
        return client.post(f"/rides/{rid}/depart", headers=driver["auth"])

    def change_fallback():
        if operation == "propose":
            return _propose_fallback(client, driver, bid, body)
        actor = passenger if operation == "accept" else driver
        return _answer(client, actor, bid, _decision(body, operation))

    def install_pause(pause):
        def controlled_clock():
            pause()
            return utcnow()
        monkeypatch.setattr(rides if departure_first else rideshare_detour_fallback, "utcnow", controlled_clock)

    first, second = (depart, change_fallback) if departure_first else (change_fallback, depart)
    first_result, second_result = _competing_calls(first, second, install_pause)

    first_data = _require_response(first_result)
    if departure_first:
        assert _require_response(second_result, 409)["detail"]["code"] == "detour_fallback_stage"
        assert _term(bid, "pickup")
    else:
        _require_response(second_result)
        assert (_term(bid, "pickup") is None) is (operation == "accept")
        assert _require_response(change_fallback()) == first_data


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("arrival_first", [False, True], ids=["fallback-first", "arrival-first"])
def test_legacy_arrival_cannot_reuse_the_former_pickup_after_fallback(client, enabled, monkeypatch, arrival_first):
    driver, passenger, rid, bid = enabled
    proposal = _proposal(bid)
    _require_response(_propose_fallback(client, driver, bid, proposal))

    with Session(engine) as session:
        ride = session.get(Ride, rid)
        stop = stop_point(ride, "Ургаза")
        assert stop and stop.kind in VILLAGE_KINDS
        former_point = {"lat": stop.lat + 0.02, "lng": stop.lng}
        booking = session.get(Booking, bid)
        booking.meet_lat, booking.meet_lng = former_point["lat"], former_point["lng"]
        session.add(booking)
        session.commit()

    monkeypatch.setattr(settings, "arrival_verify_enabled", True)
    monkeypatch.setattr(settings, "arrival_verify_stops_enabled", True)
    monkeypatch.setattr(settings, "stop_refuse_km", 0.75)
    monkeypatch.setattr(bookings, "arriving_wait_left", lambda *args, **kwargs: 0)

    def arriving():
        return client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json={"status": "arriving"})

    def accept():
        return _answer(client, passenger, bid, _decision(proposal))

    def install_pause(pause):
        def points(*args, **kwargs):
            if arrival_first:
                pause()
            return [former_point]
        monkeypatch.setattr(bookings.livepos, "driver_points_for_ride", points)
        if not arrival_first:
            def clock():
                pause()
                return utcnow()
            monkeypatch.setattr(rideshare_detour_fallback, "utcnow", clock)

    first, second = (arriving, accept) if arrival_first else (accept, arriving)
    first_result, second_result = _competing_calls(first, second, install_pause)
    _require_response(first_result)
    _require_response(second_result, 200 if arrival_first else 409)

    with Session(engine) as session:
        saved = session.get(Booking, bid)
        assert saved.meet_lat is saved.meet_lng is saved.arriving_at is None
        assert not saved.arrival_verified and not saved.driver_phase
        assert saved.status == BookingStatus.confirmed
