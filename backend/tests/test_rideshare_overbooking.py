from datetime import datetime, timedelta

import pytest
from sqlmodel import Session, select

from app import rideshare_overbooking, safety_logic, services
from app.account import delete_user_account
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Incident, Ride, RideCategory, User, UserRole
from app.routers import bookings, incidents, rides
from app.visibility import PROBLEM_REPORT_WINDOW


@pytest.fixture
def clock(user_factory, monkeypatch):
    seed = user_factory("Дата изолированного сценария")
    start = datetime(2093, 4, 6, 12) + timedelta(days=40 * seed["id"])
    current = [start]
    for module in (rides, incidents, safety_logic, services):
        monkeypatch.setattr(module, "utcnow", lambda: current[0])
    monkeypatch.setattr(settings, "rideshare_overbooking_rank_enabled", True)
    return current


def ride_of(driver, depart, *, boosted=None, category=RideCategory.regular):
    with Session(engine) as session:
        ride = Ride(driver_id=driver["id"], from_city="Сибай", to_city="Акъяр",
                    depart_at=depart, boosted_until=boosted, category=category, seats_left=3, seats_total=3)
        session.add(ride)
        session.commit()
        return ride.id


def booking_of(ride_id, passenger, status=BookingStatus.confirmed, *, confirmed_at=None, cancelled_at=None):
    with Session(engine) as session:
        booking = Booking(ride_id=ride_id, passenger_id=passenger["id"], status=status,
                          confirmed_at=confirmed_at, cancelled_at=cancelled_at)
        session.add(booking)
        session.commit()
        return booking.id


def report(client, passenger, driver, booking_id, **extra):
    payload = {"respondent_id": driver["id"], "booking_id": booking_id,
               "type": rideshare_overbooking.INCIDENT_TYPE, "description": "На посадке не хватило обещанного места."}
    return client.post("/incidents", headers=passenger["auth"], json={**payload, **extra})


def file_overbooking(client, passenger, driver, booking_id):
    response = report(client, passenger, driver, booking_id)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def verdict(client, admin, incident_id, resolution="none", fault="respondent"):
    response = client.post(f"/admin/incidents/{incident_id}/resolve", headers=admin["auth"],
                           json={"resolution": resolution, "fault": fault, "note": "Проверили обстоятельства."})
    assert response.status_code == 200, response.text
    return response.json()


def ranked(now):
    with Session(engine) as session:
        return rideshare_overbooking.active_penalties(session, now)


def listed(client, path="/rides", q=None, **kwargs):
    response = client.get(path, params=q, **kwargs)
    assert response.status_code == 200, response.text
    data = response.json()
    rows = data.get("items") if isinstance(data, dict) else data
    assert all(not any(key.startswith("overbooking_rank") for key in row) for row in rows)
    return [row["id"] for row in rows]


def test_reporting_requires_own_confirmed_rideshare_and_has_no_effect_by_itself(client, user_factory, clock):
    driver = user_factory("Пассажирский водитель", role=UserRole.driver)
    passenger = user_factory("Пассажир")
    stranger = user_factory("Посторонний")
    admin = user_factory("Разбирающий", role=UserRole.admin)
    ride_id = ride_of(driver, clock[0] + timedelta(days=9))
    pending = booking_of(ride_id, passenger, BookingStatus.pending)
    cancelled = booking_of(ride_id, passenger, BookingStatus.cancelled)
    confirmed = booking_of(ride_id, passenger, BookingStatus.cancelled, confirmed_at=clock[0])
    parcel = booking_of(ride_of(driver, clock[0] + timedelta(days=9), category=RideCategory.parcel), passenger)
    assert report(client, passenger, driver, None).status_code == 400
    assert report(client, passenger, driver, confirmed, order_id=99999).status_code == 403
    assert report(client, passenger, driver, confirmed, description=" ").status_code == 400
    assert report(client, passenger, driver, pending).status_code == 403
    assert report(client, passenger, driver, cancelled).status_code == 403
    assert report(client, passenger, driver, parcel).status_code == 403
    assert report(client, stranger, driver, confirmed).status_code == 403
    assert report(client, driver, passenger, confirmed).status_code == 403
    inc = file_overbooking(client, passenger, driver, confirmed)
    assert file_overbooking(client, passenger, driver, confirmed) == inc
    assert driver["id"] not in ranked(clock[0])
    assert client.post(f"/admin/incidents/{inc}/resolve", headers=passenger["auth"],
                       json={"resolution": "none", "fault": "respondent"}).status_code == 403
    verdict(client, admin, inc, resolution="dismissed")
    assert driver["id"] not in ranked(clock[0])


