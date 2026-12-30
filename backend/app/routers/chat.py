"""Чат по броне: REST (история/отправка), WebSocket (реальное время),
инбокс диалогов, лента уведомлений. Плюс зеркальные чаты такси-заказа и посылки."""
import asyncio
import json
import hashlib
from datetime import datetime, timedelta
from typing import List, Literal, Optional

from anyio import CapacityLimiter, from_thread, to_thread
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError
from jose import JWTError
from sqlmodel import Session, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from ..antifraud import moderate_text
from ..chat_receipts import (
    ReceiptBatch, ReceiptItem, apply_receipt_batch, lock_receipt_pair, receipt_conditions,
    receipt_items, unread_counts, visible_to_user,
)
from ..config import settings
from ..db import engine, get_session
from ..errors import herr
from ..flood import TOO_FAST_MESSAGES
from ..models import (
    Booking, BookingStatus, ChatMessageRequest, InstantOrder, InstantOrderStatus, Message, ParcelDelivery, Ride,
    User, UserRole,
)
from ..security import authenticate_ws, current_user
from ..ws_guard import watch_ws_access
from ..services import (
    blocked_user_ids, booking_and_ride_for_user, is_blocked, lock_booking_and_ride_for_user, manager, notify_chat_message,
    public_media_url, push_notification, send_push, user_bookings,
)
from ..timeutil import utcnow
from ..visibility import completed_booking_contacts_deadline

router = APIRouter(tags=["chat"])
# REST fan-out can already occupy the shared worker pool. Use a bounded pool share
# for final receipt delivery so it can still check access and release its SQL locks.
_receipt_delivery_limit = CapacityLimiter(8)


class HiddenMessageReceipt(BaseModel):
    """Delivery acknowledgement only; never return hidden message content to its owner."""
    id: int
    sender_id: int
    request_id: str
    hidden_for_me: Literal[True] = True


def _hidden_receipt(msg: Message, user_id: int, key: Optional[str]):
    if key is not None and user_id in _hidden_ids(msg):
        return HiddenMessageReceipt(id=msg.id, sender_id=msg.sender_id, request_id=key)
    return None

# ---- Чат такси-заказа (B7b-1) ----
# Внутренний целочисленный канал Redis/WS: отдельный namespace, затем два поля по 64 бита
# для положительных ID заказа и назначенного водителя. Ключ не передаётся клиенту.
INSTANT_CHAT_KEY_BASE = 1 << 128
# Писать можно ТОЛЬКО в активном заказе (после accept и до done/отмены).
ORDER_CHAT_WRITABLE = (InstantOrderStatus.accepted, InstantOrderStatus.arriving, InstantOrderStatus.onboard)
# Читать историю можно и после завершения/отмены (read-only) — для споров/чека/забытых вещей.
ORDER_CHAT_READABLE = ORDER_CHAT_WRITABLE + (InstantOrderStatus.done, InstantOrderStatus.cancelled)


# ---- Чат посылки: отправитель ↔ назначенный курьер ----
# Зачем: половина вопросов доставки — одна фраза («оставь у соседей», «я на работе до шести»,
# «звони, домофон не работает»). До этого по посылке можно было только ПОЗВОНИТЬ: тяжело для
# одной фразы и не оставляет следа, если потом спор. Чат — зеркало такси-чата, ничего своего.
# Namespace ключей ConnectionManager (см. карту выше + location.py): booking-чат — booking_id (>0),
# трек брони — отрицательные, INSTANT_LOC_BASE = 1e9, чат заказа использует отдельный namespace, /ws/map = 2e9,
# трек посылки = 3e9. Чат посылки кладём на 4e9 — не пересекается ни с чем.
PARCEL_CHAT_KEY_BASE = 4_000_000_000
# Писать можно, пока посылка В РАБОТЕ: курьер её взял и ещё не закрыл (в т.ч. везёт обратно —
# именно тогда договориться нужнее всего).
PARCEL_CHAT_WRITABLE = ("accepted", "in_transit", "returning")
# Читать историю можно и после закрытия (delivered/returned/canceled) — по ней разбирают спор.
PARCEL_CHAT_READABLE = PARCEL_CHAT_WRITABLE + ("delivered", "returned", "canceled")


# ---- Анти-флуд в чате ----
# Каждое сообщение = пуш собеседнику. До этого потолка не было ни на одном из шести путей
# отправки (три REST + три сокета), и один человек отправлял 300 сообщений подряд — то есть
# 300 пушей среди ночи (аудит 2026-08-06). Это травля кнопкой «отправить», а не словами:
# модерация текста тут бессильна, каждое сообщение по отдельности безобидно.
# Потолок на минуту, а не на сутки: переписываться можно сколько угодно, нельзя — очередью.
def _chat_burst_reached(session: Session, sender_id: int, *scope) -> bool:
    """Достигнут ли потолок темпа. Не бросает: в сокете исключение рвёт соединение,
    а правильное поведение там — не отправить это сообщение, но чат не ронять."""
    edge = utcnow() - timedelta(minutes=1)
    per_min = settings.flood_chat_per_min
    rows = session.exec(
        select(Message.id).where(
            Message.sender_id == sender_id, *scope, Message.created_at >= edge,
        ).limit(per_min + 1)
    ).all()
    return len(list(rows)) >= per_min


def _guard_chat_burst(session: Session, sender_id: int, *scope) -> None:
    """То же для REST: явный 429 с человеческим текстом на двух языках."""
    if _chat_burst_reached(session, sender_id, *scope):
        raise herr(429, TOO_FAST_MESSAGES[0], TOO_FAST_MESSAGES[1])


async def _reject(websocket: WebSocket, payload: dict, *, reason: str = "too_fast",
                  status_code: int = 429) -> None:
    """Сказать в сокет «сообщение не принято» вместо того, чтобы молча его выбросить.

    `temp_id` — номер, который приложение приложило к своему «оптимистичному» сообщению
    (оно уже нарисовано на экране до ответа сервера). Возвращаем его обратно, чтобы экран
    нашёл нужное сообщение и честно пометил недоставленным. Старые версии приложения поле
    не шлют и кадр игнорируют — им хуже не станет.

    Отправку заворачиваем в try: сокет мог закрыться прямо сейчас, и падать из-за
    невозможности доставить отказ — глупо."""
    try:
        temp_id = payload.get("temp_id")
        frame = {
            "type": "rejected",
            "reason": reason,
            "status_code": status_code,
            "temp_id": temp_id if type(temp_id) is int else 0,
        }
        key = payload.get("request_id")
        if isinstance(key, str) and 1 <= len(key) <= 128:
            frame["request_id"] = key
        await websocket.send_json(frame)
    except Exception:
        pass



