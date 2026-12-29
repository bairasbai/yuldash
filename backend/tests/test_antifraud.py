"""Тесты анти-фрода (батч B8): баны устройств, сигнал нового устройства, анти-телепорт GPS,
реферал-фрод, кап оценок пары, анти-фишинг чата, «не заплатил», contact-then-cancel,
бейдж «Юлдаш ✓». Это безопасность — покрываем плотно, включая IDOR всех новых ручек."""
from datetime import timedelta

import fakeredis
import pytest
from sqlmodel import Session, select

from app import antifraud as af
from app import instant_service as isv
from app.db import engine
from app.models import (
    Rating,
    Booking, BookingStatus, InstantOrder, InstantOrderStatus, ReferralBonus, Ride, User, UserRole,
)
from app.routers.referral import reward_driver_referral
from app.timeutil import local_date, utcnow


@pytest.fixture
def fake_redis():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    isv._redis_override = r
    yield r
    isv._redis_override = None


_phone_counter = {"n": 0}


def _fresh_phone() -> str:
    _phone_counter["n"] += 1
    return f"+7900555{_phone_counter['n']:04d}"


def _login(client, phone, device="", name="Пользователь"):
    """Полный OTP-вход (регистрация при первом входе) с заголовком X-Device-Id."""
    headers = {"X-Device-Id": device} if device else {}
    r = client.post("/auth/request-code", json={"phone": phone}, headers=headers)
    if r.status_code != 200:
        return r
    code = r.json()["dev_code"]
    return client.post("/auth/verify", json={"phone": phone, "code": code, "name": name},
                       headers=headers)


def _last_device(user_id: int):
    with Session(engine) as s:
        return s.get(User, user_id).last_device_id


# ============================ B8-1: бан устройства ============================
def test_login_fixes_device_on_user(client):
    phone = _fresh_phone()
    r = _login(client, phone, device="dev-fix-1")
    assert r.status_code == 200
    assert _last_device(r.json()["user"]["id"]) == "dev-fix-1"


def test_device_ban_blocks_registration_and_login(client, user_factory):
    admin = user_factory("Admin", role=UserRole.admin)
    phone = _fresh_phone()
    r = _login(client, phone, device="dev-ban-1")
    assert r.status_code == 200
    uid = r.json()["user"]["id"]

    # Админ банит по user_id → баним его последнее устройство (галочка «баним и устройство»).
    r = client.post("/admin/bans/device", headers=admin["auth"],
                    json={"user_id": uid, "reason": "мошенничество"})
    assert r.status_code == 200
    assert r.json()["device_id"] == "dev-ban-1"

    # Повторный вход тем же номером с забаненного устройства → 403 ещё на request-code.
    r = client.post("/auth/request-code", json={"phone": phone}, headers={"X-Device-Id": "dev-ban-1"})
    assert r.status_code == 403
    # Отказ двуязычный: detail={ru, ba}. Проверяем ОБЕ половины — иначе можно потерять
    # башкирскую и не заметить. Человек читает это, когда не может войти вообще.
    detail = r.json()["detail"]
    assert "поддержк" in detail["ru"]
    assert detail["ba"].strip(), "башкирский текст блокировки пуст"

    # Обход бана НОВЫМ номером с того же устройства (ban evasion) → тоже 403.
    r = _login(client, _fresh_phone(), device="dev-ban-1")
    assert r.status_code == 403

    # Другое (чистое) устройство — регистрация работает: бан не задел честных.
    r = _login(client, _fresh_phone(), device="dev-clean-1")
    assert r.status_code == 200


def test_device_ban_blocks_telegram_login_too(client, user_factory):
    admin = user_factory("Admin", role=UserRole.admin)
    client.post("/admin/bans/device", headers=admin["auth"],
                json={"device_id": "dev-tg-ban", "reason": "спам"})
    # tg/verify с забаненного устройства режется ДО проверки кода.
    r = client.post("/auth/tg/verify", json={"request_id": "whatever", "code": "000000"},
                    headers={"X-Device-Id": "dev-tg-ban"})
    assert r.status_code == 403


def test_device_unban_restores_access(client, user_factory):
    admin = user_factory("Admin", role=UserRole.admin)
    client.post("/admin/bans/device", headers=admin["auth"],
                json={"device_id": "dev-unban-1", "reason": "ошибка"})
    assert _login(client, _fresh_phone(), device="dev-unban-1").status_code == 403
    r = client.delete("/admin/bans/device/dev-unban-1", headers=admin["auth"])
    assert r.status_code == 200
    assert _login(client, _fresh_phone(), device="dev-unban-1").status_code == 200
    # Повторное снятие → 404 (бана уже нет).
    assert client.delete("/admin/bans/device/dev-unban-1", headers=admin["auth"]).status_code == 404


def test_ban_device_idempotent_and_listed(client, user_factory):
    admin = user_factory("Admin", role=UserRole.admin)
    r1 = client.post("/admin/bans/device", headers=admin["auth"],
                     json={"device_id": "dev-idem-1", "reason": "раз"})
    r2 = client.post("/admin/bans/device", headers=admin["auth"],
                     json={"device_id": "dev-idem-1", "reason": "два"})
    assert r1.status_code == r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]          # идемпотентно — второй бан не плодит строк
    bans = client.get("/admin/bans", headers=admin["auth"]).json()
    assert any(b["device_id"] == "dev-idem-1" for b in bans)


