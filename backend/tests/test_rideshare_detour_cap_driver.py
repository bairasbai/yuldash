"""The normal driver answer commits the exact detour cap once on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import httpx
import pytest
from sqlmodel import Session, select

from app import rideshare_detour, rideshare_detour_cap_driver as driver_cap
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus
from app.rideshare_detour_cap_models import DetourCapReceipt, PendingDetourCap
from app.rideshare_detour_osrm import DetourMeasurementUnavailable, configured_osrm_router
from app.routers import meeting, meeting_detour_cap
from test_rideshare_detour_cap_api import _accept, _configure_shared_proposal, _osrm, _quote, _read  # noqa: F401
from test_rideshare_detour_cap_api import api_case, measured_trip, trip  # noqa: F401
from test_rideshare_detour_measurement_answer import ANCHORS
from test_rideshare_detour_osrm import _reply


POSTGRES = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires migrated PostgreSQL")


@pytest.fixture
def cap_answer_case(request, monkeypatch):
    case = request.getfixturevalue("api_case")
    clock = case[-1]
    monkeypatch.setattr(driver_cap, "detour_observation_time", lambda _: clock[0])
    return case


def _answer(client, booking_id, actor, body):
    return client.post(f"/bookings/{booking_id}/meeting-point/answer", json=body, headers=actor["auth"])


def _cap_body(scope, offer):
    return {**scope, "accept": True, "confirm_detour": True,
            "cap_offer_id": offer["offer_id"], "cap_maximum_rubles": offer["maximum_rubles"]}


def _start(client, case, monkeypatch, *, confirm=True):
    _, passenger, _, booking_id, point, scope, _ = case
    requests = _osrm(monkeypatch, point)
    quoted = _quote(client, booking_id, passenger, scope)
    assert quoted.status_code == 200, quoted.text
    offer = quoted.json()
    if confirm:
        assert _accept(client, booking_id, passenger, scope, offer).status_code == 200
    monkeypatch.setattr(driver_cap, "configured_osrm_router", meeting_detour_cap.configured_osrm_router)
    return offer, _cap_body(scope, offer), requests


def _before(booking):
    return booking.meet_version, booking.meet_proposal, booking.meet_lat, booking.meet_lng, booking.price, booking.pay_amount


@POSTGRES
def test_cap_answer_writes_receipt_discards_pending_and_replays_after_expiry(client, cap_answer_case, monkeypatch):
    driver, passenger, _, booking_id, _, scope, clock = cap_answer_case
    offer, body, requests = _start(client, cap_answer_case, monkeypatch, confirm=False)
    assert _answer(client, booking_id, driver, {**scope, "accept": True, "confirm_detour": True}).status_code == 409
    assert _answer(client, booking_id, driver, body).status_code == 409
    assert len(requests) == 2
    assert _accept(client, booking_id, passenger, scope, offer).status_code == 200
    with Session(engine) as session:
        previous = _before(session.get(Booking, booking_id))

    completed = _answer(client, booking_id, driver, body)
    assert completed.status_code == 200, completed.text
    projected = completed.json()["detour_cap"]
    assert projected == {
        "offer_id": offer["offer_id"], "maximum_rubles": 13, "proposal_version": scope["base_version"], "kind": "pickup",
    }
    assert len(requests) == 4
    clock[0] += timedelta(minutes=12)
    monkeypatch.setattr(settings, "rideshare_detour_cap_http_enabled", False)
    with Session(engine) as session, session.begin():
        session.get(Booking, booking_id).traveler_name = "Тестовый пассажир"
    exact = _answer(client, booking_id, driver, body)
    assert exact.status_code == 200 and exact.json()["already"] is True and exact.json()["detour_cap"] == projected
    assert _answer(client, booking_id, driver, {**body, "cap_maximum_rubles": 14}).status_code == 409
    assert _answer(client, booking_id, driver, {**body, "cap_offer_id": "x" * 24}).status_code == 409
    assert _answer(client, booking_id, passenger, body).status_code == 403
    assert len(requests) == 4
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert booking.meet_version == previous[0] + 1 and not booking.meet_proposal
        assert (booking.price, booking.pay_amount) == previous[-2:]
        assert rideshare_detour.agreements(booking)["pickup"]["proposal_id"] == scope["proposal_id"]
        assert session.get(PendingDetourCap, offer["offer_id"]) is None
        assert session.get(DetourCapReceipt, (booking_id, "pickup", scope["base_version"])).maximum_rubles == 13


@POSTGRES
@pytest.mark.parametrize("action", ["quote", "accept", "answer", "answer_after_measurement"])
def test_historical_pending_cap_for_another_cannot_be_agreed(client, cap_answer_case, monkeypatch, action):
    driver, passenger, _, booking_id, point, scope, _ = cap_answer_case
    offer, body, requests = _start(client, cap_answer_case, monkeypatch, confirm=action.startswith("answer"))
    requests.clear()
    with Session(engine) as session:
        previous = _before(session.get(Booking, booking_id))

    def book_for_another():
        with Session(engine) as session, session.begin():
            session.get(Booking, booking_id).traveler_name = "Тестовый пассажир"

    if action == "answer_after_measurement":
        requests = _osrm(monkeypatch, point, update=book_for_another)
        monkeypatch.setattr(driver_cap, "configured_osrm_router", meeting_detour_cap.configured_osrm_router)
    else:
        book_for_another()

    if action == "quote":
        response = _quote(client, booking_id, passenger, scope)
    elif action == "accept":
        response = _accept(client, booking_id, passenger, scope, offer)
    else:
        response = _answer(client, booking_id, driver, body)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "booking_traveler_detour_unavailable"
    assert len(requests) == (2 if action == "answer_after_measurement" else 0)
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert _before(booking) == previous
        assert rideshare_detour.agreements(booking) == {}
        assert session.get(DetourCapReceipt, (booking_id, "pickup", scope["base_version"])) is None


def test_detour_state_distinguishes_off_from_unavailable_and_required(client, cap_answer_case, monkeypatch):
    driver, passenger, _, booking_id, _, _, _ = cap_answer_case
    address = f"/bookings/{booking_id}/detour"
    expected = "required" if engine.dialect.name == "postgresql" else "unavailable"
    for actor in (driver, passenger):
        active = client.get(address, headers=actor["auth"])
        assert active.status_code == 200 and active.json()["cap_mode"] == expected
        assert active.headers["cache-control"] == "no-store"

    monkeypatch.setattr(settings, "rideshare_detour_cap_rubles_per_km", None)
    unavailable = client.get(address, headers=driver["auth"])
    assert unavailable.status_code == 200 and unavailable.json()["cap_mode"] == "unavailable"
    monkeypatch.setattr(settings, "rideshare_detour_cap_http_enabled", False)
    off = client.get(address, headers=driver["auth"])
    assert off.status_code == 200 and "cap_mode" not in off.json()


@POSTGRES
def test_both_participants_recover_exact_receipt_after_expiry_and_terminal_state(
    client, cap_answer_case, monkeypatch, user_factory,
):
    driver, passenger, _, booking_id, _, _, clock = cap_answer_case
    outsider = user_factory("Посторонний")
    offer, body, requests = _start(client, cap_answer_case, monkeypatch)
    base = f"/bookings/{booking_id}/meeting-point/detour-cap/receipts"
    address = f"{base}/{offer['offer_id']}"

    pending = client.get(address, headers=driver["auth"])
    assert pending.status_code == 404 and pending.headers["cache-control"] == "no-store"
    completed = _answer(client, booking_id, driver, body)
    assert completed.status_code == 200
    expected = completed.json()["detour_cap"]
    assert set(expected) == {"offer_id", "maximum_rubles", "proposal_version", "kind"}

    clock[0] += timedelta(minutes=12)
    monkeypatch.setattr(settings, "rideshare_detour_cap_http_enabled", False)
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        booking.status = BookingStatus.done
        session.commit()

    for actor in (driver, passenger):
        received = client.get(address, headers=actor["auth"])
        assert received.status_code == 200 and received.json() == expected
        assert received.headers["cache-control"] == "no-store"
        unknown = client.get(f"{base}/{'x' * 24}", headers=actor["auth"])
        assert unknown.status_code == 404 and unknown.headers["cache-control"] == "no-store"
    rejected = client.get(address, headers=outsider["auth"])
    assert rejected.status_code == 403 and rejected.headers["cache-control"] == "no-store"
    assert "maximum_rubles" not in rejected.json()
    assert client.get(address).status_code == 401
    assert len(requests) == 4


@pytest.mark.parametrize("override", [
    {"cap_maximum_rubles": None}, {"cap_offer_id": None}, {"cap_maximum_rubles": True},
    {"cap_maximum_rubles": "13"}, {"base_version": True}, {"base_version": "1"},
    {"confirm_detour": False}, {"accept": "true"}, {"proposal_id": ""},
])
def test_paid_driver_confirmation_requires_the_exact_wire_types(client, cap_answer_case, override):
    driver, _, _, booking_id, _, scope, _ = cap_answer_case
    body = {**scope, "accept": True, "confirm_detour": True, "cap_offer_id": "s" * 24, "cap_maximum_rubles": 13}
    assert _answer(client, booking_id, driver, {**body, **override}).status_code == 422


@POSTGRES
@pytest.mark.parametrize("failure", ["receipt", "consumption"])
def test_cap_failure_after_meeting_cas_rolls_back_every_write(client, cap_answer_case, monkeypatch, failure):
    driver, _, _, booking_id, _, scope, _ = cap_answer_case
    offer, body, _ = _start(client, cap_answer_case, monkeypatch)
    with Session(engine) as session:
        prior = _before(session.get(Booking, booking_id))

    with monkeypatch.context() as patch:
        if failure == "receipt":
            patch.setattr(driver_cap, "store_detour_cap_after_agreement_under_locks", lambda *_a, **_kw: None)
        else:
            original = meeting.finalize_driver_cap_after_agreement

            def fail_consumption(*args):
                original(*args)
                raise DetourMeasurementUnavailable("synthetic commit refusal")

            patch.setattr(meeting, "finalize_driver_cap_after_agreement", fail_consumption)
        assert _answer(client, booking_id, driver, body).status_code == 409

    with Session(engine) as session:
        assert _before(session.get(Booking, booking_id)) == prior
        assert session.get(DetourCapReceipt, (booking_id, "pickup", scope["base_version"])) is None
        assert session.get(PendingDetourCap, offer["offer_id"]).passenger_confirmed_at is not None
    assert _answer(client, booking_id, driver, body).status_code == 200


@POSTGRES
@pytest.mark.parametrize("change", ["route_withdrawn", "rate", "expires", "composition", "seasonal_pause"])
def test_driver_must_recheck_after_osrm_before_any_write(client, cap_answer_case, monkeypatch, change):
    driver, passenger, _, booking_id, point, scope, clock = cap_answer_case
    if change == "seasonal_pause":
        _configure_shared_proposal(monkeypatch, booking_id, point, gap=None)
    offer, body, _ = _start(client, cap_answer_case, monkeypatch)

    def change_before_response():
        if change == "route_withdrawn":
            withdrawn = client.post(f"/bookings/{booking_id}/meeting-point/withdraw", json=scope, headers=passenger["auth"])
            assert withdrawn.status_code == 200, withdrawn.text
        elif change == "rate":
            monkeypatch.setattr(settings, "rideshare_detour_cap_rate_generation", 6)
        elif change == "seasonal_pause":
            monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"east":[]}')
        elif change == "composition":
            with Session(engine) as session:
                booking = session.get(Booking, booking_id)
                booking.seats = 2
                booking.traveler_count = 2
                session.commit()
        else:
            clock[0] += timedelta(seconds=120)

    requests = _osrm(monkeypatch, point, update=change_before_response)
    monkeypatch.setattr(driver_cap, "configured_osrm_router", meeting_detour_cap.configured_osrm_router)
    answer = _answer(client, booking_id, driver, body)
    assert answer.status_code == 409
    assert len(requests) == 2
    if change == "seasonal_pause":
        for response in (answer, _quote(client, booking_id, passenger, scope)):
            assert (response.status_code, response.json()["detail"]["code"]) == (409, "detour_branch_paused")
        for response in (_accept(client, booking_id, passenger, scope, offer), _read(client, booking_id, driver, scope)):
            assert response.status_code == 200 and response.json()["passenger_confirmed"] is True
            assert response.json()["offer_id"] == offer["offer_id"]
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert rideshare_detour.agreements(booking) == {}
        assert session.get(DetourCapReceipt, (booking_id, "pickup", scope["base_version"])) is None
        assert session.get(PendingDetourCap, offer["offer_id"]) is not None


@POSTGRES
def test_concurrent_exact_driver_answers_produce_one_receipt_and_one_notice(client, cap_answer_case, monkeypatch):
    driver, _, _, booking_id, point, _, _ = cap_answer_case
    offer, body, _ = _start(client, cap_answer_case, monkeypatch)
    pins = point["lat"], point["lng"]
    baseline = _reply(ANCHORS, (400, 900, 400), (40, 90, 30))
    via = _reply((*ANCHORS[:2], pins, *ANCHORS[2:]), (400, 1200, 1000, 400), (40, 70, 75, 30))
    starting = Barrier(2)
    notices = []

    def send(request):
        is_baseline = request.url.path.count(";") == 3
        if is_baseline:
            starting.wait(timeout=6)
        return httpx.Response(200, json=baseline if is_baseline else via)

    monkeypatch.setattr(driver_cap, "configured_osrm_router",
                        lambda config: configured_osrm_router(config, transport=httpx.MockTransport(send)))
    monkeypatch.setattr(meeting, "_push", lambda *args: notices.append(args[1]))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_answer, client, booking_id, driver, body) for _ in range(2)]
        pair = [future.result(timeout=12) for future in futures]
    assert [response.status_code for response in pair] == [200, 200]
    assert sum(response.json().get("already", False) for response in pair) == 1
    assert len(notices) == 1
    with Session(engine) as session:
        saved = session.exec(select(DetourCapReceipt).where(DetourCapReceipt.offer_id == offer["offer_id"])).all()
        assert len(saved) == 1
        assert session.get(PendingDetourCap, offer["offer_id"]) is None

@POSTGRES
def test_disabled_cap_and_other_account_cannot_finish_a_new_paid_answer(client, cap_answer_case, monkeypatch, user_factory):
    driver, passenger, _, booking_id, _, _, _ = cap_answer_case
    offer, body, requests = _start(client, cap_answer_case, monkeypatch)
    outsider = user_factory("Посторонний водитель")
    assert _answer(client, booking_id, outsider, body).status_code == 403
    assert _answer(client, booking_id, passenger, body).status_code == 403
    monkeypatch.setattr(settings, "rideshare_detour_cap_http_enabled", False)
    assert _answer(client, booking_id, driver, body).status_code == 409
    assert len(requests) == 2
    with Session(engine) as session:
        assert session.get(Booking, booking_id).meet_proposal
        assert session.get(PendingDetourCap, offer["offer_id"]).passenger_confirmed_at is not None


def test_ordinary_decline_remains_available_with_cap_flag_on(client, cap_answer_case):
    driver, _, _, booking_id, _, scope, _ = cap_answer_case
    rejected = _answer(client, booking_id, driver, {**scope, "accept": False})
    assert rejected.status_code == 200, rejected.text
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert not booking.meet_proposal and rideshare_detour.agreements(booking) == {}
