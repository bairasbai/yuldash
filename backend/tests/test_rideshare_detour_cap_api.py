"""Private cap quote and passenger consent through the normal FastAPI routes."""

import json
from datetime import timedelta

import httpx
import pytest
from sqlmodel import Session, select

from app import rideshare_detour_cap_api, rideshare_detour_cap_pending
from app.config import Settings, settings
from app.db import engine
from app.models import Booking, Ride, Settlement
from app.rideshare_detour_cap_models import PendingDetourCap
from app.rideshare_detour_osrm import DetourMeasurementUnavailable, configured_osrm_router
from app.rideshare_detour_scheduled_policy import activate_scheduled_detour_policy
from app.rideshare_detour_snapshot_models import DetourScheduledPolicy
from app.routers import meeting_detour_cap
from test_rideshare_detour_agreement import _agree
from test_rideshare_detour_measurement_answer import ANCHORS, _mock_osrm, _seed_landmark, measured_trip, trip  # noqa: F401
from test_rideshare_detour_osrm import _reply


POSTGRES = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires migrated PostgreSQL")
_SHARE_WORKFLOW_FLAGS = (
    "rideshare_detour_shared_measurement_enabled",
    "rideshare_detour_contribution_observation_enabled",
    "rideshare_detour_scheduled_observation_enabled",
    "rideshare_detour_scheduled_seal_enabled",
)


def _address(booking_id):
    return f"/bookings/{booking_id}/meeting-point/detour-cap"


@pytest.fixture
def api_case(request, monkeypatch):
    driver, passenger, ride_id, booking_id, point, _ = request.getfixturevalue("measured_trip")
    for name, value in {
        "rideshare_detour_cap_http_enabled": True,
        "rideshare_detour_cap_receipts_enabled": True,
        "rideshare_detour_cap_rate_generation": 4,
        "rideshare_detour_cap_rubles_per_km": 10,
        "rideshare_detour_cap_quote_seconds": 120,
    }.items():
        monkeypatch.setattr(settings, name, value)

    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        booking = session.get(Booking, booking_id)
        proposal = json.loads(booking.meet_proposal)
        now = ride.depart_at - timedelta(hours=2, minutes=8)
        proposal["created_at"] = (now - timedelta(minutes=1)).isoformat()
        proposal["submission_proof"] = {"submitted_at": proposal["created_at"], "deadline_at": now.isoformat()}
        booking.meet_proposal = json.dumps(proposal, sort_keys=True)
        scope = {"proposal_id": proposal["proposal_id"], "base_version": booking.meet_version}
        if engine.dialect.name == "postgresql":
            gen = session.get(DetourScheduledPolicy, 1).generation
            assert activate_scheduled_detour_policy(session, settings, expected_generation=gen)
        session.commit()
    clock = [now]
    monkeypatch.setattr(rideshare_detour_cap_api, "detour_observation_time", lambda _: clock[0])
    monkeypatch.setattr(rideshare_detour_cap_pending, "detour_observation_time", lambda _: clock[0])
    return driver, passenger, ride_id, booking_id, point, scope, clock


def _osrm(monkeypatch, point, *, update=lambda: None, unavailable=False, zero=False):
    pins = point["lat"], point["lng"]
    baseline = _reply(ANCHORS, (400, 900, 400), (40, 90, 30))
    via_legs = (400, 1100, 800, 400) if zero else (400, 1200, 1000, 400)
    via = _reply((*ANCHORS[:2], pins, *ANCHORS[2:]), via_legs, (40, 70, 75, 30))
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            update()
        if unavailable and len(calls) == 2:
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        return httpx.Response(200, json=baseline if len(calls) % 2 else via)

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(meeting_detour_cap, "configured_osrm_router",
                        lambda config: configured_osrm_router(config, transport=transport))
    return calls


def _quote(client, booking_id, actor, scope):
    return client.post(_address(booking_id) + "/quote", json=scope, headers=actor["auth"])


def _accept(client, booking_id, actor, scope, offer):
    values = {**scope, "offer_id": offer["offer_id"], "maximum_rubles": offer["maximum_rubles"]}
    return client.post(_address(booking_id) + "/accept", json=values, headers=actor["auth"])


def _read(client, booking_id, actor, scope):
    return client.get(_address(booking_id), params=scope, headers=actor["auth"])


def _enable_cap_decrease(monkeypatch, config):
    for name in _SHARE_WORKFLOW_FLAGS:
        monkeypatch.setattr(config, name, True)


