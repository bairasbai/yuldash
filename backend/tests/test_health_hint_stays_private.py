# -*- coding: utf-8 -*-
"""«Кто едет в больницу» — не для посторонних глаз.

Откуда взялось. Ручка `/medical-partners/{id}/rides` требует входа, и в ней прямо написано
почему: сам факт «кто и когда едет в конкретную клинику» — вывод о здоровье, а не просто
маршрут (152-ФЗ). Но та же связка спокойно уезжала во вторую дверь: `GET /rides` без токена
отдавал `partner_id` и `category=hospital` рядом с именем водителя и временем выезда
(аудит 2026-08-08, волна 22).

Здесь проверяются ВСЕ выходы сразу — лента, «рядом», карточка по прямой ссылке и фильтр
по категории, — потому что дыра ровно в том, что защиту поставили на один выход из четырёх.
И столько же внимания второй половине: вошедший человек обязан видеть всё как раньше,
иначе это не починка, а поломка функции.
"""
from datetime import timedelta
import uuid

import pytest
from sqlmodel import Session, select

from app.db import engine
from app.models import MedicalPartner, Ride, UserRole
from app.timeutil import utcnow


@pytest.fixture
def clinic():
    with Session(engine) as s:
        p = s.exec(select(MedicalPartner)).first()
        if p is None:
            p = MedicalPartner(name="Тестовая ЦРБ", city="Уфа", address="ул. Тестовая, 1",
                               lat=54.735, lng=55.958, description="Тест", active=True)
            s.add(p)
            s.commit()
            s.refresh(p)
        return p.id


@pytest.fixture
def hospital_ride(client, user_factory, clinic):
    """Опубликованная поездка «в больницу» + её водитель.

    Города уникальны на прогон: лента `/rides` отдаёт не более 200 поездок, и в общей
    сессионной базе после тысяч тестов свежая поездка может не попасть в первую страницу.
    Запросы ниже идут с `from_city`/`to_city` этой пары — толпа соседних тестов не влияет.
    """
    drv = user_factory("Больница: водитель", role=UserRole.driver)
    tag = uuid.uuid4().hex[:8]
    r = client.post("/rides", headers=drv["auth"], json={
        "from_city": f"БольницаОт{tag}", "to_city": f"БольницаДо{tag}",
        "depart_at": (utcnow() + timedelta(hours=10)).replace(microsecond=0).isoformat(),
        "seats_total": 3, "price": 800,
        "category": "hospital", "partner_id": clinic})
    assert r.status_code == 200, r.text
    return {"id": r.json()["id"], "partner_id": clinic, "driver": drv,
            "from_city": f"БольницаОт{tag}", "to_city": f"БольницаДо{tag}"}


def _hits(payload, partner_id):
    items = payload if isinstance(payload, list) else payload.get("items", [])
    return [x for x in items if x.get("partner_id") == partner_id]


def _near_params(ride):
    # Тот же уникальный маршрут, что в /rides: после тысяч тестов первая страница не вся база.
    return {"lat": 52.591, "lng": 58.317, "radius_km": 50,
            "from_city": ride["from_city"], "to_city": ride["to_city"]}
_PAGE = 200   # больше одной страницы ленты сервер не отдаёт (`DEFAULT_FEED_LIMIT`)


def _feed(client, query="", headers=None):
    """Вся лента `/rides` постранично, а не первая страница.

    В общей базе набора (PostgreSQL в CI — один процесс на все тесты) первую страницу — 200 поездок,
    поднятые первыми — занимают поездки других тестов, и поездка «в больницу» через несколько часов
    могла на неё просто не попасть (CI PR212). Тогда «аноним не видит связку» проходило бы вхолостую,
    а «вошедший видит» — падало. Читаем ВСЕ страницы: проверка не слабее, а строже прежней.

    Конец ленты — пустые страницы подряд, а не «страница короче 200»: сервер режет страницу в базе,
    а потом убирает из неё поездки заблокированных и отстранённых — неполная страница не последняя.
    """
    out, empty = [], 0
    for page_no in range(100):
        sep = "&" if query else ""
        r = client.get(f"/rides?{query}{sep}limit={_PAGE}&offset={page_no * _PAGE}", headers=headers)
        assert r.status_code == 200, r.text
        page = r.json()
        out += page
        empty = empty + 1 if not page else 0
        if empty >= 3:
            return out
    raise AssertionError("лента длиннее 100 страниц — тест не дочитал её")