# ---- Окно переписки по попутке ----
# Такси-чат и чат доставки закрываются на запись после завершения. Чат попутки не закрывался
# НИКОГДА: спустя месяц после разовой поездки водитель по-прежнему мог писать пассажирке,
# и единственным выходом оставалась блокировка (аудит 2026-08-06). Блокировка — тяжёлый шаг,
# он означает «никогда больше», хотя человеку нужно всего лишь «поездка закончилась».
#
# Считаем от ВРЕМЕНИ ВЫЕЗДА, а не от отметки «завершено»: отметку ставит человек и может
# не поставить вовсе, а время выезда у поездки есть всегда. Читать историю можно и после —
# по ней разбирают споры.
def _booking_chat_closed(booking: Booking, ride: Ride) -> bool:
    status = booking.status.value if hasattr(booking.status, "value") else booking.status
    if status == "done":
        deadline = completed_booking_contacts_deadline(booking, ride)
        return deadline is None or utcnow() > deadline
    if status != "cancelled":
        return False        # поездка ещё живая — пишем свободно
    # «Забыл вещь» открывает переписку заново, как в такси. Без этого выхода закрытый чат
    # означал бы, что телефон с заднего сиденья не вернуть: номер второй стороны после
    # поездки не виден (аудит 2026-08-06 — дыру создало само закрытие чата).
    until = getattr(booking, "lost_item_until", None)
    if until is not None and utcnow() <= until:
        return False
    if ride.depart_at is None:
        return False
    return utcnow() > ride.depart_at + timedelta(hours=settings.chat_after_trip_hours)


def _guard_booking_chat_open(booking: Booking, ride: Ride) -> None:
    if _booking_chat_closed(booking, ride):
        raise herr(409, "Поездка закончилась — переписка только для чтения",
                   "Сәфәр тамамланды — яҙышыу тик уҡыу өсөн")


def _order_chat_key(order_id: int, driver_id: int) -> int:
    return INSTANT_CHAT_KEY_BASE | (order_id << 64) | driver_id


def _same_taxi_chat_pair(order: InstantOrder | None, passenger_id: int, driver_id: int) -> bool:
    return order is not None and (order.passenger_id, order.driver_id) == (passenger_id, driver_id)


def _окно_моё(session: Session, я: int, второй, *, участник: bool = True) -> bool:
    """Открытое окно чата остаётся моим, пока я участник и меня не закрыли (волна 159).

    Сторож окна (волна 141) проверял только «ключ входа ещё жив». Этого мало: права на конкретную
    переписку кончаются раньше, чем сессия.

    Проба: курьер взял посылку, открыл окно, потом снялся («заболел»). Посылку взял другой курьер,
    отправитель пишет уже ЕМУ: «ключ под ковриком, свекровь глухая — стучите громко». Сообщение
    прилетает и в окно первого курьера — оно осталось открытым. REST-историю ему закрыли, живой
    канал никто не закрыл.

    Блокировка тоже действует: на запись `is_blocked` стоит, а тот, кто молча слушает, продолжал
    получать всё, что пишет человек, который от него закрылся.
    """
    if not участник or второй is None or второй == я:
        return False
    return not is_blocked(session, я, второй)


def _parcel_chat_key(parcel_id: int) -> int:
    return PARCEL_CHAT_KEY_BASE + parcel_id


def _parcel_for_chat(session: Session, parcel_id: int, user_id: int, write: bool) -> ParcelDelivery:
    """Доступ к чату посылки: ТОЛЬКО участники (отправитель + НАЗНАЧЕННЫЙ курьер; пока курьера
    нет — чата нет). Окно статусов: писать — accepted/in_transit/returning, читать — плюс
    delivered/returned/canceled (read-only). 403 чужому, 409 вне окна. Зеркало _order_for_chat."""
    parcel = session.get(ParcelDelivery, parcel_id)
    if not parcel:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    is_sender = user_id == parcel.sender_id
    is_courier = parcel.courier_id is not None and user_id == parcel.courier_id
    if not (is_sender or is_courier):
        raise herr(403, "Нет доступа к переписке по этой доставке",
                   "Был доставка буйынса яҙышыуға рөхсәт юҡ")
    allowed = PARCEL_CHAT_WRITABLE if write else PARCEL_CHAT_READABLE
    if parcel.status not in allowed:
        # До accept курьера ещё нет — писать некому; после закрытия запись закрыта (история цела).
        if write and parcel.status in PARCEL_CHAT_READABLE:
            raise herr(409, "Доставка завершена — переписка только для чтения",
                       "Доставка тамамланған — яҙышыу тик уҡыу өсөн")
        raise herr(409, "Переписка откроется, когда курьер примет доставку",
                   "Курьер доставканы алғас, яҙышыу асыла")
    return parcel


def _taxi_chat_writable(order: InstantOrder | None) -> bool:
    if order is None or order.driver_id is None:
        return False
    if order.status in ORDER_CHAT_WRITABLE:
        return True
    until = getattr(order, "lost_item_until", None)
    return until is not None and until > utcnow()


def _order_for_chat(session: Session, order_id: int, user_id: int, write: bool, *,
                    lock: bool = False) -> InstantOrder:
    """Доступ к чату заказа: ТОЛЬКО участники (пассажир + НАЗНАЧЕННЫЙ водитель — кандидат
    с оффером участником ещё не является). Окно статусов: писать — accepted..onboard,
    читать — плюс done/cancelled (read-only). 403 чужому, 409 вне окна."""
    order = session.get(InstantOrder, order_id, with_for_update=lock, populate_existing=lock)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    is_passenger = user_id == order.passenger_id
    is_driver = order.driver_id is not None and user_id == order.driver_id
    if not (is_passenger or is_driver):
        raise herr(403, "Нет доступа к чату этого заказа", "Был заказ яҙышыуына рөхсәт юҡ")
    if write and order.driver_id is None:
        raise herr(409, "Чат доступен после принятия заказа",
                   "Заказ ҡабул ителгәс яҙышыу асыла")
    allowed = ORDER_CHAT_WRITABLE if write else ORDER_CHAT_READABLE
    # Забытые вещи: участник завершённого заказа нажал «забыл вещь» → чат снова открыт на запись
    # до lost_item_until (48ч). Иначе связаться было НЕЧЕМ: телефон виден только пока заказ
    # активен, а чат после done — только на чтение. Телефон в машине = потерян навсегда.
    if write and _taxi_chat_writable(order):
        return order
    if order.status not in allowed:
        # До accept — чата ещё нет; после done/отмены запись закрыта (история читается).
        if write and order.status in ORDER_CHAT_READABLE:
            raise herr(409, "Поездка завершена — чат только для чтения",
                       "Сәфәр тамамланды — яҙышыу тик уҡыу өсөн")
        raise herr(409, "Чат доступен после принятия заказа",
                   "Заказ ҡабул ителгәс яҙышыу асыла")
    return order


class MessageIn(BaseModel):
    text: str = Field("", max_length=4000)
    voice_url: Optional[str] = Field(None, max_length=500)
    transcript: Optional[str] = Field(None, max_length=4000)


def _flag_for(body: "MessageIn", *, check_contact: bool) -> str:
    """Метка модерации по ВСЕМУ, что увидит собеседник: текст + расшифровка голосового.

    Расшифровку присылает клиент (распознавание идёт на телефоне), собеседнику её показывают
    наравне с текстом — а проверялся только `text` (аудит 2026-08-08). В Такси и Курьере это
    сводило проверку на нет: номер телефона достаточно было положить в `transcript`, и он
    приезжал без метки — то есть ровно тот увод сделки мимо комиссии, от которого проверка
    и стоит. Тот же класс, что забытое имя пользователя (аудит 2026-08-07).
    """
    joined = "\n".join(p for p in ((body.text or "").strip(), (body.transcript or "").strip()) if p)
    return moderate_text(joined, check_contact=check_contact)


