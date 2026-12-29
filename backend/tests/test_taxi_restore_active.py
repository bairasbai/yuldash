"""Восстановление такси не должно зависеть от числа предзаказов в истории."""
from datetime import timedelta

import pytest
from sqlmodel import Session

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S
from app.timeutil import utcnow


@pytest.mark.parametrize("status", [S.onboard, S.accepted, S.offered, S.expired])
def test_recovery_finds_own_ride_behind_newer_schedules(client, user_factory, status):
    passenger = user_factory("Пассажир")
    other = user_factory("Другой")
    now = utcnow()
    points = {"from_lat": 54.73953, "from_lng": 55.96081, "to_lat": 54.78261, "to_lng": 56.01372}
    with Session(engine) as session:
        def insert(state, *, owner=passenger, **fields):
            row = InstantOrder(passenger_id=owner["id"], status=state, **fields)
            session.add(row)
            session.flush()
            return row.id

        active = insert(status, wait_until=now + timedelta(minutes=20) if status == S.expired else None,
                        from_text="Подача", to_text="Назначение", price_estimate=218, **points)
        insert(S.expired, wait_until=now - timedelta(minutes=1))
        schedules = [insert(S.scheduled, scheduled_at=now + timedelta(hours=i)) for i in range(1, 7)]
        insert(S.onboard, owner=other)
        session.commit()

    def mine(query):
        response = client.get("/instant/orders/mine?" + query, headers=passenger["auth"])
        assert response.status_code == 200
        return response.json()

    assert [o["id"] for o in mine("limit=5")] == schedules[::-1][:5]
    recovered = mine("limit=5&active_first=true")
    assert [o["id"] for o in recovered] == [active, *schedules[::-1][:4]]
    ride = recovered[0]
    assert ride["status"] == status.value
    assert (ride["from_text"], ride["to_text"], ride["price_estimate"]) == ("Подача", "Назначение", 218)
    assert {field: ride[field] for field in points} == points
    (retried,) = mine("limit=1&active_first=true")
    expected = {"id": active, "status": status.value, **points}
    assert {field: retried[field] for field in expected} == expected
