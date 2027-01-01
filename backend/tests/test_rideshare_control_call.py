from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import meeting_points, visibility
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Incident, Notification, Ride, UserRole
from app.routers import bookings, ride_reschedule, rides
from test_segment_seats import _pax, _state


@pytest.fixture
def clock(monkeypatch, user_factory):
    seed = user_factory("Дата контрольного звонка")
    now = [datetime(2090, 5, 2, 7) - timedelta(days=seed["id"] * 40)]
    for module in (bookings, rides, ride_reschedule):
        monkeypatch.setattr(module, "utcnow", lambda: now[0])
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", True)
    return now


def fixture(user_factory, clock, *, stop=False):
    driver = _pax(user_factory, "Водитель контрольного звонка", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир контрольного звонка")
    with Session(engine) as session:
        ride = Ride(driver_id=driver["id"], from_city="Сибай", to_city="Акъяр", depart_at=clock[0],
                    waypoints="Ургаза" if stop else "", stop_boarding_minutes_json="[25]" if stop else "",
                    seats_total=2, seats_left=1, price=500)
        session.add(ride)
        session.flush()
        booking = Booking(ride_id=ride.id, passenger_id=passenger["id"], status=BookingStatus.confirmed,
                          confirmed_at=clock[0] - timedelta(hours=1), pickup_stop="Ургаза" if stop else "",
                          price=500, pay_amount=500)
        session.add(booking)
        session.flush()
        rid, bid = ride.id, booking.id
        session.commit()
    return driver, passenger, rid, bid


def confirm(client, actor, bid, epoch=0):
    return client.post(f"/bookings/{bid}/control-call", headers=actor["auth"], json={"epoch": epoch})


def show_terms(client, driver, bid):
    r = client.get(f"/bookings/{bid}/role", headers=driver["auth"])
    assert r.status_code == 200, r.text
    return r.json()


def no_show(client, driver, bid, *, cancel=False):
    path = f"/bookings/{bid}/" + ("cancel" if cancel else "no-show")
    return client.post(path, headers=driver["auth"], json={"reason": "no_show"} if cancel else {})


def count_notices(passenger, bid):
    with Session(engine) as session:
        return len(session.exec(select(Notification.id).where(
            Notification.user_id == passenger["id"], Notification.ref_kind == "booking", Notification.ref_id == bid,
            Notification.title_ru == "Водитель ждёт у места посадки",
        )).all())


@pytest.mark.parametrize("blocked_by_driver", [False, True])
def test_block_hides_guardian_on_confirmed_booking_replay(client, user_factory, clock, blocked_by_driver):
    driver, passenger, rid, bid = fixture(user_factory, clock, stop=True)
    adult = {"minor_guardian_name": "Тестовый взрослый", "minor_guardian_phone": "+70000000000"}
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.minor_passenger = True
        booking.minor_guardian_name = adult["minor_guardian_name"]
        booking.minor_guardian_phone = adult["minor_guardian_phone"]
        booking.meet_note = "Тестовая точка посадки"
        session.commit()

    legacy = f"/bookings/{bid}/confirm"
    keyed = f"/bookings/{bid}/commands/v1/confirm"
    headers = {**driver["auth"], "Idempotency-Key": f"cmd1_{uuid4().hex}"}
    for path, auth in ((legacy, driver["auth"]), (keyed, headers)):
        response = client.post(path, headers=auth)
        assert response.status_code == 200
        dto = response.json()
        assert {field: dto[field] for field in adult} == adult

    details_path = f"/bookings/{bid}/details"
    visible = client.get(details_path, headers=driver["auth"])
    assert visible.status_code == 200
    details = visible.json()
    assert {field: details[field] for field in adult} == adult
    assert details["passenger_phone"] == ""

    blocker, other = (driver, passenger) if blocked_by_driver else (passenger, driver)
    assert client.post("/blocks", headers=blocker["auth"], json={"blocked_user_id": other["id"]}).status_code == 200

    replay = client.post(legacy, headers=driver["auth"])
    assert replay.status_code == 200
    dto = replay.json()
    assert (dto["id"], dto["status"]) == (bid, "confirmed")
    assert (dto["pickup_stop"], dto["pickup_note"]) == ("Ургаза", "Тестовая точка посадки")
    assert dto["minor_guardian_name"] == dto["minor_guardian_phone"] == ""

    assert client.post(keyed, headers=headers).status_code == 403
    blocked = client.get(details_path, headers=driver["auth"])
    assert blocked.status_code == 200
    details = blocked.json()
    assert (details["booking_id"], details["status"], details["pickup_stop"]) == (bid, "confirmed", "Ургаза")
    assert details["minor_guardian_name"] == details["minor_guardian_phone"] == details["passenger_phone"] == ""
    with Session(engine) as session:
        booking, ride = session.get(Booking, bid), session.get(Ride, rid)
        own = meeting_points.booking_public_dto(session, booking, ride, passenger["id"])
        assert {field: own[field] for field in adult} == adult


@pytest.mark.parametrize("block_by_driver", [False, True])
def test_contact_rechecks_current_booking_and_block_before_dial(client, user_factory, clock, block_by_driver):
    driver, passenger, _, bid = fixture(user_factory, clock)
    adult_number = "+79990003344"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.minor_passenger = True
        booking.minor_guardian_phone = adult_number
        session.commit()

    url = f"/bookings/{bid}/control-call/contact"
    epoch = show_terms(client, driver, bid)["control_call_epoch"]
    allowed = client.get(url, headers=driver["auth"], params={"epoch": epoch})
    assert allowed.status_code == 200, allowed.text
    assert allowed.json() == {"number": adult_number, "guardian": True}
    assert allowed.headers["cache-control"] == "no-store"
    assert client.get(url, headers=passenger["auth"], params={"epoch": epoch}).status_code == 403
    stale = client.get(url, headers=driver["auth"], params={"epoch": epoch + 1})
    assert (stale.status_code, stale.json()["detail"]["code"]) == (409, "control_call_stale")
    assert adult_number not in stale.text

    blocker, other = (driver, passenger) if block_by_driver else (passenger, driver)
    assert client.post("/blocks", headers=blocker["auth"], json={"blocked_user_id": other["id"]}).status_code == 200
    assert show_terms(client, driver, bid)["control_call_epoch"] == epoch
    blocked = client.get(url, headers=driver["auth"], params={"epoch": epoch})
    assert (blocked.status_code, blocked.json()["detail"]["code"]) == (409, "control_call_contact_unavailable")
    assert adult_number not in blocked.text
    assert count_notices(passenger, bid) == 0


@pytest.mark.parametrize("cancel", [False, True])
def test_requires_call_then_exact_ten_minutes_even_after_switch_off(client, user_factory, clock, monkeypatch, cancel):
    driver, passenger, rid, bid = fixture(user_factory, clock)
    assert confirm(client, passenger, bid).status_code == 403
    assert "control_call_required" not in show_terms(client, passenger, bid)
    assert show_terms(client, driver, bid)["control_call_required"]
    early = no_show(client, driver, bid, cancel=cancel)
    assert (early.status_code, early.json()["detail"]["code"]) == (409, "control_call_required")
    first = confirm(client, driver, bid)
    assert first.status_code == 200, first.text
    deadline = first.json()["no_show_at"]
    assert first.json()["no_show_wait_sec"] == 600
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", False)
    clock[0] += timedelta(seconds=599)
    active_terms = show_terms(client, driver, bid)
    assert active_terms["control_call_started"] is True and active_terms["no_show_wait_sec"] == 1
    replay = confirm(client, driver, bid)
    assert (replay.json()["no_show_at"], replay.json()["no_show_wait_sec"]) == (deadline, 1)
    assert count_notices(passenger, bid) == 1
    early = no_show(client, driver, bid, cancel=cancel)
    assert (early.status_code, early.json()["detail"]["code"]) == (409, "no_show_too_early")
    clock[0] += timedelta(seconds=1)
    absent = no_show(client, driver, bid, cancel=cancel)
    assert absent.status_code == 200, absent.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.cancelled and booking.no_show and booking.cancel_reason == "no_show"
    assert _state(rid)[1] == 2


def test_planned_stop_and_arriving_are_required_without_extending_private_window(client, user_factory, clock):
    driver, _, rid, bid = fixture(user_factory, clock, stop=True)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        expected_geo_end = visibility.pre_boarding_until(booking, ride)
    refused = confirm(client, driver, bid)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "no_show_needs_arriving")
    planned = clock[0] + timedelta(minutes=25)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.arriving_at = planned - timedelta(minutes=1)
        session.add(booking)
        session.commit()
    clock[0] = planned - timedelta(seconds=1)
    too_early = confirm(client, driver, bid)
    assert (too_early.status_code, too_early.json()["detail"]["code"]) == (409, "control_call_too_early")
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        expected_geo_end = visibility.pre_boarding_until(booking, ride)
    clock[0] = planned
    started = confirm(client, driver, bid)
    assert started.status_code == 200, started.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        assert visibility.pre_boarding_until(booking, ride) == expected_geo_end
        assert booking.arriving_at == planned - timedelta(minutes=1)


