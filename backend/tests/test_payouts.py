"""Деньги v2 (Фаза 3): выплаты водителям (Модель Б, готовность, ВЫКЛ по умолчанию).

Деньги критичны → покрываем плотно:
  • баланс = SUM(ledger), включая payout (−);
  • выключено по умолчанию → эндпоинт «скоро» (503), НЕ падает (не 500);
  • вывод пишет ledger payout на −сумму и уменьшает баланс;
  • нельзя вывести больше баланса (→ ошибка, ничего не списано);
  • границы: ниже минимума → ошибка;
  • идемпотентность: повтор с тем же ключом НЕ списывает баланс дважды;
  • реквизиты: полный номер карты НЕ хранится (только последние 4);
  • нужны реквизиты перед выводом; реестр выплат — только админ.

DB тестов общая на сессию → балансы проверяем на свежих (уникальных) водителях.
"""
import re

import pytest
from sqlmodel import Session, select

from app import ledger
from app.config import settings
from app.db import engine
from app.models import DriverProfile, LedgerEntry, LedgerKind, UserRole

_TEST_PAN = "2202200112349876"   # тестовый номер карты (МИР), last4 = 9876


def _bal(driver_id: int) -> int:
    with Session(engine) as s:
        return ledger.driver_balance(s, driver_id)


def _seed_balance(driver_id: int, amount_kop: int) -> None:
    """Насыпать водителю баланс записью earn (минуем оплату — тестируем вывод)."""
    with Session(engine) as s:
        s.add(LedgerEntry(driver_id=driver_id, kind=LedgerKind.earn, amount_kop=amount_kop, note="seed"))
        s.commit()


def _save_card(client, drv, pan: str = _TEST_PAN):
    return client.post("/wallet/payout/requisite", headers=drv["auth"], json={"card_number": pan})


@pytest.fixture
def payouts_on():
    """Включить выплаты на время теста (в dev достаточно флага — create_payout идёт mock)."""
    old = settings.payouts_enabled
    settings.payouts_enabled = True
    try:
        yield
    finally:
        settings.payouts_enabled = old


# ============================ Баланс = SUM (включая payout) ============================
def test_balance_is_sum_including_payout(client, user_factory):
    drv = user_factory("PoSumDrv", role=UserRole.driver)
    with Session(engine) as s:
        s.add(LedgerEntry(driver_id=drv["id"], kind=LedgerKind.earn, amount_kop=30000, note="e"))
        s.add(LedgerEntry(driver_id=drv["id"], kind=LedgerKind.payout, amount_kop=-10000, note="p"))
        s.commit()
    assert _bal(drv["id"]) == 20000


# ============================ Выключено по умолчанию → «скоро», не 500 ============================
def test_payout_disabled_by_default(client, user_factory):
    """Дефолт payouts_enabled=False → 503 «скоро», НЕ падение (500). Модель А не трогаем."""
    assert settings.payouts_enabled is False
    drv = user_factory("PoOffDrv", role=UserRole.driver)
    r = client.post("/wallet/payout", headers=drv["auth"], json={"amount_kop": 10000})
    assert r.status_code == 503, r.text
    assert "скоро" in r.json()["detail"]["ru"].lower()


def test_status_disabled_by_default(client, user_factory):
    drv = user_factory("PoStatusDrv", role=UserRole.driver)
    st = client.get("/wallet/payout/status", headers=drv["auth"]).json()
    assert st["enabled"] is False
    assert st["min_kop"] == settings.payout_min_kop and st["max_kop"] == settings.payout_max_kop


# ============================ Реквизиты: полный номер НЕ хранится ============================
def test_requisite_stores_only_last4(client, user_factory):
    """Карта вводится в UI, но на сервере оседают ТОЛЬКО последние 4 — полного PAN нет нигде."""
    drv = user_factory("PoReqDrv", role=UserRole.driver)
    r = _save_card(client, drv)
    assert r.status_code == 200, r.text
    assert r.json()["card_last4"] == "9876"

    status = client.get("/wallet/payout/status", headers=drv["auth"])
    assert status.status_code == 200, status.text
    assert status.json()["has_requisite"] is True
    assert status.json()["card_last4"] == "9876"
    for response in (r, status):
        assert _TEST_PAN not in re.sub(r"[\s-]", "", response.text)

    with Session(engine) as s:
        dp = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).one_or_none()
        assert dp is not None
        assert dp.payout_card_last4 == "9876"
        assert dp.payout_token == ""                       # PAN не осел в токене
        # ни одно строковое поле профиля не содержит полный номер карты
        blob = "|".join(str(v) for v in vars(dp).values() if isinstance(v, str))
        assert _TEST_PAN not in blob