def test_ban_user_without_device_conflict(client, user_factory):
    admin = user_factory("Admin", role=UserRole.admin)
    ghost = user_factory("БезУстройства")   # ни разу не входил с X-Device-Id
    r = client.post("/admin/bans/device", headers=admin["auth"],
                    json={"user_id": ghost["id"], "reason": "-"})
    assert r.status_code == 409


def test_bans_endpoints_admin_only(client, user_factory):
    mortal = user_factory("НеАдмин")
    assert client.post("/admin/bans/device", headers=mortal["auth"],
                       json={"device_id": "x", "reason": "-"}).status_code == 403
    assert client.get("/admin/bans", headers=mortal["auth"]).status_code == 403
    assert client.delete("/admin/bans/device/x", headers=mortal["auth"]).status_code == 403


def test_login_without_device_header_still_works(client):
    """Старый клиент без X-Device-Id не ломается (и не наказывается)."""
    r = _login(client, _fresh_phone(), device="")
    assert r.status_code == 200


# ============================ B8-2: сигнал входа с нового устройства ============================
@pytest.fixture
def signal_spy(monkeypatch):
    """Перехват push+SMS сигнала нового устройства (antifraud импортирует из services локально)."""
    calls = {"push": [], "sms": []}

    def capture_push(session, uid, title, body, data=None, **kw):
        calls["push"].append((uid, title, body, data))

    monkeypatch.setattr("app.services.send_push", capture_push)
    monkeypatch.setattr("app.services.send_text",
                        lambda phone, text: calls["sms"].append((phone, text)))
    return calls


def test_new_device_login_signals_push_and_sms(client, signal_spy, sms_retry_elapsed):
    phone = _fresh_phone()
    r = _login(client, phone, device="dev-sig-A")
    assert r.status_code == 200
    uid = r.json()["user"]["id"]
    assert signal_spy == {"push": [], "sms": []}

    sms_retry_elapsed()
    r = _login(client, phone, device="dev-sig-B")   # вход с ДРУГОГО устройства
    assert r.status_code == 200              # не блокируем — только сигнал
    assert signal_spy["push"] == [(
        uid,
        "Вход с нового устройства",
        "Вход в Юлдаш с нового устройства. Это не ты — смени номер и напиши в поддержку.",
        {"private": "1"},
    )]
    assert signal_spy["sms"] == [(
        phone,
        "Юлдаш: Вход в Юлдаш с нового устройства. Это не ты — смени номер и напиши в поддержку. · "
        "Юлдашҡа яңы ҡоролмандан инеү. Был һин түгел икән — номерҙы алмаштыр һәм ярҙам хеҙмәтенә яҙ.",
    )]
    assert _last_device(uid) == "dev-sig-B"  # устройство перефиксировано

    sms_retry_elapsed()
    assert _login(client, phone, device="dev-sig-B").status_code == 200
    assert len(signal_spy["push"]) == 1 and len(signal_spy["sms"]) == 1


def test_same_device_login_no_signal(client, signal_spy, sms_retry_elapsed):
    phone = _fresh_phone()
    assert _login(client, phone, device="dev-same-1").status_code == 200
    sms_retry_elapsed()
    assert _login(client, phone, device="dev-same-1").status_code == 200
    assert signal_spy["push"] == [] and signal_spy["sms"] == []


# ============================ B8-3: анти-телепорт GPS ============================
def test_teleport_filter_honest_track_passes(fake_redis):
    """Честный водитель ~55 км/ч, точки раз в 10 секунд — всё проходит."""
    ts = 1_000_000.0
    assert af.teleport_filter(fake_redis, 42, 52.0000, 58.0, ts)
    assert af.teleport_filter(fake_redis, 42, 52.0014, 58.0, ts + 10)
    assert af.teleport_filter(fake_redis, 42, 52.0028, 58.0, ts + 20)
    assert af.gps_suspects_today(fake_redis) == 0


def test_teleport_filter_blocks_and_flags(fake_redis):
    """Телепорт (111 км за 5 с) игнорируется; якорь не двигается; 3 за час → флаг админу."""
    ts = 1_000_000.0
    assert af.teleport_filter(fake_redis, 43, 52.0, 58.0, ts)
    assert not af.teleport_filter(fake_redis, 43, 53.0, 58.0, ts + 5)
    assert not af.teleport_filter(fake_redis, 43, 53.0, 58.0, ts + 10)   # якорь всё ещё честный
    assert af.gps_suspects_today(fake_redis) == 0                        # 2 — ещё не флаг
    assert not af.teleport_filter(fake_redis, 43, 54.0, 58.0, ts + 15)
    assert af.gps_suspects_today(fake_redis) == 1                        # 3-й — пометили


