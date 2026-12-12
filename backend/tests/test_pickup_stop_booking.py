"""Место посадки в брони: где садится пассажир (решение Александра 18.10.2026, PR1 серии).

Что было. На поездке с остановками (`Ride.waypoints`) бронь не знала, где садится пассажир. Водитель
узнавал это в чате (если узнавал), а правила «Подъезжаю»/«Не пришёл» не могли отличить пассажира у
пина в начале маршрута от пассажирки на остановке за 40 км.

Что стало (сервер):
* `Booking.pickup_stop`: "" — начало маршрута, «Ургаза» — остановка (написание как в поездке),
  NULL — неизвестно (правила PR184). Координат не храним.
* Бронь принимает только начало маршрута (любым написанием) или остановку из поездки; конец
  маршрута и незнакомое место — 400 с кодом, мест не тронули. Не прислали / пусто — NULL
  (невнимательный пассажир остановки не попадает в правила «начала»). Повтор с другим местом — 409.
* Водитель видит место в `/driver/bookings` и деталях (у живой и недавно завершённой брони), пуш —
  только «посадка по пути» без названия села (экран блокировки). Пассажир видит своё. Другие
  пассажиры, лента, карточка поездки, ссылка близким — ничего нового.
* Остановки при публикации — только названия (буквы, пробел, дефис, точка, скобки; ≤ 60; без цифр;
  ≤ 4), в публичной выдаче старых поездок недопустимые части не показываются.
"""
from __future__ import annotations

from datetime import timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlmodel import Session, select

import app.services as svc
from app.db import engine
from app.geo import lookup, normalize_place, snapshot_cached
from app.models import Booking, Notification, Ride, UserRole
from app.ride_stops import (canonical_stop, parse_stops, pickup_of, ride_has_stops_raw, stop_point,
                            stop_text_ok)
from app.stop_search import stop_searchable
from app.timeutil import local_date, utcnow

STOPS = "Ургаза | Бурибай"          # сёла Баймакского и Хайбуллинского районов по пути Сибай → Акъяр
SIBAY = (52.716, 58.664)


def _when(days: int = 400) -> str:
    """Выезд далеко: правила брони от времени не зависят. Чужие ленты рейсы этого файла не теснят —
    после каждого теста они полные (`_rides_full_after_test`)."""
    return (utcnow() + timedelta(days=days)).replace(microsecond=0).isoformat() + "+00:00"


_MY_RIDES: list[int] = []   # рейсы ЭТОГО теста (один процесс-воркер гоняет тесты по очереди)


@pytest.fixture(autouse=True)
def _rides_full_after_test():
    """Рейсы теста после него — без свободных мест: полный рейс не попадает ни в ленту, ни в «Ближайшие»,
    и тесты общей базы, которые листают ленту, их не видят (A-P3-4). Только свои — по id из `_publish`:
    при `-n 4` на общей базе другой воркер в этот момент может бронировать СВОЙ рейс «pickup-…»."""
    _MY_RIDES.clear()
    yield
    with Session(engine) as s:
        for rid in _MY_RIDES:
            r = s.get(Ride, rid)
            if r is not None and r.seats_left:
                r.seats_left = 0
                s.add(r)
        s.commit()
    _MY_RIDES.clear()


def _publish(client, drv, tag: str, *, waypoints: str = STOPS, frm: str = "Сибай", to: str = "Акъяр",
             seats: int = 3, depart: str | None = None, pin: bool = True):
    body = {"from_city": frm, "to_city": to, "depart_at": depart or _when(), "seats_total": seats,
            "price": 700, "comment": f"pickup-{tag}", "waypoints": waypoints,
            "pickup": "У автовокзала"}
    if pin:
        body |= {"pickup_lat": SIBAY[0], "pickup_lng": SIBAY[1]}
    r = client.post("/rides", headers=drv["auth"], json=body)
    assert r.status_code == 200, r.text
    _MY_RIDES.append(r.json()["id"])
    return r.json()


def _book(client, pax, ride_id: int, **extra):
    return client.post("/bookings", headers=pax["auth"], json={"ride_id": ride_id, "seats": 1, **extra})


def _seats(ride_id: int) -> int:
    with Session(engine) as s:
        return s.get(Ride, ride_id).seats_left


def _stored(bid: int):
    with Session(engine) as s:
        return s.get(Booking, bid).pickup_stop


@pytest.fixture
def pushes(monkeypatch) -> list:
    got: list = []
    monkeypatch.setattr(svc, "send_push", lambda session, uid, title, body, **k: got.append((uid, title, body)))
    return got