def _configure_shared_proposal(monkeypatch, booking_id, point, gap):
    _enable_cap_decrease(monkeypatch, settings)
    landmark_id = _seed_landmark(point)
    axes = json.loads(settings.rideshare_detour_address_axes)
    axis, = axes
    slot, = axis["slots"]
    slot["shared_branches"] = [{"id": "east", "landmark_ids": [landmark_id]}]
    if gap != "order":
        axis["shared_visit_orders"] = [{
            "edge": slot["edge"], "branch_id": "east",
            "forward_landmark_ids": [landmark_id], "reverse_landmark_ids": [landmark_id],
        }]
    monkeypatch.setattr(settings, "rideshare_detour_address_axes", json.dumps(axes))
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        proposal = json.loads(booking.meet_proposal)
        proposal["point"]["landmark_id"] = landmark_id
        if gap == "submission":
            del proposal["submission_proof"]
        booking.meet_proposal = json.dumps(proposal, sort_keys=True)
        generation = session.get(DetourScheduledPolicy, 1).generation
        assert activate_scheduled_detour_policy(session, settings, expected_generation=generation) is not None
        session.commit()


def test_http_cap_gate_preserves_existing_meeting_agreement(client, api_case, monkeypatch):
    driver, passenger, _, booking_id, point, scope, _ = api_case
    monkeypatch.setattr(settings, "rideshare_detour_cap_http_enabled", False)
    calls = _osrm(monkeypatch, point)
    assert _quote(client, booking_id, passenger, scope).status_code == 404
    assert _read(client, booking_id, passenger, scope).headers["cache-control"] == "no-store"
    assert not calls
    _mock_osrm(monkeypatch, point)
    ordinary = _agree(client, driver, booking_id, version=scope["base_version"], proposal_id=scope["proposal_id"])
    assert ordinary.status_code == 200, ordinary.text
    with Session(engine) as session:
        assert session.exec(select(PendingDetourCap).where(PendingDetourCap.booking_id == booking_id)).first() is None


@pytest.mark.parametrize("invalid", [None, 0, "0", False, 10.1, "-10", " 10", "10000000000"])
def test_rate_must_be_explicit_positive_whole_rubles(invalid):
    config = Settings(
        _env_file=None, rideshare_enabled=True, rideshare_detour_cap_receipts_enabled=True,
        rideshare_detour_cap_http_enabled=True, rideshare_detour_cap_rate_generation=1, rideshare_detour_cap_quote_seconds=60,
    ).model_copy(update={"rideshare_detour_cap_rubles_per_km": invalid})
    with pytest.raises(DetourMeasurementUnavailable, match="^detour_cap_policy_unavailable$"):
        rideshare_detour_cap_api.read_detour_cap_api_policy(config)


@POSTGRES
def test_passenger_quote_and_consent_then_driver_read_recover_without_new_record(client, api_case, monkeypatch, user_factory):
    driver, passenger, _, booking_id, point, scope, clock = api_case
    other = user_factory("Посторонний")
    calls = _osrm(monkeypatch, point)
    role_error = _quote(client, booking_id, driver, scope)
    assert role_error.status_code == 403 and role_error.headers["cache-control"] == "no-store"
    assert _quote(client, booking_id, other, scope).status_code == 403
    assert not calls
    quoted = _quote(client, booking_id, passenger, scope)
    assert quoted.status_code == 200, quoted.text
    assert quoted.headers["cache-control"] == "no-store"
    offer = quoted.json()
    assert offer["maximum_rubles"] == 13 and not offer["passenger_confirmed"]
    assert set(offer) == {"offer_id", "maximum_rubles", "expires_at", "proposal_version", "passenger_confirmed"}
    assert _read(client, booking_id, passenger, scope).json() == offer
    assert _read(client, booking_id, driver, scope).status_code == 409
    assert _accept(client, booking_id, driver, scope, offer).status_code == 403
    assert _accept(client, booking_id, passenger, scope, {**offer, "maximum_rubles": 14}).status_code == 409
    assert _accept(client, booking_id, passenger, scope, {**offer, "maximum_rubles": True}).status_code == 422
    assert _accept(client, booking_id, passenger, scope, {**offer, "maximum_rubles": "13"}).status_code == 422
    agreed_at = clock[0]
    accepted = _accept(client, booking_id, passenger, scope, offer)
    assert accepted.status_code == 200 and accepted.json()["passenger_confirmed"]
    assert _read(client, booking_id, driver, scope).json() == accepted.json()

    clock[0] += timedelta(seconds=10)
    assert _accept(client, booking_id, passenger, scope, offer).json() == accepted.json()
    assert _quote(client, booking_id, passenger, scope).json() == accepted.json()
    assert len(calls) == 4
    with Session(engine) as session:
        row = session.get(PendingDetourCap, offer["offer_id"])
        assert row.passenger_confirmed_at == agreed_at
        assert session.get(Booking, booking_id).meet_proposal


