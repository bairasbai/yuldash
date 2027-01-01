"""Trip access and guest feedback without access to the customer's account."""

from datetime import timedelta
from hashlib import sha256
from hmac import compare_digest
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update
from sqlmodel import Session, select

from .. import taxi_consent
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..middleware import user_over_limit
from ..models import DriverProfile, InstantOrder, InstantOrderStatus as S, TaxiGuestAccess, User
from ..rating_service import RATING_WINDOW_DAYS, apply_guest_taxi_rating, guest_taxi_rating
from ..security import current_user, normalize_guardian_phone
from ..taxi_guest import booked_for_guest
from ..timeutil import utcnow


router = APIRouter(tags=["taxi-guest"])
OWNER_PATH = "/instant/orders/{order_id}/guest-access"
LIVE = (S.accepted, S.arriving, S.onboard)
TERMINAL = (S.done, S.cancelled, S.expired)
CLAIM_WINDOW = timedelta(minutes=10)
Code = Annotated[str, Field(pattern=r"^[0-9a-f]{8}$", min_length=8, max_length=8)]
Key = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", min_length=64, max_length=64)]


class IssueIn(BaseModel):
    revision: int = Field(ge=0, strict=True)
    key: Key


class ConfirmIn(BaseModel):
    code: Code


class ViewIn(BaseModel):
    key: Key
    session_key: Key | None = None


class ClaimIn(ViewIn):
    session_key: Key


class GuestRatingIn(ClaimIn):
    model_config = ConfigDict(extra="forbid")
    stars: int = Field(ge=1, le=5, strict=True)


def _digest(value: str) -> str:
    return sha256(value.encode("ascii")).hexdigest()


def _boarding_code(link: TaxiGuestAccess) -> str:
    assignment = f"{link.claim_driver_id}:{link.claim_boarding_revision}"
    return _digest(f"boarding:{link.order_id}:{link.revision}:{assignment}:{link.claim_digest}")[:8]


def _unavailable():
    return herr(404, "Гостевой доступ недоступен", "Ҡунаҡҡа инеү мөмкинлеге юҡ",
                code="taxi_guest_unavailable")


def _changed():
    return herr(409, "Состояние поездки изменилось. Обнови экран.",
                "Сәфәрҙең торошо үҙгәрҙе. Экранды яңырт.", code="taxi_guest_changed")


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"


def _lock_order(session: Session, order_id: int) -> InstantOrder:
    if session.get_bind().dialect.name == "sqlite":
        # SQLite requires a write lock before reading data for a transition.
        session.execute(update(InstantOrder).where(InstantOrder.id == order_id)
                        .values(boarding_revision=InstantOrder.boarding_revision))
    order = session.get(InstantOrder, order_id, with_for_update=True, populate_existing=True)
    if order is None:
        raise _unavailable()
    return order


def _owner_order(session: Session, order_id: int, user: User, *, lock: bool = False):
    order = session.get(InstantOrder, order_id)
    if order is None or user.id not in (order.passenger_id, order.driver_id) or not booked_for_guest(order):
        raise _unavailable()
    if lock:
        order = _lock_order(session, order_id)
        if user.id not in (order.passenger_id, order.driver_id) or not booked_for_guest(order):
            raise _unavailable()
    return order, session.get(TaxiGuestAccess, order_id, populate_existing=lock)


def _verified(order: InstantOrder, link: TaxiGuestAccess) -> bool:
    return (link.issuing_driver_id is None and order.driver_id is not None
            and order.driver_id == link.confirmed_driver_id
            and order.boarding_revision == link.confirmed_boarding_revision
            and order.boarding_dispute_id is None and order.onboard_at is not None)


def _claim_current(order: InstantOrder, link: TaxiGuestAccess) -> bool:
    return (link.claim_until is not None and utcnow() <= link.claim_until
            and link.claim_driver_id == order.driver_id
            and link.claim_boarding_revision == order.boarding_revision)


def _waiting(order: InstantOrder) -> bool:
    return order.status == S.expired and order.wait_until is not None and utcnow() < order.wait_until