def test_numbered_stops_publish_search_book_and_reverse(client, user_factory):
    driver = user_factory("Нумерованные остановки", role=UserRole.driver)
    passenger = user_factory("Пассажир с остановки")
    stops = ["Мукасово 1-е (Баймакский р-н)", "1-е Туркменево (Баймакский р-н)"]
    # At 20:00 UTC the local calendar is already on the next day in Bashkortostan.
    depart = (utcnow() + timedelta(days=37)).replace(hour=20, minute=0, second=0, microsecond=0, tzinfo=timezone.utc)
    ride = _publish(client, driver, "numbered", waypoints=" | ".join(stops),
                    frm="Сибай", to="Кусеево", depart=depart.isoformat(), pin=False)

    detail = client.get(f"/rides/{ride['id']}").json()
    assert detail["waypoints"] == " | ".join(stops)
    changed = client.patch(f"/rides/{ride['id']}", headers=driver["auth"], json={"comment": "Синтетический рейс"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["waypoints"] == " | ".join(stops)

    for path in ("/rides", "/rides/near"):
        for from_stop, to_stop, should_find in ((stops[0], stops[1], True), (stops[1], stops[0], False)):
            answer = client.get(path, params={"from_city": from_stop, "to_city": to_stop,
                                              "date": local_date(depart).isoformat()})
            assert answer.status_code == 200, answer.text
            items = answer.json()
            found = [item for item in (items["items"] if isinstance(items, dict) else items)
                     if item["id"] == ride["id"]]
            assert bool(found) == should_find, answer.text
            if found:
                assert found[0]["matched_stop"] == stops[0]
                assert found[0]["matched_dropoff_stop"] == stops[1]

    book = _book(client, passenger, ride["id"], pickup_stop=stops[0], dropoff_stop=stops[1])
    assert book.status_code == 200, book.text
    assert (book.json()["pickup_stop"], book.json()["dropoff_stop"]) == tuple(stops)
    watch = client.post("/route-watch", headers=passenger["auth"],
                        json={"from_city": stops[0], "to_city": stops[1]})
    assert watch.status_code == 200, watch.text

    template = client.get(f"/rides/{ride['id']}/return-template", headers=driver["auth"])
    assert template.status_code == 200, template.text
    draft = template.json()
    assert (draft["from_city"], draft["to_city"]) == ("Кусеево", "Сибай")
    assert draft["waypoints"] == " | ".join(reversed(stops))
    reverse = _publish(client, driver, "numbered-reverse", waypoints=draft["waypoints"],
                       frm=draft["from_city"], to=draft["to_city"], depart=(depart + timedelta(days=1)).isoformat(),
                       pin=False)
    assert reverse["waypoints"] == draft["waypoints"]


@pytest.fixture
def pilot_order(monkeypatch):
    # Positions are synthetic. The same position represents a spur and its attachment.
    from app.config import settings

    origin = "Сибай"
    stop = "Мукасово 1-е (Баймакский р-н)"
    spur = "Мукасово 2-е (Баймакский р-н)"
    farther_spur = "2-е Туркменево (Баймакский р-н)"
    destination = "Кусеево (Баймакский р-н)"
    monkeypatch.setattr(settings, "rideshare_pilot_stop_order", {
        origin: 0, stop: 1, spur: 1, "Ахмерово (Баймакский р-н)": 2,
        "1-е Туркменево (Баймакский р-н)": 3, farther_spur: 3,
        "Большебасаево (Баймакский р-н)": 4, "Исянбетово (Баймакский р-н)": 4,
        destination: 5,
    })
    return origin, stop, spur, farther_spur, destination


@pytest.mark.parametrize(("before", "after"), [
    ("Мукасово 2-е (Баймакский р-н)", "Ахмерово (Баймакский р-н)"),
    ("2-е Туркменево (Баймакский р-н)", "Исянбетово (Баймакский р-н)"),
    ("1-е Туркменево (Баймакский р-н)", "Большебасаево (Баймакский р-н)"),
])
def test_pilot_order_checks_publication_in_both_directions(client, user_factory, pilot_order, before, after):
    origin, _, _, _, destination = pilot_order
    driver = user_factory("Водитель полигона", role=UserRole.driver)
    depart = (utcnow() + timedelta(days=36)).replace(hour=8, tzinfo=timezone.utc)

    for reverse in (False, True):
        start, end = (destination, origin) if reverse else (origin, destination)
        waypoints = [after, before] if reverse else [before, after]
        request = {
            "from_city": start, "to_city": end, "depart_at": depart.isoformat(),
            "seats_total": 2, "price": 0, "waypoints": " | ".join(reversed(waypoints)),
        }
        rejected = client.post("/rides", headers=driver["auth"], json=request)
        if rejected.status_code == 200:
            _MY_RIDES.append(rejected.json()["id"])
        assert rejected.status_code == 400, rejected.text
        assert rejected.json()["detail"]["code"] == "pilot_route_backtracking"

        accepted = _publish(client, driver, f"pilot-{reverse}", waypoints=" | ".join(waypoints),
                            frm=start, to=end, depart=depart.isoformat(), pin=False)
        template = client.get(f"/rides/{accepted['id']}/return-template", headers=driver["auth"])
        assert template.status_code == 200, template.text
        assert template.json()["waypoints"] == " | ".join(reversed(waypoints))

        pickup, dropoff = waypoints
        query = {"from_city": pickup, "to_city": dropoff, "date": local_date(depart).isoformat()}
        found = client.get("/rides", params=query)
        assert found.status_code == 200, found.text
        items = found.json()
        visible = next(item for item in (items["items"] if isinstance(items, dict) else items)
                       if item["id"] == accepted["id"])
        assert (visible["matched_stop"], visible["matched_dropoff_stop"]) == (pickup, dropoff)
        passenger = user_factory("Пассажир ответвления")
        reversed_section = _book(client, passenger, accepted["id"], pickup_stop=dropoff, dropoff_stop=pickup)
        assert reversed_section.status_code == 400, reversed_section.text
        reversed_results = client.get("/rides", params={**query, "from_city": dropoff, "to_city": pickup})
        assert reversed_results.status_code == 200, reversed_results.text
        reverse_items = reversed_results.json()
        assert accepted["id"] not in {
            item["id"] for item in (reverse_items["items"] if isinstance(reverse_items, dict) else reverse_items)
        }
        booking = _book(client, passenger, accepted["id"], pickup_stop=pickup, dropoff_stop=dropoff)
        assert booking.status_code == 200, booking.text
        assert (booking.json()["pickup_stop"], booking.json()["dropoff_stop"]) == (pickup, dropoff)


@pytest.mark.parametrize("reverse", [False, True])
def test_versioned_pilot_publication_rejects_backtracking_then_accepts_corrected_order(
    client, user_factory, monkeypatch, pilot_order, reverse,
):
    from app.config import settings

    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    origin, _, branch, farther_branch, destination = pilot_order
    start, end = (destination, origin) if reverse else (origin, destination)
    waypoints = [farther_branch, branch] if reverse else [branch, farther_branch]
    driver = user_factory("Водитель первого коридора", role=UserRole.driver)
    path = "/rides/commands/v1"
    body = {"from_city": start, "to_city": end, "depart_at": _when(), "seats_total": 2, "price": 0}
    headers = {**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}
    for _ in range(2):
        rejected = client.post(path, headers=headers, json={**body, "waypoints": " | ".join(reversed(waypoints))})
        if rejected.status_code == 200:
            _MY_RIDES.append(rejected.json()["id"])
        assert rejected.status_code == 400, rejected.text
        assert rejected.json()["detail"]["code"] == "pilot_route_backtracking"
    with Session(engine) as session:
        assert session.exec(select(Ride.id).where(Ride.driver_id == driver["id"])).first() is None

    headers["Idempotency-Key"] = "cmd1_" + uuid4().hex
    corrected = {**body, "waypoints": " | ".join(waypoints)}
    accepted = client.post(path, headers=headers, json=corrected)
    assert accepted.status_code == 200, accepted.text
    ride_id = accepted.json()["id"]
    _MY_RIDES.append(ride_id)
    replay = client.post(path, headers=headers, json=corrected)
    assert replay.status_code == 200 and replay.json()["id"] == ride_id, replay.text
    with Session(engine) as session:
        assert session.exec(select(Ride.id).where(Ride.driver_id == driver["id"])).all() == [ride_id]


@pytest.mark.parametrize(("invalid_stop", "code"), [
    ("Ахмерово (Бакалинский р-н)", "pilot_route_stop_unknown"),
    ("Ахмерово", "pilot_route_stop_unknown"),
    ("Мукасово 1-е", "pilot_route_backtracking"),
])
def test_pilot_order_does_not_guess_namesakes_or_accept_duplicates(
    client, user_factory, pilot_order, invalid_stop, code,
):
    origin, stop, _, _, destination = pilot_order
    driver = user_factory("Проверка остановки", role=UserRole.driver)
    result = client.post("/rides", headers=driver["auth"], json={
        "from_city": origin, "to_city": destination, "depart_at": _when(), "seats_total": 2,
        "price": 0, "waypoints": f"{stop} | {invalid_stop}",
    })
    if result.status_code == 200:
        _MY_RIDES.append(result.json()["id"])
    assert result.status_code == 400, result.text
    assert result.json()["detail"]["code"] == code


@pytest.mark.parametrize("enable", [False, True])
def test_pilot_order_leaves_off_and_other_corridors_unchanged(client, user_factory, monkeypatch, pilot_order, enable):
    from app.config import settings

    origin, stop, spur, farther_spur, destination = pilot_order
    if not enable:
        monkeypatch.setattr(settings, "rideshare_pilot_stop_order", {})
    driver = user_factory("Водитель обычного рейса", role=UserRole.driver)
    waypoints = f"{farther_spur} | {spur} | {stop}"
    ride = _publish(client, driver, "without-pilot-check", waypoints=waypoints,
                    frm=origin, to="Баймак" if enable else destination, pin=False)
    assert ride["waypoints"] == waypoints


def test_strict_pilot_checks_both_directions_and_rejects_other_endpoints(client, user_factory, monkeypatch, pilot_order):
    from app.config import settings

    origin, stop, spur, farther_spur, destination = pilot_order
    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    driver = user_factory("Водитель строгого пилота", role=UserRole.driver)
    _publish(client, driver, "strict-forward", frm=origin, to=destination,
             waypoints=" | ".join((stop, spur, farther_spur)), pin=False)
    _publish(client, driver, "strict-reverse", frm=destination, to=origin,
             waypoints=" | ".join((farther_spur, spur, stop)), pin=False)

    for end in ("Баймак", "Ахмерово", "Ахмерово (Бакалинский р-н)"):
        refused = client.post("/rides", headers=driver["auth"], json={
            "from_city": origin, "to_city": end, "depart_at": _when(), "seats_total": 1, "price": 0,
        })
        if refused.status_code == 200:
            _MY_RIDES.append(refused.json()["id"])
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"]["code"] == "pilot_route_unavailable"

    monkeypatch.setattr(settings, "rideshare_pilot_stop_order", {})
    refused = client.post("/rides", headers=driver["auth"], json={
        "from_city": origin, "to_city": destination, "depart_at": _when(), "seats_total": 1, "price": 0,
    })
    if refused.status_code == 200:
        _MY_RIDES.append(refused.json()["id"])
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "pilot_route_unavailable"


def test_strict_pilot_preserves_booked_place_and_rejects_new_booking_through_old_api(
    client, user_factory, monkeypatch, pilot_order,
):
    from app.config import settings

    origin, _, _, _, _ = pilot_order
    driver = user_factory("Водитель прежнего рейса", role=UserRole.driver)
    passenger = user_factory("Пассажир прежнего рейса")
    newcomer = user_factory("Новый пассажир")
    ride = _publish(client, driver, "strict-legacy", frm=origin, to="Баймак", waypoints="", pin=False)
    booking = _book(client, passenger, ride["id"])
    assert booking.status_code == 200 and booking.json()["status"] == "pending", booking.text

    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    balance = _seats(ride["id"])
    refused = client.post("/api/v1/bookings", headers=newcomer["auth"],
                          json={"ride_id": ride["id"], "seats": 1})
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "pilot_route_unavailable"
    replay = _book(client, passenger, ride["id"])
    assert replay.status_code == 200 and replay.json()["id"] == booking.json()["id"], replay.text
    assert _seats(ride["id"]) == balance

    confirm = client.post(f"/bookings/{booking.json()['id']}/confirm", headers=driver["auth"])
    assert confirm.status_code == 403, confirm.text
    assert confirm.json()["detail"]["code"] == "pilot_route_unavailable"
    assert _seats(ride["id"]) == balance

    cancelled = client.post(f"/bookings/{booking.json()['id']}/cancel", headers=passenger["auth"])
    assert cancelled.status_code == 200, cancelled.text


def test_strict_pilot_filters_public_pages_before_limit_and_preserves_participant_access(
    client, user_factory, monkeypatch, pilot_order,
):
    from app.config import settings

    origin, stop, _, _, destination = pilot_order
    depart = (utcnow() + timedelta(days=63)).replace(hour=8, tzinfo=timezone.utc)
    driver = user_factory("Водитель двух маршрутов", role=UserRole.driver)
    passenger = user_factory("Пассажир другого маршрута")
    previous = _publish(client, driver, "other-corridor", frm=origin, to="Баймак",
                        waypoints="", depart=depart.isoformat(), pin=False)
    allowed = _publish(client, driver, "pilot-corridor", frm=origin, to=destination,
                       waypoints=stop, depart=(depart + timedelta(hours=1)).isoformat(), pin=False)
    booked = _book(client, passenger, previous["id"])
    assert booked.status_code == 200, booked.text
    confirmation = f"/bookings/{booked.json()['id']}/confirm"
    confirmed = client.post(confirmation, headers=driver["auth"])
    assert confirmed.status_code == 200, confirmed.text

    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    replay = client.post(confirmation, headers=driver["auth"])
    assert replay.status_code == 200 and replay.json()["status"] == "confirmed", replay.text
    params = {"date": local_date(depart).isoformat(), "limit": 1}
    found = client.get("/rides", params=params)
    assert found.status_code == 200, found.text
    assert [item["id"] for item in found.json()] == [allowed["id"]]
    nearby = client.get("/rides/near", params=params)
    assert nearby.status_code == 200, nearby.text
    assert nearby.json()["count"] == 1
    assert [item["id"] for item in nearby.json()["items"]] == [allowed["id"]]
    for path in (f"/rides/{previous['id']}", f"/r/{previous['id']}/preview", f"/r/{previous['id']}"):
        assert client.get(path).status_code == 404
    assert client.get(f"/rides/{previous['id']}", headers=passenger["auth"]).status_code == 200
    assert client.get(f"/rides/{previous['id']}", headers=driver["auth"]).status_code == 200
    assert client.get(f"/r/{allowed['id']}/preview").status_code == 200

    from app.routers import discovery

    legacy_hint = {"from_city": origin, "to_city": "Баймак", "count": 1}
    cache = {"popular_routes:v3": [legacy_hint], "feed:v3": {"top_route": legacy_hint}}
    monkeypatch.setattr(discovery, "cache_get_json", cache.get)
    popular = client.get("/popular-routes")
    assert popular.status_code == 200, popular.text
    assert any(item["from_city"] == origin and item["to_city"] == destination for item in popular.json())
    assert legacy_hint not in popular.json()
    stats = client.get("/feed")
    assert stats.status_code == 200 and stats.json()["top_route"] != legacy_hint, stats.text
    presets = client.get("/settlements/popular-routes")
    assert presets.status_code == 200 and presets.json()["routes"] == [], presets.text


def test_strict_pilot_disables_legacy_offer_actions_outside_the_corridor(
    client, user_factory, monkeypatch, pilot_order,
):
    from app.config import settings

    origin, _, _, _, _ = pilot_order
    driver = user_factory("Водитель старого отклика", role=UserRole.driver)
    passenger = user_factory("Пассажир старой заявки")
    route = {"from_city": origin, "to_city": "Баймак"}
    advertised = client.post("/requests", headers=passenger["auth"], json=route)
    assert advertised.status_code == 200, advertised.text
    request_id = advertised.json()["id"]
    offer = client.post(f"/requests/{request_id}/respond", headers=driver["auth"], json={"price": 300})
    assert offer.status_code == 200, offer.text
    offer_id = offer.json()["id"]
    path = f"/requests/{request_id}/responses"
    shown = client.get(path, headers=passenger["auth"]).json()[0]
    assert shown["can_accept"] and shown["can_counter"] and shown["offer_version"]

    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    answer = client.get(path, headers=passenger["auth"])
    assert answer.status_code == 200, answer.text
    stored = answer.json()[0]
    assert stored["id"] == offer_id and stored["offer_version"] is None
    assert not stored["can_accept"] and not stored["can_counter"]
    assert client.get("/match/rides", params={"request_id": request_id}, headers=passenger["auth"]).json() == []
    refused = [
        client.post(f"/responses/{offer_id}/counter", headers=passenger["auth"], json={"price": 200}),
        client.post(f"/responses/{offer_id}/accept", headers=passenger["auth"],
                    json={"offer_version": shown["offer_version"]}),
        client.post("/requests", headers=passenger["auth"], json={**route, "comment": "Новая заявка"}),
    ]
    for result in refused:
        assert result.status_code == 403, result.text
        assert result.json()["detail"]["code"] == "pilot_route_unavailable"
    exact = client.post("/requests", headers=passenger["auth"], json=route)
    assert exact.status_code == 200 and exact.json()["id"] == request_id, exact.text


def test_strict_pilot_records_a_final_refusal_for_a_keyed_booking(
    client, user_factory, monkeypatch, pilot_order,
):
    from app.config import settings
    from test_command_trip_transitions import _post

    origin, _, _, _, _ = pilot_order
    driver = user_factory("Водитель рейса вне пилота", role=UserRole.driver)
    passenger = user_factory("Пассажир с повтором")
    ride = _publish(client, driver, "pilot-final-refusal", frm=origin, to="Баймак", waypoints="", pin=False)
    path = "/bookings/commands/v1"
    body = {"ride_id": ride["id"], "seats": 1}
    key = "cmd1_" + uuid4().hex

    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    refused = _post(client, passenger, path, key, body)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "pilot_route_unavailable"

    monkeypatch.setattr(settings, "rideshare_pilot_only", False)
    same = _post(client, passenger, path, key, body)
    assert same.status_code == 403 and same.json() == refused.json(), same.text
    fresh = _post(client, passenger, path, "cmd1_" + uuid4().hex, body)
    assert fresh.status_code == 200, fresh.text


def test_numbered_catalog_names_require_an_unambiguous_full_match():
    first = SimpleNamespace(name_ru="Мукасово 1-е", name_ba=None, district="Баймакский р-н")
    other = SimpleNamespace(name_ru="Мукасово 1-е", name_ba=None, district="Другой район")
    entry = {"namesakes": {"мукасово 1-е": [first, other]}}
    for validator in (stop_text_ok, stop_searchable):
        assert validator("Мукасово 1-е (Баймакский р-н)", entry)
        assert not validator("Мукасово 1-е", entry)
        assert not validator("Мукасово 1-е (Неизвестный район)", entry)
        assert not validator("Мукасово 1-е (Баймакский р-н) 42", entry)
    duplicate = {"namesakes": {"мукасово 1-е": [first, first]}}
    assert not stop_text_ok("Мукасово 1-е (Баймакский р-н)", duplicate)


# ── Что записывается в бронь ──

@pytest.mark.parametrize("sent,stored", [
    ("Ургаза", "Ургаза"),
    ("Урғаҙа", "Ургаза"),          # башкирское написание той же остановки — запись как в поездке
    ("  ургаза ", "Ургаза"),        # регистр и пробелы
    ("Сибай", ""),                  # начало маршрута — только его названием
    ("с. Сибай", ""),               # приставка «с.» снимается
    ("", None),                     # пусто — неизвестно (P2-5), а не «начало»
    (None, None),                   # старое приложение поле не шлёт
])
def test_what_the_booking_stores(client, user_factory, sent, stored):
    drv = user_factory("PS Driver", role=UserRole.driver)
    pax = user_factory("PS Pax")
    ride = _publish(client, drv, f"store-{sent}-{stored}-{pax['id']}")
    extra = {} if sent is None else {"pickup_stop": sent}
    r = _book(client, pax, ride["id"], **extra)
    assert r.status_code == 200, r.text
    assert r.json()["pickup_stop"] == stored
    assert _stored(r.json()["id"]) == stored


def test_bashkir_spelling_of_the_start_is_the_start(client, user_factory):
    """«Баймаҡ» на поездке «Баймак → …» — начало маршрута, а не 400 (P3)."""
    drv = user_factory("PS BA Driver", role=UserRole.driver)
    pax = user_factory("PS BA Pax")
    ride = _publish(client, drv, "ba-start", frm="Баймак", to="Акъяр", waypoints="Ургаза")
    r = _book(client, pax, ride["id"], pickup_stop="Баймаҡ")
    assert r.status_code == 200 and r.json()["pickup_stop"] == "", r.text


@pytest.mark.parametrize("sent,code", [
    ("Акъяр", "pickup_stop_is_end"),
    ("Аҡъяр", "pickup_stop_is_end"),
    ("Темясово", "pickup_stop_unknown"),
    ("мой дом у школы", "pickup_stop_unknown"),
])
def test_end_or_unknown_place_is_refused_before_seats(client, user_factory, sent, code):
    drv = user_factory("PS Refuse Driver", role=UserRole.driver)
    pax = user_factory("PS Refuse Pax")
    ride = _publish(client, drv, f"refuse-{code}-{pax['id']}")
    before = _seats(ride["id"])
    r = _book(client, pax, ride["id"], pickup_stop=sent)
    assert r.status_code == 400, r.text
    d = r.json()["detail"]
    assert d["code"] == code and d["ru"] and d["ba"] and d["ru"] != d["ba"]
    assert _seats(ride["id"]) == before, "мест не тронули"
    with Session(engine) as s:
        assert s.exec(select(Booking).where(Booking.ride_id == ride["id"])).first() is None


def test_too_long_place_is_refused(client, user_factory):
    drv = user_factory("PS Long Driver", role=UserRole.driver)
    pax = user_factory("PS Long Pax")
    ride = _publish(client, drv, "long")
    assert _book(client, pax, ride["id"], pickup_stop="а" * 61).status_code == 422


def test_ride_without_stops_always_stores_the_start(client, user_factory):
    drv = user_factory("PS NoStops Driver", role=UserRole.driver)
    pax = user_factory("PS NoStops Pax")
    ride = _publish(client, drv, "nostops", waypoints="")
    r = _book(client, pax, ride["id"], pickup_stop="Ургаза")
    assert r.status_code == 400, r.text
    assert _seats(ride["id"]) == ride["seats_left"], "чужая посадка не списывает место"


def test_raw_stops_without_valid_ones_store_unknown(client, user_factory):
    """Старая поездка с «ул. Ленина 5» в остановках: показать нечего, но правила остановок не
    выключаются — бронь NULL (P2-В), даже если пассажир назвал начало маршрута."""
    drv = user_factory("PS Raw Driver", role=UserRole.driver)
    pax = user_factory("PS Raw Pax")
    ride = _publish(client, drv, "raw", waypoints="")
    with Session(engine) as s:
        r = s.get(Ride, ride["id"])
        r.waypoints = "ул. Ленина 5 | 89170000000"
        s.add(r)
        s.commit()
        assert ride_has_stops_raw(r) is True and parse_stops(r) == []
    r = _book(client, pax, ride["id"], pickup_stop="Сибай")
    assert r.status_code == 200 and r.json()["pickup_stop"] is None, r.text


def test_repeat_with_another_place_is_409_same_place_is_idempotent(client, user_factory):
    drv = user_factory("PS Repeat Driver", role=UserRole.driver)
    pax = user_factory("PS Repeat Pax")
    ride = _publish(client, drv, "repeat")
    first = _book(client, pax, ride["id"], pickup_stop="Ургаза")
    assert first.status_code == 200
    again = _book(client, pax, ride["id"], pickup_stop="Ургаза")
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    silent = _book(client, pax, ride["id"])          # повтор без места — та же бронь
    assert silent.status_code == 200 and silent.json()["id"] == first.json()["id"]
    other = _book(client, pax, ride["id"], pickup_stop="Бурибай")
    assert other.status_code == 409 and other.json()["detail"]["code"] == "pickup_stop_conflict", other.text
    assert _stored(first.json()["id"]) == "Ургаза"


def test_old_unknown_booking_does_not_silently_accept_a_new_pickup(client, user_factory):
    drv = user_factory("PS OldNull Driver", role=UserRole.driver)
    pax = user_factory("PS OldNull Pax")
    ride = _publish(client, drv, "oldnull")
    first = _book(client, pax, ride["id"])
    assert first.json()["pickup_stop"] is None
    again = _book(client, pax, ride["id"], pickup_stop="Ургаза")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "pickup_stop_conflict"
    assert _stored(first.json()["id"]) is None


# ── Кто что видит ──

@pytest.mark.parametrize("waypoints,has_stops", [("Ургаза | Бурибай", True), ("", False)])
def test_my_booking_distinguishes_unknown_pickup_from_a_ride_without_stops(client, user_factory, waypoints, has_stops):
    drv = user_factory("PS Mine Driver", role=UserRole.driver)
    pax = user_factory("PS Mine Pax")
    other = user_factory("PS Mine Other")
    ride = _publish(client, drv, "mine-place", waypoints=waypoints)
    bid = _book(client, pax, ride["id"]).json()["id"]
    rows = client.get("/bookings/mine", headers=pax["auth"]).json()
    row = next(x for x in rows if x["id"] == bid)
    assert row["ride_has_stops"] is has_stops
    assert row["pickup_stop"] == (None if has_stops else "")
    assert not any(x["id"] == bid for x in client.get("/bookings/mine", headers=other["auth"]).json())


def test_driver_push_says_on_the_way_without_the_village(client, user_factory, pushes):
    drv = user_factory("PS Push Driver", role=UserRole.driver)
    pax = user_factory("PS Push Pax")
    ride = _publish(client, drv, "push")
    pushes.clear()
    bid = _book(client, pax, ride["id"], pickup_stop="Ургаза").json()["id"]
    mine = [(t, b) for uid, t, b in pushes if uid == drv["id"]]
    assert mine and "посадка по пути" in mine[0][1], mine
    assert all("Ургаза" not in t and "Ургаза" not in b for t, b in mine), "название села — не на экран блокировки"
    with Session(engine) as s:
        n = s.exec(select(Notification).where(Notification.ref_id == bid,
                                              Notification.user_id == drv["id"])).first()
        assert "посадка по пути" in n.body_ru and "юл ыңғайында ултыра" in n.body_ba
        assert "Ургаза" not in n.body_ru + n.body_ba + n.title_ru + n.title_ba


def test_start_and_unknown_bookings_push_without_the_mark(client, user_factory, pushes):
    drv = user_factory("PS Push2 Driver", role=UserRole.driver)
    ride = _publish(client, drv, "push2")
    for place in ("Сибай", None):
        pax = user_factory("PS Push2 Pax")
        pushes.clear()
        _book(client, pax, ride["id"], **({} if place is None else {"pickup_stop": place}))
        assert all("посадка по пути" not in b for uid, _t, b in pushes if uid == drv["id"])


def _row(client, drv, bid):
    return next(x for x in client.get("/driver/bookings", headers=drv["auth"]).json() if x["booking_id"] == bid)


def test_driver_sees_the_place_while_the_booking_lives(client, user_factory):
    drv = user_factory("PS Row Driver", role=UserRole.driver)
    pax_stop, pax_start, pax_null = (user_factory(f"PS Row {i}") for i in range(3))
    ride = _publish(client, drv, "rows")
    b_stop = _book(client, pax_stop, ride["id"], pickup_stop="Ургаза").json()["id"]
    b_start = _book(client, pax_start, ride["id"], pickup_stop="Сибай").json()["id"]
    b_null = _book(client, pax_null, ride["id"]).json()["id"]
    assert _row(client, drv, b_stop)["pickup_stop"] == "Ургаза"
    assert _row(client, drv, b_start)["pickup_stop"] == ""
    row_null = _row(client, drv, b_null)
    assert row_null["pickup_stop"] is None and row_null["ride_has_stops"] is True
    # Отменённая бронь села пассажирки водителю больше не показывает (как контакты взрослого).
    assert client.post(f"/bookings/{b_stop}/cancel", headers=pax_stop["auth"]).status_code == 200
    assert _row(client, drv, b_stop)["pickup_stop"] is None


def test_ride_without_stops_row(client, user_factory):
    drv = user_factory("PS Row2 Driver", role=UserRole.driver)
    pax = user_factory("PS Row2 Pax")
    ride = _publish(client, drv, "rows2", waypoints="")
    bid = _book(client, pax, ride["id"]).json()["id"]
    row = _row(client, drv, bid)
    assert row["pickup_stop"] == "" and row["ride_has_stops"] is False


def test_details_stop_booking_meets_at_the_stop_not_the_pin(client, user_factory):
    drv = user_factory("PS Det Driver", role=UserRole.driver)
    pax = user_factory("PS Det Pax")
    ride = _publish(client, drv, "details")
    bid = _book(client, pax, ride["id"], pickup_stop="Ургаза").json()["id"]
    pending = client.get(f"/bookings/{bid}/details", headers=pax["auth"]).json()
    assert pending["pickup_stop"] == "Ургаза" and pending["pickup"] == "" and pending["pickup_lat"] is None
    assert client.post(f"/bookings/{bid}/confirm", headers=drv["auth"]).status_code == 200
    for who in (pax, drv):
        d = client.get(f"/bookings/{bid}/details", headers=who["auth"]).json()
        assert d["pickup_stop"] == "Ургаза" and d["ride_has_stops"] is True
        assert d["pickup"] == "Ургаза", "место встречи брони на остановке — сама остановка"
        assert d["pickup_lat"] is None and d["pickup_lng"] is None, "пин начала маршрута ей не отдаём"


def test_details_start_booking_keeps_the_pin(client, user_factory):
    drv = user_factory("PS Det2 Driver", role=UserRole.driver)
    pax = user_factory("PS Det2 Pax")
    ride = _publish(client, drv, "details2")
    bid = _book(client, pax, ride["id"], pickup_stop="Сибай").json()["id"]
    assert client.post(f"/bookings/{bid}/confirm", headers=drv["auth"]).status_code == 200
    d = client.get(f"/bookings/{bid}/details", headers=pax["auth"]).json()
    assert d["pickup_stop"] == "" and d["pickup"] == "У автовокзала"
    assert (d["pickup_lat"], d["pickup_lng"]) == SIBAY


def test_passenger_sees_own_place_in_my_bookings_and_export(client, user_factory):
    drv = user_factory("PS Mine Driver", role=UserRole.driver)
    pax = user_factory("PS Mine Pax")
    ride = _publish(client, drv, "mine")
    bid = _book(client, pax, ride["id"], pickup_stop="Бурибай").json()["id"]
    mine = next(x for x in client.get("/bookings/mine", headers=pax["auth"]).json() if x["id"] == bid)
    assert mine["pickup_stop"] == "Бурибай"
    text = client.get("/me/export", headers=pax["auth"]).text
    assert "посадка: Бурибай" in text
    assert "ултырыу: Бурибай" in client.get("/me/export", params={"lang": "ba"}, headers=pax["auth"]).text


def test_cancel_answer_does_not_carry_the_place(client, user_factory):
    drv = user_factory("PS Out Driver", role=UserRole.driver)
    pax = user_factory("PS Out Pax")
    ride = _publish(client, drv, "out")
    bid = _book(client, pax, ride["id"], pickup_stop="Ургаза").json()["id"]
    r = client.post(f"/bookings/{bid}/cancel", headers=drv["auth"])
    assert r.status_code == 200 and r.json()["pickup_stop"] is None
    assert _stored(bid) == "Ургаза", "в базе место осталось — пассажир видит его в своей истории"
    # Детали отменённой брони: водителю место больше не показываем, пассажиру — своё (A-P3-2).
    assert client.get(f"/bookings/{bid}/details", headers=drv["auth"]).json()["pickup_stop"] is None
    assert client.get(f"/bookings/{bid}/details", headers=pax["auth"]).json()["pickup_stop"] == "Ургаза"


def test_driver_loses_the_place_after_the_contacts_window(client, user_factory):
    """Завершённая бронь: место посадки водителю видно, пока открыты контакты (окно после поездки),
    дальше — нет, как телефон самого пассажира (A-P3-2)."""
    from app.config import settings
    from app.models import BookingStatus
    drv = user_factory("PS Old Driver", role=UserRole.driver)
    pax = user_factory("PS Old Pax")
    ride = _publish(client, drv, "olddone")
    bid = _book(client, pax, ride["id"], pickup_stop="Ургаза").json()["id"]
    assert client.post(f"/bookings/{bid}/confirm", headers=drv["auth"]).status_code == 200

    def done_hours_ago(hours: float):
        with Session(engine) as s:
            b = s.get(Booking, bid)
            r = s.get(Ride, ride["id"])
            b.status = BookingStatus.done
            r.depart_at = utcnow() - timedelta(hours=hours)
            s.add(b)
            s.add(r)
            s.commit()

    done_hours_ago(1)
    assert _row(client, drv, bid)["pickup_stop"] == "Ургаза", "недавно завершённая — ещё видно"
    assert client.get(f"/bookings/{bid}/details", headers=drv["auth"]).json()["pickup_stop"] == "Ургаза"
    done_hours_ago(settings.chat_after_trip_hours + 1)
    assert _row(client, drv, bid)["pickup_stop"] is None
    assert client.get(f"/bookings/{bid}/details", headers=drv["auth"]).json()["pickup_stop"] is None
    assert client.get(f"/bookings/{bid}/details", headers=pax["auth"]).json()["pickup_stop"] == "Ургаза"


def test_others_and_public_outputs_learn_nothing(client, user_factory):
    """Другой пассажир, лента, карточка поездки, превью `/r/{id}` — ни слова о месте чужой посадки."""
    drv = user_factory("PS Pub Driver", role=UserRole.driver)
    pax, other = user_factory("PS Pub Pax"), user_factory("PS Pub Other")
    ride = _publish(client, drv, "public", waypoints="Ургаза | Бурибай", seats=3)
    _book(client, pax, ride["id"], pickup_stop="Бурибай")
    other_bid = _book(client, other, ride["id"], pickup_stop="Сибай").json()["id"]
    card = client.get(f"/rides/{ride['id']}", headers=other["auth"]).json()
    assert "pickup_stop" not in card
    preview = client.get(f"/r/{ride['id']}/preview").json()
    assert "pickup_stop" not in preview
    other_details = client.get(f"/bookings/{other_bid}/details", headers=other["auth"]).json()
    assert other_details["pickup_stop"] == "", "в своей брони — только своё место"
    other_mine = client.get("/bookings/mine", headers=other["auth"]).json()
    assert all(x.get("pickup_stop") in ("", None) for x in other_mine)


# ── Публикация и чистка остановок ──

@pytest.mark.parametrize("waypoints,code", [
    ("Ургаза | ул. Ленина 5", "stop_invalid"),
    ("Мукасово 1-е (Чужой район)", "stop_invalid"),
    ("Мукасово 1-е 12", "stop_invalid"),
    ("Вымышленное 1-е", "stop_invalid"),
    ("Ургаза | 89171234567", "stop_invalid"),
    ("Ургаза | ⑧⑨①⑦①②③④⑤⑥⑦", "stop_invalid"),           # телефон обведёнными цифрами (S-P3-1)
    ("Тубинский, поворот на Юлук", "stop_invalid"),     # запятая — не разделитель
    ("Ургаза | Бурибай | Акмурун | Ишмурзино | Юлбарсово", "stops_too_many"),
    ("а" * 61, "stop_invalid"),
])
def test_publish_refuses_bad_stops(client, user_factory, waypoints, code):
    drv = user_factory("PS Pub Bad Driver", role=UserRole.driver)
    r = client.post("/rides", headers=drv["auth"], json={
        "from_city": "Сибай", "to_city": "Акъяр", "depart_at": _when(), "seats_total": 2, "price": 500,
        "waypoints": waypoints})
    assert r.status_code == 400, r.text
    d = r.json()["detail"]
    assert d["code"] == code and d["ru"] and d["ba"] and d["ru"] != d["ba"]


def test_publish_takes_real_village_names_and_normalizes(client, user_factory):
    """Без «запретных слов»: «Улу-Теляк», «Кваркено», «Домашкино», «д. Акмурун», «(Баймакский р-н)»."""
    drv = user_factory("PS Pub Ok Driver", role=UserRole.driver)
    ride = _publish(client, drv, "pubok", waypoints="  Улу-Теляк | | Кваркено |Домашкино| д. Акмурун ")
    assert ride["waypoints"] == "Улу-Теляк | Кваркено | Домашкино | д. Акмурун"
    ride2 = _publish(client, drv, "pubok2", waypoints="Абзаково (Баймакский р-н) | Һаҡмар")
    assert ride2["waypoints"] == "Абзаково (Баймакский р-н) | Һаҡмар"


def test_old_ride_bad_stops_are_hidden_in_public_outputs(client, user_factory):
    """«Ближайшие» — только этот день и этот маршрут: тест не зависит от чужих поездок общей базы
    (свой день; остальные рейсы файла после тестов полные)."""
    drv = user_factory("PS Clean Driver", role=UserRole.driver)
    # Час выезда фиксирован (06:00 UTC = 11:00 по Уфе), а день в запросе — местный, как его считает
    # фильтр `/rides/near`: иначе с 19:00 до 24:00 UTC рейс уезжал в «завтра» и тест краснел ночью.
    at = (utcnow() + timedelta(days=433)).replace(hour=6, minute=0, second=0, microsecond=0)
    depart = at.isoformat() + "+00:00"
    ride = _publish(client, drv, "clean", waypoints="Ургаза", frm="Сибай", to="Акъяр", depart=depart)
    with Session(engine) as s:
        r = s.get(Ride, ride["id"])
        r.waypoints = "Ургаза | ул. Ленина 5 | +7 917 000-00-00 | Сибай"
        s.add(r)
        s.commit()
    card = client.get(f"/rides/{ride['id']}").json()
    assert card["waypoints"] == "Ургаза", card["waypoints"]
    near = client.get("/rides/near", params={"from_city": "Сибай", "to_city": "Акъяр", "date": local_date(at).isoformat()}).json()
    mine = [x for x in near["items"] if x["id"] == ride["id"]]
    assert mine and mine[0]["waypoints"] == "Ургаза", near


# ── Справочник и правила, без сервера ──

def test_normalize_place_strips_prefixes():
    assert normalize_place("д. Акмурун") == "Акмурун"
    assert normalize_place("с.Ургаза") == "Ургаза"
    assert normalize_place("пос. Бурибай") == "Бурибай"
    assert normalize_place("деревня Ургаза") == "Ургаза"
    assert normalize_place("Сибай") == "Сибай"
    assert normalize_place("Домашкино") == "Домашкино"


def test_stop_text_rule():
    for ok in ("Ургаза", "Улу-Теляк", "Һаҡмар", "д. Акмурун", "Абзаково (Баймакский р-н)", "Kvarkeno"):
        assert stop_text_ok(ok), ok
    for bad in ("ул. Ленина 5", "8917", "Ургаза, Сибай", "", " ", ".", "а" * 61, "дом_5"):
        assert not stop_text_ok(bad), bad


@pytest.mark.parametrize("text", [
    "⑧⑨①⑦①②③④⑤⑥⑦",            # обведённые цифры — для `\d` не цифры
    "Акъяр ⁸⁹¹⁷¹²³⁴⁵⁶⁷",           # надстрочные
    "Ленина Ⅻ",                     # римская цифра
    "Ургаза ٥",                     # арабско-индийская цифра
])
def test_stop_text_rejects_unicode_digit_lookalikes(text):
    """Телефон или номер дома, набранный «цифрами Юникода», — не название села (S-P3-1)."""
    assert stop_text_ok(text) is False


def _ride_obj(**kw) -> Ride:
    base = {"driver_id": 1, "from_city": "Сибай", "to_city": "Акъяр", "depart_at": utcnow(),
            "from_lat": 52.716, "from_lng": 58.664, "to_lat": 51.872, "to_lng": 58.236, "waypoints": STOPS}
    return Ride(**{**base, **kw})


def test_stops_equal_to_the_ends_are_not_stops(client):
    entry = snapshot_cached()
    r = _ride_obj(from_city="Уфа", to_city="Баймак", waypoints="Өфө | Баймаҡ | д. Уфа")
    assert ride_has_stops_raw(r, entry) is False and parse_stops(r, entry) == []
    r2 = _ride_obj(waypoints="Сибай | Ургаза | ургаза")
    assert parse_stops(r2, entry) == ["Ургаза"], "без начала маршрута и без повтора"


def test_namesakes_resolve_by_the_route_corridor(client):
    """Абзаково — три тёзки (Баймакский, Белорецкий, Учалинский р-н). Баймак → Сибай: в коридоре одна
    — она и есть. Сибай → Белорецк: в коридоре две — «неизвестна». С районом — ровно та."""
    entry = snapshot_cached()
    assert len(lookup(entry, "Абзаково")) >= 3
    near_baymak = _ride_obj(from_city="Баймак", to_city="Сибай", from_lat=52.591, from_lng=58.317,
                            to_lat=52.716, to_lng=58.664, waypoints="Абзаково")
    p = stop_point(near_baymak, "Абзаково", entry)
    assert p is not None and abs(p.lat - 52.804) < 0.01 and p.kind == "village"
    two = _ride_obj(from_city="Сибай", to_city="Белорецк", to_lat=53.968, to_lng=58.410, waypoints="Абзаково")
    assert stop_point(two, "Абзаково", entry) is None
    explicit = stop_point(two, "Абзаково (Белорецкий р-н)", entry)
    assert explicit is not None and abs(explicit.lat - 53.83) < 0.01


def test_far_from_the_corridor_or_no_route_coords_is_unknown(client):
    entry = snapshot_cached()
    far = _ride_obj(waypoints="Ургаза", from_city="Уфа", to_city="Стерлитамак", from_lat=54.735,
                    from_lng=55.958, to_lat=53.630, to_lng=55.950)
    assert stop_point(far, "Ургаза", entry) is None, "Ургаза за 150 км от этой дороги — не наша"
    nocoords = _ride_obj(from_lat=None, from_lng=None, to_lat=None, to_lng=None)
    assert stop_point(nocoords, "Ургаза", entry) is None, "без координат концов тёзок не отличить"


def test_canonical_stop_and_pickup_kinds(client):
    entry = snapshot_cached()
    r = _ride_obj()
    assert canonical_stop(r, "Урғаҙа", entry) == "Ургаза"
    assert canonical_stop(r, "Темясово", entry) is None
    assert pickup_of(r, Booking(pickup_stop=None), entry).kind == "unknown"
    assert pickup_of(r, Booking(pickup_stop=""), entry).kind == "start"
    stop = pickup_of(r, Booking(pickup_stop="Ургаза"), entry)
    assert stop.kind == "stop" and stop.point is not None and 30 < stop.km < 50
    assert pickup_of(_ride_obj(waypoints=""), Booking(pickup_stop="Ургаза"), entry).kind == "start"
    unknown = pickup_of(_ride_obj(waypoints="Поворот на Юлук | Бурибай"), Booking(pickup_stop="Поворот на Юлук"), entry)
    assert unknown.kind == "stop" and unknown.point is None and unknown.est_km is not None


# ── Миграция ──

def test_migration_adds_an_empty_column_and_back(tmp_path):
    """Старая база: колонка появляется пустой у всех броней (старым местом не выдумываем); повтор —
    без изменений; откат убирает колонку."""
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect, text

    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "bz_booking_pickup_stop_20261018.py"
    spec = importlib.util.spec_from_file_location("bz_pickup_stop_mig", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    assert mig.down_revision == "by_booking_arriving_at_20261018"
    eng = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE booking (id INTEGER PRIMARY KEY, ride_id INTEGER, status VARCHAR)"))
        c.execute(text("INSERT INTO booking VALUES (1, 1, 'confirmed'), (2, 1, 'done')"))
        with Operations.context(MigrationContext.configure(c)):
            mig.upgrade()
            mig.upgrade()   # идемпотентно
        assert c.execute(text("SELECT COUNT(*) FROM booking WHERE pickup_stop IS NOT NULL")).scalar_one() == 0
        c.execute(text("INSERT INTO booking (id, ride_id, status) VALUES (3, 1, 'pending')"))   # старый код
    with eng.begin() as c:
        with Operations.context(MigrationContext.configure(c)):
            mig.downgrade()
        assert "pickup_stop" not in {x["name"] for x in inspect(c).get_columns("booking")}
