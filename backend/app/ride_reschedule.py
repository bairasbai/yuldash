"""A rideshare booking keeps its seat while its passenger reviews a new schedule."""

from datetime import datetime, timedelta

from pydantic import BaseModel
from sqlmodel import Session, select, update

from . import meeting_points, ride_booking_policy, ride_control_call, ride_seats, ride_timetable, trip_wake
from .booking_payment import check_direct_payment_allowed
from .config import settings
from .driver_pay_settings import passenger_ride
from .errors import herr
from .models import Booking, BookingStatus, Notification, Ride, RideStatus
from .ride_stops import parse_stops
from .rideshare_participation import require_codriver_schedule_unchanged
from .services import notify_map_changed, send_recorded_notification, stage_notification
from .timeutil import utcnow
from .workday import local_now


CONSENT_THRESHOLD = timedelta(minutes=30)
DECLINED = "schedule_change_declined"
EXPIRED = "schedule_change_expired"
FREE_CANCEL_REASONS = (DECLINED, EXPIRED)
LIVE = (BookingStatus.pending, BookingStatus.confirmed)


class OfferOut(BaseModel):
    version: int
    agreed_depart_at: datetime
    new_depart_at: datetime
    new_pickup_at: datetime
    reply_until: datetime
    holds_seat: bool


def lock_sqlite_ride(session: Session, ride_id: int) -> None:
    # SQLite ignores SELECT FOR UPDATE. Get the writer lock before reading live offers.
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(Ride).where(Ride.id == ride_id).values(terms_version=Ride.terms_version))


def can_propose(ride: Ride) -> bool:
    return (settings.rideshare_schedule_change_enabled and ride.status == RideStatus.active
            and ride.actual_departed_at is None and passenger_ride(ride))


def pending(booking: Booking) -> bool:
    return booking.status in LIVE and booking.schedule_offer_state == "pending"


def require_answer(booking: Booking) -> None:
    if pending(booking):
        raise herr(409, "Пассажир ещё не согласился на новое время.",
                   "Юлсы яңы ваҡытҡа әле ризалашманы.", code="schedule_change_pending")


def offer_payload(booking: Booking) -> OfferOut | None:
    if not pending(booking):
        return None
    return OfferOut(
        version=booking.schedule_offer_version,
        agreed_depart_at=booking.schedule_agreed_depart_at,
        new_depart_at=booking.schedule_offer_depart_at,
        new_pickup_at=booking.schedule_offer_pickup_at,
        reply_until=_reply_until(booking),
        holds_seat=ride_seats.holds_seat(booking),
    )


def _reply_until(booking: Booking) -> datetime:
    if booking.status == BookingStatus.pending and booking.manual_request_expires_at is not None:
        return min(booking.schedule_offer_pickup_at, booking.manual_request_expires_at)
    return booking.schedule_offer_pickup_at


def pickup_time(ride: Ride, departure: datetime, pickup: str | None, offsets: list[int]) -> datetime:
    if not pickup or pickup == ride.from_city:
        return departure
    stops = parse_stops(ride)
    if pickup not in stops or len(offsets) != len(stops):
        raise herr(409, "Укажи время посадки на каждой остановке.",
                   "Һәр туҡталышта ултырыу ваҡытын күрһәт.", code="schedule_change_stop_time_required")
    return departure + timedelta(minutes=offsets[stops.index(pickup)])


def _notice(session: Session, booking: Booking, new_departure: datetime, *, answer_required: bool) -> Notification:
    local = local_now(new_departure).strftime("%d.%m %H:%M")
    if answer_required:
        return stage_notification(
            session, booking.passenger_id, "ride_reschedule",
            "Выезд перенесён", "Сығыу ваҡыты үҙгәрҙе",
            f"Новое время выезда {local} по Уфе. Открой бронь, чтобы согласиться или отменить бесплатно.",
            f"Яңы сығыу ваҡыты Өфө буйынса {local}. Ризалашыу йәки бушлай кире алыу өсөн бронде ас.",
            ref_kind="booking", ref_id=booking.id,
        )
    return stage_notification(
        session, booking.passenger_id, "booking", "Время выезда обновлено", "Сығыу ваҡыты яңыртылды",
        f"Новое время выезда {local} по Уфе. Проверь время посадки в брони.",
        f"Яңы сығыу ваҡыты Өфө буйынса {local}. Брондә ултырыу ваҡытын тикшер.",
        ref_kind="booking", ref_id=booking.id,
    )


