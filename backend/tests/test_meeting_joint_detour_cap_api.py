"""Verify private joint detour offers through the application's HTTP routes."""

import json
from datetime import timedelta
from secrets import token_urlsafe

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app import rideshare_detour_joint_measurement as measurement
from app.config import Settings
from app.db import engine
from app.models import Booking
from app.rideshare_detour_cap_models import DetourCapReceipt
from app.rideshare_detour_joint_driver import JointDetourDriverAnswer
from app.routers import meeting_joint_detour_cap
from test_rideshare_detour_cap_api import _enable_cap_decrease
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import _prepared, _receipts, _store
from test_rideshare_detour_joint_measurement import _intent, _transport
from test_rideshare_detour_joint_passenger import _original_terms, _stored, joint_offer  # noqa: F401
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


SCOPE = {
    "pickup_proposal_id": "agreement-pickup",
    "pickup_proposal_version": 1,
    "dropoff_proposal_id": "agreement-dropoff",
    "dropoff_proposal_version": 2,
}
OFFER_FIELDS = {"offer_id", "maximum_rubles", "expires_at", "pickup_proposal_version", "dropoff_proposal_version",
                "passenger_confirmed"}


@pytest.fixture
def joint_api(request, monkeypatch):
    case = request.getfixturevalue("joint_offer")
    monkeypatch.setattr(meeting_joint_detour_cap, "settings", case.config)
    return case


def _path(booking_id):
    return f"/bookings/{booking_id}/detour/joint-cap"


def _expect(response, status):
    assert response.status_code == status, response.text
    assert response.headers.get("cache-control") == "no-store"
    return response.json()


def _post(client, case, action, body, *, role="passenger"):
    return client.post(f"{_path(case.booking_id)}/{action}", json=body, headers=case.actors[role]["auth"])


def _state(client, case, role="passenger", scope=SCOPE):
    return client.get(_path(case.booking_id), params=scope, headers=case.actors[role]["auth"])


def _consent_body(offer, scope=SCOPE):
    return {**scope, "offer_id": offer["offer_id"], "maximum_rubles": offer["maximum_rubles"]}


def _mock_osrm(monkeypatch, *, visit=None, failure=None, zero=False):
    transport, requests = _transport(visit=visit, failure=failure)
    if zero:
        original_transport = transport

        def at_free_threshold(request):
            payload = original_transport.handle_request(request).json()
            route = payload["routes"][0]
            if len(route["legs"]) == 5:
                route["distance"] -= 99
                route["legs"][3]["distance"] -= 99
                route["legs"][3]["steps"][0]["distance"] -= 99
            return httpx.Response(200, json=payload)

        transport = httpx.MockTransport(at_free_threshold)

    monkeypatch.setattr(
        meeting_joint_detour_cap, "measure_captured_joint_detour_cap",
        lambda captured, *, config: measurement.measure_captured_joint_detour_cap(
            captured, config=config, transport=transport,
        ),
    )
    return requests


@postgres
@pytest.mark.parametrize("sharing_enabled", [False, True])
@pytest.mark.parametrize(("zero", "maximum"), [(False, 10), (True, 0)])
def test_joint_cap_http_quote_consent_read_recovery_and_exact_replay(
    client, joint_api, monkeypatch, zero, maximum, sharing_enabled,
):
    case = joint_api
    if sharing_enabled:
        _enable_cap_decrease(monkeypatch, case.config)
    original_terms = _original_terms(case)
    requests = _mock_osrm(monkeypatch, zero=zero)
    assert _expect(_state(client, case), 200) == {"state": "available"}
    assert _expect(_state(client, case, "driver"), 200) == {"state": "waiting_passenger"}
    assert requests == []

    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    expected = OFFER_FIELDS | {"may_decrease"} if sharing_enabled and maximum > 0 else OFFER_FIELDS
    assert set(offer) == expected
    if "may_decrease" in expected:
        assert offer["may_decrease"] is True
    assert type(offer["maximum_rubles"]) is int and offer["maximum_rubles"] == maximum
    assert (offer["pickup_proposal_version"], offer["dropoff_proposal_version"]) == (1, 2)
    assert not offer["passenger_confirmed"] and offer["expires_at"].endswith("Z")
    assert len(requests) == 2
    assert _expect(_state(client, case), 200) == {"state": "offered", "offer": offer}
    assert _expect(_state(client, case, "driver"), 200) == {"state": "waiting_passenger"}

    case.clock[0] += timedelta(seconds=1)
    consent_time = case.clock[0]
    body = _consent_body(offer)
    # Discard the successful POST body to model a caller that has to recover through GET.
    lost_result = _post(client, case, "accept", body)
    assert lost_result.status_code == 200 and lost_result.headers["cache-control"] == "no-store"
    accepted = {**offer, "passenger_confirmed": True}
    assert _expect(_state(client, case), 200) == {"state": "offered", "offer": accepted}
    assert _expect(_state(client, case, "driver"), 200) == {"state": "offered", "offer": accepted}
    case.clock[0] += timedelta(seconds=5)
    assert _expect(_post(client, case, "accept", body), 200) == accepted
    assert len(requests) == 2
    assert _expect(_post(client, case, "quote", SCOPE), 200) == accepted
    assert len(requests) == 4
    with Session(engine) as session:
        pending = _stored(session, case)
        assert pending.id == offer["offer_id"] and pending.passenger_confirmed_at == consent_time
        assert _receipts(session, case) == []
    assert _original_terms(case) == original_terms


