"""Аудит безопасности 2026-08-08 — регрессия на найденные дыры.

Каждый тест здесь стоит на конкретной находке: убери фикс — тест покраснеет.

1. Селфи курьера принималось ЛЮБОЙ ссылкой. Очередь модерации грузит его с заголовком
   `Authorization: Bearer <токен админа>` → ссылка на чужой сервер уводила админку.
2. Роль администратора выдавалась по совпадению ПОСЛЕДНИХ 10 цифр телефона, без кода страны:
   иностранный номер с теми же цифрами получал админку при обычном входе через Telegram.
3. Счётчик неудачных попыток кода жил на строке кода, а проверялся всегда свежий код →
   запросив новый код, перебирающий обнулял себе счётчик.
4. Исключение вебхука Telegram из лимитера стояло на несуществующем пути.
"""
import ast
import base64
import pathlib
from types import SimpleNamespace

from offer_consent_support import accept_displayed_offer
import pytest
from sqlmodel import Session

from test_driver_review_version import review_version
from app.config import _phone_key, settings
from app.db import engine
from app.models import OtpCode, User, UserRole
from app.timeutil import utcnow
from datetime import timedelta

from conftest import upload_doc, upload_evidence
from test_instant import fake_redis  # noqa: F401 — фикстура для тестов такси


@pytest.fixture(autouse=True)
def _courier_on():
    prev = settings.courier_enabled
    settings.courier_enabled = True
    yield
    settings.courier_enabled = prev


@pytest.fixture(autouse=True)
def _no_telegram(monkeypatch):
    monkeypatch.setattr("app.routers.courier.notify_admin_telegram", lambda *a, **k: None)


# --------------------- 1. Селфи курьера: только свой загруженный файл ---------------------

def test_courier_selfie_rejects_foreign_host(client, user_factory):
    """Ссылка на чужой сервер в заявке = токен админа уезжает туда при открытии модерации."""
    u = user_factory("Курьер с чужой ссылкой")
    r = client.post("/courier/apply", headers=u["auth"],
                    json={"transport": "car", "selfie_url": "https://evil.example/pixel.jpg"})
    assert r.status_code == 403, r.text


def test_courier_selfie_rejects_someone_elses_upload(client, user_factory):
    """Чужой (пусть и наш) документ подставить тоже нельзя — файл привязан к загрузившему."""
    victim = user_factory("Владелец документа")
    attacker = user_factory("Чужой курьер")
    stolen = upload_doc(client, victim["auth"])
    r = client.post("/courier/apply", headers=attacker["auth"],
                    json={"transport": "car", "selfie_url": stolen})
    assert r.status_code == 403, r.text


def test_courier_selfie_accepts_own_upload(client, user_factory):
    """Штатный путь (загрузил сам через /upload/photo) продолжает работать."""
    u = user_factory("Честный курьер")
    r = client.post("/courier/apply", headers=u["auth"],
                    json={"transport": "car", "selfie_url": upload_doc(client, u["auth"])})
    assert r.status_code == 200, r.text


def test_docs_check_asks_storage_not_the_disk(client, user_factory):
    """Проверка «файл существует» идёт в ХРАНИЛИЩЕ, а не прямо на диск.

    При STORAGE_BACKEND=s3 файла на диске нет вовсе, и прямая проверка диска отвечала бы
    «не найден» на каждую заявку водителя, таксиста и курьера. Мина не срабатывала только
    потому, что сегодня включён локальный диск (аудит 2026-08-08).
    """
    from app.storage import Storage, get_storage, reset_storage

    class RemoteOnly(Storage):
        """Как S3: файлы есть в хранилище, на диске — ничего."""
        is_remote = True

        def __init__(self):
            self.keys: set[str] = set()

        def save(self, key: str, data: bytes) -> None:
            self.keys.add(key)

        def load(self, key: str) -> bytes:
            if key not in self.keys:
                raise FileNotFoundError(key)
            return b"\xff\xd8\xfftest-jpeg"

        def exists(self, key: str) -> bool:
            return key in self.keys

        def delete(self, key: str) -> None:
            self.keys.discard(key)

        def url(self, key: str) -> str:
            return f"https://s3.example/{key}"

    previous = get_storage()
    reset_storage(RemoteOnly())
    try:
        u = user_factory("Курьер в облаке")
        url = upload_doc(client, u["auth"])          # уходит только в «облако», диск пуст
        r = client.post("/courier/apply", headers=u["auth"],
                        json={"transport": "car", "selfie_url": url})
        assert r.status_code == 200, r.text
    finally:
        reset_storage(previous)


# --------------------- 2. Ключ телефона: код страны входит в сравнение ---------------------

def test_phone_key_keeps_russian_forms_equal():
    """Ради чего правило и делалось: 8XXX, +7XXX и запись без кода — один человек."""
    assert _phone_key("+79991234567") == _phone_key("89991234567") == _phone_key("9991234567")
    assert _phone_key("+7 (999) 123-45-67") == _phone_key("+79991234567")


def test_phone_key_separates_countries():
    """Иностранный номер с теми же последними десятью цифрами — ДРУГОЙ человек."""
    assert _phone_key("+19991234567") != _phone_key("+79991234567")


def test_foreign_lookalike_number_does_not_get_admin(client, user_factory, monkeypatch):
    """Вход номером-двойником из другой страны не выдаёт роль администратора."""
    monkeypatch.setattr(settings, "admin_phones", "+79991234567")
    u = user_factory("Двойник")
    with Session(engine) as s:
        row = s.get(User, u["id"])
        row.phone = "+19991234567"          # тот же «хвост», другая страна
        s.add(row)
        s.commit()
    from app.routers.auth import _sync_telegram_admin
    with Session(engine) as s:
        row = s.get(User, u["id"])
        _sync_telegram_admin(row, row.telegram_id, row.phone)
        s.commit()
        assert s.get(User, u["id"]).role != UserRole.admin


# --------------------- 3. Попытки кода считаются на НОМЕР, а не на код ---------------------