_NEAR = "/rides/near?lat=52.591&lng=58.317&radius_km=50"


def _near(client, headers=None):
    """«Ближайшие» целиком: та же история, что с лентой, — страница ограничена, читаем все (`count` — всего)."""
    out = []
    for page_no in range(100):
        r = client.get(f"{_NEAR}&limit={_PAGE}&offset={page_no * _PAGE}", headers=headers)
        assert r.status_code == 200, r.text
        body = r.json()
        out += body.get("items", [])
        if (page_no + 1) * _PAGE >= body.get("count", 0):
            return out
    raise AssertionError("«Ближайшие» длиннее 100 страниц — тест не дочитал их")


# ----------------------------- аноним не видит связку -----------------------------
def test_лента_не_выдаёт_анониму_поездку_в_клинику(client, hospital_ride):
    r = client.get(f"/rides?from_city={hospital_ride['from_city']}&to_city={hospital_ride['to_city']}")
    assert r.status_code == 200
    assert any(x["id"] == hospital_ride["id"] for x in r.json()), "свежая поездка не попала в выборку — тест слеп"
    assert not _hits(r.json(), hospital_ride["partner_id"]), "связка с клиникой ушла анониму"
    feed = _feed(client)
    assert any(x["id"] == hospital_ride["id"] for x in feed), "поездки нет в ленте — проверка вхолостую"
    assert not _hits(feed, hospital_ride["partner_id"]), "связка с клиникой ушла анониму"


def test_рядом_не_выдаёт_анониму_поездку_в_клинику(client, hospital_ride):
    """Отдельный выход со своей сборкой ответа — и он тоже должен молчать.

    Именно здесь первая версия правки не сработала: фильтр применили к объектам из базы,
    а страница потом перечитывалась заново, и правка терялась.
    """
    r = client.get("/rides/near", params=_near_params(hospital_ride))
    assert r.status_code == 200
    assert any(x["id"] == hospital_ride["id"] for x in r.json()["items"]), "поездка не попала в выборку — тест слеп"
    assert not _hits(r.json(), hospital_ride["partner_id"])
    near = _near(client)
    assert any(x["id"] == hospital_ride["id"] for x in near), "поездки нет в «Ближайших» — проверка вхолостую"
    assert not _hits(near, hospital_ride["partner_id"])


def test_карточка_по_ссылке_не_выдаёт_анониму_клинику(client, hospital_ride):
    r = client.get(f"/rides/{hospital_ride['id']}")
    if r.status_code == 200:                      # карточка открыта по ссылке — но без связки
        assert r.json().get("partner_id") is None
        assert r.json().get("category") != "hospital"


def test_фильтром_по_больнице_анониму_выборку_не_собрать(client, user_factory, hospital_ride):
    """Затирать поле в ответе бесполезно, если выборку можно получить самим запросом.

    Проверяем именно это: в ответе на `?category=hospital` анониму обязана быть и ОБЫЧНАЯ
    поездка. Если её нет — значит выборка всё-таки сузилась до больничных, и человек знает,
    что перед ним они, как бы мы ни затирали метку в полях.
    """
    drv = user_factory("Фильтр: обычный водитель", role=UserRole.driver)
    ordinary = client.post("/rides", headers=drv["auth"], json={
        "from_city": hospital_ride["from_city"], "to_city": hospital_ride["to_city"],
        "depart_at": (utcnow() + timedelta(hours=11)).replace(microsecond=0).isoformat(),
        "seats_total": 3, "price": 300})
    assert ordinary.status_code == 200, ordinary.text
    ordinary_id = ordinary.json()["id"]

    # Анониму фильтр «hospital» намеренно не применяется (см. rides.py) — но города работают
    # всегда, поэтому выборка держит ровно две поездки этого теста и не зависит от толпы соседей.
    r = client.get(f"/rides?category=hospital&from_city={hospital_ride['from_city']}&to_city={hospital_ride['to_city']}")
    assert r.status_code == 200
    items = r.json()
    assert not _hits(items, hospital_ride["partner_id"])
    assert any(x["id"] == ordinary_id for x in items), "выборка сузилась до больничных"