# ============================ Вывод пишет ledger −сумма и уменьшает баланс ============================
def test_payout_writes_payout_entry_and_reduces_balance(client, user_factory, payouts_on):
    drv = user_factory("PoOkDrv", role=UserRole.driver)
    _seed_balance(drv["id"], 50000)          # 500 ₽
    _save_card(client, drv)
    r = client.post("/wallet/payout", headers=drv["auth"],
                    json={"amount_kop": 30000, "idempotency_key": "k-po-ok"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok" and r.json()["balance_kop"] == 20000
    assert _bal(drv["id"]) == 20000
    with Session(engine) as s:
        rows = s.exec(select(LedgerEntry).where(
            LedgerEntry.driver_id == drv["id"], LedgerEntry.kind == LedgerKind.payout)).all()
        assert len(rows) == 1 and rows[0].amount_kop == -30000
        assert rows[0].note.endswith("9876")               # только последние 4 в note, не PAN


# ============================ Нельзя больше баланса ============================
def test_payout_more_than_balance_rejected(client, user_factory, payouts_on):
    drv = user_factory("PoOverDrv", role=UserRole.driver)
    _seed_balance(drv["id"], 20000)
    _save_card(client, drv)
    # ключ обязателен (V7) — иначе отказ был бы по пустому ключу, а мы проверяем именно гейт баланса
    r = client.post("/wallet/payout", headers=drv["auth"],
                    json={"amount_kop": 30000, "idempotency_key": "k-over"})
    assert r.status_code == 400, r.text
    assert _bal(drv["id"]) == 20000          # ничего не списано


def test_payout_minimum_boundary(client, user_factory, payouts_on, monkeypatch):
    drv = user_factory("PoMinDrv", role=UserRole.driver)
    minimum = settings.payout_min_kop
    initial_balance = minimum * 2
    _seed_balance(drv["id"], initial_balance)
    saved = _save_card(client, drv)
    assert saved.status_code == 200, saved.text
    provider_amounts = []

    def fake_payout(amount_kop, *args, **kwargs):
        provider_amounts.append(amount_kop)
        return {"payout_id": "minimum-fixture", "status": "succeeded", "mock": True}

    monkeypatch.setattr("app.payments.create_payout", fake_payout)
    below = client.post("/wallet/payout", headers=drv["auth"], json={
        "amount_kop": minimum - 1, "idempotency_key": "below-minimum-fixture",
    })
    assert below.status_code == 400, below.text
    assert below.json()["detail"]["code"] == "min"
    assert _bal(drv["id"]) == initial_balance
    assert not provider_amounts

    accepted = client.post("/wallet/payout", headers=drv["auth"], json={
        "amount_kop": minimum, "idempotency_key": "exact-minimum-fixture",
    })
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["amount_kop"] == minimum
    assert provider_amounts == [minimum]
    assert _bal(drv["id"]) == initial_balance - minimum


# ============================ Идемпотентность ============================
def test_payout_idempotent_same_key_no_double(client, user_factory, payouts_on):
    drv = user_factory("PoIdemDrv", role=UserRole.driver)
    _seed_balance(drv["id"], 100000)
    _save_card(client, drv)
    body = {"amount_kop": 40000, "idempotency_key": "idem-xyz"}
    r1 = client.post("/wallet/payout", headers=drv["auth"], json=body)
    r2 = client.post("/wallet/payout", headers=drv["auth"], json=body)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json()["status"] == "already"
    assert _bal(drv["id"]) == 60000          # списано ровно один раз
    with Session(engine) as s:
        rows = s.exec(select(LedgerEntry).where(
            LedgerEntry.driver_id == drv["id"], LedgerEntry.kind == LedgerKind.payout)).all()
        assert len(rows) == 1


# ============================ Нужны реквизиты / права ============================
def test_payout_requires_requisite(client, user_factory, payouts_on):
    drv = user_factory("PoNoCardDrv", role=UserRole.driver)
    _seed_balance(drv["id"], 50000)
    r = client.post("/wallet/payout", headers=drv["auth"], json={"amount_kop": 20000})
    assert r.status_code == 400
    # detail стал двуязычным словарём {ru, ba} (сплошной перевод ошибок 2026-08-12):
    # раньше это была строка. Проверяем русскую половину — смысл теста не изменился.
    detail = r.json()["detail"]
    assert "карт" in (detail["ru"] if isinstance(detail, dict) else detail).lower()


def test_admin_payouts_admin_only(client, user_factory):
    pax = user_factory("PoNotAdmin")
    assert client.get("/admin/payouts", headers=pax["auth"]).status_code == 403


def test_admin_payouts_lists_payout(client, user_factory, payouts_on):
    admin = user_factory("PoAdmin", role=UserRole.admin)
    drv = user_factory("PoListDrv", role=UserRole.driver)
    _seed_balance(drv["id"], 40000)
    _save_card(client, drv)
    client.post("/wallet/payout", headers=drv["auth"],
                json={"amount_kop": 30000, "idempotency_key": "k-list"})
    rows = client.get("/admin/payouts", headers=admin["auth"]).json()
    mine = [r for r in rows if r["driver_id"] == drv["id"]]
    assert len(mine) == 1 and mine[0]["amount_kop"] == 30000


# ============================ Ключ неймспейснут по водителю (нет коллизии между водителями) ============================
def test_payout_same_key_different_drivers_no_collision(client, user_factory, payouts_on):
    """Один и тот же СЫРОЙ ключ у РАЗНЫХ водителей не коллизирует: ключ неймспейснут driver_id,
    поэтому у провайдера (глобальный Idempotence-Key) вторая выплата не «проглотится»."""
    d1 = user_factory("PoKeyA", role=UserRole.driver)
    d2 = user_factory("PoKeyB", role=UserRole.driver)
    _seed_balance(d1["id"], 50000)
    _seed_balance(d2["id"], 50000)
    _save_card(client, d1)
    _save_card(client, d2)
    body = {"amount_kop": 30000, "idempotency_key": "same-raw-key"}
    r1 = client.post("/wallet/payout", headers=d1["auth"], json=body)
    r2 = client.post("/wallet/payout", headers=d2["auth"], json=body)
    assert r1.status_code == 200 and r1.json()["status"] == "ok", r1.text
    assert r2.status_code == 200 and r2.json()["status"] == "ok", r2.text     # НЕ "already"
    assert _bal(d1["id"]) == 20000 and _bal(d2["id"]) == 20000                # оба реально списаны
    with Session(engine) as s:
        e1 = s.exec(select(LedgerEntry).where(
            LedgerEntry.driver_id == d1["id"], LedgerEntry.kind == LedgerKind.payout)).first()
        e2 = s.exec(select(LedgerEntry).where(
            LedgerEntry.driver_id == d2["id"], LedgerEntry.kind == LedgerKind.payout)).first()
        assert e1.ext_id == f"payout:{d1['id']}:same-raw-key"
        assert e2.ext_id == f"payout:{d2['id']}:same-raw-key"
        assert e1.ext_id != e2.ext_id                                         # ключи разошлись


# ============================ Суммы шире int32 (BigInteger) ============================
def test_ledger_holds_amount_over_int32(client, user_factory):
    """Крупная сумма > потолка int4 (2 147 483 647 коп ≈ 21,47 млн ₽) хранится и читается —
    денежные *_kop колонки BigInteger (на Postgres; sqlite и так 64-битный)."""
    drv = user_factory("BigMoneyDrv", role=UserRole.driver)
    big = 3_000_000_000   # 30 млн ₽ в копейках, заведомо > 2^31
    with Session(engine) as s:
        s.add(LedgerEntry(driver_id=drv["id"], kind=LedgerKind.earn, amount_kop=big, note="big"))
        s.commit()
    assert _bal(drv["id"]) == big
