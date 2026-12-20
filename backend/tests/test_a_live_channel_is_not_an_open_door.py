"""Живой канал — это открытая дверь в чужую поездку, если её не запереть (волна 180).

Через веб-сокеты идут самые чувствительные вещи: координаты машины в реальном времени
и переписка попутчиков. Семь каналов: три чата (попутка, такси, посылка), три потока
координат и общая карта.

**Проба.** Посторонний человек, не участник поездки, постучался во все каналы разом.
Везде получил отказ — защита на месте, дыры нет. Этот файл её и закрепляет: каналы легко
добавляются, и восьмой может появиться без проверки, а тесты останутся зелёными.

**Одну щель проба всё-таки нашла.** У шести каналов есть живой страж: раз в полминуты он
перепроверяет, можно ли человеку тут находиться, — вышел из аккаунта, забанили, отменил
бронь, и соединение закрывается само. У общей карты стража не было: она не отдаёт данных
(только сигнал «обнови список»), но открытое окно живёт часами, и подписка вышедшего
человека висела до закрытия приложения. Теперь страж есть и там.

Здесь два вида проверок:

1. **Живые** — посторонний стучится в каналы настоящей поездки и не проходит.
2. **Сторож по исходникам** — у каждого канала в коде есть и проверка личности, и живой
   страж. Он ловит не сегодняшнюю дыру, а завтрашнюю: канал, добавленный без замка.
"""
from __future__ import annotations

import json
import pathlib
import re

import pytest
from sqlmodel import Session

from app.db import engine
from app.models import Booking, BookingStatus, InstantOrder, InstantOrderStatus, UserRole

from test_api import _ride

КОРЕНЬ = pathlib.Path(__file__).resolve().parents[1] / "app" / "routers"


@pytest.mark.parametrize(
    ("outcome", "code", "reason"),
    [(False, 1008, "Access ended"), (RuntimeError("test access data unavailable"), 1011, "Access check failed")],
)
def test_watch_ws_access_unsubscribes_before_close(monkeypatch, outcome, code, reason):
    import asyncio
    from contextlib import nullcontext

    from app import ws_guard

    events = []
    permissions = iter((True, outcome))

    def check_permission(_session):
        events.append("check")
        result = next(permissions, True)
        if isinstance(result, Exception):
            raise result
        return result

    class WebSocketStub:
        async def close(self, *, code, reason):
            events.append(("close", code, reason))

    monkeypatch.setattr(ws_guard, "Session", lambda _engine: nullcontext())
    monkeypatch.setattr(ws_guard, "authenticate_ws", lambda _token, _session: None)

    async def run_check():
        watcher = await ws_guard.watch_ws_access(
            WebSocketStub(), "fixture", check_permission,
            on_close=lambda: events.append("unsubscribe"), interval=0,
        )
        await asyncio.wait_for(watcher, timeout=1)

    asyncio.run(run_check())
    assert events == ["check", "check", "unsubscribe", ("close", code, reason)]


# ------------------------------ живые проверки ------------------------------
@pytest.fixture
def чужая_поездка(client, user_factory):
    """Настоящая поездка двух людей плюс посторонний, которого туда не звали."""
    водитель = user_factory("ВодительЖивогоКанала", role=UserRole.driver)
    пассажир = user_factory("ПассажирЖивогоКанала")
    посторонний = user_factory("ПостороннийУДвери")

    ride_id = _ride(client, водитель)
    bid = client.post("/bookings", headers=пассажир["auth"],
                      json={"ride_id": ride_id, "seats": 1}).json()["id"]
    client.post(f"/bookings/{bid}/confirm", headers=водитель["auth"])
    with Session(engine) as s:
        b = s.get(Booking, bid)
        b.status = BookingStatus.confirmed
        s.add(b)
        заказ = InstantOrder(passenger_id=пассажир["id"], driver_id=водитель["id"],
                             status=InstantOrderStatus.onboard,
                             price_estimate=300, price_final=300)
        s.add(заказ)
        s.commit()
        s.refresh(заказ)
        oid = заказ.id
    return {"booking": bid, "order": oid, "водитель": водитель,
            "свой": пассажир, "чужой": посторонний}


def _слышит_чужое(client, путь: str, токен: str, кто_шлёт, что_шлёт) -> bool:
    """Пустили ли постороннего в канал — проверяем по УТЕЧКЕ, а не по молчанию.

    Первая версия этого теста спрашивала «пришло ли что-нибудь» — и была бесполезной:
    канал, который пустил, но пока молчит, выглядит точно так же, как закрытый. Мутация
    «пускать кого угодно» оставалась зелёной.

    Поэтому проверяем по-настоящему: участник поездки шлёт в канал живые координаты,
    а посторонний слушает. Услышал — дыра, и мы это увидим.
    """
    try:
        with client.websocket_connect(путь) as чужой:
            чужой.send_text(json.dumps({"type": "auth", "token": токен}))
            with client.websocket_connect(путь) as свой:
                свой.send_text(json.dumps({"type": "auth", "token": кто_шлёт}))
                свой.send_text(json.dumps(что_шлёт))
                try:
                    услышал = чужой.receive_text()
                except Exception:
                    return False          # выкинули — так и надо
                return "lat" in услышал or "text" in услышал
    except Exception:
        return False                      # соединение оборвали на входе — тоже отказ


