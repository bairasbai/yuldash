"""Заказ такси показывается ТОЛЬКО его участникам (аудит 2026-08-07).

Что было не так. Витрина заказа (`instant_service.order_payload`) решала, что показать,
по РОЛИ смотрящего: «водитель» — если он назначен или ему сейчас предложен заказ, иначе
«пассажир». Проверки «а ты вообще имеешь отношение к этому заказу?» не было нигде, а
17 ручек такси отдают эту витрину. Посторонний человек получал пассажирскую витрину чужого
заказа: **точную точку подачи и телефон водителя**.

Два входа, найденные аудитом:

* `POST /instant/orders/{id}/decline` — «отклонить оффер». Ручка идемпотентна: чужому она
  ничего не меняет, просто возвращает заказ. И вместе с ним — витрину.
* `POST /instant/orders/{id}/arrived` — «я на месте». Гео-проверка стояла ДО проверки прав:
  ответ 409 «ты ещё не на месте» против 200 отвечал на вопрос «водитель в 500 м от точки
  подачи?» для ЛЮБОГО заказа. Это гео-оракул: перебором координат чужая точка подачи
  находится без всякой витрины.

Почему это дорого именно здесь. Точка подачи — это адрес, откуда человек уезжает: как
правило, его дом. Телефон водителя мы намеренно открываем только после принятия заказа.
Приложение «между своими» в Баймаке, где все друг друга знают, — цена утечки выше, чем
в большом городе, а не ниже.

Починка — в корне, а не в двух ручках: витрина сама отказывает постороннему, и гео-проверка
«Я на месте» перенесена ПОСЛЕ проверки прав.
"""
import pytest
from sqlmodel import Session

from app.db import engine
from app.instant_service import dump_waypoints, order_payload
from app.models import DriverProfile, InstantOrder, InstantOrderStatus as S, User, UserRole


ORIG = (52.5900, 58.3100)      # Баймак
DEST = (52.7200, 58.6600)      # Сибай
STOP = {"lat": 52.61973, "lng": 58.46728, "text": "Контрольная остановка", "done": False}


@pytest.fixture
def accepted_order(user_factory):
    """Живой принятый заказ: телефон водителя и точная точка подачи уже раскрыты — пассажиру."""
    pax = user_factory("Пассажир")
    drv = user_factory("Водитель", role=UserRole.driver)
    # Свой диапазон +7902…: «+7999000» + id совпадал с номерами, вписанными в другие тесты (+79990000114
    # и т. п.), — в общей базе прогона id водителя доходил до такого номера и падал на UNIQUE user.phone.
    phone = f"+7902{drv['id']:07d}"
    with Session(engine) as s:
        s.get(User, drv["id"]).phone = phone
        order = InstantOrder(
            passenger_id=pax["id"], driver_id=drv["id"], status=S.accepted,
            from_lat=ORIG[0], from_lng=ORIG[1], to_lat=DEST[0], to_lng=DEST[1],
            from_text="Баймак, Ленина 12", to_text="Сибай",
            waypoints_json=dump_waypoints([STOP]),
            price_estimate=300, distance_km=42.0, eta_min=40,
        )
        s.add(order)
        s.commit()
        s.refresh(order)
        return {"id": order.id, "pax": pax, "drv": drv, "phone": phone}


def test_stranger_cannot_read_order_through_decline(client, user_factory, accepted_order):
    """Главная дыра: посторонний «отклоняет» чужой оффер и получает витрину заказа."""
    stranger = user_factory("Посторонний", role=UserRole.driver)
    r = client.post(f"/instant/orders/{accepted_order['id']}/decline", headers=stranger["auth"])

    assert r.status_code == 403, f"чужой заказ отдался постороннему: {r.text}"
    body = r.text
    assert accepted_order["phone"] not in body, "утёк телефон водителя"
    assert "Ленина 12" not in body, "утёк адрес подачи"


def test_stranger_cannot_probe_pickup_point_through_arrived(client, user_factory, accepted_order):
    """Гео-оракул: разный ответ на «я на месте» выдаёт, где точка подачи чужого заказа."""
    stranger = user_factory("Посторонний2", role=UserRole.driver)

    near = client.post(f"/instant/orders/{accepted_order['id']}/arrived",
                       headers=stranger["auth"], json={"lat": ORIG[0], "lng": ORIG[1]})
    far = client.post(f"/instant/orders/{accepted_order['id']}/arrived",
                      headers=stranger["auth"], json={"lat": DEST[0], "lng": DEST[1]})

    assert near.status_code == 403, f"чужой смог отметиться на месте: {near.text}"
    assert far.status_code == 403
    assert near.status_code == far.status_code, (
        "ответ зависит от координат → перебором находится чужая точка подачи"
    )


