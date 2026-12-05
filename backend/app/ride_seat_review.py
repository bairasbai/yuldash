"""Review the available seats shortly before a rideshare departure."""

from datetime import datetime, timedelta

from sqlalchemy import or_
from sqlmodel import Session, select, update

from .config import settings
from .errors import herr
from .models import Ride, RideCategory, RideStatus
from .schemas import RideSeatReviewOut
from .services import send_recorded_notification, stage_notification
from .timeutil import utcnow


REVIEW_WINDOW = timedelta(hours=2)
REMINDER_LIMIT = 25


def change_departure(ride: Ride, depart_at: datetime) -> None:
    if depart_at == ride.depart_at:
        return
    # A reminder already acted on must not suppress a new review if the
    # schedule later returns to this time. An unacknowledged reminder remains
    # valid on return, so rapid edits don't re-send it for the same departure.
    if (ride.seat_review_notice_depart_at == ride.depart_at
            and ride.seat_review_confirmed_version == ride.terms_version):
        ride.seat_review_notice_depart_at = None
    ride.depart_at = depart_at


def for_driver(ride: Ride, now: datetime) -> RideSeatReviewOut | None:
    if not settings.rideshare_seat_review_enabled or (
        ride.status != RideStatus.active or ride.category == RideCategory.parcel
        or ride.boarding_closed or ride.actual_departed_at is not None
        or not now < ride.depart_at <= now + REVIEW_WINDOW
    ):
        return None
    return RideSeatReviewOut(
        seats=ride.seats_left, terms_version=ride.terms_version,
        confirmed=ride.seat_review_confirmed_version == ride.terms_version,
    )


def _reviewable(now: datetime) -> tuple:
    return (
        Ride.status == RideStatus.active, Ride.category != RideCategory.parcel,
        Ride.boarding_closed.is_(False), Ride.actual_departed_at.is_(None),
        Ride.depart_at > now, Ride.depart_at <= now + REVIEW_WINDOW,
    )


def _needs_reminder(now: datetime) -> tuple:
    return (
        *_reviewable(now),
        or_(Ride.seat_review_notice_depart_at.is_(None), Ride.seat_review_notice_depart_at != Ride.depart_at),
        or_(Ride.seat_review_confirmed_version.is_(None), Ride.seat_review_confirmed_version != Ride.terms_version),
    )


def remind_due(session: Session, dry_run: bool = False) -> int:
    if not settings.rideshare_seat_review_enabled:
        return 0
    now = utcnow()
    rows = session.exec(
        select(Ride.id, Ride.driver_id, Ride.depart_at).where(*_needs_reminder(now))
        .order_by(Ride.depart_at, Ride.id).limit(REMINDER_LIMIT)
        .with_for_update(skip_locked=True, read=dry_run)
    ).all()
    if dry_run:
        return len(rows)
    notices = []
    for ride_id, driver_id, depart_at in rows:
        changed = session.execute(
            update(Ride).where(Ride.id == ride_id, Ride.driver_id == driver_id, Ride.depart_at == depart_at,
                               *_needs_reminder(utcnow()))
            .values(seat_review_notice_depart_at=depart_at).execution_options(synchronize_session=False)
        ).rowcount
        if changed:
            notices.append(stage_notification(
                session, driver_id, "ride_seat_review",
                "Проверь свободные места", "Буш урындарҙы тикшер",
                "Подтверди число свободных мест в рейсе перед выездом.",
                "Юлға сығыр алдынан рейстағы буш урындарҙың һанын раҫла.",
                ref_kind="ride", ref_id=ride_id,
            ))
    if rows:
        session.commit()
    for note in notices:
        send_recorded_notification(session, note)
    return len(notices)


def confirm(session: Session, ride: Ride, terms_version: int) -> RideSeatReviewOut:
    now = utcnow()
    review = for_driver(ride, now)
    if review is None:
        raise herr(409, "Проверка мест сейчас недоступна.", "Урындарҙы тикшереү әлегә мөмкин түгел.",
                   code="ride_seat_review_unavailable")
    matched = review.terms_version == terms_version and session.execute(
        update(Ride).where(Ride.id == ride.id, Ride.terms_version == terms_version, *_reviewable(now))
        .values(seat_review_confirmed_version=terms_version).execution_options(synchronize_session=False)
    ).rowcount
    if not matched:
        raise herr(409, "Число мест или условия изменились. Проверь ещё раз.",
                   "Урындар һаны йәки шарттар үҙгәрҙе. Ҡабат тикшер.", code="ride_seat_review_stale")
    session.commit()
    return review.model_copy(update={"confirmed": True})