def test_teleport_filter_first_point_after_pause_ok(fake_redis):
    """Честного не роняем: после паузы 2 часа переезд на 111 км — это 55 км/ч, проходит."""
    ts = 1_000_000.0
    assert af.teleport_filter(fake_redis, 44, 52.0, 58.0, ts)
    assert af.teleport_filter(fake_redis, 44, 53.0, 58.0, ts + 7200)


def test_track_guard_ws_mirror(fake_redis):
    """TrackGuard (WS-треки) — та же физика: честный кадр идёт, телепорт-кадр глушится."""
    g = af.TrackGuard(user_id=45)
    ts = 1_000_000.0
    assert g.ok(52.0000, 58.0, ts)
    assert g.ok(52.0014, 58.0, ts + 10)          # ~55 км/ч — честно
    assert not g.ok(53.0, 58.0, ts + 20)          # телепорт — кадр не ретранслируем
    assert g.ok(52.0028, 58.0, ts + 30)           # честный продолжает ехать как ни в чём не бывало


@pytest.mark.parametrize(("speed_kmh", "accepted", "suspicions"), [
    (150, True, 0),
    (160, True, 0),
    (161, False, 0),
    (180, False, 0),
    (200, False, 0),
    (210, False, 1),
])
def test_track_guard_trip_quality_speed_boundary(monkeypatch, fake_redis, speed_kmh, accepted, suspicions):
    monkeypatch.setattr("app.services.haversine_km", lambda lat1, lng1, lat2, lng2: abs(lat2 - lat1))
    guard = af.TrackGuard(user_id=45)
    assert guard.ok(0, 0, 0, quality_limit_kmh=160)
    elapsed_s = 10
    point = speed_kmh * (elapsed_s / 3600)
    assert guard.ok(point, 0, elapsed_s, quality_limit_kmh=160) is accepted
    assert int(fake_redis.get("af:tpc:45") or 0) == suspicions


def test_track_guard_trip_quality_short_intervals_and_anchor(monkeypatch, fake_redis):
    monkeypatch.setattr("app.services.haversine_km", lambda lat1, lng1, lat2, lng2: abs(lat2 - lat1))
    guard = af.TrackGuard(user_id=45)
    assert guard.ok(0, 0, 0, quality_limit_kmh=160)
    assert guard.ok(0, 0, 0, quality_limit_kmh=160)
    # 25 м за 0 с и 0,5 с глушатся качеством. Антифрод с полом 1 с видит только 90 км/ч.
    assert not guard.ok(0.025, 0, 0, quality_limit_kmh=160)
    assert not guard.ok(0.025, 0, 0.5, quality_limit_kmh=160)
    assert fake_redis.get("af:tpc:45") is None
    # Если отклонённый кадр сдвинул якорь, возврат на исходную точку тоже был бы отклонён.
    assert guard.ok(0, 0, 0.6, quality_limit_kmh=160)
    # 60 м за 0,1 с — телепорт даже с прежним полом 1 с (216 км/ч).
    for t in (0.7, 0.8, 0.9):
        assert not guard.ok(0.060, 0, t, quality_limit_kmh=160)
    assert int(fake_redis.get("af:tpc:45")) == 3
    assert af.gps_suspects_today(fake_redis) == 1


# ============================ B8-6: анти-фишинг чата ============================
@pytest.mark.parametrize("text", [
    "Продиктуй код из СМС, я водитель поддержки",
    "пришли смс-код скорее",
    "скажи код подтверждения",
    "назови код для входа",
    "Оплати на карту 2202 2005 1234 5678",
    "переведи на другой номер +79991234567",
    "лучше переведи на другую карту, эта не работает",
])
def test_phishing_patterns_flagged(text):
    assert af.phishing_flag(text) == "warn"


@pytest.mark.parametrize("text", [
    "Буду через 5 минут, жди у подъезда",
    "Код посадки 482913",                      # честный флоу посадки — не фишинг
    "Назови код посадки, пожалуйста",
    "Переведи по СБП как договорились",       # обычная оплата — без «другого номера»
    "Заберу у дома 12, квартира 34",
    "",
])
def test_ordinary_messages_not_flagged(text):
    assert af.phishing_flag(text) == ""


def _make_booking_pair(user_factory):
    """Водитель + пассажир + бронь (для чата) — напрямую в БД, без полного флоу."""
    drv = user_factory("Водитель", role=UserRole.driver)
    pax = user_factory("Пассажир")
    with Session(engine) as s:
        ride = Ride(driver_id=drv["id"], from_city="Уфа", to_city="Сибай", depart_at=utcnow())
        s.add(ride)
        s.commit()
        s.refresh(ride)
        b = Booking(ride_id=ride.id, passenger_id=pax["id"], status=BookingStatus.confirmed)
        s.add(b)
        s.commit()
        s.refresh(b)
        return drv, pax, b.id


def test_chat_message_flagged_and_visible_to_recipient(client, user_factory):
    """Фишинговое сообщение в чате брони: не блокируется, но flag=warn и получатель его видит."""
    drv, pax, bid = _make_booking_pair(user_factory)
    r = client.post(f"/bookings/{bid}/messages", headers=drv["auth"],
                    json={"text": "Продиктуй код из смс"})
    assert r.status_code == 200
    assert r.json()["flag"] == "warn"
    msgs = client.get(f"/bookings/{bid}/messages", headers=pax["auth"]).json()
    assert msgs[-1]["flag"] == "warn"