def test_otp_attempts_are_counted_per_phone(client):
    """Новый код больше не обнуляет счётчик: потолок общий на все живые коды номера."""
    phone = "+79990009090"
    with Session(engine) as s:
        # Три старых кода исчерпали общий бюджет; свежий код ещё не имеет попыток.
        # latest=0 исключает ложный green из-за отдельного ограничения attempts>=5.
        for i, attempts in enumerate((5, 5, 5, 0)):
            s.add(OtpCode(phone=phone, code=f"11111{i}", attempts=attempts,
                          expires_at=utcnow() + timedelta(minutes=5)))
        s.commit()
    r = client.post("/auth/verify", json={"phone": phone, "code": "000000"})
    assert r.status_code == 429, r.text


# --------------------- 4. Вебхук Telegram освобождён от лимитера ---------------------

def test_webhook_exempt_path_matches_the_real_route(client):
    """Путь в списке исключений и путь маршрута — одна строка, а не две похожие.

    Раньше в исключениях стоял «/auth/telegram/webhook», которого в приложении нет: список
    ссылался на опечатку, а настоящий вебхук считался обычным трафиком пользователя.
    """
    from app.middleware import _EXEMPT_PREFIXES

    assert client.post("/telegram/webhook", json={}).status_code != 404   # маршрут существует
    assert any("/telegram/webhook".startswith(p) for p in _EXEMPT_PREFIXES)
    assert not any(p.startswith("/auth/telegram") for p in _EXEMPT_PREFIXES)


# --------------------- 5. Живая страница поездки: подпись у внешних файлов ---------------------

def test_live_page_pins_cdn_files_with_integrity():
    """На публичной странице с координатами внешний скрипт обязан быть проверен по хешу."""
    from app.routers.share import _PAGE_HTML
    assert _PAGE_HTML.count("integrity=\"sha384-") == 2
    assert _PAGE_HTML.count("crossorigin=\"anonymous\"") == 2


# --------------------- 6. Модерация чата смотрит и расшифровку голосового ---------------------

def test_chat_moderation_covers_the_voice_transcript():
    """Расшифровку голосового показывают собеседнику наравне с текстом, а проверялся только
    `text` — номер телефона достаточно было положить в `transcript`, и он приезжал без метки."""
    from app.antifraud import MESSAGE_FLAG_CONTACT
    from app.routers.chat import MessageIn, _flag_for

    hidden = MessageIn(text="давай спишемся", transcript="мой номер +7 999 123-45-67")
    assert _flag_for(hidden, check_contact=True) == MESSAGE_FLAG_CONTACT
    # В попутке обмен номерами — норма (комиссии нет): метку не ставим, поведение прежнее.
    assert _flag_for(hidden, check_contact=False) == ""
    assert _flag_for(MessageIn(text="еду, буду через пять минут"), check_contact=True) == ""


def test_every_public_free_text_field_reaches_moderation():
    """Открытые поля проверяются ЦЕЛИКОМ, а не по одному «главному».

    Три места, где проверка смотрела одно поле из нескольких видимых, и обойти её можно было,
    переложив текст в соседнее (аудит 2026-08-08). Тест держит сами вызовы: если кто-то снова
    сузит проверку до одного поля, здесь станет красно.
    """

    root = pathlib.Path(__file__).resolve().parents[1] / "app" / "routers"

    def calls_in(module, handler, moderation):
        function = next(node for node in module.body
                        if isinstance(node, ast.FunctionDef) and node.name == handler)
        return [node for node in ast.walk(function)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == moderation]

    text_sources = (
        ("requests.py", "_create_request", {"_visible_request_text", "body"}),
        ("parcels.py", "parcel_create", {"description", "receiver_name"}),
        ("courier.py", "courier_order_create", {"description", "receiver_name"}),
        ("driver_schedule.py", "create_schedule", {"body", "comment"}),
    )
    for filename, handler, fields in text_sources:
        module = ast.parse((root / filename).read_text(encoding="utf-8"))
        for call in calls_in(module, handler, "moderate_open_text"):
            if not call.args:
                continue
            names = {node.id for node in ast.walk(call.args[0]) if isinstance(node, ast.Name)}
            attrs = {node.attr for node in ast.walk(call.args[0]) if isinstance(node, ast.Attribute)}
            if fields <= names | attrs:
                break
        else:
            pytest.fail(f"{handler}: в модерацию должны попадать {sorted(fields)}")

    coupons = ast.parse((root / "coupons.py").read_text(encoding="utf-8"))
    user_id = ast.dump(ast.parse("user.id", mode="eval").body)
    coupon = ast.dump(ast.parse("coupon", mode="eval").body)
    for handler in ("partner_coupon_create", "partner_coupon_update"):
        assert any([ast.dump(arg) for arg in call.args[:2]] == [coupon, user_id]
                   for call in calls_in(coupons, handler, "_apply_review")), handler
    for handler in ("partner_register", "partner_update"):
        assert any(call.args and ast.dump(call.args[0]) == user_id
                   for call in calls_in(coupons, handler, "_moderate_storefront")), handler


def test_geocode_query_is_clamped(monkeypatch):
    """В ключ кеша попадают первые 200 символов очищенного запроса."""
    from app.routers import discovery

    cached = {"items": []}
    cache_keys = []

    def cache_hit(key):
        cache_keys.append(key)
        return cached

    def unexpected_network(*args, **kwargs):
        pytest.fail("Попадание в кеш не должно обращаться к геокодеру")

    monkeypatch.setattr(discovery, "settings", SimpleNamespace(yandex_geocoder_key="test"))
    monkeypatch.setattr(discovery, "cache_get_json", cache_hit)
    monkeypatch.setattr("httpx.get", unexpected_network)
    assert discovery.geocode(q="  " + "А" * 200 + "Б  ") is cached
    assert cache_keys == ["geocode:v1:" + "а" * 200]


# --------------------- 7. Витрина водителя — только для водителей ---------------------

def test_driver_card_hides_plain_passengers(client, user_factory):
    """Витрина открыта без входа. По номеру обычного пассажира она отдавала его имя, фото,
    дату регистрации и отзывы — то есть позволяла перебрать всю базу по возрастанию id."""
    passenger = user_factory("Обычный пассажир", taxi_approved=False)
    r = client.get(f"/drivers/{passenger['id']}/public")
    assert r.status_code == 404, r.text