def test_cancelled_booking_details_offer_report_only_to_passenger_inside_window(client, user_factory, clock, monkeypatch):
    driver = user_factory("Водитель отменённой попутки", role=UserRole.driver)
    passenger = user_factory("Пассажир отменённой попутки")
    cancelled_at = clock[0]
    ride_id = ride_of(driver, cancelled_at + timedelta(hours=1))
    confirmed = booking_of(ride_id, passenger, BookingStatus.cancelled,
                           confirmed_at=cancelled_at - timedelta(hours=1), cancelled_at=cancelled_at)
    unconfirmed = booking_of(ride_id, passenger, BookingStatus.cancelled, cancelled_at=cancelled_at)
    monkeypatch.setattr(bookings.timeutil, "utcnow", lambda: clock[0])

    def details(booking_id, viewer):
        response = client.get(f"/bookings/{booking_id}/details", headers=viewer["auth"])
        assert response.status_code == 200, response.text
        return response.json()

    shown = details(confirmed, passenger)
    assert shown["overbooking_report_driver_id"] == driver["id"]
    assert not shown["contact_unlocked"]
    assert not shown["driver_phone"]
    assert details(confirmed, driver)["overbooking_report_driver_id"] is None
    assert details(unconfirmed, passenger)["overbooking_report_driver_id"] is None
    clock[0] = cancelled_at + PROBLEM_REPORT_WINDOW
    assert details(confirmed, passenger)["overbooking_report_driver_id"] is None


@pytest.mark.parametrize(("resolution", "fault", "applies"), [
    ("none", "respondent", True), ("warning", "both", True), ("none", "unclear", False),
    ("none", "reporter", False), ("dismissed", "respondent", False), ("mutual_resolved", "both", False),
])
def test_only_a_moderated_finding_changes_rank(client, user_factory, clock, resolution, fault, applies):
    driver = user_factory("Водитель решения", role=UserRole.driver)
    passenger = user_factory("Пассажир решения")
    admin = user_factory("Админ решения", role=UserRole.admin)
    bid = booking_of(ride_of(driver, clock[0] + timedelta(days=9)), passenger)
    verdict(client, admin, file_overbooking(client, passenger, driver, bid), resolution, fault)
    assert (driver["id"] in ranked(clock[0])) is applies


def test_same_ride_has_one_window_and_upheld_appeal_does_not_restart_it(client, user_factory, clock):
    driver = user_factory("Водитель двух поездок", role=UserRole.driver)
    pax = user_factory("Первый пассажир")
    other = user_factory("Второй пассажир")
    admin = user_factory("Проверяющий даты", role=UserRole.admin)
    origin = clock[0]
    ride_id = ride_of(driver, origin + timedelta(days=9))
    first = file_overbooking(client, pax, driver, booking_of(ride_id, pax))
    verdict(client, admin, first)
    assert ranked(clock[0])[driver["id"]] == origin + timedelta(days=7)

    clock[0] += timedelta(days=6)
    response = client.post(f"/incidents/{first}/appeal", headers=driver["auth"], json={"text": "Проверьте ещё раз"})
    assert response.status_code == 200 and response.json()["status"] == "appealed"
    assert ranked(clock[0])[driver["id"]] == origin + timedelta(days=7)
    assert verdict(client, admin, first)["appeal_status"] == "upheld"
    verdict(client, admin, file_overbooking(client, other, driver, booking_of(ride_id, other)))
    assert ranked(clock[0])[driver["id"]] == origin + timedelta(days=7)
    assert driver["id"] not in ranked(origin + timedelta(days=7))
    second_ride = ride_of(driver, origin + timedelta(days=10))
    verdict(client, admin, file_overbooking(client, other, driver, booking_of(second_ride, other)))
    assert ranked(origin + timedelta(days=7))[driver["id"]] == origin + timedelta(days=13)


