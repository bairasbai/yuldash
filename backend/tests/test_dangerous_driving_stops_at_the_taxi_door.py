# -*- coding: utf-8 -*-
"""Жалоба «опасное вождение» закрывает такси — и оставляет открытой платную доставку (волна 214).

Пассажир жалуется на **опасное вождение** или **угрозу безопасности**. Это тяжёлая категория:
сервис не ждёт накопления жалоб, а немедленно снимает человека с такси **до разбора живым
админом** и пишет в Telegram дежурному. Самое быстрое решение во всём приложении — именно
потому, что речь про руль и чужую жизнь.

Пауза живёт в `TaxiQualityPause`, сторожит её `guard_taxi_quality`, и зовут
её из одного места — водительского гейта такси. До курьерской двери она не доходит: у курьера
своя пауза (`CourierProfile.paused_until`), и ставит её только его собственная лестница
качества — по оценкам за доставки, которые он вёз. `app/quality.py` про `CourierProfile`
не знает вообще.

**Итог.** Вечером на человека пожаловались за опасное вождение, сервис закрыл ему такси
и позвал админа. Он открывает вкладку доставки и в ту же минуту берёт платный рейс
Акъяр — Сибай. Тот же руль, та же трасса, тот же разбор, которого ещё не было.

**Попутку трогать нельзя, и это не оговорка.** «Попутка мягче такси» — записанный принцип,
и текст паузы прямо обещает человеку «Попутка работает как обычно». Попутка — это сосед,
который и так едет в Сибай. Курьерская доставка — платная работа, тот же профессиональный
режим, что и такси; проект уже трижды решал этот вопрос одинаково (усталость — волна 194,
срок документов — 29.08, готовность к рейсу — волна 213), и довод каждый раз был один:
руль не спрашивает, человек в машине или коробка.

Поэтому проба проверяет обе стороны сразу: платная доставка обязана закрыться, попутка
обязана остаться открытой.
"""
from __future__ import annotations

import pytest
from datetime import timedelta

from sqlmodel import Session, select

from app import quality
from app.taxi_quality_pause_models import TaxiQualityPause
from app.config import settings
from app.db import engine
from app.models import UserRole
from app.timeutil import utcnow
from conftest import upload_doc

from test_api import _ride


@pytest.fixture(autouse=True)
def _режимы():
    было = settings.taxi_enabled, settings.courier_enabled
    settings.taxi_enabled, settings.courier_enabled = True, True
    yield
    settings.taxi_enabled, settings.courier_enabled = было


@pytest.fixture(autouse=True)
def _тихо(monkeypatch):
    monkeypatch.setattr("app.services.send_push", lambda *a, **k: None)
    monkeypatch.setattr("app.routers.parcels.notify_admin_telegram", lambda *a, **k: None)
    monkeypatch.setattr("app.routers.courier.notify_admin_telegram", lambda *a, **k: None)


def _курьер_на_линии(client, user_factory, имя="ОпасныйКурьер"):
    админ = user_factory(name=f"Админ{имя}", role=UserRole.admin)
    c = user_factory(name=имя, role=UserRole.driver)
    aid = client.post("/courier/apply", headers=c["auth"],
                      json={"transport": "car",
                            "selfie_url": upload_doc(client, c["auth"])}).json()["id"]
    assert client.post(f"/admin/courier-applications/{aid}/approve",
                       headers=админ["auth"]).status_code == 200
    assert client.post("/courier/online", headers=c["auth"],
                       json={"zone": "region"}).status_code == 200
    # Профиль водителя: пауза такси живёт именно в нём, без него вешать её не на что.
    assert client.post("/driver/online", headers=c["auth"],
                       json={"online": True}).status_code == 200
    return c