def test_stranger_cannot_read_order_through_get(client, user_factory, accepted_order):
    """Прямое чтение чужого заказа по номеру — та же дыра, самый очевидный вход."""
    stranger = user_factory("Посторонний3")
    r = client.get(f"/instant/orders/{accepted_order['id']}", headers=stranger["auth"])
    assert r.status_code in (403, 404), f"чужой заказ читается напрямую: {r.text}"


# --- обратная сторона: свои по-прежнему всё видят -------------------------------------------

def test_passenger_still_sees_own_order(client, accepted_order):
    """Починка не должна отобрать у пассажира его собственный заказ."""
    r = client.get(f"/instant/orders/{accepted_order['id']}", headers=accepted_order["pax"]["auth"])
    assert r.status_code == 200, r.text
    assert r.json()["driver_phone"] == accepted_order["phone"], "пассажир обязан видеть телефон водителя"
    assert r.json()["stops"] == [STOP]


def test_assigned_driver_still_sees_own_order(client, accepted_order):
    """И у назначенного водителя тоже."""
    r = client.get(f"/instant/orders/{accepted_order['id']}", headers=accepted_order["drv"]["auth"])
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "driver"
    assert r.json()["stops"] == [STOP]


def test_offered_driver_sees_the_offer(client, user_factory):
    """Водитель, которому заказ ПРЕДЛОЖЕН, ещё не назначен — но видеть оффер обязан,
    иначе такси не работает вообще."""
    pax = user_factory("Пассажир2")
    drv = user_factory("Кандидат", role=UserRole.driver)
    with Session(engine) as s:
        # Как при настоящем подборе, предложение получает водитель с профилем на линии.
        s.add(DriverProfile(user_id=drv["id"], online=True, car_classes_available="economy"))
        order = InstantOrder(
            passenger_id=pax["id"], status=S.offered, current_offer_driver_id=drv["id"],
            from_lat=ORIG[0], from_lng=ORIG[1], to_lat=DEST[0], to_lng=DEST[1],
            from_text="Баймак", to_text="Сибай",
            waypoints_json=dump_waypoints([STOP]),
            price_estimate=300, distance_km=42.0, eta_min=40,
        )
        s.add(order)
        s.commit()
        s.refresh(order)
        oid = order.id

    r = client.get(f"/instant/orders/{oid}", headers=drv["auth"])
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "driver"
    # Приватность до accept сохраняется: точка подачи округлена.
    assert r.json()["from_lat"] == round(ORIG[0], 2)
    assert r.json()["stops"] == []

    # А отказаться от предложенного — по-прежнему можно.
    released = client.post(f"/instant/orders/{oid}/decline", headers=drv["auth"])
    assert released.status_code == 200
    assert released.json() == {
        "id": oid, "role": "driver", "status": "cancelled", "driver_released": True,
        "from_text": "", "to_text": "",
    }
    assert client.get(f"/instant/orders/{oid}", headers=drv["auth"]).status_code == 403
    assert client.post(f"/instant/orders/{oid}/decline", headers=drv["auth"]).status_code == 403
    assert client.get(f"/instant/orders/{oid}", headers=pax["auth"]).json()["status"] == "expired"


def test_released_driver_receipt_omits_the_new_assignment_details(client, user_factory, accepted_order):
    """Авторизованный ответ на переход не открывает детали заказа бывшему участнику."""
    previous = user_factory("Предыдущий водитель", role=UserRole.driver)
    assert client.get(f"/instant/orders/{accepted_order['id']}", headers=previous["auth"]).status_code == 403
    with Session(engine) as session:
        order = session.get(InstantOrder, accepted_order["id"])
        order.from_lat = 52.59176
        order.to_lng = 58.66983
        order.to_text = "Улица Мира, 14"
        order.comment = "Контрольная подсказка подачи"
        order.entrance = "3"
        order.pending_to_lat = 52.54138
        order.pending_to_text = "Контрольное новое назначение"
        payload = order_payload(session, order, session.get(User, previous["id"]), actor_authorized=True)

    assert payload["id"] == accepted_order["id"]
    assert payload["status"] == S.accepted.value
    assert payload["role"] == "driver"
    assert payload["stops"] == []
    assert payload["driver_id"] is None
    assert payload["driver_phone"] == payload["passenger_phone"] == payload["passenger_name"] == ""
    assert payload["passenger_id"] is None
    assert payload["from_text"] == payload["comment"] == payload["entrance"] == ""
    assert payload["to_text"] == ""
    assert (payload["from_lat"], payload["to_lng"]) == (52.59, 58.67)
    assert payload["pending_destination"] is None


def test_admin_also_goes_through_admin_handles(client, user_factory, accepted_order):
    """Админ пассажирскую ручку НЕ открывает — и до аудита не открывал (`_order_for_view`).
    Разбор споров и «Пульс такси» у него свои эндпоинты; расширять пассажирскую витрину
    ради админа значит ослаблять её для всех."""
    admin = user_factory("Админ", role=UserRole.admin)
    r = client.get(f"/instant/orders/{accepted_order['id']}", headers=admin["auth"])
    assert r.status_code == 403