def test_reporter_deletion_preserves_rank_and_driver_can_overturn_it(client, user_factory, clock):
    driver = user_factory("Водитель после удаления", role=UserRole.driver)
    passenger = user_factory("Пассажир с удалением")
    admin = user_factory("Модератор удаления", role=UserRole.admin)
    ride_id = ride_of(driver, clock[0] + timedelta(days=9))
    booking_id = booking_of(ride_id, passenger, BookingStatus.done)
    inc_id = file_overbooking(client, passenger, driver, booking_id)
    verdict(client, admin, inc_id)
    expected = ranked(clock[0])[driver["id"]]

    with Session(engine) as session:
        delete_user_account(session, session.get(User, passenger["id"]))
    with Session(engine) as session:
        inc = session.get(Incident, inc_id)
        assert inc.reporter_id is None and inc.booking_id is None
        assert not inc.description and inc.overbooking_rank_ride_id == ride_id
    assert ranked(clock[0])[driver["id"]] == expected
    assert client.post(f"/incidents/{inc_id}/appeal", headers=driver["auth"], json={"text": "Обжалую"}).status_code == 200
    resolved = verdict(client, admin, inc_id, resolution="none", fault="none")
    assert resolved["appeal_status"] == "overturned"
    assert driver["id"] not in ranked(clock[0])


def test_public_order_preserves_boost_and_refreshes_warm_cache_after_appeal(client, user_factory, clock, monkeypatch):
    driver = user_factory("Водитель с понижением", role=UserRole.driver)
    other = user_factory("Водитель без понижения", role=UserRole.driver)
    passenger = user_factory("Пассажир выдачи")
    admin = user_factory("Модератор выдачи", role=UserRole.admin)
    now = clock[0]
    early = now + timedelta(days=9)
    late = early + timedelta(hours=1)
    paid_until = now + timedelta(days=8)
    paid = ride_of(driver, early, boosted=paid_until)
    paid_peer = ride_of(other, late, boosted=paid_until)
    free = ride_of(driver, early, boosted=now - timedelta(seconds=1))
    free_peer = ride_of(other, late)
    inc = file_overbooking(client, passenger, driver, booking_of(paid, passenger))
    cache = {}
    monkeypatch.setattr(rides, "cache_get_json", cache.get)
    monkeypatch.setattr(rides, "cache_set_json", lambda key, value, *_: cache.__setitem__(key, value))

    original = [paid, paid_peer, free, free_peer]
    assert listed(client) == original
    verdict(client, admin, inc)
    lowered = [paid_peer, paid, free_peer, free]
    assert listed(client) == lowered
    assert listed(client, "/rides/near") == lowered
    assert listed(client, q={"offset": 1}) == lowered[1:]
    assert listed(client, "/rides/near", {"limit": 1, "offset": 2}) == [free_peer]
    assert listed(client, "/driver/rides", headers=driver["auth"]) == [paid, free]
    assert len(cache) == 2
    with monkeypatch.context() as opts:
        opts.setattr(settings, "rideshare_overbooking_rank_enabled", False)
        assert listed(client) == original

    assert client.post(f"/incidents/{inc}/appeal", headers=driver["auth"], json={"text": "Не согласен"}).status_code == 200
    assert listed(client) == lowered
    verdict(client, admin, inc, resolution="dismissed", fault="none")
    assert listed(client) == original and listed(client, "/rides/near") == original


def test_disabled_ranking_does_not_retroactively_start_on_enable(client, user_factory, clock, monkeypatch):
    driver = user_factory("Водитель до флага", role=UserRole.driver)
    passenger = user_factory("Заявитель до флага")
    admin = user_factory("Разбор до флага", role=UserRole.admin)
    ride_id = ride_of(driver, clock[0] + timedelta(days=10))
    inc_id = file_overbooking(client, passenger, driver, booking_of(ride_id, passenger))
    with monkeypatch.context() as opts:
        opts.setattr(settings, "rideshare_overbooking_rank_enabled", False)
        verdict(client, admin, inc_id)
    assert driver["id"] not in ranked(clock[0])
