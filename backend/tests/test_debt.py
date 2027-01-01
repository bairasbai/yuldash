"""Тесты «Долг по комиссии за такси» (Модель А «на доверии», Фаза 3).

Покрываем плотно (деньги + доверие — критично):
- долг начисляется на завершённый instant-заказ (8% с цены, целые копейки, идемпотентно);
- блок такси при ПРОСРОЧКЕ (presence/offer/accept → 403), и при превышении порога;
- ПОПУТКА (плановые Ride) НЕ блокируется при долге — важнейший тест доверия;
- цикл оплаты: «Я оплатил» → pending → админ confirm → разблок; reject → снова unpaid → блок;
- анти-IDOR (чужой долг не виден/не трогается; админ-эндпоинты только админу);
- границы (нулевая комиссия долг не создаёт; ничего не должен → пусто).
"""
from datetime import datetime, timedelta

import fakeredis
import pytest
from sqlmodel import Session, select

from app import debt as debt_mod
from app import instant_service as isv
from app.db import engine
from app.config import settings
from app.models import CommissionDebt, DebtStatus, InstantOrder, InstantOrderStatus as S, UserRole
from app.timeutil import utcnow

ORIG = (52.591, 58.317)
DEST = (52.716, 58.664)


@pytest.fixture
def fake_redis():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    isv._redis_override = r
    yield r
    isv._redis_override = None


@pytest.fixture(autouse=True)
def _sbp_reqs(monkeypatch):
    """Реквизиты СБП Александра — из конфига (в тестах подставляем, НЕ хардкод в коде)."""
    monkeypatch.setattr(settings, "owner_sbp_phone", "+79990001122")
    monkeypatch.setattr(settings, "owner_sbp_name", "Александр А.")
    yield


# ------------------------------ helpers ------------------------------
def _driver_online(client, user_factory, name="DbtDrv"):
    d = user_factory(name, role=UserRole.driver)
    assert client.post("/driver/online", headers=d["auth"], json={"online": True}).status_code == 200
    return d


def _heartbeat(client, d, coord=ORIG):
    return client.post("/instant/presence", headers=d["auth"], json={"lat": coord[0], "lng": coord[1]})


def _order_body(frm=ORIG, to=DEST, **extra):
    return {"from_lat": frm[0], "from_lng": frm[1], "to_lat": to[0], "to_lng": to[1],
            "from_text": "Баймак", "to_text": "Сибай", **extra}


def _order_to_onboard(client, user_factory, dname, pname):
    d = _driver_online(client, user_factory, dname)
    assert _heartbeat(client, d).status_code == 200
    pax = user_factory(pname)
    created = client.post("/instant/orders", headers=pax["auth"], json=_order_body())
    assert created.status_code == 200, created.text
    order = created.json()
    assert order["status"] == "offered", order
    oid = order["id"]
    for action, target in (("accept", S.accepted), ("arrived", S.arriving), ("onboard", S.onboard)):
        response = client.post(f"/instant/orders/{oid}/{action}", headers=d["auth"])
        assert response.status_code == 200, response.text
        assert response.json()["status"] == target.value
    return d, pax, oid


def _finish_order(client, driver, oid):
    response = client.post(f"/instant/orders/{oid}/done", headers=driver["auth"])
    assert response.status_code == 200, response.text
    done = response.json()
    assert done["status"] == S.done.value
    return done


def _order_to_done(client, user_factory, fake_redis, dname="DoneDrv", pname="DonePax"):
    d, pax, oid = _order_to_onboard(client, user_factory, dname, pname)
    return d, pax, _finish_order(client, d, oid)


def _set_order_price(oid, amount_rub):
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert order is not None
        order.price_estimate = order.price_final = amount_rub
        session.add(order)
        session.commit()


def _make_overdue(driver_id: int):
    """Сдвинуть срок всех неоплаченных долгов водителя в прошлое (эмуляция просрочки)."""
    with Session(engine) as s:
        rows = s.exec(select(CommissionDebt).where(
            CommissionDebt.driver_id == driver_id, CommissionDebt.status == DebtStatus.unpaid)).all()
        for d in rows:
            d.due_at = utcnow() - timedelta(days=1)
            s.add(d)
        s.commit()