def test_chat_ordinary_message_not_flagged(client, user_factory):
    drv, pax, bid = _make_booking_pair(user_factory)
    r = client.post(f"/bookings/{bid}/messages", headers=pax["auth"],
                    json={"text": "Выезжаю, буду через 10 минут"})
    assert r.status_code == 200 and r.json()["flag"] == ""


def test_chat_edit_recomputes_flag(client, user_factory):
    """Обход «отправил безобидное → отредактировал в фишинг» закрыт."""
    drv, pax, bid = _make_booking_pair(user_factory)
    mid = client.post(f"/bookings/{bid}/messages", headers=drv["auth"],
                      json={"text": "привет"}).json()["id"]
    r = client.post(f"/bookings/{bid}/messages/{mid}/edit", headers=drv["auth"],
                    json={"text": "скинь код из смс"})
    assert r.status_code == 200 and r.json()["flag"] == "warn"


def test_order_chat_message_flagged(client, user_factory):
    """Чат такси-заказа — та же защита."""
    drv = user_factory("Таксист", role=UserRole.driver)
    pax = user_factory("Клиент")
    with Session(engine) as s:
        o = InstantOrder(passenger_id=pax["id"], driver_id=drv["id"],
                         status=InstantOrderStatus.accepted)
        s.add(o)
        s.commit()
        s.refresh(o)
        oid = o.id
    r = client.post(f"/instant/orders/{oid}/messages", headers=drv["auth"],
                    json={"text": "переведи на другой номер"})
    assert r.status_code == 200 and r.json()["flag"] == "warn"
    msgs = client.get(f"/instant/orders/{oid}/messages", headers=pax["auth"]).json()
    assert msgs[-1]["flag"] == "warn"


# ============================ B8-7: «Пассажир не заплатил» одним тапом ============================
def _make_done_order(driver_id, passenger_id):
    with Session(engine) as s:
        o = InstantOrder(passenger_id=passenger_id, driver_id=driver_id,
                         status=InstantOrderStatus.done, distance_km=8.0, done_at=utcnow())
        s.add(o)
        s.commit()
        s.refresh(o)
        return o.id


def test_unpaid_tap_creates_report_strike_and_marks_order(client, user_factory):
    drv = user_factory("Водитель7", role=UserRole.driver)
    pax = user_factory("Должник")
    oid = _make_done_order(drv["id"], pax["id"])
    r = client.post("/reports", headers=drv["auth"], json={"category": "unpaid", "order_id": oid})
    assert r.status_code == 200
    rid = r.json()["id"]
    # Дедуп: повторный тап → та же жалоба, вторая не создаётся.
    r2 = client.post("/reports", headers=drv["auth"], json={"category": "unpaid", "order_id": oid})
    assert r2.status_code == 200 and r2.json()["id"] == rid
    with Session(engine) as s:
        assert s.get(InstantOrder, oid).unpaid_reported is True   # пометка на заказе
    # Страйк действует сразу (механика B3/B5): 3 unpaid по трём поездкам → пауза заказов.
    from app import quality
    oid2 = _make_done_order(drv["id"], pax["id"])
    oid3 = _make_done_order(drv["id"], pax["id"])
    client.post("/reports", headers=drv["auth"], json={"category": "unpaid", "order_id": oid2})
    client.post("/reports", headers=drv["auth"], json={"category": "unpaid", "order_id": oid3})
    with Session(engine) as s:
        assert quality.passenger_pause_until(s, pax["id"]) is not None
    # Пассажир с паузой не может создать новый заказ (403) — переиспользованная механика B3.
    r = client.post("/instant/orders", headers=pax["auth"], json={
        "from_lat": 52.591, "from_lng": 58.317, "to_lat": 52.716, "to_lng": 58.664,
    })
    assert r.status_code == 403


def test_unpaid_tap_only_driver_and_only_done(client, user_factory):
    drv = user_factory("Водитель7б", role=UserRole.driver)
    pax = user_factory("Пассажир7б")
    # Не done → 409.
    with Session(engine) as s:
        o = InstantOrder(passenger_id=pax["id"], driver_id=drv["id"],
                         status=InstantOrderStatus.onboard)
        s.add(o)
        s.commit()
        s.refresh(o)
        active_oid = o.id
    r = client.post("/reports", headers=drv["auth"], json={"category": "unpaid", "order_id": active_oid})
    assert r.status_code == 409
    # Пассажир не может отметить unpaid по своей поездке (только водитель).
    done_oid = _make_done_order(drv["id"], pax["id"])
    r = client.post("/reports", headers=pax["auth"], json={"category": "unpaid", "order_id": done_oid})
    assert r.status_code == 403
    # Чужой пользователь вообще не участник → 403 (IDOR).
    stranger = user_factory("Чужой7")
    r = client.post("/reports", headers=stranger["auth"], json={"category": "unpaid", "order_id": done_oid})
    assert r.status_code == 403