def propose(session: Session, ride: Ride, depart_at: datetime, minutes: list[int] | None,
            expected_version: int, now: datetime) -> list[Notification]:
    if not can_propose(ride):
        raise herr(409, "Сейчас перенести выезд нельзя.", "Сығыу ваҡытын хәҙер үҙгәртеп булмай.",
                   code="schedule_change_unavailable")
    saved_offsets = ride_timetable.boarding_minutes(ride)
    if depart_at == ride.depart_at and (minutes is None or minutes == saved_offsets):
        return []   # retry after the first answer was lost
    if ride.terms_version != expected_version:
        raise herr(409, "Условия рейса изменились. Обнови карточку.", "Рейс шарттары үҙгәрҙе. Карточканы яңырт.",
                   code="ride_terms_changed")
    require_codriver_schedule_unchanged(session, ride.id)
    if depart_at <= now or depart_at == ride.depart_at:
        raise herr(400, "Укажи новое время выезда в будущем.", "Киләсәктәге яңы сығыу ваҡытын күрһәт.",
                   code="schedule_change_departure_invalid")
    rows = session.exec(select(Booking).where(
        Booking.ride_id == ride.id, Booking.status.in_((*LIVE, BookingStatus.onboard)),
    ).order_by(Booking.id).with_for_update().execution_options(populate_existing=True)).all()
    if any(row.status == BookingStatus.onboard for row in rows):
        raise herr(409, "Посадка уже отмечена. Перенести выезд нельзя.",
                   "Ултырыу билдәләнгән инде. Сығыу ваҡытын үҙгәртеп булмай.", code="schedule_change_already_boarded")
    for booking in rows:
        ride_booking_policy.require_unchanged_roadway_pin(booking)
    if saved_offsets and minutes is not None and minutes != saved_offsets:
        raise herr(409, "При переносе сохраняется время в пути между остановками.",
                   "Ваҡыт үҙгәргәндә туҡталыштар араһындағы юл ваҡыты һаҡлана.", code="schedule_change_offsets_fixed")
    offsets = saved_offsets if minutes is None else minutes
    old_departure = ride.depart_at
    ride.depart_at = depart_at
    if minutes is not None:
        ride.stop_boarding_minutes_json = ride_timetable.encode(ride, offsets)
    else:
        ride_timetable.encode(ride, offsets)  # проверяем перенос прежних смещений на новую дату
    if not ride_seats.write_terms(session, ride, ride_seats.occupancy_snapshot(session, ride)):
        raise herr(409, "Условия рейса изменились. Обнови карточку.", "Рейс шарттары үҙгәрҙе. Карточканы яңырт.",
                   code="ride_terms_changed")
    notices = []
    for booking in rows:
        pickup_at = pickup_time(ride, depart_at, booking.pickup_stop, offsets)
        ride_control_call.require_no_review(booking)
        anchor = booking.schedule_agreed_depart_at or old_departure
        answer_required = pending(booking) or abs(depart_at - anchor) > CONSENT_THRESHOLD
        if answer_required and not pending(booking):
            booking.schedule_agreed_pickup_at = ride_timetable.confirmed_pickup_time(
                ride, old_departure, booking.pickup_stop, saved_offsets,
            )
        booking.schedule_agreed_depart_at = anchor
        # Старые отметки прибытия относились к прежнему расписанию.
        booking.driver_phase = ""
        booking.arriving_at = None
        booking.arrival_verified = False
        booking.control_call_at = None
        booking.control_call_epoch += 1
        if booking.manual_request_expires_at is not None and booking.status == BookingStatus.pending:
            booking.manual_request_expires_at = min(booking.manual_request_expires_at, pickup_at - timedelta(minutes=10))
        if answer_required:
            check_direct_payment_allowed(session, booking.id)
            booking.schedule_offer_version = ride.terms_version
            booking.schedule_offer_depart_at = depart_at
            booking.schedule_offer_pickup_at = pickup_at
            booking.schedule_offer_state = "pending"
        session.add(booking)
        notices.append(_notice(session, booking, depart_at, answer_required=answer_required))
    session.add(ride)
    return notices