@router.websocket("/ws/bookings/{booking_id}")
async def websocket_endpoint(websocket: WebSocket, booking_id: int):
    """WebSocket чат брони. Токен — ТОЛЬКО первым сообщением {"type":"auth","token":...}.
    Через query-string не принимаем: query-string утекает в логи nginx/прокси, а токен =
    доступ к чату. Доступ — ТОЛЬКО участнику брони (пассажир или водитель)."""
    await websocket.accept()
    token = None
    try:
        first = json.loads(await websocket.receive_text())
        if first.get("type") == "auth":
            token = first.get("token")
    except WebSocketDisconnect:
        return
    except Exception:
        token = None
    # Аутентификация: декод JWT + проверка существования юзера и ревокации (logout).
    # authenticate_ws (в отличие от простого декода) honors `tokens_valid_from`, иначе
    # отозванный logout'ом токен открывал бы чат до истечения JWT.
    # Авторизация на ресурс (закрывает IDOR): юзер — участник ИМЕННО этой брони.
    # passenger_id/driver_id фиксируем как int → используем после закрытия сессии.
    with Session(engine) as s:
        try:
            user_id = authenticate_ws(token or "", s).id
        except Exception:
            await websocket.close(code=1008, reason="Invalid token")
            return
        booking = s.get(Booking, booking_id)
        ride = s.get(Ride, booking.ride_id) if booking else None
        if not booking or not ride or (booking.passenger_id != user_id and ride.driver_id != user_id):
            await websocket.close(code=1008, reason="Forbidden")
            return
        passenger_id, driver_id = booking.passenger_id, ride.driver_id

    other_id = driver_id if user_id == passenger_id else passenger_id
    async def send_receipts(items: list[dict]) -> None:
        await to_thread.run_sync(_send_locked_receipt_frame, websocket, token, booking_id, items,
                                 limiter=_receipt_delivery_limit)

    manager.register(booking_id, websocket, send_receipts=send_receipts)
    # Сторож открытого канала (волна 141): раньше токен перепроверялся раз в 15 ОТПРАВЛЕННЫХ
    # сообщений — то есть у молчащего слушателя не перепроверялся никогда. Вышел из аккаунта,
    # а чужая переписка продолжала приходить в уже открытое окно.
    страж = await watch_ws_access(
        websocket, token,
        lambda s2: (lambda b, r: _окно_моё(
            s2, user_id, other_id,
            участник=bool(b and r) and user_id in (b.passenger_id, r.driver_id),
        ))(s2.get(Booking, booking_id),
           s2.get(Ride, s2.get(Booking, booking_id).ride_id) if s2.get(Booking, booking_id) else None),
        on_close=lambda: manager.disconnect(booking_id, websocket))
    pending_receipts: ReceiptBatch | None = None
    next_receipt_write = 0.0
    loop = asyncio.get_running_loop()

    async def flush_receipts(reply: bool = True, next_batch: ReceiptBatch | None = None) -> None:
        nonlocal pending_receipts, next_receipt_write
        if pending_receipts is None:
            return
        await asyncio.sleep(max(0.0, next_receipt_write - loop.time()))
        batch, pending_receipts = pending_receipts, next_batch
        next_receipt_write = loop.time() + 1.0
        result = await run_in_threadpool(_apply_socket_receipts, token, booking_id, batch)
        if result is None:
            return
        page, changed = result
        if changed:
            await manager.broadcast(booking_id, {"type": "receipt", "items": changed})
        if reply:
            await websocket.send_json({"type": "receipt_ack", **page.model_dump(mode="json")})

    try:
        while True:
            if pending_receipts is not None and loop.time() >= next_receipt_write:
                await flush_receipts()
            if pending_receipts is None:
                data = await websocket.receive_text()
            else:
                try:
                    async with asyncio.timeout(max(0.0, next_receipt_write - loop.time())):
                        data = await websocket.receive_text()
                except TimeoutError:
                    continue
            try:
                payload = json.loads(data)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            if payload.get("type") == "receipt" and settings.chat_receipts_since is not None:
                try:
                    incoming = ReceiptBatch.model_validate({k: v for k, v in payload.items() if k != "type"})
                except ValidationError:
                    await _reject(websocket, payload, reason="invalid_request", status_code=422)
                    continue
                if pending_receipts is None:
                    pending_receipts = incoming
                else:
                    combined = pending_receipts.joined(incoming)
                    if combined is None:
                        await flush_receipts(next_batch=incoming)
                    else:
                        pending_receipts = combined
                continue
            if payload.get("type") != "message":
                continue
            with Session(engine) as session:
                # A retry is a read of an existing private message: current access still matters.
                try:
                    sender = authenticate_ws(token or "", session)
                    booking, ride = booking_and_ride_for_user(session, booking_id, sender)
                    current_other = ride.driver_id if sender.id == booking.passenger_id else booking.passenger_id
                    if is_blocked(session, sender.id, current_other):
                        raise herr(403, "Переписка недоступна", "Яҙышыу мөмкин түгел")
                except (HTTPException, JWTError):
                    await websocket.close(code=1008, reason="Access ended")
                    break
                request_id = payload.get("request_id")
                if "request_id" in payload and (not isinstance(request_id, str) or not 1 <= len(request_id) <= 128):
                    await _reject(websocket, payload, reason="invalid_request", status_code=422)
                    continue
                try:
                    body = MessageIn(text=payload.get("text", ""))
                except ValidationError:
                    await _reject(websocket, payload, reason="invalid_request", status_code=422)
                    continue
                try:
                    msg, created = _persist_booking_message(session, booking, ride, sender, body, request_id)
                except HTTPException as error:
                    reason = {400: "empty_message", 422: "invalid_request", 429: "too_fast"}.get(error.status_code,
                              "chat_closed" if _booking_chat_closed(booking, ride) else "request_conflict")
                    await _reject(websocket, payload, reason=reason, status_code=error.status_code)
                    continue
                if not created:
                    # Lost acknowledgement: confirm only to the retrying sender, without republish/push.
                    hidden = _hidden_receipt(msg, sender.id, request_id)
                    await websocket.send_json({"type": "hidden_ack", **hidden.model_dump()} if hidden
                                              else _booking_message_frame(msg, request_id))
                    continue
                frame = _booking_message_frame(msg, request_id)
                await manager.broadcast(booking_id, frame)
                await run_in_threadpool(
                    send_push, session, current_other,
                    sender.name or "Новое сообщение",
                    (msg.text or "Сообщение")[:120],
                    _booking_chat_push_data(booking_id, msg),
                )
    except WebSocketDisconnect:
        manager.disconnect(booking_id, websocket)
        await flush_receipts(reply=False)
    finally:
        страж.cancel()          # сторож живёт ровно столько, сколько канал
        manager.disconnect(booking_id, websocket)   # снятие регистрации при ЛЮБОМ выходе — нет утечки сокета


# ============================ Чат такси-заказа (B7b-1) ============================
def _write_instant_chat_message(order_id: int, user_id: int, passenger_id: int,
                                driver_id: int, other_id: int, text: str) -> tuple[dict, str] | None:
    """Синхронная транзакция записи. Вызывается из пула потоков, не из цикла WS."""
    with Session(engine) as session:
        current = _order_for_chat(session, order_id, user_id, write=True, lock=True)
        if not _same_taxi_chat_pair(current, passenger_id, driver_id):
            raise HTTPException(status_code=409, detail="Assignment changed")
        if is_blocked(session, user_id, other_id):
            return None
        _guard_chat_burst(session, user_id, Message.order_id == order_id)
        sender = session.get(User, user_id)
        sender_name = (sender.name if sender else None) or "Новое сообщение"
        msg = Message(order_id=order_id, sender_id=user_id, text=text,
                      flag=moderate_text(text, check_contact=True),
                      from_admin=bool(sender and sender.role == UserRole.admin))
        session.add(msg)
        session.commit()
        session.refresh(msg)
        return {
            "type": "message",
            "id": msg.id,
            "sender_id": msg.sender_id,
            "text": msg.text,
            "flag": msg.flag,
            "from_admin": msg.from_admin,
            "timestamp": msg.created_at.isoformat(),
        }, sender_name