@postgres
def test_joint_cap_http_recovers_a_commit_whose_acknowledgement_was_lost(client, joint_api, monkeypatch):
    case = joint_api
    requests = _mock_osrm(monkeypatch)
    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    body = _consent_body(offer)
    commit_time = case.clock[0] + timedelta(seconds=5)
    case.clock[0] = commit_time
    original = meeting_joint_detour_cap.accept_joint_detour_cap_under_locks

    def lose_acknowledgement(_session):
        raise OperationalError("COMMIT", None, RuntimeError("Synthetic connection loss after commit"))

    def fail_after_write(session, *args, **kwargs):
        offer_status = original(session, *args, **kwargs)
        assert offer_status is not None
        event.listen(session, "after_commit", lose_acknowledgement, once=True)
        return offer_status

    transient = TestClient(client.app, raise_server_exceptions=False)
    try:
        with monkeypatch.context() as failure:
            failure.setattr(meeting_joint_detour_cap, "accept_joint_detour_cap_under_locks", fail_after_write)
            assert _post(transient, case, "accept", body).status_code == 500
    finally:
        transient.close()

    state = _expect(_state(client, case), 200)
    assert state == {"state": "offered", "offer": {**offer, "passenger_confirmed": True}}
    case.clock[0] += timedelta(seconds=1)
    assert _expect(_post(client, case, "accept", body), 200) == state["offer"]
    assert len(requests) == 2
    with Session(engine) as session:
        current = _stored(session, case)
        assert current.id == offer["offer_id"] and current.passenger_confirmed_at == commit_time


@postgres
def test_joint_cap_http_forbids_wrong_roles_scope_id_and_amount_without_recalculating(client, joint_api, monkeypatch):
    case = joint_api
    requests = _mock_osrm(monkeypatch)
    path = _path(case.booking_id)
    unauthenticated = client.get(path, params=SCOPE)
    _expect(unauthenticated, 401)
    assert unauthenticated.headers["www-authenticate"] == "Bearer"
    _expect(client.post(f"{path}/quote", json=SCOPE), 401)
    _expect(_state(client, case, "other"), 403)
    for role in ("driver", "other"):
        _expect(_post(client, case, "quote", SCOPE, role=role), 403)
    for stale in (
        {**SCOPE, "pickup_proposal_version": 3},
        {**SCOPE, "dropoff_proposal_id": "different-dropoff"},
    ):
        _expect(_state(client, case, scope=stale), 409)
        _expect(_post(client, case, "quote", stale), 409)
    assert requests == []

    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    body = _consent_body(offer)
    for role in ("driver", "other"):
        _expect(_post(client, case, "accept", body, role=role), 403)
    _expect(_post(client, case, "accept", {**body, "pickup_proposal_version": 3}), 409)
    _expect(_post(client, case, "accept", {**body, "offer_id": token_urlsafe(18)}), 409)
    _expect(_post(client, case, "accept", {**body, "maximum_rubles": offer["maximum_rubles"] + 1}), 409)
    _expect(_post(client, case, "accept", {**body, "maximum_rubles": 2_147_483_647}), 409)
    assert len(requests) == 2
    assert _expect(_state(client, case, "driver"), 200) == {"state": "waiting_passenger"}
    with Session(engine) as session:
        assert _stored(session, case).passenger_confirmed_at is None


def test_joint_cap_validation_with_feature_off_never_echoes_invalid_input(client, user_factory, monkeypatch):
    user = user_factory("Житель")
    monkeypatch.setattr(meeting_joint_detour_cap, "settings", Settings(_env_file=None, rideshare_detour_joint_cap_enabled=False))
    requests = _mock_osrm(monkeypatch)
    path = _path(1)
    auth = user["auth"]
    sentinel = "joint-private-input-that-must-not-appear"
    body = {**SCOPE, "offer_id": token_urlsafe(18), "maximum_rubles": 0}
    _expect(client.get(path, params=SCOPE, headers=auth), 404)
    _expect(client.post(f"{path}/quote", json=SCOPE, headers=auth), 404)
    _expect(client.post(f"{path}/accept", json=body, headers=auth), 404)

    for invalid in (True, 10.0, "10", -1, 2_147_483_648, sentinel):
        response = client.post(f"{path}/accept", json={**body, "maximum_rubles": invalid}, headers=auth)
        assert set(_expect(response, 422)["detail"]) == {"ru", "ba"}
        assert sentinel not in response.text
    for invalid in ({**SCOPE, "pickup_proposal_version": "1"}, {**SCOPE, "dropoff_proposal_version": 2**63}):
        _expect(client.post(f"{path}/quote", json=invalid, headers=auth), 422)
    for response in (
        client.post(f"{path}/accept", json={**body, "offer_id": sentinel}, headers=auth),
        client.post(f"{path}/quote", json={**SCOPE, "coordinates": sentinel}, headers=auth),
        client.get(path, params={**SCOPE, "dropoff_proposal_version": sentinel}, headers=auth),
        client.get(f"{path}/receipts/{sentinel}", headers=auth),
    ):
        assert set(_expect(response, 422)["detail"]) == {"ru", "ba"}
        assert sentinel not in response.text
    assert requests == []


