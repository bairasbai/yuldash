# -*- coding: utf-8 -*-
"""Авто-подбор водителя для «помощь»-заявок (пассажир БЕЗ приложения).

Обычную заявку пассажир закрывает сам в приложении — выбирает отклик. Но заявку
от человека без приложения (создана по звонку / за пожилого / голосом) некому принять
в приложении: раньше это делал админ вручную в Telegram. Здесь система делает это САМА —
спустя короткую паузу (дать водителям откликнуться) берёт ЛУЧШИЙ отклик (надёжный балл
водителя за рулём, затем цена) и принимает его как приложение. Админу уходит уведомление-факт, не просьба.

Запуск (systemd-таймер раз в минуту, см. deploy/yuldash-automatch.*):
    python -m app.automatch            # реальный подбор
    python -m app.automatch --dry-run  # показать, что подобралось бы, ничего не меняя

Свойства: один процесс (без гонок между воркерами API), идемпотентно (приём заявки
атомарен, повторно её уже не взять), безопасно (только active-заявки пассажиров без
устройства — у кого есть приложение, тот выбирает сам, их не трогаем)."""
import sys
from datetime import timedelta

from sqlalchemy import or_
from sqlmodel import Session, select

from . import rideshare_disruption
from .config import settings
from .db import engine
from .models import DeviceToken, RequestResponse, RideRequest
from .request_segments import wheelchair_vehicle_unconfirmed
from .request_traveler import request_traveler_mode
from .rideshare_codriver_models import RideCodriverInvitation
from .rideshare_participation import active_codriver_commitments
from .safety_logic import may_ride_together
from .services import driver_rating, notify_admin_telegram
from .timeutil import utcnow


def _proven_rating(avg: float, count: int) -> float:
    """«Надёжный балл» за рулём (ТЗ-1, 26.09.2026): среднее, подтянутое к априорному, пока оценок мало.

    (m·C + среднее·n) / (C + n), где m — `automatch_rating_prior`, C — `automatch_rating_prior_weight`,
    n — число оценок. Одна оценка ничего не говорит о том, как человек водит: новичок с
    единственной пятёркой получает 4.58, а водитель с двадцатью оценками и средним 4.9 — 4.82.
    С ростом n балл сходится к настоящему среднему, так что хорошая подтверждённая работа
    побеждает и «стаж ради стажа»: 10 пятёрок (4.83) обходят 20 оценок со средним 4.8 (4.74).

    C = 0 — выключатель: обычное среднее, как было до ТЗ-1."""
    weight = max(int(settings.automatch_rating_prior_weight or 0), 0)
    if weight == 0:
        return avg
    return (float(settings.automatch_rating_prior) * weight + avg * count) / (weight + count)


def _rank_responses(session: Session, responses: list[RequestResponse]) -> list[RequestResponse]:
    """Лучший отклик: водитель с оценками раньше водителя без них → выше надёжный балл
    за рулём (`_proven_rating`) → ниже цена (0/неуказанная — в конец) → раньше откликнулся.

    Цену берём ту, что НА СТОЛЕ (после торга), а не первое предложение водителя: иначе сравнивали
    бы числа, от которых стороны уже отошли. Здесь это почти всегда одно и то же (авто-подбор
    работает только для пассажиров без приложения, а они торговаться не могут), но сравнение
    должно опираться на ту же цену, по которой создастся поездка."""
    from .routers.requests import price_on_table   # локальный импорт — без цикла на старте

    # Балл ВОДИТЕЛЬСКИЙ, а не общий (волна 195; та же дыра, что чинили в 194 и 186).
    # Общий балл человека складывается из всех его ролей: он и пассажир такси, и попутчик,
    # и отправитель посылок. Здесь система сажает в машину пожилого человека, который сам
    # выбрать не может, — значит и смотреть она обязана на то, как кандидат ВОДИТ, а не на
    # то, как он ведёт себя в чужом салоне. Проба: Ильдар с тремя пятёрками за рулём
    # проигрывал Рустему с четвёрками, потому что Ильдара когда-то оценили на единицу
    # как пассажира.
    #
    # Считаем один раз на водителя, а не внутри ключа сортировки: ключ зовётся многократно,
    # и каждый вызов — это поход в базу.
    ratings = {r.driver_id: driver_rating(session, r.driver_id) for r in responses}

    def rank(r: RequestResponse):
        avg, count = ratings.get(r.driver_id, (0.0, 0))
        p = price_on_table(r)
        price_rank = p if p > 0 else float("inf")
        # Без оценок — после всех, у кого они есть: «нет данных» не награждаем, хотя надёжный
        # балл пустой истории (ровно априорный) бывает выше чужого настоящего, но низкого.
        return (count == 0, -_proven_rating(avg, count), price_rank, r.id)
    return sorted(responses, key=rank)


def _best_response(session: Session, responses: list[RequestResponse]) -> RequestResponse:
    return _rank_responses(session, responses)[0]