def _push_instant_chat_message(order_id: int, recipient_id: int, sender_name: str, text: str) -> None:
    with Session(engine) as session:
        send_push(session, recipient_id, sender_name, (text or "Сообщение")[:120],
                  {"type": "order_chat", "id": order_id})


@router.websocket("/ws/instant/{order_id}/chat")
async def instant_chat_ws(websocket: WebSocket, order_id: int):
    """WebSocket чата такси-заказа — зеркало booking-чата. Токен ТОЛЬКО первым сообщением
    {"type":"auth","token":...} (query-string утекает в логи прокси). Доступ: участники
    заказа, писать можно в активном заказе и в действующем окне «Забыл вещь»."""
    await websocket.accept()
    token = None
    try:
        first = json.loads(await websocket.receive_text())
        if first.get("type") == "auth":
            token = first.get("token")
    except WebSocketDisconnect:
        return
    except Exception:
        token = None
    with Session(engine) as s:
        try:
            user_id = authenticate_ws(token or "", s).id
        except Exception:
            await websocket.close(code=1008, reason="Invalid token")
            return
        try:
            order = _order_for_chat(s, order_id, user_id, write=True)
        except HTTPException:
            await websocket.close(code=1008, reason="Forbidden")
            return
        passenger_id, driver_id = order.passenger_id, order.driver_id

    other_id = driver_id if user_id == passenger_id else passenger_id
    key = _order_chat_key(order_id, driver_id)
    manager.register(key, websocket)
    # Сторож открытого канала (волна 141): раньше токен перепроверялся раз в 15 ОТПРАВЛЕННЫХ
    # сообщений — то есть у молчащего слушателя не перепроверялся никогда. Вышел из аккаунта,
    # а чужая переписка продолжала приходить в уже открытое окно.
    страж = await watch_ws_access(
        websocket, token,
        lambda s2: (lambda o: _окно_моё(
            s2, user_id, other_id,
            участник=_same_taxi_chat_pair(o, passenger_id, driver_id) and _taxi_chat_writable(o),
        ))(s2.get(InstantOrder, order_id)),
        on_close=lambda: manager.disconnect(key, websocket))
    msgs = 0
    try:
        while True:
            data = await websocket.receive_text()
            try:
                payload = json.loads(data)
            except (json.JSONDecodeError, ValueError):
                continue   # битый кадр — игнор, соединение не роняем (как в booking-чате)
            if payload.get("type") == "message":
                msgs += 1
                if msgs % 15 == 0:   # ревокация читается и в открытом сокете (как в booking-чате)
                    with Session(engine) as s2:
                        try:
                            authenticate_ws(token or "", s2)
                        except Exception:
                            await websocket.close(code=1008, reason="Token revoked")
                            break
                try:
                    saved = await run_in_threadpool(
                        _write_instant_chat_message, order_id, user_id, passenger_id,
                        driver_id, other_id, (payload.get("text") or "")[:4000],
                    )
                except HTTPException as error:
                    if error.status_code == 429:
                        await _reject(websocket, payload)
                        continue
                    await websocket.close(code=1008, reason="Access ended")
                    break
                if saved is None:
                    continue
                frame, sender_name = saved
                await manager.broadcast(key, frame)
                # Пуш после закрытия транзакции, в своём потоке и своей сессии.
                await run_in_threadpool(
                    _push_instant_chat_message, order_id, other_id, sender_name, frame["text"],
                )
    except WebSocketDisconnect:
        pass
    finally:
        страж.cancel()          # сторож живёт ровно столько, сколько канал
        manager.disconnect(key, websocket)


@router.post("/instant/orders/{order_id}/messages", response_model=Message)
def send_order_message(order_id: int, body: MessageIn, user: User = Depends(current_user),
                       session: Session = Depends(get_session)):
    """REST-отправка в чат заказа (фолбэк, когда WS лежит). Голос/медиа — только наш URL."""
    order = _order_for_chat(session, order_id, user.id, write=True, lock=True)
    key = _order_chat_key(order_id, order.driver_id)
    other_id = order.driver_id if user.id == order.passenger_id else order.passenger_id
    if is_blocked(session, user.id, other_id):
        raise herr(403, "Переписка недоступна", "Яҙышыу мөмкин түгел")
    _guard_chat_burst(session, user.id, Message.order_id == order_id)
    # Пустое сообщение (или одни пробелы) не отправляем: собеседник получал пуш «Новое
    # сообщение» и открывал пустой пузырь (аудит 2026-08-08, волна 108). Правка сообщения
    # такую проверку делала с самого начала — при отправке её просто не было.
    if not (body.text or "").strip() and not body.voice_url and not getattr(body, "photo_url", ""):
        raise herr(400, "Сообщение пустое — напиши текст или запиши голосовое",
                   "Хәбәр буш — яҙып ебәр йәки тауыш яҙмаһы яҙ")
    if body.voice_url and not body.voice_url.startswith(public_media_url("")):
        raise herr(422, "Недопустимая ссылка на медиа", "Ярамаған медиа һылтанмаһы")
    # B8-6: анти-фишинг (плашка получателю); B8-9: бейдж «Юлдаш ✓» у админа.
    msg = Message(order_id=order_id, sender_id=user.id, flag=_flag_for(body, check_contact=True),
                  from_admin=(user.role == UserRole.admin), **body.model_dump())
    session.add(msg)
    session.commit()
    session.refresh(msg)
    # Живая доставка открытым чатам (WS) — поля совместимы с клиентским ChatSocket.
    notify_chat_message(key, {
        "type": "message",
        "id": msg.id,
        "sender_id": msg.sender_id,
        "text": msg.text or "",
        "voice_url": msg.voice_url or "",
        "transcript": msg.transcript or "",
        "flag": msg.flag,
        "from_admin": msg.from_admin,
        "timestamp": msg.created_at.isoformat(),
    })
    # Свой тип, а не общий "chat": id тут — заказ такси, а у попутки под тем же словом лежал
    # id брони. Пока тапом никуда не переходили, разницы не было; с deep-link (аудит 2026-08-06)
    # приложение открыло бы бронь с номером заказа — то есть чужую поездку или пустоту.
    send_push(session, other_id, user.name or "Новое сообщение", (msg.text or "Голосовое сообщение")[:120],
              {"type": "order_chat", "id": order_id})   # канал «Сообщения» + deep-link
    return msg


@router.get("/instant/orders/{order_id}/messages", response_model=List[Message])
def list_order_messages(order_id: int, limit: int = 500, user: User = Depends(current_user),
                        session: Session = Depends(get_session)):
    """История чата заказа. После done/отмены — read-only (читать можно, писать нет).
    Отдаём последние `limit` сообщений в хронологическом порядке (защита от гигантской истории)."""
    _order_for_chat(session, order_id, user.id, write=False)
    limit = max(1, min(limit, 1000))
    rows = session.exec(
        select(Message).where(Message.order_id == order_id).order_by(Message.id.desc()).limit(limit)
    ).all()
    rows = list(reversed(rows))
    return [m for m in rows if user.id not in _hidden_ids(m)]