def test_unpaid_tap_on_booking(client, user_factory):
    """Попутка: водитель отмечает «не заплатил» по done-брони; дедуп; пометка на брони."""
    drv, pax, bid = _make_booking_pair(user_factory)
    with Session(engine) as s:   # довозим бронь до done
        b = s.get(Booking, bid)
        b.status = BookingStatus.done
        s.add(b)
        s.commit()
    r = client.post("/reports", headers=drv["auth"], json={"category": "unpaid", "booking_id": bid})
    assert r.status_code == 200
    rid = r.json()["id"]
    assert client.post("/reports", headers=drv["auth"],
                       json={"category": "unpaid", "booking_id": bid}).json()["id"] == rid
    with Session(engine) as s:
        assert s.get(Booking, bid).unpaid_reported is True
    # Пассажир попутки отметить unpaid не может.
    r = client.post("/reports", headers=pax["auth"], json={"category": "unpaid", "booking_id": bid})
    assert r.status_code == 403


def test_unpaid_strike_disappears_after_admin_reject(client, user_factory):
    """Честность: админ отклонил жалобу → страйк исчезает (человек в контуре)."""
    from app import quality
    drv = user_factory("Водитель7в", role=UserRole.driver)
    pax = user_factory("Оклеветанный")
    admin = user_factory("Admin", role=UserRole.admin)
    ids = [_make_done_order(drv["id"], pax["id"]) for _ in range(3)]
    report_ids = [
        client.post("/reports", headers=drv["auth"],
                    json={"category": "unpaid", "order_id": oid}).json()["id"]
        for oid in ids
    ]
    with Session(engine) as s:
        assert quality.passenger_pause_until(s, pax["id"]) is not None
    for rid in report_ids:
        assert client.post(f"/admin/reports/{rid}/reject", headers=admin["auth"], json={}).status_code == 200
    with Session(engine) as s:
        assert quality.passenger_pause_until(s, pax["id"]) is None


# ============================ B8-8: contact-then-cancel («увод мимо приложения») ============================
def test_order_cancel_after_accept_flagged(client, user_factory):
    """Такси: отмена ПОСЛЕ accept (телефон/чат открыты) → contact_then_cancel на заказе."""
    drv = user_factory("Водитель8", role=UserRole.driver)
    pax = user_factory("Пассажир8")
    with Session(engine) as s:
        o = InstantOrder(passenger_id=pax["id"], driver_id=drv["id"],
                         status=InstantOrderStatus.accepted, accepted_at=utcnow())
        s.add(o)
        s.commit()
        s.refresh(o)
        oid = o.id
    r = client.post(f"/instant/orders/{oid}/cancel", headers=pax["auth"], json={"reason": ""})
    assert r.status_code == 200
    assert r.json()["contact_then_cancel"] is True   # клиент покажет мягкий баннер
    with Session(engine) as s:
        assert s.get(InstantOrder, oid).contact_then_cancel is True


def test_order_cancel_before_accept_not_flagged(client, user_factory):
    """Отмена ДО accept (контакты ещё закрыты) — честная, флага нет."""
    pax = user_factory("Пассажир8б")
    with Session(engine) as s:
        o = InstantOrder(passenger_id=pax["id"], status=InstantOrderStatus.searching)
        s.add(o)
        s.commit()
        s.refresh(o)
        oid = o.id
    r = client.post(f"/instant/orders/{oid}/cancel", headers=pax["auth"], json={"reason": ""})
    assert r.status_code == 200
    assert r.json()["contact_then_cancel"] is False


def test_booking_cancel_after_contact_flagged_and_in_pulse(client, user_factory):
    """Попутка: отмена подтверждённой брони (телефон открыт) → флаг; счётчик в админ-пульсе."""
    drv, pax, bid = _make_booking_pair(user_factory)   # бронь confirmed → контакт открыт
    r = client.post(f"/bookings/{bid}/cancel", headers=pax["auth"])
    assert r.status_code == 200
    assert r.json()["contact_then_cancel"] is True
    admin = user_factory("Admin", role=UserRole.admin)
    pulse = client.get("/admin/taxi/pulse", headers=admin["auth"]).json()
    assert pulse["contact_then_cancel_today"] >= 1


def test_booking_cancel_pending_without_chat_not_flagged(client, user_factory):
    """Pending-бронь без переписки: контакт не открывался — отмена без флага."""
    drv = user_factory("Водитель8в", role=UserRole.driver)
    pax = user_factory("Пассажир8в")
    with Session(engine) as s:
        ride = Ride(driver_id=drv["id"], from_city="Уфа", to_city="Сибай", depart_at=utcnow())
        s.add(ride)
        s.commit()
        s.refresh(ride)
        b = Booking(ride_id=ride.id, passenger_id=pax["id"], status=BookingStatus.pending)
        s.add(b)
        s.commit()
        s.refresh(b)
        bid = b.id
    r = client.post(f"/bookings/{bid}/cancel", headers=pax["auth"])
    assert r.status_code == 200
    assert r.json()["contact_then_cancel"] is False