def test_driver_card_still_opens_for_a_real_driver(client, user_factory):
    """Штатный путь (тап по карточке поездки) не сломался."""
    drv = user_factory("Настоящий водитель", role=UserRole.driver)
    published = client.post("/rides", headers=drv["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай",
        # Клиент шлёт МЕСТНОЕ время (сервер вычтет часовой пояс Уфы) — берём запас с избытком.
        "depart_at": (utcnow() + timedelta(days=1)).replace(microsecond=0).isoformat(),
        "seats_total": 3, "price": 300,
    })
    assert published.status_code == 200, published.text
    r = client.get(f"/drivers/{drv['id']}/public")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == drv["id"]


# --------------------- 7. Телеметрия без входа — свой бюджет ---------------------

def test_events_have_their_own_rate_budget(client, monkeypatch):
    """Единственная ручка, пишущая в базу без входа, не должна забивать диск."""
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_per_min", 10_000)   # общий заведомо не мешает
    monkeypatch.setattr(settings, "rate_limit_events_per_min", 3)
    ip = {"X-Real-IP": "203.0.113.77"}
    codes = [client.post("/events", json={"event": "ping"}, headers=ip).status_code
             for _ in range(6)]
    assert 429 in codes, codes


# --------------------- 8. Секретная ссылка не уезжает в Sentry ---------------------

def test_sentry_scrub_masks_the_live_link_token():
    """Токен в пути /t/{token} — ключ к живым координатам поездки. Sentry прикладывает
    полный адрес запроса сам, и `send_default_pii=False` от этого не спасает."""
    from app.observability import scrub_text
    dirty = "GET https://yulbash.ru/t/Aa1Bb2Cc3Dd4Ee5Ff6Gg7/state.json → 500"
    clean = scrub_text(dirty)
    assert "Aa1Bb2Cc3Dd4Ee5Ff6Gg7" not in clean
    assert "/t/***" in clean


# --------------------- 9. Ключ геокодера не уезжает в приложение ---------------------

def test_apk_does_not_ship_geocoder_key():
    """Ключ платного геокодера живёт только на сервере (клиент ходит через /geocode)."""

    gradle = pathlib.Path(__file__).resolve().parents[2] / "android" / "app" / "build.gradle.kts"
    if not gradle.exists():          # облачная сессия без папки android — пропускаем
        pytest.skip("android/ недоступна")
    text = gradle.read_text(encoding="utf-8")
    assert 'buildConfigField("String", "YANDEX_GEOCODER_KEY"' not in text


# base64 нужен conftest.upload_doc; держим импорт «живым» для линтера
assert base64 is not None


# --------------------- 10. Лист ожидания: телефон с сайта — тоже перс.данные ---------------------
# Форма «ранний доступ» на лендинге собирает НОМЕР у человека, у которого нет аккаунта.
# Таблицы не было ни в ретеншене, ни в удалении аккаунта, и удалить строку было нечем —
# номер лежал вечно (аудит 2026-08-08, 152-ФЗ ст. 5 п. 7 и ст. 14).

def test_admin_can_remove_a_number_from_the_waitlist(client, user_factory):
    """Человек просит убрать номер — у Александра должна быть кнопка, а не поход в базу."""
    admin = user_factory("АдминЛиста", role=UserRole.admin)
    assert client.post("/waitlist", json={"phone": "+79990007777", "city": "Баймак"}).status_code == 200
    rows = client.get("/admin/waitlist", headers=admin["auth"]).json()["items"]
    row = next(r for r in rows if r["phone"] == "+79990007777")

    assert client.delete(f"/admin/waitlist/{row['id']}", headers=admin["auth"]).status_code == 200
    left = client.get("/admin/waitlist", headers=admin["auth"]).json()["items"]
    assert all(r["phone"] != "+79990007777" for r in left)
    # Идемпотентно: повторное удаление не 404 — «уже удалили» это успех, а не ошибка.
    assert client.delete(f"/admin/waitlist/{row['id']}", headers=admin["auth"]).status_code == 200


def test_waitlist_removal_is_admin_only(client, user_factory):
    """Чужой номер из списка посторонний удалить не может."""
    stranger = user_factory("Посторонний")
    assert client.delete("/admin/waitlist/1", headers=stranger["auth"]).status_code == 403


def test_waitlist_has_a_retention_rule():
    """Список не хранится вечно: у обеих веток (позвали / так и не позвали) есть срок."""
    from app.cleanup import WAITLIST_INVITED_DAYS, WAITLIST_STALE_DAYS, _ALLOWED_TABLES, _rules
    from app.timeutil import utcnow

    assert "waitlistentry" in _ALLOWED_TABLES
    labels = [label for label, table, _w, _p in _rules(utcnow()) if table == "waitlistentry"]
    assert len(labels) == 2, labels
    assert 0 < WAITLIST_INVITED_DAYS < WAITLIST_STALE_DAYS


# --------------------- 11. Жалоба на человека: поток к админу ограничен ---------------------

def test_reports_have_a_ceiling_per_person(client, user_factory, monkeypatch):
    """Тяжёлая жалоба дёргает Telegram Александра. Дедуп держит «один автор — одна жалоба
    по одному поводу», но повод включает ЦЕЛЬ: меняя target_user_id, один человек создаёт
    сколько угодно разных жалоб — и столько же сообщений (аудит 2026-08-08)."""
    from app.routers.safety import MAX_REPORTS_PER_HOUR

    sent = []
    monkeypatch.setattr("app.services.notify_admin_telegram", lambda *a, **k: sent.append(1))
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    author = user_factory("Жалобщик на всех")
    targets = [user_factory(f"Цель{i}")["id"] for i in range(MAX_REPORTS_PER_HOUR + 3)]

    codes = [client.post("/reports", headers=author["auth"],
                         json={"target_user_id": t, "category": "safety_threat",
                               "reason": "проверка"}).status_code
             for t in targets]
    assert codes.count(200) == MAX_REPORTS_PER_HOUR, codes
    assert 429 in codes, codes


def test_repeat_tap_on_the_same_report_does_not_eat_the_budget(client, user_factory, monkeypatch):
    """Повторный тап по той же жалобе идемпотентен и бюджет не тратит — иначе человек на
    слабой связи (жмёт второй раз, «ничего не произошло») ловил бы 429 за свою же жалобу."""
    monkeypatch.setattr("app.services.notify_admin_telegram", lambda *a, **k: None)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    author = user_factory("Настойчивый заявитель")
    target = user_factory("Одна цель")["id"]
    body = {"target_user_id": target, "category": "rude", "reason": "нагрубил"}

    first = client.post("/reports", headers=author["auth"], json=body)
    assert first.status_code == 200, first.text
    for _ in range(30):                       # много раз больше потолка — всё та же жалоба
        again = client.post("/reports", headers=author["auth"], json=body)
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first.json()["id"]


