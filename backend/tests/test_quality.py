"""Тесты батча B5 «Качество: жалобы + лестница наказаний» (волна 2, §9).

1) Жалобы: категории из перечня, привязка к заказу/брони (участник ок, не участник 403,
   на себя 400, несовпадение цели 400), старое тело (target+reason) совместимо.
2) Анонимность: в ответе автору нет reporter-полей; /me/restrictions цели без автора;
   /admin/reports видит автора ТОЛЬКО админ.
3) Оценки заказов: обе стороны после done, одна на (rater, order) — повтор обновляет,
   агрегат в driver.rating (учитывает и заказы), не участник 403, не done 409,
   в ответе нет rater («кто поставил» не раскрывается).
4) Лестница: 🟡 совет при <4.8 (дедуп 1/нед); 🟠 штраф в score при <4.6;
   🔴 3 resolved за 30 дн → авто-пауза такси 72ч (presence/offer/accept гейт);
   ⛔ тяжёлая → мгновенный Telegram + пауза до разбора; resolve снимает/оставляет
   (keep_pause), reject снимает; админ pause/unpause.
5) Пассажирские страйки: resolved-жалобы no_show/unpaid/damage → пауза такси-заказов
   (механика B3, общий счётчик).
6) Попутка работает при ЛЮБОЙ паузе такси. Админ-права/IDOR на всех новых ручках.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Barrier, Event
from time import monotonic, sleep

import fakeredis
import pytest
from fastapi import HTTPException
from sqlalchemy import event, text
from sqlmodel import Session, select

from app import instant_service as isv
from app import quality, services
from app.config import settings
from app.db import engine
from app.models import (
    DriverProfile, InstantOrder, InstantOrderStatus as S, Notification, Rating, Report, UserRole,
)
from app.taxi_quality_pause_models import TaxiQualityPause
from app.timeutil import utcnow

ORIG = (52.591, 58.317)    # Баймак — точка А
DEST = (52.716, 58.664)    # Сибай — точка Б (~30 км)


@pytest.fixture
def fake_redis():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    isv._redis_override = r
    yield r
    isv._redis_override = None


@pytest.fixture
def pushes(monkeypatch):
    """Перехват уведомлений качества — обоих видов.

    Совет о рейтинге остаётся голым пушем: не дошёл — не беда, завтра будет новый. А жалоба
    и пауза такси теперь идут записью в Центр уведомлений: это наказание, человек обязан
    узнать о нём, даже если пуш не дошёл (аудит 2026-08-08, волна 20). Тестам важно
    «человеку сказали», поэтому собираем оба канала в один список.
    """
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr("app.services.send_push",
                        lambda session, uid, title, body, data=None: sent.append((uid, title)))
    monkeypatch.setattr(
        quality, "push_notification",
        lambda session, uid, ntype, title_ru, title_ba, body_ru, body_ba, **kw:
            sent.append((uid, title_ru)))
    return sent


@pytest.fixture
def admin_tg(monkeypatch):
    """Перехват Telegram-уведомлений админу (quality импортирует лениво из services)."""
    sent: list[str] = []
    monkeypatch.setattr("app.services.notify_admin_telegram",
                        lambda text, reply_markup=None: sent.append(text))
    return sent


# ------------------------------ helpers ------------------------------
def _driver_online(client, user_factory, name="QDrv"):
    d = user_factory(name, role=UserRole.driver)
    assert client.post("/driver/online", headers=d["auth"], json={"online": True}).status_code == 200
    return d


def _hb(client, d, coord=ORIG):
    return client.post("/instant/presence", headers=d["auth"], json={"lat": coord[0], "lng": coord[1]})


def _order_body(frm=ORIG, to=DEST):
    return {"from_lat": frm[0], "from_lng": frm[1], "to_lat": to[0], "to_lng": to[1],
            "from_text": "Баймак", "to_text": "Сибай"}


def _ensure_profile(user_id: int) -> None:
    """DriverProfile создаёт /driver/online — в БД-хелперах заводим сами."""
    with Session(engine) as s:
        if s.exec(select(DriverProfile).where(DriverProfile.user_id == user_id)).first() is None:
            s.add(DriverProfile(user_id=user_id))
            s.commit()


def _done_order(driver_id: int, passenger_id: int, price: int = 200) -> int:
    """Завершённый заказ напрямую в БД (для оценок/жалоб без полного флоу)."""
    _ensure_profile(driver_id)
    with Session(engine) as s:
        o = InstantOrder(
            passenger_id=passenger_id, driver_id=driver_id,
            from_lat=ORIG[0], from_lng=ORIG[1], to_lat=DEST[0], to_lng=DEST[1],
            status=S.done, price_estimate=price, price_final=price, done_at=utcnow(),
        )
        s.add(o)
        s.commit()
        s.refresh(o)
        return o.id


def _pause(user_id, now=None):
    with Session(engine) as session:
        return quality.taxi_pause_state(session, user_id, now)


def _deadline(user_id, reason):
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == user_id)).one()
        saved = session.get(TaxiQualityPause, (profile.id, reason))
        return saved.until if saved is not None else None


def _profile(user_id: int) -> DriverProfile | None:
    with Session(engine) as s:
        return s.exec(select(DriverProfile).where(DriverProfile.user_id == user_id)).first()


def _report(client, reporter, target=None, category="rude", order_id=None, reason=""):
    body = {"category": category, "reason": reason}
    if target is not None:
        body["target_user_id"] = target["id"]
    if order_id is not None:
        body["order_id"] = order_id
    return client.post("/reports", headers=reporter["auth"], json=body)


def _resolve(client, admin, report_id, keep_pause=False, resolution="подтверждено"):
    return client.post(f"/admin/reports/{report_id}/resolve", headers=admin["auth"],
                       json={"resolution": resolution, "keep_pause": keep_pause})


# ============================ 1. Жалобы: категории + привязка ============================
def test_report_with_order_participant_target_derived(client, user_factory):
    """Пассажир жалуется по заказу: цель (водитель) вычисляется сервером, категория пишется."""
    d = user_factory("RepDrv1", role=UserRole.driver)
    pax = user_factory("RepPax1")
    oid = _done_order(d["id"], pax["id"])
    r = _report(client, pax, category="dirty_car", order_id=oid, reason="салон грязный")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["category"] == "dirty_car" and body["status"] == "new"
    with Session(engine) as s:
        rep = s.get(Report, body["id"])
        assert rep.target_user_id == d["id"] and rep.order_id == oid
        assert rep.reason == "салон грязный"          # свободный текст (детали) остаётся


def test_report_driver_side_and_stranger_403(client, user_factory):
    """Водитель жалуется на пассажира по заказу; посторонний по тому же заказу — 403."""
    d = user_factory("RepDrv2", role=UserRole.driver)
    pax = user_factory("RepPax2")
    stranger = user_factory("RepStr2")
    oid = _done_order(d["id"], pax["id"])
    ok = _report(client, d, category="no_show", order_id=oid)
    assert ok.status_code == 200
    with Session(engine) as s:
        assert s.get(Report, ok.json()["id"]).target_user_id == pax["id"]
    assert _report(client, stranger, category="rude", order_id=oid).status_code == 403


def test_report_target_mismatch_400_and_self_400(client, user_factory):
    d = user_factory("RepDrv3", role=UserRole.driver)
    pax = user_factory("RepPax3")
    other = user_factory("RepOther3")
    oid = _done_order(d["id"], pax["id"])
    # target передан, но не совпадает со второй стороной заказа → 400.
    r = client.post("/reports", headers=pax["auth"],
                    json={"category": "rude", "order_id": oid, "target_user_id": other["id"]})
    assert r.status_code == 400
    # на себя нельзя (прежнее поведение).
    assert _report(client, pax, target=pax).status_code == 400
    # без цели и без привязки → 400.
    assert client.post("/reports", headers=pax["auth"], json={"category": "rude"}).status_code == 400


def test_report_old_body_still_works_default_category(client, user_factory):
    """Совместимость: старое тело {target_user_id, reason} → category=other."""
    a = user_factory("OldRep")
    b = user_factory("OldTgt")
    r = client.post("/reports", headers=a["auth"], json={"target_user_id": b["id"], "reason": "плохо"})
    assert r.status_code == 200
    assert r.json()["category"] == "other"


def test_report_unknown_category_422(client, user_factory):
    a = user_factory("BadCatRep")
    b = user_factory("BadCatTgt")
    r = client.post("/reports", headers=a["auth"],
                    json={"target_user_id": b["id"], "category": "nonsense"})
    assert r.status_code == 422   # закрытый перечень (Literal)


# ============================ 2. Анонимность ============================
@pytest.mark.parametrize(("reason", "ru", "ba"), [
    (quality.PAUSE_REASON_REVIEW, "Пауза такси связана с серьёзной жалобой.", "Такси паузаһы етди ялыу менән бәйле."),
    (quality.PAUSE_REASON_REPORTS, "Такси на паузе из-за нескольких подтверждённых жалоб.",
     "Бер нисә раҫланған ялыу арҡаһында такси паузала."),
    (quality.PAUSE_REASON_ADMIN, "Поддержка поставила такси на паузу.", "Ярдам хеҙмәте таксины паузаға ҡуйҙы."),
    (None, "Такси на паузе.", "Такси паузала."),
])
def test_taxi_quality_gate_explains_saved_pause_reason(user_factory, reason, ru, ba):
    driver_id = user_factory("Synthetic Gate Driver", role=UserRole.driver)["id"]
    _ensure_profile(driver_id)
    now = utcnow().replace(microsecond=0)
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)).one()
        profile.taxi_paused_until = now + timedelta(hours=1)
        profile.taxi_pause_reason = reason
        session.commit()
        with pytest.raises(HTTPException) as failure:
            quality.guard_taxi_quality(session, driver_id, now)
        assert failure.value.status_code == 403
        assert failure.value.detail["ru"].startswith(ru)
        assert failure.value.detail["ba"].startswith(ba)
        quality.guard_taxi_quality(session, driver_id, now + timedelta(hours=1))


def test_report_response_and_restrictions_have_no_reporter(client, user_factory, pushes):
    """Ответ автору без reporter-полей; цель в /me/restrictions не видит автора."""
    d = user_factory("AnonDrv", role=UserRole.driver)
    pax = user_factory("AnonPax")
    oid = _done_order(d["id"], pax["id"])
    r = _report(client, pax, category="kicked_out", order_id=oid)   # тяжёлая → пауза цели
    assert r.status_code == 200
    assert "reporter_id" not in r.json() and "reporter_name" not in r.json()
    # Пуш цели ушёл.
    assert any(uid == d["id"] for uid, _ in pushes)
    # Цель видит ограничение, но НИ одного упоминания автора.
    res = client.get("/me/restrictions", headers=d["auth"])
    assert res.status_code == 200
    payload = res.json()
    assert payload["items"], payload
    flat = str(payload)
    assert "reporter" not in flat and "AnonPax" not in flat
    item = payload["items"][0]
    assert item["kind"] == "taxi_pause" and item["reason"] == quality.PAUSE_REASON_REVIEW
    assert (item["category"], item["category_ru"], item["category_ba"]) == (None, "", "")


@pytest.mark.parametrize(("reason", "ru", "ba"), [
    (quality.PAUSE_REASON_REVIEW, "с серьёзной жалобой", "етди ялыу менән бәйле"),
    (quality.PAUSE_REASON_REPORTS, "нескольких подтверждённых жалоб", "бер нисә раҫланған ялыу"),
])
def test_restrictions_explain_saved_pause_without_attributing_a_report(
        client, user_factory, fake_redis, reason, ru, ba):
    driver = user_factory("Synthetic Paused Driver", role=UserRole.driver)
    reporter = user_factory("Synthetic Reporter")
    _ensure_profile(driver["id"])
    until = utcnow().replace(microsecond=0) + timedelta(hours=24)
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        profile.taxi_paused_until = until
        profile.taxi_pause_reason = reason
        session.add(profile)
        session.add(Report(reporter_id=reporter["id"], target_user_id=driver["id"],
                           category="dirty_car", status="new"))
        session.commit()

    response = client.get("/me/restrictions", headers=driver["auth"])
    assert response.status_code == 200
    pause = next(item for item in response.json()["items"] if item["kind"] == "taxi_pause")
    assert pause["reason"] == reason
    assert pause["until"] == until.isoformat()
    assert (pause["category"], pause["category_ru"], pause["category_ba"]) == (None, "", "")
    assert ru in pause["note_ru"] and ba in pause["note_ba"]


def test_admin_reports_admin_only_and_shows_author(client, user_factory):
    a = user_factory("AdmRep1")
    b = user_factory("AdmTgt1")
    admin = user_factory("QAdmin1", role=UserRole.admin)
    _report(client, a, target=b, category="late")
    assert client.get("/admin/reports", headers=a["auth"]).status_code == 403
    rows = client.get("/admin/reports", headers=admin["auth"]).json()
    row = next(x for x in rows if x["target_name"] == "AdmTgt1")
    assert row["reporter_name"] == "AdmRep1"          # автора видит ТОЛЬКО админ
    assert row["category"] == "late" and row["status"] == "new"
    # Фильтры status/category.
    filtered = client.get("/admin/reports?category=late&status=new", headers=admin["auth"]).json()
    assert all(x["category"] == "late" and x["status"] == "new" for x in filtered)


# ============================ 3. Оценки заказов ============================
def test_rate_order_both_sides_aggregate_and_anonymous(client, user_factory):
    d = user_factory("RateDrv", role=UserRole.driver)
    pax = user_factory("RatePax")
    oid = _done_order(d["id"], pax["id"])
    # Пассажир → водитель.
    r = client.post(f"/instant/orders/{oid}/rate", headers=pax["auth"], json={"stars": 4})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ratee_id"] == d["id"] and body["rating"] == 4.0 and body["count"] == 1
    assert "rater_id" not in body                      # кто поставил — не раскрывается
    assert _profile(d["id"]).rating == 4.0             # агрегат учёл оценку заказа
    # Водитель → пассажир.
    r2 = client.post(f"/instant/orders/{oid}/rate", headers=d["auth"], json={"stars": 5})
    assert r2.status_code == 200 and r2.json()["ratee_id"] == pax["id"]


def test_rate_order_unique_per_rater_updates(client, user_factory):
    d = user_factory("RateDrv2", role=UserRole.driver)
    pax = user_factory("RatePax2")
    oid = _done_order(d["id"], pax["id"])
    assert client.post(f"/instant/orders/{oid}/rate", headers=pax["auth"], json={"stars": 2}).status_code == 200
    assert client.post(f"/instant/orders/{oid}/rate", headers=pax["auth"], json={"stars": 5}).status_code == 200
    with Session(engine) as s:
        rows = s.exec(select(Rating).where(Rating.order_id == oid, Rating.rater_id == pax["id"])).all()
        assert len(rows) == 1 and rows[0].stars == 5   # одна оценка на (rater, order), повтор обновил


def test_rate_order_guards(client, user_factory):
    d = user_factory("RateDrv3", role=UserRole.driver)
    pax = user_factory("RatePax3")
    stranger = user_factory("RateStr3")
    oid = _done_order(d["id"], pax["id"])
    assert client.post(f"/instant/orders/{oid}/rate", headers=stranger["auth"], json={"stars": 5}).status_code == 403
    # Незавершённый заказ оценить нельзя.
    with Session(engine) as s:
        o = s.get(InstantOrder, oid)
        o.status = S.onboard
        s.add(o)
        s.commit()
    assert client.post(f"/instant/orders/{oid}/rate", headers=pax["auth"], json={"stars": 5}).status_code == 409
    assert client.post("/instant/orders/9999999/rate", headers=pax["auth"], json={"stars": 5}).status_code == 404


# ============================ 4. Лестница ============================
def test_low_rating_matcher_penalty_in_score(client, user_factory):
    """🟠 rating < matcher_low_rating → score минус matcher_penalty_low_rating."""
    prof_ok = DriverProfile(user_id=1, rating=settings.matcher_low_rating)        # ровно порог — без штрафа
    prof_low = DriverProfile(user_id=2, rating=settings.matcher_low_rating)
    base = isv._score({1: prof_ok}, 1, 1.0)
    prof_low.rating = settings.matcher_low_rating - 0.1
    low = isv._score({2: prof_low}, 2, 1.0)
    expected_drop = settings.matcher_penalty_low_rating + settings.instant_w_rating * 0.1
    assert base - low == pytest.approx(expected_drop)


def test_low_rating_advice_push_deduped(client, user_factory, pushes):
    """🟡 rating < 4.8 → один мягкий пуш-совет, повтор в ту же неделю не шлётся."""
    d = user_factory("AdvDrv", role=UserRole.driver)
    pax = user_factory("AdvPax")
    pax2 = user_factory("AdvPax2")
    oid = _done_order(d["id"], pax["id"])
    oid2 = _done_order(d["id"], pax2["id"])
    assert client.post(f"/instant/orders/{oid}/rate", headers=pax["auth"], json={"stars": 3}).status_code == 200
    advice = [t for uid, t in pushes if uid == d["id"] and t == "Совет от Юлдаша"]
    assert len(advice) == 1
    assert client.post(f"/instant/orders/{oid2}/rate", headers=pax2["auth"], json={"stars": 3}).status_code == 200
    advice = [t for uid, t in pushes if uid == d["id"] and t == "Совет от Юлдаша"]
    assert len(advice) == 1                            # дедуп: не чаще 1/нед
    # Неделя прошла → можно снова.
    with Session(engine) as s:
        p = s.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"])).first()
        p.low_rating_advice_at = utcnow() - timedelta(days=settings.quality_advice_interval_days + 1)
        s.add(p)
        s.commit()
    assert client.post(f"/instant/orders/{oid2}/rate", headers=pax2["auth"], json={"stars": 2}).status_code == 200
    advice = [t for uid, t in pushes if uid == d["id"] and t == "Совет от Юлдаша"]
    assert len(advice) == 2


def test_three_resolved_reports_auto_pause_gates_taxi_not_pooling(
        client, user_factory, fake_redis, pushes):
    """🔴 3 resolved за 30 дн → пауза такси 72ч: presence 403, offer None, accept 403;
    ПОПУТКА (POST /rides) работает."""
    d = _driver_online(client, user_factory, "LadderDrv")
    admin = user_factory("LadderAdmin", role=UserRole.admin)
    assert _hb(client, d).status_code == 200           # до паузы presence работает
    for i in range(settings.quality_pause_reports):
        pax = user_factory(f"LadderPax{i}")
        oid = _done_order(d["id"], pax["id"])
        rid = _report(client, pax, category="rude", order_id=oid).json()["id"]
        assert _resolve(client, admin, rid).status_code == 200
    prof = _profile(d["id"])
    reason, until = _pause(prof.user_id)
    assert reason == quality.PAUSE_REASON_REPORTS and until is not None
    left_h = (until - utcnow()).total_seconds() / 3600
    assert settings.quality_pause_hours - 1 < left_h <= settings.quality_pause_hours
    assert any(uid == d["id"] and t == "Такси на паузе" for uid, t in pushes)
    # Гейт: presence/offer/accept.
    assert _hb(client, d).status_code == 403
    # Оффер приходит пустым — И С ПРИЧИНОЙ (аудит сценариев 30.08): раньше экран водителя
    # писал «Ждём заказ», обещая то, чего не будет, пока идёт пауза по качеству.
    пустой = client.get("/instant/driver/offer", headers=d["auth"]).json()
    assert пустой["offer"] is None
    assert пустой["blocked"] == "quality_pause"
    pax = user_factory("LadderPaxAcc")
    oid = _done_order(d["id"], pax["id"])
    with Session(engine) as s:                          # свежий «оффер» этому водителю
        o = s.get(InstantOrder, oid)
        o.status = S.offered
        o.driver_id = None
        o.current_offer_driver_id = d["id"]
        o.offer_expires_at = utcnow() + timedelta(seconds=60)
        s.add(o)
        s.commit()
    assert client.post(f"/instant/orders/{oid}/accept", headers=d["auth"], json={}).status_code == 403
    # Попутка работает при любой паузе такси.
    from app.timeutil import utcnow as real_utcnow
    ride = {"from_city": "Сибай", "to_city": "Баймак",
            # Приложение шлёт МЕСТНОЕ время (Уфа = UTC+5), сервер сам приводит к UTC.
            # Прислать сюда UTC — значит отправить время на пять часов назад:
            # сервер примет его за местное, и поездка окажется в прошлом.
            "depart_at": (real_utcnow() + timedelta(hours=2)
                          + timedelta(hours=settings.local_tz_offset_hours)).isoformat(),
            "seats_total": 2, "price": 300}
    assert client.post("/rides", headers=d["auth"], json=ride).status_code == 200


@pytest.mark.parametrize(("reason", "extra_hours", "applied"), [
    (quality.PAUSE_REASON_ADMIN, 0, True),
    (quality.PAUSE_REASON_REVIEW, 1, True),
    (quality.PAUSE_REASON_REPORTS, 0, False),
    (quality.PAUSE_REASON_REPORTS, -1, True),
])
def test_ladder_only_notifies_when_it_extends_the_pause(
        user_factory, pushes, monkeypatch, reason, extra_hours, applied):
    driver = user_factory("LadderExistingPause", role=UserRole.driver)
    _ensure_profile(driver["id"])
    now = utcnow().replace(microsecond=0)
    hours = settings.quality_pause_hours
    monkeypatch.setattr(quality, "resolved_report_times",
                        lambda *_: [now] * settings.quality_pause_reports)

    with Session(engine) as session:
        previous = quality.pause_taxi(session, driver["id"], hours + extra_hours, reason, now)
        assert previous is not None
        assert quality.taxi_pause_until(session, driver["id"], now) == now + timedelta(hours=hours + extra_hours)
        pushes.clear()
        assert quality.apply_ladder_after_resolve(session, driver["id"], now) is applied

    assert _pause(driver["id"], now) == (reason, now + timedelta(hours=hours + max(extra_hours, 0)))
    assert _deadline(driver["id"], quality.PAUSE_REASON_REPORTS) == now + timedelta(hours=hours)
    if reason != quality.PAUSE_REASON_REPORTS:
        assert _deadline(driver["id"], reason) == now + timedelta(hours=hours + extra_hours)
    assert pushes == ([(driver["id"], "Такси на паузе")] if applied else [])


@pytest.mark.parametrize("extra_hours", [0, 1])
def test_ladder_cannot_overwrite_pause_committed_after_its_profile_read(
        user_factory, monkeypatch, extra_hours):
    driver = user_factory("LadderConcurrentPause", role=UserRole.driver)
    driver_id = driver["id"]
    _ensure_profile(driver_id)
    now = utcnow().replace(microsecond=0)
    hours = settings.quality_pause_hours
    winning_until = now + timedelta(hours=hours + extra_hours)
    monkeypatch.setattr(quality, "resolved_report_times",
                        lambda *_: [now] * settings.quality_pause_reports)
    sent = []

    def capture_push(session, user_id, ntype, title_ru, *args, **kwargs):
        sent.append((user_id, title_ru, *_pause(user_id, now)))

    monkeypatch.setattr(quality, "push_notification", capture_push)
    with Session(engine) as ladder, Session(engine) as admin:
        stale = ladder.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)).one()
        assert stale.taxi_paused_until is None
        quality.pause_taxi(admin, driver_id, hours + extra_hours, quality.PAUSE_REASON_ADMIN, now)
        assert stale.taxi_paused_until is None
        assert quality.apply_ladder_after_resolve(ladder, driver_id, now) is True

    assert _pause(driver_id, now) == (quality.PAUSE_REASON_ADMIN, winning_until)
    assert _deadline(driver_id, quality.PAUSE_REASON_REPORTS) == now + timedelta(hours=hours)
    expected = (driver_id, "Такси на паузе", quality.PAUSE_REASON_ADMIN, winning_until)
    assert sent == [expected, expected]


def test_two_sessions_send_one_notice_for_the_same_pause(user_factory, monkeypatch):
    driver_id = user_factory("Synthetic Concurrent Pause", role=UserRole.driver)["id"]
    _ensure_profile(driver_id)
    now = utcnow().replace(microsecond=0)
    until = now + timedelta(hours=24)
    sent = []
    arriving = Barrier(2)

    def before_update(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lower()
        if sql.startswith("update driverprofile set taxi_paused_until") or (
                "from driverprofile" in sql and sql.rstrip().endswith("for update")):
            arriving.wait(timeout=5)

    def capture_notice(_session, user_id, *_args, **_kwargs):
        sent.append((user_id, _pause(user_id, now)[1]))

    def pause():
        with Session(engine) as session:
            quality.pause_taxi(session, driver_id, hours=24, now=now)
            return quality.taxi_pause_until(session, driver_id, now)

    monkeypatch.setattr(quality, "push_notification", capture_notice)
    event.listen(engine, "before_cursor_execute", before_update)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(pause) for _ in range(2)]
            assert [job.result(timeout=15) for job in jobs] == [until, until]
    finally:
        event.remove(engine, "before_cursor_execute", before_update)
    assert sent == [(driver_id, until)]


def test_ladder_and_review_end_at_their_own_deadlines(user_factory, pushes, monkeypatch):
    driver = user_factory("Synthetic Review Driver", role=UserRole.driver)
    _ensure_profile(driver["id"])
    now = utcnow().replace(microsecond=0)
    hours = settings.quality_pause_hours
    monkeypatch.setattr(quality, "resolved_report_times", lambda *_: [now] * settings.quality_pause_reports)

    with Session(engine) as session:
        quality.pause_taxi(session, driver["id"], hours - 1, quality.PAUSE_REASON_REVIEW, now)
        messages = []

        def capture(_session, uid, _kind, title, _ba_title, ru, ba, **_kwargs):
            messages.append((uid, title, ru, ba))

        monkeypatch.setattr(quality, "push_notification", capture)
        assert quality.apply_ladder_after_resolve(session, driver["id"], now) is True
        review_end = now + timedelta(hours=hours - 1)
        assert quality.under_severe_review(session, driver["id"], now)
        assert not quality.under_severe_review(session, driver["id"], review_end)
        assert quality.taxi_pause_until(session, driver["id"], review_end) == now + timedelta(hours=hours)

    assert _deadline(driver["id"], quality.PAUSE_REASON_REVIEW) == review_end
    assert _pause(driver["id"], review_end) == (quality.PAUSE_REASON_REPORTS, now + timedelta(hours=hours))
    assert messages == [(
        driver["id"], "Такси на паузе",
        f"За месяц накопилось несколько подтверждённых жалоб — такси на паузе {hours} ч. "
        "Попутка работает как обычно 💚 Своя версия — напиши в поддержку.",
        f"Айҙа бер нисә раҫланған ялыу йыйылды — такси {hours} сәғәткә паузала. "
        "Юлдаш ғәҙәттәгесә эшләй 💚 Үҙ һүҙең булһа — ярҙам хеҙмәтенә яҙ.",
    )]


def test_severe_report_without_driver_profile_keeps_admin_alert(client, user_factory, pushes, admin_tg):
    driver = user_factory("Synthetic Reporter Driver", role=UserRole.driver)
    passenger = user_factory("Synthetic Passenger Without Profile")
    oid = _done_order(driver["id"], passenger["id"])
    assert _profile(passenger["id"]) is None

    result = _report(client, driver, target=passenger, category="dangerous_driving", order_id=oid)

    assert result.status_code == 200
    assert len(admin_tg) == 1 and "профиля водителя нет" in admin_tg[0]
    assert (passenger["id"], "Такси на паузе") not in pushes


def test_severe_report_explains_preexisting_pause(client, user_factory, pushes, admin_tg, monkeypatch):
    driver = user_factory("Synthetic Long Pause Driver", role=UserRole.driver)
    passenger = user_factory("Synthetic Reporter")
    oid = _done_order(driver["id"], passenger["id"])
    now = utcnow().replace(microsecond=0)
    hours = (quality.REVIEW_PAUSE_DAYS + 1) * 24
    with Session(engine) as session:
        quality.pause_taxi(session, driver["id"], hours, quality.PAUSE_REASON_ADMIN, now)
    pushes.clear()
    monkeypatch.setattr(quality, "utcnow", lambda: now)

    result = _report(client, passenger, category="dangerous_driving", order_id=oid)

    assert result.status_code == 200
    assert len(admin_tg) == 1 and "до разбора" in admin_tg[0]
    assert (driver["id"], "Такси на паузе") in pushes
    assert _deadline(driver["id"], quality.PAUSE_REASON_REVIEW) == now + timedelta(days=quality.REVIEW_PAUSE_DAYS)
    assert _pause(driver["id"], now) == (quality.PAUSE_REASON_ADMIN, now + timedelta(hours=hours))
    item = client.get("/me/restrictions", headers=driver["auth"]).json()["items"][0]
    assert item["reason"] == quality.PAUSE_REASON_REVIEW and item["until"] is None


@pytest.mark.parametrize("keep_pause", [True, False])
def test_resolve_and_ladder_publish_the_final_pause(client, user_factory, pushes, admin_tg, monkeypatch, keep_pause):
    from app.routers import safety as safety_router

    driver = user_factory("Synthetic Confirmed Review", role=UserRole.driver)
    passenger = user_factory("Synthetic Reporter")
    admin = user_factory("Synthetic Moderator", role=UserRole.admin)
    oid = _done_order(driver["id"], passenger["id"])
    report = _report(client, passenger, category="dangerous_driving", order_id=oid)
    assert report.status_code == 200

    decision = utcnow().replace(microsecond=0)
    with Session(engine) as session:
        session.add(Report(
            reporter_id=passenger["id"], target_user_id=driver["id"],
            category="rude", status="resolved", created_at=decision, resolved_at=decision,
        ))
        session.commit()
    monkeypatch.setattr(settings, "quality_pause_reports", 2)
    monkeypatch.setattr(safety_router, "utcnow", lambda: decision)
    monkeypatch.setattr(quality, "utcnow", lambda: decision + timedelta(seconds=1))
    pushes.clear()

    old_ladder = quality.apply_ladder_after_resolve
    seen_before_ladder = []
    recorded = []
    old_audit = safety_router.admin_action

    def observe(session, target_id, now=None, **kwargs):
        if target_id == driver["id"]:
            seen_before_ladder.append(_pause(target_id, decision)[0])
        return old_ladder(session, target_id, now, **kwargs)

    def observe_resolution(admin_id, action, **fields):
        if action == "report.resolve" and fields.get("target_user") == driver["id"]:
            recorded.append(_pause(driver["id"], decision))
        return old_audit(admin_id, action, **fields)

    monkeypatch.setattr(quality, "apply_ladder_after_resolve", observe)
    monkeypatch.setattr(safety_router, "admin_action", observe_resolution)
    resolved = _resolve(client, admin, report.json()["id"], keep_pause=keep_pause)

    assert resolved.status_code == 200
    reason, until = _pause(driver["id"], decision)
    assert until == decision + timedelta(hours=settings.quality_pause_hours)
    assert reason == (quality.PAUSE_REASON_REVIEW if keep_pause else quality.PAUSE_REASON_REPORTS)
    assert [title for uid, title in pushes if uid == driver["id"]] == ["Такси на паузе"]
    assert seen_before_ladder == [quality.PAUSE_REASON_REVIEW]
    assert recorded == [(reason, until)]


def test_severe_report_immediate_pause_and_telegram_resolve_keep_or_release(
        client, user_factory, pushes, admin_tg):
    """⛔ Тяжёлая: мгновенный Telegram + пауза до разбора; resolve keep_pause=False снимает."""
    d = user_factory("SevDrv", role=UserRole.driver)
    pax = user_factory("SevPax")
    admin = user_factory("SevAdmin", role=UserRole.admin)
    oid = _done_order(d["id"], pax["id"])
    rid = _report(client, pax, category="dangerous_driving", order_id=oid).json()["id"]
    assert any("Тяжёлая жалоба" in t for t in admin_tg)   # админу — сразу
    reason, until = _pause(d["id"])
    assert reason == quality.PAUSE_REASON_REVIEW and until is not None
    # «До разбора» в /me/restrictions без даты-через-10-лет.
    item = client.get("/me/restrictions", headers=d["auth"]).json()["items"][0]
    assert item["reason"] == "review" and item["until"] is None
    # Разбор: жалоба подтверждена, решение освобождает такси ниже порога лестницы.
    pushes.clear()
    assert _resolve(client, admin, rid, keep_pause=False).status_code == 200
    assert _pause(d["id"]) == (None, None)
    assert [title for uid, title in pushes if uid == d["id"]] == ["Такси снова доступно"]


@pytest.mark.parametrize("service", ["taxi", "delivery"])
def test_severe_resolve_keep_pause_converts_to_timed(client, user_factory, pushes, admin_tg, service):
    d = user_factory("SevKeepDrv", role=UserRole.driver)
    pax = user_factory("SevKeepPax")
    admin = user_factory("SevKeepAdmin", role=UserRole.admin)
    oid = _done_order(d["id"], pax["id"])
    rid = _report(client, pax, category="safety_threat", order_id=oid).json()["id"]
    assert _resolve(client, admin, rid, keep_pause=True).status_code == 200
    reason, until = _pause(d["id"])
    assert until is not None
    assert (until - utcnow()).total_seconds() / 3600 <= settings.quality_pause_hours
    assert reason == quality.PAUSE_REASON_REVIEW
    restrictions = client.get("/me/restrictions", headers=d["auth"])
    assert restrictions.status_code == 200
    pause = next(item for item in restrictions.json()["items"] if item["kind"] == "taxi_pause")
    assert pause["until"] == until.isoformat()
    assert "с серьёзной жалобой" in pause["note_ru"]
    assert "етди ялыу менән бәйле" in pause["note_ba"]
    with Session(engine) as session:
        if service == "taxi":
            guard = quality.guard_taxi_quality
            ru = "Пауза такси связана с серьёзной жалобой."
            ba = "Такси паузаһы етди ялыу менән бәйле."
        else:
            guard = quality.guard_not_under_severe_review
            ru = "Платные рейсы на паузе из-за серьёзной жалобы."
            ba = "Етди ялыу арҡаһында түләүле рейстар паузала."
        with pytest.raises(HTTPException) as failure:
            guard(session, d["id"])
        assert failure.value.status_code == 403
        assert failure.value.detail["ru"].startswith(ru)
        assert failure.value.detail["ba"].startswith(ba)


@pytest.mark.parametrize("decision,keep_pause", [("resolve", True), ("resolve", False), ("reject", False)])
def test_open_second_severe_report_keeps_pause_under_review(
        client, user_factory, pushes, admin_tg, monkeypatch, decision, keep_pause):
    driver = user_factory("Synthetic Review Target", role=UserRole.driver)
    passenger = user_factory("Synthetic First Passenger")
    other_passenger = user_factory("Synthetic Second Passenger")
    admin = user_factory("Synthetic Reviewer", role=UserRole.admin)
    first = _report(client, passenger, category="dangerous_driving",
                    order_id=_done_order(driver["id"], passenger["id"]))
    second = _report(client, other_passenger, category="safety_threat",
                     order_id=_done_order(driver["id"], other_passenger["id"]))
    assert first.status_code == second.status_code == 200
    pending_until = _deadline(driver["id"], quality.PAUSE_REASON_REVIEW)
    pushes.clear()
    received = []
    old_push = quality.push_notification

    def capture_notice(session, uid, ntype, title_ru, title_ba, body_ru, body_ba, **kwargs):
        if uid == driver["id"]:
            received.append((title_ru, title_ba, body_ru, body_ba))
        return old_push(session, uid, ntype, title_ru, title_ba, body_ru, body_ba, **kwargs)

    monkeypatch.setattr(quality, "push_notification", capture_notice)
    response = client.post(f'/admin/reports/{first.json()["id"]}/{decision}',
                           headers=admin["auth"], json={"keep_pause": keep_pause})

    assert response.status_code == 200
    assert _deadline(driver["id"], quality.PAUSE_REASON_REVIEW) == pending_until
    restrictions = client.get("/me/restrictions", headers=driver["auth"])
    assert restrictions.status_code == 200
    pause = next(item for item in restrictions.json()["items"] if item["kind"] == "taxi_pause")
    assert pause["until"] is None
    assert "с разбором жалобы" in pause["note_ru"]
    assert "ялыуҙы тикшереү менән бәйле" in pause["note_ba"]
    if decision == "reject":
        assert received == [(
            "Жалоба не подтвердилась", "Ялыу раҫланманы",
            "Разбор этой жалобы закончен, нарушения не нашли. Статус ограничений — в кабинете.",
            "Был ялыуҙы тикшереү тамамланды, боҙоу табылманы. Сикләүҙәр тураһында — кабинетта.",
        )]
    else:
        assert received == []
    with Session(engine) as session:
        assert quality.under_severe_review(session, driver["id"])


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="uses separate PostgreSQL transactions")
def test_keep_severe_pause_does_not_overwrite_concurrent_admin_pause(
        client, user_factory, pushes, admin_tg):
    driver = user_factory("Synthetic Concurrent Review", role=UserRole.driver)
    passenger = user_factory("Synthetic Passenger")
    admin = user_factory("Synthetic Moderator", role=UserRole.admin)
    report = _report(client, passenger, category="dangerous_driving",
                     order_id=_done_order(driver["id"], passenger["id"]))
    assert report.status_code == 200
    admin_until = utcnow().replace(microsecond=0) + timedelta(hours=settings.quality_pause_hours + 24)
    changed = False
    pushes.clear()

    def before_update(conn, cursor, statement, parameters, context, executemany):
        nonlocal changed
        sql = statement.lower()
        locks_profile = "from driverprofile" in sql and sql.rstrip().endswith("for update")
        if changed or not (locks_profile or sql.startswith("update driverprofile set taxi_paused_until")):
            return
        changed = True
        with Session(engine) as concurrent:
            profile = concurrent.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
            profile.taxi_pause_reason = quality.PAUSE_REASON_ADMIN
            profile.taxi_paused_until = admin_until
            concurrent.add(profile)
            concurrent.commit()

    event.listen(engine, "before_cursor_execute", before_update)
    try:
        response = _resolve(client, admin, report.json()["id"], keep_pause=True)
    finally:
        event.remove(engine, "before_cursor_execute", before_update)

    assert response.status_code == 200 and changed
    profile = _profile(driver["id"])
    assert profile.taxi_pause_reason == quality.PAUSE_REASON_ADMIN
    assert profile.taxi_paused_until == admin_until
    assert _deadline(driver["id"], quality.PAUSE_REASON_REVIEW) < admin_until
    assert [title for uid, title in pushes if uid == driver["id"]] == ["Такси на паузе"]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires a verified PostgreSQL row wait")
@pytest.mark.parametrize("decision,keep_pause", [("resolve", True), ("resolve", False), ("reject", False)])
def test_report_decision_preserves_severe_pause_committed_while_waiting(
        client, user_factory, pushes, admin_tg, decision, keep_pause):
    driver = user_factory("Synthetic Driver Under Review", role=UserRole.driver)
    passenger = user_factory("Synthetic Original Reporter")
    new_passenger = user_factory("Synthetic New Reporter")
    admin = user_factory("Synthetic Concurrent Moderator", role=UserRole.admin)
    report = _report(client, passenger, category="dangerous_driving",
                     order_id=_done_order(driver["id"], passenger["id"]))
    assert report.status_code == 200
    new_order_id = _done_order(driver["id"], new_passenger["id"])
    new_until = utcnow().replace(microsecond=0) + timedelta(days=quality.REVIEW_PAUSE_DAYS)
    waiting = Queue()
    pushes.clear()

    def observe_waiting(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lower()
        locks_profile = "from driverprofile" in sql and sql.rstrip().endswith("for update")
        if locks_profile or sql.startswith("update driverprofile set taxi_paused_until"):
            if waiting.empty():
                waiting.put(conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())

    def decide():
        return client.post(f"/admin/reports/{report.json()['id']}/{decision}",
                           headers=admin["auth"], json={"keep_pause": keep_pause})

    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as writer:
            profile = writer.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])
                                  .with_for_update()).one()
            writer_pid = writer.execute(text("SELECT pg_backend_pid()")).scalar_one()
            event.listen(engine, "before_cursor_execute", observe_waiting)
            try:
                action = pool.submit(decide)
                waiting_pid = waiting.get(timeout=5)
                deadline = monotonic() + 5
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                    while monotonic() < deadline:
                        blockers = observer.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": waiting_pid}).scalar_one()
                        if writer_pid in blockers:
                            break
                        sleep(0.02)
                    else:
                        pytest.fail("Resolution did not wait for the driver profile lock")
                pause = writer.get(TaxiQualityPause, (profile.id, quality.PAUSE_REASON_REVIEW))
                pause.until = new_until
                writer.add(pause)
                writer.add(Report(reporter_id=new_passenger["id"], target_user_id=driver["id"],
                                  category="safety_threat", status="new", order_id=new_order_id))
                writer.commit()
            finally:
                event.remove(engine, "before_cursor_execute", observe_waiting)
        assert action.result(timeout=8).status_code == 200

    assert _pause(driver["id"]) == (quality.PAUSE_REASON_REVIEW, new_until)
    expected = ["Жалоба не подтвердилась"] if decision == "reject" else []
    assert [title for uid, title in pushes if uid == driver["id"]] == expected


def test_ordinary_decision_can_retry_after_ladder_failure(client, user_factory, pushes, monkeypatch):
    driver = user_factory("Synthetic Ordinary Pause Driver", role=UserRole.driver)
    reporter = user_factory("Synthetic Reporter")
    admin = user_factory("Synthetic Moderator", role=UserRole.admin)
    _ensure_profile(driver["id"])
    monkeypatch.setattr(settings, "quality_pause_reports", 1)
    with Session(engine) as session:
        report = Report(reporter_id=reporter["id"], target_user_id=driver["id"],
                        category="rude", status="new")
        session.add(report)
        session.commit()
        report_id = report.id

    def fail_ladder(*args, **kwargs):
        raise RuntimeError("synthetic ladder write failure")

    with monkeypatch.context() as failing_transaction:
        failing_transaction.setattr(quality, "apply_ladder_after_resolve", fail_ladder)
        with pytest.raises(RuntimeError, match="synthetic ladder write failure"):
            _resolve(client, admin, report_id)

    with Session(engine) as session:
        assert session.get(Report, report_id).status == "new"
    assert _pause(driver["id"]) == (None, None)
    assert pushes == []

    assert _resolve(client, admin, report_id).status_code == 200
    with Session(engine) as session:
        assert session.get(Report, report_id).status == "resolved"
    assert _pause(driver["id"])[0] == quality.PAUSE_REASON_REPORTS
    assert pushes.count((driver["id"], "Такси на паузе")) == 1


def test_unpaid_decision_runs_commission_step_before_pause_notice(client, user_factory, pushes, monkeypatch):
    from app import debt

    driver = user_factory("Synthetic Driver", role=UserRole.driver)
    target = user_factory("Synthetic Target Driver", role=UserRole.driver)
    admin = user_factory("Synthetic Moderator", role=UserRole.admin)
    order_id = _done_order(driver["id"], target["id"])
    _ensure_profile(target["id"])
    monkeypatch.setattr(settings, "quality_pause_reports", 1)
    with Session(engine) as session:
        report = Report(reporter_id=driver["id"], target_user_id=target["id"],
                        order_id=order_id, category="unpaid", status="new")
        session.add(report)
        session.commit()
        report_id = report.id

    processed_orders = []

    def record_commission_step(session, processed_order_id):
        with Session(engine) as observer:
            assert observer.get(Report, report_id).status == "resolved"
        processed_orders.append(processed_order_id)

    def fail_notice(*args, **kwargs):
        raise RuntimeError("synthetic pause notice failure")

    monkeypatch.setattr(debt, "void_debt_for_order", record_commission_step)
    monkeypatch.setattr(quality, "tell_ladder_pause", fail_notice)
    with pytest.raises(RuntimeError, match="synthetic pause notice failure"):
        _resolve(client, admin, report_id)

    assert processed_orders == [order_id]
    assert _pause(target["id"])[0] == quality.PAUSE_REASON_REPORTS


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires concurrent PostgreSQL transactions")
def test_mixed_report_decisions_preserve_the_ladder_threshold(
        client, user_factory, pushes, admin_tg, monkeypatch):
    driver_id = user_factory("Synthetic Driver", role=UserRole.driver)["id"]
    reporter = user_factory("Synthetic Reporter")
    admin = user_factory("Synthetic Moderator", role=UserRole.admin)
    _ensure_profile(driver_id)
    monkeypatch.setattr(settings, "quality_pause_reports", 3)
    now = utcnow()
    severe_order = _done_order(driver_id, reporter["id"])
    opening = _report(client, reporter, category="dangerous_driving", order_id=severe_order)
    assert opening.status_code == 200
    with Session(engine) as session:
        session.add(Report(reporter_id=reporter["id"], target_user_id=driver_id,
                           category="rude", status="resolved", resolved_at=now))
        ordinary = Report(reporter_id=reporter["id"], target_user_id=driver_id,
                          category="rude", status="new")
        session.add(ordinary)
        session.commit()
        ordinary_id = ordinary.id
    pushes.clear()

    first_counted = Queue()
    ordinary_started = Queue()
    first_seen = Event()
    finish_first = Event()
    count = quality.resolved_report_times
    apply_ladder = quality.apply_ladder_after_resolve

    def hold_severe_decision(session, target_id, since, categories=None):
        times = count(session, target_id, since, categories)
        if target_id == driver_id and not first_seen.is_set():
            first_seen.set()
            first_counted.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert finish_first.wait(timeout=10)
        return times

    def track_ordinary_decision(session, target_id, now=None, *, defer_commit=False):
        if target_id == driver_id and first_seen.is_set():
            ordinary_started.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
        return apply_ladder(session, target_id, now, defer_commit=defer_commit)

    monkeypatch.setattr(quality, "resolved_report_times", hold_severe_decision)
    monkeypatch.setattr(quality, "apply_ladder_after_resolve", track_ordinary_decision)
    with ThreadPoolExecutor(max_workers=2) as pool:
        severe = pool.submit(_resolve, client, admin, opening.json()["id"])
        waited = False
        try:
            severe_pid = first_counted.get(timeout=5)
            ordinary = pool.submit(_resolve, client, admin, ordinary_id)
            ordinary_pid = ordinary_started.get(timeout=5)
            deadline = monotonic() + 5
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                while monotonic() < deadline and not ordinary.done():
                    blockers = observer.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": ordinary_pid},
                    ).scalar_one()
                    if severe_pid in blockers:
                        waited = True
                        break
                    sleep(0.02)
        finally:
            finish_first.set()
        assert severe.result(timeout=8).status_code == 200
        assert ordinary.result(timeout=8).status_code == 200

    reason, until = _pause(driver_id, now)
    assert reason == quality.PAUSE_REASON_REPORTS
    assert until > now
    assert waited
    assert pushes.count((driver_id, "Такси на паузе")) == 1


def test_severe_reject_releases_review_pause(client, user_factory, pushes, admin_tg):
    d = user_factory("SevRejDrv", role=UserRole.driver)
    pax = user_factory("SevRejPax")
    admin = user_factory("SevRejAdmin", role=UserRole.admin)
    oid = _done_order(d["id"], pax["id"])
    rid = _report(client, pax, category="kicked_out", order_id=oid).json()["id"]
    assert _pause(d["id"])[0] == quality.PAUSE_REASON_REVIEW
    assert client.post(f"/admin/reports/{rid}/reject", headers=admin["auth"], json={}).status_code == 200
    assert _pause(d["id"]) == (None, None)  # Отклонили → не наказываем.
    with Session(engine) as s:
        assert s.get(Report, rid).status == "rejected"


def test_admin_quality_pause_unpause_and_rights(client, user_factory):
    d = user_factory("PauseDrv", role=UserRole.driver)
    _ensure_profile(d["id"])
    admin = user_factory("PauseAdmin", role=UserRole.admin)
    mortal = user_factory("PauseMortal")
    # IDOR: не-админ не может ставить/снимать паузу и разбирать жалобы.
    assert client.post(f"/admin/quality/{d['id']}/pause", headers=mortal["auth"],
                       json={"hours": 5}).status_code == 403
    assert client.post(f"/admin/quality/{d['id']}/unpause", headers=mortal["auth"]).status_code == 403
    assert client.post("/admin/reports/1/resolve", headers=mortal["auth"],
                       json={"resolution": "x"}).status_code == 403
    assert client.post("/admin/reports/1/reject", headers=mortal["auth"], json={}).status_code == 403
    # Админ: пауза → продление → снятие. На пассажира (без профиля водителя) — 404.
    r = client.post(f"/admin/quality/{d['id']}/pause", headers=admin["auth"], json={"hours": 48})
    assert r.status_code == 200 and r.json()["reason"] == "admin"
    assert _pause(d["id"])[0] == quality.PAUSE_REASON_ADMIN
    assert client.post(f"/admin/quality/{d['id']}/unpause", headers=admin["auth"]).status_code == 200
    assert _pause(d["id"]) == (None, None)
    assert client.post(f"/admin/quality/{mortal['id']}/pause", headers=admin["auth"],
                       json={"hours": 5}).status_code == 404
    # Разбор несуществующей жалобы — 404.
    assert client.post("/admin/reports/9999999/resolve", headers=admin["auth"],
                       json={"resolution": "x"}).status_code == 404


@pytest.mark.parametrize("legacy_reason", [None, "unclassified"])
def test_unknown_legacy_pause_keeps_its_saved_deadline(client, user_factory, legacy_reason, pushes):
    driver = user_factory("Legacy Paused Driver", role=UserRole.driver)
    admin = user_factory("Pause Operator", role=UserRole.admin)
    _ensure_profile(driver["id"])
    end = utcnow().replace(microsecond=0) + timedelta(hours=12)
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        profile.taxi_paused_until = end
        profile.taxi_pause_reason = legacy_reason
        session.commit()
    assert client.post(f"/admin/quality/{driver['id']}/pause", headers=admin["auth"], json={"hours": 24}).status_code == 200
    pushes.clear()
    result = client.post(f"/admin/quality/{driver['id']}/unpause", headers=admin["auth"])
    assert result.status_code == 200
    assert result.json() == {"ok": True, "taxi_paused_until": end.isoformat(), "reason": quality.PAUSE_REASON_LEGACY}
    assert _pause(driver["id"], end) == (None, None)
    assert not pushes


def test_admin_removes_only_manual_pause_and_never_announces_false_availability(client, user_factory, pushes):
    driver = user_factory("Mixed Pauses Driver", role=UserRole.driver)
    admin = user_factory("Pause Operator", role=UserRole.admin)
    _ensure_profile(driver["id"])
    now = utcnow().replace(microsecond=0)
    review_end = now + timedelta(hours=18)
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        profile.taxi_paused_until = now + timedelta(hours=36)
        profile.taxi_pause_reason = quality.PAUSE_REASON_ADMIN
        session.commit()
        quality.pause_taxi(session, driver["id"], 18, quality.PAUSE_REASON_REVIEW, now)
    pushes.clear()

    for _ in range(2):
        result = client.post(f"/admin/quality/{driver['id']}/unpause", headers=admin["auth"])
        assert result.status_code == 200
        assert result.json() == {"ok": True, "taxi_paused_until": review_end.isoformat(),
                                 "reason": quality.PAUSE_REASON_REVIEW}
    assert _profile(driver["id"]).taxi_paused_until is None
    assert _deadline(driver["id"], quality.PAUSE_REASON_REVIEW) == review_end
    with Session(engine) as session:
        assert quality.under_severe_review(session, driver["id"], now)
    assert not pushes


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row-lock observation")
def test_unpause_waits_for_independent_severe_review(client, user_factory, pushes):
    driver = user_factory("Driver with a concurrent review", role=UserRole.driver)
    admin = user_factory("Pause Operator", role=UserRole.admin)
    _ensure_profile(driver["id"])
    now = utcnow().replace(microsecond=0)
    review_end = now + timedelta(hours=18)
    with Session(engine) as seed:
        quality.pause_taxi(seed, driver["id"], 36, quality.PAUSE_REASON_ADMIN, now)
    pushes.clear()
    waiting = Queue()

    def observe_wait(conn, _cursor, statement, *_args):
        sql = statement.lower()
        if "from driverprofile" in sql and sql.rstrip().endswith("for update") and waiting.empty():
            waiting.put(conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())

    def remove_manual():
        return client.post(f"/admin/quality/{driver['id']}/unpause", headers=admin["auth"])

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as writer:
        writer_pid = writer.execute(text("SELECT pg_backend_pid()")).scalar_one()
        _, applied = quality._extend_taxi_pause(
            writer, driver["id"], 18, quality.PAUSE_REASON_REVIEW, now, defer_commit=True,
        )
        assert applied == quality.PAUSE_REASON_REVIEW
        event.listen(engine, "before_cursor_execute", observe_wait)
        try:
            action = pool.submit(remove_manual)
            waiter_pid = waiting.get(timeout=5)
            deadline = monotonic() + 5
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                while monotonic() < deadline:
                    blockers = observer.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter_pid}).scalar_one()
                    if writer_pid in blockers:
                        break
                    sleep(0.02)
                else:
                    pytest.fail("Manual unpause did not wait for the driver profile lock")
        finally:
            writer.commit()
            event.remove(engine, "before_cursor_execute", observe_wait)
        result = action.result(timeout=8)
    assert result.status_code == 200
    assert result.json() == {"ok": True, "taxi_paused_until": review_end.isoformat(),
                             "reason": quality.PAUSE_REASON_REVIEW}
    assert _deadline(driver["id"], quality.PAUSE_REASON_ADMIN) is None
    assert _deadline(driver["id"], quality.PAUSE_REASON_REVIEW) == review_end
    assert not pushes


@pytest.mark.parametrize("interleaving", ["assign_review", "clear_admin", "extend_admin"])
def test_taxi_pause_notification_discards_transition_superseded_before_record(
        user_factory, monkeypatch, interleaving):
    driver_id = user_factory("Synthetic out-of-order pause notification", role=UserRole.driver)["id"]
    _ensure_profile(driver_id)
    now = utcnow().replace(microsecond=0)
    original_publish = quality.push_notification
    verdicts = []
    delivered = []

    def before_record(session, user_id, *args, **kwargs):
        record_if = kwargs.pop("record_if")
        with Session(engine) as intervening:
            if interleaving == "assign_review":
                quality._extend_taxi_pause(intervening, user_id, 12, quality.PAUSE_REASON_REVIEW, now)
            elif interleaving == "extend_admin":
                quality._extend_taxi_pause(intervening, user_id, 48, quality.PAUSE_REASON_ADMIN, now)
            else:
                quality._lock_review_profile(intervening, user_id)
                profile = quality._profile(intervening, user_id)
                quality._remove_taxi_pause(intervening, profile, quality.PAUSE_REASON_ADMIN, now)
                intervening.commit()

        def record_if_current(recording):
            valid = record_if(recording)
            verdicts.append(valid)
            return valid

        original_publish(session, user_id, *args, record_if=record_if_current, **kwargs)

    monkeypatch.setattr(quality, "push_notification", before_record)
    monkeypatch.setattr(services, "_send_notification_push", lambda *args, **kwargs: delivered.append(args))
    with Session(engine) as action:
        if interleaving == "assign_review":
            quality._extend_taxi_pause(action, driver_id, 24, quality.PAUSE_REASON_ADMIN, now)
            quality.unpause_taxi(action, driver_id)
        else:
            quality.pause_taxi(action, driver_id, hours=24, now=now)

    with Session(engine) as s:
        assert s.exec(select(Notification).where(Notification.user_id == driver_id)).all() == []
    assert verdicts == [False]
    assert delivered == []


# ============================ 5. Пассажирские страйки за жалобы ============================
def test_passenger_no_show_reports_pause_orders_pooling_ok(client, user_factory, pushes):
    """3 resolved no_show-жалобы на пассажира → такси-заказы на паузе (B3-механика);
    /me/restrictions показывает orders_pause; попутка не затронута (бронь — отдельный поток)."""
    pax = user_factory("StrikePax")
    admin = user_factory("StrikeAdmin", role=UserRole.admin)
    for i in range(settings.strike_limit):
        d = user_factory(f"StrikeDrv{i}", role=UserRole.driver)
        oid = _done_order(d["id"], pax["id"])
        rid = _report(client, d, category="no_show", order_id=oid).json()["id"]
        assert _resolve(client, admin, rid).status_code == 200
    r = client.post("/instant/orders", headers=pax["auth"], json=_order_body())
    assert r.status_code == 403
    # Ошибка двуязычная: detail={ru, ba}. Проверяем ОБА языка — иначе можно потерять
    # башкирскую половину и не заметить (правило «две отдельные строки», не одна).
    detail = r.json()["detail"]
    assert "пауз" in detail["ru"].lower()
    assert detail["ba"].strip(), "башкирский текст паузы пуст"
    items = client.get("/me/restrictions", headers=pax["auth"]).json()["items"]
    assert any(it["kind"] == "orders_pause" for it in items)


def test_restrictions_empty_when_clean(client, user_factory):
    u = user_factory("CleanUser")
    payload = client.get("/me/restrictions", headers=u["auth"]).json()
    assert payload["items"] == []
    assert client.get("/me/restrictions").status_code in (401, 403)   # без токена нельзя
