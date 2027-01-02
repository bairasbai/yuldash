"""Тестовое окружение: изолированная SQLite (НЕ трогает прод), env=dev."""
import atexit
import base64
import os
import pathlib
import tempfile
import time
from itertools import count

import pytest


def partner_review_version(client, headers, partner_id: int) -> int:
    response = client.get("/admin/partners", headers=headers)
    assert response.status_code == 200, response.text
    return next(partner["review_version"] for partner in response.json() if partner["id"] == partner_id)


os.environ["ENV"] = "dev"
# По умолчанию — изолированная SQLite. Если снаружи задан Postgres DATABASE_URL
# (CI-джоба для теста гонки брони `test_overbooking_concurrent`) — уважаем его, не перетираем.
#
# Файл СВОЙ У КАЖДОГО ПРОГОНА (в имени номер процесса). Раньше имя было общим, и два
# одновременных pytest (например «прогоняю весь набор в фоне» + «проверяю один файл»)
# сносили базу друг у друга: строка выше удаляет файл при импорте. Результат — 1151
# «упавший» тест с ошибкой «disk I/O error», хотя код в полном порядке (2026-08-06).
# Ложно-красный прогон опаснее отсутствующего: на него легко списать настоящую поломку —
# или, наоборот, час искать несуществующую.
_TMP = pathlib.Path(tempfile.gettempdir())
if not os.environ.get("DATABASE_URL", "").startswith("postgres"):
    _DB = _TMP / f"yuldash_test_{os.getpid()}.db"
    if _DB.exists():
        _DB.unlink()
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB.as_posix()}"
    atexit.register(lambda: _DB.unlink(missing_ok=True))   # свой файл за собой убираем
    # Хвосты от прогонов, прибитых по Ctrl+C или таймауту: старше суток — мусор.
    for _old in _TMP.glob("yuldash_test_*.db"):
        try:
            if _old != _DB and time.time() - _old.stat().st_mtime > 86_400:
                _old.unlink()
        except OSError:
            pass
os.environ["SEED_DEMO"] = "false"
os.environ["JWT_SECRET"] = "test-secret-key-1234567890"
# Лимитер выключен для тестов: все /auth-хиты сессии делят один IP 'testclient'
# и иначе упёрлись бы в строгий бюджет. Тест лимита включает его локально.
os.environ["RATE_LIMIT_ENABLED"] = "false"
# Гейт такси (волна 2): в тестах такси ВКЛЮЧЕНО (иначе весь instant-стек отдаёт 403 «скоро»).
# Сам гейт (выключенный флаг/города) проверяется в test_taxi_gate.py через monkeypatch.
os.environ["TAXI_ENABLED"] = "true"
# Обычные тесты попутки запускаются с открытым направлением. Гейт проверяется отдельно.
os.environ["RIDESHARE_ENABLED"] = "true"
# Запуск волнами (13.10.2026): посылки, реклама и «Скидки по пути» в проде по умолчанию
# выключены. В тестах включены по той же причине, что такси, — иначе сотни проверок этих
# направлений упёрлись бы в «скоро». Сами выключатели (выкл → «скоро», вкл → работает)
# проверяет test_wave_launch_switches.py через monkeypatch.
os.environ["PARCELS_ENABLED"] = "true"
os.environ["ADS_ENABLED"] = "true"
os.environ["BUSINESS_ENABLED"] = "true"
# Дневная сводка (B9b-3): middleware выключен, чтобы прогон после 21:00 местного не слал
# фоновую «сводку» посреди тестов. Сама логика проверяется в test_launch_extras.py напрямую.
os.environ["DAILY_DIGEST_ENABLED"] = "false"
# Ночная надбавка (×1,15 с 22:00 до 06:00 по Уфе) в тестах ВЫКЛЮЧЕНА — по той же причине,
# что и сводка выше: иначе половина проверок цены зависела бы от того, в котором часу
# запущен прогон. Набор, зелёный днём и красный ночью, — худший вид проверки: ему перестают
# верить и списывают на него настоящие поломки. Саму надбавку проверяет test_night_surge.py,
# он включает её локально и подставляет время.
os.environ["NIGHT_K_DEFAULT"] = "1.0"
# Тихие часы (волна 105) выключены в тестах — по той же причине, что и сводка строкой выше:
# иначе прогон начинает зависеть от того, который час на стене. Проверено 2026-08-15 в 22:01
# по Уфе: 17 тестов про уведомления стали красными, хотя код не менялся ни строкой (волна 111).
#
# Ложно-красный прогон опаснее отсутствующего: человек либо ищет несуществующую поломку, либо
# привыкает к красному и пропускает настоящую. Тесты самой тишины (`test_night_is_for_sleeping`)
# включают её себе обратно и задают время явно — так и должно быть: что проверяем, тем и управляем.
os.environ["QUIET_HOURS_TO"] = "0"