# --------------------- 12. «Только женщины» — теперь ПРАВИЛО, а не пожелание ---------------------
# Волна 7 зафиксировала факт: отметку никто не проверял, потому что пола пассажира на сервере
# не было вовсе. Александр выбрал «проверять по-настоящему» — пол переехал на User, и правило
# стоит у обеих сторон. Эти тесты держат ОБЕЩАНИЕ целиком: за рулём женщина И в салоне женщины.

def _подтвердить_женщину(user_id: int) -> None:
    """Модератор сверил документы: женщина за рулём (волна 168).

    Без этого отметку «только женщины» поставить нельзя — иначе она была бы приманкой,
    которую любой выдаёт себе сам.
    """
    from sqlmodel import Session as _S, select as _sel
    from app.db import engine as _eng
    from app.models import DriverProfile as _DP, User as _U
    with _S(_eng) as s:
        u = s.get(_U, user_id)
        u.gender = "female"
        s.add(u)
        p = s.exec(_sel(_DP).where(_DP.user_id == user_id)).first()
        if p is None:
            p = _DP(user_id=user_id)
        p.gender_verified = True
        s.add(p)
        s.commit()


def _women_ride(client, drv) -> int:
    # Отметку ставит подтверждённая модератором женщина за рулём (волна 168): раньше хватало
    # строчки «female» в профиле, которую человек пишет себе сам.
    _подтвердить_женщину(drv["id"])
    r = client.post("/rides", headers=drv["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай",
        "depart_at": (utcnow() + timedelta(days=1)).replace(microsecond=0).isoformat(),
        "seats_total": 3, "price": 300, "women_only": True,
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_woman_can_book_a_women_only_ride(client, user_factory):
    """Ради кого всё делалось: женщина бронирует и едет."""
    drv = user_factory("Водитель-женщина", role=UserRole.driver, gender="female")
    rid = _women_ride(client, drv)
    pax = user_factory("Пассажирка", gender="female")
    b = client.post("/bookings", headers=pax["auth"], json={"ride_id": rid, "seats": 1})
    assert b.status_code == 200, b.text


def test_man_cannot_book_a_women_only_ride(client, user_factory):
    """То, что раньше проходило с кодом 200."""
    drv = user_factory("Водитель-женщина 2", role=UserRole.driver, gender="female")
    rid = _women_ride(client, drv)
    man = user_factory("Мужчина", gender="male")
    b = client.post("/bookings", headers=man["auth"], json={"ride_id": rid, "seats": 1})
    assert b.status_code == 403, b.text
    assert b.json()["detail"]["ru"] and b.json()["detail"]["ba"]


def test_unknown_gender_gets_a_way_out_not_a_wall(client, user_factory):
    """Пол не указан → не пускаем (иначе обещание пустое), но говорим, ЧТО СДЕЛАТЬ.

    И проверяем весь путь: человек указывает пол в профиле — и бронь проходит.
    """
    drv = user_factory("Водитель-женщина 3", role=UserRole.driver, gender="female")
    rid = _women_ride(client, drv)
    pax = user_factory("Без пола")

    denied = client.post("/bookings", headers=pax["auth"], json={"ride_id": rid, "seats": 1})
    assert denied.status_code == 403
    assert "профил" in denied.json()["detail"]["ru"].lower()

    assert client.post("/me/update", headers=pax["auth"], json={"gender": "female"}).status_code == 200
    ok = client.post("/bookings", headers=pax["auth"], json={"ride_id": rid, "seats": 1})
    assert ok.status_code == 200, ok.text


def test_only_a_woman_can_respond_to_a_women_only_request(client, user_factory):
    """Зеркало правила со стороны пассажира: заявка «только женщины» — отклик от женщины."""
    pax = user_factory("Пассажирка с заявкой", gender="female")
    req = client.post("/requests", headers=pax["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай", "seats": 1, "women_only": True,
    })
    assert req.status_code == 200, req.text
    rid = req.json()["id"]

    man = user_factory("Водитель-мужчина", role=UserRole.driver, gender="male")
    bad = client.post(f"/requests/{rid}/respond", headers=man["auth"], json={"price": 300})
    assert bad.status_code == 403, bad.text

    woman = user_factory("Водитель-женщина 4", role=UserRole.driver, gender="female")
    good = client.post(f"/requests/{rid}/respond", headers=woman["auth"], json={"price": 300})
    assert good.status_code == 200, good.text


def test_gender_never_leaks_to_other_people(client, user_factory):
    """Пол — личное. Наружу идёт только сигнал «женщина за рулём», сам пол не отдаём никому."""
    drv = user_factory("Водитель-женщина 5", role=UserRole.driver, gender="female")
    # Бейдж «женщина за рулём» показывается только после сверки с фото прав модератором
    # (правило от 2026-08-07). Ветка аудита безопасности об этом требовании не знала —
    # при слиянии 2026-08-12 шаг добавлен, иначе тест проверял бы самодекларацию.
    admin = user_factory("Админ пола", role=UserRole.admin)
    from test_women_driver import _submit_docs
    _submit_docs(client, drv)
    mod = client.post(f"/admin/drivers/{drv['id']}/moderate", headers=admin["auth"],
                      json={"review_version": review_version(client, admin, drv["id"]), "approve": True, "gender_verified": True})
    assert mod.status_code == 200, mod.text
    rid = _women_ride(client, drv)
    stranger = user_factory("Посторонний", gender="male")

    card = client.get(f"/rides/{rid}", headers=stranger["auth"])
    assert card.status_code == 200
    body = card.json()
    assert "gender" not in body and "driver_gender" not in body
    assert body.get("driver_is_woman") is True          # полезный сигнал остаётся

    public = client.get(f"/drivers/{drv['id']}/public")
    assert public.status_code == 200
    assert "gender" not in public.json()

# --------------------- 13. Волна 9: чужое фото-доказательство читалось посторонним ---------------------
# Найдено запросом, а не глазами. Фото-доказательства — самое чувствительное в проекте: лица,
# травмы, номера машин. Читать их можно сторонам спора, к которому файл приложен. Но на ВХОДЕ
# проверялось только «ссылка на наш хост», а не «файл твой». Полная цепочка, доступная любому:
#   1) забронировать любую поездку любого водителя (это открыто всем);
#   2) подать по ней спор, вписав в evidence_urls ЧУЖОЕ имя файла;
#   3) стать «стороной спора с этим файлом» → GET /secure/evidence/{name} отвечает 200.
# Побочно страдал и невиновный водитель: против него оставался выдуманный спор.

def _ride_and_booking(client, user_factory, pax):
    """Настоящая совместная поездка: ровно то, что делает любой пассажир."""
    drv = user_factory("Водитель для спора", role=UserRole.driver)
    r = client.post("/rides", headers=drv["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай",
        "depart_at": (utcnow() + timedelta(days=1)).replace(microsecond=0).isoformat(),
        "seats_total": 3, "price": 300,
    })
    assert r.status_code == 200, r.text
    b = client.post("/bookings", headers=pax["auth"], json={"ride_id": r.json()["id"], "seats": 1})
    assert b.status_code == 200, b.text
    return drv, b.json()["id"]


def test_evidence_upload_is_bound_to_the_uploader(client, user_factory):
    """Имя приватного снимка начинается с id загрузившего — по нему сервер и отличает своё."""
    u = user_factory("Загрузил фото")
    name = upload_evidence(client, u["auth"]).rsplit("/", 1)[-1]
    assert name.startswith(f"{u['id']}_"), name


def test_stranger_cannot_attach_and_read_someone_elses_photo(client, user_factory):
    """Та самая цепочка целиком: сорваться должна на подаче спора, а файл остаться закрытым."""
    victim = user_factory("Жертва фото")
    url = upload_evidence(client, victim["auth"])
    name = url.rsplit("/", 1)[-1]

    stranger = user_factory("Посторонний")
    assert client.get(f"/secure/evidence/{name}", headers=stranger["auth"]).status_code == 403

    drv, booking_id = _ride_and_booking(client, user_factory, stranger)
    denied = client.post("/incidents", headers=stranger["auth"], json={
        "respondent_id": drv["id"], "type": "rude", "booking_id": booking_id,
        "description": "Повод выдуман — нужен доступ к чужому фото",
        "evidence_urls": [url],
    })
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["ru"] and denied.json()["detail"]["ba"]

    # И главное: файл по-прежнему закрыт.
    assert client.get(f"/secure/evidence/{name}", headers=stranger["auth"]).status_code == 403


def test_own_photo_still_works_end_to_end(client, user_factory):
    """Починка не должна ломать нормальный разбор: своё фото прикладывается и открывается."""
    pax = user_factory("Пассажир со снимком")
    drv, booking_id = _ride_and_booking(client, user_factory, pax)
    url = upload_evidence(client, pax["auth"])

    inc = client.post("/incidents", headers=pax["auth"], json={
        "respondent_id": drv["id"], "type": "rude", "booking_id": booking_id,
        "description": "Нахамил в дороге", "evidence_urls": [url],
    })
    assert inc.status_code == 200, inc.text
    name = url.rsplit("/", 1)[-1]
    assert client.get(f"/secure/evidence/{name}", headers=pax["auth"]).status_code == 200

    # Обвинённый видит приложенное к спору фото — это и есть смысл двустороннего разбора.
    assert client.get(f"/secure/evidence/{name}", headers=drv["auth"]).status_code == 200

    # А своё объяснение он вправе подкрепить СВОИМ снимком — и только своим.
    his = upload_evidence(client, drv["auth"])
    ok = client.post(f"/incidents/{inc.json()['id']}/respond", headers=drv["auth"],
                     json={"statement": "Было не так", "evidence_urls": [his]})
    assert ok.status_code == 200, ok.text
    bad = client.post(f"/incidents/{inc.json()['id']}/respond", headers=drv["auth"],
                      json={"statement": "И вот ещё", "evidence_urls": [upload_evidence(client, pax["auth"])]})
    assert bad.status_code == 403, bad.text


def test_courier_cannot_pass_off_a_foreign_photo_as_proof(client, user_factory):
    """Фото «взял целой» — граница ответственности. Чужой снимок в неё не встаёт.

    Тут вред другой: админ (он видит любые файлы) в разборе смотрел бы на снимок,
    который курьер не делал.
    """
    from test_courier import _make_courier, _order
    courier = _make_courier(client, user_factory)
    outsider = user_factory("Чужой снимок")
    foreign = upload_evidence(client, outsider["auth"])

    sender = user_factory("Отправитель")
    order = _order(client, sender)
    assert order.status_code == 200, order.text
    pid = order.json()["id"]

    denied = client.post(f"/parcels/{pid}/accept", headers=courier["auth"],
                         json={"pickup_photo_url": foreign})
    assert denied.status_code == 403, denied.text

# --------------------- 14. Волна 10: блокировку обходил ВТОРОЙ шаг ---------------------
# Блокировка — инструмент защиты от преследования, и у неё оказалась та же вторая дверь,
# что у паузы в волне 9: первый шаг закрыт, второй открыт. Заблокированный водитель
# доводил сделку до конца и приезжал к человеку, который от него закрылся.

def test_blocked_driver_cannot_accept_the_price(client, user_factory):
    """Откликнуться заблокированному нельзя (403), а «принять цену» было можно (200)."""
    pax = user_factory("Пассажирка с блокировкой")
    req = client.post("/requests", headers=pax["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай", "seats": 1})
    assert req.status_code == 200, req.text
    rid = req.json()["id"]
    drv = user_factory("Неприятный водитель", role=UserRole.driver)

    resp = client.post(f"/requests/{rid}/respond", headers=drv["auth"], json={"price": 500})
    assert resp.status_code == 200, resp.text
    resp_id = resp.json()["id"]
    # Встречная цена пассажирки → теперь ход водителя, «принять» может он.
    assert client.post(f"/responses/{resp_id}/counter", headers=pax["auth"],
                       json={"price": 400}).status_code == 200

    assert client.post("/blocks", headers=pax["auth"],
                       json={"blocked_user_id": drv["id"]}).status_code == 200

    # Первая дверь закрыта и раньше.
    assert client.post(f"/requests/{rid}/respond", headers=drv["auth"],
                       json={"price": 450}).status_code == 403
    # Вторая — теперь тоже.
    a = accept_displayed_offer(client, resp_id, drv["auth"])
    assert a.status_code == 403, f"заблокированный довёл сделку и поедет: {a.status_code} {a.text[:160]}"
    # Текст глухой: о самом факте блокировки второй стороне не сообщаем.
    ru = a.json()["detail"]["ru"].lower()
    assert "блок" not in ru and "чёрн" not in ru, a.json()["detail"]["ru"]


def test_blocked_driver_cannot_confirm_the_booking(client, user_factory):
    """Бронировать заблокированного нельзя, а подтвердить бронь, поставленную ДО блокировки,
    было можно — и водитель ехал к человеку, который от него закрылся."""
    drv = user_factory("Водитель до блокировки", role=UserRole.driver)
    r = client.post("/rides", headers=drv["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай",
        "depart_at": (utcnow() + timedelta(days=1)).replace(microsecond=0).isoformat(),
        "seats_total": 3, "price": 300})
    assert r.status_code == 200, r.text
    pax = user_factory("Пассажирка, закрывшаяся позже")
    b = client.post("/bookings", headers=pax["auth"], json={"ride_id": r.json()["id"], "seats": 1})
    assert b.status_code == 200, b.text

    assert client.post("/blocks", headers=pax["auth"],
                       json={"blocked_user_id": drv["id"]}).status_code == 200
    c = client.post(f"/bookings/{b.json()['id']}/confirm", headers=drv["auth"])
    assert c.status_code == 403, f"заблокированный подтвердил бронь: {c.status_code} {c.text[:160]}"

# --------------------- 15. Адрес назначения до принятия заказа ---------------------
# Точку ПОДАЧИ водителю до accept округляли (~1 км), а точку НАЗНАЧЕНИЯ отдавали точно —
# вместе с номером дома в тексте. Адрес, куда человек едет, чаще всего его дом; для женщины,
# возвращающейся ночью, он важнее места посадки. Предложение можно отклонить бесплатно и
# получить следующее, то есть адреса собирались отказами. Решение Александра — округлять
# и назначение (2026-08-08, волна 10).

def test_street_only_cuts_the_house_number():
    """Резак адреса: улица и город остаются, номер дома уходит."""
    from app.instant_service import street_only
    assert street_only("Уфа, ул. Пушкина, 12") == "Уфа, ул. Пушкина"
    assert street_only("Уфа, Пушкина 12") == "Уфа, Пушкина"
    assert street_only("Уфа, ул. Ленина, д. 5к2") == "Уфа, ул. Ленина"
    assert street_only("Сибай, 8 Марта, 3") == "Сибай, 8 Марта"      # цифра в названии улицы цела
    assert street_only("Уфа, вокзал") == "Уфа, вокзал"               # номера нет — не трогаем
    assert street_only("") == ""


def test_driver_sees_only_the_area_until_he_accepts(client, user_factory, fake_redis):
    """До принятия — район; после принятия — точный адрес и номер дома."""
    from test_instant import _driver_online, _heartbeat, _create_order, ORIG, DEST

    d = _driver_online(client, user_factory, "BlurDrv")
    _heartbeat(client, d, ORIG)
    pax = user_factory("BlurPax")
    order = _create_order(client, pax, to_text="Сибай, ул. Горького, 15")
    assert order["status"] == "offered"
    oid = order["id"]

    offer = client.get("/instant/driver/offer", headers=d["auth"]).json()["offer"]
    assert offer is not None, "оффер не пришёл — тест ничего не проверяет"
    assert offer["to_text"] == "Сибай, ул. Горького", offer["to_text"]
    assert offer["to_lat"] == round(DEST[0], 2) and offer["to_lng"] == round(DEST[1], 2)
    assert offer["from_lat"] == round(ORIG[0], 2)          # подача пряталась и раньше
    # Решать, брать ли заказ, водителю по-прежнему есть по чему.
    assert offer["price_estimate"] and offer["distance_km"] and offer["eta_min"]

    # Пассажир свой адрес видит целиком — прячем от водителя, не от него.
    mine = client.get(f"/instant/orders/{oid}", headers=pax["auth"]).json()
    assert mine["to_text"] == "Сибай, ул. Горького, 15"
    assert mine["to_lat"] == DEST[0]

    # После принятия водителю открывается всё — как и телефон.
    acc = client.post(f"/instant/orders/{oid}/accept", headers=d["auth"]).json()
    assert acc["to_text"] == "Сибай, ул. Горького, 15"
    assert acc["to_lat"] == DEST[0] and acc["to_lng"] == DEST[1]

# --------------------- 16. Волна 11: файлы переживали удаление записи ---------------------
# Строку из базы стирали, а сам файл оставался на диске навсегда. Три места одного корня:
# фото посылок при удалении аккаунта, приватная область целиком в ретеншене и замена
# документа новым. Для приватных снимков это прямо против ст. 5 п. 7 152-ФЗ.

def test_parcel_photos_die_with_the_account(client, user_factory):
    """Посылку при удалении аккаунта стирали, а снимки «взял/отдал целой» — нет."""
    from app.account import delete_user_account
    from app.db import engine as _engine
    from app.storage import get_storage
    from sqlmodel import Session as _S
    from test_courier import _make_courier, _order

    courier = _make_courier(client, user_factory)
    sender = user_factory("Отправитель с фото")
    pid = _order(client, sender).json()["id"]
    pickup = upload_evidence(client, courier["auth"])
    assert client.post(f"/parcels/{pid}/accept", headers=courier["auth"],
                       json={"pickup_photo_url": pickup}).status_code == 200

    name = pickup.rsplit("/", 1)[-1]
    storage = get_storage()
    assert storage.exists(f"evidence/{name}"), "фото не сохранилось — тест ничего не проверяет"

    with _S(_engine) as s:
        delete_user_account(s, s.get(User, sender["id"]))
    assert not storage.exists(f"evidence/{name}"), "приватное фото пережило удаление аккаунта"


def test_replacing_a_document_erases_the_previous_file(client, user_factory):
    """Обновил права — прежнее фото удостоверения больше не нужно.

    Приватную область ретеншен не чистит намеренно (580-ФЗ хранит ДЕЙСТВУЮЩИЕ документы),
    поэтому старая версия оставалась на диске навсегда.
    """
    from app.storage import get_storage

    drv = user_factory("Водитель с документами", role=UserRole.driver)
    old_license, old_car = upload_doc(client, drv["auth"]), upload_doc(client, drv["auth"])
    r = client.post("/driver/verify", headers=drv["auth"],
                    json={"license_url": old_license, "car_photo_url": old_car})
    assert r.status_code == 200, r.text

    storage = get_storage()
    old_name = old_license.rsplit("/", 1)[-1]
    assert storage.exists(f"docs/{old_name}")

    new_license = upload_doc(client, drv["auth"])
    assert client.post("/driver/verify", headers=drv["auth"],
                       json={"license_url": new_license, "car_photo_url": old_car}).status_code == 200

    assert not storage.exists(f"docs/{old_name}"), "старое фото прав осталось на диске навсегда"
    # А то, что НЕ меняли, трогать нельзя.
    assert storage.exists(f"docs/{old_car.rsplit('/', 1)[-1]}"), "снесли документ, который не меняли"

# --------------------- 17. Волна 12: третье хранилище — Redis ---------------------
# У базы и диска есть каскад удаления, а Redis про удаление не знал вовсе. Точка водителя
# лежит в GEO-множестве БЕЗ срока жизни (в отличие от heartbeat), и `presence_offline` —
# функция ровно для её удаления — не вызывалась НИКЕМ. Матчер «залипших» игнорировал, поэтому
# поломки было не видно, а последнее местоположение человека хранилось вечно.

def test_leaving_the_line_removes_the_coordinates(client, user_factory, fake_redis):
    """Снял тумблер «Я на линии» — точки в Redis больше нет."""
    from app.instant_service import PRESENCE_KEY
    from test_instant import _driver_online, _heartbeat, ORIG

    d = _driver_online(client, user_factory, "OfflineDrv")
    _heartbeat(client, d, ORIG)
    member = f"driver:{d['id']}"
    assert member in set(fake_redis.zrange(PRESENCE_KEY, 0, -1)), "координаты не записались"

    assert client.post("/driver/online", headers=d["auth"], json={"online": False}).status_code == 200
    assert member not in set(fake_redis.zrange(PRESENCE_KEY, 0, -1)),         "координаты остались в Redis навсегда"


def test_deleting_the_account_removes_the_coordinates(client, user_factory, fake_redis):
    """Удалил аккаунт — следов в Redis тоже не остаётся."""
    from app.account import delete_user_account
    from app.db import engine as _engine
    from app.instant_service import PRESENCE_KEY
    from sqlmodel import Session as _S
    from test_instant import _driver_online, _heartbeat, ORIG

    d = _driver_online(client, user_factory, "GoneDrv")
    _heartbeat(client, d, ORIG)
    member = f"driver:{d['id']}"
    assert member in set(fake_redis.zrange(PRESENCE_KEY, 0, -1))

    with _S(_engine) as s:
        delete_user_account(s, s.get(User, d["id"]))
    assert member not in set(fake_redis.zrange(PRESENCE_KEY, 0, -1)),         "местоположение удалённого человека осталось в Redis"


def test_forced_offline_removes_the_coordinates(client, user_factory, fake_redis, monkeypatch):
    """Сняли с линии ЗА ДОКУМЕНТЫ — точка тоже обязана исчезнуть.

    Продолжение того же урока (2026-08-12): чистку presence звал только тумблер, а снять
    с линии может ещё и система — просроченные документы (`doc_check.expire_overdue`).
    Заказы такому водителю не шли (гейт по базе), поэтому поломки было не видно, — а точка
    человека, снятого принудительно, лежала в GEO вечно.
    """
    from datetime import timedelta as _td
    from app import doc_check
    from app.timeutil import local_date as _local_date, utcnow as _utcnow
    from app.db import engine as _engine
    from app.instant_service import PRESENCE_KEY
    from app.models import TaxiApplication
    from sqlmodel import Session as _S, select as _sel
    from test_instant import _driver_online, _heartbeat, ORIG

    monkeypatch.setattr("app.doc_check._push", lambda *a, **k: None)
    d = _driver_online(client, user_factory, "ExpiredDocsDrv")
    _heartbeat(client, d, ORIG)
    member = f"driver:{d['id']}"
    assert member in set(fake_redis.zrange(PRESENCE_KEY, 0, -1)), "координаты не записались"

    with _S(_engine) as s:
        app_row = s.exec(_sel(TaxiApplication).where(TaxiApplication.user_id == d["id"])).first()
        if app_row is None:
            app_row = TaxiApplication(user_id=d["id"], status="approved")
        # Дату берём теми же часами, что и проверяемый код: `expire_overdue` считает день
        # по Уфе (местный, волна 80). Комментарий тут годами описывал мировой день — код давно
        # ушёл вперёд, а объяснение осталось от старой версии и учило неправильному (волна 155).
        # Запас в два дня — чтобы не сидеть на границе ни при каком часовом поясе.
        app_row.osago_until = _local_date(_utcnow()) - _td(days=2)
        s.add(app_row)
        s.commit()
    with _S(_engine) as s:
        doc_check.expire_overdue(s)

    assert member not in set(fake_redis.zrange(PRESENCE_KEY, 0, -1)),         "точка водителя, снятого за документы, осталась в Redis навсегда"


def test_driver_offline_goes_through_one_door():
    """Сторож класса: флаг «на линии» гасит только `instant_service.driver_go_offline`.

    Тот же урок, что с полом и с вердиктом по документам: правило, написанное в обработчике
    (тут — «сняли с линии → убери координаты»), молча не работает в остальных дверях.
    """
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    hits = []
    for path in root.rglob("*.py"):
        module = ast.parse(path.read_text(encoding="utf-8"))
        if not any(
            (isinstance(node, ast.alias) and node.name == "DriverProfile")
            or (isinstance(node, ast.Name) and node.id == "DriverProfile")
            or (isinstance(node, ast.Attribute) and node.attr == "DriverProfile")
            for node in ast.walk(module)
        ):
            continue  # у курьера свой профиль, presence у него нет
        for statement in module.body:
            if (path == root / "instant_service.py" and isinstance(statement, ast.FunctionDef)
                    and statement.name == "driver_go_offline"):
                continue
            for node in ast.walk(statement):
                if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                    continue
                if not (isinstance(node.value, ast.Constant) and node.value.value is False):
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(target, ast.Attribute) and target.attr == "online" for target in targets):
                    hits.append(f"{path.relative_to(root).as_posix()}:{node.lineno}")
    assert not hits, "снимают с линии мимо driver_go_offline: " + ", ".join(hits)


def test_retention_sweeps_coordinates_without_heartbeat(client, user_factory, fake_redis):
    """Главный случай: человек не снимает тумблер, а просто закрывает приложение.

    Heartbeat истекает сам, а точка в GEO — нет. Чистка убирает только тех, у кого свежего
    сигнала уже нет; кто на линии — остаётся.
    """
    from app import cleanup
    from app.instant_service import PRESENCE_KEY
    from test_instant import _driver_online, _heartbeat, ORIG

    live = _driver_online(client, user_factory, "LiveDrv")
    _heartbeat(client, live, ORIG)
    gone = _driver_online(client, user_factory, "GhostDrv")
    _heartbeat(client, gone, ORIG)

    # У «призрака» heartbeat истёк (в жизни — просто закрыл приложение).
    fake_redis.delete(f"presence:hb:{gone['id']}")

    cleanup._clean_stale_presence()

    members = set(fake_redis.zrange(PRESENCE_KEY, 0, -1))
    assert f"driver:{gone['id']}" not in members, "залипшие координаты остались навсегда"
    assert f"driver:{live['id']}" in members, "чистка убрала водителя, который сейчас на линии"

# --------------------- 18. Волна 13: двойной тап плодил счета ---------------------
# Каждый вызов «поднять поездку» создавал НОВЫЙ счёт. Человек видел три разных QR на одну
# поездку и мог заплатить дважды — а поднятие одно. Админу при этом прилетало три
# уведомления «поступил платёж». Проверено: 3 тапа = 3 счёта и 3 пинга.

def test_repeated_boost_taps_reuse_the_same_bill(client, user_factory, monkeypatch):
    """Повтор возвращает ТОТ ЖЕ счёт и не будит админа второй раз."""
    import app.routers.payments as pay
    from app.config import settings as cfg
    from app.db import engine as _engine
    from app.models import Payment
    from sqlmodel import Session as _S, select as _sel

    pings = []
    monkeypatch.setattr(pay, "notify_admin_telegram", lambda *a, **k: pings.append(1), raising=False)
    monkeypatch.setattr(cfg, "payments_provider", "sbp_manual", raising=False)

    drv = user_factory("Буст: двойной тап", role=UserRole.driver)
    r = client.post("/rides", headers=drv["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай",
        "depart_at": (utcnow() + timedelta(days=1)).replace(microsecond=0).isoformat(),
        "seats_total": 3, "price": 300})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]

    ids = []
    for _ in range(3):
        resp = client.post("/boost/create", headers=drv["auth"], json={"ride_id": rid, "tier": "quick"})
        assert resp.status_code == 200, resp.text
        ids.append(resp.json()["payment_id"])

    assert len(set(ids)) == 1, f"на один буст выписано несколько счетов: {ids}"
    assert len(pings) == 1, f"админа разбудили {len(pings)} раза на один счёт"

    with _S(_engine) as s2:
        n = len(s2.exec(_sel(Payment.id).where(Payment.user_id == drv["id"],
                                               Payment.purpose == "boost")).all())
    assert n == 1, f"счетов в базе: {n}"

    # Другой тариф — осознанный выбор человека, ему нужен свой счёт.
    other = client.post("/boost/create", headers=drv["auth"], json={"ride_id": rid, "tier": "day"})
    assert other.status_code == 200, other.text
    assert other.json()["payment_id"] != ids[0], "смена тарифа должна давать новый счёт"

