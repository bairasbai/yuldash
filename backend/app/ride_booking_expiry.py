"""Close a pending request with its notification in the same transaction."""

from datetime import datetime

from sqlmodel import Session, select, update

from . import meeting_points, ride_seats
from .models import Booking, BookingStatus, Notification, Ride
from .services import send_recorded_notification, stage_notification
from .timeutil import utcnow


def _close_pending(session: Session, booking: Booking, now: datetime, reason: str) -> Notification | None:
    changed = session.execute(
        update(Booking).where(Booking.id == booking.id, Booking.status == BookingStatus.pending).values(
            status=BookingStatus.cancelled,
            cancelled_at=now,
            cancel_reason=reason,
            **meeting_points.clear_proposal_on_transition(booking),
        ).execution_options(synchronize_session=False)
    ).rowcount
    if not changed:
        return None
    if reason == "manual_booking_ride_departed":
        body_ru = "Рейс выехал до подтверждения заявки. Посмотри другие поездки."
        body_ba = "Заявка раҫланғансы рейс юлға сыҡты. Башҡа сәфәрҙәрҙе ҡара."
    else:
        body_ru = "Время ожидания ответа водителя истекло. Посмотри другие поездки."
        body_ba = "Йөрөтөүсе яуабын көтөү ваҡыты үтте. Башҡа сәфәрҙәрҙе ҡара."
    return stage_notification(
        session, booking.passenger_id, "booking",
        "Заявка закрыта", "Заявка ябылды", body_ru, body_ba,
        ref_kind="booking", ref_id=booking.id,
    )


def close_pending_at_departure(session: Session, ride: Ride, now: datetime) -> list[Notification]:
    """Старая бронь возвращает место. Новая ручная заявка не занимала место."""
    rows = session.exec(select(Booking).where(
        Booking.ride_id == ride.id, Booking.status == BookingStatus.pending,
    ).order_by(Booking.id).with_for_update()).all()
    notices = []
    release_legacy_holds = False
    for booking in rows:
        note = _close_pending(session, booking, now, "manual_booking_ride_departed")
        if note is not None:
            notices.append(note)
            release_legacy_holds |= ride_seats.holds_seat(booking)
    if release_legacy_holds:
        ride_seats.recompute(session, ride)
    return notices


def expire_due(session: Session, dry_run: bool = False) -> int:
    now = utcnow()
    rows = session.exec(select(Booking).where(
        Booking.status == BookingStatus.pending, Booking.manual_request_expires_at <= now,
    ).order_by(Booking.manual_request_expires_at, Booking.id).limit(100)
        .with_for_update(skip_locked=True, read=dry_run)).all()
    if dry_run:
        return len(rows)
    notices = []
    for booking in rows:
        note = _close_pending(session, booking, now, "manual_booking_window_closed")
        if note is not None:
            notices.append(note)
    if notices:
        session.commit()
        for note in notices:
            send_recorded_notification(session, note)
    return len(notices)
