"""Роутеры Юлдаша по доменам. `all_routers` — порядок подключения в main.py.

ВАЖНО: rides идёт ПОСЛЕ requests и т.п. неважно, но `/rides/{ride_id}`
объявлен в rides ПОСЛЕ статических `/rides/near`,`/rides/price_hint` — порядок
внутри файла сохранён, поэтому динамический путь не перехватывает их.
"""
from . import admin_switches, ads, antifraud, auth, bookings, meeting, carphoto, chat, command_intents, coupons, courier, debt, discovery, driver_schedule, drivers, events, family, health, incidents, instant, location, medical, notifications, parcels, payments, pickup, places, promo, referral, requests, reviews, rides, route_watch, safety, seasonal, settlements, share, stats, support, sybil, taxi, trust, waitlist, wallet, weather
from . import meeting_detour_cap, meeting_driver_refusal, meeting_joint_detour_cap, meeting_shortfall_cover, meeting_shortfall_junction
from . import detour_departure_preparation
from . import meeting_detour_fare
from . import booking_baggage_fare
from . import rideshare_roadway_pin
from . import taxi_guest
from . import ride_reschedule, rideshare_bank, rideshare_bank_owner, rideshare_bank_recipient, rideshare_codrivers, rideshare_return_plan

all_routers = [
    health.router,
    auth.router,
    admin_switches.router,
    rides.router,
    rideshare_roadway_pin.router,
    requests.router,
    bookings.router,
    booking_baggage_fare.router,
    ride_reschedule.router,
    rideshare_codrivers.router,
    rideshare_return_plan.router,
    rideshare_bank.router,
    rideshare_bank_owner.router,
    rideshare_bank_recipient.router,
    command_intents.router,
    meeting.router,   # RS-03 Б: смена места встречи
    meeting_detour_cap.router,
    meeting_detour_fare.router,
    meeting_driver_refusal.router,
    meeting_joint_detour_cap.router,
    meeting_shortfall_junction.router,
    meeting_shortfall_cover.router,
    detour_departure_preparation.router,
    drivers.router,
    driver_schedule.router,
    chat.router,
    location.router,
    discovery.router,
    family.router,
    share.router,   # публичная live-ссылка /t/{token} (B7c) — без auth, по токену
    safety.router,
    reviews.router,
    payments.router,
    ads.router,
    pickup.router,
    referral.router,
    notifications.router,
    route_watch.router,
    instant.router,
    taxi_guest.router,
    wallet.router,
    debt.router,
    taxi.router,
    settlements.router,
    waitlist.router,
    antifraud.router,   # анти-фрод (B8): admin-баны устройств
    sybil.router,       # детект накрутки доверия сговором (Sybil) — сигнал админу (Справедливость)
    incidents.router,   # инциденты: двусторонний разбор споров + лестница (Справедливость, дополняет Report)
    trust.router,       # уровни доверия (Фаза 4)
    stats.router,       # «Мой Юлдаш» — личная статистика (F18)
    medical.router,     # клиники-партнёры (F22)
    seasonal.router,    # сезонные события (F15) — баннер «на праздник»
    coupons.router,     # партнёрский слой + купоны «Скидки по пути» (M1)
    promo.router,       # промокоды и кампании (M2) — рычаг роста: именные коды блогеров/акций
    parcels.router,     # доставка посылок между сёлами (M3) — символический сбор за вещь-доставку
    courier.router,     # профиль «Курьер» (C1) — профессия + заказать курьера + купи и привези
    places.router,      # сохранённые/недавние адреса — быстрый выбор точки в форме заказа
    support.router,     # поддержка внутри приложения (тикеты) — замена ссылки в Telegram
    events.router,      # анонимная продуктовая аналитика (веб-версия) — POST /events
    carphoto.router,  # фотоконтроль машины (580-ФЗ): кадры от водителя + очередь просмотра
    weather.router,     # погода на маршруте: гололёд/метель/туман перед выездом (Open-Meteo, без ключа)

]
