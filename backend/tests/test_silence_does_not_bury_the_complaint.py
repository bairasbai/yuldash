"""Молчание обвинённого хоронило жалобу навсегда (волна 175).

Спор устроен так: человек жалуется, обвинённому уходит приглашение объясниться, дело ждёт
его версию — и только потом попадает к человеку-разбирающему.

Право на защиту тут правильное и сознательное: односторонний разбор в райцентре, где все знают
друг друга, ломает жизнь быстрее самой жалобы. Но у ожидания не было конца.

**Проба:** женщина пожаловалась на водителя — «вёл себя грубо, пугал». Тот просто не отвечает.
Через месяц дело всё ещё висит в «ждём объяснения»: админ не видит его в очереди разбора,
«Надёжность» водителя не меняется, заявительница ждёт решения, которого не будет.

Молчание оказалось лучшей стратегией для того, на кого пожаловались.

Теперь у ожидания есть срок: три дня. Не ответил — дело само уходит на разбор, с пометкой,
что версия второй стороны не поступила. Право на защиту не отнимается: объясниться можно
и на разборе, это прямо сказано в уведомлении. Просто молчание больше не останавливает дело.

Тот же класс, что волна 174: право человека не может зависеть от чужой кнопки. Там оно
запирало выход из сервиса, здесь — разбор жалобы.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import incident_escalate, services, taxi_worker
from app.db import engine
from app.models import Booking, BookingStatus, Incident, Notification, UserRole
from app.timeutil import utcnow

from test_api import _ride


@pytest.fixture
def жалоба(client, user_factory):
    """Женщина пожаловалась на водителя после поездки."""
    водитель = user_factory("ГрубыйВодитель", role=UserRole.driver)
    пассажирка = user_factory("ПожаловаласьПассажирка")
    ride_id = _ride(client, водитель, comment="ночью по трассе")
    bid = client.post("/bookings", headers=пассажирка["auth"],
                      json={"ride_id": ride_id, "seats": 1}).json()["id"]
    client.post(f"/bookings/{bid}/confirm", headers=водитель["auth"])
    with Session(engine) as s:
        b = s.get(Booking, bid)
        b.status = BookingStatus.done
        s.add(b)
        s.commit()
    дело = client.post("/incidents", headers=пассажирка["auth"], json={
        "respondent_id": водитель["id"], "type": "rude", "booking_id": bid,
        "description": "вёл себя грубо, пугал",
    }).json()
    return водитель, пассажирка, дело["id"]


def _состарить(iid: int, дней: int) -> None:
    with Session(engine) as s:
        inc = s.get(Incident, iid)
        inc.created_at = utcnow() - timedelta(days=дней)
        s.add(inc)
        s.commit()


def _статус(iid: int) -> str:
    with Session(engine) as s:
        return s.get(Incident, iid).status


def test_молчание_не_хоронит_жалобу(client, жалоба):
    """Главное: разбор начинается, даже если вторая сторона молчит."""
    _, _, iid = жалоба
    assert _статус(iid) == "awaiting_response", "дело должно ждать объяснения"
    _состарить(iid, incident_escalate.RESPONSE_DAYS + 1)

    with Session(engine) as s:
        incident_escalate.escalate_silent_incidents(s)

    assert _статус(iid) == "under_review", (
        "обвинённый молчит — и жалоба висит в ожидании навсегда: админ её не видит, "
        "«Надёжность» не меняется, а женщина ждёт разбора, которого не будет"
    )


def test_свежему_делу_дают_ответить(client, жалоба):
    """Обратная сторона: право на защиту — не формальность, человеку нужно время."""
    _, _, iid = жалоба
    _состарить(iid, 1)

    with Session(engine) as s:
        incident_escalate.escalate_silent_incidents(s)

    assert _статус(iid) == "awaiting_response", (
        "дело ушло на разбор через сутки: обвинённый мог быть в дороге или на вахте "
        "и просто не успел ответить"
    )


def _review_notices(session, incident_id):
    return session.exec(select(Notification).where(
        Notification.ref_kind == "incident", Notification.ref_id == incident_id,
        Notification.title_ru.in_(("Разбор начался", "Дело ушло на разбор")),
    ).order_by(Notification.id)).all()


def test_обе_стороны_узнают_о_переходе(client, жалоба):
    """Заявитель должен знать, что его услышали; обвинённый — что высказаться ещё можно."""
    водитель, пассажирка, iid = жалоба
    _состарить(iid, incident_escalate.RESPONSE_DAYS + 1)

    with Session(engine) as s:
        incident_escalate.escalate_silent_incidents(s)

    with Session(engine) as s:
        письма = _review_notices(s, iid)
    кому = {n.user_id for n in письма}
    assert len(письма) == 2 and кому == {водитель["id"], пассажирка["id"]}, (
        f"о начале разбора узнали не все: {кому}"
    )
    тексты = " ".join((n.body_ru or "") for n in письма)
    assert "объясниться" in тексты, (
        f"обвинённому не сказали, что высказаться ещё можно: {тексты[:200]}"
    )


def test_после_перехода_объясниться_ещё_можно(client, жалоба):
    """Смысл всей правки: молчание перестало останавливать дело, но защиту не отняло."""
    водитель, _, iid = жалоба
    _состарить(iid, incident_escalate.RESPONSE_DAYS + 1)
    with Session(engine) as s:
        incident_escalate.escalate_silent_incidents(s)

    ответ = client.post(f"/incidents/{iid}/respond", headers=водитель["auth"],
                        json={"text": "я не грубил, было недопонимание"})

    assert ответ.status_code == 200, (
        f"дело ушло на разбор — и обвинённый больше не может объясниться: {ответ.text[:150]}. "
        "Это уже не защита, а наказание за молчание"
    )


def test_разобранное_дело_робот_не_трогает(client, жалоба, user_factory):
    """Контроль: робот двигает только то, что действительно застряло."""
    _, _, iid = жалоба
    админ = user_factory("АдминРазбора175", role=UserRole.admin)
    client.post(f"/admin/incidents/{iid}/resolve", headers=админ["auth"],
                json={"resolution": "warning", "fault": "respondent"})
    _состарить(iid, 60)

    with Session(engine) as s:
        тронутые = incident_escalate.escalate_silent_incidents(s)

    assert iid not in тронутые, "робот трогает уже разобранное дело"


def test_ночной_робот_зовёт_эту_задачу(client, жалоба):
    """Задача бесполезна, если её никто не запускает — проверяем сам вызов."""
    _, _, iid = жалоба
    _состарить(iid, incident_escalate.RESPONSE_DAYS + 1)

    with Session(engine) as s:
        сводка = taxi_worker.run_once(s)

    assert "incidents_escalated" in сводка, (
        f"ночной робот не знает про молчащие жалобы: {sorted(сводка)}"
    )
    assert _статус(iid) == "under_review", "робот прогнался, а дело осталось в ожидании"

@pytest.mark.parametrize("failed_recipient_index", [1, 2])
def test_escalation_retries_the_entire_transition_after_a_write_failure(
    client, жалоба, monkeypatch, caplog, failed_recipient_index,
):
    driver, passenger, incident_id = жалоба
    _состарить(incident_id, incident_escalate.RESPONSE_DAYS + 1)
    with Session(engine) as session:
        incident = session.get(Incident, incident_id)
        incident.type = incident_escalate.CHILD_RESTRAINT_INCIDENT
        incident.child_restraint_revision = 4
        session.commit()

    stage = services.stage_notification
    staged = []
    pushed = []

    def stage_with_failure(session, *args, **kwargs):
        note = stage(session, *args, **kwargs)
        if (note.ref_id == incident_id and note.title_ru in ("Разбор начался", "Дело ушло на разбор")):
            staged.append(note.user_id)
            if len(staged) == failed_recipient_index:
                raise IntegrityError("synthetic failure", {"private": "QA_SYNTH_NOTICE_PRIVATE"}, RuntimeError())
            session.flush()
        return note

    def record_push(session, user_id, kind, title_ru, title_ba, body_ru, body_ba, ref_kind, ref_id, **kwargs):
        if ref_kind == "incident" and ref_id == incident_id:
            pushed.append((user_id, kind, title_ru))

    monkeypatch.setattr(services, "_send_notification_push", record_push)
    with monkeypatch.context() as fault:
        fault.setattr(services, "stage_notification", stage_with_failure)
        with Session(engine) as session:
            assert incident_id not in incident_escalate.escalate_silent_incidents(session)
    assert staged == [passenger["id"], driver["id"]][:failed_recipient_index]
    assert pushed == []
    assert "transaction failed" in caplog.text
    assert "QA_SYNTH_NOTICE_PRIVATE" not in caplog.text
    with Session(engine) as session:
        incident = session.get(Incident, incident_id)
        assert (incident.status, incident.child_restraint_revision) == ("awaiting_response", 4)
        assert _review_notices(session, incident_id) == []

    with Session(engine) as session:
        assert incident_id in incident_escalate.escalate_silent_incidents(session)
        assert incident_id not in incident_escalate.escalate_silent_incidents(session)
    assert pushed == [
        (passenger["id"], "safety", "Разбор начался"),
        (driver["id"], "safety", "Дело ушло на разбор"),
    ]
    with Session(engine) as session:
        incident = session.get(Incident, incident_id)
        assert (incident.status, incident.child_restraint_revision) == ("under_review", 5)
        notes = _review_notices(session, incident_id)
        assert [note.user_id for note in notes] == [passenger["id"], driver["id"]]
        assert all(note.title_ba and note.body_ba for note in notes)


@pytest.mark.parametrize("deleted_role", ["reporter_id", "respondent_id"])
def test_escalation_reaches_the_remaining_party(client, жалоба, monkeypatch, deleted_role):
    driver, passenger, incident_id = жалоба
    _состарить(incident_id, incident_escalate.RESPONSE_DAYS + 1)
    with Session(engine) as session:
        incident = session.get(Incident, incident_id)
        setattr(incident, deleted_role, None)
        session.commit()
    calls = []

    def send(session, note):
        if note.ref_id == incident_id:
            calls.append(note.user_id)

    monkeypatch.setattr(services, "send_recorded_notification", send)
    expected = driver["id"] if deleted_role == "reporter_id" else passenger["id"]
    with Session(engine) as session:
        assert incident_id in incident_escalate.escalate_silent_incidents(session)
        assert [notice.user_id for notice in _review_notices(session, incident_id)] == [expected]
    assert calls == [expected]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Requires independent PostgreSQL workers")
def test_escalation_two_workers_commit_once(client, жалоба, monkeypatch):
    driver, passenger, incident_id = жалоба
    _состарить(incident_id, incident_escalate.RESPONSE_DAYS + 1)
    both_selected = Barrier(2)

    class WorkerSession(Session):
        def exec(self, statement, *args, **kwargs):
            result = super().exec(statement, *args, **kwargs)
            if str(statement).startswith("SELECT incident.id"):
                ids = list(result.all())
                assert incident_id in ids
                both_selected.wait(timeout=10)
                return SimpleNamespace(all=lambda: ids)
            return result

    monkeypatch.setattr(services, "_send_notification_push", lambda *args, **kwargs: None)

    def run():
        with WorkerSession(engine) as session:
            return incident_escalate.escalate_silent_incidents(session)

    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(run) for _ in range(2)]
        assert sum(incident_id in worker.result(timeout=15) for worker in workers) == 1
    with Session(engine) as session:
        assert [note.user_id for note in _review_notices(session, incident_id)] == [passenger["id"], driver["id"]]