def test_посторонний_не_слышит_координаты_поездки(client, чужая_поездка):
    """Главное: чужая машина едет — посторонний не видит, где именно."""
    д = чужая_поездка
    координата = {"type": "loc", "lat": 52.591, "lng": 58.317, "ts": 1}

    услышал = _слышит_чужое(
        client, f"/ws/trip/{д['booking']}/location",
        д["чужой"]["token"], д["водитель"]["token"], координата,
    )

    assert not услышал, (
        "посторонний слушает, где сейчас едет чужая машина — это точка на карте "
        "в реальном времени, вместе с человеком внутри"
    )


def test_посторонний_не_слышит_координаты_такси(client, чужая_поездка):
    """То же самое для заказа такси — там канал отдельный."""
    д = чужая_поездка
    координата = {"type": "loc", "lat": 52.591, "lng": 58.317, "ts": 1}

    услышал = _слышит_чужое(
        client, f"/ws/instant/{д['order']}/location",
        д["чужой"]["token"], д["водитель"]["token"], координата,
    )

    assert not услышал, "посторонний слушает координаты чужого заказа такси"


def test_посторонний_не_читает_чужую_переписку(client, чужая_поездка):
    """Переписка попутчиков — это телефон, адрес и «я уже во дворе»."""
    д = чужая_поездка
    сообщение = {"type": "message", "text": "Я подъехал, стою у второго подъезда"}

    услышал = _слышит_чужое(
        client, f"/ws/instant/{д['order']}/chat",
        д["чужой"]["token"], д["водитель"]["token"], сообщение,
    )

    assert not услышал, "посторонний читает переписку попутчиков"


def test_чужой_токен_не_открывает_даже_общую_карту(client):
    """Карта общая, но не публичная: без действующего входа туда нельзя."""
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/map") as ws:
            ws.send_text(json.dumps({"type": "auth", "token": "не-токен-вовсе"}))
            ws.receive_text()


# ------------------------------ сторож по исходникам ------------------------------
def _каналы_без_замка(текст: str, имя: str = "образец.py") -> list:
    """Каналы, где не хватает проверки личности или живого стража.

    Ищем по признакам, а не по списку путей: список устареет на первом же новом канале.

    - **личность** — `authenticate_ws`: без него в канал войдёт кто угодно;
    - **живой страж** — `watch_ws_access`: без него человек, который вышел из аккаунта
      или потерял право на поездку, остаётся в канале до закрытия приложения.
    """
    куски = re.split(r'(@router\.websocket\(\s*["\']([^"\']+)["\'])', текст)
    находки = []
    for i in range(1, len(куски), 3):
        путь = куски[i + 1]
        тело = куски[i + 2] if i + 2 < len(куски) else ""
        конец = тело.find("\n@router")
        if конец != -1:
            тело = тело[:конец]
        нет = []
        if "authenticate_ws" not in тело:
            нет.append("проверки личности")
        if "watch_ws_access" not in тело:
            нет.append("живого стража")
        if нет:
            находки.append(f"{имя}: {путь} — нет {' и '.join(нет)}")
    return находки


def test_у_каждого_живого_канала_есть_замок():
    """Главное на будущее: новый канал не появится без проверки и без стража."""
    находки = []
    for файл in sorted(КОРЕНЬ.glob("*.py")):
        находки += _каналы_без_замка(файл.read_text(encoding="utf-8"), файл.name)

    assert not находки, (
        f"{len(находки)} живых каналов без замка: {находки}. Через них идут координаты "
        "машины и переписка — незапертый канал слушают молча, и никто об этом не узнает"
    )


def test_сторож_видит_обе_ошибки_и_не_выдумывает_третью():
    """Проверка самого сторожа: слепой и придирчивый ломаются одинаково тихо."""
    голый = '''
@router.websocket("/ws/new/{thing_id}")
async def new_feed(websocket, thing_id: int):
    await websocket.accept()
    manager.register(thing_id, websocket)
'''
    без_стража = '''
@router.websocket("/ws/new/{thing_id}")
async def new_feed(websocket, thing_id: int):
    await websocket.accept()
    user_id = authenticate_ws(token, s).id
    manager.register(thing_id, websocket)
'''
    без_личности = '''
@router.websocket("/ws/new/{thing_id}")
async def new_feed(websocket, thing_id: int):
    await websocket.accept()
    страж = await watch_ws_access(websocket, token, lambda s2: True)
    manager.register(thing_id, websocket)
'''
    правильный = '''
@router.websocket("/ws/new/{thing_id}")
async def new_feed(websocket, thing_id: int):
    await websocket.accept()
    user_id = authenticate_ws(token, s).id
    страж = await watch_ws_access(websocket, token, lambda s2: True)
    manager.register(thing_id, websocket)
'''
    обычная_ручка = '''
@router.get("/rides/near")
def rides_near(user=Depends(current_user)):
    return []
'''

    assert len(_каналы_без_замка(голый)) == 1, "сторож не видит канал вообще без защиты"
    assert "живого стража" in _каналы_без_замка(без_стража)[0], (
        "сторож не заметил канал без живого стража — человек останется слушать после выхода"
    )
    assert "проверки личности" in _каналы_без_замка(без_личности)[0], (
        "сторож не заметил канал без проверки личности — туда войдёт кто угодно"
    )
    assert not _каналы_без_замка(правильный), "сторож ругается на правильный канал"
    assert not _каналы_без_замка(обычная_ручка), "сторож цепляется к обычной ручке"