# --------------------- 19. Волна 14: телефон уезжал в лог сервера ---------------------
# Скруб персональных данных был написан и работал — но только на выходе в Sentry. Локальный
# лог сервера писал текст исключения как есть, а SQLAlchemy вкладывает в `IntegrityError`
# параметры запроса: телефон, имя, город. Логи лежат на диске и попадают в чужие руки при
# разборе инцидента — §8 CLAUDE.md и 152-ФЗ говорят прямо: чувствительное не логируем.

def test_phone_never_reaches_the_server_log():
    """Текст ошибки БД со стеком — через скруб: номер заменяется, стек остаётся целым."""
    from app.observability import scrub_exc

    try:
        raise ValueError(
            "(sqlite3.IntegrityError) UNIQUE constraint failed: user.phone "
            "[parameters: ('+79991234567', 'Айгуль', 'Баймак')]"
        )
    except ValueError as e:
        text = scrub_exc(e)

    assert "+79991234567" not in text, "телефон ушёл в лог сервера"
    assert "<телефон>" in text
    # Стек нужен для отладки — его не режем.
    assert "Traceback" in text and "test_phone_never_reaches_the_server_log" in text


def test_error_handler_logs_through_the_scrubber(caplog):
    """Проверяем не хелпер, а саму дверь: обработчик 500 обязан звать скруб."""
    import asyncio
    import logging

    from fastapi import Request

    from app.middleware import unhandled_exception_handler

    request = Request({"type": "http", "method": "POST", "path": "/audit-unmatched-fixture"})

    exc = ValueError("[parameters: ('+79991234567', 'Айгуль')]")
    loop = asyncio.new_event_loop()
    try:
        with caplog.at_level(logging.ERROR):
            loop.run_until_complete(unhandled_exception_handler(request, exc))
    finally:
        loop.close()

    # getMessage() уже подставляет аргументы (%s) — берём его как есть.
    logged = chr(10).join(r.getMessage() for r in caplog.records)
    # Сначала убеждаемся, что прибор вообще что-то поймал: тест, проверяющий пустую строку,
    # зелёный всегда и не значит ничего (эту ошибку ловили в этой же сессии дважды).
    assert caplog.records, "обработчик не записал в лог ничего — тест ничего не проверяет"
    assert "+79991234567" not in logged, f"телефон в логе: {logged[:300]}"
    assert "<телефон>" in logged, "скруб не сработал в самом обработчике"
    assert "[ERR] POST <unmatched>:" in logged
    assert "/audit-unmatched-fixture" not in logged