def test_minor_reschedule_invalidates_the_old_attempt_and_wait(client, user_factory, clock, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    driver, _, rid, bid = fixture(user_factory, clock)
    assert confirm(client, driver, bid).status_code == 200
    reschedule = client.post(f"/rides/{rid}/reschedule", headers=driver["auth"], json={
        "depart_at": (clock[0] + timedelta(minutes=20)).replace(tzinfo=timezone.utc).isoformat(),
        "expected_terms_version": _state(rid)[3],
    })
    assert reschedule.status_code == 200, reschedule.text
    old_call = confirm(client, driver, bid)
    assert (old_call.status_code, old_call.json()["detail"]["code"]) == (409, "control_call_stale")
    current = show_terms(client, driver, bid)
    assert current["control_call_epoch"] == 1 and not current["control_call_started"]
    assert current["control_call_wait_sec"] == 1200


def test_active_wait_cannot_be_skipped_by_finishing_or_departing(client, user_factory, clock, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver, _, rid, bid = fixture(user_factory, clock)
    assert confirm(client, driver, bid).status_code == 200
    for path, body in [(f"/rides/{rid}/depart", {}), (f"/rides/{rid}/complete", {}),
                       (f"/bookings/{bid}/driver-status", {"status": "done"})]:
        result = client.post(path, headers=driver["auth"], json=body)
        assert (result.status_code, result.json()["detail"]["code"]) == (409, "control_call_unresolved"), result.text
    boarded = client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json={"status": "boarded"})
    assert boarded.status_code == 200, boarded.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.onboard and booking.control_call_at is None and booking.control_call_epoch == 1
    assert no_show(client, driver, bid).status_code == 409


def test_duplicate_call_attempts_share_one_clock_and_notification_on_postgres(client, user_factory, clock):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    driver, passenger, _, bid = fixture(user_factory, clock)
    gate = Barrier(2, timeout=8)

    def attempt():
        gate.wait()
        return confirm(client, driver, bid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(attempt), pool.submit(attempt)
        r1, r2 = a.result(timeout=12), b.result(timeout=12)
    assert r1.status_code == r2.status_code == 200, (r1.text, r2.text)
    assert r1.json()["no_show_at"] == r2.json()["no_show_at"]
    assert count_notices(passenger, bid) == 1


@pytest.mark.parametrize("change", ["boarded", "rescheduled"])
def test_call_racing_state_change_cannot_reopen_the_old_wait(client, user_factory, clock, monkeypatch, change):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    driver, passenger, rid, bid = fixture(user_factory, clock)
    terms_version = _state(rid)[3]
    gate = Barrier(2, timeout=8)

    def attempt():
        gate.wait()
        return confirm(client, driver, bid)

    def change_booking():
        gate.wait()
        if change == "boarded":
            return client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json={"status": "boarded"})
        return client.post(f"/rides/{rid}/reschedule", headers=driver["auth"], json={
            "depart_at": (clock[0] + timedelta(minutes=20)).replace(tzinfo=timezone.utc).isoformat(),
            "expected_terms_version": terms_version,
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        call, state = pool.submit(attempt), pool.submit(change_booking)
        result, applied = call.result(timeout=12), state.result(timeout=12)

    assert applied.status_code == 200, applied.text
    assert result.status_code in (200, 409), result.text
    assert count_notices(passenger, bid) == int(result.status_code == 200)
    assert confirm(client, driver, bid).status_code == 409
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == (BookingStatus.onboard if change == "boarded" else BookingStatus.confirmed)
        assert booking.control_call_at is None and booking.control_call_epoch == 1


def test_switch_off_uses_the_previous_policy_for_a_new_attempt(client, user_factory, clock, monkeypatch):
    driver, _, _, bid = fixture(user_factory, clock)
    assert client.get("/safety/policy").json()["control_call_wait_min"] == 10
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", False)
    assert "control_call_wait_min" not in client.get("/safety/policy").json()
    assert "control_call_required" not in show_terms(client, driver, bid)
    assert confirm(client, driver, bid).status_code == 409
    clock[0] += timedelta(minutes=5)
    assert no_show(client, driver, bid).status_code == 200


def reconcile(client, actor, bid, continued=False, epoch=0):
    return client.post(f"/bookings/{bid}/control-call/reconciliation", headers=actor["auth"],
                       json={"epoch": epoch, "continued": continued})


def test_offline_call_holds_seat_until_review_and_others_finish(client, user_factory, clock, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver, passenger, rid, bid = fixture(user_factory, clock)
    other = _pax(user_factory, "Другой пассажир")
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        ride.seats_left = 0
        second = Booking(ride_id=rid, passenger_id=other["id"], status=BookingStatus.onboard)
        session.add(second)
        session.flush()
        second_id = second.id
        session.commit()
    assert reconcile(client, passenger, bid).status_code == 403
    assert reconcile(client, driver, bid, epoch=1).status_code == 409
    assert reconcile(client, driver, bid).json() == {"state": "pending", "continued": False}
    assert confirm(client, driver, bid).status_code == 409
    for continued in (True, False):
        assert reconcile(client, driver, bid, continued).json() == {"state": "pending", "continued": True}
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", False)
    clock[0] += timedelta(minutes=12)
    terms = show_terms(client, driver, bid)
    assert terms["control_call_review_pending"] and terms["control_call_review_continued"]
    assert terms["control_call_epoch"] == 0 and not terms["control_call_started"]
    assert terms["no_show_at"] is None and not terms["control_call_required"]
    assert "control_call_review_pending" not in show_terms(client, passenger, bid)
    for cancel in (False, True):
        assert no_show(client, driver, bid, cancel=cancel).status_code == 409
    assert client.post(f"/bookings/{bid}/cancel", headers=passenger["auth"], json={}).status_code == 409
    for action in ("depart", "complete"):
        result = client.post(f"/rides/{rid}/{action}", headers=driver["auth"], json={})
        assert result.status_code == 200, result.text
    with Session(engine) as session:
        iid = session.exec(select(Incident.id).where(Incident.booking_id == bid)).one()
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.confirmed and not booking.no_show
        assert session.get(Booking, second_id).status == BookingStatus.done
        assert session.get(Ride, rid).seats_left == 0
    assert client.post(f"/incidents/{iid}/withdraw", headers=driver["auth"]).status_code == 409
    admin = user_factory("Модератор сверки", role=UserRole.admin)
    url = f"/admin/incidents/{iid}/resolve"
    body = {"resolution": "not_boarded", "note": "Посадку проверили с обеими сторонами."}
    body["expected_control_call_review_revision"] = review_revision(client, admin, iid)
    assert client.post(url, headers=admin["auth"], json={**body, "strike": True}).status_code == 422
    resolved = client.post(url, headers=admin["auth"], json=body)
    assert resolved.status_code == 200, resolved.text
    assert reconcile(client, driver, bid).json() == {"state": "resolved", "continued": True}
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.cancelled and not booking.no_show
        assert not booking.control_call_review_pending and booking.cancelled_by is None


def test_offline_after_server_ack_keeps_original_deadline(client, user_factory, clock):
    driver, _, _, bid = fixture(user_factory, clock)
    deadline = confirm(client, driver, bid).json()["no_show_at"]
    clock[0] += timedelta(minutes=2)
    assert reconcile(client, driver, bid).json() == {"state": "resolved", "continued": False}
    assert show_terms(client, driver, bid)["control_call_epoch"] == 0
    assert reconcile(client, driver, bid, True).json() == {"state": "pending", "continued": True}
    assert show_terms(client, driver, bid)["no_show_at"] == deadline
    clock[0] += timedelta(minutes=8)
    assert no_show(client, driver, bid).status_code == 409


def test_offline_boarding_evidence_and_contact_windows(client, user_factory, clock, monkeypatch):
    driver, passenger, rid, bid = fixture(user_factory, clock)
    monkeypatch.setattr(bookings, "_ensure_route_coords", lambda *_: None)
    with Session(engine) as session:
        session.get(Booking, bid).meet_note = "Ориентир"
        session.commit()

    def check_visibility(visible):
        url = f"/bookings/{bid}/details"
        d = client.get(url, headers=driver["auth"]).json()
        p = client.get(url, headers=passenger["auth"]).json()
        assert bool(d["passenger_phone"]) is visible
        assert bool(p["driver_phone"]) is visible
        assert d["meet_note"] == ("Ориентир" if visible else "")
        assert p["meet_note"] == "Ориентир"
        rows = client.get("/driver/bookings", headers=driver["auth"]).json()
        row = next(row for row in rows if row["booking_id"] == bid)
        assert bool(row.get("meet_note")) is visible
        assert row["control_call_review_pending"] and row["control_call_epoch"] == 0
        with Session(engine) as session:
            assert visibility.trip_is_live(session.get(Booking, bid), session.get(Ride, rid), clock[0]) is visible

    assert reconcile(client, driver, bid).status_code == 200
    check_visibility(True)
    assert reconcile(client, driver, bid, True).status_code == 200
    check_visibility(False)
    status_url = f"/bookings/{bid}/driver-status"
    assert client.post(status_url, headers=driver["auth"], json={"status": "boarded"}).status_code == 200
    check_visibility(True)
    assert reconcile(client, driver, bid).json() == {"state": "pending", "continued": True}
    assert client.post(status_url, headers=driver["auth"], json={"status": "done"}).status_code == 409
    assert client.post(f"/rides/{rid}/complete", headers=driver["auth"]).status_code == 200
    with Session(engine) as session:
        case = session.exec(select(Incident).where(Incident.booking_id == bid)).one()
        iid = case.id
        assert "отметил посадку" in case.description
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.onboard
        assert not visibility.trip_is_live(booking, session.get(Ride, rid), clock[0])
    admin = user_factory("Модератор посадки", role=UserRole.admin)
    body = {"resolution": "boarded", "note": "Пассажир подтвердил поездку."}
    body["expected_control_call_review_revision"] = review_revision(client, admin, iid)
    url = f"/admin/incidents/{iid}/resolve"
    assert client.post(url, headers=admin["auth"], json=body).status_code == 200
    assert client.post(url, headers=admin["auth"], json=body).status_code == 409
    with Session(engine) as session:
        assert session.get(Booking, bid).status == BookingStatus.done


def test_review_racing_normal_call_keeps_one_case_on_postgres(client, user_factory, clock):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    driver, passenger, _, bid = fixture(user_factory, clock)
    gate = Barrier(2, timeout=8)

    def attempt(offline):
        gate.wait()
        return reconcile(client, driver, bid, True) if offline else confirm(client, driver, bid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(attempt, True), pool.submit(attempt, False)
        review, normal = a.result(timeout=12), b.result(timeout=12)
    assert review.json() == {"state": "pending", "continued": True}
    assert normal.status_code in (200, 409)
    assert show_terms(client, driver, bid)["control_call_started"] is (normal.status_code == 200)
    assert count_notices(passenger, bid) == int(normal.status_code == 200)
    with Session(engine) as session:
        assert session.exec(select(Incident).where(Incident.booking_id == bid)).one().status == "under_review"


def test_review_migration_preserves_existing_bookings_and_incidents():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, text
    from test_migrations_match_the_models import _config

    scripts = ScriptDirectory.from_config(_config())
    migration = scripts.get_revision("eq_control_call_review").module
    revision = scripts.get_revision("er_control_call_review_revision").module
    with create_engine("sqlite://").begin() as db, Operations.context(MigrationContext.configure(db)):
        for table in ("booking", "incident"):
            db.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
            db.execute(text(f"INSERT INTO {table} VALUES (1)"))
        migration.upgrade()
        migration.upgrade()
        assert db.execute(text("SELECT * FROM booking")).one() == (1, False, False)
        assert db.execute(text("SELECT * FROM incident")).one() == (1, None)
        revision.upgrade()
        revision.upgrade()
        assert db.execute(text("SELECT * FROM booking")).one() == (1, False, False, False)
        assert db.execute(text("SELECT * FROM incident")).one() == (1, None, 0)
        revision.downgrade()
        migration.downgrade()
        assert db.execute(text("SELECT * FROM booking")).one() == (1,)
        assert db.execute(text("SELECT * FROM incident")).one() == (1,)


@pytest.mark.parametrize("resolution, outcome", [
    ("boarded", "Пассажир сел в машину."),
    ("not_boarded", "Посадка не состоялась."),
])
def test_review_notifications_follow_commit_and_do_not_repeat(client, user_factory, clock, monkeypatch,
                                                              resolution, outcome):
    from app import services

    driver, passenger, _, bid = fixture(user_factory, clock)
    admin = user_factory("Модератор уведомлений", role=UserRole.admin)
    delivered = []

    def stored():
        with Session(engine) as session:
            return session.exec(select(Notification).where(
                Notification.ref_kind == "booking", Notification.ref_id == bid,
            ).order_by(Notification.id)).all()

    def observe_push(session, uid, kind, title_ru, title_ba, body_ru, body_ba, ref_kind, ref_id, **kwargs):
        if (ref_kind, ref_id) == ("booking", bid):
            delivered.append((uid, title_ru, len(stored())))

    monkeypatch.setattr(services, "_send_notification_push", observe_push)
    assert confirm(client, driver, bid).status_code == 200
    assert "Если нет спора" in stored()[0].body_ru
    for _ in range(2):
        assert reconcile(client, driver, bid, True).status_code == 200
    notes = stored()
    assert len(notes) == 2
    assert notes[1].user_id == passenger["id"] and "Место сохранено" in notes[1].body_ru
    with Session(engine) as session:
        iid = session.exec(select(Incident.id).where(Incident.booking_id == bid)).one()
    url = f"/admin/incidents/{iid}/resolve"
    body = {"resolution": resolution, "note": "Обе стороны опрошены."}
    body["expected_control_call_review_revision"] = review_revision(client, admin, iid)
    for expected in (200, 409):
        assert client.post(url, headers=admin["auth"], json=body).status_code == expected
    assert reconcile(client, driver, bid, True).json()["state"] == "resolved"
    notes = stored()
    assert len(notes) == 4
    assert {n.user_id for n in notes[2:]} == {driver["id"], passenger["id"]}
    assert all(n.body_ru == outcome for n in notes[2:])
    assert all(n.title_ba and n.body_ba and n.title_ru and n.body_ru for n in notes)
    assert delivered == [(n.user_id, n.title_ru, count) for n, count in zip(notes, (1, 2, 4, 4))]


@pytest.mark.parametrize("boarded", [False, True])
@pytest.mark.parametrize("manual_completion", [False, True])
def test_closeout_keeps_disputed_seat_for_support(client, user_factory, clock, monkeypatch,
                                                 boarded, manual_completion):
    from app import cleanup

    driver, _, rid, bid = fixture(user_factory, clock)
    other = _pax(user_factory, "Попутчик без спора")
    with Session(engine) as session:
        session.get(Ride, rid).seats_left = 0
        second = Booking(ride_id=rid, passenger_id=other["id"], status=BookingStatus.onboard)
        session.add(second)
        session.flush()
        second_id = second.id
        session.commit()
    assert reconcile(client, driver, bid, True).status_code == 200
    if boarded:
        assert client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"],
                           json={"status": "boarded"}).status_code == 200
    if manual_completion:
        assert client.post(f"/rides/{rid}/complete", headers=driver["auth"]).status_code == 200
    monkeypatch.setattr(cleanup, "_notify_closed", lambda *_: None)
    now = clock[0] + timedelta(hours=cleanup.RIDE_CLOSE_GRACE_HOURS, seconds=1)
    cleanup.close_past_rides(now)
    assert cleanup.close_past_rides(now) == (0, 0)
    with Session(engine) as session:
        pending = session.get(Booking, bid)
        assert pending.status == (BookingStatus.onboard if boarded else BookingStatus.confirmed)
        assert pending.control_call_review_pending and pending.done_at is None
        assert session.get(Ride, rid).seats_left == 0
        assert session.get(Booking, second_id).status == BookingStatus.done
    resolve_after_completion(client, user_factory, bid, boarded)


def resolve_after_completion(client, user_factory, bid, boarded):
    with Session(engine) as session:
        iid = session.exec(select(Incident.id).where(Incident.booking_id == bid)).one()
    admin = user_factory("Модератор после завершения", role=UserRole.admin)
    body = {"resolution": "boarded" if boarded else "not_boarded", "note": "Обстоятельства проверены."}
    body["expected_control_call_review_revision"] = review_revision(client, admin, iid)
    response = client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"], json=body)
    assert response.status_code == 200, response.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert not booking.control_call_review_pending and not booking.no_show
        assert booking.status == (BookingStatus.done if boarded else BookingStatus.cancelled)


@pytest.mark.parametrize("versioned", [False, True])
def test_passenger_cannot_finish_during_boarding_review(client, user_factory, clock, monkeypatch, versioned):
    from uuid import uuid4
    from app.routers import family

    driver, passenger, rid, bid = fixture(user_factory, clock)
    monkeypatch.setattr(family, "utcnow", lambda: clock[0])
    rewards = []
    monkeypatch.setattr(family, "_reward_passenger_done", lambda *args: rewards.append(True))
    assert reconcile(client, driver, bid, True).status_code == 200
    assert client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"],
                       json={"status": "boarded"}).status_code == 200
    clock[0] += bookings.BOARDING_UNDO_WINDOW + timedelta(seconds=1)
    headers = dict(passenger["auth"])
    if versioned:
        headers["Idempotency-Key"] = "cmd1_" + uuid4().hex
    command = "/commands/v1" if versioned else ""
    response = client.post(f"/bookings/{bid}{command}/trip-status", headers=headers, json={"status": "done"})
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "control_call_review_pending"
    assert not rewards
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.onboard and booking.done_at is None
    assert client.post(f"/rides/{rid}/complete", headers=driver["auth"]).status_code == 200
    resolve_after_completion(client, user_factory, bid, True)


def review_revision(client, admin, iid):
    response = client.get("/admin/incidents", headers=admin["auth"])
    assert response.status_code == 200
    return next(item["control_call_review_revision"] for item in response.json() if item["id"] == iid)


@pytest.mark.parametrize("resolution", ["boarded", "not_boarded"])
def test_support_must_see_latest_events_and_its_decision_ends_undo(client, user_factory, clock, resolution):
    driver, passenger, _, bid = fixture(user_factory, clock)
    admin = user_factory("Модератор посадки", role=UserRole.admin)
    assert reconcile(client, driver, bid).status_code == 200
    with Session(engine) as session:
        iid = session.exec(select(Incident.id).where(Incident.booking_id == bid)).one()
    url = f"/admin/incidents/{iid}/resolve"
    body = {"note": "Обстоятельства выяснены.", "resolution": resolution}
    key = "expected_control_call_review_revision"
    assert client.post(url, headers=admin["auth"], json=body).status_code == 409
    body[key] = review_revision(client, admin, iid)

    def check_stale():
        stale = client.post(url, headers=admin["auth"], json=body)
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "control_call_review_revision_changed"
        latest = review_revision(client, admin, iid)
        assert latest == body[key] + 1
        body[key] = latest

    assert reconcile(client, driver, bid, True).status_code == 200
    check_stale()
    assert reconcile(client, driver, bid, True).status_code == 200
    assert review_revision(client, admin, iid) == body[key]
    response = client.post(f"/incidents/{iid}/respond", headers=passenger["auth"],
                           json={"statement": "Ждал на остановке."})
    assert response.status_code == 200
    check_stale()
    undo = f"/bookings/{bid}/boarded/undo"
    for attempt in range(2):
        assert client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"],
                           json={"status": "boarded"}).status_code == 200
        check_stale()
        request = client.post(undo, headers=driver["auth"])
        assert request.status_code == 200
        answer = {"request_id": request.json()["boarding_undo_request_id"], "confirm": True}
        if attempt == 0:
            assert client.post(undo + "/respond", headers=passenger["auth"], json=answer).status_code == 200
            check_stale()
    assert client.post(url, headers=admin["auth"], json=body).status_code == 200
    assert client.post(undo + "/respond", headers=passenger["auth"], json=answer).status_code == 409
    assert client.post(undo, headers=driver["auth"]).status_code == 409
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.boarding_undo_request_id is booking.boarding_undo_requested_at is booking.boarding_undo_answer is None
        if resolution == "boarded":
            assert booking.status == BookingStatus.onboard and booking.onboard_at == clock[0]
            assert bookings.boarding_undo_left(booking) == 0
        else:
            assert booking.status == BookingStatus.cancelled and booking.onboard_at is None
            assert not visibility.cancelled_in_transit(booking)
            assert not visibility.transit_cancel_car_open(booking, clock[0])


@pytest.mark.parametrize("minor", [True, False])
def test_continued_review_hides_driver_fields_on_confirm_and_receipt(client, user_factory, clock, monkeypatch, minor):
    from uuid import uuid4
    from app.models import CommandReceipt

    driver, passenger, _, bid = fixture(user_factory, clock, stop=True)
    monkeypatch.setattr(bookings, "_ensure_route_coords", lambda *_: None)
    clock[0] += timedelta(minutes=25)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.arriving_at = clock[0]
        booking.dropoff_stop = "Акъяр"
        if minor:
            booking.minor_passenger = True
            booking.minor_guardian_name = "Тестовый опекун"
            booking.minor_guardian_phone = "+70000000000"
        else:
            booking.traveler_name = "Тестовый пассажир"
        session.commit()
    url = f"/bookings/{bid}"
    key = "cmd1_" + uuid4().hex

    def keyed(request_key):
        return client.post(url + "/commands/v1/confirm",
                           headers={**driver["auth"], "Idempotency-Key": request_key})

    before = keyed(key)
    assert before.status_code == 200, before.text
    assert before.json()["pickup_stop"] == "Ургаза" and before.json()["dropoff_stop"] == "Акъяр"
    if minor:
        assert before.json()["minor_guardian_name"] and before.json()["minor_guardian_phone"]
    with Session(engine) as session:
        receipt = session.exec(select(CommandReceipt).where(CommandReceipt.request_key == key)).one()
        assert receipt.state == "applied" and receipt.ref_id == bid
    assert reconcile(client, driver, bid).status_code == 200
    if not minor:
        assert client.get(url + "/details", headers=driver["auth"]).json()["traveler_name"] == "Тестовый пассажир"
    assert reconcile(client, driver, bid, True).status_code == 200
    details = client.get(url + "/details", headers=driver["auth"]).json()
    assert details["traveler_name"] is None and details["traveler_name_remaining_ms"] is None
    mine = client.get(url + "/details", headers=passenger["auth"]).json()
    assert mine["pickup_stop"] == "Ургаза" and mine["dropoff_stop"] == "Акъяр"
    if not minor:
        assert mine["traveler_name"] == "Тестовый пассажир"
    for response in (client.post(url + "/confirm", headers=driver["auth"]), keyed(key), keyed("cmd1_" + uuid4().hex)):
        assert response.status_code == 200, response.text
        dto = response.json()
        assert dto["minor_guardian_name"] == dto["minor_guardian_phone"] == ""
        assert dto["pickup_stop"] is dto["dropoff_stop"] is None
