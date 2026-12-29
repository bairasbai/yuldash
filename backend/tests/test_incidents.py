"""Система «Справедливость»: инциденты (двусторонний разбор) + лестница наказаний.

Покрываем жизненный цикл (подача → объяснение → решение), права сторон, анти-абуз (нельзя на
себя / не участника / без общей поездки), лестницу (3 страйка → пауза + гейт действий), апелляцию,
мир, идемпотентность решения, щит рейтинга (снятие оценки-мести).
"""
import pytest
from app import antifraud, instant_service, ride_control_call
from app.db import engine
from app.errors import herr
from app.models import Booking, BookingStatus, Incident, Notification, Rating, Ride, TextFlag, UserRole
from app.routers import incidents
from app.services import user_rating
from app.timeutil import utcnow
from sqlmodel import Session, select


def _booking(passenger_id, driver_id, status=BookingStatus.done):
    with Session(engine) as s:
        ride = Ride(driver_id=driver_id, from_city="A", to_city="B", depart_at=utcnow())
        s.add(ride); s.commit(); s.refresh(ride)
        b = Booking(ride_id=ride.id, passenger_id=passenger_id, status=status)
        s.add(b); s.commit(); s.refresh(b)
        return b.id


def _file(client, reporter, respondent_id, type="rude", booking_id=None, **extra):
    body = {"respondent_id": respondent_id, "type": type, "booking_id": booking_id, **extra}
    return client.post("/incidents", headers=reporter["auth"], json=body)


def test_full_lifecycle_strike(client, user_factory):
    drv = user_factory("IncDrv", role=UserRole.driver); pax = user_factory("IncPax")
    admin = user_factory("IncAdmin", role=UserRole.admin)
    bid = _booking(pax["id"], drv["id"])
    r = _file(client, pax, drv["id"], booking_id=bid, description="грубил")
    assert r.status_code == 200
    inc = r.json()
    assert inc["status"] == "awaiting_response" and inc["my_role"] == "reporter" and inc["other_name"]
    iid = inc["id"]
    r2 = client.post(f"/incidents/{iid}/respond", headers=drv["auth"], json={"statement": "не грубил"})
    assert r2.status_code == 200 and r2.json()["status"] == "under_review"
    r3 = client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"],
                     json={"resolution": "strike", "fault": "respondent", "note": "подтверждено"})
    assert r3.status_code == 200 and r3.json()["status"] == "resolved"
    st = client.get("/me/standing", headers=drv["auth"]).json()
    assert st["strikes"] == 1 and st["standing"] == "warned"


def test_cannot_report_self(client, user_factory):
    u = user_factory("SelfRep")
    assert _file(client, u, u["id"]).status_code == 400


def test_unknown_type(client, user_factory):
    pax = user_factory("UtPax"); drv = user_factory("UtDrv", role=UserRole.driver)
    bid = _booking(pax["id"], drv["id"])
    assert _file(client, pax, drv["id"], type="nonsense", booking_id=bid).status_code == 400


def test_respondent_must_be_in_booking(client, user_factory):
    pax = user_factory("NpPax"); drv = user_factory("NpDrv", role=UserRole.driver); other = user_factory("NpOther")
    bid = _booking(pax["id"], drv["id"])
    assert _file(client, pax, other["id"], booking_id=bid).status_code == 400


def test_non_severe_needs_booking(client, user_factory):
    pax = user_factory("NbPax"); drv = user_factory("NbDrv", role=UserRole.driver)
    assert _file(client, pax, drv["id"], type="rude", booking_id=None).status_code == 400


def test_severe_without_booking_allowed(client, user_factory):
    pax = user_factory("SvPax"); drv = user_factory("SvDrv", role=UserRole.driver)
    r = _file(client, pax, drv["id"], type="harassment", booking_id=None)
    assert r.status_code == 200 and r.json()["severe"] is True and r.json()["status"] == "under_review"


