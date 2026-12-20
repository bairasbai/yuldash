"""Один запуск подбора при одновременной активации того же предзаказа."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Lock
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import instant_service as isv, pricing, taxi_worker
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, User, UserRole
from app.security import make_token
from app.timeutil import utcnow
from test_instant_scheduled import _schedule
from test_taxi_fixed_route_api_journey import _assert_disposable_db, _fence_network


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны блокировки строк PostgreSQL")
@pytest.mark.parametrize("pair", [("post", "worker"), ("post", "list"), ("list", "worker")])
def test_same_scheduled_order_starts_matching_once(request, monkeypatch, pair):
    _assert_disposable_db()
    _fence_network(monkeypatch)
    monkeypatch.setattr(isv, "_redis", lambda: None)
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(46.0, 34.0))
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    # Фиксируем рынок для оценки на время подачи и пересчёта при активации.
    monkeypatch.setattr(isv, "night_k_for", lambda *_: 1.0)
    monkeypatch.setattr(isv, "surge_k_for", lambda *_: 1.0)
    client = request.getfixturevalue("client")
    with Session(engine) as session:
        user = User(phone="scheduled-test-" + uuid4().hex, name="Тестовый пассажир",
                    role=UserRole.passenger, verified=True)
        session.add(user)
        session.commit()
        passenger_id = user.id
    pax = {"auth": {"Authorization": "Bearer " + make_token(passenger_id)}}
    quote = _schedule(client, pax, utcnow() + timedelta(hours=1))
    assert quote.status_code == 200, quote.text
    oid = quote.json()["id"]
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.scheduled_at = utcnow() - timedelta(seconds=1)
        session.commit()

    barrier, serial = Barrier(2, timeout=6), Lock()
    start, offer = isv.start_matching, isv.try_offer_next
    tried, winners = [], []

    def both_reach_start(session, order, *args, **kwargs):
        if order.id != oid:
            return start(session, order, *args, **kwargs)
        # Обе сессии уже увидели scheduled; проигравший доходит до UPDATE
        # после того, как победитель завершил первый поиск (без водителей).
        barrier.wait()
        with serial:
            if not tried:
                winners.append(kwargs.get("on_started") is not None)
            return start(session, order, *args, **kwargs)

    def observe_offer(session, order, *args, **kwargs):
        if order.id == oid:
            tried.append(oid)
        return offer(session, order, *args, **kwargs)

    monkeypatch.setattr(isv, "start_matching", both_reach_start)
    monkeypatch.setattr(isv, "try_offer_next", observe_offer)

    def activate(via):
        if via == "worker":
            with Session(engine) as session:
                claimed = oid in taxi_worker.activate_due_scheduled(session)
                assert len(winners) == 1, "Обе попытки должны выбрать одного победителя"
                return claimed == winners[0]
        if via == "post":
            r = client.post(f"/instant/scheduled/{oid}/activate", headers=pax["auth"])
            return r.status_code == 200 and r.json()["id"] == oid
        r = client.get("/instant/scheduled", headers=pax["auth"])
        return r.status_code == 200 and oid in [o["id"] for o in r.json()["activated"]]

    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(activate, via) for via in pair]
        assert all(call.result(timeout=15) for call in calls)

    with Session(engine) as session:
        (same,) = session.exec(select(InstantOrder).where(InstantOrder.passenger_id == passenger_id)).all()
        assert same.id == oid and same.status == S.expired
    assert tried == [oid]