def _cancel(session: Session, booking: Booking, now: datetime, reason: str) -> Notification:
    booking.status = BookingStatus.cancelled
    booking.cancelled_at = now
    booking.cancelled_by = booking.passenger_id if reason == DECLINED else None
    booking.cancel_reason = reason
    booking.no_show = False
    booking.schedule_offer_state = "declined" if reason == DECLINED else "expired"
    for field, value in meeting_points.clear_proposal_on_transition(booking).items():
        setattr(booking, field, value)
    session.add(booking)
    return stage_notification(
        session, booking.passenger_id, "booking", "Бронь закрыта без штрафа", "Бронь штрафһыҙ ябылды",
        "Бронь закрыта после изменения времени выезда.", "Сығыу ваҡыты үҙгәргәндән һуң бронь ябылды.",
        ref_kind="booking", ref_id=booking.id,
    )


def answer(session: Session, booking: Booking, ride: Ride, version: int, accept: bool,
           now: datetime) -> list[Notification]:
    if booking.schedule_offer_version != version:
        raise herr(409, "Предложение изменилось. Обнови бронь.", "Тәҡдим үҙгәрҙе. Бронде яңырт.",
                   code="schedule_change_stale")
    if booking.schedule_offer_state in (("accepted" if accept else "declined"), "expired"):
        return []
    if not pending(booking) or ride.status != RideStatus.active:
        raise herr(409, "На это предложение уже нельзя ответить.", "Был тәҡдимгә яуап биреп булмай инде.",
                   code="schedule_change_closed")
    if now >= _reply_until(booking):
        notice = _cancel(session, booking, now, EXPIRED)
    elif not accept:
        notice = _cancel(session, booking, now, DECLINED)
    else:
        booking.schedule_agreed_depart_at = booking.schedule_offer_depart_at
        booking.schedule_agreed_pickup_at = booking.schedule_offer_pickup_at
        booking.schedule_offer_state = "accepted"
        session.add(booking)
        return [stage_notification(
            session, ride.driver_id, "booking", "Новое время подтверждено", "Яңы ваҡыт раҫланды",
            "Пассажир согласился с переносом.", "Юлсы яңы ваҡытҡа ризалашты.",
            ref_kind="booking", ref_id=booking.id,
        )]
    ride_seats.recompute(session, ride)
    return [notice]


def expire_bookings(session: Session, ride: Ride, rows: list[Booking], now: datetime) -> list[Notification]:
    notices = [_cancel(session, booking, now, EXPIRED) for booking in rows
               if pending(booking) and booking.schedule_offer_pickup_at <= now]
    if notices:
        ride_seats.recompute(session, ride)
    return notices


def deliver(session: Session, notices: list[Notification]) -> None:
    for note in notices:
        trip_wake.poke(note.ref_id)
        send_recorded_notification(session, note, urgent=note.type == "ride_reschedule")
    if notices:
        notify_map_changed()


def expire_due(session: Session, dry_run: bool = False) -> int:
    now = utcnow()
    due = (Booking.status.in_(LIVE), Booking.schedule_offer_state == "pending", Booking.schedule_offer_pickup_at <= now)
    ride_ids = list(session.exec(select(Booking.ride_id).where(*due).distinct().order_by(Booking.ride_id).limit(100)).all())
    if dry_run:
        return len(session.exec(select(Booking.id).where(*due, Booking.ride_id.in_(ride_ids))).all())
    notices = []
    for ride_id in ride_ids:
        lock_sqlite_ride(session, ride_id)
        ride = session.exec(select(Ride).where(Ride.id == ride_id)
                            .with_for_update(skip_locked=True).execution_options(populate_existing=True)).first()
        if ride is None:
            continue
        rows = session.exec(select(Booking).where(*due, Booking.ride_id == ride.id).order_by(Booking.id)
                            .with_for_update().execution_options(populate_existing=True)).all()
        notices.extend(expire_bookings(session, ride, rows, now))
    if notices:
        session.commit()
        deliver(session, notices)
    return len(notices)