# ============================ Чат посылки (отправитель ↔ курьер) ============================
@router.websocket("/ws/parcel/{parcel_id}/chat")
async def parcel_chat_ws(websocket: WebSocket, parcel_id: int):
    """WebSocket чата посылки — зеркало чата такси-заказа. Токен ТОЛЬКО первым сообщением
    {"type":"auth","token":...} (query-string утекает в логи прокси). Доступ: отправитель и
    назначенный курьер, писать можно, пока посылка в работе (accepted/in_transit/returning)."""
    await websocket.accept()
    token = None
    try:
        first = json.loads(await websocket.receive_text())
        if first.get("type") == "auth":
            token = first.get("token")
    except WebSocketDisconnect:
        return
    except Exception:
        token = None
    with Session(engine) as s:
        try:
            user_id = authenticate_ws(token or "", s).id
        except Exception:
            await websocket.close(code=1008, reason="Invalid token")
            return
        try:
            parcel = _parcel_for_chat(s, parcel_id, user_id, write=True)
        except HTTPException:
            await websocket.close(code=1008, reason="Forbidden")
            return
        sender_id, courier_id = parcel.sender_id, parcel.courier_id

    other_id = courier_id if user_id == sender_id else sender_id
    key = _parcel_chat_key(parcel_id)
    manager.register(key, websocket)
    # Сторож открытого канала (волна 141): раньше токен перепроверялся раз в 15 ОТПРАВЛЕННЫХ
    # сообщений — то есть у молчащего слушателя не перепроверялся никогда. Вышел из аккаунта,
    # а чужая переписка продолжала приходить в уже открытое окно.
    страж = await watch_ws_access(
        websocket, token,
        lambda s2: (lambda pl: _окно_моё(
            s2, user_id, (pl.courier_id if pl and user_id == pl.sender_id else
                          (pl.sender_id if pl else None)),
            # Курьера могли снять и заменить: тогда это уже не моя доставка.
            участник=bool(pl) and user_id in (pl.sender_id, pl.courier_id),
        ))(s2.get(ParcelDelivery, parcel_id)),
        on_close=lambda: manager.disconnect(key, websocket))
    msgs = 0
    try:
        while True:
            data = await websocket.receive_text()
            try:
                payload = json.loads(data)
            except (json.JSONDecodeError, ValueError):
                continue   # битый кадр — игнор, соединение не роняем (как в чате заказа)
            if payload.get("type") == "message":
                msgs += 1
                if msgs % 15 == 0:   # ревокация читается и в открытом сокете (как в чате заказа)
                    with Session(engine) as s2:
                        try:
                            authenticate_ws(token or "", s2)
                        except Exception:
                            await websocket.close(code=1008, reason="Token revoked")
                            break
                with Session(engine) as session:
                    if is_blocked(session, user_id, other_id):
                        continue
                    # Доставка могла закрыться, пока сокет висел: перепроверяем окно записи —
                    # после вручения/возврата/отмены новые сообщения не принимаем (read-only).
                    p2 = session.get(ParcelDelivery, parcel_id)
                    if not p2 or p2.status not in PARCEL_CHAT_WRITABLE or p2.courier_id != courier_id:
                        break
                    # Анти-флуд (см. пояснение в booking-чате): сокет не должен обходить REST-потолок.
                    if _chat_burst_reached(session, user_id, Message.parcel_id == parcel_id):
                        await _reject(websocket, payload)
                        continue
                    sender = session.get(User, user_id)
                    text = (payload.get("text") or "")[:4000]
                    # B8-6: анти-фишинг (плашка получателю); B8-9: бейдж «Юлдаш ✓» у админа.
                    msg = Message(parcel_id=parcel_id, sender_id=user_id, text=text,
                                  flag=moderate_text(text, check_contact=True),
                                  from_admin=bool(sender and sender.role == UserRole.admin))
                    session.add(msg)
                    session.commit()
                    session.refresh(msg)
                    await manager.broadcast(key, {
                        "type": "message",
                        "id": msg.id,
                        "sender_id": msg.sender_id,
                        "text": msg.text,
                        "flag": msg.flag,
                        "from_admin": msg.from_admin,
                        "timestamp": msg.created_at.isoformat(),
                    })
                    # Пуш второй стороне (может быть офлайн) — как в чате заказа; send_push
                    # блокирующий → через threadpool, чтобы не морозить event-loop.
                    await run_in_threadpool(
                        send_push, session, other_id,
                        (sender.name if sender else None) or "Новое сообщение",
                        (msg.text or "Сообщение")[:120],
                        # parcel_chat (не parcel_status): клиент кладёт пуш в канал «Сообщения»,
                        # а не в «Поездки», и открывает переписку по этой доставке.
                        {"type": "parcel_chat", "id": parcel_id},
                    )
    except WebSocketDisconnect:
        pass
    finally:
        страж.cancel()          # сторож живёт ровно столько, сколько канал
        manager.disconnect(key, websocket)


@router.post("/parcels/{parcel_id}/messages", response_model=Message)
def send_parcel_message(parcel_id: int, body: MessageIn, user: User = Depends(current_user),
                        session: Session = Depends(get_session)):
    """REST-отправка в чат посылки (фолбэк, когда WS лежит). Голос/медиа — только наш URL."""
    parcel = _parcel_for_chat(session, parcel_id, user.id, write=True)
    other_id = parcel.courier_id if user.id == parcel.sender_id else parcel.sender_id
    if is_blocked(session, user.id, other_id):
        raise herr(403, "Переписка недоступна", "Яҙышыу мөмкин түгел")
    _guard_chat_burst(session, user.id, Message.parcel_id == parcel_id)
    # Пустое сообщение (или одни пробелы) не отправляем: собеседник получал пуш «Новое
    # сообщение» и открывал пустой пузырь (аудит 2026-08-08, волна 108). Правка сообщения
    # такую проверку делала с самого начала — при отправке её просто не было.
    if not (body.text or "").strip() and not body.voice_url and not getattr(body, "photo_url", ""):
        raise herr(400, "Сообщение пустое — напиши текст или запиши голосовое",
                   "Хәбәр буш — яҙып ебәр йәки тауыш яҙмаһы яҙ")
    if body.voice_url and not body.voice_url.startswith(public_media_url("")):
        raise herr(422, "Недопустимая ссылка на медиа", "Ярамаған медиа һылтанмаһы")
    # B8-6: анти-фишинг (плашка получателю); B8-9: бейдж «Юлдаш ✓» у админа.
    msg = Message(parcel_id=parcel_id, sender_id=user.id, flag=_flag_for(body, check_contact=True),
                  from_admin=(user.role == UserRole.admin), **body.model_dump())
    session.add(msg)
    session.commit()
    session.refresh(msg)
    # Живая доставка открытым чатам (WS) — поля совместимы с клиентским ChatSocket.
    notify_chat_message(_parcel_chat_key(parcel_id), {
        "type": "message",
        "id": msg.id,
        "sender_id": msg.sender_id,
        "text": msg.text or "",
        "voice_url": msg.voice_url or "",
        "transcript": msg.transcript or "",
        "flag": msg.flag,
        "from_admin": msg.from_admin,
        "timestamp": msg.created_at.isoformat(),
    })
    send_push(session, other_id, user.name or "Новое сообщение",
              (msg.text or "Голосовое сообщение")[:120],
              {"type": "parcel_chat", "id": parcel_id})   # канал «Сообщения» + deep-link
    return msg


