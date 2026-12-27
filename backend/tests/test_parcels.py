"""M3 — доставка посылок между сёлами: позитив и негатив.

Проверяем весь флоу (отправитель создаёт → курьер видит без телефона → accept → видит телефон →
in_transit → delivered по коду → statement) и ошибки (правила, размер, чужие/свои, неверный код,
приватность телефона в /available). Все detail для 4xx — двуязычный dict {ru, ba}: ассертим str(detail).
"""
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from app import geo
from app.db import engine
from app.models import ParcelDelivery, Settlement, UserRole


def _create_parcel(client, sender, **overrides):
    body = {
        "from_city": "Стерлитамак",
        "to_city": "Уфа",
        "size": "small",
        "description": "Лекарство для бабушки",
        "receiver_name": "Гүзәл",
        "receiver_phone": "+79990001122",
        "rules_accepted": True,
    }
    body.update(overrides)
    return client.post("/parcels", headers=sender["auth"], json=body)


# ------------------------- ПОЗИТИВ -------------------------

def test_full_happy_path(client, user_factory):
    sender = user_factory(name="Отправитель")
    courier = user_factory(name="Курьер", role=UserRole.driver)

    # создание
    r = _create_parcel(client, sender, from_city="Сибай", to_city="Уфа")
    assert r.status_code == 200, r.text
    p = r.json()
    pid = p["id"]
    assert p["status"] == "created"
    # Сбор платформы за «по пути» по умолчанию не начисляется: платить его некому, а начислять
    # «в воздух» и показывать как выручку — враньё (аудит 2026-07-26, settings.parcel_fee_enabled).
    assert p["fee_kop"] == 0
    assert p["confirm_code"]                     # отправитель видит код
    code = p["confirm_code"]
    assert p["receiver_name"] == "Гүзәл"

    # в /available у курьера — БЕЗ телефона получателя
    ra = client.get("/parcels/available", headers=courier["auth"])
    assert ra.status_code == 200, ra.text
    mine_row = next(x for x in ra.json() if x["id"] == pid)
    assert not mine_row.get("receiver_phone")    # ключа нет или пуст
    assert "confirm_code" not in mine_row        # код тоже скрыт

    # accept → курьер видит телефон
    rac = client.post(f"/parcels/{pid}/accept", headers=courier["auth"])
    assert rac.status_code == 200, rac.text
    assert rac.json()["status"] == "accepted"
    assert rac.json()["receiver_phone"] == "+79990001122"
    assert rac.json()["sender_name"] == "Отправитель"
    assert rac.json()["sender_phone"]
    assert rac.json()["courier_id"] == courier["id"]

    # /carrying содержит + телефон виден
    rc = client.get("/parcels/carrying", headers=courier["auth"])
    assert rc.status_code == 200, rc.text
    carry = next(x for x in rc.json() if x["id"] == pid)
    assert carry["receiver_phone"] == "+79990001122"
    assert carry["sender_name"] == "Отправитель"
    assert carry["sender_phone"] == rac.json()["sender_phone"]

    # отправитель видит курьера в /parcels/mine
    rm = client.get("/parcels/mine", headers=sender["auth"])
    mine = next(x for x in rm.json() if x["id"] == pid)
    assert mine["courier"]["id"] == courier["id"]

    # in_transit
    rt = client.post(f"/parcels/{pid}/status", headers=courier["auth"], json={"status": "in_transit"})
    assert rt.status_code == 200, rt.text
    assert rt.json()["status"] == "in_transit"

    # delivered по верному коду
    rd = client.post(f"/parcels/{pid}/status", headers=courier["auth"], json={"status": "delivered", "code": code})
    assert rd.status_code == 200, rd.text
    assert rd.json()["status"] == "delivered"
    assert rd.json()["delivered_at"]

    # после доставки — не в /carrying
    rc2 = client.get("/parcels/carrying", headers=courier["auth"])
    assert all(x["id"] != pid for x in rc2.json())

    # Новый клиент запрашивает короткую историю: финальная карточка не исчезает сразу после
    # вручения и остаются достижимы квитанция, оценка и спор.
    recent = client.get("/parcels/carrying?include_recent=true", headers=courier["auth"])
    recent_row = next(x for x in recent.json() if x["id"] == pid)
    assert recent_row["status"] == "delivered"
    assert recent_row["sender_name"] == "Отправитель"

    # admin statement: считает доставленные, а «собрано» — только реально оплаченные комиссии
    admin = user_factory(name="Админ", role=UserRole.admin)
    radm = client.get("/admin/parcels", headers=admin["auth"])
    assert radm.status_code == 200, radm.text
    st = radm.json()["statement"]
    assert st["delivered_count"] >= 1
    row = next(x for x in radm.json()["parcels"] if x["id"] == pid)
    assert row["confirm_code"] == code           # админ видит код (для поддержки)