def test_respond_only_by_respondent(client, user_factory):
    pax = user_factory("RoPax"); drv = user_factory("RoDrv", role=UserRole.driver)
    bid = _booking(pax["id"], drv["id"])
    iid = _file(client, pax, drv["id"], booking_id=bid).json()["id"]
    assert client.post(f"/incidents/{iid}/respond", headers=pax["auth"], json={"statement": "x"}).status_code == 403



@pytest.mark.parametrize("control_call", [False, True], ids=["ordinary", "control_call"])
def test_moderation_records_only_saved_incident_replies(client, user_factory, monkeypatch, control_call):
    driver = user_factory("Reply driver", role=UserRole.driver)
    passenger = user_factory("Reply passenger")
    booking_id = _booking(passenger["id"], driver["id"])
    created = _file(client, passenger, driver["id"], booking_id=booking_id, description="Тестовый спор")
    assert created.status_code == 200
    incident_id = created.json()["id"]
    existing_evidence = "/media/fixture-previous-evidence.jpg"
    with Session(engine) as session:
        incident = session.get(Incident, incident_id)
        assert incident is not None
        incident.respondent_statement = "Сохранённое объяснение"
        incident.respondent_evidence_urls = existing_evidence
        incident.responded_at = utcnow()
        incident.status = "under_review"
        if control_call:
            incident.type = ride_control_call.REVIEW
        session.add(incident)
        session.commit()

    def snapshot():
        with Session(engine) as session:
            incident = session.get(Incident, incident_id)
            assert incident is not None
            flags = session.exec(select(TextFlag).where(
                TextFlag.place == "incident_reply", TextFlag.ref_id == incident_id,
            )).all()
            notices = session.exec(select(Notification.id).where(
                Notification.user_id == passenger["id"], Notification.ref_kind == "incident",
                Notification.ref_id == incident_id,
            )).all()
            response = (
                incident.respondent_statement, incident.respondent_evidence_urls, incident.responded_at,
                incident.updated_at, incident.status, incident.control_call_review_revision,
            )
            return response, [(row.user_id, row.kind) for row in flags], notices

    redis_flags = []
    monkeypatch.setattr(instant_service, "_redis", lambda: None)
    monkeypatch.setattr(antifraud, "count_text_flag", lambda _, user_id, kind: redis_flags.append((user_id, kind)))
    statement = "скажи код из смс"
    assert antifraud.moderate_text(statement) == antifraud.MESSAGE_FLAG_WARN
    expected_flag = (driver["id"], antifraud.MESSAGE_FLAG_WARN)
    original, original_flags, original_notices = snapshot()
    assert original_flags == []

    def reject_attachment(urls, user_id, *, already):
        assert urls == ["/media/fixture-invalid-evidence.jpg"]
        assert user_id == driver["id"]
        assert already == existing_evidence
        raise herr(403, "Файл отклонён", "Файл кире ҡағылды")

    url = f"/incidents/{incident_id}/respond"
    with monkeypatch.context() as rejected_evidence:
        rejected_evidence.setattr(incidents, "guard_own_evidence", reject_attachment)
        rejected = client.post(url, headers=driver["auth"], json={
            "statement": statement, "evidence_urls": ["/media/fixture-invalid-evidence.jpg"],
        })
    assert rejected.status_code == 403
    assert snapshot() == (original, original_flags, original_notices)
    assert redis_flags == []

    body = {"statement": statement}
    if control_call:
        body["evidence_urls"] = []
    saved = client.post(url, headers=driver["auth"], json=body)
    assert saved.status_code == 200
    response, flags, notices = snapshot()
    expected_evidence = "" if control_call else existing_evidence
    assert response[0:2] == (statement, expected_evidence)
    assert response[4:6] == ("under_review", original[5] + int(control_call))
    assert flags == redis_flags == [expected_flag]
    assert len(notices) == len(original_notices) + 1


def test_resolve_admin_only(client, user_factory):
    pax = user_factory("RaPax"); drv = user_factory("RaDrv", role=UserRole.driver)
    bid = _booking(pax["id"], drv["id"])
    iid = _file(client, pax, drv["id"], booking_id=bid).json()["id"]
    assert client.post(f"/admin/incidents/{iid}/resolve", headers=pax["auth"], json={"resolution": "strike"}).status_code == 403