@router.get("/parcels/{parcel_id}/messages", response_model=List[Message])
def list_parcel_messages(parcel_id: int, limit: int = 500, user: User = Depends(current_user),
                         session: Session = Depends(get_session)):
    """История чата посылки. После вручения/возврата/отмены — read-only (читать можно, писать нет).
    Отдаём последние `limit` сообщений в хронологическом порядке (защита от гигантской истории).

    Курьер видит переписку СВОЕЙ смены — с момента, как принял доставку. Доступ давался по
    текущему courier_id, а сообщения выбирались по всей заявке: курьер, взявший её после
    снятия предыдущего, одним запросом читал всё, что отправитель писал прошлому — где лежит
    ключ, что получатель пожилая женщина и живёт одна, когда её застать. В самой заявке таких
    полей нет, то есть мы отдавали заметно больше, чем вообще собирались (аудит 2026-08-07).
    У отправителя история остаётся полной: это его память о том, кому что говорил, и его
    аргумент в споре."""
    parcel = _parcel_for_chat(session, parcel_id, user.id, write=False)
    limit = max(1, min(limit, 1000))
    conds = [Message.parcel_id == parcel_id]
    # Отправитель — единственный, кто здесь не курьер (свою посылку взять нельзя). accepted_at
    # обнуляется при каждом снятии курьера (и своём, и админском), поэтому это честная граница
    # смены. Нет отметки — значит и читать нечего.
    if user.id != parcel.sender_id and parcel.accepted_at is not None:
        conds.append(Message.created_at >= parcel.accepted_at)
    rows = session.exec(
        select(Message).where(*conds).order_by(Message.id.desc()).limit(limit)
    ).all()
    rows = list(reversed(rows))
    return [m for m in rows if user.id not in _hidden_ids(m)]


def _replay_message(session: Session, booking_id: int, sender_id: int, key: str, digest: str):
    receipt = session.exec(select(ChatMessageRequest).where(
        ChatMessageRequest.booking_id == booking_id,
        ChatMessageRequest.sender_id == sender_id,
        ChatMessageRequest.request_key == key,
    )).first()
    if receipt is None:
        return None
    if receipt.payload_hash != digest:
        raise herr(409, "Этот ключ уже использован для другого сообщения",
                   "Был асҡыс башҡа хәбәр өсөн ҡулланылған")
    message = session.get(Message, receipt.message_id)
    if message is None:
        raise herr(409, "Сообщение больше недоступно", "Хәбәр бүтән мөмкин түгел")
    return message


def _persist_booking_message(session: Session, booking: Booking, ride: Ride, user: User,
                             body: MessageIn, idempotency_key: Optional[str]) -> tuple[Message, bool]:
    """Commit one Message and its receipt together; REST and WS use the same payload digest."""
    booking_id = booking.id
    digest = hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True, ensure_ascii=False,
                                       separators=(",", ":")).encode("utf-8")).hexdigest()
    if idempotency_key is not None:
        replay = _replay_message(session, booking_id, user.id, idempotency_key, digest)
        if replay is not None:
            return replay, False
    _guard_booking_chat_open(booking, ride)
    _guard_chat_burst(session, user.id, Message.booking_id == booking_id)
    # Пустое сообщение (или одни пробелы) не отправляем: собеседник получал пуш «Новое
    # сообщение» и открывал пустой пузырь (аудит 2026-08-08, волна 108). Правка сообщения
    # такую проверку делала с самого начала — при отправке её просто не было.
    if not (body.text or "").strip() and not body.voice_url and not getattr(body, "photo_url", ""):
        raise herr(400, "Сообщение пустое — напиши текст или запиши голосовое",
                   "Хәбәр буш — яҙып ебәр йәки тауыш яҙмаһы яҙ")
    # voice_url — ТОЛЬКО наш медиа-URL (из /upload-voice). Иначе участник подсунул бы внешнюю ссылку,
    # и приложение собеседника её подгрузило бы (утечка IP / трекинг / чужой контент).
    if body.voice_url and not body.voice_url.startswith(public_media_url("")):
        raise herr(422, "Недопустимая ссылка на медиа", "Ярамаған медиа һылтанмаһы")
    # B8-6: анти-фишинг (плашка получателю); B8-9: бейдж «Юлдаш ✓» у админа.
    msg = Message(booking_id=booking_id, sender_id=user.id, flag=_flag_for(body, check_contact=False),
                  from_admin=(user.role == UserRole.admin), **body.model_dump())
    session.add(msg)
    try:
        session.flush()
        if idempotency_key is not None:
            session.add(ChatMessageRequest(sender_id=user.id, booking_id=booking_id,
                request_key=idempotency_key, payload_hash=digest, message_id=msg.id))
        session.commit()
    except IntegrityError:
        session.rollback()
        if idempotency_key is not None:
            replay = _replay_message(session, booking_id, user.id, idempotency_key, digest)
            if replay is not None:
                return replay, False
        raise
    session.refresh(msg)
    return msg, True


def _booking_message_frame(msg: Message, request_id: Optional[str] = None) -> dict:
    frame = {
        "type": "message",
        "id": msg.id,
        "sender_id": msg.sender_id,
        "text": msg.text or "",
        "voice_url": msg.voice_url or "",
        "transcript": msg.transcript or "",
        "flag": msg.flag,
        "from_admin": msg.from_admin,
        "edited": msg.edited,
        "deleted": msg.deleted,
        "timestamp": msg.created_at.isoformat(),
    }
    if request_id is not None:
        frame["request_id"] = request_id
    return frame


def _booking_chat_push_data(booking_id: int, message: Message) -> dict:
    data = {"type": "chat", "id": booking_id}
    since = settings.chat_receipts_since
    if since is not None and message.created_at >= since.replace(tzinfo=None):
        data["mid"] = message.id
    return data


@router.post("/bookings/{booking_id}/messages", response_model=Message | HiddenMessageReceipt)
def send_message(booking_id: int, body: MessageIn, user: User = Depends(current_user), session: Session = Depends(get_session),
                 idempotency_key: Optional[str] = Header(None, min_length=1, max_length=128)):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    other_party = ride.driver_id if user.id == booking.passenger_id else booking.passenger_id
    if is_blocked(session, user.id, other_party):
        raise herr(403, "Переписка недоступна", "Яҙышыу мөмкин түгел")
    msg, created = _persist_booking_message(session, booking, ride, user, body, idempotency_key)
    if not created:
        return _hidden_receipt(msg, user.id, idempotency_key) or msg
    notify_chat_message(booking_id, _booking_message_frame(msg, idempotency_key))
    # Уведомление + push другой стороне брони (кто не отправитель). REST-путь (в отличие от WS)
    # используется, когда получатель НЕ в живом сокете (голос/фото/фолбэк) — тогда запись в Центр
    # уведомлений осмысленна. Живой WS-обмен (оба в чате) уведомление не плодит.
    other_id = ride.driver_id if user.id == booking.passenger_id else booking.passenger_id
    preview = (msg.text or "Голосовое сообщение")[:120]
    push_notification(
        session, other_id, "message",
        user.name or "Новое сообщение", user.name or "Яңы хәбәр",
        preview, preview,
        ref_kind="booking", ref_id=booking_id,
        data=_booking_chat_push_data(booking_id, msg),
    )
    return msg