from datetime import date, timedelta  # noqa: E402
import sqlite3  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.main import app  # noqa: E402
from app.db import engine  # noqa: E402
from app.models import TaxiApplication, TaxiApplicationStatus, User, UserRole  # noqa: E402
from app.security import issue_tokens, make_token  # noqa: E402
from app.timeutil import utcnow  # noqa: E402


# SQLite по умолчанию НЕ проверяет внешние ключи — это её историческая особенность, а не наша
# настройка. Из-за неё тест мог посеять бронь на несуществующего пассажира, пройти зелёным
# дома и упасть только в CI-джобе на Postgres (аудит 2026-08-06: так жили 12 тестов).
# Хуже самой поломки то, что зелёный локальный прогон переставал что-либо значить.
# Включаем проверку и здесь — пусть ловится там, где пишут код, а не через час в CI.
@event.listens_for(Engine, "connect")
def _sqlite_foreign_keys_on(dbapi_connection, _record):
    if isinstance(dbapi_connection, sqlite3.Connection):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:   # триггерит lifespan → init_db
        yield c


@pytest.fixture
def spaced_trip_location_measurements(monkeypatch):
    """Разводит синтетические замеры на 5 с, оставляя часы окна реальными."""
    from app.routers import location

    clock = count(step=5.0)
    monkeypatch.setattr(location, "_measurement_clock", clock.__next__)


@pytest.fixture
def route_watch_pushes(monkeypatch):
    """Перехватывает транспорт подписок и делает фоновую задачу синхронной для проверок."""
    from app import services

    recipients = []

    def capture(session, user_id, title, body, data=None, *, before_send=None):
        if before_send is None or before_send():
            recipients.append(user_id)

    def deliver(items):
        with Session(engine) as session:
            for item in items:
                services.send_push_item(session, item)

    monkeypatch.setattr(services, "send_push", capture)
    monkeypatch.setattr(services, "_push_async", deliver)
    return recipients


@pytest.fixture(autouse=True)
def isolate_sms_test_peer(request):
    """The shared ASGI TestClient is a separate synthetic peer for each test."""
    from hashlib import sha256
    from app.routers import auth

    peer = int.from_bytes(sha256(request.node.nodeid.encode()).digest()[:4], "big")
    address = f"fd00::{peer >> 16:x}:{peer & 65535:x}"
    original = auth._sms_peer

    def test_peer(incoming):
        current = original(incoming)
        return address if current == "testclient" else current

    # Keep the shared monkeypatch fixture in the original teardown order.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(auth, "_sms_peer", test_peer)
        yield


@pytest.fixture
def sms_retry_elapsed(monkeypatch):
    """Advance SMS admission across the resend boundary in tests with sequential logins."""
    from app import otp_budget

    elapsed = timedelta()

    def advance():
        nonlocal elapsed
        elapsed += timedelta(seconds=otp_budget.RESEND_SECONDS)
        monkeypatch.setattr(otp_budget, "utcnow", lambda: utcnow() + elapsed)

    return advance


@pytest.fixture
def paid_notices_enabled(client):
    from app.models import AppSetting
    from app.owner_switches import EXTERNAL_KEYS

    with Session(engine) as session:
        previous = {key: session.get(AppSetting, key).value for key in EXTERNAL_KEYS}
        for key in EXTERNAL_KEYS:
            session.get(AppSetting, key).value = True
        session.commit()
    yield
    with Session(engine) as session:
        for key, value in previous.items():
            session.get(AppSetting, key).value = value
        session.commit()


@pytest.fixture
def set_paid_owner(monkeypatch):
    from app.config import settings

    def set_owner(user):
        with Session(engine) as session:
            monkeypatch.setattr(settings, "admin_telegram_chat_id", session.get(User, user["id"]).telegram_id)

    return set_owner


@pytest.fixture
def smsru_ready(monkeypatch, paid_notices_enabled):
    """Тестовый оператор подтверждает SMS без подключения к внешней сети."""
    import httpx
    from urllib.parse import parse_qs
    from app import smsru
    from app.config import settings

    monkeypatch.setattr(settings, "sms_provider", "smsru")
    monkeypatch.setattr(settings, "sms_notify_enabled", True)
    monkeypatch.setattr(settings, "sms_ru_api_id", "test-id")
    monkeypatch.setattr(settings, "sms_from", "SyntheticSender")

    def synthetic_send(request):
        assert request.method == "POST" and str(request.url) == "https://sms.ru/sms/send"
        recipient = parse_qs(request.content.decode())["to"][0]
        return httpx.Response(200, json={
            "status": "OK", "status_code": 100, "sms": {recipient: {"status": "OK", "status_code": 100}},
        })

    monkeypatch.setattr(smsru, "_client", lambda: httpx.Client(transport=httpx.MockTransport(synthetic_send)))


