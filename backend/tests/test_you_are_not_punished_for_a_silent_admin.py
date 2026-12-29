"""Водитель заплатил — и его отключали за то, что Александр не нажал кнопку (волна 176).

Оплата комиссии идёт «на доверии»: водитель переводит деньги по СБП и жмёт «Я оплатил».
Долг уходит в ожидание, такси работает дальше — верим слову. Александр видит перевод в банке
и подтверждает. Не подтвердил за три дня — доверие кончается, такси закрывается.

Срок нужен, и он честный: без него выгоднее было бы раз в неделю жать кнопку и не платить
вовсе (эту дыру закрыли аудитом 2026-08-07). Но у срока оказался второй конец.

**Проба.** Ильшат перевёл деньги в пятницу. Александр — один человек, четыре-пять дней
в неделю в командировках. Через три дня:

- такси закрыто;
- уведомлений ни одного — ни что срок идёт, ни что отключили;
- в кабинете написано «Оплати долг сервису, чтобы снова возить такси» — человеку,
  который уже заплатил;
- повторное «Я оплатил» не делает ничего: заявлять нечего, долг и так в ожидании.

Выхода нет. Человек теряет рабочие дни за чужое молчание и решает, что его обманули, —
а доверие и есть то единственное, на чём вся эта схема держится.

Теперь обе стороны предупреждают за сутки: водителя — что перевод пока не подтверждён
и что с этим делать, Александра — что заявки ждут. Срок при этом не сдвинулся ни на час:
лазейка «не платить вовсе» остаётся закрытой.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event, current_thread

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import debt as debt_mod
from app import declare_remind, services, taxi_worker
from app.db import engine
from app.models import (
    CommissionDebt, DebtStatus, InstantOrder, InstantOrderStatus, Notification, User, UserRole,
)
from app.timeutil import utcnow

_номер = {"n": 0}


def _долг(driver_id: int, amount_kop: int = 50000) -> int:
    """Долг за настоящий завершённый заказ — у долга внешний ключ на заказ."""
    _номер["n"] += 1
    n = _номер["n"]
    with Session(engine) as s:
        pax = User(phone=f"tg-adm176-{n}", name="Пассажир", telegram_id=f"adm176x{n}")
        s.add(pax)
        s.commit()
        s.refresh(pax)
        o = InstantOrder(passenger_id=pax.id, driver_id=driver_id,
                         status=InstantOrderStatus.done, price_estimate=500, price_final=500)
        s.add(o)
        s.commit()
        s.refresh(o)
        d = CommissionDebt(driver_id=driver_id, order_id=o.id, amount_kop=amount_kop,
                           status=DebtStatus.unpaid, created_at=utcnow(),
                           due_at=utcnow() + timedelta(days=7))
        s.add(d)
        s.commit()
        s.refresh(d)
        return d.id


def _состарить_заявку(driver_id: int, дней: float) -> None:
    """Сдвинуть момент «я оплатил» назад — как будто Александр молчит столько дней."""
    with Session(engine) as s:
        for d in s.exec(select(CommissionDebt).where(
                CommissionDebt.driver_id == driver_id)).all():
            d.paid_declared_at = utcnow() - timedelta(days=дней)
            s.add(d)
        s.commit()


def _письма(user_id: int) -> list[Notification]:
    with Session(engine) as s:
        return list(s.exec(select(Notification).where(
            Notification.user_id == user_id)).all())


@pytest.fixture
def ильшат(client, user_factory):
    """Водитель, который честно перевёл деньги и нажал «Я оплатил»."""
    водитель = user_factory("ИльшатЗаплатил", role=UserRole.driver)
    _долг(водитель["id"])
    assert client.post("/driver/debt/paid", headers=водитель["auth"]).status_code == 200
    return водитель


def test_водителя_предупреждают_до_отключения(client, ильшат):
    """Главное: человек узнаёт о риске ЗАРАНЕЕ, а не по факту закрытого такси."""
    _состарить_заявку(ильшат["id"], 2.5)          # доверие кончается через полдня

    with Session(engine) as s:
        declare_remind.remind_pending_declares(s)

    письма = _письма(ильшат["id"])
    assert письма, (
        "водитель перевёл деньги, подтверждения нет, завтра его отключат — и он об этом "
        "не знает. Узнает утром, когда такси уже не работает"
    )
    тексты = " ".join((n.body_ru or "") for n in письма)
    assert "поддержку" in тексты, (
        f"предупредили, но не сказали, что делать: {тексты[:200]}"
    )


def test_предупреждение_приходит_один_раз(client, ильшат):
    """Обратная сторона: каждую ночь одно и то же — спам, который перестают читать."""
    _состарить_заявку(ильшат["id"], 2.5)

    with Session(engine) as s:
        declare_remind.remind_pending_declares(s)
        сначала = len(_письма(ильшат["id"]))
        declare_remind.remind_pending_declares(s)      # робот прошёл ещё раз

    assert len(_письма(ильшат["id"])) == сначала, "водителю пишут одно и то же каждую ночь"


def test_свежую_заявку_не_дёргают(client, ильшат):
    """Обратная сторона: перевод заявлен час назад — тревожить человека не за что."""
    _состарить_заявку(ильшат["id"], 0.05)

    with Session(engine) as s:
        declare_remind.remind_pending_declares(s)

    assert not _письма(ильшат["id"]), (
        "человек нажал «Я оплатил» час назад и уже получил тревожное письмо"
    )


def test_срок_доверия_не_сдвинулся(client, ильшат):
    """Смысл всей правки: предупредить — не значит простить. Лазейка остаётся закрытой."""
    _состарить_заявку(ильшат["id"], 2.5)
    with Session(engine) as s:
        declare_remind.remind_pending_declares(s)

    _состарить_заявку(ильшат["id"], 4)            # доверие кончилось
    with Session(engine) as s:
        причина = debt_mod.taxi_block_reason(s, ильшат["id"])

    assert причина == "declare_stale", (
        f"предупреждение отменило срок — теперь можно жать кнопку вместо оплаты: {причина}"
    )


def test_попутка_у_него_работает(client, ильшат):
    """Контроль: долг закрывает такси, но не выкидывает человека из попутки."""
    _состарить_заявку(ильшат["id"], 4)

    with Session(engine) as s:
        assert debt_mod.taxi_block_reason(s, ильшат["id"]) == "declare_stale"

    ответ = client.post("/rides", headers=ильшат["auth"], json={
        "from_city": "Сибай", "to_city": "Уфа", "seats": 3, "price": 700,
        "depart_at": (utcnow() + timedelta(days=1)).isoformat(),
    })
    assert ответ.status_code == 200, (
        f"человека выкинули и из попутки — из-за неподтверждённого перевода: {ответ.text[:150]}"
    )


def test_ночной_робот_зовёт_эту_задачу(client, ильшат):
    """Задача бесполезна, если её никто не запускает — проверяем сам вызов."""
    _состарить_заявку(ильшат["id"], 2.5)

    with Session(engine) as s:
        сводка = taxi_worker.run_once(s)

    assert "declares_reminded" in сводка, (
        f"ночной робот не знает про горящие заявки об оплате: {sorted(сводка)}"
    )
    assert _письма(ильшат["id"]), "робот прогнался, а водителя никто не предупредил"


@pytest.fixture
def offline_reminder_delivery(monkeypatch):
    sent = []
    monkeypatch.setattr(services, "notify_admin_telegram", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(services, "_send_notification_push", lambda *_args, **_kwargs: None)

    def capture(_session, note, **_kwargs):
        with Session(engine) as reader:
            saved = reader.get(Notification, note.id)
            assert saved is not None
            sent.append((saved.user_id, saved.ref_id))

    monkeypatch.setattr(services, "send_recorded_notification", capture)
    return sent


def _warning_notes(driver_id: int) -> list[Notification]:
    return [n for n in _письма(driver_id) if n.ref_kind == "debt" and n.title_ru == "Перевод пока не подтверждён"]


def test_reminder_for_new_debt_keeps_old_mark(client, ильшат, offline_reminder_delivery):
    driver_id = ильшат["id"]
    _состарить_заявку(driver_id, 2.5)
    new_id = _долг(driver_id, amount_kop=12500)
    previous = utcnow() - timedelta(hours=2)
    with Session(engine) as session:
        old = session.exec(select(CommissionDebt).where(
            CommissionDebt.driver_id == driver_id, CommissionDebt.id != new_id,
        )).one()
        old_id = old.id
        old.declare_reminded_at = previous
        new = session.get(CommissionDebt, new_id)
        new.status = DebtStatus.pending
        new.paid_declared_at = utcnow() - timedelta(days=2.5)
        session.commit()
        assert declare_remind.remind_pending_declares(session, dry_run=True) == [driver_id]
        assert session.get(CommissionDebt, new_id).declare_reminded_at is None
        assert declare_remind.remind_pending_declares(session) == [driver_id]
        assert session.get(CommissionDebt, old_id).declare_reminded_at == previous
        assert session.get(CommissionDebt, new_id).declare_reminded_at is not None
        assert declare_remind.remind_pending_declares(session) == []

    notes = _warning_notes(driver_id)
    assert [n.ref_id for n in notes] == [new_id]
    assert "125 ₽" in notes[0].body_ru
    assert offline_reminder_delivery == [(driver_id, new_id)]


@pytest.mark.parametrize(("state", "days_forward"), [
    ("eligible", 30),
    ("already_reminded", 40),
    ("trust_exhausted", 50),
])
def test_reminder_follows_the_current_declaration(
    client, ильшат, monkeypatch, offline_reminder_delivery, state, days_forward,
):
    driver_id = ильшат["id"]
    # У общего тестового движка могут остаться заявки других водителей.
    first_warning = utcnow() + timedelta(days=days_forward)
    monkeypatch.setattr(declare_remind, "utcnow", lambda: first_warning)
    monkeypatch.setattr(declare_remind.settings, "debt_max_declares", 1 if state == "trust_exhausted" else 2)

    with Session(engine) as session:
        entry = session.exec(select(CommissionDebt).where(CommissionDebt.driver_id == driver_id)).one()
        debt_id, amount = entry.id, entry.amount_kop
        entry.paid_declared_at = first_warning - timedelta(days=debt_mod.DECLARE_TRUST_DAYS, hours=-12)
        session.commit()
        assert declare_remind.remind_pending_declares(session) == [driver_id]
        assert session.get(CommissionDebt, debt_id).declare_reminded_at == first_warning
        assert debt_mod.admin_reject(session, debt_id, expected_kop=amount) == amount

        redeclared_at = first_warning + timedelta(minutes=5)
        monkeypatch.setattr(debt_mod, "utcnow", lambda: redeclared_at)
        assert debt_mod.declare_paid(session, driver_id) == amount
        entry = session.get(CommissionDebt, debt_id)
        assert entry.paid_declared_at == redeclared_at
        assert entry.declare_reminded_at == first_warning
        if state == "already_reminded":
            entry.declare_reminded_at = redeclared_at
            session.commit()

        warning_at = redeclared_at + timedelta(days=debt_mod.DECLARE_TRUST_DAYS, hours=-12)
        monkeypatch.setattr(declare_remind, "utcnow", lambda: warning_at)
        planned = [driver_id] if state == "eligible" else []
        assert declare_remind.remind_pending_declares(session, dry_run=True) == planned
        assert declare_remind.remind_pending_declares(session) == planned
        mark = warning_at if state == "eligible" else (
            redeclared_at if state == "already_reminded" else first_warning
        )
        assert session.get(CommissionDebt, debt_id).declare_reminded_at == mark
        assert declare_remind.remind_pending_declares(session) == []

    count = 2 if state == "eligible" else 1
    assert [note.ref_id for note in _warning_notes(driver_id)] == [debt_id] * count
    assert offline_reminder_delivery == [(driver_id, debt_id)] * count


def test_failed_declaration_notice_leaves_reminder_unclaimed(client, ильшат, monkeypatch, offline_reminder_delivery):
    driver_id = ильшат["id"]
    _состарить_заявку(driver_id, 2.5)
    with Session(engine) as session:
        debt_id = session.exec(select(CommissionDebt.id).where(CommissionDebt.driver_id == driver_id)).one()
        def fail(_session, *_args, **_kwargs):
            raise RuntimeError("synthetic insertion failure")

        with monkeypatch.context() as patch:
            patch.setattr(services, "stage_notification", fail)
            assert declare_remind.remind_pending_declares(session) == []
        assert session.get(CommissionDebt, debt_id).declare_reminded_at is None
        assert _warning_notes(driver_id) == []
        assert offline_reminder_delivery == []
        assert declare_remind.remind_pending_declares(session) == [driver_id]

    assert [n.ref_id for n in _warning_notes(driver_id)] == [debt_id]
    assert offline_reminder_delivery == [(driver_id, debt_id)]


def test_declaration_storm_keeps_center_notice_without_push(client, ильшат, monkeypatch, offline_reminder_delivery):
    driver_id = ильшат["id"]
    _состарить_заявку(driver_id, 2.5)
    monkeypatch.setattr(services, "_notify_storm", lambda *_args: True)
    with Session(engine) as session:
        debt_id = session.exec(select(CommissionDebt.id).where(CommissionDebt.driver_id == driver_id)).one()
        assert declare_remind.remind_pending_declares(session) == [driver_id]
        assert session.get(CommissionDebt, debt_id).declare_reminded_at is not None
    assert [n.ref_id for n in _warning_notes(driver_id)] == [debt_id]
    assert offline_reminder_delivery == []


def test_two_declaration_workers_stage_one_notice(client, ильшат, monkeypatch, caplog, offline_reminder_delivery):
    driver_id = ильшат["id"]
    _состарить_заявку(driver_id, 2.5)
    staged = Event()
    attempted_lock = Event()
    commit_allowed = Event()
    stage = services.stage_notification

    def hold_after_stage(*args, **kwargs):
        note = stage(*args, **kwargs)
        if current_thread().name.startswith("declaration-first"):
            staged.set()
            assert commit_allowed.wait(timeout=10)
        return note

    def see_lock(_conn, _cursor, statement, _parameters, _context, _executemany):
        sql = statement.upper()
        if current_thread().name.startswith("declaration-second") and (
            "FOR UPDATE" in sql or sql.startswith("UPDATE COMMISSIONDEBT SET DECLARE_REMINDED_AT")
        ):
            attempted_lock.set()

    def run():
        with Session(engine) as session:
            return declare_remind.remind_pending_declares(session)

    monkeypatch.setattr(services, "stage_notification", hold_after_stage)
    event.listen(engine, "before_cursor_execute", see_lock)
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="declaration-first") as first, \
                ThreadPoolExecutor(max_workers=1, thread_name_prefix="declaration-second") as second:
            one = first.submit(run)
            try:
                assert staged.wait(timeout=5)
                two = second.submit(run)
                assert attempted_lock.wait(timeout=5)
                assert not two.done()
            finally:
                commit_allowed.set()
            assert one.result(timeout=10) == [driver_id]
            assert two.result(timeout=10) == []
    finally:
        event.remove(engine, "before_cursor_execute", see_lock)

    assert len(_warning_notes(driver_id)) == 1
    assert len(offline_reminder_delivery) == 1
    assert "не удалось записать напоминания" not in caplog.text
