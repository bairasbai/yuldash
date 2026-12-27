"""Explicit child-restraint choice: synthetic direct bookings, no driver promise yet."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Booking, CommandReceipt, Ride, UserRole
from test_flows import _publish
from test_manual_ride_booking import _noon_tomorrow


COMMAND = "/bookings/with-child-restraint/commands/v1"
FLAG = "rideshare_child_restraint_booking_enabled"


@pytest.fixture
def scene(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, FLAG, True)
    driver = user_factory("Синтетический водитель кресла", role=UserRole.driver)
    passenger = user_factory("Синтетический пассажир кресла")
    stranger = user_factory("Синтетический посторонний")
    ride = _publish(client, driver, seats=3, price=500, depart_at=_noon_tomorrow())
    return driver, passenger, stranger, ride["id"]


def _body(rid, mode="own", **fields):
    with Session(engine) as session:
        version = session.get(Ride, rid).terms_version
    return {"ride_id": rid, "child_restraint_mode": mode,
            "expected_terms_version": version, **fields}


def _post(client, actor, body, *, key=None, path=COMMAND):
    return client.post(path, headers={**actor["auth"],
                       "Idempotency-Key": key or "cmd1_" + uuid4().hex}, json=body)


def _state(rid):
    with Session(engine) as session:
        rows = session.exec(select(Booking).where(Booking.ride_id == rid)).all()
        return rows, session.get(Ride, rid).seats_left


@pytest.mark.parametrize("mode", ["own", "not_needed"])
def test_choice_is_saved_and_visible_only_to_participants(client, scene, mode):
    driver, passenger, stranger, rid = scene
    reply = _post(client, passenger, _body(rid, mode))
    assert reply.status_code == 200, reply.text
    bid = reply.json()["id"]
    assert reply.json()["child_restraint_mode"] == mode
    rows, left = _state(rid)
    assert len(rows) == 1 and left == 2
    assert rows[0].child_restraint_mode == mode
    for actor in (driver, passenger):
        details = client.get(f"/bookings/{bid}/details", headers=actor["auth"])
        assert details.status_code == 200, details.text
        assert details.json()["child_restraint_mode"] == mode
    assert client.get(f"/bookings/{bid}/details", headers=stranger["auth"]).status_code == 403
    assert "child_restraint_mode" not in client.get(f"/rides/{rid}").json()
    assert client.get("/bookings/mine", headers=stranger["auth"]).json() == []


@pytest.mark.parametrize("switch", [FLAG, "rideshare_booking_policy_v52"])
def test_capability_and_command_are_gated_by_both_switches(client, scene, monkeypatch, switch):
    _, passenger, _, rid = scene
    enabled = client.get("/bookings/capabilities")
    assert enabled.status_code == 200 and enabled.headers["Cache-Control"] == "no-store"
    assert enabled.json()["child_restraint"] is True
    monkeypatch.setattr(settings, switch, False)
    disabled = client.get("/bookings/capabilities")
    assert disabled.headers["Cache-Control"] == "no-store"
    assert "child_restraint" not in disabled.json()
    reply = _post(client, passenger, _body(rid))
    assert reply.status_code == 409, reply.text
    assert reply.json()["detail"]["code"] == "child_restraint_booking_unavailable"
    assert _state(rid) == ([], 3)


def test_driver_choice_cannot_reserve_without_an_accepted_promise(client, scene):
    _, passenger, _, rid = scene
    reply = _post(client, passenger, _body(rid, "driver"))
    assert reply.status_code == 409, reply.text
    assert reply.json()["detail"]["code"] == "child_restraint_driver_confirmation_unavailable"
    assert _state(rid) == ([], 3)


@pytest.mark.parametrize("field,value", [
    ("child_restraint_mode", None), ("child_restraint_mode", "unknown"),
    ("child_restraint_mode", True), ("expected_terms_version", None),
    ("expected_terms_version", -1), ("expected_terms_version", True),
    ("expected_terms_version", "0"), ("expected_terms_version", 0.0),
])
def test_new_command_validates_strict_input_without_reserving(client, scene, field, value):
    _, passenger, _, rid = scene
    reply = _post(client, passenger, {**_body(rid), field: value})
    assert reply.status_code == 422, reply.text
    assert _state(rid) == ([], 3)


def test_mixed_own_and_driver_equipment_is_rejected_before_reserving(client, scene):
    _, passenger, _, rid = scene
    reply = _post(client, passenger, _body(rid, "own", child_restraint_request={"seats": 1, "boosters": 0}))
    assert reply.status_code == 422, reply.text
    assert reply.json()["detail"]["code"] == "child_restraint_request_not_allowed"
    assert _state(rid) == ([], 3)


@pytest.mark.parametrize("field", ["child_restraint_mode", "expected_terms_version"])
def test_new_command_requires_choice_and_terms_version(client, scene, field):
    _, passenger, _, rid = scene
    body = _body(rid)
    del body[field]
    assert _post(client, passenger, body).status_code == 422
    assert _state(rid) == ([], 3)


@pytest.mark.parametrize("key", [None, "legacy-key"])
def test_new_command_requires_v1_idempotency_key(client, scene, key):
    _, passenger, _, rid = scene
    headers = dict(passenger["auth"])
    if key is not None:
        headers["Idempotency-Key"] = key
    reply = client.post(COMMAND, headers=headers, json=_body(rid))
    assert reply.status_code == 422, reply.text
    assert reply.json()["detail"]["code"] == "idempotency_key_invalid"
    assert _state(rid) == ([], 3)


def test_stale_terms_do_not_create_booking(client, scene):
    _, passenger, _, rid = scene
    body = _body(rid)
    body["expected_terms_version"] += 1
    reply = _post(client, passenger, body)
    assert reply.status_code == 409, reply.text
    assert reply.json()["detail"]["code"] == "ride_terms_changed"
    assert _state(rid) == ([], 3)


def test_replay_is_one_receipt_and_choice_cannot_be_changed(client, scene):
    _, passenger, _, rid = scene
    key = "cmd1_" + uuid4().hex
    body = _body(rid)
    first = _post(client, passenger, body, key=key)
    assert first.status_code == 200, first.text
    repeated = _post(client, passenger, body, key=key)
    assert repeated.status_code == 200 and repeated.json()["id"] == first.json()["id"]
    changed = {**body, "child_restraint_mode": "not_needed"}
    reused = _post(client, passenger, changed, key=key)
    assert reused.status_code == 409, reused.text
    assert reused.json()["detail"]["code"] == "idempotency_key_reused"
    conflict = _post(client, passenger, changed)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "child_restraint_choice_conflict"
    rows, left = _state(rid)
    assert len(rows) == 1 and left == 2 and rows[0].child_restraint_mode == "own"
    with Session(engine) as session:
        receipts = session.exec(select(CommandReceipt).where(
            CommandReceipt.user_id == passenger["id"], CommandReceipt.request_key == key,
        )).all()
        assert len(receipts) == 1 and receipts[0].ref_id == rows[0].id


@pytest.mark.parametrize("path", ["/bookings", "/bookings/commands/v1", "/bookings/for-another/commands/v1"])
def test_legacy_inputs_reject_explicit_choice(client, scene, path):
    _, passenger, _, rid = scene
    body = _body(rid, traveler_name="Синтетический близкий") if "for-another" in path else _body(rid)
    reply = _post(client, passenger, body, path=path)
    assert reply.status_code == 422, reply.text
    assert reply.json()["detail"]["code"] == "child_restraint_command_required"
    assert _state(rid) == ([], 3)


@pytest.mark.parametrize("path", ["/bookings", "/bookings/commands/v1"])
def test_legacy_booking_keeps_unknown_choice(client, scene, path):
    _, passenger, _, rid = scene
    reply = _post(client, passenger, {"ride_id": rid}, path=path)
    assert reply.status_code == 200, reply.text
    rows, left = _state(rid)
    assert len(rows) == 1 and left == 2 and rows[0].child_restraint_mode is None


def test_booking_for_a_relative_preserves_explicit_choice(client, scene):
    driver, passenger, _, rid = scene
    reply = _post(client, passenger, _body(rid, traveler_name="Синтетический близкий"))
    assert reply.status_code == 200, reply.text
    details = client.get(f"/bookings/{reply.json()['id']}/details", headers=driver["auth"])
    assert details.status_code == 200, details.text
    assert details.json()["traveler_name"] == "Синтетический близкий"
    assert details.json()["child_restraint_mode"] == "own"


def test_relative_name_cannot_be_combined_with_traveler_count(client, scene):
    _, passenger, _, rid = scene
    reply = _post(client, passenger, _body(rid, traveler_name="Синтетический близкий", traveler_count=1))
    assert reply.status_code == 422, reply.text
    assert _state(rid) == ([], 3)

def test_choice_composes_with_traveler_count_and_boarding_assistance(client, scene, monkeypatch):
    _, passenger, _, rid = scene
    monkeypatch.setattr(settings, "rideshare_booking_traveler_count_enabled", True)
    monkeypatch.setattr(settings, "rideshare_boarding_assistance_enabled", True)
    payload = _body(rid, "own", seats=2, traveler_count=2, boarding_assistance=True)
    response = _post(client, passenger, payload)
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["traveler_count"] == 2
    assert row["boarding_assistance"] is True
    assert row["child_restraint_mode"] == "own"
    assert row["status"] == "pending"
    bookings, _ = _state(rid)
    assert len(bookings) == 1 and bookings[0].seats == 2


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL ride row locks")
def test_concurrent_different_choices_reserve_only_one_booking(client, scene):
    _, passenger, _, rid = scene
    barrier = Barrier(2, timeout=10)
    bodies = [_body(rid, mode) for mode in ("own", "not_needed")]
    keys = ["cmd1_" + uuid4().hex for _ in bodies]

    def book(index):
        barrier.wait()
        return _post(client, passenger, bodies[index], key=keys[index])

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(book, index) for index in range(2)]
        responses = [future.result(timeout=20) for future in futures]
    assert sorted(reply.status_code for reply in responses) == [200, 409], [
        reply.text for reply in responses
    ]
    winner = next(reply for reply in responses if reply.status_code == 200).json()
    loser = next(reply for reply in responses if reply.status_code == 409)
    assert loser.json()["detail"]["code"] == "child_restraint_choice_conflict"
    rows, left = _state(rid)
    assert len(rows) == 1 and left == 2
    assert rows[0].id == winner["id"]
    assert rows[0].child_restraint_mode == winner["child_restraint_mode"]


def test_same_key_after_cancellation_returns_original_without_private_choice(client, scene):
    driver, passenger, _, rid = scene
    key = "cmd1_" + uuid4().hex
    body = _body(rid)
    created = _post(client, passenger, body, key=key)
    assert created.status_code == 200, created.text
    bid = created.json()["id"]
    cancelled = client.post(f"/bookings/{bid}/cancel", headers=driver["auth"])
    assert cancelled.status_code == 200, cancelled.text
    replayed = _post(client, passenger, body, key=key)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["id"] == bid and replayed.json()["status"] == "cancelled"
    assert replayed.json().get("child_restraint_mode") is None
    rows, left = _state(rid)
    assert len(rows) == 1 and rows[0].id == bid and left == 3
    assert rows[0].child_restraint_mode == "own"
    with Session(engine) as session:
        receipts = session.exec(select(CommandReceipt).where(
            CommandReceipt.user_id == passenger["id"], CommandReceipt.request_key == key,
        )).all()
        assert len(receipts) == 1 and receipts[0].ref_id == bid


def test_unrelated_driver_cannot_read_choice_in_details_or_cabinet(client, scene, user_factory):
    _, passenger, _, rid = scene
    unrelated = user_factory("Синтетический посторонний водитель", role=UserRole.driver)
    created = _post(client, passenger, _body(rid))
    assert created.status_code == 200, created.text
    bid = created.json()["id"]
    details = client.get(f"/bookings/{bid}/details", headers=unrelated["auth"])
    assert details.status_code == 403, details.text
    assert "child_restraint_mode" not in details.text
    cabinet = client.get("/driver/bookings", headers=unrelated["auth"])
    assert cabinet.status_code == 200, cabinet.text
    assert cabinet.json() == []
    assert "child_restraint_mode" not in cabinet.text