def test_available_excludes_own(client, user_factory):
    sender = user_factory(name="Отпр2")
    r = _create_parcel(client, sender, from_city="Учалы", to_city="Уфа")
    pid = r.json()["id"]
    # свою заявку в /available сам отправитель НЕ видит
    ra = client.get("/parcels/available", headers=sender["auth"])
    assert all(x["id"] != pid for x in ra.json())


def test_city_filter(client, user_factory):
    sender = user_factory(name="Отпр3")
    courier = user_factory(name="Кур3", role=UserRole.driver)
    r = _create_parcel(client, sender, from_city="Бирск", to_city="Нефтекамск")
    pid = r.json()["id"]
    ra = client.get("/parcels/available?from_city=бирск&to_city=Нефтекамск", headers=courier["auth"])
    assert any(x["id"] == pid for x in ra.json())
    rb = client.get("/parcels/available?from_city=Уфа", headers=courier["auth"])
    assert all(x["id"] != pid for x in rb.json())


# ------------------------- НЕГАТИВ -------------------------

def test_parcel_creation_requires_a_known_explicit_district(client, user_factory, monkeypatch):
    sender = user_factory(name="Отправитель с районом")
    place = f"Тестовое село {sender['id']}"
    with Session(engine) as session:
        session.add_all([
            Settlement(name_ru=place, region="РБ", kind="village", district="Первый р-н", lat=54.1, lng=56.1),
            Settlement(name_ru=place, region="РБ", kind="village", district="Второй р-н", lat=54.2, lng=56.2),
        ])
        session.commit()

    for field in ("from_city", "to_city"):
        rejected = _create_parcel(client, sender, **{field: f"{place} (Другой р-н)"})
        assert rejected.status_code == 422
        detail = rejected.json()["detail"]
        assert detail["code"] == "settlement_district_unresolved"
        assert detail["field"] == field and detail["ru"] and detail["ba"]

    route = {"from_city": f"{place} (Первый р-н)", "to_city": f"{place} (Второй р-н)"}
    created = _create_parcel(client, sender, **route)
    assert created.status_code == 200
    parcel_id = created.json()["id"]

    def unavailable_catalog(_session):
        raise SQLAlchemyError("Synthetic catalog failure")

    monkeypatch.setattr(geo, "fresh_catalog", unavailable_catalog)
    repeat = _create_parcel(client, sender, **route)
    assert repeat.status_code == 200 and repeat.json()["id"] == parcel_id
    rejected = _create_parcel(client, sender, **route, description="Новая посылка")
    assert rejected.status_code == 503
    assert rejected.json()["detail"]["code"] == "settlement_catalog_unavailable"

    with Session(engine) as session:
        query = select(ParcelDelivery.id).where(ParcelDelivery.sender_id == sender["id"])
        assert session.exec(query).all() == [parcel_id]


def test_create_requires_rules(client, user_factory):
    sender = user_factory()
    r = _create_parcel(client, sender, rules_accepted=False)
    assert r.status_code == 422
    assert "правила" in str(r.json()["detail"])


def test_create_unknown_size(client, user_factory):
    sender = user_factory()
    r = _create_parcel(client, sender, size="huge")
    assert r.status_code == 422
    assert "размер" in str(r.json()["detail"])


def test_create_requires_cities_and_receiver(client, user_factory):
    sender = user_factory()
    assert _create_parcel(client, sender, from_city="").status_code == 422
    assert _create_parcel(client, sender, to_city="").status_code == 422
    assert _create_parcel(client, sender, receiver_name="").status_code == 422


