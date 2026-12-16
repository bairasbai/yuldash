"""The driver's HTTP confirmation and the backward-compatible detour hint."""

import json
from datetime import datetime, timedelta
from secrets import token_urlsafe

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app import rideshare_detour_joint_driver as driver_service
from app.db import engine
from app.models import Booking, Ride
from app.routers import meeting, meeting_joint_detour_cap
import test_meeting_joint_detour_cap_api as passenger_api_tests
from test_meeting_joint_detour_cap_api import SCOPE, _consent_body, _expect, _mock_osrm, _path, _post, _state
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import _receipts
from test_rideshare_detour_joint_measurement import _transport
from test_rideshare_detour_joint_passenger import _original_terms, _stored, joint_offer  # noqa: F401
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


joint_api = passenger_api_tests.joint_api


def _mock_driver_osrm(monkeypatch, *, graph=None, visit=None):
    transport, requests = _transport(visit=visit, failure="graph" if graph == "inconsistent" else None)
    if graph == "changed":
        original_transport = transport

        def new_graph(request):
            payload = original_transport.handle_request(request).json()
            return httpx.Response(200, json={**payload, "data_version": "updated-synthetic-graph"})

        transport = httpx.MockTransport(new_graph)

    def prepare(db_engine, answer, actor_id, *, config):
        return driver_service.prepare_joint_detour_driver_answer(
            db_engine, answer, actor_id, config=config, transport=transport,
        )

    monkeypatch.setattr(meeting_joint_detour_cap, "prepare_joint_detour_driver_answer", prepare)
    return requests


def _confirm(client, case, body, *, role="driver"):
    return _post(client, case, "confirm", body, role=role)


def _expected_receipt(offer):
    return {key: offer[key] for key in ("offer_id", "maximum_rubles", "pickup_proposal_version", "dropoff_proposal_version")}


def _get_receipt(client, case, offer_id, *, role="driver"):
    return client.get(f"{_path(case.booking_id)}/receipts/{offer_id}", headers=case.actors[role]["auth"])


def _accept(client, case, offer):
    body = _consent_body(offer)
    consent = _expect(_post(client, case, "accept", body), 200)
    assert consent["passenger_confirmed"]
    return body


@postgres
def test_http_driver_confirms_only_after_passenger_and_replays_after_expiry_and_off(client, joint_api, monkeypatch):
    case = joint_api
    original_terms = _original_terms(case)
    _mock_osrm(monkeypatch)
    requests = _mock_driver_osrm(monkeypatch)
    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    body = _consent_body(offer)
    _expect(_confirm(client, case, body), 409)
    assert requests == []

    _accept(client, case, offer)
    case.config.rideshare_detour_joint_cap_enabled = False
    _expect(_confirm(client, case, body), 404)
    assert requests == []
    with Session(engine) as session:
        assert _receipts(session, case) == []
        assert _stored(session, case).id == offer["offer_id"]

    case.config.rideshare_detour_joint_cap_enabled = True
    case.clock[0] += timedelta(seconds=1)
    receipt_time = case.clock[0]
    receipt = _expected_receipt(offer)
    confirmed = _expect(_confirm(client, case, body), 200)
    assert confirmed == receipt and type(confirmed["maximum_rubles"]) is int
    assert len(requests) == 2
    assert _expect(_state(client, case, "driver"), 200) == {"state": "confirmed", "receipt": receipt}

    case.clock[0] = datetime.fromisoformat(offer["expires_at"].removesuffix("Z")) + timedelta(seconds=1)
    assert _expect(_confirm(client, case, body), 200) == receipt
    case.config.rideshare_detour_joint_cap_enabled = False
    assert _expect(_confirm(client, case, body), 200) == receipt
    _expect(_confirm(client, case, {**body, "offer_id": token_urlsafe(18)}), 404)
    for role in ("passenger", "driver"):
        assert _expect(_get_receipt(client, case, offer["offer_id"], role=role), 200) == receipt
    assert len(requests) == 2
    with Session(engine) as session:
        stored, = _receipts(session, case)
        assert stored.driver_confirmed_at == receipt_time and _stored(session, case) is None
    assert _original_terms(case) == original_terms


