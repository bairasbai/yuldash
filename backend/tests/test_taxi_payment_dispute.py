from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.db import engine
from app.models import (CommissionDebt, Incident, InstantOrder, InstantOrderStatus, LedgerEntry,
                        Notification, UserRole)
from app.timeutil import utcnow


@pytest.fixture
def trip(user_factory):
    passenger = user_factory("Заказчик")
    driver = user_factory("Водитель", role=UserRole.driver)
    admin = user_factory("Поддержка", role=UserRole.admin)
    with Session(engine) as session:
        order = InstantOrder(passenger_id=passenger["id"], driver_id=driver["id"],
                             status=InstantOrderStatus.done, done_at=utcnow(), payment_method="sbp",
                             from_lat=52.6, from_lng=58.6, to_lat=52.7, to_lng=58.7,
                             from_text="Начало", to_text="Конец", price_estimate=300, price_final=300)
        session.add(order)
        session.commit()
        return order.id, passenger, driver, admin


def _body(oid, other, text):
    return {"order_id": oid, "respondent_id": other["id"], "type": "taxi_payment_dispute",
            "description": text}


def _race(first, second):
    barrier = Barrier(2)

    def run(command):
        barrier.wait(10)
        return command()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(run, first), pool.submit(run, second)
        return a.result(timeout=30), b.result(timeout=30)


def _notices(case_id):
    with Session(engine) as session:
        return list(session.exec(select(Notification.id).where(
            Notification.ref_kind == "incident", Notification.ref_id == case_id,
        ).order_by(Notification.id)))


def test_both_open_at_once_then_recover_after_resolution_without_changing_receipts(client, trip, caplog):
    oid, passenger, driver, admin = trip
    url = f"/instant/orders/{oid}"
    summary = url + "/payment-dispute"
    assert client.get(summary, headers=driver["auth"]).json() == {"id": None, "status": None}
    receipts = [client.get(url + "/receipt", headers=u["auth"]) for u in (driver, passenger)]
    assert all(r.status_code == 200 for r in receipts)

    def submit(actor, other, text):
        return client.post("/incidents", headers=actor["auth"], json=_body(oid, other, text))

    first, second = _race(lambda: submit(passenger, driver, "Перевёл"), lambda: submit(driver, passenger, "Не вижу"))
    assert (first.status_code, second.status_code) == (200, 200), (first.text, second.text)
    cid = first.json()["id"]
    assert second.json()["id"] == cid
    assert len(_notices(cid)) == 2
    for user in (passenger, driver):
        assert client.get(summary, headers=user["auth"]).json() == {"id": cid, "status": "under_review"}
        case = client.get(f"/incidents/{cid}", headers=user["auth"]).json()
        assert {case["description"], case["respondent_statement"]} == {"Перевёл", "Не вижу"}
        assert cid in {row["id"] for row in client.get("/incidents/mine", headers=user["auth"]).json()}
    assert cid in {row["id"] for row in client.get("/admin/incidents", headers=admin["auth"]).json()}
    resolution = {"resolution": "none", "fault": "unclear", "note": "Стороны сверили расчёт"}
    resolve = f"/admin/incidents/{cid}/resolve"
    with caplog.at_level("INFO", logger="yuldash"):
        result = client.post(resolve, headers=admin["auth"], json=resolution)
        assert result.status_code == 200 and result.json()["resolution_note"] == resolution["note"]
        notices = _notices(cid)
        assert len(notices) == 4
        assert client.post(resolve, headers=admin["auth"], json=resolution).json() == result.json()
        assert client.post(resolve, headers=admin["auth"], json=dict(resolution, note="Другое")).status_code == 409
    traces = [r.getMessage() for r in caplog.records if "[ADMIN]" in r.getMessage() and "incident.resolve" in r.getMessage()]
    assert len(traces) == 1
    assert submit(passenger, driver, "Перевёл").json()["id"] == cid
    assert submit(driver, passenger, "Не вижу").json()["id"] == cid
    assert submit(passenger, driver, "Иная версия").status_code == 409
    assert submit(driver, passenger, "Иная версия").status_code == 409
    assert _notices(cid) == notices
    for user, before in zip((driver, passenger), receipts):
        assert client.get(summary, headers=user["auth"]).json() == {"id": cid, "status": "resolved"}
        assert client.get(url + "/receipt", headers=user["auth"]).json() == before.json()
    with Session(engine) as session:
        stored = session.get(Incident, cid)
        assert (stored.resolved_by, stored.compensation_kop) == (admin["id"], 0)
        assert not session.get(InstantOrder, oid).paid
        assert session.exec(select(CommissionDebt).where(CommissionDebt.order_id == oid)).first() is None
        assert session.exec(select(LedgerEntry).where(LedgerEntry.order_id == oid)).first() is None
        session.add(Incident(order_id=oid, type="non_payment"))
        session.add(Incident(order_id=oid, type="overcharge"))
        session.commit()
        session.add(Incident(order_id=oid, type="taxi_payment_dispute"))
        with pytest.raises(IntegrityError):
            session.commit()


