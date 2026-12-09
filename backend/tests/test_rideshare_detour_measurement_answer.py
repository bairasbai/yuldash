"""Address measurement on the existing driver-consent command."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event, local

import httpx
import pytest
from sqlmodel import Session

from app.config import settings
from app.db import engine
from app.models import Booking, Ride, UserRole
from app.rideshare_detour_osrm import configured_osrm_router
from app.routers import meeting
from test_rideshare_detour_agreement import _agree, _confirm, _propose, _submission_cutoff, trip as agreement_trip
from test_rideshare_detour_osrm import _reply


ORIGIN = "http://127.0.0.1:54861"
NAMES = ("Сибай", "Ургаза", "Бурибай", "Акъяр")
ANCHORS = ((40.1, 42.1), (40.2, 42.2), (40.3, 42.3), (40.4, 42.4))
LIMIT = 1800
POSTGRES_ONLY = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL locks")
trip = agreement_trip


def _axis_for(point):
    return {
        "anchors": [{"place": place, "point": coords} for place, coords in zip(NAMES, ANCHORS, strict=True)],
        "slots": [{
            "stop": NAMES[1],
            "kind": "pickup",
            "edge": [NAMES[1], NAMES[2]],
            "area": {
                "latitude": [point["lat"] - 0.01, point["lat"] + 0.01],
                "longitude": [point["lng"] - 0.01, point["lng"] + 0.01],
            },
        }],
    }


@pytest.fixture
def measured_trip(client, trip, monkeypatch):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 120)
    clock = [_submission_cutoff(rid, 120)]
    monkeypatch.setattr(meeting, "utcnow", lambda: clock[0])
    created = _propose(client, passenger, bid, {**point, "note": "Синтетическая личная заметка"})
    assert created.status_code == 200, created.text
    clock[0] += timedelta(seconds=1)
    axis = _axis_for(point)
    monkeypatch.setattr(settings, "rideshare_detour_address_measurement_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_address_axes", json.dumps([axis]))
    monkeypatch.setattr(settings, "rideshare_detour_address_limit_seconds", LIMIT)
    monkeypatch.setattr(settings, "rideshare_detour_osrm_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_osrm_url", ORIGIN)
    monkeypatch.setattr(settings, "rideshare_detour_osrm_max_snap_meters", 30)
    pushes = []
    monkeypatch.setattr(meeting, "_push", lambda session, user_id, *args: pushes.append(user_id))
    return driver, passenger, rid, bid, point, pushes


def _mock_osrm(monkeypatch, point, *, extra_seconds=1799, before_baseline=None, error=False):
    pin = point["lat"], point["lng"]
    local_session = local()
    original_prepare = meeting._measure_pending_detour
    requests = []

    def track_transaction(session, *args):
        local_session.session = session
        try:
            return original_prepare(session, *args)
        finally:
            del local_session.session

    def send(request):
        assert not local_session.session.in_transaction()
        assert str(request.url.copy_with(path="/", query=None)) == ORIGIN + "/"
        assert request.url.params["steps"] == "true"
        points = tuple(tuple(reversed(tuple(map(float, pair.split(",")))))
                       for pair in request.url.path.rsplit("/", 1)[1].split(";"))
        requests.append(points)
        if points == ANCHORS:
            if before_baseline is not None:
                before_baseline()
            if error:
                return httpx.Response(503)
            return httpx.Response(200, json=_reply(ANCHORS, (100, 100, 100), (30, 60, 20)))
        assert points == (*ANCHORS[:2], pin, *ANCHORS[2:])
        return httpx.Response(200, json=_reply(points, (100, 100, 1200, 100), (30, 30, 30 + extra_seconds, 20)))

    monkeypatch.setattr(meeting, "_measure_pending_detour", track_transaction)
    monkeypatch.setattr(meeting, "configured_osrm_router", lambda cfg: configured_osrm_router(
        cfg, transport=httpx.MockTransport(send),
    ))
    return requests


def _booking_state(bid):
    with Session(engine) as session:
        row = session.get(Booking, bid)
        return (row.meet_version, row.meet_proposal, row.detour_agreements_json,
                row.price, row.pay_amount, row.seats, row.meet_lat, row.meet_lng)


@pytest.mark.parametrize("extra_seconds,expected", [(1799.999, 200), (1800, 200), (1800.001, 409)])
@pytest.mark.parametrize("reverse_axis", [False, True])
def test_private_measurement_checks_duration_and_preserves_booked_terms(
    client, measured_trip, monkeypatch, extra_seconds, expected, reverse_axis,
):
    driver, passenger, rid, bid, point, pushes = measured_trip
    if reverse_axis:
        axis = _axis_for(point)
        axis["anchors"].reverse()
        monkeypatch.setattr(settings, "rideshare_detour_address_axes", json.dumps([axis]))
    monkeypatch.setattr(settings, "rideshare_detour_route_lock_enabled", True)
    closed = client.post(f"/rides/{rid}/close-detour-requests", headers=driver["auth"])
    assert closed.status_code == 200, closed.text

    requests = _mock_osrm(monkeypatch, point, extra_seconds=extra_seconds)
    before = _booking_state(bid)
    response = _agree(client, driver, bid)

    assert response.status_code == expected, response.text
    assert len(requests) == 2
    if expected == 200:
        current = _booking_state(bid)
        assert current[0] == before[0] + 1
        assert current[1] == "" and json.loads(current[2])["pickup"]["proposal_id"] == "detour-1"
        assert current[3:6] == before[3:6]
        assert len(pushes) == 1
        retry = _agree(client, driver, bid)
        assert retry.status_code == 200 and retry.json()["already"] is True
        assert len(requests) == 2 and len(pushes) == 1
        assert _booking_state(bid) == current
    else:
        assert response.json()["detail"]["code"] == "detour_duration_limit"
        assert response.json()["detail"]["ba"] == "Өҫтәмә инеүҙәр оҙаҡҡа һуҙыла. Берәйһен алып ташла."
        assert _booking_state(bid) == before and not pushes


@pytest.mark.parametrize("reason", ["no-axis", "two-axes", "outside-area", "router-error", "wrong-driver"])
def test_measurement_refusals_do_not_apply_pending_consent(client, measured_trip, monkeypatch, user_factory, reason):
    driver, passenger, _, bid, point, pushes = measured_trip
    axis = _axis_for(point)
    if reason == "no-axis":
        monkeypatch.setattr(settings, "rideshare_detour_address_axes", "")
    elif reason == "two-axes":
        monkeypatch.setattr(settings, "rideshare_detour_address_axes", json.dumps([axis, axis]))
    elif reason == "outside-area":
        axis["slots"][0]["area"]["latitude"] = [point["lat"] + 0.02, point["lat"] + 0.04]
        monkeypatch.setattr(settings, "rideshare_detour_address_axes", json.dumps([axis]))
    elif reason == "wrong-driver":
        driver = user_factory("Посторонний водитель", role=UserRole.driver)

    requests = _mock_osrm(monkeypatch, point, error=reason == "router-error")
    before = _booking_state(bid)
    response = _agree(client, driver, bid)
    assert response.status_code == (403 if reason == "wrong-driver" else 409), response.text
    if reason != "wrong-driver":
        detail = response.json()["detail"]
        assert detail["code"] == "detour_route_unavailable"
        assert detail["ba"] == "Был маршрутта өҫтәмә инеүҙәр әлегә мөмкин түгел."
        assert "Синтетическая личная заметка" not in response.text
    assert len(requests) == (1 if reason == "router-error" else 0)
    assert _booking_state(bid) == before and not pushes


def test_measurement_flag_off_leaves_existing_consent_available(client, measured_trip, monkeypatch):
    driver, _, _, bid, point, pushes = measured_trip
    monkeypatch.setattr(settings, "rideshare_detour_address_measurement_enabled", False)
    requests = _mock_osrm(monkeypatch, point)
    result = _agree(client, driver, bid)
    assert result.status_code == 200, result.text
    assert not requests and len(pushes) == 1


def test_router_uses_the_same_config_snapshot_as_the_pin(client, measured_trip, monkeypatch):
    driver, _, _, bid, point, pushes = measured_trip
    requests = _mock_osrm(monkeypatch, point)
    catalog = meeting.geo._entry

    def change_origin(session):
        monkeypatch.setattr(settings, "rideshare_detour_osrm_url", "http://127.0.0.1:54862")
        return catalog(session)

    monkeypatch.setattr(meeting.geo, "_entry", change_origin)
    before = _booking_state(bid)
    result = _agree(client, driver, bid)
    assert result.status_code == 409 and result.json()["detail"]["code"] == "detour_route_unavailable"
    assert len(requests) == 2
    assert _booking_state(bid) == before and not pushes


@POSTGRES_ONLY
@pytest.mark.parametrize("change", ["replace", "withdraw", "depart", "driver", "link", "disable", "policy", "origin"])
def test_concurrent_change_commits_while_the_router_is_waiting(
    client, measured_trip, monkeypatch, user_factory, change,
):
    driver, passenger, rid, bid, point, pushes = measured_trip
    # Allow a newer proposal in the replacement case. The deadline-after-proposal case is covered above.
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", None)
    started, release = Event(), Event()

    def hold():
        started.set()
        assert release.wait(timeout=12), "the concurrent mutation never completed"

    requests = _mock_osrm(monkeypatch, point, before_baseline=hold)

    def change_consent_basis():
        if change == "replace":
            result = _propose(client, passenger, bid, point, version=1, proposal_id="replacement")
            assert result.status_code == 200, result.text
        elif change == "withdraw":
            result = client.post(f"/bookings/{bid}/meeting-point/withdraw", headers=passenger["auth"], json={
                "proposal_id": "detour-1", "base_version": 1,
            })
            assert result.status_code == 200, result.text
        elif change == "depart":
            result = client.post(f"/rides/{rid}/depart", headers=driver["auth"])
            assert result.status_code == 200, result.text
        elif change == "driver":
            other = user_factory("Новый водитель", role=UserRole.driver)
            with Session(engine) as session:
                ride = session.get(Ride, rid)
                ride.driver_id = other["id"]
                session.commit()
        elif change == "link":
            from test_flows import _publish

            other_ride = _publish(client, driver, frm="Сибай", to="Акъяр", waypoints="Ургаза | Бурибай",
                                  stop_boarding_minutes=[20, 40], depart_at="2030-01-01T11:00:00")
            with Session(engine) as session:
                booking = session.get(Booking, bid)
                booking.ride_id = other_ride["id"]
                session.commit()
        elif change == "disable":
            monkeypatch.setattr(settings, "rideshare_detour_address_measurement_enabled", False)
        elif change == "policy":
            monkeypatch.setattr(settings, "rideshare_detour_address_limit_seconds", LIMIT + 1)
        else:
            monkeypatch.setattr(settings, "rideshare_detour_osrm_url", "http://127.0.0.1:54862")

    with ThreadPoolExecutor(max_workers=2) as pool:
        answer = pool.submit(_agree, client, driver, bid)
        try:
            assert started.wait(timeout=8), "router was never reached"
            pool.submit(change_consent_basis).result(timeout=7)
            expected = _booking_state(bid)
            unrelated_pushes = list(pushes)
            assert not expected[2]
        finally:
            release.set()
        response = answer.result(timeout=12)
    assert response.status_code == (403 if change == "driver" else 404 if change == "link" else 409), response.text
    codes = {"replace": "meeting_point_stale", "withdraw": "meeting_point_stale", "depart": "detour_departed",
             "disable": "detour_route_unavailable", "policy": "detour_route_unavailable", "origin": "detour_route_unavailable"}
    if change in codes:
        assert response.json()["detail"]["code"] == codes[change]
    assert len(requests) == 2
    assert _booking_state(bid) == expected
    assert pushes == unrelated_pushes


@POSTGRES_ONLY
def test_two_measured_driver_answers_record_and_notify_once(client, measured_trip, monkeypatch):
    driver, _, _, bid, point, pushes = measured_trip
    both_waiting = Barrier(2)
    requests = _mock_osrm(monkeypatch, point, before_baseline=lambda: both_waiting.wait(timeout=10))
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_agree, client, driver, bid) for _ in range(2)]
        replies = [future.result(timeout=20) for future in futures]

    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert sorted(bool(reply.json().get("already")) for reply in replies) == [False, True]
    state = _booking_state(bid)
    assert state[0] == 2
    assert json.loads(state[2])["pickup"]["proposal_id"] == "detour-1"
    assert len(pushes) == 1 and len(requests) == 4
