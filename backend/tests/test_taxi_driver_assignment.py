"""Водитель восстанавливает текущее назначение такси без номера заказа."""
import pytest
from sqlmodel import Session, select

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, UserRole
from test_auth_session_logout import _bearer, _close, _issue


ASSIGNMENT_URL = "/instant/driver/assignment"


def _expect_assignment(client, auth, order_id):
    response = client.get(ASSIGNMENT_URL, headers=auth)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"order_id": order_id}


@pytest.mark.parametrize("status", [S.accepted, S.arriving, S.onboard])
def test_driver_recovers_assignment_after_login_replacement(client, user_factory, status):
    passenger = user_factory("Пассажир")
    driver = user_factory("Водитель вне линии", role=UserRole.driver, taxi_approved=False)
    route = {
        "from_lat": 54.73512, "from_lng": 55.95834, "from_text": "Тестовая подача, Уфа",
        "to_lat": 54.76891, "to_lng": 56.03127, "to_text": "Тестовое назначение, Уфа",
    }
    with Session(engine) as session:
        order = InstantOrder(passenger_id=passenger["id"], driver_id=driver["id"], status=status, **route)
        session.add(order)
        session.flush()
        order_id = order.id
        session.commit()
    assert type(order_id) is int and order_id > 0

    old = _issue(driver["id"])
    old_auth = _bearer(old["access_token"])
    _expect_assignment(client, old_auth, order_id)
    assert _close(client, old).status_code == 200
    fresh = _issue(driver["id"])
    assert fresh["session_id"] != old["session_id"]
    assert client.get(ASSIGNMENT_URL, headers=old_auth).status_code == 401
    assert client.get(ASSIGNMENT_URL).status_code == 401
    driver_auth = _bearer(fresh["access_token"])
    _expect_assignment(client, driver_auth, order_id)

    old_passenger = _issue(passenger["id"])
    assert _close(client, old_passenger).status_code == 200
    fresh_passenger = _issue(passenger["id"])
    assert fresh_passenger["session_id"] != old_passenger["session_id"]
    passenger_auth = _bearer(fresh_passenger["access_token"])
    recovery = client.get("/instant/orders/mine?limit=1&active_first=true", headers=passenger_auth)
    assert recovery.status_code == 200
    assert [ride["id"] for ride in recovery.json()] == [order_id]

    detail = f"/instant/orders/{order_id}"
    for auth, role in ((driver_auth, "driver"), (passenger_auth, "passenger")):
        expected = {"id": order_id, "status": status.value, "role": role, **route}
        for _ in range(2):
            response = client.get(detail, headers=auth)
            assert response.status_code == 200
            ride = response.json()
            assert {field: ride[field] for field in expected} == expected

    with Session(engine) as session:
        ids = session.exec(select(InstantOrder.id).where(InstantOrder.passenger_id == passenger["id"])).all()
        assert ids == [order_id]


def test_assignment_excludes_offers_passenger_trips_and_inactive_orders(client, user_factory):
    driver = user_factory("Водитель", role=UserRole.driver, taxi_approved=False)
    other = user_factory("Другой водитель", role=UserRole.driver)
    passenger = user_factory("Пассажир")
    with Session(engine) as session:
        session.add(InstantOrder(passenger_id=driver["id"], driver_id=other["id"], status=S.onboard))
        session.add(InstantOrder(passenger_id=passenger["id"], current_offer_driver_id=driver["id"],
                                 status=S.offered))
        for status in (S.scheduled, S.created, S.searching, S.done, S.cancelled, S.expired):
            session.add(InstantOrder(passenger_id=passenger["id"], driver_id=driver["id"], status=status))
        session.commit()

    _expect_assignment(client, driver["auth"], None)
    _expect_assignment(client, passenger["auth"], None)
    offer = client.get("/instant/driver/offer", headers=driver["auth"])
    assert offer.status_code == 200
    assert offer.json() == {"offer": None, "blocked": "not_approved"}


def test_assignment_is_stable_and_follows_current_driver(client, user_factory):
    passenger = user_factory("Пассажир")
    driver = user_factory("Первый водитель", role=UserRole.driver)
    replacement = user_factory("Новый водитель", role=UserRole.driver)
    with Session(engine) as session:
        older = InstantOrder(passenger_id=passenger["id"], driver_id=driver["id"], status=S.accepted)
        session.add(older)
        session.flush()
        older_id = older.id
        latest = InstantOrder(passenger_id=passenger["id"], driver_id=driver["id"], status=S.onboard)
        session.add(latest)
        session.flush()
        latest_id = latest.id
        session.commit()

    _expect_assignment(client, driver["auth"], latest_id)
    _expect_assignment(client, driver["auth"], latest_id)
    _expect_assignment(client, replacement["auth"], None)

    with Session(engine) as session:
        session.get(InstantOrder, latest_id).status = S.done
        row = session.get(InstantOrder, older_id)
        row.driver_id = replacement["id"]
        row.reassigns = 1
        session.commit()

    _expect_assignment(client, driver["auth"], None)
    _expect_assignment(client, replacement["auth"], older_id)
