"""Витрина/лента: популярные маршруты, живой счётчик ленты, частые маршруты юзера,
прокси геокодера, партнёрская реклама + её статистика, загрузка голосовых."""
from collections import Counter
from datetime import timedelta
from typing import Literal
import uuid

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from starlette.concurrency import run_in_threadpool
from sqlmodel import Session, select

from ..chat_media_uploads import chat_media_retry_enabled, store_chat_media
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..idempotency import IdempotencyKey, validate_key
from ..middleware import user_over_limit
from ..models import AppReview, Booking, BookingStatus, Payment, Ride, RideCategory, RideStatus, User
from ..rideshare_pilot_route import active_policy
from ..security import bearer, current_user
from ..services import (
    cache_get_json, cache_set_json,
    enforce_upload_quota, public_media_url, read_upload, secure_evidence_url,
)
from ..storage import get_storage
from ..timeutil import utcnow

router = APIRouter(tags=["discovery"])

# Анти-OOM: на miss кеша не тащим всю таблицу в память, а только последние N строк.
# При текущем размере БД N покрывает всё → результат идентичен; при росте — ограничивает память.
SCAN_LIMIT = 20000


@router.get("/popular-routes")
def popular_routes(session: Session = Depends(get_session)):
    """Топ направлений — считаем из реальных поездок. Кеш 120с (Redis, если есть).

    Отменённые и просроченные (никто не поехал) поездки не считаем: иначе 50 опубликованных и
    снятых поездок делали маршрут первой карточкой «Здесь часто ездят» (ревью Opus 23.10).
    `count` — сколько РАЗНЫХ водителей ездит по маршруту: один водитель с десятком активных поездок
    иначе сам делал свой маршрут «популярным» (приёмка PR210)."""
    pilot = active_policy()
    if pilot is None:
        cached = cache_get_json("popular_routes:v3")
        if cached is not None:
            return cached
    query = (select(Ride.from_city, Ride.to_city, Ride.driver_id)
             .where(Ride.status.in_((RideStatus.active, RideStatus.done)))
             .order_by(Ride.id.desc()).limit(SCAN_LIMIT))
    if pilot is None:
        rides = session.exec(query).all()
    else:
        candidates = session.exec(query.add_columns(Ride.category, Ride.waypoints)).all()
        rides = [(ride.from_city, ride.to_city, ride.driver_id) for ride in candidates
                 if ride.category not in (RideCategory.parcel, RideCategory.cargo) and pilot.allows_route(ride)]
    # dict.fromkeys — разные (маршрут, водитель) без потери порядка: при равенстве выше свежий маршрут.
    cnt = Counter((f, t) for f, t, _driver in dict.fromkeys(rides) if f and t)
    result = [{"from_city": f, "to_city": t, "count": n} for (f, t), n in cnt.most_common(6)]
    if pilot is None:
        cache_set_json("popular_routes:v3", result, 120)
    return result


# Поездка «состоялась», если водитель отметил посадку или поездка завершена. Отменённые,
# отклонённые и так и не подтверждённые брони в ленту не идут: раньше «Сегодня N поездок»
# и «За месяц» считали все брони подряд, а «Хит недели» — даже отменённые поездки, и человек
# видел цифры больше настоящих (решение Александра 23.10.2026: вариант А, «как на сайте»).
HAPPENED = (BookingStatus.onboard, BookingStatus.done)


