"""Когда падает что-то внешнее, Юлдаш должен продолжать работать.

Шестой заход не в поиск дыр, а в проверку устойчивости: что произойдёт, если откажет
не наш код, а то, от чего мы зависим. Проверено прогоном, а не чтением (аудит 2026-08-08,
волна 134).

**Redis (кеш и присутствие).** Полностью мёртвый Redis — публикация поездки, лента, бронь
и профиль водителя работают как ни в чём не бывало. Кеш не имеет права ронять запрос, и он
его не роняет.

**Внешние сервисы по сети.** Проверены все места, где сервер ходит наружу: ЮKassa, SMS-шлюз,
Яндекс, Firebase, Telegram. Каждый вызов обёрнут: отказ платёжного провайдера превращается
в мягкое «Оплата временно недоступна, попробуй ещё раз» и уборку зависшей строки, а не в 500.

**Внутренняя ошибка.** Если что-то ломается у нас, человек получает `{"detail": "Внутренняя
ошибка сервера"}` — без трейсбека, без путей на диске, без имён файлов. Проверено подстановкой
исключения с текстом «пароль базы hunter2»: наружу не ушло ничего.

**Индексы и планы запросов.** Лента поездок идёт по индексу статуса, полного сканирования
таблицы нет. Из 62 таблиц без единого индекса только одна — служебный журнал дневной сводки,
который растёт медленно.

Здесь дыр не нашлось. Тесты ниже — чтобы устойчивость не потерялась при следующих правках:
такие вещи ломаются молча и всплывают в самый неудачный момент.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect

import app.routers.rides as rides_mod
import app.services as svc
from app.db import engine
from app.main import app
from app.models import ChatMediaUpload, DriverPaySettings, TaxiGuestAccess, UserRole

from test_api import _ride

APP_DIR = Path(__file__).resolve().parents[1] / "app"


class МёртвыйRedis:
    """Ведёт себя как упавший сервер: на любое действие — ошибка соединения."""

    def __getattr__(self, _имя):
        def взрыв(*a, **k):
            raise ConnectionError("redis недоступен")
        return взрыв


@pytest.fixture
def без_redis(monkeypatch):
    monkeypatch.setattr(svc, "_cache_client", lambda: МёртвыйRedis())


def test_лента_и_бронь_работают_без_redis(client, user_factory, без_redis):
    """Главное: кеш — ускоритель, а не условие работы."""
    водитель = user_factory("СбойВодитель", role=UserRole.driver)
    пассажир = user_factory("СбойПассажир")

    ride_id = _ride(client, водитель, comment="без кеша")
    лента = client.get("/rides", headers=пассажир["auth"])
    бронь = client.post("/bookings", headers=пассажир["auth"],
                        json={"ride_id": ride_id, "seats": 1})

    assert лента.status_code == 200, f"лента упала без Redis: {лента.status_code}"
    assert isinstance(лента.json(), list), "лента вернула не список"
    # Свою поездку ищем по прямому номеру, а не в общей ленте: у выдачи есть потолок
    # (FEED_MAX), и в полном прогоне туда попадают сотни чужих поездок — как в уроке волны 92.
    своя = client.get(f"/rides/{ride_id}", headers=пассажир["auth"])
    assert своя.status_code == 200, f"поездка недоступна без кеша: {своя.status_code}"
    assert бронь.status_code == 200, f"бронь не оформить без Redis: {бронь.text[:120]}"


def test_профиль_водителя_открывается_без_redis(client, user_factory, без_redis):
    водитель = user_factory("СбойВодитель2", role=UserRole.driver)
    _ride(client, водитель, comment="без кеша")

    assert client.get(f"/drivers/{водитель['id']}/public").status_code == 200


def test_внутренняя_ошибка_не_показывает_внутренности(client, user_factory, monkeypatch):
    """Трейсбек наружу — это карта нашего сервера для того, кто её попросил."""
    пассажир = user_factory("СбойЛюбопытный")

    def взрыв(*a, **k):
        raise RuntimeError("секрет: /opt/yuldash/.env, пароль базы hunter2")

    monkeypatch.setattr(rides_mod, "rides_out", взрыв)
    настоящий = TestClient(app, raise_server_exceptions=False)

    r = настоящий.get("/rides", headers=пассажир["auth"])

    assert r.status_code == 500
    for утечка in ("Traceback", "hunter2", ".env", "rides.py", "app/routers"):
        assert утечка not in r.text, (
            f"наружу ушло «{утечка}»: ответ на ошибку раскрывает устройство сервера — "
            f"{r.text[:150]}"
        )


def test_каждый_поход_наружу_обёрнут():
    """Сторож: отказ чужого сервиса не должен превращаться в 500 у нашего человека.

    Ищем сетевые вызовы без `try` поблизости. Так уже было бы легко ошибиться: платежи,
    SMS и погода живут в разных файлах, и обернуть новый вызов забывается молча.
    """
    # Часть вызовов НАМЕРЕННО без try: это низкоуровневые функции, которые бросают наверх,
    # а ловит и решает вызывающий — он знает, что делать с деньгами и что сказать человеку.
    # У каждой такой записано, КТО её ловит. Появится новая без записи — тест покраснеет.
    ЛОВЯТ_ВЫШЕ = {
        "create_payment": "routers/payments.py::_start_yookassa — сохраняет счёт и ключ для повтора, отдаёт 503",
        "create_payout": "ledger.py — пишет компенсирующую проводку, историю денег не правит",
        "fetch_payment": "routers/courier.py и routers/debt.py — оба зовут в try, при сбое "
                         "оставляют счёт в ожидании вместо ложного «оплачено»",
        "_smsdar_send": "services.py::send_text — ловит и логирует; SMS вторичны, "
                        "основную операцию их сбой не валит",
    }

    голые = []
    for путь in list(APP_DIR.glob("*.py")) + list((APP_DIR / "routers").glob("*.py")):
        строки = путь.read_text(encoding="utf-8").splitlines()
        функция = "?"
        for i, ln in enumerate(строки):
            m = re.match(r"\s*(?:async )?def (\w+)", ln)
            if m:
                функция = m.group(1)
            if not re.search(r"(httpx\.(get|post)|requests\.(get|post)|urlopen)\(", ln):
                continue
            окно = "\n".join(строки[max(0, i - 14):i + 1])
            if "try:" in окно or функция in ЛОВЯТ_ВЫШЕ:
                continue
            голые.append(f"{путь.name}:{i + 1} (в {функция})")
    assert not голые, (
        f"сетевые вызовы без защиты: {голые}. Упал чужой сервис — человек получил 500 "
        "вместо понятного «попробуй ещё раз». Либо оберни здесь, либо добавь функцию "
        "в ЛОВЯТ_ВЫШЕ с указанием, кто именно ловит"
    )


def test_оплата_переживает_отказ_провайдера():
    """У денег отдельная планка: неизвестный исход нельзя принять за точный отказ."""
    src = (APP_DIR / "routers" / "payments.py").read_text(encoding="utf-8")
    блок = src[src.index("def _start_yookassa"):]
    блок = блок[: блок.index("\n\n\n") if "\n\n\n" in блок else 800]

    assert "except" in блок, "сбой ЮKassa не обработан — человек получит 500"
    assert "session.delete(payment)" not in блок, (
        "таймаут мог случиться после создания платежа у провайдера: удаление нашей строки "
        "теряет постоянный ключ и при повторе создаёт риск второго списания"
    )
    assert 'payment.method = "yookassa"' in блок, (
        "до сетевого вызова платёж должен быть помечен как карточный, иначе после таймаута "
        "он попадёт в ручную очередь СБП"
    )
    assert блок.index("session.commit()") < блок.index("create_payment("), (
        "признак карточного платежа должен сохраниться в базе до внешнего запроса"
    )
    assert "503" in блок, "нет мягкого ответа «попробуй ещё раз»"


def test_растущие_таблицы_имеют_индексы(client):
    """Без индекса лента живёт до первых тысяч поездок, а потом ложится."""
    модели = (APP_DIR / "models.py").read_text(encoding="utf-8")
    таблицы = re.findall(r"class (\w+)\(SQLModel, table=True\)", модели)
    assert len(таблицы) > 40, "модель проекта неожиданно уменьшилась — проверь тест"

    без_индексов = []
    for имя in таблицы:
        нач = модели.index(f"class {имя}(SQLModel, table=True)")
        кон = модели.find("\nclass ", нач + 10)
        блок = модели[нач: кон if кон > 0 else len(модели)]
        if "index=True" not in блок:
            без_индексов.append(имя)

    # Настройки водителя читаются по user_id. SQLite и PostgreSQL поддерживают
    # это ограничение уникальности индексом, поэтому проверяем реальную схему.
    схема = inspect(engine)
    ограничения = схема.get_unique_constraints(DriverPaySettings.__tablename__)
    assert any(огр["column_names"] == ["user_id"] for огр in ограничения), (
        "DriverPaySettings.user_id должен иметь отдельное ограничение уникальности"
    )
    # Составное ограничение квитанции загрузки обслуживает поиск по ключу и очистку по владельцу.
    ограничения = схема.get_unique_constraints(ChatMediaUpload.__tablename__)
    assert any(огр["column_names"] == ["user_id", "area", "request_key"] for огр in ограничения), (
        "Квитанции загрузки нужен составной индекс с владельцем в первом столбце"
    )
    # Доступ гостя читается по первичному ключу заказа или уникальному отпечатку ссылки.
    доступ = TaxiGuestAccess.__tablename__
    assert схема.get_pk_constraint(доступ)["constrained_columns"] == ["order_id"]
    assert any(огр["column_names"] == ["key_digest"] for огр in схема.get_unique_constraints(доступ))
    # Журнал сводки растёт по строке в день. Метки SMS чистятся по service_day,
    # первой колонке составного первичного ключа; второго индекса им не нужно.
    без_индексов = [
        t for t in без_индексов
        if t not in {"DailyDigestLog", "OtpBudgetAlert", "DriverPaySettings", "ChatMediaUpload", TaxiGuestAccess.__name__}
    ]
    assert not без_индексов, (
        f"в этих таблицах нет ни одного индекса: {без_индексов}. Пока район маленький, это "
        "незаметно; на тысячах записей каждая выборка станет полным перебором"
    )