def test_booking_cancel_pending_with_chat_flagged(client, user_factory):
    """Pending-бронь, но в чате уже переписывались → контакт был, отмена с флагом."""
    drv = user_factory("Водитель8г", role=UserRole.driver)
    pax = user_factory("Пассажир8г")
    with Session(engine) as s:
        ride = Ride(driver_id=drv["id"], from_city="Уфа", to_city="Сибай", depart_at=utcnow())
        s.add(ride)
        s.commit()
        s.refresh(ride)
        b = Booking(ride_id=ride.id, passenger_id=pax["id"], status=BookingStatus.pending)
        s.add(b)
        s.commit()
        s.refresh(b)
        bid = b.id
    client.post(f"/bookings/{bid}/messages", headers=pax["auth"], json={"text": "Здравствуйте!"})
    r = client.post(f"/bookings/{bid}/cancel", headers=pax["auth"])
    assert r.status_code == 200
    assert r.json()["contact_then_cancel"] is True


# ============================ B8-9: бейдж «Юлдаш ✓» (официальность) ============================
def test_admin_message_marked_from_admin(client, user_factory):
    """Сообщение админа в чате помечается from_admin — клиент рисует «Юлдаш ✓».
    Флаг ставит ТОЛЬКО сервер по роли отправителя: прикинуться поддержкой нельзя."""
    drv = user_factory("Водитель9", role=UserRole.driver)
    admin_pax = user_factory("Админ9", role=UserRole.admin)
    with Session(engine) as s:
        ride = Ride(driver_id=drv["id"], from_city="Уфа", to_city="Сибай", depart_at=utcnow())
        s.add(ride)
        s.commit()
        s.refresh(ride)
        b = Booking(ride_id=ride.id, passenger_id=admin_pax["id"], status=BookingStatus.confirmed)
        s.add(b)
        s.commit()
        s.refresh(b)
        bid = b.id
    r = client.post(f"/bookings/{bid}/messages", headers=admin_pax["auth"],
                    json={"text": "Здравствуйте! Это поддержка Юлдаша."})
    assert r.status_code == 200 and r.json()["from_admin"] is True
    r = client.post(f"/bookings/{bid}/messages", headers=drv["auth"], json={"text": "Привет!"})
    assert r.status_code == 200 and r.json()["from_admin"] is False
    # Получатель видит флаг в истории.
    msgs = client.get(f"/bookings/{bid}/messages", headers=drv["auth"]).json()
    assert [m["from_admin"] for m in msgs[-2:]] == [True, False]


# ============================ B8-5: кап оценок одной пары ============================
def _add_rating(rater_id, ratee_id, stars, days_ago=0.0):
    with Session(engine) as s:
        s.add(Rating(rater_id=rater_id, ratee_id=ratee_id, stars=stars,
                     created_at=utcnow() - timedelta(days=days_ago)))
        s.commit()


def test_rating_pair_cap_blocks_pumping(client, user_factory):
    """Пара аккаунтов гоняет 5★ десятками: в агрегат идут только первые 3 за 30 дней —
    средний балл не накручивается (пишутся все, влияют первые)."""
    from app.services import user_rating
    ratee = user_factory("Накручиваемый", role=UserRole.driver)
    pumper = user_factory("Накрутчик")
    honest = user_factory("Честный")
    _add_rating(honest["id"], ratee["id"], 3, days_ago=5)     # честная тройка
    for i in range(6):                                        # 6×5★ от одной пары за неделю
        _add_rating(pumper["id"], ratee["id"], 5, days_ago=4 - i * 0.5)
    with Session(engine) as s:
        avg, cnt = user_rating(s, ratee["id"])
        all_rows = len(s.exec(select(Rating).where(Rating.ratee_id == ratee["id"])).all())
    assert all_rows == 7                    # записаны ВСЕ (история честная)
    assert cnt == 4                         # но учтены: 1 честная + только 3 от пары
    assert avg == pytest.approx((3 + 5 * 3) / 4)


def test_rating_pair_cap_window_slides(client, user_factory):
    """Старые оценки пары (за пределами 30 дней) окно не занимают — честный постоянный
    попутчик может оценивать дальше."""
    from app.services import user_rating
    ratee = user_factory("Водитель5", role=UserRole.driver)
    mate = user_factory("ПостоянныйПопутчик")
    for days in (100, 90, 80):              # три старые — вне окна
        _add_rating(mate["id"], ratee["id"], 4, days_ago=days)
    for days in (10, 5, 1):                 # три свежие — в окне
        _add_rating(mate["id"], ratee["id"], 5, days_ago=days)
    with Session(engine) as s:
        avg, cnt = user_rating(s, ratee["id"])
    assert cnt == 6                         # все 6 учтены: в каждом окне ≤3
    assert avg == pytest.approx((4 * 3 + 5 * 3) / 6)