@router.get("/feed")
def feed(session: Session = Depends(get_session)):
    """Живая лента карты: сколько поездок СОСТОЯЛОСЬ за день/неделю/месяц/год (по времени
    выезда), сколько водителей реально возили людей за месяц, самый частый маршрут недели
    среди состоявшихся поездок + сумма донатов за всё время. Из реальных данных. Кеш 60с."""
    pilot = active_policy()
    if pilot is None:
        cached = cache_get_json("feed:v3")
        if cached is not None:
            return cached
    now = utcnow()
    year_edge = now - timedelta(days=365)
    query = (select(Ride.depart_at, Ride.driver_id, Ride.from_city, Ride.to_city)
             .join(Booking, Booking.ride_id == Ride.id)
             .where(Booking.status.in_(HAPPENED), Ride.depart_at >= year_edge)
             .order_by(Booking.id.desc()).limit(SCAN_LIMIT))
    if pilot is not None:
        query = query.add_columns(Ride.category, Ride.waypoints)
    trips = session.exec(query).all()

    def within(days: int):
        edge = now - timedelta(days=days)
        return [t for t in trips if t.depart_at >= edge]

    week = within(7)
    month = within(30)
    top = Counter((t.from_city, t.to_city) for t in week if t.from_city and t.to_city and (
        pilot is None or (t.category not in (RideCategory.parcel, RideCategory.cargo) and pilot.allows_route(t))
    )).most_common(1)
    top_route = ({"from_city": top[0][0][0], "to_city": top[0][0][1], "count": top[0][1]} if top else None)
    # Донаты пользователей за всё время — сумма подтверждённых (succeeded) платежей purpose=donate, в рублях.
    donate_kop = sum(
        p.amount_kop for p in session.exec(
            select(Payment).where(Payment.purpose == "donate", Payment.status == "succeeded")
        ).all()
    )
    result = {
        "today": len(within(1)), "week": len(week), "month": len(month), "year": len(trips),
        "drivers": len({t.driver_id for t in month}),   # возили людей за последние 30 дней
        "top_route": top_route,
        "donations_total": donate_kop // 100,   # ₽, за всё время
    }
    if pilot is None:
        cache_set_json("feed:v3", result, 60)
    return result


@router.get("/landing-stats")
def landing_stats(session: Session = Depends(get_session)):
    """Живые метрики для лендинга (StatsBand) в формате [{value, ru, ba}]. Кеш 300с.

    Честность: пока реальных поездок мало (пре-запуск) — отдаём ПУСТО, и лендинг
    сам показывает ценностные метрики (0₽ комиссия, 2 языка, SOS 24/7), а не
    унылые «0 поездок». Как только пойдёт реальное использование (порог ≥15
    поездок) — цифры сами станут живыми, без правки фронта."""
    cached = cache_get_json("landing_stats:v2")
    if cached is not None:
        return cached
    rides = session.exec(select(Ride).order_by(Ride.id.desc()).limit(SCAN_LIMIT)).all()
    if len(rides) < 15:  # пре-запуск → пусть фронт покажет ценностные метрики
        cache_set_json("landing_stats:v2", [], 300)
        return []
    now = utcnow()
    reviews = session.exec(select(AppReview).where(AppReview.published == True)).all()  # noqa: E712
    # Как на главной приложения (/feed v3): «поездка за месяц» — состоявшаяся, а «водители» — кто
    # реально возил людей за 30 дней. Раньше считались все брони, вместе с отменёнными, и все, кто
    # хоть раз публиковал поездку (ревью Opus 23.10).
    month = session.exec(
        select(Ride.driver_id)
        .join(Booking, Booking.ride_id == Ride.id)
        .where(Booking.status.in_(HAPPENED), Ride.depart_at >= now - timedelta(days=30))
        .limit(SCAN_LIMIT)
    ).all()
    month_trips = len(month)
    drivers = len(set(month))
    out = [
        {"value": f"{len(rides)}+", "ru": "поездок опубликовано", "ba": "сәфәр баҫтырылған"},
        {"value": f"{month_trips}+", "ru": "поездок за месяц", "ba": "айына сәфәр"},
        {"value": f"{drivers}+", "ru": "водителей за месяц", "ba": "айына йөрөтөүсе"},
    ]
    if reviews:
        avg = round(sum(r.stars for r in reviews) / len(reviews), 1)
        out.append({"value": f"{avg} ★", "ru": "средний рейтинг", "ba": "уртаса рейтинг"})
    else:
        out.append({"value": "0 ₽", "ru": "комиссия сервиса", "ba": "сервис комиссияһы"})
    result = out[:4]
    cache_set_json("landing_stats:v2", result, 300)
    return result