def _debt_row(driver_id: int) -> CommissionDebt:
    with Session(engine) as s:
        return s.exec(select(CommissionDebt).where(
            CommissionDebt.driver_id == driver_id).order_by(CommissionDebt.id.desc())).first()


# ============================ Дашборд таксиста (кабинет) ============================
def test_driver_dashboard_today(client, user_factory, fake_redis):
    """/instant/workday отдаёт заработок и заказы ЗА СЕГОДНЯ + текущую ступень комиссии.
    Новичок (первый done-заказ) — 3% (1-я ступень), впереди ещё 29 поездок до 8%."""
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "DashDrv", "DashPax")
    wd = client.get("/instant/workday", headers=d["auth"])
    assert wd.status_code == 200
    body = wd.json()
    # Заработок и счётчик за сегодня.
    assert body["orders_today"] == 1
    assert body["earnings_today"] == int(done["price_final"])
    # Ступень комиссии — по ПОЕЗДКАМ: одна за спиной → 3%, до 8% осталось 29.
    assert body["fee_percent"] == settings.fee_tier1_percent
    assert body["tenure_days"] == 0
    assert body["trips_done"] == 1
    assert body["fee_tiers"] == [settings.fee_tier1_percent, settings.fee_tier2_percent, settings.service_fee_percent]
    assert body["fee_tier_trips"] == [settings.fee_tier1_trips, settings.fee_tier2_trips]
    assert body["fee_next_percent"] == settings.fee_tier2_percent
    assert body["fee_trips_to_next"] == settings.fee_tier1_trips - 1


def test_driver_dashboard_empty_day(client, user_factory, fake_redis):
    """Без завершённых заказов сегодня — нули, но ступень комиссии валидна (стартовая 3%)."""
    d = _driver_online(client, user_factory, "EmptyDashDrv")
    body = client.get("/instant/workday", headers=d["auth"]).json()
    assert body["orders_today"] == 0
    assert body["earnings_today"] == 0
    assert body["fee_percent"] == settings.fee_tier1_percent
    assert body["tenure_days"] == 0


# ============================ Машины рядом (карта такси, анонимно) ============================
def test_nearby_drivers_anonymous(client, user_factory, fake_redis):
    """/instant/nearby-drivers отдаёт РЕАЛЬНЫЕ позиции машин на линии + ≈ETA, но БЕЗ личности
    (ни id, ни телефона, ни имени) — приватность водителя."""
    d = _driver_online(client, user_factory, "NearDrv")
    assert _heartbeat(client, d, ORIG).status_code == 200          # машина в точке ORIG
    pax = user_factory("NearPax")
    resp = client.get("/instant/nearby-drivers", headers=pax["auth"],
                      params={"lat": ORIG[0], "lng": ORIG[1]})
    assert resp.status_code == 200
    drivers = resp.json()["drivers"]
    assert len(drivers) >= 1
    d0 = drivers[0]
    # Точка + ETA + класс кузова. Класс добавлен, чтобы метка на карте выглядела как та машина,
    # которая приедет (эконом жёлтый, бизнес серебристый). Это «какая машина», а не «кто за
    # рулём»: личность по нему не восстановить. Список ключей проверяем строго — новое поле
    # в анонимной выдаче должно проходить через этот тест осознанно, а не проскакивать молча.
    assert set(d0.keys()) <= {"lat", "lng", "eta_min", "category"}, d0
    assert {"lat", "lng", "eta_min"} <= set(d0.keys()), d0
    assert d0["eta_min"] >= 1
    # приватность: никакой личности не утекает
    for leak in ("driver_id", "id", "phone", "name", "user_id"):
        assert leak not in d0


def test_nearby_drivers_empty_without_online(client, user_factory, fake_redis):
    """Никто не на линии → пустой список (не падаем, карта просто без машинок)."""
    pax = user_factory("LonelyPax")
    resp = client.get("/instant/nearby-drivers", headers=pax["auth"],
                      params={"lat": ORIG[0], "lng": ORIG[1]})
    assert resp.status_code == 200
    assert resp.json()["drivers"] == []