def test_answer_and_support_decision_are_serialized_without_reopening(client, trip):
    oid, passenger, driver, admin = trip
    body = _body(oid, passenger, "Нет перевода")
    opened = client.post("/incidents", headers=driver["auth"], json=body).json()
    cid = opened["id"]
    assert opened["status"] == "awaiting_response" and opened["reporter_role"] == "driver"

    def answer():
        return client.post(f"/incidents/{cid}/respond", headers=passenger["auth"], json={"statement": "Отправил"})

    def decide():
        return client.post(f"/admin/incidents/{cid}/resolve", headers=admin["auth"],
                           json={"note": "Проверено", "resolution": "dismissed"})

    reply, decision = _race(answer, decide)
    assert decision.status_code == 200 and reply.status_code in (200, 409)
    case = client.get(f"/incidents/{cid}", headers=passenger["auth"]).json()
    assert case["status"] == "resolved"
    assert case["respondent_statement"] == ("Отправил" if reply.status_code == 200 else "")
    assert case["respondent_statement"] == decision.json()["respondent_statement"]
    notices = _notices(cid)
    assert answer().status_code == reply.status_code
    assert client.post("/incidents", headers=passenger["auth"],
                       json=_body(oid, driver, "Отправил")).status_code == reply.status_code
    assert _notices(cid) == notices


def test_only_order_participants_and_text_no_general_penalties_or_new_evidence(client, trip, user_factory):
    oid, passenger, driver, admin = trip
    outsider = user_factory("Посторонний")
    url = f"/instant/orders/{oid}"
    body = _body(oid, driver, "Расчёт")
    for extra in ({"booking_id": 2}, {"parcel_id": 1}, {"order_id": None}, {"description": "  "},
                  {"evidence_urls": ["/secure/evidence/bank.jpg"]}):
        assert client.post("/incidents", headers=passenger["auth"], json={**body, **extra}).status_code == 422
    for other in (passenger, outsider):
        assert client.post("/incidents", headers=passenger["auth"],
                           json=_body(oid, other, "Расчёт")).status_code == 400
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.status = InstantOrderStatus.onboard
        session.commit()
        assert client.post("/incidents", headers=passenger["auth"], json=body).status_code == 409
        assert client.get(url + "/payment-dispute", headers=driver["auth"]).status_code == 409
        order.status = InstantOrderStatus.done
        session.commit()
    cid = client.post("/incidents", headers=passenger["auth"], json=body).json()["id"]
    path = f"/incidents/{cid}"
    assert client.get(path, headers=outsider["auth"]).status_code == 403
    assert client.get("/incidents/mine", headers=outsider["auth"]).json() == []
    assert client.post("/incidents", headers=outsider["auth"], json=body).status_code == 403
    for endpoint in ("/receipt", "/payment-dispute"):
        assert client.get(url + endpoint, headers=outsider["auth"]).status_code == 403
    assert client.post(path + "/respond", headers=driver["auth"],
                       json={"statement": "Фото", "evidence_urls": ["/secure/evidence/bank.jpg"]}).status_code == 422
    assert client.post(path + "/withdraw", headers=passenger["auth"]).status_code == 409
    assert client.post(path + "/appeal", headers=driver["auth"], json={"text": "Нет"}).status_code == 409
    resolve = "/admin" + path + "/resolve"
    assert client.post(resolve, headers=driver["auth"], json={"note": "Да"}).status_code == 403
    for extra in ({"note": " "}, {"compensation_kop": 1}, {"strike": True}, {"fault": "respondent"},
                  {"resolution": "ban"}, {"shield": True}, {"exclude_rating": True}, {"suspend_days": 1}):
        assert client.post(resolve, headers=admin["auth"], json={"note": "Да", **extra}).status_code == 422
    assert client.get(path, headers=passenger["auth"]).json()["status"] == "awaiting_response"