@postgres
def test_http_driver_confirm_rejects_untrusted_roles_pair_ids_and_amounts_without_osrm(client, joint_api, monkeypatch):
    case = joint_api
    _mock_osrm(monkeypatch)
    requests = _mock_driver_osrm(monkeypatch)
    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    body = _accept(client, case, offer)
    unauthorized = client.post(f"{_path(case.booking_id)}/confirm", json=body)
    _expect(unauthorized, 401)
    assert unauthorized.headers["www-authenticate"] == "Bearer"
    for role in ("passenger", "other"):
        _expect(_confirm(client, case, body, role=role), 403)
    _expect(client.post(f"{_path(case.neighbor_id)}/confirm", json=body, headers=case.actors["driver"]["auth"]), 409)
    for changed in (
        {"pickup_proposal_version": 3}, {"dropoff_proposal_id": "stale-dropoff"},
        {"offer_id": token_urlsafe(18)}, {"maximum_rubles": offer["maximum_rubles"] + 1},
    ):
        _expect(_confirm(client, case, {**body, **changed}), 409)

    secret = "invalid-private-input-that-must-not-be-echoed"
    for invalid in (
        {"offer_id": secret}, {"maximum_rubles": True}, {"maximum_rubles": 10.0},
        {"maximum_rubles": -1}, {"maximum_rubles": 2_147_483_648},
        {"pickup_proposal_version": "1"}, {"dropoff_proposal_version": 2**63},
    ):
        response = _confirm(client, case, {**body, **invalid})
        assert set(_expect(response, 422)["detail"]) == {"ru", "ba"}
        assert secret not in response.text
    assert requests == []
    with Session(engine) as session:
        assert _receipts(session, case) == []
        assert _stored(session, case).passenger_confirmed_at is not None


@postgres
@pytest.mark.parametrize("graph", ["inconsistent", "changed"])
def test_http_driver_confirm_rejects_mismatching_graph_and_valid_retry_has_one_receipt(
    client, joint_api, monkeypatch, graph,
):
    case = joint_api
    _mock_osrm(monkeypatch)
    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    body = _accept(client, case, offer)
    rejected_requests = _mock_driver_osrm(monkeypatch, graph=graph)
    _expect(_confirm(client, case, body), 409)
    _expect(_get_receipt(client, case, offer["offer_id"]), 404)
    assert len(rejected_requests) == 2
    assert _expect(_state(client, case, "driver"), 200) == {
        "state": "offered", "offer": {**offer, "passenger_confirmed": True},
    }

    current_requests = _mock_driver_osrm(monkeypatch)
    assert _expect(_confirm(client, case, body), 200) == _expected_receipt(offer)
    assert _expect(_confirm(client, case, body), 200) == _expected_receipt(offer)
    assert len(current_requests) == 2
    with Session(engine) as session:
        assert len(_receipts(session, case)) == 1 and _stored(session, case) is None


@postgres
def test_http_driver_rechecks_ride_terms_after_osrm_and_requires_new_passenger_consent(client, joint_api, monkeypatch):
    case = joint_api
    _mock_osrm(monkeypatch)
    earlier = _expect(_post(client, case, "quote", SCOPE), 200)
    earlier_body = _accept(client, case, earlier)

    def change_ride_terms(call_number):
        if call_number == 2:
            with Session(engine) as session:
                session.get(Ride, case.ride_id, with_for_update={"nowait": True}).terms_version += 1
                session.commit()

    stale_requests = _mock_driver_osrm(monkeypatch, visit=change_ride_terms)
    _expect(_confirm(client, case, earlier_body), 409)
    _expect(_confirm(client, case, earlier_body), 409)
    assert len(stale_requests) == 2
    with Session(engine) as session:
        assert _receipts(session, case) == [] and _stored(session, case).id == earlier["offer_id"]

    newer = _expect(_post(client, case, "quote", SCOPE), 200)
    assert newer["offer_id"] != earlier["offer_id"] and newer["maximum_rubles"] == earlier["maximum_rubles"]
    current_requests = _mock_driver_osrm(monkeypatch)
    _expect(_confirm(client, case, _consent_body(newer)), 409)
    assert current_requests == []
    new_body = _accept(client, case, newer)
    assert _expect(_confirm(client, case, new_body), 200) == _expected_receipt(newer)
    assert len(current_requests) == 2
    _expect(_get_receipt(client, case, earlier["offer_id"]), 404)
    with Session(engine) as session:
        stored, = _receipts(session, case)
        assert stored.offer_id == newer["offer_id"] and _stored(session, case) is None