def test_rating_pair_cap_in_drivers_bundle(client, user_factory):
    """Витрина списка поездок (drivers_bundle) считает с тем же капом, что и user_rating."""
    from app.services import drivers_bundle, user_rating
    ratee = user_factory("ВодительВитрина", role=UserRole.driver)
    pumper = user_factory("Накрутчик2")
    for i in range(5):
        _add_rating(pumper["id"], ratee["id"], 5, days_ago=i * 0.1)
    with Session(engine) as s:
        avg_u, cnt_u = user_rating(s, ratee["id"])
        _, _, agg, _ = drivers_bundle(s, {ratee["id"]})
    assert cnt_u == 3
    assert agg[ratee["id"]] == (pytest.approx(avg_u), cnt_u)


# ============================ B8-4: реферал-фрод (водительский бонус) ============================
def _make_referred_driver(user_factory, referrer_id):
    d = user_factory("ПриглашённыйВодитель", role=UserRole.driver)
    with Session(engine) as s:
        u = s.get(User, d["id"])
        u.referred_by = referrer_id
        s.add(u)
        s.commit()
    return d


def _add_done_order(driver_id, passenger_id, distance_km=10.0, minutes=15):
    now = utcnow()
    with Session(engine) as s:
        s.add(InstantOrder(
            passenger_id=passenger_id, driver_id=driver_id,
            status=InstantOrderStatus.done, distance_km=distance_km,
            onboard_at=now - timedelta(minutes=minutes), done_at=now,
        ))
        s.commit()


def _credits(user_id):
    with Session(engine) as s:
        return s.get(User, user_id).referral_credits


def test_referral_bonus_needs_three_distinct_passengers(client, user_factory):
    """Накрутка той же парой (один пассажир гоняет 3 фейк-поездки) бонуса НЕ даёт;
    3 живые поездки с 3 разными пассажирами — даёт, ровно один раз."""
    referrer = user_factory("Пригласивший")
    driver = _make_referred_driver(user_factory, referrer["id"])
    accomplice = user_factory("Сообщник")
    for _ in range(3):   # та же пара × 3 — «поездки» есть, пассажир один
        _add_done_order(driver["id"], accomplice["id"])
    with Session(engine) as s:
        assert reward_driver_referral(s, driver["id"]) is False
    assert _credits(referrer["id"]) == 0

    p2, p3 = user_factory("Пасс2"), user_factory("Пасс3")
    _add_done_order(driver["id"], p2["id"])
    _add_done_order(driver["id"], p3["id"])
    with Session(engine) as s:
        assert reward_driver_referral(s, driver["id"]) is True
    assert _credits(referrer["id"]) == 1
    with Session(engine) as s:   # повторный done → бонус не дублируется (unique на приглашённого)
        assert reward_driver_referral(s, driver["id"]) is False
    assert _credits(referrer["id"]) == 1


def test_referral_bonus_requires_live_trips(client, user_factory):
    """«Мёртвые» поездки (без движения: <1 км и <5 мин) не считаются живыми — бонуса нет."""
    referrer = user_factory("Пригласивший2")
    driver = _make_referred_driver(user_factory, referrer["id"])
    for name in ("Ф1", "Ф2", "Ф3"):
        p = user_factory(name)
        _add_done_order(driver["id"], p["id"], distance_km=0.3, minutes=2)
    with Session(engine) as s:
        assert reward_driver_referral(s, driver["id"]) is False
    assert _credits(referrer["id"]) == 0


def test_referral_bonus_counts_live_poputka(client, user_factory):
    """Попутка тоже считается живой поездкой: done-бронь на маршруте длиннее 1 км."""
    referrer = user_factory("Пригласивший3")
    driver = _make_referred_driver(user_factory, referrer["id"])
    p1, p2, p3 = user_factory("П1"), user_factory("П2"), user_factory("П3")
    with Session(engine) as s:
        ride = Ride(driver_id=driver["id"], from_city="Баймак", to_city="Сибай",
                    depart_at=utcnow(), from_lat=52.591, from_lng=58.317,
                    to_lat=52.716, to_lng=58.664)
        s.add(ride)
        s.commit()
        s.refresh(ride)
        for p in (p1, p2, p3):
            s.add(Booking(ride_id=ride.id, passenger_id=p["id"], status=BookingStatus.done))
        s.commit()
        assert reward_driver_referral(s, driver["id"]) is True
    assert _credits(referrer["id"]) == 1


def test_referral_bonus_monthly_cap(client, user_factory):
    """≤5 водительских бонусов на пригласившего в месяц: шестой не выдаётся."""
    referrer = user_factory("Хаб")
    with Session(engine) as s:
        for i in range(5):
            fake_invited = user_factory(f"Р{i}")
            s.add(ReferralBonus(referrer_id=referrer["id"], invited_user_id=fake_invited["id"]))
        s.commit()
    driver = _make_referred_driver(user_factory, referrer["id"])
    for name in ("К1", "К2", "К3"):
        p = user_factory(name)
        _add_done_order(driver["id"], p["id"])
    with Session(engine) as s:
        assert reward_driver_referral(s, driver["id"]) is False   # кэп месяца
    assert _credits(referrer["id"]) == 0


