"""Live-ссылка поездки для близких (B7c): публичная страница /t/{token}.

Пассажир делится поездкой → близкий получает SMS со ссылкой → открывает В БРАУЗЕРЕ
(без приложения): живая карта (маршрут А→Б, движущаяся машина), статус поездки,
только имя пассажира. Работает и для такси-заказа (order), и для попутки (booking).

Безопасность (важно):
- Доступ — ТОЛЬКО по capability-токену (≥16 случайных байт, unique). Без auth.
- Пока поездка активна — статус + маршрут + машина; после done/отмены — «Поездка
  завершена ✅» БЕЗ координат. Никаких телефонов/фамилий/внутренних id.
- Отзыв share (DELETE в family.py) удаляет строку → токен «сгорает» (404).
- Координаты не логируем (access-лог маскирует /t/*** — middleware.py).
- Карта — Leaflet + OpenStreetMap-тайлы: без API-ключей (Яндекс JS-API требует ключ,
  для одноразовой публичной странички OSM прагматичнее). Ключей на странице нет.

Позиция машины — из Redis-кэша (livepos.py, пишется WS-хендлерами location.py,
TTL ~2 мин). Без Redis car=null — страница показывает статусы без машины, не падает.
"""
from html import escape

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse, JSONResponse
from sqlmodel import Session, select

import secrets
from datetime import datetime, timedelta, timezone

from ..config import settings
from ..db import get_session
from ..routers.parcels import _FINAL_STATUSES as PARCEL_FINAL_STATUSES
from ..visibility import cancelled_in_transit, family_car_open, visible_rides
from ..errors import herr
from ..livepos import livepos_get, taxi_family_position_kind
from ..models import (
    Booking, BookingStatus, InstantOrder, InstantOrderStatus, ParcelDelivery, Ride, RideStatus,
    TripShare, User,
)
from ..features import ride_market_visible
from ..rideshare_pilot_route import active_policy
from ..services import public_ride_payload, ride_out
from ..timeutil import utcnow
from .family import taxi_family_route_open
from .location import driver_point_for_booking

router = APIRouter(tags=["share"])

_NO_STORE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}