@postgres
@pytest.mark.parametrize("change,expected", [("switch_off", 404), ("driver", 403)])
def test_http_driver_cannot_confirm_after_access_changes_during_osrm(client, joint_api, monkeypatch, change, expected):
    case = joint_api
    _mock_osrm(monkeypatch)
    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    body = _accept(client, case, offer)

    def change_access(call_number):
        if call_number != 2:
            return
        if change == "switch_off":
            case.config.rideshare_detour_joint_cap_enabled = False
        else:
            with Session(engine) as session:
                ride = session.get(Ride, case.ride_id, with_for_update={"nowait": True})
                ride.driver_id = case.actors["other"]["id"]
                session.commit()

    requests = _mock_driver_osrm(monkeypatch, visit=change_access)
    _expect(_confirm(client, case, body), expected)
    assert len(requests) == 2
    with Session(engine) as session:
        assert _receipts(session, case) == []
        pending = _stored(session, case)
        assert pending.id == offer["offer_id"] and pending.passenger_confirmed_at is not None


@postgres
def test_http_driver_recovers_receipt_after_the_database_committed_before_response_error(client, joint_api, monkeypatch):
    case = joint_api
    _mock_osrm(monkeypatch)
    requests = _mock_driver_osrm(monkeypatch)
    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    body = _accept(client, case, offer)
    case.clock[0] += timedelta(seconds=5)
    commit_time = case.clock[0]
    original_store = meeting_joint_detour_cap.store_joint_detour_driver_answer_under_locks

    def lose_commit_acknowledgement(_session):
        raise OperationalError("COMMIT", None, RuntimeError("Synthetic connection loss after commit"))

    def fail_after_write(session, *args, **kwargs):
        saved = original_store(session, *args, **kwargs)
        assert saved is not None
        event.listen(session, "after_commit", lose_commit_acknowledgement, once=True)
        return saved

    transient = TestClient(client.app, raise_server_exceptions=False)
    try:
        with monkeypatch.context() as failure:
            failure.setattr(meeting_joint_detour_cap, "store_joint_detour_driver_answer_under_locks", fail_after_write)
            assert _confirm(transient, case, body).status_code == 500
    finally:
        transient.close()

    expected = _expected_receipt(offer)
    assert _expect(_get_receipt(client, case, offer["offer_id"]), 200) == expected
    case.clock[0] += timedelta(seconds=1)
    assert _expect(_confirm(client, case, body), 200) == expected
    assert len(requests) == 2
    with Session(engine) as session:
        stored, = _receipts(session, case)
        assert stored.driver_confirmed_at == commit_time and _stored(session, case) is None


@postgres
def test_detour_hint_preserves_legacy_shape_and_requires_two_live_agreements_and_dependencies(
    client, joint_api, monkeypatch,
):
    case = joint_api
    monkeypatch.setattr(meeting, "settings", case.config)
    monkeypatch.setattr(meeting, "utcnow", lambda: case.clock[0])
    quote_requests = _mock_osrm(monkeypatch)
    requests = _mock_driver_osrm(monkeypatch)
    path = f"/bookings/{case.booking_id}/detour"

    def state(role):
        return _expect(client.get(path, headers=case.actors[role]["auth"]), 200)

    case.config.rideshare_detour_joint_cap_enabled = False
    legacy = {role: state(role) for role in ("passenger", "driver")}
    for value in legacy.values():
        assert set(value) == {"fallbacks", "agreements", "request_fallbacks", "fulfillable", "cap_mode"}
        assert set(value["agreements"]) == {"pickup", "dropoff"} and value["cap_mode"] == "required"
    case.config.rideshare_detour_joint_cap_enabled = True
    for role, old in legacy.items():
        assert state(role) == {**old, "joint_cap_enabled": True}

    with monkeypatch.context() as disabled:
        disabled.setattr(case.config, "rideshare_detour_shared_measurement_enabled", False)
        for role, old in legacy.items():
            assert state(role) == old
    with monkeypatch.context() as disabled:
        disabled.setattr(case.config, "rideshare_detour_cap_http_enabled", False)
        for role, old in legacy.items():
            assert state(role) == {key: value for key, value in old.items() if key != "cap_mode"}

    with Session(engine) as session:
        session.get(Ride, case.ride_id).actual_departed_at = case.clock[0]
        session.commit()
    departed = state("driver")
    assert set(departed["agreements"]) == {"pickup", "dropoff"} and "joint_cap_enabled" not in departed

    with Session(engine) as session:
        session.get(Ride, case.ride_id).actual_departed_at = None
        booking = session.get(Booking, case.booking_id)
        terms = json.loads(booking.detour_agreements_json)
        del terms["dropoff"]
        booking.detour_agreements_json = json.dumps(terms)
        session.commit()
    for role in legacy:
        single = state(role)
        assert set(single["agreements"]) == {"pickup"} and "joint_cap_enabled" not in single
    assert requests == quote_requests == []