def automatch_once(session: Session, dry_run: bool = False) -> list[tuple[int, int]]:
    """Один проход: по каждой созревшей «помощь»-заявке принять лучший отклик.
    Возвращает список (request_id, response_id) — что подобрано (или подобралось бы при dry_run)."""
    if not settings.automatch_enabled:
        return []
    from .routers.requests import _open_category_conds, accept_request_response, request_traveler_waiting
    cutoff = utcnow() - timedelta(seconds=settings.automatch_grace_sec)
    matched: list[tuple[int, int]] = []
    active = session.exec(select(RideRequest).where(RideRequest.status == "active", *_open_category_conds())).all()
    # Два справочника ОДНИМ запросом каждый, а не по два запроса на заявку.
    #
    # Раньше на каждую активную заявку уходило два похода в базу: «есть ли у пассажира
    # приложение» и «какие есть отклики». При полусотне живых заявок это сто запросов за прогон,
    # и растёт линейно вместе с городом. Оба ответа берутся одним запросом на весь список —
    # дальше обычный поиск по словарю.
    if not active:
        return []
    passenger_ids = {r.passenger_id for r in active}
    request_ids = [r.id for r in active]
    with_device = {
        t.user_id
        for t in session.exec(select(DeviceToken).where(DeviceToken.user_id.in_(passenger_ids))).all()
    }
    offers_by_request: dict[int, list] = {}
    for o in session.exec(select(RequestResponse).where(
        RequestResponse.request_id.in_(request_ids), RequestResponse.status == "offered",
    )).all():
        offers_by_request.setdefault(o.request_id, []).append(o)
    restrictions = rideshare_disruption.active_restrictions(
        session, utcnow(), {o.driver_id for offers in offers_by_request.values() for o in offers if o.ride_id is None},
    )
    offer_drivers = {offer.driver_id for offers in offers_by_request.values() for offer in offers}
    offer_rides = {offer.ride_id for offers in offers_by_request.values() for offer in offers if offer.ride_id is not None}
    commitments = session.exec(active_codriver_commitments().where(or_(
        RideCodriverInvitation.invitee_id.in_(passenger_ids | offer_drivers),
        RideCodriverInvitation.ride_id.in_(offer_rides),
    ))).all()
    committed_drivers = {commitment.invitee_id for commitment in commitments}
    rides_requiring_consent = {commitment.ride_id for commitment in commitments}
    for req in active:
        # Только пассажир БЕЗ приложения: сам принять не может → это «помощь». Есть приложение → выбирает сам.
        if req.passenger_id in with_device or wheelchair_vehicle_unconfirmed(req):
            continue
        offers = offers_by_request.get(req.id) or []
        # Отстранённого и заблокированного отсеиваем ЗДЕСЬ, а не полагаемся на отказ при приёме:
        # иначе один негодный отклик уводил бы всю заявку в except ниже, и человек без приложения
        # остался бы без машины при живых честных откликах (аудит 2026-08-12, волна 46).
        offers = [
            o for o in offers if not rideshare_disruption.blocks_offer(o, req, restrictions)
            and may_ride_together(session, req.passenger_id, o.driver_id)
        ]
        needs_traveler = request_traveler_mode(req) != "self"
        if rideshare_disruption.is_passenger_category(req.category):
            if not needs_traveler and req.passenger_id in committed_drivers:
                continue
            offers = [o for o in offers if o.driver_id not in committed_drivers and o.ride_id not in rides_requiring_consent]
        if needs_traveler:
            offers = [o for o in offers if (o.last_offer_by or "driver") == "driver"]
        if not offers:
            continue
        # Пауза: дать другим водителям откликнуться, чтобы выбрать лучшего, а не первого попавшегося.
        if min(o.created_at for o in offers) > cutoff:
            continue
        if needs_traveler:
            if not dry_run:
                for best in _rank_responses(session, offers):
                    if request_traveler_waiting(session, best.id):
                        session.rollback()
                        break
                    session.rollback()
            continue
        best = _best_response(session, offers)
        if dry_run:
            matched.append((req.id, best.id))
            continue
        try:
            accept_request_response(session, best)
        except Exception as e:  # заявка уже закрыта/ошибка — пропускаем одну, не роняем весь проход
            session.rollback()
            print(f"  заявка #{req.id}: пропуск ({type(e).__name__}: {e})")
            continue
        matched.append((req.id, best.id))
        notify_admin_telegram(
            f"🤖 Авто-подбор по заявке #{req.id}\n"
            f"{req.from_city} → {req.to_city}\n"
            f"Принят отклик #{best.id}. При желании свяжись с пассажиром и водителем."
        )
    return matched


def main():
    dry = "--dry-run" in sys.argv
    mode = "СУХОЙ ПРОГОН (ничего не меняется)" if dry else "РЕАЛЬНЫЙ подбор"
    print(f"=== Авто-подбор Юлдаш · {mode} · {utcnow().isoformat()} ===")
    if not settings.automatch_enabled:
        print("  выключено (automatch_enabled=false) — пропуск")
        return
    with Session(engine) as session:
        matched = automatch_once(session, dry_run=dry)
    verb = "подобралось бы" if dry else "подобрано"
    print(f"=== Итог: {verb} заявок — {len(matched)} ===")
    for req_id, resp_id in matched:
        print(f"  заявка #{req_id} → отклик #{resp_id}")


if __name__ == "__main__":
    main()