# Публичная страница слежения — единственный HTML, который открывают ЧУЖИМ браузером, и на нём
# живые координаты человека. Заголовки ниже — вторая стена к тому, что уже есть (SRI на CDN,
# Referrer-Policy: no-referrer, X-Frame-Options: DENY, см. middleware).
#
# CSP перечисляет ровно то, что странице нужно: свой origin, Leaflet с unpkg, тайлы карты
# с OSM. Всё остальное браузер не загрузит и не выполнит — включая скрипт, который однажды
# смог бы туда попасть. Инлайновый скрипт страницы разрешается по одноразовому nonce, а не
# 'unsafe-inline': иначе разрешение распространялось бы и на чужой скрипт тоже.
#
# Стили: 'unsafe-inline' оставлен осознанно. Leaflet ставит стили прямо на элементы (позиция
# тайлов и маркеров), запрет сломал бы карту, а риск инлайнового СТИЛЯ несопоставим с риском
# инлайнового скрипта.
_CSP_TEMPLATE = (
    "default-src 'none'; "
    "script-src 'nonce-{nonce}' https://unpkg.com; "
    "style-src 'self' 'unsafe-inline' https://unpkg.com; "
    "img-src 'self' data: https://*.tile.openstreetmap.org; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)
# Странице не нужны ни камера, ни микрофон, ни геолокация САМОГО смотрящего: она показывает,
# где едет другой человек. Явный запрет — чтобы никакой будущий скрипт не спросил их от нашего
# имени (аудит 2026-08-12, волна 33).
_PERMISSIONS_POLICY = "geolocation=(), camera=(), microphone=(), payment=()"


def _page_headers(nonce: str) -> dict:
    return {
        **_NO_STORE,
        "Content-Security-Policy": _CSP_TEMPLATE.format(nonce=nonce),
        "Permissions-Policy": _PERMISSIONS_POLICY,
    }

# Фазы поездки для близкого — упрощённые (внутренние статусы наружу не отдаём).
# BA — черновики модели, финалит Александр (docs/tasks.md «Переводы — Live-ссылка»).
_PHASES = {
    "search":    {"ru": "Ищем машину…", "ba": "Машина эҙләйбеҙ…"},
    "wait":      {"ru": "Поездка скоро начнётся", "ba": "Сәфәр оҙакламай башлана"},
    "to_pickup": {"ru": "Машина едет к точке посадки", "ba": "Машина ултырыу урынына килә"},
    "onboard":   {"ru": "В пути", "ba": "Юлда"},
    "finished":  {"ru": "Поездка завершена ✅", "ba": "Сәфәр тамамланды ✅"},
    # Финал не всегда «завершена» (23.10.2026): после отмены близкий читал «Поездка завершена ✅»,
    # даже если водитель отменил поездку, когда человек уже сидел в машине.
    "cancelled": {"ru": "Поездка отменена", "ba": "Сәфәр кире алынды"},
    "cancelled_onboard": {"ru": "Поездку отменили в пути — позвони и узнай, всё ли в порядке",
                          "ba": "Сәфәр юлда кире алынды — шылтыратып, бөтәһе лә яҡшымы икәнен белеп ал"},
}

# Фазы ДОСТАВКИ для получателя (G1). Статусы посылки наружу упрощаем так же, как поездку.
# BA — черновики модели, финалит Александр (docs/tasks.md «Переводы — Трекинг посылки»).
_PARCEL_PHASES = {
    "searching": {"ru": "Ищем курьера…", "ba": "Курьер эҙләйбеҙ…"},
    "accepted":  {"ru": "Курьер принял заказ", "ba": "Курьер заказды алды"},
    "onway":     {"ru": "Посылка в пути", "ba": "Бандероль юлда"},
    "finished":  {"ru": "Посылка доставлена ✅", "ba": "Бандероль еткерелде ✅"},
    # Финал бывает не только счастливым (волна 124). Раньше сюда попадал ровно один текст,
    # и человек, чью коробку курьер привёз обратно, читал «Посылка доставлена ✅».
    "returned":  {"ru": "Посылку вернули отправителю", "ba": "Бандероль ебәреүсегә ҡайтарылды"},
    "canceled":  {"ru": "Доставка отменена", "ba": "Илтеү кире алынды"},
}
# Позицию курьера показываем получателю, пока он назначен и едет (accepted/in_transit —
# ровно когда курьер стримит гео, PARCEL_LOC_ACTIVE в location.py). До этого машины нет.
_PARCEL_STATUS_PHASE = {"created": "searching", "accepted": "accepted", "in_transit": "onway"}
_PARCEL_LIVE_CAR = ("accepted", "in_transit")


def _first_name(session: Session, user_id: int) -> str:
    """ТОЛЬКО имя (первое слово) — без фамилии/телефона (минимум перс.данных)."""
    u = session.get(User, user_id)
    name = (u.name or "").strip() if u else ""
    return name.split()[0] if name else "Пассажир"


def _first_name_of(name: str) -> str:
    """Первое слово имени получателя (у посылки имя — свободный текст, не User).
    Пусто → пустая строка: страница покажет просто фазу («Посылка в пути»), без имени."""
    name = (name or "").strip()
    return name.split()[0] if name else ""


def _resolve_share(session: Session, token: str) -> TripShare:
    if not token or len(token) < 16:   # короткий/пустой токен даже не ищем (анти-перебор)
        raise herr(404, "Ссылка не найдена", "Һылтанма табылманы")
    share = session.exec(select(TripShare).where(TripShare.token == token)).first()
    if not share:
        raise herr(404, "Ссылка не найдена", "Һылтанма табылманы")
    deadline, now = share.expires_at, utcnow()
    expired = (deadline is None or deadline <= now) if share.order_id is not None else (
        deadline is not None and deadline < now
    )
    if expired:
        raise herr(404, "Ссылка не найдена", "Һылтанма табылманы")
    return share


def _shared_taxi_order(session: Session, share: TripShare) -> InstantOrder:
    order = session.exec(select(InstantOrder).join(TripShare, TripShare.order_id == InstantOrder.id).where(
        TripShare.id == share.id, TripShare.token == share.token,
        TripShare.expires_at > utcnow(),
    ).execution_options(populate_existing=True)).first()
    if not order:
        raise herr(404, "Ссылка не найдена", "Һылтанма табылманы")
    return order


def _order_state(session: Session, share: TripShare) -> dict:
    order = _shared_taxi_order(session, share)
    car = None
    if taxi_family_route_open(order):
        family_position = taxi_family_position_kind(order.driver_id, order.accepted_at, order.reassigns)
        if family_position is not None:
            car = livepos_get(family_position, order.id)
            # Во время чтения Redis поездка могла завершиться, сменить водителя или потерять ссылку.
            order = _shared_taxi_order(session, share)
            if family_position != taxi_family_position_kind(order.driver_id, order.accepted_at, order.reassigns):
                car = None
    first_name = _first_name(session, order.passenger_id)
    if order.status in (InstantOrderStatus.done, InstantOrderStatus.cancelled, InstantOrderStatus.expired):
        return _finished(first_name, outcome="done" if order.status == InstantOrderStatus.done else "cancelled")
    if not taxi_family_route_open(order):
        return _live(first_name, "search", frm={}, to={}, car=None)
    phase = "onboard" if order.status == InstantOrderStatus.onboard else "to_pickup"
    return _live(first_name, phase,
                 frm={"lat": order.from_lat, "lng": order.from_lng, "text": order.from_text or "Точка А"},
                 to={"lat": order.to_lat, "lng": order.to_lng, "text": order.to_text or "Точка Б"},
                 car=car)


def _booking_state(session: Session, share: TripShare) -> dict:
    booking = session.get(Booking, share.booking_id)
    ride = session.get(Ride, booking.ride_id) if booking else None
    if not booking or not ride:
        raise herr(404, "Ссылка не найдена", "Һылтанма табылманы")
    # В брони за другого имя фактического пассажира остаётся в приватных деталях.
    first_name = _first_name(session, booking.passenger_id) if booking.traveler_name is None else ""
    if booking.status == BookingStatus.done:
        return _finished(first_name)
    if booking.status == BookingStatus.cancelled:
        # Координат нет и здесь: где высадили — скажет сам человек (SOS, «Застрял»), не ссылка.
        return _finished(first_name, outcome="cancelled_onboard" if cancelled_in_transit(booking) else "cancelled")
    # «Машина едет к точке посадки» — только когда поездка правда началась (`trip_is_live`):
    # за три дня до выезда мама читала «едет», а машины на карте не было и быть не могло
    # (проверка безопасности волны 1, 16.10.2026). До того — «Поездка скоро начнётся».
    #
    # Машина — по ЛЮБОЙ брони рейса, но по правилам ЭТОЙ брони (18.10.2026, P2-А): водитель мог открыть
    # поездку другого пассажира, и в кэше этой брони точки нет (задача #44); у брони на остановке окно
    # позже и не от «Выехал»; блокировки — как у канала (`location.driver_point_for_booking`).
    #
    # Близким — только когда машина правда поехала (приёмка PR179, P2-2, 24.10.2026): до посадки нужен
    # «Выехал»/«Подъезжаю»/посадка по рейсу и не позже срока «Не пришёл» + 15 минут
    # (`visibility.family_car_open`). Раньше стоящая у дома машина висела у мамы весь час до выезда.
    видно = family_car_open(session, booking, ride)
    phase = "onboard" if booking.status == BookingStatus.onboard else (
        "to_pickup" if booking.status == BookingStatus.confirmed and видно else "wait")
    car = driver_point_for_booking(session, booking, ride) if видно else None
    return _live(first_name, phase,
                 frm={"lat": ride.from_lat, "lng": ride.from_lng, "text": ride.from_city},
                 to={"lat": ride.to_lat, "lng": ride.to_lng, "text": ride.to_city},
                 car=car)


def _live(first_name: str, phase: str, frm: dict, to: dict, car, *,
          kind: str = "ride", phases: dict = _PHASES) -> dict:
    car_out = None
    if car is not None:
        # Отдаём близкому только сами координаты/направление — без ts и прочей кухни.
        car_out = {"lat": car.get("lat"), "lng": car.get("lng"), "bearing": car.get("bearing")}
    return {
        "kind": kind,                       # ride | parcel — страница выбирает иконку/подписи
        "status": phase,
        "phase_text": phases[phase],
        "from": frm,
        "to": to,
        "car": car_out,
        "passenger_first_name": first_name,
        "updated_at": utcnow().isoformat(),
    }


def _finished(first_name: str, *, kind: str = "ride", phases: dict = _PHASES, outcome: str = "done") -> dict:
    """Завершена/отменена: БЕЗ координат (маршрут и позиция после поездки — не дело ссылки).

    `status` — всегда «finished»: по нему страница любой версии перестаёт опрашивать сервер.
    `outcome` — чем кончилось, по нему страница ставит значок (✅ — только у настоящего завершения):
    попутка и такси — done / cancelled / cancelled_onboard; посылка — done / returned / canceled
    (одна «l» — как статус посылки в базе)."""
    return {
        "kind": kind,
        "status": "finished",
        "outcome": outcome,
        "phase_text": phases["finished" if outcome == "done" else outcome],
        "car": None,
        "passenger_first_name": first_name,
        "updated_at": utcnow().isoformat(),
    }


def _parcel_state(session: Session, share: TripShare) -> dict:
    """G1: состояние ДОСТАВКИ для получателя. Статус посылки → упрощённая фаза; позиция
    курьера (livepos «parcel», пишется в location.py) — пока курьер назначен и едет. После
    вручения/отмены — «Посылка доставлена ✅» БЕЗ координат. Телефоны наружу не идут.

    to_address («куда именно» — дом/квартира/ориентир) отдаём: это СОБСТВЕННЫЙ адрес получателя,
    он по нему и ждёт. from_address (адрес отправителя) — чужие персональные данные: по публичной
    ссылке не уходит никогда. После вручения адреса тоже нет — там уже нет и маршрута."""
    parcel = session.get(ParcelDelivery, share.parcel_id)
    if not parcel:
        raise herr(404, "Ссылка не найдена", "Һылтанма табылманы")
    name = _first_name_of(parcel.receiver_name)      # имя получателя (первое слово) или ""
    # Финал у доставки — ТРИ статуса, и «returned» (курьер привёз коробку обратно) один из них.
    # Здесь их знали два (волна 124): получатель по ссылке из SMS читал «Ищем курьера…»
    # и продолжал ждать посылку, которая уже вернулась отправителю. Список берём из общего
    # места, чтобы четвёртый статус доехал сюда сам.
    if parcel.status in PARCEL_FINAL_STATUSES:
        фаза = {"returned": "returned", "canceled": "canceled"}.get(parcel.status, "finished")
        return _finished(name, kind="parcel", phases=_PARCEL_PHASES, outcome="done" if фаза == "finished" else фаза)
    phase = _PARCEL_STATUS_PHASE.get(parcel.status, "searching")
    car = livepos_get("parcel", parcel.id) if parcel.status in _PARCEL_LIVE_CAR else None
    out = _live(name, phase,
                frm={"lat": parcel.from_lat, "lng": parcel.from_lng, "text": parcel.from_city or "Точка А"},
                to={"lat": parcel.to_lat, "lng": parcel.to_lng, "text": parcel.to_city or "Точка Б"},
                car=car, kind="parcel", phases=_PARCEL_PHASES)
    out["to_address"] = getattr(parcel, "to_address", "") or ""
    return out


def _state(session: Session, share: TripShare) -> dict:
    if share.order_id:
        return _order_state(session, share)
    if share.booking_id:
        return _booking_state(session, share)
    if share.parcel_id:
        return _parcel_state(session, share)
    raise herr(404, "Ссылка не найдена", "Һылтанма табылманы")


@router.get("/t/{token}/state.json")
def live_state(token: str, session: Session = Depends(get_session)):
    """Публичное состояние поездки по токену. Страница поллит его каждые ~5 с."""
    share = _resolve_share(session, token)
    return JSONResponse(_state(session, share), headers=_NO_STORE)


@router.get("/t/{token}", response_class=HTMLResponse)
def live_page(token: str, session: Session = Depends(get_session)):
    """Server-rendered страница live-поездки: самодостаточная (inline CSS/JS),
    двуязычная (RU основной + BA подписи), мобильная. Все данные тянет из state.json
    и вставляет через textContent (никакого user-контента в HTML — анти-XSS)."""
    share = _resolve_share(session, token)   # невалидный/отозванный токен → 404 сразу
    # nonce СВОЙ на каждый показ: угадать его заранее нельзя, значит и «пронести» скрипт
    # в страницу под чужим nonce тоже нельзя.
    nonce = secrets.token_urlsafe(16)
    html = _PAGE_HTML.replace("__CSP_NONCE__", nonce).replace("__TAXI_SHARE__", "true" if share.order_id else "false")
    return HTMLResponse(html, headers=_page_headers(nonce))


# Страница: без ключей и без сборки. Leaflet — с CDN (guard: нет CDN → статусы без карты).
_PAGE_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<title>Юлдаш — живая поездка · тере сәфәр</title>
<!-- integrity/crossorigin (SRI) обязательны: страницу открывает близкий человек, и на ней
     живые координаты машины. Без хеша мы обещаем браузеру исполнить ЛЮБОЙ файл, который в этот
     момент отдаст unpkg.com; подмена на их стороне (или у того, кто до них дотянулся) означала бы
     чужой скрипт на странице с чьим-то местоположением. С хешем браузер сверяет содержимое и
     при несовпадении просто не подключает файл — сработает штатный запасной путь «нет CDN →
     статусы без карты» (аудит 2026-08-08). Хеши сверены с официальными для Leaflet 1.9.4. -->
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
      integrity="sha384-sHL9NAb7lN7rfvG5lfHpm643Xkcjzp4jFvuavGOndn6pjVqS6ny56CAt3nsEVT4H"
      crossorigin="anonymous" referrerpolicy="no-referrer">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" defer
        integrity="sha384-cxOPjt7s7Iz04uaHJceBmS+qpjv2JkIHNVcuOrM+YHwZOmJGBXI00mdUXEq65HTH"
        crossorigin="anonymous" referrerpolicy="no-referrer"></script>
<style>
  :root{
    --green:#1E7A46; --green-dark:#155C34; --yellow:#F5B301;
    --ink:#14261C; --muted:#5F7268; --bg:#F4F7F5; --card:#FFFFFF; --line:#E3EAE5;
  }
  @media (prefers-color-scheme: dark){
    :root{ --ink:#EAF2ED; --muted:#93A79B; --bg:#0F1713; --card:#18231D; --line:#26332B; }
  }
  *{ margin:0; padding:0; box-sizing:border-box; }
  html,body{ height:100%; }
  body{
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
    background:var(--bg); color:var(--ink); display:flex; flex-direction:column;
  }
  header{ padding:calc(env(safe-area-inset-top) + 14px) 20px 12px; }
  .brand{ display:flex; align-items:center; gap:8px; font-weight:700; color:var(--green);
          font-size:15px; letter-spacing:.2px; }
  .brand .dot{ width:9px; height:9px; border-radius:50%; background:var(--yellow);
               animation:pulse 2s ease-in-out infinite; }
  @keyframes pulse{ 0%,100%{transform:scale(1);opacity:1} 50%{transform:scale(1.35);opacity:.55} }
  h1{ font-size:22px; font-weight:700; margin-top:10px; line-height:1.25; }
  .ba{ color:var(--muted); font-size:14px; margin-top:3px; }
  .route{ color:var(--muted); font-size:14px; margin-top:8px; overflow:hidden;
          text-overflow:ellipsis; white-space:nowrap; }
  #map{ flex:1; min-height:280px; margin:12px 14px calc(env(safe-area-inset-bottom) + 14px);
        border-radius:18px; border:1px solid var(--line); background:var(--card);
        overflow:hidden; opacity:0; transition:opacity .6s ease; }
  #map.on{ opacity:1; }
  .foot{ text-align:center; color:var(--muted); font-size:12px;
         padding:0 20px calc(env(safe-area-inset-bottom) + 12px); }
  .done{ flex:1; display:none; flex-direction:column; align-items:center; justify-content:center;
         gap:10px; padding:24px; text-align:center; }
  .done .check{ font-size:56px; animation:pop .5s cubic-bezier(.2,1.6,.4,1) both; }
  @keyframes pop{ from{transform:scale(.4);opacity:0} to{transform:scale(1);opacity:1} }
  .err{ display:none; flex:1; align-items:center; justify-content:center; color:var(--muted);
        padding:24px; text-align:center; font-size:15px; }
  .leaflet-marker-icon{ transition:transform 1.2s linear; }
  .carpin{ font-size:26px; line-height:1; filter:drop-shadow(0 1px 2px rgba(0,0,0,.35)); }
  .apin,.bpin{ width:16px; height:16px; border-radius:50%; border:3px solid #fff;
               box-shadow:0 1px 4px rgba(0,0,0,.3); }
  .apin{ background:var(--green); } .bpin{ background:var(--yellow); }
</style>
</head>
<body>
<header>
  <div class="brand"><span class="dot"></span>Юлдаш · <span id="brandtxt">живая поездка · тере сәфәр</span></div>
  <h1 id="title">Загружаем поездку…</h1>
  <div class="ba" id="title-ba">Сәфәр тураһында мәғлүмәт тейәйбеҙ…</div>
  <div class="route" id="route"></div>
</header>
<div id="map" role="img" aria-label="Карта поездки / Сәфәр картаһы"></div>
<div class="done" id="done">
  <div class="check" id="done-icon">✅</div>
  <h1 id="done-title">Поездка завершена</h1>
  <div class="ba" id="done-ba">Сәфәр тамамланды</div>
</div>
<div class="err" id="err">Ссылка не работает или поездка недоступна.<br>Һылтанма эшләмәй йәки сәфәр асылмай.</div>
<div class="foot" id="foot" role="status" aria-live="polite">Обновляется каждые 5 секунд · Һәр 5 секунд һайын яңыртыла</div>
<script nonce="__CSP_NONCE__">
(function(){
  "use strict";
  var stateUrl = location.pathname.replace(/\\/+$/, "") + "/state.json";
  var taxiPage = __TAXI_SHARE__;
  var map = null, carMarker = null, routeKey = null, failures = 0;
  var pollTimer = null, staleTimer = null, inFlight = false, stopped = false, wakeRequested = false;
  var lastSuccessAt = null, pageHidden = false, activeRequest = null;
  var pollMs = 5000, requestTimeoutMs = 15000, staleMs = 15000, maxRetryMs = 30000;
  var el = function(id){ return document.getElementById(id); };

  // Язык открывшего ссылку неизвестен; сами переводы храним раздельно.
  function publicText(ru, ba){ return ru + " · " + ba; }

  function hideCar(){
    if (carMarker && map) map.removeLayer(carMarker);
    carMarker = null;
  }

  function clearMap(){
    el("map").style.display = "none";
    hideCar();
    if (map) map.remove();
    map = null; routeKey = null;
  }

  function hideTaxiRoute(){
    el("route").textContent = "";
    clearMap();
  }

  function stop(){
    stopped = true;
    clearTimeout(pollTimer); clearTimeout(staleTimer);
    if (taxiPage && activeRequest) activeRequest.abort();
    if (taxiPage) hideTaxiRoute(); else hideCar();
  }

  function markStale(){
    // После трёх пропущенных обновлений точка уже не выглядит текущей.
    clearTimeout(staleTimer);
    staleTimer = null;
    if (taxiPage) hideTaxiRoute(); else hideCar();
    el("foot").style.display = "";
    el("foot").textContent = lastSuccessAt === null
      ? publicText("Не получилось обновить. Повторяем…", "Яңыртып булманы. Ҡабатлайбыҙ…")
      : publicText("Данные устарели. Восстанавливаем связь…", "Мәғлүмәт иҫкерҙе. Бәйләнеште тергеҙәбеҙ…");
    if (taxiPage || lastSuccessAt === null){
      el("title").textContent = "Ждём связь…";
      el("title-ba").textContent = "Бәйләнеш көтәбеҙ…";
    }
  }

  function invalidateTaxiRoute(){
    if (stopped) return;
    clearTimeout(pollTimer);
    wakeRequested = false;
    if (activeRequest) activeRequest.abort();
    markStale();
  }

  function expireTaxiRoute(){
    invalidateTaxiRoute();
    if (inFlight) wakeRequested = true; else schedule(0);
  }

  function markFresh(){
    lastSuccessAt = Date.now();
    clearTimeout(staleTimer);
    staleTimer = setTimeout(taxiPage ? expireTaxiRoute : markStale, staleMs);
    el("err").style.display = "none";
    if (!taxiPage) el("map").style.display = "";
    el("foot").style.display = "";
    el("foot").textContent = publicText("Обновляется каждые 5 секунд", "Һәр 5 секунд һайын яңыртыла");
  }

  function showError(){
    stop();
    el("err").style.display = "flex";
    el("map").style.display = "none"; el("done").style.display = "none";
    el("foot").style.display = "none";
    el("title").textContent = "Юлдаш"; el("title-ba").textContent = ""; el("route").textContent = "";
  }

  function setKind(kind){
    // Одна страница обслуживает и поездку, и посылку — подписи/иконку выбираем по kind.
    var parcel = (kind === "parcel");
    var sub = el("brandtxt");
    if (sub) sub.textContent = parcel ? "посылка · бандероль" : "живая поездка · тере сәфәр";
    document.title = parcel ? "Юлдаш — посылка · бандероль" : "Юлдаш — живая поездка · тере сәфәр";
  }

  function showFinished(st){
    stop();
    el("map").style.display = "none"; el("done").style.display = "flex";
    el("route").textContent = ""; el("foot").style.display = "none";
    var who = st.passenger_first_name || "";
    // Текст финала берём из phase_text (ride → «Поездка завершена ✅», parcel → «Посылка доставлена ✅»).
    var ru = (st.phase_text && st.phase_text.ru) ? st.phase_text.ru : "Готово ✅";
    var ba = (st.phase_text && st.phase_text.ba) ? st.phase_text.ba : "";
    el("title").textContent = who ? (who + " · " + ru) : ru;
    el("title-ba").textContent = ba;
    el("done-title").textContent = ru;
    el("done-ba").textContent = ba;
    // ✅ — только у настоящего завершения; отмену в пути видно с первого взгляда (23.10.2026).
    var outcome = st.outcome || "done";
    el("done-icon").textContent = outcome === "done" ? "✅" : (outcome === "cancelled_onboard" ? "⚠️" : "ℹ️");
  }

  function ensureMap(st){
    if (typeof L === "undefined") return;
    var f = st.from || {}, t = st.to || {};
    if (typeof f.lat !== "number" || typeof t.lat !== "number") return;
    var key = taxiPage ? [f.lat, f.lng, t.lat, t.lng].join(",") : null;
    if (map && routeKey === key) return;
    if (taxiPage){ clearMap(); el("map").style.display = ""; }
    map = L.map("map", { zoomControl:false, attributionControl:true });
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
      { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(map);
    L.marker([f.lat, f.lng], { icon: L.divIcon({ className:"apin", iconSize:[16,16] }) }).addTo(map);
    L.marker([t.lat, t.lng], { icon: L.divIcon({ className:"bpin", iconSize:[16,16] }) }).addTo(map);
    L.polyline([[f.lat, f.lng], [t.lat, t.lng]],
      { color:"#1E7A46", weight:4, opacity:.75, dashArray:"1 8", lineCap:"round" }).addTo(map);
    map.fitBounds([[f.lat, f.lng], [t.lat, t.lng]], { padding:[36,36] });
    routeKey = key;
    el("map").classList.add("on");
  }

  function updateCar(st){
    if (!map || typeof L === "undefined") return;
    if (!st.car || typeof st.car.lat !== "number"){
      if (carMarker){ map.removeLayer(carMarker); carMarker = null; }
      return;
    }
    var pos = [st.car.lat, st.car.lng];
    if (!carMarker){
      var emoji = (st.kind === "parcel") ? "📦" : "🚗";   // посылку везёт курьер → коробка, не машина
      carMarker = L.marker(pos, {
        icon: L.divIcon({ className:"", html:'<div class="carpin">' + emoji + '</div>', iconSize:[26,26], iconAnchor:[13,13] }),
        zIndexOffset: 1000
      }).addTo(map);
    } else {
      carMarker.setLatLng(pos);
    }
  }

  function render(st){
    setKind(st.kind);
    if (st.status === "finished"){ showFinished(st); return true; }
    var who = st.passenger_first_name || "";
    var ru = st.phase_text && st.phase_text.ru ? st.phase_text.ru : "";
    el("title").textContent = who ? (who + " · " + ru) : ru;
    el("title-ba").textContent = st.phase_text && st.phase_text.ba ? st.phase_text.ba : "";
    var f = st.from || {}, t = st.to || {};
    if (taxiPage && ((st.status !== "to_pickup" && st.status !== "onboard") ||
        ![f.lat, f.lng, t.lat, t.lng].every(Number.isFinite))){
      hideTaxiRoute();
      return false;
    }
    el("route").textContent = (f.text && t.text) ? (f.text + " → " + t.text) : "";
    ensureMap(st);
    updateCar(st);
    return false;
  }

  function schedule(delay){
    clearTimeout(pollTimer);
    if (!stopped && !document.hidden && !pageHidden) pollTimer = setTimeout(tick, delay);
  }

  function tick(){
    if (stopped || inFlight || document.hidden || pageHidden) return;
    if (navigator.onLine === false){ markStale(); schedule(maxRetryMs); return; }
    var startedAt = Date.now();
    if (taxiPage && staleTimer !== null && startedAt >= lastSuccessAt + staleMs) markStale();
    var deadline = startedAt + requestTimeoutMs;
    if (taxiPage && staleTimer !== null) deadline = Math.min(deadline, lastSuccessAt + staleMs);
    inFlight = true;
    var controller = new AbortController();
    if (taxiPage) activeRequest = controller;
    var timeout = setTimeout(function(){ controller.abort(); }, deadline - startedAt);
    var nextDelay = pollMs;
    var state = fetch(stateUrl, { cache: "no-store", signal: controller.signal }).then(function(r){
      // Отозванный доступ не восстанавливаем ни таймером, ни событием online.
      if ([401, 403, 404, 410].indexOf(r.status) !== -1){ showError(); return null; }
      if (taxiPage && controller.signal.aborted) return null;
      if (!r.ok) throw new Error("http " + r.status);
      return r.json();
    });
    if (taxiPage){
      // Отмена освобождает опрос, даже если браузер уже начал читать JSON.
      var interrupted = new Promise(function(_, reject){
        controller.signal.addEventListener("abort", function(){ reject(new Error("state cancelled")); }, { once: true });
      });
      state = Promise.race([state, interrupted]);
    }
    state.then(function(st){
      if (stopped || (taxiPage && controller.signal.aborted)) return;
      if (taxiPage && Date.now() >= deadline) throw new Error("state expired");
      if (!st || typeof st.status !== "string") throw new Error("invalid state");
      failures = 0;
      markFresh();
      render(st);
    }).catch(function(){
      if (stopped) return;
      failures += 1;
      markStale();
      nextDelay = Math.min(maxRetryMs, pollMs * Math.pow(2, Math.min(failures - 1, 3)));
    }).finally(function(){
      clearTimeout(timeout);
      activeRequest = null;
      inFlight = false;
      var delay = wakeRequested ? 0 : nextDelay;
      wakeRequested = false;
      schedule(delay);
    });
  }

  function wake(){
    if (stopped || document.hidden || pageHidden) return;
    if (lastSuccessAt !== null && Date.now() - lastSuccessAt >= staleMs){
      if (taxiPage) invalidateTaxiRoute(); else markStale();
    }
    clearTimeout(pollTimer);
    if (inFlight){ wakeRequested = true; return; }
    tick();
  }
  window.addEventListener("online", wake);
  window.addEventListener("offline", function(){
    if (stopped) return;
    if (taxiPage){ invalidateTaxiRoute(); schedule(maxRetryMs); } else markStale();
  });
  if (taxiPage){
    window.addEventListener("pagehide", function(){ pageHidden = true; invalidateTaxiRoute(); });
    window.addEventListener("pageshow", function(){ if (pageHidden){ pageHidden = false; wake(); } });
  }
  document.addEventListener("visibilitychange", function(){
    if (!document.hidden) wake();
    else if (taxiPage) invalidateTaxiRoute();
    else clearTimeout(pollTimer);
  });
  wake();
})();
</script>
</body>
</html>
"""

# ===== F16: публичная OG-витрина /r/{ride_id} (viral share) =====

# Абсолютная база для OG/картинок/скачивания (тот же домен, что раздаёт лендинг).
SITE_BASE = settings.media_base_url.rstrip("/")
APK_URL = f"{SITE_BASE}/yuldash.apk"
OG_IMAGE = f"{SITE_BASE}/og.png"
ANDROID_PACKAGE = "com.yuldash.app"

# Человекочитаемые категории поездки (двуязычно).
_CATEGORY = {
    "ride": ("Поездка", "Сәфәр"),
    "parcel": ("Посылка", "Ебәрмә"),
    "intercity": ("Межгород", "Ҡалалар араһы"),
    "city": ("По городу", "Ҡала эсендә"),
}


def _preview_dict(ride: Ride, session: Session) -> dict:
    """PII-free витрина поездки. Явный белый список полей — чтобы новое поле
    в RideOut случайно не «протекло» в публичный ответ."""
    out = public_ride_payload(ride_out(ride, session))   # уже без pickup; телефона в RideOut нет
    return {
        "id": out.id,
        "from_city": out.from_city,
        "to_city": out.to_city,
        "depart_at": out.depart_at.isoformat(),
        "price": out.price,
        "seats_left": 0 if out.boarding_closed else out.seats_left,
        "seats_total": out.seats_total,
        "category": out.category.value if hasattr(out.category, "value") else str(out.category),
        "status": out.status.value if hasattr(out.status, "value") else str(out.status),
        "comment": out.comment or "",
        # удобства (не ПДн) — для «дорогой» карточки
        "pets_allowed": out.pets_allowed,
        "child_seat": out.child_seat,
        "women_only": out.women_only,
        "baggage": out.baggage,
        "air_conditioner": out.air_conditioner,
        "smoking": out.smoking,
        # витрина водителя (имя показываем публично, как в ленте; телефон — НЕТ)
        "driver_name": out.driver_name,
        "driver_rating": out.driver_rating,
        "driver_verified": out.driver_verified,
        "driver_car": out.driver_car,
        "boosted": out.boosted,
        # осознанно НЕ отдаём: pickup/pickup_lat/lng, receiver_name, parcel_size,
        # driver_id/driver_avatar, любой телефон.
    }


def _shareable(ride: Ride, session: Session):
    """Публичную OG/preview-витрину показываем только для «живой» поездки и НЕ «только для своих».
    История (done/cancelled) и «круг своих» (only_trusted) по прямому /r/{id} не раскрываем — иначе
    перебор ride_id даёт анонимный скрейпинг графа поездок (кто/куда/когда возит). Паритет с /rides/{id}.

    Остальное спрашиваем у ОБЩЕЙ точки видимости — той же, что и лента (аудит 2026-08-08,
    волна 112). Своя проверка отставала на одно правило: водителя сняли с линии за жалобы,
    в приложении объявление исчезло, а прямая ссылка — та самая, которую он уже кинул
    в сельский чат, — продолжала работать и собирать пассажиров. Они приходили к машине,
    которая никуда не едет, и упирались в бронь, которую некому подтвердить.

    Смотрим глазами АНОНИМА (`user=None`): по этой ссылке заходят из мессенджера, без входа.
    """
    pilot = active_policy()
    if (ride.status != RideStatus.active or not ride_market_visible(ride.category)
            or (pilot is not None and not pilot.allows_route(ride))):
        return None
    # «Только для своих» тут отдельной строкой НЕ проверяем: `visible_rides` прячет такие
    # поездки от анонима сама. Дубль был бы вторым местом, где живёт то же правило, — ровно
    # с этого и начинается расхождение дверей.
    #
    # Возвращаем не «да/нет», а САМУ обезличенную копию (волна 160). Раньше результат
    # использовался только как признак, а в витрину уходил исходный `ride` — и вместе с ним
    # связка с клиникой: `GET /r/{id}/preview` без входа отдавал `category: "hospital"` рядом
    # с именем водителя, датой и маршрутом. Четыре другие двери эту связку прячут, эта одна
    # раскрывала. Номера поездок идут подряд, так что за вечер собирается список, кто из района
    # и когда ездит в больницу.
    видимые = visible_rides([ride], None, session)
    return видимые[0] if видимые else None


@router.get("/r/{ride_id}/preview")
def ride_preview(ride_id: int, session: Session = Depends(get_session)) -> dict:
    """Публичные данные поездки для веб-превью и deep-link. Без ПДн."""
    ride = session.get(Ride, ride_id)
    показываемая = _shareable(ride, session) if ride else None
    if показываемая is None:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    # Витрину строим по обезличенной копии, а не по исходной поездке: в копии уже стёрта
    # связка с клиникой (волна 160).
    return _preview_dict(показываемая, session)


def _t(lang: str, ru: str, ba: str) -> str:
    return ba if lang == "ba" else ru


def _fmt_when(iso: str, lang: str) -> str:
    """ISO (UTC из БД) → «дд.мм, чч:мм» по МЕСТНОМУ времени.

    Раньше строка просто резалась, и это случайно совпадало: время выезда хранилось в местных
    часах. После перевода базы на UTC (миграция y_utc_depart) резать стало нельзя — страница
    показывала бы время на пять часов раньше. А эту ссылку водитель кидает в семейный чат:
    карточка обещала бы 05:00 вместо 10:00, и человек вышел бы к подъезду не тогда.
    Приложение свою половину уже чинит (formatDepart) — здесь вторая половина того же бага.
    """
    try:
        base = iso.split(".")[0].replace("Z", "")
        dt = datetime.fromisoformat(base)
        if dt.tzinfo is not None:                      # пояс указан явно — верим ему
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        local = dt + timedelta(hours=settings.local_tz_offset_hours)
        return f"{local.day:02d}.{local.month:02d}, {local.hour:02d}:{local.minute:02d}"
    except Exception:  # noqa: BLE001 — кривой формат не должен ронять страницу
        return iso


def _render_html(p: dict, lang: str) -> str:
    e = escape
    route = f"{e(p['from_city'])} → {e(p['to_city'])}"
    when = _fmt_when(p["depart_at"], lang)
    price = f"{p['price']} ₽"
    cat_ru, cat_ba = _CATEGORY.get(p["category"], ("Поездка", "Сәфәр"))
    driver = e(p["driver_name"])
    verified_badge = " ✓" if p["driver_verified"] else ""
    seats = p["seats_left"]

    title = _t(lang, f"{p['from_city']} → {p['to_city']} · {price} — Юлдаш",
               f"{p['from_city']} → {p['to_city']} · {price} — Юлдаш")
    desc = _t(
        lang,
        f"{_t(lang, cat_ru, cat_ba)} · {when} · водитель {p['driver_name']} · свободно мест: {seats}. "
        f"Попутка между своими по Башкортостану. Открой в Юлдаше.",
        f"{cat_ba} · {when} · йөрөтөүсе {p['driver_name']} · буш урын: {seats}. "
        f"Үҙебеҙҙекеләр араһында юллашыу. Юлдашта ас.",
    )
    page_url = f"{SITE_BASE}/r/{p['id']}"
    pwa_origin = str(settings.rideshare_public_pwa_origin).rstrip("/")
    pwa_ride_url = f"{pwa_origin}/rides/{p['id']}"
    # Deep-link: если приложение стоит — откроет поездку в нём; иначе уйдёт на скачивание APK.
    intent_url = (
        f"intent://yulbash.ru/r/{p['id']}#Intent;scheme=https;"
        f"package={ANDROID_PACKAGE};S.browser_fallback_url={APK_URL};end"
    )

    amenities = []
    for key, (aru, aba) in (
        ("women_only", ("Только женщины", "Тик ҡатын-ҡыҙ")),
        ("child_seat", ("Детское кресло", "Бала ултырғысы")),
        ("pets_allowed", ("С животным", "Хайуан менән")),
        ("baggage", ("Багаж", "Йөк")),
        ("air_conditioner", ("Кондиционер", "Кондиционер")),
    ):
        if p.get(key):
            amenities.append(_t(lang, aru, aba))
    amenities_html = "".join(
        f'<span class="chip">{e(a)}</span>' for a in amenities
    )

    other_lang = "ru" if lang == "ba" else "ba"
    other_lang_label = _t(lang, "Башҡортса", "Русский")

    open_app = _t(lang, "Открыть в приложении", "Ҡушымтала асыу")
    open_web = _t(lang, "Открыть в браузере", "Браузерҙа асыу")
    download = _t(lang, "Скачать Юлдаш", "Юлдашты йөкләү")
    tagline = _t(lang, "Попутки между своими", "Үҙебеҙҙекеләр араһында юллашыу")
    seats_label = _t(lang, "свободно мест", "буш урын")
    driver_label = _t(lang, "Водитель", "Йөрөтөүсе")

    return f"""<!doctype html>
<html lang="{lang}">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{e(title)}</title>
<meta name="description" content="{e(desc)}" />
<link rel="canonical" href="{page_url}" />
<meta name="theme-color" content="#0A1410" />
<meta property="og:type" content="website" />
<meta property="og:site_name" content="Юлдаш" />
<meta property="og:title" content="{e(title)}" />
<meta property="og:description" content="{e(desc)}" />
<meta property="og:url" content="{page_url}" />
<meta property="og:image" content="{OG_IMAGE}" />
<meta property="og:image:width" content="1200" />
<meta property="og:image:height" content="630" />
<meta property="og:locale" content="{'ba_RU' if lang == 'ba' else 'ru_RU'}" />
<meta name="twitter:card" content="summary_large_image" />
<meta name="twitter:title" content="{e(title)}" />
<meta name="twitter:description" content="{e(desc)}" />
<meta name="twitter:image" content="{OG_IMAGE}" />
<link rel="icon" href="{SITE_BASE}/favicon.ico" />
<style>
  :root {{ --green:#0B6B3A; --green-bright:#2FB36E; --gold:#D89B12; --night:#0A1410; --ink:#0f2a1d; }}
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  body {{ font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
         background:radial-gradient(120% 90% at 50% -10%, #0f2a1d 0%, var(--night) 60%);
         color:#eaf3ee; min-height:100vh; display:flex; flex-direction:column;
         align-items:center; padding:24px 18px 40px; }}
  .top {{ width:100%; max-width:460px; display:flex; justify-content:space-between;
         align-items:center; margin-bottom:22px; }}
  .brand {{ display:flex; align-items:center; gap:9px; font-weight:800; font-size:19px; letter-spacing:.3px; }}
  .dot {{ width:11px; height:11px; border-radius:50%;
         background:linear-gradient(135deg,var(--green-bright),var(--gold)); }}
  .lang {{ color:#9fb8ab; text-decoration:none; font-size:14px; border:1px solid rgba(255,255,255,.15);
          padding:6px 12px; border-radius:999px; }}
  .card {{ width:100%; max-width:460px; background:rgba(255,255,255,.05);
          border:1px solid rgba(255,255,255,.09); border-radius:22px; padding:26px 22px;
          backdrop-filter:blur(8px); box-shadow:0 20px 60px rgba(0,0,0,.35); }}
  .cat {{ display:inline-block; font-size:12px; font-weight:700; text-transform:uppercase;
         letter-spacing:1px; color:var(--gold); margin-bottom:12px; }}
  .route {{ font-size:27px; font-weight:800; line-height:1.2; margin-bottom:6px; }}
  .when {{ color:#a9c3b6; font-size:15px; margin-bottom:20px; }}
  .price {{ font-size:34px; font-weight:800; color:var(--green-bright); margin-bottom:2px; }}
  .seats {{ color:#a9c3b6; font-size:14px; margin-bottom:20px; }}
  .driver {{ display:flex; align-items:center; gap:12px; padding-top:18px;
            border-top:1px solid rgba(255,255,255,.08); }}
  .avatar {{ width:42px; height:42px; border-radius:50%; flex:0 0 auto;
            background:linear-gradient(135deg,var(--green),var(--green-bright));
            display:flex; align-items:center; justify-content:center; font-weight:800; font-size:18px; }}
  .dname {{ font-weight:700; font-size:16px; }}
  .dsub {{ color:#a9c3b6; font-size:13px; }}
  .chips {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:16px; }}
  .chip {{ font-size:12.5px; color:#cfe6da; background:rgba(47,179,110,.14);
          border:1px solid rgba(47,179,110,.25); padding:5px 11px; border-radius:999px; }}
  .cta {{ width:100%; max-width:460px; margin-top:22px; display:flex; flex-direction:column; gap:12px; }}
  .btn {{ display:flex; align-items:center; justify-content:center; height:54px; border-radius:16px;
         font-size:16px; font-weight:700; text-decoration:none; }}
  .btn-primary {{ background:linear-gradient(135deg,var(--green-bright),var(--green)); color:#fff;
                 box-shadow:0 12px 30px rgba(47,179,110,.32); }}
  .btn-ghost {{ background:rgba(255,255,255,.06); color:#eaf3ee; border:1px solid rgba(255,255,255,.14); }}
  .foot {{ color:#7f9a8d; font-size:13px; margin-top:26px; text-align:center; }}
</style>
</head>
<body>
  <div class="top">
    <div class="brand"><span class="dot"></span>Юлдаш</div>
    <a class="lang" href="{page_url}?lang={other_lang}">{e(other_lang_label)}</a>
  </div>

  <div class="card">
    <span class="cat">{e(_t(lang, cat_ru, cat_ba))}</span>
    <div class="route">{route}</div>
    <div class="when">{e(when)}</div>
    <div class="price">{e(price)}</div>
    <div class="seats">{e(seats_label)}: {seats}</div>
    <div class="driver">
      <div class="avatar">{e(driver[:1].upper() if driver else "Ю")}</div>
      <div>
        <div class="dname">{driver}{verified_badge}</div>
        <div class="dsub">{e(driver_label)}{(' · ' + e(p['driver_car'])) if p['driver_car'] else ''} · ★ {p['driver_rating']}</div>
      </div>
    </div>
    {f'<div class="chips">{amenities_html}</div>' if amenities_html else ''}
  </div>

  <div class="cta">
    <a class="btn btn-primary" href="{e(intent_url)}">{e(open_app)}</a>
    <a class="btn btn-ghost" href="{e(pwa_ride_url)}" rel="noreferrer">{e(open_web)}</a>
    <a class="btn btn-ghost" href="{APK_URL}">{e(download)}</a>
  </div>

  <div class="foot">Юлдаш · {e(tagline)}</div>
</body>
</html>"""


@router.get("/r/{ride_id}", response_class=HTMLResponse)
def ride_share_page(
    ride_id: int,
    lang: str = Query("ru"),
    session: Session = Depends(get_session),
):
    """Красивая server-rendered страница поездки с OG-тегами (карточка в мессенджерах)."""
    ride = session.get(Ride, ride_id)
    показываемая = _shareable(ride, session) if ride else None
    if показываемая is None:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    lang = "ba" if str(lang).lower().startswith("ba") else "ru"
    # Страницу рисуем по обезличенной копии, а не по исходной поездке — как соседняя дверь
    # `/r/{id}/preview` (волна 160). Иначе связка с клиникой уходит в подпись карточки,
    # которая разворачивается в мессенджере: «Больница» рядом с именем водителя, датой
    # и маршрутом, вообще без входа (волна 210).
    return HTMLResponse(_render_html(_preview_dict(показываемая, session), lang))