@POSTGRES
@pytest.mark.parametrize("gap", [None, "order", "submission", "zero"])
def test_offer_advertises_possible_decrease_only_for_timely_shared_route(client, api_case, monkeypatch, gap):
    driver, passenger, _, booking_id, point, scope, clock = api_case
    _configure_shared_proposal(monkeypatch, booking_id, point, gap)
    calls = _osrm(monkeypatch, point, zero=gap == "zero")
    response = _quote(client, booking_id, passenger, scope)
    assert response.status_code == 200, response.text
    offer = response.json()
    expected = {
        "offer_id", "maximum_rubles", "expires_at", "proposal_version", "passenger_confirmed",
    }
    if gap is None:
        expected.add("may_decrease")
        assert offer["may_decrease"] is True
    assert set(offer) == expected
    assert offer["maximum_rubles"] == (0 if gap == "zero" else 13)
    assert _read(client, booking_id, passenger, scope).json() == offer

    accepted = {**offer, "passenger_confirmed": True}
    assert _accept(client, booking_id, passenger, scope, offer).json() == accepted
    assert _read(client, booking_id, driver, scope).json() == accepted
    if gap is None:
        without_hint = {key: value for key, value in accepted.items() if key != "may_decrease"}
        for name in _SHARE_WORKFLOW_FLAGS:
            with monkeypatch.context() as off:
                off.setattr(settings, name, False)
                assert _read(client, booking_id, driver, scope).json() == without_hint
    clock[0] += timedelta(seconds=120)
    expired = _read(client, booking_id, driver, scope)
    assert expired.status_code == 409 and "may_decrease" not in expired.json()
    assert len(calls) == 2


@POSTGRES
@pytest.mark.parametrize("failure", ["terms", "clock", "rate", "timeout"])
def test_osrm_response_cannot_publish_a_stale_offer(client, api_case, monkeypatch, failure):
    _, passenger, ride_id, booking_id, point, scope, clock = api_case

    def mutate_while_routing():
        with Session(engine) as session:
            ride = session.exec(select(Ride).where(Ride.id == ride_id).with_for_update(nowait=True)).one()
            assert session.exec(select(Booking).where(Booking.id == booking_id).with_for_update(nowait=True)).one()
            if failure == "terms":
                ride.terms_version += 1
            elif failure == "clock":
                clock[0] = ride.depart_at - timedelta(hours=2)
            elif failure == "rate":
                monkeypatch.setattr(settings, "rideshare_detour_cap_rate_generation", 5)
            session.commit()

    calls = _osrm(monkeypatch, point, update=mutate_while_routing, unavailable=failure == "timeout")
    assert _quote(client, booking_id, passenger, scope).status_code == 409
    assert len(calls) == 2
    with Session(engine) as session:
        assert session.exec(select(PendingDetourCap).where(PendingDetourCap.booking_id == booking_id)).first() is None


@POSTGRES
def test_expiry_and_stale_rate_need_new_explicit_consent(client, api_case, monkeypatch):
    driver, passenger, _, booking_id, point, scope, clock = api_case
    _osrm(monkeypatch, point)
    first = _quote(client, booking_id, passenger, scope).json()
    assert _accept(client, booking_id, passenger, scope, first).status_code == 200
    clock[0] += timedelta(seconds=120)
    assert _accept(client, booking_id, passenger, scope, first).status_code == 409
    assert _read(client, booking_id, driver, scope).status_code == 409
    second = _quote(client, booking_id, passenger, scope).json()
    assert first["offer_id"] != second["offer_id"] and not second["passenger_confirmed"]
    monkeypatch.setattr(settings, "rideshare_detour_cap_rate_generation", 5)
    assert _accept(client, booking_id, passenger, scope, second).status_code == 409
    third = _quote(client, booking_id, passenger, scope).json()
    assert second["offer_id"] != third["offer_id"]
    assert _accept(client, booking_id, passenger, scope, third).status_code == 200

@POSTGRES
@pytest.mark.parametrize("change", ["address_policy", "reference_revision", "policy_generation"])
def test_current_offer_is_invalidated_by_authoritative_input_change(client, api_case, monkeypatch, change):
    driver, passenger, _, booking_id, point, scope, _ = api_case
    _osrm(monkeypatch, point)
    before = _quote(client, booking_id, passenger, scope)
    assert before.status_code == 200
    original = before.json()
    assert _accept(client, booking_id, passenger, scope, original).status_code == 200

    if change == "address_policy":
        monkeypatch.setattr(settings, "rideshare_detour_address_limit_seconds", 1900)
    else:
        with Session(engine) as session:
            if change == "reference_revision":
                place = session.exec(select(Settlement).order_by(Settlement.id)).first()
                previous = place.name_ru
                place.name_ru += " Синтетика"
                session.flush()
                place.name_ru = previous
            else:
                generation = session.get(DetourScheduledPolicy, 1).generation
                different = settings.model_copy(update={
                    "rideshare_detour_address_axes": settings.rideshare_detour_address_axes + " ",
                })
                activated = activate_scheduled_detour_policy(session, different, expected_generation=generation)
                assert activated is not None
                assert activate_scheduled_detour_policy(session, settings, expected_generation=activated[0])
            session.commit()

    assert _read(client, booking_id, driver, scope).status_code == 409
    assert _accept(client, booking_id, passenger, scope, original).status_code == 409
    again = _quote(client, booking_id, passenger, scope)
    assert again.status_code == 200, again.text
    fresh = again.json()
    assert fresh["offer_id"] != original["offer_id"] and not fresh["passenger_confirmed"]
    assert fresh["maximum_rubles"] == original["maximum_rubles"]