# ============================ Начисление долга ============================
def test_debt_accrued_on_instant_done(client, user_factory, fake_redis, monkeypatch):
    monkeypatch.setattr(settings, "fee_tier1_percent", 12.5)
    driver, _, oid = _order_to_onboard(client, user_factory, "AccDrv", "AccPax")
    _set_order_price(oid, 101)
    monkeypatch.setattr(debt_mod, "utcnow", lambda: datetime(2027, 1, 1, 8))
    done = _finish_order(client, driver, oid)
    assert done["price_final"] == 101
    row = _debt_row(driver["id"])
    assert row is not None
    assert row.order_id == oid
    assert row.status == DebtStatus.unpaid
    assert row.amount_kop == 1263  # 101 ₽ × 12,5% = 1262,5 коп.; округление вверх
    assert row.created_at == datetime(2027, 1, 1, 8)
    assert row.week == "2026-W53"


def test_debt_accrual_idempotent(client, user_factory, fake_redis):
    """Повторный тап done (идемпотентный переход) НЕ задваивает долг."""
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "IdemDrv", "IdemPax")
    oid = done["id"]
    client.post(f"/instant/orders/{oid}/done", headers=d["auth"])
    client.post(f"/instant/orders/{oid}/done", headers=d["auth"])
    with Session(engine) as s:
        rows = s.exec(select(CommissionDebt).where(CommissionDebt.order_id == oid)).all()
    assert len(rows) == 1


# ============================ /driver/debt ============================
def test_driver_debt_summary(client, user_factory, fake_redis):
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "SumDrv", "SumPax")
    r = client.get("/driver/debt", headers=d["auth"])
    assert r.status_code == 200
    body = r.json()
    assert body["unpaid_kop"] > 0
    assert body["due_at"] is not None
    assert body["blocked"] is False              # свежий долг (не просрочен, ниже порога)
    assert body["sbp"]["phone"] == "+79990001122"   # реквизиты СБП из конфига
    assert body["sbp"]["name"] == "Александр А."
    assert len(body["weeks"]) >= 1


def test_driver_no_debt_empty(client, user_factory):
    d = _driver_online(client, user_factory, "NoDebtDrv")
    body = client.get("/driver/debt", headers=d["auth"]).json()
    assert body["unpaid_kop"] == 0
    assert body["blocked"] is False
    assert body["due_at"] is None


# ============================ Блок такси при просрочке ============================
def test_overdue_blocks_presence(client, user_factory, fake_redis):
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "OvPresDrv", "OvPresPax")
    assert _heartbeat(client, d).status_code == 200   # пока не просрочено — можно
    _make_overdue(d["id"])
    r = client.get("/driver/debt", headers=d["auth"]).json()
    assert r["blocked"] is True and r["overdue"] is True
    resp = _heartbeat(client, d)
    assert resp.status_code == 403
    assert "долг" in resp.json()["detail"]["ru"].lower()


def test_overdue_blocks_accept(client, user_factory, fake_redis):
    """Просроченный долг → водитель не может принять новый такси-оффер (accept → 403)."""
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "OvAccDrv", "OvAccPax")
    _make_overdue(d["id"])
    # Новый заказ этого же пассажира; оффер уйдёт нашему водителю (он единственный онлайн рядом)…
    # но presence уже заблокирован — сматчиться он не сможет. Проверяем сам guard на accept:
    # создаём заказ и вручную выставляем оффер нашему водителю в БД.
    pax2 = user_factory("OvAccPax2")
    order = client.post("/instant/orders", headers=pax2["auth"], json=_order_body()).json()
    oid = order["id"]
    with Session(engine) as s:
        o = s.get(InstantOrder, oid)
        o.status = S.offered
        o.current_offer_driver_id = d["id"]
        o.offer_expires_at = utcnow() + timedelta(minutes=5)
        s.add(o)
        s.commit()
    resp = client.post(f"/instant/orders/{oid}/accept", headers=d["auth"])
    assert resp.status_code == 403
    assert "долг" in resp.json()["detail"]["ru"].lower()