@postgres
@pytest.mark.parametrize(("changed_flag", "failure", "status"), [
    ("rideshare_detour_joint_cap_enabled", None, 404),
    ("rideshare_detour_shared_measurement_enabled", None, 409),
    (None, "timeout", 409),
])
def test_joint_quote_cannot_save_after_osrm_failure_or_disabled_during_the_request(
    client, joint_api, monkeypatch, changed_flag, failure, status,
):
    case = joint_api

    def update_on_reply(call_number):
        if call_number == 2 and changed_flag is not None:
            monkeypatch.setattr(case.config, changed_flag, False)

    requests = _mock_osrm(monkeypatch, visit=update_on_reply, failure=failure)
    _expect(_post(client, case, "quote", SCOPE), status)
    assert len(requests) == 2
    with Session(engine) as session:
        assert _stored(session, case) is None and _receipts(session, case) == []


@postgres
def test_current_pair_and_historical_receipt_have_separate_http_contracts(client, joint_api, monkeypatch):
    case = joint_api
    _enable_cap_decrease(monkeypatch, case.config)
    requests = _mock_osrm(monkeypatch)
    offer = _expect(_post(client, case, "quote", SCOPE), 200)
    _expect(_post(client, case, "accept", _consent_body(offer)), 200)
    answer = JointDetourDriverAnswer(_intent(case), offer["offer_id"], offer["maximum_rubles"])
    prepared = _prepared(case, answer)
    with Session(engine) as session:
        assert _store(session, case, prepared) is not None
        session.commit()

    receipt = {key: offer[key] for key in (
        "offer_id", "maximum_rubles", "pickup_proposal_version", "dropoff_proposal_version",
    )}
    for role in ("passenger", "driver"):
        assert _expect(_state(client, case, role), 200) == {"state": "confirmed", "receipt": receipt}
    _expect(_post(client, case, "quote", SCOPE), 409)

    with Session(engine) as session:
        booking = session.get(Booking, case.booking_id)
        new_version = booking.meet_version + 1
        booking.meet_version = new_version + 1
        terms = json.loads(booking.detour_agreements_json)
        terms["pickup"].update(proposal_id="updated-pickup", proposal_version=new_version)
        booking.detour_agreements_json = json.dumps(terms)
        prior = session.get(DetourCapReceipt, (case.booking_id, "pickup", SCOPE["pickup_proposal_version"]))
        prior_receipt = prior.model_dump(include={"offer_id", "maximum_rubles", "proposal_version", "kind"})
        session.add(DetourCapReceipt(**(prior.model_dump() | {
            "offer_id": token_urlsafe(18), "proposal_id": "updated-pickup", "proposal_version": new_version,
        })))
        session.commit()

    path = _path(case.booking_id)
    history = f"{path}/receipts/{answer.offer_id}"
    passenger = case.actors["passenger"]["auth"]
    driver = case.actors["driver"]["auth"]
    changed = {**SCOPE, "pickup_proposal_id": "updated-pickup", "pickup_proposal_version": new_version}
    _expect(_state(client, case, scope=SCOPE), 409)
    assert _expect(_state(client, case, scope=changed), 200) == {"state": "available"}
    assert _expect(_state(client, case, "driver", changed), 200) == {"state": "waiting_passenger"}
    assert _expect(client.get(history, headers=passenger), 200) == receipt

    case.config.rideshare_detour_joint_cap_enabled = False
    _expect(_state(client, case, scope=changed), 404)
    for auth in (passenger, driver):
        assert _expect(client.get(history, headers=auth), 200) == receipt
    _expect(client.get(history, headers=case.actors["other"]["auth"]), 403)
    _expect(client.get(history), 401)
    _expect(client.get(f"{_path(case.neighbor_id)}/receipts/{answer.offer_id}", headers=driver), 404)
    legacy = f"/bookings/{case.booking_id}/meeting-point/detour-cap/receipts/{prior_receipt['offer_id']}"
    assert _expect(client.get(legacy, headers=passenger), 200) == prior_receipt
    assert len(requests) == 2
