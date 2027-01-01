"""Контекст такси в SOS действителен в момент сохранения сигнала."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.livepos import livepos_get, livepos_set
from app.models import DriverProfile, InstantOrder, InstantOrderStatus, SosEvent, TrustedContact, UserRole
from app.routers import safety
from app.timeutil import utcnow

from test_instant import fake_redis as fake_redis

FAMILY_PHONE = "+12025550101"
ADMIN_PHONE = "+12025550102"
OTHER_TRAVELLER_PHONE = "+12025550103"
OTHER_TRAVELLER = "Другой пассажир SOS"
PICKUP = "Прежний адрес подачи SOS"
DESTINATION = "Прежний адрес назначения SOS"
OLD_POINT = (52.59123, 58.31789)
FIRST_MODEL, FIRST_PLATE = "Модель SOS Первая", "С101ОС102"
NEXT_MODEL, NEXT_PLATE = "Модель SOS Вторая", "С202ОС102"
ANDROID_LOCATION_NOTE = "Синтетические детали. Координаты: 54.10000, 58.20000 (https://yandex.ru/maps/?pt=58.2,54.1&z=17)"


@pytest.fixture
def notifications(monkeypatch):
    sms, telegram = [], []
    monkeypatch.setattr(settings, "sos_sms_to_admin", True)
    monkeypatch.setattr(settings, "admin_phones", ADMIN_PHONE)
    monkeypatch.setattr(safety, "_send_sos_sms", lambda phones, text: sms.append((list(phones), text)))
    monkeypatch.setattr(safety, "notify_admin_telegram", telegram.append)
    return sms, telegram


def _seed_order(passenger_id, driver_id, reporter_id, status, *, for_another=False, for_other=False):
    now = utcnow()
    with Session(engine) as db:
        order = InstantOrder(
            passenger_id=passenger_id, driver_id=driver_id, status=status, accepted_at=now,
            done_at=now if status == InstantOrderStatus.done else None,
            cancelled_at=now if status == InstantOrderStatus.cancelled else None,
            from_text=PICKUP, to_text=DESTINATION,
            for_name=OTHER_TRAVELLER if for_another else "",
            for_phone=OTHER_TRAVELLER_PHONE if for_another else "",
            for_other=for_other,
        )
        db.add_all([
            order,
            DriverProfile(user_id=driver_id, car_model=FIRST_MODEL, car_plate=FIRST_PLATE),
            TrustedContact(user_id=reporter_id, name="Контакт SOS", phone=FAMILY_PHONE),
        ])
        db.commit()
        db.refresh(order)
        return order.id


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
@pytest.mark.parametrize(("for_another", "for_other"), [(False, False), (True, False), (False, True)])
def test_sos_keeps_help_available_while_order_is_locked(client, user_factory, notifications, for_another, for_other):
    passenger = user_factory("Заказчик SOS под блокировкой")
    driver = user_factory("Водитель SOS под блокировкой", role=UserRole.driver)
    order_id = _seed_order(passenger["id"], driver["id"], passenger["id"], InstantOrderStatus.onboard,
                           for_another=for_another, for_other=for_other)
    guest_ride = for_another or for_other

    with ThreadPoolExecutor(max_workers=1) as requests, Session(engine) as changing_order:
        assert changing_order.get(InstantOrder, order_id, with_for_update=True) is not None
        pending = requests.submit(client.post, "/sos", headers=passenger["auth"], json={
            "category": "other", "order_id": order_id, "lat": 54.1, "lng": 58.2, "note": ANDROID_LOCATION_NOTE,
        })
        response = pending.result(timeout=10)
        assert response.status_code == 200
        assert response.json()["order_id"] is None
        assert "Синтетические детали." in response.json()["note"]
        assert ("54.1" in response.json()["note"]) is not guest_ride

    sms, telegram = notifications
    assert sorted(phones for phones, _ in sms) == [[FAMILY_PHONE], [ADMIN_PHONE]]
    assert len(telegram) == 1 and PICKUP not in telegram[0]
    assert all(("54.1" in text) is not guest_ride for text in [*(text for _, text in sms), *telegram])


@pytest.mark.parametrize(
    "status",
    [InstantOrderStatus.done, InstantOrderStatus.cancelled, InstantOrderStatus.searching],
    ids=["done", "cancelled", "searching"],
)
@pytest.mark.parametrize("reporter_role", ["passenger", "driver"])
def test_inactive_taxi_sos_keeps_signal_without_order_context(
    client, user_factory, fake_redis, notifications, status, reporter_role,
):
    passenger = user_factory("Заказчик SOS")
    driver = user_factory("Водитель SOS", role=UserRole.driver)
    reporter = passenger if reporter_role == "passenger" else driver
    order_id = _seed_order(passenger["id"], driver["id"], reporter["id"], status, for_another=True)
    livepos_set("order", order_id, *OLD_POINT)
    previous_point = livepos_get("order", order_id)
    assert previous_point is not None
    assert (previous_point["lat"], previous_point["lng"]) == OLD_POINT

    result = client.post("/sos", headers=reporter["auth"], json={
        "order_id": order_id, "category": "other", "lat": 54.1, "lng": 58.2, "note": ANDROID_LOCATION_NOTE,
    })

    assert result.status_code == 200, result.text
    payload = result.json()
    with Session(engine) as db:
        event = db.exec(select(SosEvent).where(SosEvent.user_id == reporter["id"])).one()
        assert payload["id"] == event.id
        assert event.order_id is None
        stored_note = event.note
    sms, telegram = notifications
    assert sorted(phones for phones, _ in sms) == [[FAMILY_PHONE], [ADMIN_PHONE]]
    assert len(telegram) == 1
    assert payload["order_id"] is None
    suppressed_context = (
        FIRST_MODEL, FIRST_PLATE, PICKUP, DESTINATION, OTHER_TRAVELLER, OTHER_TRAVELLER_PHONE,
        str(OLD_POINT[0]), str(OLD_POINT[1]),
    )
    texts = [stored_note, payload["note"], *(body for _, body in sms), *telegram]
    assert "Синтетические детали." in stored_note
    for text in texts:
        assert ("54.1" in text) == (reporter_role == "driver")
        for value in suppressed_context:
            assert value not in text, text


@pytest.mark.parametrize("change", ["assignment", "profile"])
def test_active_taxi_sos_uses_car_from_before_event_commit(
    client, user_factory, fake_redis, notifications, monkeypatch, change,
):
    passenger = user_factory("Пассажир SOS")
    driver = user_factory("Первый водитель SOS", role=UserRole.driver)
    next_driver = user_factory("Второй водитель SOS", role=UserRole.driver)
    order_id = _seed_order(passenger["id"], driver["id"], passenger["id"], InstantOrderStatus.accepted)
    commit = Session.commit
    changed = False

    def change_after_sos_commit(session):
        nonlocal changed
        saving_sos = any(isinstance(row, SosEvent) for row in session.new)
        commit(session)
        if not saving_sos:
            return
        assert notifications == ([], [])
        with Session(engine) as concurrent:
            if change == "assignment":
                order = concurrent.get(InstantOrder, order_id)
                order.driver_id = next_driver["id"]
                profile = DriverProfile(user_id=next_driver["id"])
            else:
                profile = concurrent.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
            profile.car_model = NEXT_MODEL
            profile.car_plate = NEXT_PLATE
            concurrent.add(profile)
            commit(concurrent)
        changed = True

    monkeypatch.setattr(Session, "commit", change_after_sos_commit)
    result = client.post("/sos", headers=passenger["auth"], json={"order_id": order_id, "category": "other"})

    assert result.status_code == 200, result.text
    assert changed
    assert result.json()["order_id"] == order_id
    sms, telegram = notifications
    assert sorted(phones for phones, _ in sms) == [[FAMILY_PHONE], [ADMIN_PHONE]]
    assert len(telegram) == 1
    family_text = next(body for phones, body in sms if phones == [FAMILY_PHONE])
    assert FIRST_MODEL in family_text and FIRST_PLATE in family_text
    for text in [*(body for _, body in sms), *telegram]:
        assert NEXT_MODEL not in text and NEXT_PLATE not in text, text