def _заказ(client, отправитель):
    r = client.post("/courier/orders", headers=отправитель["auth"], json={
        "from_city": "Акъяр", "to_city": "Сибай",
        "from_lat": 51.90, "from_lng": 58.20, "to_lat": 52.71, "to_lng": 58.66,
        "size": "small", "description": "Лекарство",
        "receiver_name": "Гөлнара", "receiver_phone": "+79990001177",
        "rules_accepted": True, "delivery_type": "courier", "urgency": "bypath",
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _пожаловались_на_опасное_вождение(водитель_id: int) -> None:
    """Пауза ровно та, которую ставит тяжёлая жалоба: «до разбора у живого человека»."""
    with Session(engine) as s:
        prof = quality.pause_taxi(s, водитель_id, hours=None,
                                  reason=quality.PAUSE_REASON_REVIEW)
        assert prof is not None and quality.under_severe_review(s, водитель_id), (
            "тест слеп: пауза такси не поставилась"
        )


def test_под_разбором_за_опасное_вождение_курьер_берёт_платный_рейс(client, user_factory):
    """Главное: сервис уже решил, что этому человеку сегодня за руль нельзя."""
    курьер = _курьер_на_линии(client, user_factory)
    отправитель = user_factory(name="ОпасныйОтпр")
    pid = _заказ(client, отправитель)

    _пожаловались_на_опасное_вождение(курьер["id"])

    взял = client.post(f"/parcels/{pid}/accept", headers=курьер["auth"])

    assert взял.status_code == 403, (
        f"человек под разбором за опасное вождение взял платный рейс (ответ {взял.status_code}). "
        "Сервис в ту же минуту снял его с такси и позвал живого админа — а вкладка доставки "
        "осталась открытой: тот же руль, та же трасса Акъяр — Сибай, тот же неразобранный "
        "случай"
    )


def test_попутку_под_разбором_по_прежнему_можно(client, user_factory):
    """Обратная сторона, и она такая же важная: попутку закрывать НЕЛЬЗЯ.

    «Попутка мягче такси» — записанный принцип, и текст паузы прямо обещает человеку
    «Попутка работает как обычно». Сосед, который и так едет в Сибай, — не профессиональный
    рейс. Если починка заденет попутку, она сломает обещание, данное человеку в лицо.
    """
    водитель = _курьер_на_линии(client, user_factory, имя="ОпасныйПопутчик")
    _пожаловались_на_опасное_вождение(водитель["id"])

    ride_id = _ride(client, водитель, comment="под разбором, но еду по своим делам")

    assert ride_id, "попутка перестала публиковаться на паузе такси — сломано обещание"


def test_доставка_по_пути_под_разбором_остаётся(client, user_factory):
    """Обратная сторона: «по пути» — это попутка с коробкой, а не платный рейс.

    Там по замыслу не стоит ни один водительский гейт: человек едет в Сибай и заодно
    завозит соседу пакет. Починка не должна перепутать её с курьерским заказом.
    """
    водитель = _курьер_на_линии(client, user_factory, имя="ОпасныйПопутный")
    отправитель = user_factory(name="ОпасныйОтпрПоПути")
    r = client.post("/parcels", headers=отправитель["auth"], json={
        "from_city": "Акъяр", "to_city": "Сибай",
        "size": "small", "description": "пакет соседу",
        "receiver_name": "Гөлнара", "receiver_phone": "+79990001178",
        "rules_accepted": True,
    })
    assert r.status_code == 200, r.text
    pid = r.json()["id"]

    _пожаловались_на_опасное_вождение(водитель["id"])

    взял = client.post(f"/parcels/{pid}/accept", headers=водитель["auth"])

    assert взял.status_code == 200, (
        f"«по пути» закрыли вместе с платной доставкой ({взял.text}): это попутка с коробкой, "
        "и водительских гейтов там нет по замыслу"
    )


def test_без_паузы_курьер_работает_как_обычно(client, user_factory):
    """Обратная сторона: жалобы не было — не мешаем."""
    курьер = _курьер_на_линии(client, user_factory, имя="ЧистыйБезЖалоб")
    отправитель = user_factory(name="ЧистыйОтпр")
    pid = _заказ(client, отправитель)

    взял = client.post(f"/parcels/{pid}/accept", headers=курьер["auth"])

    assert взял.status_code == 200, (
        f"курьер без единой жалобы не смог взять заказ ({взял.text})"
    )


# ---------------------------------------------------------------------------
# Разбор мутаций: проба покрывала одну дверь из двух и ни одной границы.
#
# Три мутации прошли мимо: снять гейт с выхода на курьерскую линию, заставить его
# срабатывать на ЛЮБУЮ паузу такси и заставить его игнорировать срок. Каждая — настоящая
# поломка, и каждую пропускала сама проба. Тесты ниже закрывают все три.
# ---------------------------------------------------------------------------
def test_под_разбором_на_курьерскую_линию_не_выходим(client, user_factory):
    """Вторая дверь: человеку честнее узнать сразу, а не после вечера ожидания.

    Соседняя курьерская пауза стоит на обеих дверях — и на выходе на линию, и на приёме.
    Если разбор закрывает только приём, человек весь вечер висит «на линии», получает
    рассылку о заказах и упирается в отказ на каждом.
    """
    курьер = _курьер_на_линии(client, user_factory, имя="ОпасныйНаЛинии")

    _пожаловались_на_опасное_вождение(курьер["id"])

    снова = client.post("/courier/online", headers=курьер["auth"], json={"zone": "region"})

    assert снова.status_code == 403, (
        f"человек под разбором за опасное вождение спокойно вышел на курьерскую линию "
        f"(ответ {снова.status_code}) и ждёт заказов, которых ему всё равно не дадут"
    )


def test_накопленные_жалобы_к_таксисту_курьера_не_трогают(client, user_factory):
    """Договор, ради которого гейт смотрит именно на ПРИЧИНУ паузы.

    Пауза по накопленным жалобам (`reports`) — это про качество ТАКСИ-сервиса: нахамил,
    грязная машина, опоздал. У курьера своя лестница по своим оценкам за доставки — так
    решила волна 186, и решила по делу: лестница отнимает у человека работу, а работа
    у него может быть другая.

    Если гейт начнёт срабатывать на любую паузу такси, накопленные жалобы к таксисту
    молча отнимут человеку курьерский заработок — ровно то, что волна 186 разбирала
    и запретила.
    """
    курьер = _курьер_на_линии(client, user_factory, имя="ЖалобыТаксиста")
    отправитель = user_factory(name="ЖалобыОтпр")
    pid = _заказ(client, отправитель)

    with Session(engine) as s:
        quality.pause_taxi(s, курьер["id"], hours=72,
                           reason=quality.PAUSE_REASON_REPORTS)

    взял = client.post(f"/parcels/{pid}/accept", headers=курьер["auth"])

    assert взял.status_code == 200, (
        f"накопленные жалобы к ТАКСИСТУ отняли человеку курьерскую работу ({взял.text}). "
        "У курьера своя лестница по своим оценкам — так решила волна 186"
    )


def test_разбор_кончился_человек_снова_работает(client, user_factory):
    """Обратная сторона: пауза «до разбора» — не навсегда.

    Админ разобрал и снял паузу — платная работа обязана открыться в ту же минуту. Иначе
    «до разбора» превращается в пожизненное, и человек теряет заработок за то, в чём его
    уже оправдали.
    """
    курьер = _курьер_на_линии(client, user_factory, имя="РазборКончился")
    отправитель = user_factory(name="РазборОтпр")
    pid = _заказ(client, отправитель)

    _пожаловались_на_опасное_вождение(курьер["id"])
    assert client.post(f"/parcels/{pid}/accept",
                       headers=курьер["auth"]).status_code == 403      # пока идёт — нельзя

    with Session(engine) as s:
        assert quality.maybe_release_review_pause(s, курьер["id"])

    взял = client.post(f"/parcels/{pid}/accept", headers=курьер["auth"])

    assert взял.status_code == 200, (
        f"админ разобрал жалобу и снял паузу, а платная работа так и не открылась "
        f"({взял.text}): «до разбора» стало пожизненным"
    )


def test_срок_паузы_вышел_сам_и_работа_открылась(client, user_factory):
    """Обратная сторона: пауза кончается по сроку, а не только по кнопке админа.

    Предыдущий тест снимает ограничение разбора (`maybe_release_review_pause`). На нём мутация
    «гейт не смотрит на срок» оставалась зелёной: поля-то нет. Здесь поле на месте, а срок
    прошёл — так бывает, когда до разбора не дошли руки и пауза истекла сама.
    """
    from app.models import DriverProfile

    курьер = _курьер_на_линии(client, user_factory, имя="СрокВышел")
    отправитель = user_factory(name="СрокОтпр")
    pid = _заказ(client, отправитель)

    _пожаловались_на_опасное_вождение(курьер["id"])
    with Session(engine) as s:
        prof = s.exec(select(DriverProfile).where(
            DriverProfile.user_id == курьер["id"])).first()
        pause = s.get(TaxiQualityPause, (prof.id, quality.PAUSE_REASON_REVIEW))
        pause.until = utcnow() - timedelta(hours=1)
        s.add(pause)
        s.commit()

    взял = client.post(f"/parcels/{pid}/accept", headers=курьер["auth"])

    assert взял.status_code == 200, (
        f"срок паузы вышел час назад, а человека всё ещё не пускают работать ({взял.text}): "
        "«до разбора» стало пожизненным"
    )