def test_withdraw_closes_without_strike(client, user_factory):
    pax = user_factory("WdPax"); drv = user_factory("WdDrv", role=UserRole.driver)
    bid = _booking(pax["id"], drv["id"])
    iid = _file(client, pax, drv["id"], booking_id=bid).json()["id"]
    r = client.post(f"/incidents/{iid}/withdraw", headers=pax["auth"])
    assert r.status_code == 200 and r.json()["status"] == "closed" and r.json()["resolution"] == "mutual_resolved"
    assert client.get("/me/standing", headers=drv["auth"]).json()["strikes"] == 0


def test_three_strikes_suspend_actions_but_allow_filing_about_own_trip(client, user_factory):
    drv = user_factory("EsDrv", role=UserRole.driver)
    admin = user_factory("EsAdmin", role=UserRole.admin)
    for i in range(3):
        pax = user_factory(f"EsPax{i}")
        bid = _booking(pax["id"], drv["id"])
        filed = _file(client, pax, drv["id"], booking_id=bid)
        assert filed.status_code == 200, filed.text
        iid = filed.json()["id"]
        resolved = client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"],
                               json={"resolution": "strike", "fault": "respondent"})
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["status"] == "resolved"

    response = client.get("/me/standing", headers=drv["auth"])
    assert response.status_code == 200, response.text
    standing = response.json()
    assert standing["strikes"] == 3
    assert standing["standing"] == "suspended"
    assert standing["can_act"] is False

    # В своей поездке право обратиться за разбором сохраняется и на паузе.
    passenger = user_factory("EsPaxX")
    booking_id = _booking(passenger["id"], drv["id"])
    complaint = _file(client, drv, passenger["id"], booking_id=booking_id)
    assert complaint.status_code == 200, complaint.text
    assert complaint.json()["booking_id"] == booking_id
    assert complaint.json()["my_role"] == "reporter"


def test_appeal_moves_to_appealed(client, user_factory):
    pax = user_factory("ApPax"); drv = user_factory("ApDrv", role=UserRole.driver); admin = user_factory("ApAdmin", role=UserRole.admin)
    bid = _booking(pax["id"], drv["id"])
    iid = _file(client, pax, drv["id"], booking_id=bid).json()["id"]
    client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"], json={"resolution": "strike", "fault": "respondent"})
    r = client.post(f"/incidents/{iid}/appeal", headers=drv["auth"], json={"text": "несправедливо"})
    assert r.status_code == 200 and r.json()["status"] == "appealed" and r.json()["appeal_status"] == "requested"


def test_resolve_twice_conflicts(client, user_factory):
    pax = user_factory("R2Pax"); drv = user_factory("R2Drv", role=UserRole.driver); admin = user_factory("R2Admin", role=UserRole.admin)
    bid = _booking(pax["id"], drv["id"])
    iid = _file(client, pax, drv["id"], booking_id=bid).json()["id"]
    assert client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"], json={"resolution": "warning"}).status_code == 200
    assert client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"], json={"resolution": "strike"}).status_code == 409


def test_resolve_exclude_rating_shields_target(client, user_factory):
    pax = user_factory("ShPax"); drv = user_factory("ShDrv", role=UserRole.driver); admin = user_factory("ShAdmin", role=UserRole.admin)
    bid = _booking(pax["id"], drv["id"])
    with Session(engine) as s:
        s.add(Rating(booking_id=bid, rater_id=pax["id"], ratee_id=drv["id"], stars=1))   # месть-единица
        s.commit()
    with Session(engine) as s:
        assert user_rating(s, drv["id"])[1] == 1
    iid = _file(client, pax, drv["id"], booking_id=bid).json()["id"]
    client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"],
                json={"resolution": "dismissed", "fault": "reporter", "exclude_rating": True})
    with Session(engine) as s:
        assert user_rating(s, drv["id"])[1] == 0   # оценка-месть снята из среднего (щит рейтинга)