def test_overdue_blocks_offer_poll(client, user_factory, fake_redis):
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "OvOffDrv", "OvOffPax")
    _make_overdue(d["id"])
    pax2 = user_factory("OvOffPax2")
    order = client.post("/instant/orders", headers=pax2["auth"], json=_order_body()).json()
    with Session(engine) as s:
        o = s.get(InstantOrder, order["id"])
        o.status = S.offered
        o.current_offer_driver_id = d["id"]
        o.offer_expires_at = utcnow() + timedelta(minutes=5)
        s.add(o)
        s.commit()
    assert client.get("/instant/driver/offer", headers=d["auth"]).json()["offer"] is None


def test_threshold_blocks_even_if_not_overdue(client, user_factory, fake_redis, monkeypatch):
    """Долг выше порога блокирует такси даже до наступления срока."""
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "ThrDrv", "ThrPax")
    row = _debt_row(d["id"])
    # Ставим порог ниже суммы долга — блок должен сработать без просрочки.
    monkeypatch.setattr(settings, "debt_block_threshold_kop", row.amount_kop - 1)
    body = client.get("/driver/debt", headers=d["auth"]).json()
    assert body["blocked"] is True and body["overdue"] is False
    assert body["block_reason"] == "over_threshold"
    assert _heartbeat(client, d).status_code == 403


# ============================ ПОПУТКА не блокируется (важный тест) ============================
def test_poputka_not_blocked_by_debt(client, user_factory, fake_redis):
    """Просроченный долг блокирует ТАКСИ, но НЕ мешает попутке (создать плановую поездку)."""
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "PopDrv", "PopPax")
    _make_overdue(d["id"])
    # Такси заблокировано:
    assert _heartbeat(client, d).status_code == 403
    # А попутку (плановую поездку) публикуем спокойно:
    ride_body = {"from_city": "Уфа", "to_city": "Сибай",
                 "depart_at": (utcnow() + timedelta(days=1)).isoformat(),
                 "seats_total": 3, "price": 500}
    r = client.post("/rides", headers=d["auth"], json=ride_body)
    assert r.status_code == 200, r.text
    assert r.json()["from_city"] == "Уфа"


# ============================ Цикл оплаты ============================
def test_declare_pay_confirm_unblocks(client, user_factory, fake_redis):
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "PayDrv", "PayPax")
    _make_overdue(d["id"])
    assert _heartbeat(client, d).status_code == 403          # заблокирован
    # Водитель жмёт «Я оплатил» → pending → блок снят (на доверии), долг ждёт админа.
    paid = client.post("/driver/debt/paid", headers=d["auth"]).json()
    assert paid["pending_kop"] > 0
    summ = client.get("/driver/debt", headers=d["auth"]).json()
    assert summ["blocked"] is False and summ["pending_kop"] > 0 and summ["unpaid_kop"] == 0
    assert _heartbeat(client, d).status_code == 200          # уже может возить
    # Админ подтверждает → долг paid.
    admin = user_factory("PayAdmin", role=UserRole.admin)
    debts = client.get("/admin/debts", headers=admin["auth"]).json()
    mine = [g for g in debts if g["driver_id"] == d["id"]]
    assert len(mine) == 1 and mine[0]["amount_kop"] > 0
    debt_id = mine[0]["debt_id"]
    conf = client.post(f"/admin/debts/{debt_id}/confirm", headers=admin["auth"]).json()
    assert conf["status"] == "paid" and conf["paid_kop"] > 0
    after = client.get("/driver/debt", headers=d["auth"]).json()
    assert after["unpaid_kop"] == 0 and after["pending_kop"] == 0 and after["blocked"] is False


def test_reject_returns_to_unpaid_and_blocks_again(client, user_factory, fake_redis):
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "RejDrv", "RejPax")
    _make_overdue(d["id"])
    client.post("/driver/debt/paid", headers=d["auth"])
    admin = user_factory("RejAdmin", role=UserRole.admin)
    debt_id = [g for g in client.get("/admin/debts", headers=admin["auth"]).json()
               if g["driver_id"] == d["id"]][0]["debt_id"]
    rej = client.post(f"/admin/debts/{debt_id}/reject", headers=admin["auth"]).json()
    assert rej["status"] == "unpaid"
    summ = client.get("/driver/debt", headers=d["auth"]).json()
    assert summ["unpaid_kop"] > 0 and summ["pending_kop"] == 0
    assert summ["blocked"] is True                            # долг снова просрочен → снова блок
    assert _heartbeat(client, d).status_code == 403