def _link_active(order: InstantOrder, link: TaxiGuestAccess | None) -> bool:
    if link is None or not link.key_digest:
        return False
    if link.issuing_driver_id is not None and (link.issuing_driver_id != order.driver_id
                                               or order.status not in (S.onboard, S.done)):
        return False
    if order.status not in TERMINAL or _waiting(order):
        return True
    terminal_at = order.done_at or order.cancelled_at or order.expired_at or order.scheduled_at or order.created_at
    days = RATING_WINDOW_DAYS if order.status == S.done and _verified(order, link) else 2
    return utcnow() <= terminal_at + timedelta(days=days)


def _summary(order: InstantOrder, link: TaxiGuestAccess | None, user: User) -> dict:
    customer = user.id == order.passenger_id
    driver_onboard = user.id == order.driver_id and order.status == S.onboard and order.boarding_dispute_id is None
    active = _link_active(order, link)
    confirmed = bool(active and _verified(order, link))
    return {
        "revision": link.revision if link else 0,
        "active": active,
        "confirmed": confirmed,
        "issue_allowed": (customer and (order.status not in TERMINAL or _waiting(order)))
        or (driver_onboard and not (link and link.customer_managed)),
        "revoke_allowed": customer and active,
        "confirm_allowed": (driver_onboard and active and not confirmed and link.issuing_driver_id is None
                            and _claim_current(order, link)),
    }


def _clear_claim(link: TaxiGuestAccess) -> None:
    link.claim_digest = None
    link.claim_until = None
    link.claim_driver_id = None
    link.claim_boarding_revision = None
    link.confirmed_driver_id = None
    link.confirmed_boarding_revision = None


@router.get(OWNER_PATH)
def guest_access(order_id: int, response: Response, user: User = Depends(current_user),
                 session: Session = Depends(get_session)):
    _no_store(response)
    order, link = _owner_order(session, order_id, user)
    return _summary(order, link, user)


@router.post(OWNER_PATH)
def issue_guest_access(order_id: int, body: IssueIn, response: Response, user: User = Depends(current_user),
                       session: Session = Depends(get_session)):
    _no_store(response)
    order, link = _owner_order(session, order_id, user, lock=True)
    state = _summary(order, link, user)
    customer = user.id == order.passenger_id
    capability = _digest(f"taxi-guest:{order_id}:{body.revision + 1}:{body.key}")
    digest = _digest(capability)
    issued_driver = None if customer else user.id
    replay = (state["active"] and link.key_digest == digest and link.issuing_driver_id == issued_driver
              and link.revision == body.revision + 1)
    if not replay:
        if not state["issue_allowed"] or state["revision"] != body.revision:
            raise _changed()
        if session.exec(select(TaxiGuestAccess.order_id).where(TaxiGuestAccess.key_digest == digest)).first() is not None:
            raise _changed()
        link = link or TaxiGuestAccess(order_id=order_id)
        link.revision += 1
        link.key_digest = digest
        link.customer_managed = link.customer_managed or customer
        link.issuing_driver_id = issued_driver
        _clear_claim(link)
        session.add(link)
        session.flush()
        state = _summary(order, link, user)
        session.commit()
    origin = str(settings.rideshare_public_pwa_origin).rstrip("/")
    return {**state, "url": f"{origin}/taxi-guest#{capability}"}


@router.delete(OWNER_PATH)
def revoke_guest_access(order_id: int, revision: int, response: Response, user: User = Depends(current_user),
                        session: Session = Depends(get_session)):
    _no_store(response)
    order, link = _owner_order(session, order_id, user, lock=True)
    if user.id != order.passenger_id:
        raise _unavailable()
    link = link or TaxiGuestAccess(order_id=order_id)
    if link.revision != revision and not (
        link.customer_managed and link.key_digest is None and link.revision == revision + 1
    ):
        raise _changed()
    if link.key_digest is not None or not link.customer_managed:
        link.revision += 1
        link.key_digest = None
        link.customer_managed = True
        _clear_claim(link)
        session.add(link)
    state = _summary(order, link, user)
    session.commit()
    return state