@router.get("/bookings/{booking_id}/messages", response_model=List[Message])
def list_messages(booking_id: int, limit: int = 500,
                  user: User = Depends(current_user), session: Session = Depends(get_session)):
    booking_and_ride_for_user(session, booking_id, user)
    # Отдаём последние `limit` сообщений в хронологическом порядке (защита от гигантской истории).
    limit = max(1, min(limit, 1000))
    rows = session.exec(
        select(Message).where(Message.booking_id == booking_id).order_by(Message.id.desc()).limit(limit)
    ).all()
    rows = list(reversed(rows))
    # Скрытые «у себя» этим юзером не показываем (на сервере остаются — для спора/SOS).
    return [m for m in rows if user.id not in _hidden_ids(m)]


class BookingMessagePage(BaseModel):
    messages: list[Message]
    next_before_id: int | None
    next_after_id: int | None
    has_more: bool


@router.get("/bookings/{booking_id}/message-page", response_model=BookingMessagePage)
def booking_message_page(booking_id: int, response: Response, before_id: int | None = Query(None, gt=0),
                         after_id: int | None = Query(None, gt=0), limit: int = Query(500, ge=1, le=500),
                         user: User = Depends(current_user), session: Session = Depends(get_session)):
    # The same participants can read historical messages after the writing window has closed.
    booking_and_ride_for_user(session, booking_id, user)
    if before_id is not None and after_id is not None:
        raise herr(422, "Выбери одно направление истории", "Тарихтың бер йүнәлешен һайла")
    cursor = before_id if before_id is not None else after_id
    if cursor is not None:
        _msg_in_booking(session, booking_id, cursor)
    query = select(Message).where(Message.booking_id == booking_id, visible_to_user(user.id))
    if after_id is not None:
        query = query.where(Message.id > after_id).order_by(Message.id)
    else:
        if before_id is not None:
            query = query.where(Message.id < before_id)
        query = query.order_by(Message.id.desc())
    rows = session.exec(query.limit(limit + 1)).all()
    page = rows[:limit] if after_id is not None else list(reversed(rows[:limit]))
    response.headers['Cache-Control'] = 'private, no-store'
    return BookingMessagePage(
        messages=page, next_before_id=page[0].id if page else None, next_after_id=page[-1].id if page else None,
        has_more=len(rows) > limit,
    )


class BookingReceiptPage(BaseModel):
    open: bool
    receipts_since: datetime | None
    items: list[ReceiptItem] = Field(default_factory=list)
    next_after_message_id: int | None = None
    unread: int = 0


def _booking_peer(booking: Booking, ride: Ride, user_id: int) -> int:
    return ride.driver_id if booking.passenger_id == user_id else booking.passenger_id


def _receipts_since(booking: Booking, ride: Ride, user_id: int, session: Session) -> datetime | None:
    since = settings.chat_receipts_since
    if since is None or _booking_chat_closed(booking, ride):
        return None
    peer = _booking_peer(booking, ride, user_id)
    return None if is_blocked(session, user_id, peer) else since


def _receipt_page(session: Session, booking_id: int, user_id: int, peer_id: int, since: datetime,
                  *, after: int | None = None, limit: int = 500, ids: set[int] | None = None) -> BookingReceiptPage:
    items, cursor = receipt_items(session, booking_id, user_id, peer_id, since.replace(tzinfo=None),
                                  after=after, limit=limit, ids=ids)
    unread = unread_counts(session, user_id, {booking_id: peer_id}, since.replace(tzinfo=None)).get(booking_id, 0)
    return BookingReceiptPage(open=True, receipts_since=since, items=items, next_after_message_id=cursor, unread=unread)


@router.get("/bookings/{booking_id}/receipts", response_model=BookingReceiptPage)
def get_booking_receipts(booking_id: int, after_message_id: int | None = Query(None, gt=0),
                         limit: int = Query(500, ge=1, le=500), user: User = Depends(current_user),
                         session: Session = Depends(get_session)):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    since = _receipts_since(booking, ride, user.id, session)
    if since is None:
        return BookingReceiptPage(open=False, receipts_since=None)
    if after_message_id is not None:
        _msg_in_booking(session, booking_id, after_message_id)
    return _receipt_page(session, booking_id, user.id, _booking_peer(booking, ride, user.id), since,
                         after=after_message_id, limit=limit)


def _apply_booking_receipts(booking_id: int, batch: ReceiptBatch, user: User,
                            session: Session) -> tuple[BookingReceiptPage, list[dict]]:
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    actor = user.id
    since = _receipts_since(booking, ride, actor, session)
    if since is None:
        return BookingReceiptPage(open=False, receipts_since=None), []
    peer = _booking_peer(booking, ride, actor)
    lock_receipt_pair(session, actor, peer)
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    since = _receipts_since(booking, ride, actor, session)
    if since is None or peer != _booking_peer(booking, ride, actor):
        return BookingReceiptPage(open=False, receipts_since=None), []

    ids, changed = apply_receipt_batch(session, booking_id, actor, peer, since.replace(tzinfo=None), batch)
    session.commit()

    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    since = _receipts_since(booking, ride, actor, session)
    if since is None or peer != _booking_peer(booking, ride, actor):
        return BookingReceiptPage(open=False, receipts_since=None), []
    return _receipt_page(session, booking_id, actor, peer, since, ids=ids), changed


@router.post("/bookings/{booking_id}/receipts", response_model=BookingReceiptPage)
def post_booking_receipts(booking_id: int, batch: ReceiptBatch, user: User = Depends(current_user),
                          session: Session = Depends(get_session)):
    page, changed = _apply_booking_receipts(booking_id, batch, user, session)
    if changed:
        notify_chat_message(booking_id, {"type": "receipt", "items": changed})
    return page


def _apply_socket_receipts(token: str | None, booking_id: int, batch: ReceiptBatch):
    with Session(engine) as session:
        try:
            user = authenticate_ws(token or "", session)
            return _apply_booking_receipts(booking_id, batch, user, session)
        except (HTTPException, JWTError):
            return None


async def _enqueue_receipt_frame(websocket: WebSocket, items: list[dict]) -> None:
    # A stalled socket must not hold the database lock indefinitely. Clients
    # that miss a live frame reconcile through the receipt endpoint.
    try:
        async with asyncio.timeout(0.5):
            await websocket.send_json({"type": "receipt", "items": items})
    except TimeoutError:
        pass


def _send_locked_receipt_frame(websocket: WebSocket, token: str | None, booking_id: int,
                              items: list[dict]) -> None:
    if settings.chat_receipts_since is None or not items:
        return
    with Session(engine) as session:
        try:
            user = authenticate_ws(token or "", session)
            booking, ride = booking_and_ride_for_user(session, booking_id, user)
            actor, peer = user.id, _booking_peer(booking, ride, user.id)
            lock_receipt_pair(session, actor, peer)
            session.expire_all()
            user = authenticate_ws(token or "", session)
            booking, ride = booking_and_ride_for_user(session, booking_id, user)
        except (HTTPException, JWTError):
            return
        since = _receipts_since(booking, ride, actor, session)
        if user.id != actor or since is None or peer != _booking_peer(booking, ride, actor):
            return
        ids = {item["message_id"] for item in items}
        visible = set(session.exec(
            select(Message.id)
            .where(*receipt_conditions(booking_id, actor, since.replace(tzinfo=None)), Message.id.in_(ids))
            .order_by(Message.id)
            .with_for_update(read=True)
        ).all())
        filtered = [item for item in items if item["message_id"] in visible]
        if filtered:
            # The block writer must wait until this authorized frame is enqueued.
            # The session and its transaction still belong to this worker thread.
            from_thread.run(_enqueue_receipt_frame, websocket, filtered)