def test_кеш_ленты_не_проносит_связку_мимо_чистки(client, hospital_ride, monkeypatch):
    """Конкретная поездка остаётся видимой после очистки в обеих ветках ленты."""
    import fakeredis

    from app import services as svc
    from app.routers import rides
    from test_free_text_is_not_a_billboard import ЛИЧНОЕ, _следы

    ride_id = hospital_ride["id"]
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        ride.comment = ЛИЧНОЕ
        session.add(ride)
        session.commit()

    original_order = rides.rideshare_feed_rank.passenger_order

    def target_first(*args):
        # Целевая поездка обязательно входит в штатный лимит даже в полной тестовой базе.
        return ((Ride.id == ride_id).desc(), *original_order(*args))

    cache = fakeredis.FakeStrictRedis(decode_responses=True)
    monkeypatch.setattr(svc, "_cache", cache)
    monkeypatch.setattr(svc, "_cache_tried", True)
    monkeypatch.setattr(rides.rideshare_feed_rank, "passenger_order", target_first)

    def assert_public_response(response):
        assert response.status_code == 200, response.text
        items = response.json()
        visible = next(item for item in items if item["id"] == ride_id)
        assert visible["category"] == "regular"
        assert visible["partner_id"] is None
        assert not _hits(items, hospital_ride["partner_id"])
        assert not _следы(visible["comment"])

    assert_public_response(client.get("/rides"))
    key, = cache.scan_iter(match="rides:active:v3*")
    cached = svc.cache_get_json(key)
    saved = next(item for item in cached if item["id"] == ride_id)
    assert saved["partner_id"] == hospital_ride["partner_id"]
    assert not _следы(saved["comment"])

    # Имитируем старую запись только в тестовом кеше. Проверяем очистку при чтении.
    saved["comment"] = ЛИЧНОЕ
    svc.cache_set_json(key, cached, 20)
    restored = svc.cache_get_json(key)
    assert restored is not None
    assert next(item for item in restored if item["id"] == ride_id)["comment"] == ЛИЧНОЕ

    def fail_if_rebuilt(*args, **kwargs):
        pytest.fail("Второй запрос должен читать кеш")

    monkeypatch.setattr(rides, "rides_out", fail_if_rebuilt)
    assert_public_response(client.get("/rides"))


def test_ручка_клиники_анониму_закрыта(client, hospital_ride):
    assert client.get(f"/medical-partners/{hospital_ride['partner_id']}/rides").status_code == 401


# ----------------------------- вошедший видит всё -----------------------------
def test_вошедший_видит_поездку_в_клинику_целиком(client, user_factory, hospital_ride):
    """Вторая половина обещания: барьер — вход, а не запрет функции."""
    me = user_factory("Больница: пассажир")
    pid = hospital_ride["partner_id"]
    cities = f"from_city={hospital_ride['from_city']}&to_city={hospital_ride['to_city']}"

    feed = client.get(f"/rides?{cities}", headers=me["auth"])
    assert _hits(feed.json(), pid), "вошедший перестал видеть связку — функция сломана"

    near = client.get("/rides/near", params=_near_params(hospital_ride), headers=me["auth"])
    assert near.status_code == 200, near.text
    assert _hits(near.json(), pid)

    filtered = client.get(f"/rides?category=hospital&{cities}", headers=me["auth"])
    assert _hits(filtered.json(), pid), "фильтр «в больницу» перестал работать для своих"
    assert all(x.get("category") == "hospital" for x in filtered.json()), "для своих фильтр по категории — настоящий"

    at_clinic = client.get(f"/medical-partners/{pid}/rides", headers=me["auth"])
    assert at_clinic.status_code == 200 and at_clinic.json()["count"] >= 1


def test_водитель_видит_свою_поездку_целиком(client, hospital_ride):
    r = client.get(f"/rides?from_city={hospital_ride['from_city']}&to_city={hospital_ride['to_city']}",
                   headers=hospital_ride["driver"]["auth"])
    assert _hits(r.json(), hospital_ride["partner_id"])


def test_обычные_поездки_не_задеты(client, user_factory):
    """Чистка касается только больничных: у остальных категория и поля на месте."""
    drv = user_factory("Обычная: водитель", role=UserRole.driver)
    tag = uuid.uuid4().hex[:8]
    r = client.post("/rides", headers=drv["auth"], json={
        "from_city": f"ОбычнаяОт{tag}", "to_city": f"ОбычнаяДо{tag}",
        "depart_at": (utcnow() + timedelta(hours=9)).replace(microsecond=0).isoformat(),
        "seats_total": 3, "price": 300, "category": "parcel"})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    feed = client.get(f"/rides?from_city=ОбычнаяОт{tag}&to_city=ОбычнаяДо{tag}").json()
    mine = [x for x in feed if x["id"] == rid]
    assert mine and mine[0]["category"] == "parcel", mine
