"""Private quote, consent and receipt routes for a two-point detour cap."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session
from starlette.exceptions import HTTPException

from ..config import Settings, settings
from ..db import engine, get_session
from ..models import User
from ..rideshare_detour_cap import _MAX_CAP_RUBLES
from ..rideshare_detour_joint_driver import (
    JointDetourDriverAnswer,
    JointDetourReceiptStatus,
    current_joint_detour_receipt_under_locks,
    prepare_joint_detour_driver_answer,
    read_joint_detour_receipt,
    store_joint_detour_driver_answer_under_locks,
)
from ..rideshare_detour_joint_measurement import (
    JointDetourCapCapture, JointDetourCapIntent, lock_joint_detour_cap_intent, measure_captured_joint_detour_cap,
)
from ..rideshare_detour_joint_pending import (
    JointDetourOfferStatus,
    accept_joint_detour_cap_under_locks,
    current_joint_offer_time_under_locks,
    current_pending_joint_offer_under_locks,
    joint_detour_cap_enabled,
    offer_joint_detour_cap_under_locks,
)
from ..security import current_user
from .meeting_detour_cap import _OFFER_ID, OfferId, _no_store, _unavailable


class PrivateJointCapRoute(APIRoute):
    def get_route_handler(self):
        handle_request = super().get_route_handler()

        async def private_response(request: Request):
            try:
                response = await handle_request(request)
            except RequestValidationError as error:
                # Keep the application's validation response, including its removal of input values.
                response = await request.app.exception_handlers[RequestValidationError](request, error)
            except HTTPException as error:
                _no_store(error)
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return private_response


router = APIRouter(tags=["meeting"], route_class=PrivateJointCapRoute)
_PATH = "/bookings/{booking_id}/detour/joint-cap"
_MAX_VERSION = 2**63 - 1
ProposalId = Annotated[str, Field(min_length=1, max_length=40)]
Version = Annotated[int, Field(ge=1, le=_MAX_VERSION, strict=True)]


class JointProposalScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pickup_proposal_id: ProposalId
    pickup_proposal_version: Version
    dropoff_proposal_id: ProposalId
    dropoff_proposal_version: Version

    def intent(self, booking_id: int) -> JointDetourCapIntent:
        return JointDetourCapIntent(
            booking_id, self.pickup_proposal_id, self.pickup_proposal_version,
            self.dropoff_proposal_id, self.dropoff_proposal_version,
        )


class JointDetourConsent(JointProposalScope):
    offer_id: OfferId
    maximum_rubles: int = Field(ge=0, le=_MAX_CAP_RUBLES, strict=True)


def _query_scope(
    pickup_proposal_id: Annotated[str, Query(min_length=1, max_length=40)],
    pickup_proposal_version: Annotated[int, Query(ge=1, le=_MAX_VERSION)],
    dropoff_proposal_id: Annotated[str, Query(min_length=1, max_length=40)],
    dropoff_proposal_version: Annotated[int, Query(ge=1, le=_MAX_VERSION)],
) -> JointProposalScope:
    return JointProposalScope(
        pickup_proposal_id=pickup_proposal_id, pickup_proposal_version=pickup_proposal_version,
        dropoff_proposal_id=dropoff_proposal_id, dropoff_proposal_version=dropoff_proposal_version,
    )


def _active_settings() -> Settings:
    if not joint_detour_cap_enabled(settings):
        raise _unavailable(404 if not settings.rideshare_detour_joint_cap_enabled else 409)
    return settings


def _offer_out(offer: JointDetourOfferStatus, intent: JointDetourCapIntent) -> dict:
    return {
        "offer_id": offer.offer_id,
        "maximum_rubles": offer.maximum_rubles,
        "expires_at": offer.expires_at.isoformat() + "Z",
        "pickup_proposal_version": intent.pickup_proposal_version,
        "dropoff_proposal_version": intent.dropoff_proposal_version,
        "passenger_confirmed": offer.passenger_confirmed_at is not None,
    }


def _receipt_out(receipt: JointDetourReceiptStatus) -> dict:
    return {
        "offer_id": receipt.offer_id,
        "maximum_rubles": receipt.maximum_rubles,
        "pickup_proposal_version": receipt.pickup_proposal_version,
        "dropoff_proposal_version": receipt.dropoff_proposal_version,
    }


@router.get(_PATH)
def read_joint_cap(
    booking_id: int, scope: Annotated[JointProposalScope, Depends(_query_scope)],
    user: User = Depends(current_user), session: Session = Depends(get_session),
):
    config = _active_settings()
    intent = scope.intent(booking_id)
    current = lock_joint_detour_cap_intent(session, intent, user, role="participant", config=config)
    if current is None:
        raise _unavailable()
    receipt = current_joint_detour_receipt_under_locks(session, current)
    if receipt is not None:
        return {"state": "confirmed", "receipt": _receipt_out(receipt)}

    pending = current_pending_joint_offer_under_locks(session, current, config)
    if pending is None and current_joint_offer_time_under_locks(session, current, config) is None:
        raise _unavailable()
    if user.id == current.evidence.driver_id and (pending is None or pending[0].passenger_confirmed_at is None):
        return {"state": "waiting_passenger"}
    if pending is None:
        return {"state": "available"}
    row, _ = pending
    offer = JointDetourOfferStatus(row.id, row.maximum_rubles, row.shown_at, row.expires_at, row.passenger_confirmed_at)
    return {"state": "offered", "offer": _offer_out(offer, intent)}


@router.post(_PATH + "/quote")
def quote_joint_cap(
    booking_id: int, body: JointProposalScope, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    config = _active_settings()
    intent = body.intent(booking_id)
    current = lock_joint_detour_cap_intent(session, intent, user, role="passenger", config=config)
    if current is None or current_joint_detour_receipt_under_locks(session, current) is not None:
        raise _unavailable()
    captured = JointDetourCapCapture(intent, user.id, "passenger", current.evidence, current.policy)
    session.rollback()
    measured = measure_captured_joint_detour_cap(captured, config=_active_settings())
    if measured is None:
        raise _unavailable()
    offer = offer_joint_detour_cap_under_locks(session, intent, user, measured, config=_active_settings())
    if offer is None:
        raise _unavailable()
    session.commit()
    return _offer_out(offer, intent)


@router.post(_PATH + "/accept")
def accept_joint_cap(
    booking_id: int, body: JointDetourConsent, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    intent = body.intent(booking_id)
    offer = accept_joint_detour_cap_under_locks(
        session, intent, user, offer_id=body.offer_id, maximum_rubles=body.maximum_rubles, config=_active_settings(),
    )
    if offer is None:
        raise _unavailable()
    session.commit()
    return _offer_out(offer, intent)


@router.post(_PATH + "/confirm")
def confirm_joint_cap(
    booking_id: int, body: JointDetourConsent, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    answer = JointDetourDriverAnswer(body.intent(booking_id), body.offer_id, body.maximum_rubles)
    actor_id = user.id
    session.rollback()
    prepared = prepare_joint_detour_driver_answer(engine, answer, actor_id, config=settings)
    if isinstance(prepared, JointDetourReceiptStatus):
        return _receipt_out(prepared)
    if prepared is None:
        raise _unavailable(404 if not settings.rideshare_detour_joint_cap_enabled else 409)
    receipt = store_joint_detour_driver_answer_under_locks(session, prepared, user, config=settings)
    if receipt is None:
        raise _unavailable(404 if not settings.rideshare_detour_joint_cap_enabled else 409)
    session.commit()
    return _receipt_out(receipt)


@router.get(_PATH + "/receipts/{offer_id}")
def read_joint_cap_receipt(
    booking_id: int, offer_id: Annotated[str, Path(pattern=_OFFER_ID)],
    user: User = Depends(current_user), session: Session = Depends(get_session),
):
    receipt = read_joint_detour_receipt(session, booking_id, user, offer_id)
    if receipt is None:
        raise _unavailable(404)
    return _receipt_out(receipt)