@router.post(OWNER_PATH + "/confirm")
def confirm_guest_access(order_id: int, body: ConfirmIn, response: Response, user: User = Depends(current_user),
                         session: Session = Depends(get_session)):
    _no_store(response)
    order, link = _owner_order(session, order_id, user, lock=True)
    state = _summary(order, link, user)
    if (state["confirmed"] and user.id == order.driver_id
            and compare_digest(body.code, _boarding_code(link))):
        return state
    if not state["confirm_allowed"]:
        raise _changed()
    if user_over_limit("taxi_guest_confirm", user.id, 12):
        raise herr(429, "Подожди и попробуй ещё раз", "Көтөп, тағы бер тапҡыр ҡара")
    if not compare_digest(body.code, _boarding_code(link)):
        raise herr(400, "Код не совпал", "Код тап килмәне", code="taxi_guest_wrong_code")
    link.confirmed_driver_id = order.driver_id
    link.confirmed_boarding_revision = order.boarding_revision
    session.add(link)
    state = _summary(order, link, user)
    session.commit()
    return state


def _guest_order(session: Session, key: str, *, lock: bool = False):
    digest = _digest(key)
    link = session.exec(select(TaxiGuestAccess).where(TaxiGuestAccess.key_digest == digest)).first()
    if link is None:
        raise _unavailable()
    order = _lock_order(session, link.order_id) if lock else session.get(InstantOrder, link.order_id)
    if lock:
        link = session.get(TaxiGuestAccess, link.order_id, populate_existing=True)
    if order is None or link is None or link.key_digest != digest or not _link_active(order, link):
        raise _unavailable()
    return order, link


def _matching_claim(link: TaxiGuestAccess, session_key: str | None) -> bool:
    return bool(session_key and link.claim_digest and compare_digest(_digest(session_key), link.claim_digest))


def _can_claim(order: InstantOrder, link: TaxiGuestAccess, session_key: str | None) -> bool:
    if link.issuing_driver_id is not None or order.status not in (S.arriving, S.onboard):
        return False
    if order.boarding_dispute_id is not None or order.driver_id is None:
        return False
    return not _verified(order, link) and (_matching_claim(link, session_key) or not _claim_current(order, link))


@router.post("/instant/guest/view")
def view_guest_trip(body: ViewIn, response: Response, session: Session = Depends(get_session)):
    _no_store(response)
    order, link = _guest_order(session, body.key)
    live = order.status in LIVE
    driver = session.get(User, order.driver_id) if live and order.driver_id is not None else None
    profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver.id)).first() if driver else None
    stars = 0
    rating = "unavailable"
    confirmed = _verified(order, link) and _matching_claim(link, body.session_key)
    if order.status == S.done and link.issuing_driver_id is None:
        rating = "unverified"
        if confirmed:
            previous = guest_taxi_rating(session, order.id)
            stars = previous.stars if previous else 0
            rating = "submitted" if previous else "available"
    result = {
        "status": "waiting" if _waiting(order) else order.status,
        "reference": order.id,
        "from_text": order.from_text if live else "",
        "to_text": order.to_text if live else "",
        "vehicle": f"{profile.car_make} {profile.car_model}".strip() if profile else "",
        "plate": profile.car_plate if profile else "",
        "driver_phone": (normalize_guardian_phone(driver.phone) or "") if driver else "",
        "rating": rating,
        "stars": stars,
        "confirmed": confirmed,
        "price_consent_waiting": bool(taxi_consent.payload(order, "driver").get("price_consent_waiting")),
        "can_claim": _can_claim(order, link, body.session_key),
    }
    if order.status == S.done and order.early_finish_reason == "breakdown":
        result["early_finish_reason"] = "breakdown"
    return result


@router.post("/instant/guest/claim")
def claim_guest_trip(body: ClaimIn, response: Response, session: Session = Depends(get_session)):
    _no_store(response)
    order, link = _guest_order(session, body.key, lock=True)
    if not _can_claim(order, link, body.session_key):
        raise _changed()
    if not _claim_current(order, link):
        _clear_claim(link)
        link.claim_digest = _digest(body.session_key)
        link.claim_until = utcnow() + CLAIM_WINDOW
        link.claim_driver_id = order.driver_id
        link.claim_boarding_revision = order.boarding_revision
        session.add(link)
    code = _boarding_code(link)
    session.commit()
    return {"code": code}


@router.post("/instant/guest/rate")
def rate_guest_trip(body: GuestRatingIn, response: Response, session: Session = Depends(get_session)):
    _no_store(response)
    order, link = _guest_order(session, body.key, lock=True)
    if order.status != S.done or not _verified(order, link) or not _matching_claim(link, body.session_key):
        raise _unavailable()
    return {"stars": apply_guest_taxi_rating(session, order, body.stars)}