def _hidden_ids(m: Message) -> set:
    return {int(x) for x in (m.hidden_user_ids or "").split(",") if x.strip().isdigit()}


def _msg_in_booking(session: Session, booking_id: int, message_id: int) -> Message:
    msg = session.get(Message, message_id)
    if not msg or msg.booking_id != booking_id:
        raise herr(404, "Сообщение не найдено", "Хәбәр табылманы")
    return msg


class MessageEditIn(BaseModel):
    text: str = Field(..., max_length=4000)


def _guard_completed_message_change(session: Session, booking: Booking, ride: Ride, user_id: int) -> None:
    if booking.status != "done":
        return
    if is_blocked(session, user_id, _booking_peer(booking, ride, user_id)):
        raise herr(403, "Переписка недоступна", "Яҙышыу мөмкин түгел")
    _guard_booking_chat_open(booking, ride)


@router.post("/bookings/{booking_id}/messages/{message_id}/edit", response_model=Message)
def edit_message(booking_id: int, message_id: int, body: MessageEditIn,
                 user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Редактировать СВОЁ текстовое сообщение → пометка edited."""
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    msg = _msg_in_booking(session, booking_id, message_id)
    if msg.sender_id != user.id:
        raise herr(403, "Редактировать можно только своё сообщение", "Тик үҙ хәбәреңде генә төҙәтергә була")
    _guard_completed_message_change(session, booking, ride, user.id)
    if msg.deleted:
        raise herr(400, "Сообщение удалено", "Хәбәр юйылған")
    if msg.voice_url:
        raise herr(400, "Голосовое нельзя редактировать", "Тауыш хәбәрен төҙәтеп булмай")
    text = body.text.strip()
    if not text:
        raise herr(400, "Пустое сообщение", "Буш хәбәр")
    msg.text = text
    msg.edited = True
    # B8-6: обход «отправил безобидное → отредактировал» закрыт. Зону берём из самого
    # сообщения: у попутки (booking) телефон не помечаем, у такси и курьера — помечаем.
    msg.flag = moderate_text(text, check_contact=msg.booking_id is None)
    session.add(msg)
    session.commit()
    session.refresh(msg)
    # Only invalidate: each participant rereads their own filtered history. No text,
    # message id or hidden-user metadata is disclosed to another open chat.
    notify_chat_message(booking_id, {"type": "history_changed"})
    return msg


@router.delete("/bookings/{booking_id}/messages/{message_id}", response_model=Message)
def delete_message(booking_id: int, message_id: int, scope: str = "all",
                   user: User = Depends(current_user), session: Session = Depends(get_session)):
    """scope=all — удалить у всех (только своё; текст очищается, видна пометка).
    scope=me — скрыть только у себя (на сервере остаётся)."""
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    msg = _msg_in_booking(session, booking_id, message_id)
    if scope == "me":
        ids = _hidden_ids(msg)
        ids.add(user.id)
        msg.hidden_user_ids = ",".join(str(i) for i in sorted(ids))
    else:  # all
        if msg.sender_id != user.id:
            raise herr(403, "Удалить у всех можно только своё сообщение", "Барыһынан да тик үҙ хәбәреңде генә юйып була")
        _guard_completed_message_change(session, booking, ride, user.id)
        msg.deleted = True
        msg.text = ""
        msg.voice_url = None
        msg.transcript = None
    session.add(msg)
    session.commit()
    session.refresh(msg)
    # Скрытие «у себя» собеседнику не видно: его история не меняется, а сигнал по общему каналу
    # брони сказал бы ему, что другая сторона только что что-то скрыла (ревью PR190, 23.10.2026).
    # Рассылаем только то, что меняет историю обеих сторон — «удалить у всех».
    if scope != "me":
        notify_chat_message(booking_id, {"type": "history_changed"})
    return msg


class ConversationOut(BaseModel):
    booking_id: int
    peer_name: str
    peer_avatar: str = ""
    peer_verified: bool = False            # реальный статус проверки собеседника (не фейк «проверен» у всех)
    route: str
    last_message: str
    has_messages: bool  # visible messages for this viewer, not a test of preview text
    unread: int | None = None
    depart_at: Optional[datetime] = None   # время выезда — различать треды одного маршрута в инбоксе


def _message_preview(m: Message) -> str:
    if m.deleted:
        return "Сообщение удалено"
    if m.text:
        return m.text
    if m.voice_url:
        return "Голосовое"
    return "Сообщение"


@router.get("/conversations", response_model=List[ConversationOut])
def conversations(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Инбокс: активные брони пользователя и брони с историей сообщений."""
    bookings = user_bookings(session, user)
    if not bookings:
        return []
    booking_ids = [b.id for b in bookings]
    # Последнее сообщение каждой брони — ОДНИМ запросом (анти-N+1): все сообщения по этим броням
    # по убыванию id, первое встреченное на booking_id = последнее.
    last_by_booking: dict = {}
    for m in session.exec(
        select(Message).where(Message.booking_id.in_(booking_ids)).order_by(Message.id.desc())
    ).all():
        if user.id in _hidden_ids(m):
            continue
        last_by_booking.setdefault(m.booking_id, m)
    # Поездки и собеседники — пачкой по id (вместо session.get в цикле).
    rides_by_id = {r.id: r for r in session.exec(select(Ride).where(Ride.id.in_({b.ride_id for b in bookings}))).all()}
    peer_ids = {
        (rides_by_id[b.ride_id].driver_id if (b.ride_id in rides_by_id and b.passenger_id == user.id) else b.passenger_id)
        for b in bookings
    }
    peers_by_id = {u.id: u for u in session.exec(select(User).where(User.id.in_(peer_ids))).all()} if peer_ids else {}
    since = settings.chat_receipts_since
    unread: dict[int, int] = {}
    chat_peers: dict[int, int] = {}
    if since is not None:
        blocked = blocked_user_ids(session, user.id)
        for booking in bookings:
            ride = rides_by_id.get(booking.ride_id)
            if ride is None or _booking_chat_closed(booking, ride):
                continue
            peer = _booking_peer(booking, ride, user.id)
            if peer not in blocked:
                chat_peers[booking.id] = peer
        unread = unread_counts(session, user.id, chat_peers, since.replace(tzinfo=None))
    out: list = []
    for b in bookings:
        last = last_by_booking.get(b.id)
        active_without_messages = b.status in (BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard)
        if last is None and not active_without_messages:
            continue
        ride = rides_by_id.get(b.ride_id)
        peer_id = ride.driver_id if (ride and b.passenger_id == user.id) else b.passenger_id
        peer = peers_by_id.get(peer_id)
        out.append(ConversationOut(
            booking_id=b.id,
            peer_name=(peer.name if peer and peer.name else "Собеседник"),
            peer_avatar=(peer.avatar_url if peer else ""),
            peer_verified=(bool(peer.verified) if peer else False),
            route=(f"{ride.from_city} → {ride.to_city}" if ride else ""),
            last_message=("Чат открыт" if last is None else _message_preview(last)),
            has_messages=last is not None,
            unread=unread.get(b.id, 0) if since is not None else None,
            depart_at=(ride.depart_at if ride else None),
        ))
    return out

# `/notifications` переехал в routers/notifications.py (Центр уведомлений: типизированная
# лента из таблицы Notification с пометкой прочитанного). Здесь плацебо-версия удалена.
