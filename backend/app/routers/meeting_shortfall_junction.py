"""Read and apply a passenger's choice of the verified junction."""

import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from .. import idempotency, rideshare_detour, rideshare_detour_fallback
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..meeting_points import BookingPublicOut
from ..models import User
from ..rideshare_detour_shortfall_junction import (
    read_shortfall_junction_under_locks, shortfall_junction_choice_enabled, shortfall_junction_enabled,
)
from ..rideshare_detour_junction_transition import record_transition
from ..security import current_user
from ..services import lock_booking_and_ride_for_user, send_recorded_notification, stage_notification
from .private_booking import PrivateBookingRoute

router = APIRouter(tags=["meeting"], route_class=PrivateBookingRoute)
_UNAVAILABLE = ("Действие больше недоступно.", "Ғәмәл хәҙер мөмкин түгел.")
_CHANGED = "detour_shortfall_junction_changed"


def _unavailable(status: int, code: str):
    return herr(status, *_UNAVAILABLE, code=code)


@router.get("/bookings/{booking_id}/detour/shortfall/junction-preview")
def preview_shortfall_junction(
    booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session), *,
    side: rideshare_detour.DetourKind | None = None,
):
    if not shortfall_junction_enabled(session, settings):
        raise _unavailable(404, "detour_shortfall_junction_off")
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise _unavailable(403, "detour_shortfall_junction_passenger")
    config = settings.model_copy()
    preview = read_shortfall_junction_under_locks(session, ride, booking, config=config, side=side)
    if not shortfall_junction_enabled(session, settings):
        raise _unavailable(404, "detour_shortfall_junction_off")
    if preview is None:
        raise _unavailable(409, "detour_shortfall_junction_unavailable")
    result = {"stop": preview.stop, "side": preview.side}
    if shortfall_junction_choice_enabled(session, config) and shortfall_junction_choice_enabled(session, settings):
        result.update(terms_key=preview.terms_key, meeting_version=booking.meet_version)
    return result


class JunctionChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    terms_key: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    side: rideshare_detour.DetourKind | None = None


@router.post("/bookings/{booking_id}/commands/v1/choose-detour-shortfall-junction",
             response_model=BookingPublicOut, dependencies=[Depends(idempotency.require_wire_command)])
def choose_shortfall_junction(
    booking_id: int, body: JunctionChoice, user: User = Depends(current_user), session: Session = Depends(get_session),
    keyed_body: idempotency.KeyedBody = None,
):
    command = keyed_body.command(idempotency.Scope.BOOKING_DETOUR_SHORTFALL_JUNCTION, booking_id, body)

    def apply() -> idempotency.Applied:
        if not shortfall_junction_choice_enabled(session, settings):
            raise _unavailable(404, "detour_shortfall_junction_choice_off")
        booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
        if booking.passenger_id != user.id:
            raise _unavailable(403, "detour_shortfall_junction_passenger")
        config = settings.model_copy()
        if not shortfall_junction_choice_enabled(session, config):
            raise _unavailable(404, "detour_shortfall_junction_choice_off")
        preview = read_shortfall_junction_under_locks(session, ride, booking, config=config, side=body.side)
        if not shortfall_junction_choice_enabled(session, settings):
            raise _unavailable(404, "detour_shortfall_junction_choice_off")
        if preview is None or preview.terms_key != body.terms_key:
            raise _unavailable(409, _CHANGED)

        previous_version = booking.meet_version
        agreements = rideshare_detour.agreements(booking)
        del agreements[preview.side]
        booking.detour_agreements_json = json.dumps(agreements, ensure_ascii=False, sort_keys=True) if agreements else ""
        rideshare_detour_fallback.restore_original_stop(booking, preview.side)
        record_transition(booking, previous_version, preview.retained_evidence)
        note = stage_notification(
            session, ride.driver_id, "booking",
            "Пассажир выбрал запасную остановку", "Юлсы запас туҡталышты һайланы",
            "Проверь место посадки или высадки в поездке.", "Сәфәрҙә ултырыу йәки төшөү урынын тикшер.",
            ref_kind="booking", ref_id=booking.id,
        )
        return idempotency.booking_applied(
            session, booking, ride, user.id, after_commit=lambda: send_recorded_notification(session, note, urgent=True),
        )

    return idempotency.execute(
        session, user.id, command, apply,
        final_refusals={_CHANGED: (409, *_UNAVAILABLE)},
        rejected_response=lambda code: _unavailable(409, code) if code == _CHANGED else None,
    )