def test_referral_bonus_fires_from_done_endpoint(client, user_factory, fake_redis):
    """Интеграция: бонус выдаётся сам после done 3-й живой поездки (хук в /instant/.../done)."""
    referrer = user_factory("Дед")
    driver = _make_referred_driver(user_factory, referrer["id"])
    assert client.post("/driver/online", headers=driver["auth"], json={"online": True}).status_code == 200
    orig, dest = (52.591, 58.317), (52.716, 58.664)
    for name in ("Гость1", "Гость2", "Гость3"):
        pax = user_factory(name)
        client.post("/instant/presence", headers=driver["auth"],
                    json={"lat": orig[0], "lng": orig[1]})
        r = client.post("/instant/orders", headers=pax["auth"], json={
            "from_lat": orig[0], "from_lng": orig[1], "to_lat": dest[0], "to_lng": dest[1],
            "from_text": "Баймак", "to_text": "Сибай",
        })
        assert r.status_code == 200, r.text
        oid = r.json()["id"]
        assert client.post(f"/instant/orders/{oid}/accept", headers=driver["auth"]).status_code == 200
        assert client.post(f"/instant/orders/{oid}/arrived", headers=driver["auth"]).status_code == 200
        assert client.post(f"/instant/orders/{oid}/onboard", headers=driver["auth"]).status_code == 200
        assert client.post(f"/instant/orders/{oid}/done", headers=driver["auth"]).status_code == 200
    assert _credits(referrer["id"]) == 1


def test_referral_farm_cannot_mint_endless_free_boosts(client, user_factory):
    """Ферма «новый номер → ввёл код → +1 бонус» упирается в ПОЖИЗНЕННЫЙ потолок.

    Бонус = бесплатное поднятие поездки, то есть деньги. Потолок 20 считал ОСТАТОК на руках:
    потратил бонусы — и набирай заново, сколько хватит виртуальных номеров. Проба волны 25
    показала 40 бонусов с 50 аккаунтов и ни одного отказа.

    Приглашения при этом засчитываются ВСЕГДА: человек привёл друга, статистика это видит,
    даже когда платить бонусами мы больше не готовы.
    """
    ref = user_factory("Фермер", role=UserRole.driver)
    code = client.get("/referral/me", headers=ref["auth"]).json()["code"]

    def invite(n: int) -> None:
        for _ in range(n):
            inv = user_factory("Приглашённый")
            r = client.post("/referral/redeem", headers=inv["auth"], json={"code": code})
            assert r.status_code == 200, r.text
            assert r.json()["credits"] == 1        # сам приглашённый свой бонус получает

    invite(20)
    assert _credits(ref["id"]) == 20

    rid = client.post("/rides", headers=ref["auth"], json={
        "from_city": "ФермаГрад", "to_city": "Сибай",
        "depart_at": f"{(local_date(utcnow()) + timedelta(days=1)).isoformat()}T10:00:00",
        "seats_total": 3, "price": 300,
    }).json()["id"]
    for _ in range(20):                            # тратим всё, освобождая «потолок остатка»
        assert client.post("/boost/free", headers=ref["auth"],
                           json={"ride_id": rid}).status_code == 200
    assert _credits(ref["id"]) == 0

    invite(5)                                      # вторая волна фермы
    assert _credits(ref["id"]) == 0, "потолок оказался не пожизненным — ферма снова печатает бонусы"

    me = client.get("/referral/me", headers=ref["auth"]).json()
    assert me["invited"] == 25                     # привёл 25 — учтено честно
    assert me["credits"] == 0                      # но бесконечно платить не будем


def test_presence_teleport_not_published(client, user_factory, fake_redis):
    """Presence: телепорт-точка не публикуется (водитель в GEO не «прыгает»), ok=False,
    честный heartbeat в той же точке дальше работает; пульс админа видит подозрительных."""
    d = user_factory("ГонщикGPS", role=UserRole.driver)
    assert client.post("/driver/online", headers=d["auth"], json={"online": True}).status_code == 200
    orig = (52.591, 58.317)
    far = (53.591, 58.317)   # ~111 км — телепорт при мгновенной отправке
    r = client.post("/instant/presence", headers=d["auth"], json={"lat": orig[0], "lng": orig[1]})
    assert r.status_code == 200 and r.json()["ok"] is True
    member = f"driver:{d['id']}"
    pos_before = fake_redis.geopos(isv.PRESENCE_KEY, member)
    for _ in range(3):   # три телепорта подряд → флаг
        r = client.post("/instant/presence", headers=d["auth"], json={"lat": far[0], "lng": far[1]})
        assert r.status_code == 200          # запрос не падает — точка просто игнорируется
        assert r.json()["ok"] is False
    assert fake_redis.geopos(isv.PRESENCE_KEY, member) == pos_before   # в GEO не сдвинулся
    # Повтор честной точки (та же координата) — проходит: автоматика не наказывает.
    r = client.post("/instant/presence", headers=d["auth"], json={"lat": orig[0], "lng": orig[1]})
    assert r.json()["ok"] is True
    admin = user_factory("Admin", role=UserRole.admin)
    pulse = client.get("/admin/taxi/pulse", headers=admin["auth"]).json()
    assert pulse["gps_suspects_today"] >= 1


# RS-01: остальные проверки входа требуют настроенного синтетического бота.
pytestmark = pytest.mark.usefixtures("telegram_login_ready")
