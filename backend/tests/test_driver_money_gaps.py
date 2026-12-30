# -*- coding: utf-8 -*-
"""Деньги водителя — блокеры аудита 2026-07-26.

Три истории из жизни райцентра, которые раньше заканчивались плохо:
- водитель жал «Я оплатил» и не платил — бесконечно, комиссию можно было не платить вообще;
- водителя кинули на 300 ₽ наличными, а он ещё оставался должен нам комиссию с этой поездки;
- водитель не мог проверить, откуда взялась сумма заработка, — расшифровки не существовало.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from sqlalchemy import event, text
from sqlalchemy.sql.dml import Update
from sqlmodel import Session, select

from app import debt as debt_mod
from app import models as M
from app.db import engine
from app.models import DebtStatus, InstantOrderStatus as S, UserRole
from app.timeutil import utcnow


def _done_order(passenger_id, driver_id, price=300, **kw):
    base = dict(passenger_id=passenger_id, driver_id=driver_id, status=S.done,
                from_lat=52.59, from_lng=58.31, to_lat=52.60, to_lng=58.32,
                from_text="Баймак", to_text="Сибай",
                price_estimate=price, price_final=price, done_at=utcnow())
    base.update(kw)
    with Session(engine) as s:
        o = M.InstantOrder(**base)
        s.add(o); s.commit(); s.refresh(o)
        return o.id


def _debt(driver_id, order_id=None, amount=2400, status=DebtStatus.unpaid, **kw):
    with Session(engine) as s:
        d = M.CommissionDebt(driver_id=driver_id, order_id=order_id, amount_kop=amount,
                             week="2026-W30", status=status, **kw)
        s.add(d); s.commit(); s.refresh(d)
        return d.id


# ============== 1. Комиссию нельзя не платить бесконечно ==============
def test_declare_paid_stops_unblocking_after_limit(client, user_factory):
    """Раньше: заявил «оплатил» → блок снят; админ отклонил → нажал снова → снова работает.
    Так можно было не платить комиссию НИКОГДА. Теперь доверие исчерпывается."""
    drv = user_factory("DeclDrv", role=UserRole.driver)
    # Просроченный долг — блокировка есть.
    _debt(drv["id"], amount=200_000, due_at=utcnow() - timedelta(days=1))
    with Session(engine) as s:
        assert debt_mod.taxi_block_reason(s, drv["id"]) == "overdue"
        # Первое «слово» верим — блок снят.
        debt_mod.declare_paid(s, drv["id"])
        assert debt_mod.taxi_block_reason(s, drv["id"]) is None
    # Админ отклоняет, водитель заявляет снова — и так по кругу.
    for _ in range(debt_mod.settings.debt_max_declares):
        with Session(engine) as s:
            d = s.exec(select(M.CommissionDebt).where(M.CommissionDebt.driver_id == drv["id"])).first()
            debt_mod.admin_reject(s, d.id)
            debt_mod.declare_paid(s, drv["id"])
    with Session(engine) as s:
        # Слово давали больше лимита — теперь pending блокировку НЕ снимает.
        assert debt_mod.taxi_block_reason(s, drv["id"]) == "declare_abuse"


def test_declare_count_grows_and_survives_reject(client, user_factory):
    """Счётчик обещаний не сбрасывается отказом — иначе лимит обходился бы по кругу."""
    drv = user_factory("DeclCount", role=UserRole.driver)
    did = _debt(drv["id"], amount=50_000)
    with Session(engine) as s:
        debt_mod.declare_paid(s, drv["id"])
        assert s.get(M.CommissionDebt, did).declare_count == 1
        debt_mod.admin_reject(s, did)
        debt_mod.declare_paid(s, drv["id"])
        assert s.get(M.CommissionDebt, did).declare_count == 2


# ============== 2. Кинули на нал → комиссию снимаем ==============
def test_confirmed_unpaid_report_voids_commission(client, user_factory, monkeypatch):
    """Водитель отметил «пассажир не заплатил», админ подтвердил → долг по ЭТОЙ поездке снят.
    Раньше жалоба ставила только пометку, и водитель оставался должен за поездку, где его кинули."""
    monkeypatch.setattr("app.routers.safety.push_bilingual", lambda *a, **k: None)
    drv = user_factory("UnpaidDrv", role=UserRole.driver)
    pax = user_factory("UnpaidPax")
    admin = user_factory("UnpaidAdmin", role=UserRole.admin)
    oid = _done_order(pax["id"], drv["id"])
    did = _debt(drv["id"], order_id=oid, amount=2400)
    r = client.post("/reports", headers=drv["auth"],
                    json={"order_id": oid, "category": "unpaid", "reason": "не заплатил наличными"})
    assert r.status_code in (200, 201), r.text
    rid = r.json()["id"]
    assert client.post(f"/admin/reports/{rid}/resolve", headers=admin["auth"],
                       json={"resolution": "подтверждено"}).status_code == 200
    with Session(engine) as s:
        assert s.get(M.CommissionDebt, did).status == DebtStatus.paid, "комиссия должна быть снята"


def test_admin_can_forgive_debt(client, user_factory):
    """У админа появилась кнопка «простить». Раньше были только «подтвердить»/«отклонить»:
    списать долг честно было нечем, а «подтвердить» врало бы в отчёте о собранной комиссии."""
    drv = user_factory("ForgiveDrv", role=UserRole.driver)
    admin = user_factory("ForgiveAdmin", role=UserRole.admin)
    plain = user_factory("ForgivePlain")
    did = _debt(drv["id"], amount=3300)
    assert client.post(f"/admin/debts/{did}/forgive", headers=plain["auth"],
                       json={"reason": "не наш"}).status_code == 403
    r = client.post(f"/admin/debts/{did}/forgive", headers=admin["auth"],
                    json={"reason": "пассажир не заплатил"})
    assert r.status_code == 200 and r.json()["forgiven_kop"] == 3300
    with Session(engine) as s:
        d = s.get(M.CommissionDebt, did)
        assert d.status == DebtStatus.paid and "пассажир не заплатил" in d.note
    # Идемпотентно: повтор не ломается и не «прощает» дважды.
    assert client.post(f"/admin/debts/{did}/forgive", headers=admin["auth"]).json()["already"] is True


def _group_confirmation(snapshot):
    return {
        "debt_ids": [debt["debt_id"] for debt in snapshot["debts"]],
        "amount_kop": snapshot["amount_kop"],
        "reason": "Решение по проверенным поездкам",
    }


def test_admin_forgives_only_the_confirmed_group_once(client, user_factory, monkeypatch):
    driver = user_factory("ForgiveGroupDriver", role=UserRole.driver)
    admin = user_factory("ForgiveGroupAdmin", role=UserRole.admin)
    denied = user_factory("ForgiveGroupDenied")
    now = utcnow()
    older = _debt(driver["id"], amount=3300, status=DebtStatus.pending, paid_declared_at=now - timedelta(days=1))
    latest = _debt(driver["id"], amount=5700, status=DebtStatus.pending, paid_declared_at=now)
    unpaid = _debt(driver["id"], amount=4400)
    notified = []
    audited = []
    monkeypatch.setattr("app.routers.debt.push_notification", lambda _, user_id, *a, **k: notified.append(user_id))
    monkeypatch.setattr("app.routers.debt.admin_action", lambda _, action, **k: audited.append((action, k)))
    url = f"/admin/debts/{latest}/forgive-group"

    assert client.get(url, headers=denied["auth"]).status_code == 403
    assert client.post(url, headers=denied["auth"], json={
        "debt_ids": [older, latest], "amount_kop": 9000, "reason": "Без доступа",
    }).status_code == 403
    outdated = client.get(f"/admin/debts/{older}/forgive-group", headers=admin["auth"])
    assert outdated.status_code == 409
    preview = client.get(url, headers=admin["auth"])
    assert preview.status_code == 200, preview.text
    assert preview.headers["cache-control"] == "no-store"
    assert preview.json() == {
        "debt_id": latest,
        "amount_kop": 9000,
        "debts": [
            {"debt_id": older, "amount_kop": 3300, "week": "2026-W30"},
            {"debt_id": latest, "amount_kop": 5700, "week": "2026-W30"},
        ],
    }
    body = _group_confirmation(preview.json())
    result = client.post(url, headers=admin["auth"], json=body)
    assert result.status_code == 200, result.text
    assert result.json() == {"ok": True, "status": "paid", "debt_ids": [older, latest], "forgiven_kop": 9000}
    assert client.post(url, headers=admin["auth"], json=body).status_code == 409
    assert notified == [driver["id"]]
    assert [(action, info["debt_ids"], info["amount_kop"]) for action, info in audited] == [
        ("debt.forgive_group", [older, latest], 9000),
    ]
    with Session(engine) as session:
        for debt_id in (older, latest):
            record = session.get(M.CommissionDebt, debt_id)
            assert record.status == DebtStatus.paid
            assert record.note.startswith("Списан админом: ")
        assert session.get(M.CommissionDebt, unpaid).status == DebtStatus.unpaid


@pytest.mark.parametrize("omitted", [0, 1], ids=["earlier-row", "latest-row"])
def test_admin_forgive_group_rolls_back_a_partial_update(client, user_factory, monkeypatch, omitted):
    driver = user_factory("GroupPartialDriver", role=UserRole.driver)
    admin = user_factory("GroupPartialAdmin", role=UserRole.admin)
    first = _debt(driver["id"], amount=3300, status=DebtStatus.pending, note="Первая заявка")
    latest = _debt(driver["id"], amount=5700, status=DebtStatus.pending, note="Последняя заявка")
    unpaid = _debt(driver["id"], amount=4400)
    url = f"/admin/debts/{latest}/forgive-group"
    group_ids = (first, latest)
    omitted_id = group_ids[omitted]
    written_id = group_ids[1 - omitted]
    debts = M.CommissionDebt
    real_execute = Session.execute
    notified = []
    audited = []
    observed = []

    def stored(session):
        rows = session.exec(select(
            debts.id, debts.status, debts.amount_kop, debts.paid_declared_at, debts.confirmed_at, debts.note,
        ).where(debts.id.in_((*group_ids, unpaid))))
        return {debt_id: (status, amount, declared, confirmed, note)
                for debt_id, status, amount, declared, confirmed, note in rows}

    def partial_update(session, statement, *args, **kwargs):
        if isinstance(statement, Update) and statement.table.name == debts.__tablename__:
            # Execute the real UPDATE with RETURNING, but let it affect only one debt.
            result = real_execute(session, statement.where(debts.id != omitted_id), *args, **kwargs)
            state = stored(session)
            observed.append({debt_id: state[debt_id][0] for debt_id in group_ids})
            return result
        return real_execute(session, statement, *args, **kwargs)

    monkeypatch.setattr("app.routers.debt.push_notification", lambda _, uid, *a, **k: notified.append(uid))
    monkeypatch.setattr("app.routers.debt.admin_action", lambda _, action, **info: audited.append((action, info)))
    with Session(engine) as session:
        initial = stored(session)
    preview = client.get(url, headers=admin["auth"])
    assert preview.status_code == 200, preview.text
    body = _group_confirmation(preview.json())
    assert body["debt_ids"] == list(group_ids)
    assert body["amount_kop"] == 9000

    with monkeypatch.context() as patch:
        patch.setattr(Session, "execute", partial_update)
        reply = client.post(url, headers=admin["auth"], json=body)

    assert observed == [{omitted_id: DebtStatus.pending, written_id: DebtStatus.paid}]
    assert reply.status_code == 409, reply.text
    assert reply.json()["detail"]["code"] == "debt_group_changed"
    assert notified == audited == []
    with Session(engine) as session:
        assert stored(session) == initial
    refreshed = client.get(url, headers=admin["auth"])
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json() == preview.json()

    confirmed = client.post(url, headers=admin["auth"], json=body)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json() == {"ok": True, "status": "paid", "debt_ids": list(group_ids), "forgiven_kop": 9000}
    assert client.post(url, headers=admin["auth"], json=body).status_code == 409
    assert notified == [driver["id"]]
    assert [(action, info["debt_ids"], info["amount_kop"]) for action, info in audited] == [
        ("debt.forgive_group", list(group_ids), 9000),
    ]
    with Session(engine) as session:
        final = stored(session)
        assert [final[debt_id][0] for debt_id in group_ids] == [DebtStatus.paid, DebtStatus.paid]
        assert final[unpaid] == initial[unpaid]


def test_admin_forgive_group_rejects_replaced_member_at_the_same_total(client, user_factory, monkeypatch):
    driver = user_factory("GroupSameTotalDriver", role=UserRole.driver)
    admin = user_factory("GroupSameTotalAdmin", role=UserRole.admin)
    replacement = _debt(driver["id"], amount=2000)
    original = _debt(driver["id"], amount=2000, status=DebtStatus.pending)
    representative = _debt(driver["id"], amount=4000, status=DebtStatus.pending)
    url = f"/admin/debts/{representative}/forgive-group"
    notified = []
    monkeypatch.setattr("app.routers.debt.push_notification", lambda *_a, **_k: notified.append(True))

    preview = client.get(url, headers=admin["auth"])
    assert preview.status_code == 200, preview.text
    body = _group_confirmation(preview.json())
    with Session(engine) as session:
        payment = session.get(M.CommissionDebt, original)
        payment.status = DebtStatus.paid
        payment.note = "Оплата картой"
        session.add(payment)
        session.commit()
        assert debt_mod.declare_paid(session, driver["id"]) == 2000

    result = client.post(url, headers=admin["auth"], json=body)
    assert result.status_code == 409, result.text
    assert result.json()["detail"]["code"] == "debt_group_changed"
    with Session(engine) as session:
        assert session.get(M.CommissionDebt, original).note == "Оплата картой"
        assert session.get(M.CommissionDebt, replacement).status == DebtStatus.pending
        assert session.get(M.CommissionDebt, representative).status == DebtStatus.pending
    assert notified == []


@pytest.mark.parametrize("field,coerce", [
    ("debt_ids", str),
    ("debt_ids", float),
    ("debt_ids", lambda _value: True),
    ("amount_kop", str),
    ("amount_kop", float),
    ("amount_kop", lambda _value: True),
])
def test_admin_forgive_group_rejects_non_integer_json(client, user_factory, field, coerce):
    driver = user_factory("StrictGroupDriver", role=UserRole.driver)
    admin = user_factory("StrictGroupAdmin", role=UserRole.admin)
    first = _debt(driver["id"], amount=2000, status=DebtStatus.pending)
    latest = _debt(driver["id"], amount=4000, status=DebtStatus.pending)
    url = f"/admin/debts/{latest}/forgive-group"
    body = {"debt_ids": [first, latest], "amount_kop": 6000, "reason": "Проверено"}
    if field == "debt_ids":
        body[field][0] = coerce(first)
    else:
        body[field] = coerce(body[field])

    result = client.post(url, headers=admin["auth"], json=body)
    assert result.status_code == 422, result.text
    with Session(engine) as session:
        assert session.get(M.CommissionDebt, first).status == DebtStatus.pending
        assert session.get(M.CommissionDebt, latest).status == DebtStatus.pending


@pytest.mark.parametrize("change", ["amount", "duplicate", "foreign"])
def test_admin_forgive_group_rechecks_the_submission(client, user_factory, change):
    driver = user_factory("GroupInvalidDriver", role=UserRole.driver)
    other = user_factory("GroupInvalidOther", role=UserRole.driver)
    admin = user_factory("GroupInvalidAdmin", role=UserRole.admin)
    first = _debt(driver["id"], amount=2000, status=DebtStatus.pending)
    latest = _debt(driver["id"], amount=4000, status=DebtStatus.pending)
    foreign = _debt(other["id"], amount=2000, status=DebtStatus.pending)
    url = f"/admin/debts/{latest}/forgive-group"
    body = {"debt_ids": [first, latest], "amount_kop": 6000, "reason": "Проверено"}
    if change == "amount":
        body["amount_kop"] = 5999
    elif change == "duplicate":
        body["debt_ids"] = [first, first, latest]
    else:
        body["debt_ids"] = [foreign, latest]

    response = client.post(url, headers=admin["auth"], json=body)
    assert response.status_code == 409, response.text
    with Session(engine) as session:
        assert all(session.get(M.CommissionDebt, debt_id).status == DebtStatus.pending
                   for debt_id in (first, latest, foreign))


def test_pg_group_forgiveness_waits_for_new_declaration(client, user_factory, monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL transaction locks")

    driver = user_factory("DeclareBeforeGroupForgiveness", role=UserRole.driver)
    admin = user_factory("DeclareBeforeGroupAdmin", role=UserRole.admin)
    pending = _debt(driver["id"], amount=3000, status=DebtStatus.pending)
    new = _debt(driver["id"], amount=2000)
    url = f"/admin/debts/{pending}/forgive-group"
    preview = client.get(url, headers=admin["auth"])
    assert preview.status_code == 200, preview.text
    posted = _group_confirmation(preview.json())
    holding_declaration = Event()
    allow_commit = Event()
    declaration_pid = Queue()
    forgiveness_pid = Queue()
    original_forgive = debt_mod.admin_forgive_group

    def wait_before_commit(_session):
        holding_declaration.set()
        assert allow_commit.wait(timeout=20)

    def declare():
        with Session(engine) as session:
            declaration_pid.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            event.listen(session, "before_commit", wait_before_commit, once=True)
            return debt_mod.declare_paid(session, driver["id"])

    def observe_forgiveness(session, *args, **kwargs):
        session.execute(text("SET LOCAL lock_timeout = '12s'"))
        forgiveness_pid.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
        return original_forgive(session, *args, **kwargs)

    monkeypatch.setattr(debt_mod, "admin_forgive_group", observe_forgiveness)
    with ThreadPoolExecutor(max_workers=2) as executor:
        declaration = executor.submit(declare)
        try:
            assert holding_declaration.wait(timeout=10)
            blocker = declaration_pid.get(timeout=5)
            forgiveness = executor.submit(client.post, url, headers=admin["auth"], json=posted)
            blocked = forgiveness_pid.get(timeout=5)
            with Session(engine) as observer:
                deadline = monotonic() + 6
                while blocker not in observer.execute(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": blocked},
                ).scalar_one():
                    assert not forgiveness.done() and monotonic() < deadline
                    sleep(0.02)
        finally:
            allow_commit.set()
        assert declaration.result(timeout=12) == 2000
        response = forgiveness.result(timeout=12)

    assert response.status_code == 409, response.text
    with Session(engine) as session:
        assert session.get(M.CommissionDebt, pending).status == DebtStatus.pending
        assert session.get(M.CommissionDebt, new).status == DebtStatus.pending


# ============== 3. Водитель видит, откуда сумма ==============
def test_driver_rides_shows_price_fee_net(client, user_factory):
    """«Юлдаш говорит 4200, я насчитал 4600» — теперь есть расшифровка по каждой поездке."""
    drv = user_factory("RidesDrv", role=UserRole.driver)
    pax = user_factory("RidesPax")
    o1 = _done_order(pax["id"], drv["id"], price=300)
    o2 = _done_order(pax["id"], drv["id"], price=500)
    _debt(drv["id"], order_id=o1, amount=2400)      # 8% с 300 ₽
    _debt(drv["id"], order_id=o2, amount=4000)      # 8% с 500 ₽
    r = client.get("/driver/taxi-rides", headers=drv["auth"])
    assert r.status_code == 200
    data = r.json()
    assert data["total_price"] == 800
    assert data["total_fee_kop"] == 6400
    assert data["total_net_kop"] == 800 * 100 - 6400
    ids = {ride["order_id"] for ride in data["rides"]}
    assert {o1, o2} <= ids
    one = next(x for x in data["rides"] if x["order_id"] == o1)
    assert one["price"] == 300 and one["fee_kop"] == 2400 and one["net_kop"] == 27_600
    assert one["from"] == "Баймак" and one["to"] == "Сибай"


def test_driver_rides_are_private(client, user_factory):
    """Чужие поездки в свою расшифровку не попадают."""
    drv = user_factory("PrivDrv", role=UserRole.driver)
    other = user_factory("PrivOther", role=UserRole.driver)
    pax = user_factory("PrivPax")
    mine = _done_order(pax["id"], drv["id"], price=200)
    foreign = _done_order(pax["id"], other["id"], price=900)
    data = client.get("/driver/taxi-rides", headers=drv["auth"]).json()
    ids = {ride["order_id"] for ride in data["rides"]}
    assert mine in ids and foreign not in ids
