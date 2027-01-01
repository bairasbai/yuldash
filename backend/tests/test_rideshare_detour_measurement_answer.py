"""Address measurement on the existing driver-consent command."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier, Event, local

import httpx
import pytest
from sqlmodel import Session

from app import rideshare_detour
from app.config import settings
from app.db import engine
from app.models import Booking, PickupPoint, Ride, UserRole
from app.rideshare_detour_group import open_detour_group
from app.rideshare_detour_measurement import read_address_measurement_policy
from app.rideshare_detour_osrm import DetourMeasurement, configured_osrm_router
from app.rideshare_detour_route import current_shared_branch_passage, select_address_axis
from app.routers import meeting
from test_rideshare_detour_agreement import _agree, _confirm, _propose, _submission_cutoff, trip as agreement_trip
from test_rideshare_detour_osrm import _reply


ORIGIN = "http://127.0.0.1:54861"
NAMES = ("Сибай", "Ургаза", "Бурибай", "Акъяр")
ANCHORS = ((40.1, 42.1), (40.2, 42.2), (40.3, 42.3), (40.4, 42.4))
LIMIT = 1800
TIMEOUT_DETAIL = "synthetic private OSRM timeout detail"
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


def _mock_osrm(monkeypatch, point, *, extra_seconds=1799, pin_leg_meters=1200,
               before_baseline=None, error=False, timeout_on=None):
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
        if len(requests) == timeout_on:
            raise httpx.ReadTimeout(f"{TIMEOUT_DETAIL}: {request.url}", request=request)
        if points == ANCHORS:
            if before_baseline is not None:
                before_baseline()
            if error:
                return httpx.Response(503)
            return httpx.Response(200, json=_reply(ANCHORS, (100, 100, 100), (30, 60, 20)))
        assert points == (*ANCHORS[:2], pin, *ANCHORS[2:])
        return httpx.Response(200, json=_reply(points, (100, 100, pin_leg_meters, 100), (30, 30, 30 + extra_seconds, 20)))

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


@pytest.mark.parametrize(("distance", "stored_distance"), [(1000, "1000"), (1000.001, "1000.001")])
def test_measured_consent_records_exact_deltas_and_keeps_them_private(
    client, measured_trip, monkeypatch, distance, stored_distance,
):
    driver, passenger, _, bid, point, pushes = measured_trip
    requests = _mock_osrm(monkeypatch, point, pin_leg_meters=distance, extra_seconds=12.0625)
    response = _agree(client, driver, bid)
    assert response.status_code == 200, response.text
    stored = _booking_state(bid)
    assert json.loads(stored[2])["pickup"]["road_measurement"] == {
        "extra_meters": stored_distance, "extra_seconds": "12.0625",
    }
    assert "road_measurement" not in response.text
    for actor in (driver, passenger):
        for path in ("detour", "details"):
            public = client.get(f"/bookings/{bid}/{path}", headers=actor["auth"])
            assert public.status_code == 200, public.text
            assert "road_measurement" not in public.text
        if actor is driver:
            public = client.get("/driver/bookings", headers=actor["auth"])
        else:
            public = client.get("/bookings/mine", headers=actor["auth"])
        assert public.status_code == 200 and "road_measurement" not in public.text

    monkeypatch.setattr(settings, "rideshare_detour_address_axes", "")
    retry = _agree(client, driver, bid)
    assert retry.status_code == 200 and retry.json()["already"] is True
    assert "road_measurement" not in retry.text
    assert len(requests) == 2 and len(pushes) == 1
    assert _booking_state(bid) == stored


@pytest.mark.parametrize("bad_metric", [Decimal("NaN"), Decimal("Infinity"), Decimal("-0.001"), "1", 1])
def test_invalid_measurement_cannot_enter_an_agreement(client, measured_trip, monkeypatch, bad_metric):
    driver, _, _, bid, _, pushes = measured_trip

    class InvalidRouter:
        def measure_address(self, *args):
            return DetourMeasurement(bad_metric, Decimal("1"))

    monkeypatch.setattr(meeting, "configured_osrm_router", lambda config: InvalidRouter())
    before = _booking_state(bid)
    response = _agree(client, driver, bid)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "detour_route_unavailable"
    assert _booking_state(bid) == before and not pushes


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


def _seed_landmark(point):
    with Session(engine) as session:
        landmark = PickupPoint(city="Ургаза", is_seed=True, lat=point["lat"], lng=point["lng"])
        session.add(landmark)
        session.commit()
        return landmark.id


def _set_shared_branches(monkeypatch, branches, *, reverse=False, conflicting_id=None):
    axes = json.loads(settings.rideshare_detour_address_axes)
    axis = axes[0]
    slot = axis["slots"][0]
    slot["shared_branches"] = [{"id": name, "landmark_ids": ids} for name, ids in branches]
    if conflicting_id is not None:
        axis["slots"].append({**slot, "kind": "dropoff", "shared_branches": [
            {"id": "sibling", "landmark_ids": [conflicting_id]},
        ]})
    if reverse:
        axis["anchors"].reverse()
    monkeypatch.setattr(settings, "rideshare_detour_address_axes", json.dumps(axes))


def test_approved_curated_landmarks_share_only_their_certified_branch(
    client, measured_trip, monkeypatch, user_factory,
):
    driver, passenger, rid, bid, point, pushes = measured_trip
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 180)
    monkeypatch.setattr(settings, "rideshare_detour_route_lock_enabled", True)
    cutoff = _submission_cutoff(rid, 180)
    clock = [cutoff]
    monkeypatch.setattr(meeting, "utcnow", lambda: clock[0])
    monkeypatch.setattr(rideshare_detour, "utcnow", lambda: clock[0])
    pins = [point, {**point, "lat": point["lat"] + 0.001}, {**point, "lng": point["lng"] + 0.001}]
    landmarks = [_seed_landmark(pin) for pin in pins]
    branches = [("east", landmarks[:2]), ("west", landmarks[2:])]
    _set_shared_branches(monkeypatch, branches)
    consents = [(passenger, bid, 1)]
    for _ in range(2):
        outsider = user_factory("Попутчик синтетического заезда")
        booked = client.post("/bookings", headers=outsider["auth"], json={
            "ride_id": rid, "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай", "route_detour": True,
        })
        assert booked.status_code == 200, booked.text
        new_bid = booked.json()["id"]
        _confirm(client, driver, new_bid)
        consents.append((outsider, new_bid, 0))

    for (owner, booking_id, version), pin, landmark_id in zip(consents, pins, landmarks, strict=True):
        proposal = _propose(
            client, owner, booking_id, {**pin, "landmark_id": landmark_id},
            version=version, proposal_id="curated",
        )
        assert proposal.status_code == 200, proposal.text
    closed = client.post(f"/rides/{rid}/close-detour-requests", headers=driver["auth"])
    assert closed.status_code == 200, closed.text
    clock[0] += timedelta(seconds=1)

    witnesses = []
    original_prepare = meeting._measure_pending_detour
    for index, ((owner, booking_id, version), pin, landmark_id) in enumerate(zip(consents, pins, landmarks, strict=True)):
        monkeypatch.setattr(meeting, "_measure_pending_detour", original_prepare)
        calls = _mock_osrm(monkeypatch, pin)
        before = _booking_state(booking_id)
        previous_pushes = len(pushes)
        response = _agree(client, driver, booking_id, version=version + 1, proposal_id="curated")
        assert response.status_code == 200, response.text
        assert len(pushes) == previous_pushes + 1 and pushes[-1] == owner["id"]
        after = _booking_state(booking_id)
        accepted_terms = json.loads(after[2])["pickup"]
        assert accepted_terms["submission_proof"] == json.loads(before[1])["submission_proof"]
        assert accepted_terms["road_measurement"] == {"extra_meters": "1200", "extra_seconds": "1799"}
        witness = accepted_terms["shared_branch"]
        witnesses.append(witness)
        assert set(witness) == {"branch_id", "route_fingerprint", "passage"}
        assert witness["passage"] == 2 and len(witness["route_fingerprint"]) == 64
        assert after[3:6] == before[3:6]
        for actor in (owner, driver):
            state = client.get(f"/bookings/{booking_id}/detour", headers=actor["auth"])
            assert state.status_code == 200
            public_terms = state.json()["agreements"]["pickup"]
            assert not {"shared_branch", "submission_proof", "road_measurement"} & public_terms.keys()
        assert "shared_branch" not in response.text and "submission_proof" not in response.text
        if index == 0:
            # Reconfiguring the branch does not change an already recorded consent.
            _set_shared_branches(monkeypatch, [("changed", [landmark_id])])
            retry = _agree(client, driver, booking_id, version=version + 1, proposal_id="curated")
            assert retry.status_code == 200 and retry.json()["already"]
            assert _booking_state(booking_id) == after and len(calls) == 2
            assert len(pushes) == previous_pushes + 1
            _set_shared_branches(monkeypatch, branches)

    assert witnesses[0] == witnesses[1]
    assert witnesses[2]["branch_id"] == "west"
    assert witnesses[2]["passage"] == witnesses[0]["passage"]
    assert witnesses[2]["route_fingerprint"] != witnesses[0]["route_fingerprint"]

    with Session(engine) as session:
        ride = session.get(Ride, rid)
        rows = [session.get(Booking, booking_id) for _, booking_id, _ in consents]
        policy = read_address_measurement_policy(settings)
        catalog = meeting.geo._entry(session)
        axis = select_address_axis(ride, catalog, policy.axes)
        freeze_at = ride.depart_at - timedelta(hours=2)

        def current_passage(booking, kind, _term):
            return current_shared_branch_passage(
                ride, booking, kind, catalog=catalog, axis=axis,
                landmark=session.get(PickupPoint, booking.meet_landmark_id),
            )

        def members():
            return open_detour_group(
                ride, rows, passage=witnesses[0], freeze_at=freeze_at, current_passage=current_passage,
            )

        assert cutoff < clock[0] < freeze_at
        assert members() == {rows[0].id: 1, rows[1].id: 1}
        point = session.get(PickupPoint, landmarks[0])
        point.lat += 0.001
        session.add(point)
        session.flush()
        assert members() == {rows[1].id: 1}


@pytest.mark.parametrize("reason", ["wrong-pin", "not-curated", "not-listed", "ambiguous-slot",
                                    "ambiguous-edge", "moved", "on-route"])
def test_untrusted_branch_does_not_replace_the_ordinary_consent(client, measured_trip, monkeypatch, reason):
    driver, passenger, _, bid, point, _ = measured_trip
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", None)
    trusted_pin = {**point, "lat": point["lat"] + 0.001} if reason == "wrong-pin" else point
    landmark_id = _seed_landmark(trusted_pin)
    branches = [("east", [landmark_id if reason != "not-listed" else landmark_id + 1])]
    if reason == "ambiguous-slot":
        branches.append(("west", [landmark_id]))
    _set_shared_branches(monkeypatch, branches, conflicting_id=landmark_id if reason == "ambiguous-edge" else None)
    proposal = _propose(client, passenger, bid, {**point, "landmark_id": landmark_id}, version=1, proposal_id="curated")
    assert proposal.status_code == 200, proposal.text

    def change_source():
        with Session(engine) as session:
            landmark = session.get(PickupPoint, landmark_id)
            if reason == "not-curated":
                landmark.is_seed = False
            else:
                landmark.lat += 0.001
            session.commit()

    if reason == "not-curated":
        change_source()
    _mock_osrm(
        monkeypatch, point, before_baseline=change_source if reason == "moved" else None,
        pin_leg_meters=1000 if reason == "on-route" else 1200,
    )
    before = _booking_state(bid)
    response = _agree(client, driver, bid, version=2, proposal_id="curated")
    assert response.status_code == 200, response.text
    after = _booking_state(bid)
    term = json.loads(after[2])["pickup"]
    assert "shared_branch" not in term
    assert term["road_measurement"]["extra_meters"] == ("1000" if reason == "on-route" else "1200")
    assert after[3:6] == before[3:6]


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


@pytest.mark.parametrize("timeout_on", [1, 2], ids=["baseline", "detour"])
def test_osrm_read_timeout_leaves_pending_consent_private_and_unchanged(
    client, measured_trip, monkeypatch, caplog, timeout_on,
):
    driver, _, _, bid, point, pushes = measured_trip
    requests = _mock_osrm(monkeypatch, point, timeout_on=timeout_on)

    def booking_row():
        with Session(engine) as session:
            booking = session.get(Booking, bid)
            return tuple(getattr(booking, column.key) for column in Booking.__table__.columns)

    before = booking_row()
    with caplog.at_level(logging.INFO, logger="yuldash"), caplog.at_level(logging.INFO, logger="httpx"):
        response = _agree(client, driver, bid)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "detour_route_unavailable"
    assert booking_row() == before and not pushes
    detour = (*ANCHORS[:2], (point["lat"], point["lng"]), *ANCHORS[2:])
    assert requests == [ANCHORS, detour][:timeout_on]
    app_log = "\n".join(record.getMessage() for record in caplog.records if record.name == "yuldash")
    assert "/bookings/{booking_id}/meeting-point/answer -> 409" in app_log
    assert f"/bookings/{bid}/meeting-point/answer" not in app_log
    if timeout_on == 2:
        assert any(record.name == "httpx" and 'GET <osrm-url-скрыт> "HTTP/1.1 200 OK"' in record.getMessage()
                   for record in caplog.records)
    private_coordinates = [str(point["lat"]), str(point["lng"])]
    private_coordinates.extend(f"{lng},{lat}" for lat, lng in ANCHORS)
    for captured in (response.text, caplog.text):
        for private in (TIMEOUT_DETAIL, ORIGIN, *private_coordinates):
            assert private not in captured


def test_measurement_flag_off_leaves_existing_consent_available(client, measured_trip, monkeypatch):
    driver, _, _, bid, point, pushes = measured_trip
    monkeypatch.setattr(settings, "rideshare_detour_address_measurement_enabled", False)
    requests = _mock_osrm(monkeypatch, point)
    result = _agree(client, driver, bid)
    assert result.status_code == 200, result.text
    assert not requests and len(pushes) == 1
    assert "road_measurement" not in json.loads(_booking_state(bid)[2])["pickup"]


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
    term = json.loads(state[2])["pickup"]
    assert term["proposal_id"] == "detour-1"
    assert term["road_measurement"] == {"extra_meters": "1200", "extra_seconds": "1799"}
    assert len(pushes) == 1 and len(requests) == 4