@router.get("/my-routes")
def my_routes(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Частые поездки пользователя — из его истории броней."""
    bookings = session.exec(
        select(Booking).where(Booking.passenger_id == user.id).order_by(Booking.id.desc()).limit(SCAN_LIMIT)
    ).all()
    ride_ids = {b.ride_id for b in bookings}
    rides = session.exec(select(Ride).where(Ride.id.in_(ride_ids))).all() if ride_ids else []  # 1 запрос вместо N
    by_id = {r.id: r for r in rides}
    pairs = []
    for b in bookings:
        r = by_id.get(b.ride_id)
        if r and r.from_city and r.to_city:
            pairs.append((r.from_city, r.to_city))
    cnt = Counter(pairs)
    return [{"from_city": f, "to_city": t, "count": n} for (f, t), n in cnt.most_common(6)]


# Реклама (/ads, /ads/event, /ads/stats) вынесена в routers/ads.py — теперь из БД с админ-управлением.


def _geocode_hit(member: object) -> dict[str, str | float] | None:
    if not isinstance(member, dict):
        return None
    geo = member.get("GeoObject")
    if not isinstance(geo, dict):
        return None
    name, point = geo.get("name"), geo.get("Point")
    if not isinstance(name, str) or not name.strip() or not isinstance(point, dict):
        return None
    pos = point.get("pos")
    if not isinstance(pos, str):
        return None
    try:
        lon, lat = map(float, pos.split())
    except ValueError:
        return None
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return None
    description = geo.get("description")
    title = f"{name}, {description}" if isinstance(description, str) and description else name
    return {"title": title, "lat": lat, "lon": lon}


@router.get("/geocode")
def geocode(q: str = "", user: User = Depends(current_user)):
    """Прокси Яндекс.Геокодера: ключ живёт на сервере, не в APK (раньше клиент слал ключ в URL).
    Отдаём упрощённый список адресов для подсказок «Откуда/Куда». Требуем авторизацию —
    иначе аноним уникальными запросами жжёт бесплатную квоту Яндекса (~1000/день) и подсказки лягут."""
    key = settings.yandex_geocoder_key
    # Обрезаем запрос: настоящий адрес не длиннее пары строк, а необрезанный уезжал целиком
    # в КЛЮЧ кеша Redis. Двадцать промахов в минуту по мегабайтной строке — это сотни мегабайт
    # в Redis за сутки на одном аккаунте, и всё это с суточным TTL (аудит 2026-08-08).
    query = (q or "").strip()[:200]
    if not key or len(query) < 2:
        return {"items": []}
    # Кеш адресов в Redis на сутки. Адреса стабильны, а все ищут одни города
    # (Баймаҡ/Сибай/Уфа) → кеш режет вызовы к Яндексу в разы (бесплатная квота ~1000/день).
    ckey = f"geocode:v1:{query.lower()}"
    cached = cache_get_json(ckey)
    if cached is not None:
        return cached
    # Персональный бюджет — ТОЛЬКО на промах кеша, то есть на настоящий платный вызов
    # (аудит 2026-08-07). Авторизация тут уже есть, но её мало: один вошедший человек
    # уникальными запросами («аа», «аб», «ав»…) выжигает дневную квоту Яндекса за минуты,
    # и подсказки адреса ложатся у ВСЕХ — а поле «Куда» есть в такси, в посылках и в заявке.
    # Общий лимит на IP от этого не спасает: он на порядок выше и рассчитан на другое.
    # Считаем после кеша, чтобы обычный набор текста по знакомым городам бюджет не тратил.
    if user_over_limit("geocode", user.id, settings.rate_limit_geocode_per_min):
        raise herr(429, "Слишком много запросов адресов. Подожди минуту.",
                   "Адрес һорауҙары артыҡ күп. Бер минут көт.")
    import httpx

    try:
        r = httpx.get("https://geocode-maps.yandex.ru/1.x/", params={
            "apikey": key, "geocode": query, "format": "json", "results": 5, "lang": "ru_RU",
        }, timeout=8)
        r.raise_for_status()
        members = r.json()["response"]["GeoObjectCollection"]["featureMember"]
        if not isinstance(members, list):
            raise ValueError("Unexpected geocoding response")
        items = []
        for member in members:
            item = _geocode_hit(member)
            if item is not None:
                items.append(item)
        if members and not items:
            raise ValueError("No usable geocoding results")
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise herr(502, "Поиск адресов временно недоступен. Попробуй ещё раз.",
                   "Адрес эҙләү ваҡытлыса эшләмәй. Ҡабатлап ҡара.",
                   code="geocode_unavailable") from None
    result = {"items": items}
    cache_set_json(ckey, result, 86400)   # сутки
    return result


@router.get("/geocode/reverse")
def geocode_reverse(lat: float = 0.0, lng: float = 0.0, user: User = Depends(current_user)):
    """Адрес по координатам (обратный геокодер).

    Зовётся, когда человек ставит точку пином на карте: без этого в заказ уходило
    безымянное «Точка на карте», и адрес не знал никто — ни водитель в списке заказов,
    ни сам пассажир в истории поездок.

    Тот же ключ и та же квота, что у поиска по адресу, поэтому те же две защиты:
    суточный кеш и персональный лимит на промах кеша.
    """
    key = settings.yandex_geocoder_key
    # Координаты вне глобуса — не запрос, а мусор или ошибка клиента. Не тратим на них вызов.
    if not key or not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
        return {"title": ""}
    # Округление до ~11 метров (4 знака): раньше было ~1 метр, и почти каждый новый пин
    # становился новым платным вызовом (0,39 ₽). Теперь соседние пины у одного подъезда
    # делят кеш. Цена ошибки — адрес может промахнуться на дом при плотной застройке;
    # в наших сёлах это не про что, а экономия — 30–50% вызовов геокодера.
    ckey = f"revgeo:v2:{lat:.4f},{lng:.4f}"
    cached = cache_get_json(ckey)
    if cached is not None:
        return cached
    if user_over_limit("geocode", user.id, settings.rate_limit_geocode_per_min):
        raise herr(429, "Слишком много запросов адресов. Подожди минуту.",
                   "Адрес һорауҙары артыҡ күп. Бер минут көт.")
    try:
        import httpx
        r = httpx.get("https://geocode-maps.yandex.ru/1.x/", params={
            # Яндексу координаты идут в порядке «долгота широта» — обратном привычному.
            "apikey": key, "geocode": f"{lng},{lat}", "format": "json",
            "results": 1, "kind": "house", "lang": "ru_RU",
        }, timeout=8)
        members = r.json()["response"]["GeoObjectCollection"]["featureMember"]
    except Exception:  # noqa: BLE001
        return {"title": ""}     # ошибку НЕ кешируем — попробуем снова в следующий раз
    title = ""
    if members:
        go = members[0].get("GeoObject", {})
        name, desc = go.get("name", ""), go.get("description", "")
        # name — «Ленина, 12», desc — «Баймак, Башкортостан». Человеку в строке заказа
        # нужен дом с улицей; город он и так знает, а строка в шторке узкая.
        title = name or desc
    result = {"title": title}
    cache_set_json(ckey, result, 86400)   # сутки, как и прямой поиск
    return result


@router.post("/voice")
async def upload_voice(request: Request, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Загрузка голосового (multipart `file` ИЛИ base64 — обратная совместимость) → media → публичный URL."""
    enforce_upload_quota(session, user.id)
    data, ext = await read_upload(request, settings.audio_ext_set, "m4a", "аудио")
    # Имя НАЧИНАЕТСЯ с id владельца — как у документов и доказательств (волна 127).
    # Удаление аккаунта ищет файлы человека именно по этому префиксу. Раньше имя было
    # просто случайным, и голосовые, которые человек записал и передумал отправлять,
    # найти по владельцу было нельзя: они переживали удаление аккаунта и лежали на диске
    # до ночной чистки — дольше срока, который обещан в законе о персональных данных.
    name = f"{user.id}_{uuid.uuid4().hex}.{ext}"
    # save() синхронный (диск/boto3.put_object) → в async-хендлере оборачиваем в threadpool,
    # иначе заливка МБ (или зависший S3) морозит event-loop воркера (все запросы+WS встают).
    await run_in_threadpool(get_storage().save, f"voice/{name}", data)
    return {"url": public_media_url(f"voice/{name}")}


@router.post("/upload/chat-photo")
async def upload_chat_photo(request: Request, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Фото для чата (multipart `file` ИЛИ base64) → публичная папка media/chat → публичный URL.
    Отдельно от документов водителя (/secure/docs): те приватны, фото чата видит собеседник."""
    enforce_upload_quota(session, user.id)
    data, ext = await read_upload(request, settings.image_ext_set, "jpg", "фото", sniff_image=True)
    name = f"{user.id}_{uuid.uuid4().hex}.{ext}"   # с id владельца — см. upload_voice (волна 127)
    await run_in_threadpool(get_storage().save, f"chat/{name}", data)   # см. upload_voice
    return {"url": public_media_url(f"chat/{name}")}


@router.get("/upload/chat-media/capabilities")
def chat_media_capabilities(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"retry_v1": chat_media_retry_enabled()}


async def _upload_chat_media_v1(
    request: Request, user: User, credentials: HTTPAuthorizationCredentials, session: Session,
    key: str, area: Literal["chat", "voice"],
):
    if not chat_media_retry_enabled():
        raise herr(409, "Повторяемая загрузка пока недоступна. Попробуй позже.",
                   "Ҡабатлап йөкләү әлегә мөмкин түгел. Һуңыраҡ ҡабатла.",
                   code="chat_media_retry_unavailable")
    validate_key(key)
    if user_over_limit("chat_media_upload", user.id, settings.rate_limit_chat_media_upload_per_min):
        raise herr(429, "Слишком много попыток загрузки. Попробуй через минуту.",
                   "Йөкләү ынтылыштары артыҡ күп. Бер минуттан ҡабатла.")
    if area == "chat":
        data, ext = await read_upload(request, settings.image_ext_set, "jpg", "фото", sniff_image=True)
    else:
        data, ext = await read_upload(request, settings.audio_ext_set, "m4a", "аудио")
    path = await run_in_threadpool(store_chat_media, session, credentials, area, key, data, ext)
    return {"url": public_media_url(path)}


@router.post("/upload/chat-photo/commands/v1")
async def upload_chat_photo_v1(
    request: Request, idempotency_key: IdempotencyKey = None,
    user: User = Depends(current_user), credentials: HTTPAuthorizationCredentials = Depends(bearer),
    session: Session = Depends(get_session),
):
    return await _upload_chat_media_v1(request, user, credentials, session, idempotency_key or "", "chat")


@router.post("/voice/commands/v1")
async def upload_voice_v1(
    request: Request, idempotency_key: IdempotencyKey = None,
    user: User = Depends(current_user), credentials: HTTPAuthorizationCredentials = Depends(bearer),
    session: Session = Depends(get_session),
):
    return await _upload_chat_media_v1(request, user, credentials, session, idempotency_key or "", "voice")


@router.post("/upload/evidence")
async def upload_evidence(request: Request, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Фото-доказательство спора (порт из pr88) → ПРИВАТНАЯ область evidence/ (не в /media!).
    На фото лица/номера/травмы — отдаёт только /secure/evidence/{name} участникам спора и админу.
    URL из ответа прикладывается к POST /incidents (evidence_urls) или /respond."""
    enforce_upload_quota(session, user.id)
    data, ext = await read_upload(request, settings.image_ext_set, "jpg", "фото", sniff_image=True)
    # Имя НАЧИНАЕТСЯ с id загрузившего — по нему сервер потом отличает «моё фото» от чужого.
    # Без этого чужое имя можно было вписать в свой спор и скачать фото с лицами и травмами
    # (аудит 2026-08-08, волна 9). Тот же приём, что у документов водителя.
    name = f"{user.id}_{uuid.uuid4().hex}.{ext}"
    await run_in_threadpool(get_storage().save, f"evidence/{name}", data)
    return {"url": secure_evidence_url(name)}