# ============================ Анти-IDOR / права ============================
def test_debt_is_per_token_no_idor(client, user_factory, fake_redis):
    """Чужой долг не виден: другой водитель по своему токену видит нулевой долг."""
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "IdorDrv", "IdorPax")
    other = _driver_online(client, user_factory, "IdorOther")
    body = client.get("/driver/debt", headers=other["auth"]).json()
    assert body["unpaid_kop"] == 0 and body["blocked"] is False


def test_admin_debts_requires_admin(client, user_factory, fake_redis):
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "AdmDrv", "AdmPax")
    client.post("/driver/debt/paid", headers=d["auth"])
    # Обычный водитель не видит админ-очередь и не подтверждает чужой долг.
    assert client.get("/admin/debts", headers=d["auth"]).status_code == 403
    debt_id = _debt_row(d["id"]).id
    assert client.post(f"/admin/debts/{debt_id}/confirm", headers=pax["auth"]).status_code == 403
    assert client.post(f"/admin/debts/{debt_id}/reject", headers=pax["auth"]).status_code == 403


def test_admin_confirm_unknown_debt_404(client, user_factory):
    admin = user_factory("Admin404", role=UserRole.admin)
    assert client.post("/admin/debts/99999999/confirm", headers=admin["auth"]).status_code == 404


# ============================ Границы ============================
def test_zero_price_no_debt(client, user_factory, fake_redis):
    """Заказ с нулевой ценой (грошовый) не создаёт долг (комиссия 0)."""
    driver, _, oid = _order_to_onboard(client, user_factory, "ZeroDrv", "ZeroPax")
    _set_order_price(oid, 0)
    done = _finish_order(client, driver, oid)
    assert done["price_final"] == 0
    assert _debt_row(driver["id"]) is None


def test_declare_paid_with_no_debt_is_noop(client, user_factory):
    d = _driver_online(client, user_factory, "NoopDrv")
    r = client.post("/driver/debt/paid", headers=d["auth"]).json()
    assert r["ok"] is True and r["pending_kop"] == 0


# ============================ Оплата долга картой (ЮKassa, по флажку) ============================
def test_taxi_debt_via_yookassa_clears_on_success(client, user_factory, fake_redis, monkeypatch):
    """payments_provider=yookassa → водитель гасит долг картой: без ключей create_payment=succeeded
    (mock) → весь долг paid, блок снят, метод в ответе — yookassa."""
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "YkDebtDrv", "YkDebtPax")
    before = client.get("/driver/debt", headers=d["auth"]).json()
    assert before["unpaid_kop"] > 0
    monkeypatch.setattr(settings, "payments_provider", "yookassa")   # ключей нет → mock-succeeded
    r = client.post("/driver/debt/paid", headers=d["auth"]).json()
    assert r["method"] == "yookassa"
    assert r["status"] == "succeeded"
    after = client.get("/driver/debt", headers=d["auth"]).json()
    assert after["unpaid_kop"] == 0
    assert after["pending_kop"] == 0
    assert after["blocked"] is False


def test_taxi_debt_sbp_by_default(client, user_factory, fake_redis, monkeypatch):
    """По умолчанию (mock/sbp) — прежний поток «на доверии»: долг → pending, ждёт админа."""
    d, pax, done = _order_to_done(client, user_factory, fake_redis, "SbpDebtDrv", "SbpDebtPax")
    monkeypatch.setattr(settings, "payments_provider", "sbp_manual")
    r = client.post("/driver/debt/paid", headers=d["auth"]).json()
    assert r["method"] == "sbp_manual"
    assert r["pending_kop"] > 0
    after = client.get("/driver/debt", headers=d["auth"]).json()
    assert after["pending_kop"] > 0   # ждёт подтверждения админом, ещё не paid
