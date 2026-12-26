"""Passenger-facing price protection for an optional address detour."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from ..config import Settings, settings
from ..db import get_session
from ..errors import herr
from ..models import User
from ..rideshare_detour_cap import make_detour_cap_offer
from ..rideshare_detour_cap_api import (
    DetourCapApiPolicy, LockedDetourCapRequest, detour_cap_decrease_enabled, detour_cap_receipt_out, lock_current_detour_cap_request,
    read_detour_cap_api_policy,
)
from ..rideshare_detour_cap_models import PendingDetourCap
from ..rideshare_detour_cap_pending import (
    accept_detour_cap_under_locks, offer_detour_cap_under_locks, read_detour_cap_under_locks,
)
from ..rideshare_detour_cap_receipt import read_detour_cap_receipt_for_offer
from ..rideshare_detour_osrm import DetourMeasurementUnavailable, configured_osrm_router
from ..security import current_user
from ..services import booking_and_ride_for_user


router = APIRouter(tags=["meeting"])
_PATH = "/bookings/{booking_id}/meeting-point/detour-cap"
_OFFER_ID = r"^[A-Za-z0-9_-]{24}$"
OfferId = Annotated[str, Field(pattern=_OFFER_ID)]


class ProposalScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(min_length=1, max_length=40)
    base_version: int = Field(ge=1, strict=True)


class PassengerConsent(ProposalScope):
    offer_id: OfferId
    maximum_rubles: int = Field(ge=0, strict=True)


def _unavailable(status: int = 409):
    error = herr(status, "Заезды на этом маршруте недоступны",
                 "Был маршрутта өҫтәмә инеүҙәр әлегә мөмкин түгел.", code="detour_cap_unavailable")
    return _no_store(error)


def _no_store(error: HTTPException) -> HTTPException:
    error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
    return error


def _active_policy():
    config = settings.model_copy()
    try:
        return config, read_detour_cap_api_policy(config)
    except DetourMeasurementUnavailable:
        status = 404 if not config.rideshare_detour_cap_http_enabled else 409
        raise _unavailable(status) from None


def _context(
    session: Session, booking_id: int, user: User, scope: ProposalScope, role: Literal["passenger", "participant"],
    policy: DetourCapApiPolicy, config: Settings, *, require_passage: bool = True,
) -> LockedDetourCapRequest:
    try:
        current = lock_current_detour_cap_request(
            session, booking_id, user, proposal_id=scope.proposal_id, base_version=scope.base_version, role=role,
            policy=policy, check_shared_route=detour_cap_decrease_enabled(config), require_passage=require_passage,
        )
    except HTTPException as error:
        _no_store(error)
        raise
    if current is None:
        raise _unavailable()
    return current


def _offer_out(
    row: PendingDetourCap, response: Response, *, shared_route_available: bool, accepted: bool | None = None,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    offer = {
        "offer_id": row.id,
        "maximum_rubles": row.maximum_rubles,
        "expires_at": row.expires_at.isoformat(),
        "proposal_version": row.proposal_version,
        "passenger_confirmed": row.passenger_confirmed_at is not None if accepted is None else accepted,
    }
    if shared_route_available and row.maximum_rubles > 0:
        offer["may_decrease"] = True
    return offer


@router.post(_PATH + "/quote")
def quote_cap(
    booking_id: int, body: ProposalScope, response: Response, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    config, policy = _active_policy()
    initial = _context(session, booking_id, user, body, "passenger", policy, config)
    previous = initial.evidence
    previous_time = initial.checked_at
    user_id = user.id
    session.rollback()
    road_router = configured_osrm_router(config)
    if road_router is None:
        raise _unavailable()
    snap = previous.snapshot
    try:
        road = road_router.measure_shared_address(
            snap.context.before, (snap.pin,), snap.context.after, max_extra_seconds=policy.address.max_extra_seconds,
        )
    except DetourMeasurementUnavailable:
        raise _unavailable() from None

    final_config, final_policy = _active_policy()
    if final_policy != policy:
        raise _unavailable()
    current = _context(session, booking_id, user, body, "passenger", final_policy, final_config)
    if current.evidence != previous or current.checked_at < previous_time:
        raise _unavailable()
    now = current.checked_at
    expiry = now + min(policy.quote_lifetime, current.evidence.cutoff_at - now)
    offer = make_detour_cap_offer(current.evidence.snapshot, current.booking, road, rate=policy.rate,
                                 shown_at=now, expires_at=expiry)
    if offer is None:
        raise _unavailable()
    row = offer_detour_cap_under_locks(
        session, current.ride, current.booking, offer, user_id=user_id, config=final_config,
        authority=current.evidence.authority,
    )
    if row is None:
        raise _unavailable()
    result = _offer_out(row, response, shared_route_available=current.shared_route_available)
    session.commit()
    return result


@router.get(_PATH)
def read_cap(
    booking_id: int, response: Response, proposal_id: Annotated[str, Query(min_length=1, max_length=40)],
    base_version: Annotated[int, Query(ge=1)], user: User = Depends(current_user), session: Session = Depends(get_session),
):
    config, policy = _active_policy()
    scope = ProposalScope(proposal_id=proposal_id, base_version=base_version)
    current = _context(session, booking_id, user, scope, "participant", policy, config, require_passage=False)
    row = read_detour_cap_under_locks(
        session, current.ride, current.booking, current.evidence.snapshot, rate=policy.rate, user_id=user.id, config=config,
        authority=current.evidence.authority,
    )
    if row is None or row.passenger_confirmed_at is None:
        current.require_passage(session, settings)
    if row is None:
        raise _unavailable()
    return _offer_out(row, response, shared_route_available=current.shared_route_available)


@router.post(_PATH + "/accept")
def accept_cap(
    booking_id: int, body: PassengerConsent, response: Response, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    config, policy = _active_policy()
    current = _context(session, booking_id, user, body, "passenger", policy, config, require_passage=False)
    snapshot = current.evidence.snapshot
    row = read_detour_cap_under_locks(
        session, current.ride, current.booking, snapshot, rate=policy.rate, user_id=user.id, config=config,
        authority=current.evidence.authority,
    )
    if row is None or row.id != body.offer_id or row.maximum_rubles != body.maximum_rubles:
        raise _unavailable()
    if row.passenger_confirmed_at is None:
        current.require_passage(session, settings)
    consent = accept_detour_cap_under_locks(
        session, current.ride, current.booking, snapshot, offer_id=body.offer_id, maximum_rubles=body.maximum_rubles,
        user_id=user.id, config=config, authority=current.evidence.authority,
    )
    if consent is None:
        raise _unavailable()
    result = _offer_out(row, response, shared_route_available=current.shared_route_available, accepted=True)
    session.commit()
    return result


@router.get(_PATH + "/receipts/{offer_id}")
def read_cap_receipt(
    booking_id: int, offer_id: Annotated[str, Path(pattern=_OFFER_ID)], response: Response,
    user: User = Depends(current_user), session: Session = Depends(get_session),
):
    try:
        booking, ride = booking_and_ride_for_user(session, booking_id, user)
    except HTTPException as error:
        _no_store(error)
        raise
    cap = read_detour_cap_receipt_for_offer(session, booking.id, offer_id)
    if (cap is None or cap.ride_id != ride.id or cap.driver_id != ride.driver_id
            or cap.passenger_id != booking.passenger_id):
        raise _unavailable(404)
    response.headers["Cache-Control"] = "no-store"
    return detour_cap_receipt_out(cap)