@pytest.fixture
def telegram_login_ready(client, monkeypatch):
    """Явно настроенный синтетический Telegram для тестов входа, без внешних отправок.

    RS-01 закрывает вход без бота/секрета и в dev. Тесты самого gate этой fixture
    не пользуются; проверки остальных этапов входа задают рабочую тестовую конфигурацию.
    """
    import httpx
    from app.config import settings

    monkeypatch.setattr(settings, "telegram_bot_token", "synthetic-telegram-bot")
    monkeypatch.setattr(settings, "telegram_webhook_secret", "synthetic-telegram-webhook")
    monkeypatch.setitem(client.headers, "X-Telegram-Bot-Api-Secret-Token", "synthetic-telegram-webhook")

    def synthetic_post(url, **kwargs):
        if not str(url).startswith("https://api.telegram.org/"):
            raise AssertionError("Unexpected external HTTP in Telegram login fixture")
        return httpx.Response(200, json={"ok": True, "result": {}})

    monkeypatch.setattr(httpx, "post", synthetic_post)


_uid_counter = {"n": 0}   # глобальный — уникальные юзеры через ВСЕ тесты (одна сессионная БД)


@pytest.fixture
def user_factory(client):
    def make(name="User", role=UserRole.passenger, taxi_approved: bool | None = None,
             gender: str = ""):
        """taxi_approved: None → водителю авто-одобряем заявку таксиста (существующие тесты
        такси-стека написаны про работающих таксистов); False → без заявки (для тестов гейта)."""
        _uid_counter["n"] += 1
        i = _uid_counter["n"]
        with Session(engine) as s:
            # gender: "" | female | male. Нужен тестам про «только женщины» — правило
            # проверяется у ОБЕИХ сторон (аудит 2026-08-08).
            u = User(phone=f"tg-test-{i}", name=name, telegram_id=f"test{i}", verified=True,
                     role=role, gender=gender)
            s.add(u)
            s.commit()
            s.refresh(u)
            if taxi_approved is None:
                taxi_approved = role == UserRole.driver
            if taxi_approved:
                s.add(TaxiApplication(
                    user_id=u.id, inn="123456789012", permit_number="Т-0001",
                    birth_date=date(1990, 1, 1), license_since_year=2010,
                    status=TaxiApplicationStatus.approved,
                ))
                s.commit()
            uid = u.id
            tok = (issue_tokens(s, uid, auth_method="telegram", auth_time=utcnow())["access_token"]
                   if role == UserRole.admin else make_token(uid))
            return {"id": uid, "token": tok, "auth": {"Authorization": f"Bearer {tok}"}}

    return make


@pytest.fixture
def gate_seen(monkeypatch) -> dict:
    """Счётчик вопросов канала «пора ли пересылать точку?» (`location.trip_is_live`).

    Барьер «кадр обработан сервером» для тестов порядка: кадр «до начала поездки» уходит в сокет, а
    `trip_starts` меняет базу напрямую, мимо сервера. Без барьера база могла смениться раньше, чем
    сервер разобрал кадр, — и кадр «до» честно уходил как «после» (ложно-красный тест)."""
    from app.routers import location
    seen = {"n": 0}
    real = location.trip_is_live

    def spy(*a, **k):
        seen["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(location, "trip_is_live", spy)
    return seen


# --- Настоящий загруженный документ (селфи курьера, фото прав и т.п.) ---
# Сервер принимает в заявку ТОЛЬКО ссылку на файл, который этот же человек загрузил через
# /upload/photo (`_ensure_owned_doc_url`). Раньше тесты слали выдуманную строку
# "secure/docs/s.jpg", и это скрывало настоящую дыру: селфи курьера принималось каким угодно
# адресом, а модерация грузила его с токеном админа в заголовке (аудит 2026-08-08).
# Хелпер загружает крошечный JPEG и возвращает честный URL — тесты идут тем же путём, что люди.
def upload_doc(client, auth) -> str:
    """Загрузить минимальный JPEG как приватный документ → его /secure/docs URL."""
    b64 = base64.b64encode(b"\xff\xd8\xfftest-jpeg").decode()
    r = client.post("/upload/photo", headers=auth, json={"photo_b64": b64, "ext": "jpg"})
    assert r.status_code == 200, r.text
    return r.json()["url"]

# --- Настоящее загруженное фото-доказательство (спор, фото «взял/отдал целой») ---
# Сервер принимает ТОЛЬКО снимок, который загрузил сам этот человек: имя файла начинается
# с его id (`guard_own_evidence`). Выдуманная строка вида "secure/evidence/pickup.jpg"
# скрывала настоящую дыру — чужое фото с лицами и травмами читалось посторонним
# (аудит 2026-08-08, волна 9). Хелпер ведёт тест тем же путём, что человека.
def upload_evidence(client, auth) -> str:
    """Загрузить минимальный JPEG как фото-доказательство → его /secure/evidence URL."""
    b64 = base64.b64encode(bytes([0xFF, 0xD8, 0xFF]) + b"test-evidence").decode()
    r = client.post("/upload/evidence", headers=auth, json={"photo_b64": b64, "ext": "jpg"})
    assert r.status_code == 200, r.text
    return r.json()["url"]
