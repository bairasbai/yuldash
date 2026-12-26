"""Кого пускать в выдачу — ОДНО место на все двери (поездки и заявки).

Зачем отдельный модуль. Правило «этого водителя человеку не показывать» родилось в ленте
`GET /rides` и там же и осталось: четыре фильтра лежали приватными функциями внутри роутера
попуток. Пока дверь была одна, это работало. Потом дверей стало больше, и каждая новая
открывалась без фильтров — не по злому умыслу, а потому что правило было не видно со стороны.

Что нашла проверка (аудит 2026-08-08, волна 71). Пассажирка заблокировала водителя — в ленте
он исчез, обещание кнопки выполнено. Но ровно та же поездка приходила к ней двумя другими
путями: подбор под её заявку (`GET /match/rides`) и витрина поездок к клинике
(`GET /medical-partners/{id}/rides`). Второй путь тяжелее первого: человек едет в больницу,
он уязвим, и именно там ему предлагают сесть в машину к тому, от кого он прятался.

Поэтому фильтры переехали сюда, а роутеры зовут `visible_rides` — одну функцию. Новая ручка,
которая отдаёт поездки, теперь либо зовёт её, либо явно объясняет, почему нет.

Порядок фильтров важен: сначала убираем поездки целиком (блокировка, пауза, «только для
своих»), потом у оставшихся стираем медицинскую связку для анонима. Обратный порядок сделал
бы лишнюю работу над строками, которые всё равно уйдут.

Заявки пассажиров (волна 72) живут по тому же правилу и берут его отсюда же —
`hidden_author_ids`. Витрин у заявок две, и расходились они ровно так же: лента водителя
про паузу знала, а «заявки рядом» — нет.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from sqlmodel import Session, select

from .models import RideCategory, User
from .ride_control_call import review_hides_trip
from .rideshare_codriver_views import apply_crew_cards, market_crew_cards
from .rideshare_pilot_route import active_policy
from .safety_logic import suspended_user_ids
from .services import blocked_user_ids
from .trust_service import INSIDER_LEVEL, trust_level


def _f(r, key, default=None):
    """Поле у RideOut (свежий ответ) или у dict (значение из кеша) — одинаково."""
    return r[key] if isinstance(r, dict) else getattr(r, key, default)


def hide_blocked(items, user: Optional[User], session: Session):
    """Прячем из выдачи поездки заблокированных водителей (в обе стороны). Аноним → без фильтра.
    items — список RideOut (свежие) или dict (из кеша/near); оба содержат driver_id."""
    if user is None:
        return items
    blocked = blocked_user_ids(session, user.id)
    if not blocked:
        return items
    return [r for r in items if _f(r, "driver_id") not in blocked]


def hide_suspended(items, user: Optional[User], session: Session):
    """Прячем поездки водителей, которые сейчас на паузе за нарушения.

    Не про безопасность — про честность выдачи. Везти такой водитель уже не может: подтвердить
    бронь и принять цену ему закрыто (аудит 2026-08-08, волна 9). Но поездка продолжала висеть
    в ленте, пассажир её бронировал и ждал подтверждения, которого не будет. Время человека
    тратилось зря, а водитель выглядел как «не отвечает».

    СВОЮ поездку водитель видит всегда — иначе он решит, что объявление пропало, и опубликует
    заново. Тот же приём, что в `hide_trusted_only`.

    Цена запроса: ОДИН select на всю страницу (приостановленных единицы), а не проверка на
    каждого водителя — это горячая ручка, N запросов тут недопустимы. Пустой набор → выходим
    сразу, обычный случай не платит ничего.
    """
    ids = suspended_user_ids(session)
    if not ids:
        return items
    uid = user.id if user is not None else None
    return [r for r in items if _f(r, "driver_id") not in ids or _f(r, "driver_id") == uid]


def hide_trusted_only(items, user: Optional[User], session: Session, *, refresh_trust: bool = True):
    """Прячем поездки «только для своих» (only_trusted) от всех, кто НЕ L3.
    Аноним и L0–L2 их не видят; свой водитель видит СВОЮ поездку всегда.
    items — RideOut (свежие) или dict (кеш/near); оба содержат only_trusted + driver_id."""
    # Вычисляем уровень зрителя один раз (не в цикле).
    level = trust_level(session, user, refresh=refresh_trust) if user is not None else 0
    if level >= INSIDER_LEVEL:
        return items
    uid = user.id if user is not None else None
    return [r for r in items if not _f(r, "only_trusted") or _f(r, "driver_id") == uid]


def hide_health_hint(items, user: Optional[User]):
    """Анониму не показываем, что поездка едет в конкретную клинику.

    «Кто и когда едет в такую-то больницу» — вывод о здоровье, а не просто маршрут. Ручка
    `/medical-partners/{id}/rides` это уже понимает и требует входа. Но та же связка спокойно
    уезжала во вторую дверь: `GET /rides` без токена отдавал `partner_id` и `category=hospital`
    вместе с именем водителя и временем выезда (аудит 2026-08-08, волна 22). Барьер входа
    отсекает поисковики и массовый сбор — ровно то, ради чего он поставлен в medical.py.

    Саму поездку не прячем: человеку без входа она видна как обычная «Баймак → Уфа»,
    и по ссылке карточка открывается. Убираем только связку с клиникой. Свою поездку
    водитель видит целиком — как и в соседних фильтрах.
    """
    if user is not None:
        return items
    out = []
    for r in items:
        hospital = _f(r, "category") in (RideCategory.hospital, "hospital")
        if not hospital and not _f(r, "partner_id"):
            out.append(r)
            continue
        patch = {"partner_id": None, "category": RideCategory.regular}
        if isinstance(r, dict):
            r = {**r, **{"partner_id": None, "category": RideCategory.regular.value}}
        else:
            r = r.model_copy(update=patch)
        out.append(r)
    return out


def visible_rides(
    items, user: Optional[User], session: Session, *, crew_cards=None, women_only=False, refresh_trust: bool = True,
):
    """Все четыре фильтра разом — то, что человек имеет право увидеть.

    Любая ручка, отдающая список поездок, зовёт ЭТО, а не отдельные фильтры: набор правил
    со временем растёт, и собирать цепочку заново в каждом роутере — способ снова забыть один
    из них (так и вышло с подбором под заявку и витриной клиники, волна 71).
    """
    out = hide_blocked(items, user, session)
    out = hide_suspended(out, user, session)
    out = hide_trusted_only(out, user, session, refresh_trust=refresh_trust)
    if crew_cards is None:
        ride_ids = [_f(item, "id") for item in out]
        crew_cards = market_crew_cards(session, user.id if user is not None else None, ride_ids, women_only=women_only)
    return hide_health_hint(apply_crew_cards(out, crew_cards), user)


def may_see_ride_by_id(ride, user: Optional[User], session: Session) -> bool:
    """Видна ли ОДНА поездка по прямому номеру (волна 119).

    Живую поездку видят все — это витрина: по ней человек и находит попутку. А вот историю
    (отменённые и завершённые рейсы) — только те, кто в ней участвовал.

    Зачем. Номера поездок идут подряд, и без этого правила посторонний перебирал их и собирал
    архив передвижений любого водителя за месяцы: дата, час, маршрут, комментарий вроде
    «забираю у школы», имя, машина. От анонимного перебора мы прячем закрытые поездки
    и точные координаты заявок — а тут отдавали больше и бесплатно. Соседняя публичная
    страница `/r/{id}` закрыта так же (волна 112).

    Участник — водитель или тот, у кого есть бронь на этот рейс (включая отменённую: человеку
    нужны и своя история, и квитанция).
    """
    from .features import ride_market_visible
    from .models import Booking, RideStatus

    if ride.status == RideStatus.active and ride_market_visible(ride.category):
        pilot = active_policy()
        if pilot is None or pilot.allows_route(ride):
            return True
    if user is None:
        return False
    if ride.driver_id == user.id:
        return True
    свой = session.exec(select(Booking.id).where(
        Booking.ride_id == ride.id, Booking.passenger_id == user.id,
    ).limit(1)).first()
    return свой is not None


def is_ride_insider(ride, user: Optional[User], session: Session) -> bool:
    """Свой ли человек в этой поездке: водитель или пассажир с живой бронью.

    Отличается от `may_see_ride_by_id` намеренно. Тот отвечает «показывать ли карточку вообще»
    (живую поездку видят все — это витрина). Этот отвечает «показывать ли то, что сказано
    для СВОИХ»: комментарий водителя с ориентиром у дома и его телефоном.

    Отменённая бронь сюда не входит: человек передумал ехать, и адрес водителя ему больше
    не нужен — а вот собрать чужие адреса, забронировав и сразу отменив, было бы слишком легко.

    Неподтверждённая («ожидает») — тоже (приёмка волны 1, 16.10.2026): водитель её ещё не
    видел, а точку встречи, телефон и госномер приложение раскрывает только после
    подтверждения (`booking_contacts_open`). Иначе «забронировал и жду» открывало тот же
    адрес и телефон, что прятали за подтверждением.
    """
    from .models import Booking, BookingStatus

    if user is None:
        return False
    if ride.driver_id == user.id:
        return True
    живая = session.exec(select(Booking.id).where(
        Booking.ride_id == ride.id,
        Booking.passenger_id == user.id,
        Booking.status.in_([BookingStatus.confirmed, BookingStatus.onboard, BookingStatus.done]),
    ).limit(1)).first()
    return живая is not None


def visible_schedules(items, user: Optional[User], session: Session):
    """Регулярные маршруты водителя — по тем же правилам, что и поездки (волна 113).

    Расписание отдавалось всем и всегда: маршрут, дни недели, время выезда и комментарий,
    куда водители пишут ориентиры («забираю у школы»). По номеру водителя, без входа — а номера
    идут подряд. Получался готовый ответ на вопрос «где искать этого человека по вторникам
    в восемь утра», причём в удобном виде: не отдельные поездки, а недельный график.

    Хуже всего было с блокировкой. Женщина-водитель закрывалась от навязчивого пассажира —
    и он по-прежнему открывал её расписание. Кнопка «заблокировать» обещает больше, чем делала.

    Пауза «Справедливости» тоже сюда: снятого с линии не рекламируем — он всё равно не повезёт.

    Анониму расписание остаётся видно: это витрина продукта, по ней люди и находят попутку.
    """
    out = hide_blocked(items, user, session)
    return hide_suspended(out, user, session)


def hidden_author_ids(session: Session, user: Optional[User]) -> set[int]:
    """Чьи объявления этому человеку показывать нельзя — ОДНО множество на все витрины.

    Два повода, и оба уже приняты в проекте:

    * **блокировка** (в обе стороны) — обещание кнопки «заблокировать»;
    * **пауза «Справедливости» (§2)** — принять отклик такому человеку закрыто (волна 9),
      значит объявление живое только на вид: водитель поторгуется впустую, а пассажир
      будет ждать ответа, которого не будет.

    Зачем множеством, а не проверкой по одному: витрины отдают до 200 строк за раз, и
    запрос на каждого автора превратил бы горячую ленту в сотни обращений к базе.

    Аноним → пустое множество: блокировок у него нет, а паузу без входа мы и раньше
    не скрывали (объявление не опасно само по себе, оно просто не доведёт до сделки).
    """
    if user is None:
        return set()
    return set(blocked_user_ids(session, user.id)) | set(suspended_user_ids(session))


def visible_parcels(rows, user: Optional[User], session: Session):
    """Посылки, которые человеку можно показать. Обе ленты доставки зовут ЭТО.

    Повод один — блокировка (в обе стороны). Пауза §2 сюда НЕ входит намеренно: отправителю
    на паузе новую посылку создать нельзя, но старую взять и довезти можно — сделке она
    не мешает, в отличие от заявки, где нужен ответный клик наказанного.

    Зачем прятать, если приём и так закрыт. Отказ при попытке взять посылку — обязательная
    защита, но человеку незачем и видеть в ленте того, с кем он не хочет пересекаться: иначе
    он жмёт «Взять» и получает необъяснимый отказ. Обычная лента («по пути») это понимала,
    а профессиональная витрина курьеров — нет: там фильтра не было вовсе, и курьер раз за
    разом упирался в 403 (аудит 2026-08-08, волна 73).
    """
    if user is None:
        return rows
    blocked = blocked_user_ids(session, user.id)
    if not blocked:
        return rows
    return [p for p in rows if _f(p, "sender_id") not in blocked]


def may_be_notified(session: Session, watcher_id: int, author_id: int,
                    only_trusted: bool, blocked_ids: set[int]) -> bool:
    """Можно ли рассказать этому караульщику о новой поездке/заявке.

    Уведомление — такая же витрина, как лента, только приходит само. Правила те же:

    * **блокировка** — человек, от которого прячутся, не должен узнавать, что тот собрался
      ехать, когда и куда. Само оповещение выдаёт это раньше любой карточки;
    * **«только для своих»** — заявку с этой пометкой видит лишь круг доверия (L3). В ленте
      она скрыта, а пуш о ней раньше уходил кому угодно, кто караулит направление.

    Появилось из-за расхождения (аудит 2026-08-08, волна 77): оповещение о ПОЕЗДКЕ оба
    правила знало, а зеркальное оповещение о ЗАЯВКЕ — ни одного, хотя в его описании
    было написано «те же правила». Теперь правило одно и лежит здесь.

    `blocked_ids` считается ОДИН раз на всю рассылку (караулящих сотни, запрос на каждого
    превратил бы публикацию поездки в лавину обращений к базе).
    """
    if watcher_id in blocked_ids:
        return False
    if only_trusted:
        watcher = session.get(User, watcher_id)
        if trust_level(session, watcher) < INSIDER_LEVEL:
            return False
    return True


# Сколько строк максимум отдаём в одной витрине.
#
# У ленты поездок потолок стоял с самого начала и был подписан «Потолок всегда»: без него
# один запрос вытягивал всю базу — сервер собирал тысячи строк в память, телефон их разбирал,
# а человек в лучшем случае долистывал до сотой. Соседние витрины — поездки к клинике, посылки
# «по пути», заказы проф-курьеров — этого потолка не получили (аудит 2026-08-08, волна 89).
#
# Пока объявлений мало, разницы не видно. Она появится ровно тогда, когда сервис вырастет,
# и проявится хуже всего у тех, у кого слабый телефон и дорогой интернет, — то есть у наших.
FEED_MAX = 200


# Сколько телефон второй стороны остаётся видимым после поездки — ОДНО правило на попутку.
#
# У такси такое окно есть с аудита 2026-08-07 (`instant_service.phones_open`, 48 часов) с прямым
# доводом: «водитель вечно видел имя и номер пассажирки, которую вёз год назад». У попутки —
# самого старого сценария сервиса — окна не было вовсе (аудит 2026-08-08, волна 144). Проверено
# пробой: поездка 400 дней назад, а телефон водителя открыт как в день выезда.
#
# В райцентре, где все друг друга знают, это не строчка в базе: один раз проехал — номер
# человека остался у тебя навсегда.
#
# Срок берём тот же, что у чата после поездки (`chat_after_trip_hours`): держать два разных
# окна для связи по одной поездке — значит однажды их рассинхронизировать.
def booking_contacts_open(booking, ride, now=None) -> bool:
    """Открыт ли ПРЯМО СЕЙЧАС телефон второй стороны по этой брони."""
    from .timeutil import utcnow

    статус = booking.status.value if hasattr(booking.status, "value") else booking.status
    if review_hides_trip(booking, ride) or статус not in ("confirmed", "onboard", "done"):
        return False
    if статус != "done":
        return True                     # едем прямо сейчас — связь нужна
    до = completed_booking_contacts_deadline(booking, ride)
    return до is None or (now or utcnow()) <= до


def completed_booking_contacts_deadline(booking, ride):
    """Серверная граница окна связи после поездки, включая поиск забытой вещи."""
    from .config import settings

    if ride is None or ride.depart_at is None:
        return None
    до = ride.depart_at + timedelta(hours=settings.chat_after_trip_hours)
    поиск = getattr(booking, "lost_item_until", None)
    return max(до, поиск) if поиск is not None else до


# «Сообщить о проблеме» пассажира — 6 часов (приёмка PR174; от отмены в пути — решение 23.10.2026).
# Живёт здесь, а не в `routers/bookings.py`: этим же окном держится удаление аккаунта водителя после
# отмены в пути (`account.guard_can_delete`, решение 24.10.2026), а модуль броней тянуть туда незачем.
PROBLEM_REPORT_WINDOW = timedelta(hours=6)


def cancelled_in_transit(booking) -> bool:
    """Бронь отменили, когда пассажир уже был в машине (решение 23.10.2026).

    Посадку отмечает водитель (`onboard_at`), «Отменить» в первые минуты её снимает (`onboard_at=None`),
    а отмена брони или поездки её не трогает. Пассажир «в пути» отменить не может
    (`bookings._onboard_cancel_refusal`) — значит, отменил водитель или администратор.
    Тогда пассажир, возможно, стоит на трассе: близким и SOS нельзя говорить «поездка завершена»."""
    статус = booking.status.value if hasattr(booking.status, "value") else booking.status
    return (статус == "cancelled" and getattr(booking, "onboard_at", None) is not None
            and getattr(booking, "cancelled_by", None) != booking.passenger_id)


def transit_cancel_car_open(booking, now=None) -> bool:
    """Госномер и цвет машины пассажиру после отмены в пути (решение 23.10.2026): для SOS, разбора
    и заявления. Окно то же, что у связи после поездки (`chat_after_trip_hours`), только от момента
    отмены: через год это уже не помощь на трассе, а архив чужой машины (приёмка PR205)."""
    from datetime import timedelta

    from .config import settings
    from .timeutil import utcnow

    if not cancelled_in_transit(booking):
        return False
    когда = getattr(booking, "cancelled_at", None)
    if когда is None:
        return False
    return (now or utcnow()) <= когда + timedelta(hours=settings.chat_after_trip_hours)


# За сколько до выезда точка на карте открывается сама, даже если водитель ещё не нажал
# «выехал». Час — чтобы пассажир видел, что машина собирается, а мама — что поездка близко.
LIVE_GEO_LEAD_HOURS = 1


def trip_is_live(booking, ride, now=None) -> bool:
    """Пора ли передавать живую точку на карте по этой брони — обеим сторонам и близким.

    Подтверждённая бронь — это договорённость, а не поездка. Раньше канал координат открывался
    сразу после «подтвердить»: водитель открывал сообщение пассажира за три дня до выезда, и его
    точка — чаще всего дом — уходила пассажиру и маме пассажира по ссылке (проверка безопасности
    волны 1, 16.10.2026). Теперь точка идёт, когда поездка правда началась: пассажир сел, водитель
    отметил «выехал/подъезжаю» или до выезда меньше `LIVE_GEO_LEAD_HOURS`.
    """
    from datetime import timedelta

    from .timeutil import utcnow

    if booking is None or ride is None or review_hides_trip(booking, ride):
        return False
    статус = booking.status.value if hasattr(booking.status, "value") else booking.status
    if статус == "onboard":
        return True
    if статус != "confirmed":
        return False
    сейчас = now or utcnow()
    # Бронь на ОСТАНОВКЕ по пути (18.10.2026, P3 и P2-А второй проверки безопасности): точка
    # открывается позже — когда машина могла доехать до остановки, или по «Подъезжаю» этой брони;
    # «Выехал» её не открывает (водитель выехал из дома за час до неё). Не села к сроку «Не пришёл»
    # + 15 минут — до посадки точка больше не идёт (`bookings.stop_live_window`).
    окно = _stop_window(booking, ride)
    if окно is not None:
        с, до = окно
        if до is not None and сейчас >= до:
            return False
        return getattr(booking, "arriving_at", None) is not None or сейчас >= с
    if (getattr(booking, "driver_phase", "") or "") in ("departed", "arriving"):
        return True
    return ride.depart_at is not None and сейчас >= ride.depart_at - timedelta(hours=LIVE_GEO_LEAD_HOURS)


def _stop_window(booking, ride):
    """Окно точки для брони на остановке или None (не на остановке — обычные правила)."""
    if not getattr(booking, "pickup_stop", None):
        return None                       # начало маршрута / не указано — справочник не нужен
    from .routers.bookings import stop_live_window   # лениво: роутер тянет этот модуль при импорте
    return stop_live_window(ride, booking)


def pre_boarding_until(booking, ride):
    """До какого момента пассажир, который ещё НЕ сел, видит машину не по своему каналу (24.10.2026).

    Решение задачи «машину видят все пассажиры рейса» (проверка безопасности, находка 1, вариант «а»).
    Машину брони B показывают и тогда, когда водитель открыл поездку ДРУГОЙ брони (`location.
    driver_point_for_booking`). У брони в начале маршрута окно до посадки не закрывалось никогда:
    Бота не вышла, «Не пришёл» никто не нажал — и она часами видела, у каких домов машина высаживает
    других. У брони на остановке такой срок уже есть (`bookings.stop_live_window`, S1), здесь — тот же
    для остальных: срок «Не пришёл» (`max(выезд, первое «Подъезжаю»)` + NO_SHOW_WAIT) + LIVE_AFTER_NO_SHOW.

    «Выезд» — `Ride.depart_at`: времени нажатия «Выехал» в базе нет. `arriving_at` пишется только
    первым «Подъезжаю», повтор срок не двигает. На границе — уже закрыто (`now >= срок`).

    None — срока нет: бронь «в пути» (человек в машине), не подтверждена (её и так не пускают), на
    остановке (окно закрывает `trip_is_live`, с учётом пути до неё) или у поездки нет выезда."""
    статус = booking.status.value if hasattr(booking.status, "value") else booking.status
    if статус != "confirmed" or ride is None or ride.depart_at is None:
        return None
    if _stop_window(booking, ride) is not None:
        return None
    from .routers.bookings import LIVE_AFTER_NO_SHOW, NO_SHOW_WAIT   # лениво, как в `_stop_window`
    подъезжаю = getattr(booking, "arriving_at", None)
    отсчёт = max(ride.depart_at, подъезжаю) if подъезжаю is not None else ride.depart_at
    return отсчёт + NO_SHOW_WAIT + LIVE_AFTER_NO_SHOW


def ride_started(session, ride) -> bool:
    """Машина правда поехала: по какой-то брони рейса водитель нажал «Выехал»/«Подъезжаю» или отметил
    посадку (приёмка PR179, P2-2).

    «Выехал» — про машину, а не про бронь: водитель жмёт его на экране ОДНОЙ брони. Считаются:
    * посадка с временем (`onboard_at`) — в любом статусе: высаженные («done») и отменённые в пути
      тоже ехали в этой машине; «Отменить» посадку время стирает — и признак уходит;
    * «в пути» без времени (старый «Я сел» пассажира);
    * «Выехал»/«Подъезжаю» — ТОЛЬКО у живой брони (подтверждена или «в пути»): сервер принимает
      «Выехал» и по брони, которую ещё не подтвердили, а у отменённой и с неявкой фаза остаётся
      (проверка безопасности, находка 5)."""
    if ride is None or ride.id is None:
        return False
    from sqlalchemy import and_, or_
    from sqlmodel import select

    from .models import Booking, BookingStatus
    живые = (BookingStatus.confirmed, BookingStatus.onboard)
    return session.exec(select(Booking.id).where(
        Booking.ride_id == ride.id,
        or_(
            Booking.onboard_at.is_not(None),  # type: ignore[union-attr]
            Booking.status == BookingStatus.onboard,
            and_(Booking.status.in_(живые),  # type: ignore[attr-defined]
                 Booking.driver_phase.in_(("departed", "arriving"))),  # type: ignore[attr-defined]
        ),
    ).limit(1)).first() is not None


def family_car_open(session, booking, ride, now=None) -> bool:
    """Показывать ли машину близким по ссылке «Поделиться поездкой» (приёмка PR179, P2-2).

    Поверх `trip_is_live` — никогда не шире его. С пульсом стоянки (45 с) стоящая машина, чаще всего у
    дома водителя, висела у мамы пассажира весь час до выезда, когда никто ещё никуда не ехал, и после
    несостоявшегося выезда — до ночной уборки. Теперь:
    * пассажир «в пути» — машина видна, как раньше (блокировки решает `driver_point_for_booking`);
    * до посадки — только когда машина поехала (`ride_started`) и не позже срока до посадки
      (`pre_boarding_until`; у брони на остановке — её окно в `trip_is_live`).

    В приложении пассажира срок `pre_boarding_until` сужает только точки через чужие брони и ключ
    рейса (`location.driver_point_for_booking`); пересылка по своему каналу брони и SOS — как были."""
    if not trip_is_live(booking, ride, now):
        return False
    статус = booking.status.value if hasattr(booking.status, "value") else booking.status
    if статус == "onboard":
        return True
    if not ride_started(session, ride):
        return False
    до = pre_boarding_until(booking, ride)
    if до is None:
        return True
    from .timeutil import utcnow
    return (now or utcnow()) < до