def test_cannot_accept_own(client, user_factory):
    sender = user_factory()
    r = _create_parcel(client, sender)
    pid = r.json()["id"]
    ra = client.post(f"/parcels/{pid}/accept", headers=sender["auth"])
    assert ra.status_code == 409
    assert "свою" in str(ra.json()["detail"])


def test_cannot_accept_twice(client, user_factory):
    sender = user_factory()
    c1 = user_factory(role=UserRole.driver)
    c2 = user_factory(role=UserRole.driver)
    pid = _create_parcel(client, sender).json()["id"]
    assert client.post(f"/parcels/{pid}/accept", headers=c1["auth"]).status_code == 200
    r2 = client.post(f"/parcels/{pid}/accept", headers=c2["auth"])
    assert r2.status_code == 409
    assert "инде" in str(r2.json()["detail"]) or "взяли" in str(r2.json()["detail"])


def test_delivered_wrong_code(client, user_factory):
    sender = user_factory()
    courier = user_factory(role=UserRole.driver)
    pid = _create_parcel(client, sender).json()["id"]
    client.post(f"/parcels/{pid}/accept", headers=courier["auth"])
    # «Забрал» — обязательный шаг перед вручением (аудит 2026-08-07): без него ответ был бы
    # про порядок статусов, а тест здесь про другое — про неверный код.
    client.post(f"/parcels/{pid}/status", headers=courier["auth"], json={"status": "in_transit"})
    r = client.post(f"/parcels/{pid}/status", headers=courier["auth"], json={"status": "delivered", "code": "ZZZZZZ"})
    assert r.status_code == 422
    assert "код" in str(r.json()["detail"]).lower() or "коды" in str(r.json()["detail"])


def test_move_not_courier(client, user_factory):
    sender = user_factory()
    courier = user_factory(role=UserRole.driver)
    stranger = user_factory(role=UserRole.driver)
    pid = _create_parcel(client, sender).json()["id"]
    client.post(f"/parcels/{pid}/accept", headers=courier["auth"])
    r = client.post(f"/parcels/{pid}/status", headers=stranger["auth"], json={"status": "in_transit"})
    assert r.status_code == 404
    assert "табылманы" in str(r.json()["detail"]) or "не найдена" in str(r.json()["detail"])


def test_cancel_delivered(client, user_factory):
    sender = user_factory()
    courier = user_factory(role=UserRole.driver)
    r = _create_parcel(client, sender)
    pid = r.json()["id"]
    code = r.json()["confirm_code"]
    client.post(f"/parcels/{pid}/accept", headers=courier["auth"])
    # Полный путь: забрал → вручил. Прямой переход accepted→delivered закрыт (аудит 2026-08-07),
    # а тест про отмену УЖЕ доставленной посылки — значит доставка должна реально состояться.
    client.post(f"/parcels/{pid}/status", headers=courier["auth"], json={"status": "in_transit"})
    client.post(f"/parcels/{pid}/status", headers=courier["auth"], json={"status": "delivered", "code": code})
    rc = client.post(f"/parcels/{pid}/cancel", headers=sender["auth"])
    assert rc.status_code == 409
    assert "доставлена" in str(rc.json()["detail"])


def test_cancel_not_mine(client, user_factory):
    sender = user_factory()
    stranger = user_factory()
    pid = _create_parcel(client, sender).json()["id"]
    rc = client.post(f"/parcels/{pid}/cancel", headers=stranger["auth"])
    assert rc.status_code == 404
    assert "табылманы" in str(rc.json()["detail"]) or "не найдена" in str(rc.json()["detail"])


def test_available_hides_phone(client, user_factory):
    sender = user_factory()
    courier = user_factory(role=UserRole.driver)
    pid = _create_parcel(client, sender, receiver_phone="+79995554433").json()["id"]
    ra = client.get("/parcels/available", headers=courier["auth"])
    row = next(x for x in ra.json() if x["id"] == pid)
    assert not row.get("receiver_phone")     # ключа нет или пуст — телефон скрыт до принятия


def test_admin_only(client, user_factory):
    user = user_factory()
    r = client.get("/admin/parcels", headers=user["auth"])
    assert r.status_code == 403
