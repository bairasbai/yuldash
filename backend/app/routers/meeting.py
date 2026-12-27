"""RS-03 Б: смена точного места встречи/высадки — три команды с CAS по версии.

Пассажир предлагает (pending — применяется сразу; confirmed/onboard — предложение, пока
действует прежняя точка), водитель отвечает («да» — точка применяется; «нет» — прежняя
остаётся), пассажир может отозвать своё предложение. Каждая запись — условный UPDATE по
`meet_version` + актуальному статусу + прежнему JSON предложения: 0 строк → 409
`meeting_point_stale`, поздний ответ чужого предложения ничего не портит. Повтор того же
`proposal_id` с тем же содержимым — без побочек (`already: true`), с другим — 409.
Уведомления — только после commit победившего перехода, без координат и пояснений.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import update
from sqlmodel import Session, select

from .. import geo, meeting_points, ride_booking_policy, ride_reschedule, rideshare_detour, rideshare_detour_fallback
from .. import idempotency, rideshare_detour_cases, rideshare_detour_owner_response, rideshare_detour_seasonal as seasonal
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..meeting_points import MeetingIn
from ..models import Booking, BookingStatus, PickupPoint, Ride, User
from ..rideshare_detour_cap_api import detour_cap_mode, detour_cap_receipt_out
from ..rideshare_detour_cap_driver import (
    DriverCapAnswer, ReplayedDetourCapAnswer, finalize_driver_cap_after_agreement, prepare_driver_cap_answer,
)
from ..rideshare_detour_cap_receipt import read_detour_cap_receipt
from ..rideshare_detour_contribution_read import read_fixed_detour_contributions_under_locks
from ..rideshare_detour_cover_consent import cover_consent_enabled, cover_shortfall
from ..rideshare_detour_departure_preparation import read_prepared_booking_under_locks
from ..rideshare_detour_driver_refusal import applicable as driver_refusal_applicable, enabled as driver_refusal_enabled
from ..rideshare_detour_shortfall_cancel import is_available_under_locks as detour_shortfall_cancel_available
from ..rideshare_detour_shortfall_junction import shortfall_junction_choice_enabled
from ..rideshare_detour_joint_pending import joint_detour_cap_enabled
from ..rideshare_detour_measurement import AddressMeasurementPolicy, read_address_measurement_policy
from ..rideshare_detour_osrm import DetourMeasurement, DetourMeasurementUnavailable, configured_osrm_router
from ..rideshare_detour_route import (
    AddressDetourAnswer, AddressDetourSnapshot, prepare_address_detour_snapshot,
    recheck_address_detour_snapshot, select_address_axis,
)
from ..security import current_user
from ..services import (
    booking_and_ride_for_user, is_blocked, lock_booking_and_ride_for_user, push_notification, send_recorded_notification,
)
from ..timeutil import utcnow

router = APIRouter(tags=["meeting"])

LIVE = (BookingStatus.confirmed, BookingStatus.onboard)


class ProposeIn(BaseModel):
    kind: str                          # "pickup" | "dropoff"
    point: Optional[MeetingIn] = None  # None — снять свою точку (как clear)
    detour_fallback: Optional[str] = Field(None, max_length=160)
    base_version: int
    # Повтор своего же — без побочек; клиент без id — сервер даст. UUID hex — 32, потолок с запасом.
    proposal_id: Optional[str] = Field(None, max_length=40)


class AnswerIn(BaseModel):
    proposal_id: str = Field(max_length=40)
    base_version: int
    accept: bool
    confirm_detour: bool = Field(False, strict=True)
    cap_offer_id: Optional[str] = Field(None, max_length=24, pattern=r"^[A-Za-z0-9_-]{24}$")
    cap_maximum_rubles: Optional[int] = Field(None, ge=0, strict=True)

    @model_validator(mode="before")
    @classmethod
    def validate_cap_answer(cls, raw):
        if isinstance(raw, dict) and any(raw.get(name) is not None for name in ("cap_offer_id", "cap_maximum_rubles")):
            if (raw.get("cap_offer_id") is None or raw.get("cap_maximum_rubles") is None
                    or raw.get("accept") is not True or raw.get("confirm_detour") is not True
                    or type(raw.get("base_version")) is not int or raw["base_version"] < 1
                    or not raw.get("proposal_id")):
                raise ValueError("Incomplete detour cap confirmation")
        return raw


class WithdrawIn(BaseModel):
    proposal_id: str = Field(max_length=40)
    base_version: int


class DetourFulfillmentIn(BaseModel):
    kind: rideshare_detour.DetourKind
    proposal_id: str = Field(min_length=1, max_length=40)
    proposal_version: int = Field(ge=1, strict=True)
    boarding_at: str = Field(min_length=1, max_length=40)
    contacted_traveler: bool = Field(False, strict=True)


def _dto(session, booking_id: int, ride: Ride, viewer_id: int, **extra):
    booking = session.get(Booking, booking_id)   # свежее из базы, не старый ORM
    return {**meeting_points.booking_public_dto(session, booking, ride, viewer_id), **extra}


def _relock(session, booking_id: int, ride_id: int) -> tuple[Booking, Ride]:
    """Строки под замок после модерации (она коммитит сессию и снимает FOR UPDATE).
    Порядок Ride → Booking — единый с остальными операциями брони (V4, bookings.py)."""
    if settings.rideshare_detour_agreement_enabled:
        ride_reschedule.lock_sqlite_ride(session, ride_id)
    ride = session.exec(select(Ride).where(Ride.id == ride_id)
                        .with_for_update().execution_options(populate_existing=True)).first()
    booking = session.exec(select(Booking).where(Booking.id == booking_id)
                           .with_for_update().execution_options(populate_existing=True)).first()
    return booking, ride


def _push(session, user_id: int, title_ru: str, title_ba: str, body_ru: str, body_ba: str,
          booking_id: int):
    push_notification(session, user_id, "booking", title_ru, title_ba, body_ru, body_ba,
                      ref_kind="booking", ref_id=booking_id)


@router.get("/bookings/{booking_id}/detour")
def detour_state(booking_id: int, response: Response, user: User = Depends(current_user),
                 session: Session = Depends(get_session)):
    config = settings.model_copy()
    read_contributions = (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
                          and config.rideshare_detour_contribution_read_enabled
                          and session.get_bind().dialect.name == "postgresql")
    load_booking = lock_booking_and_ride_for_user if read_contributions else booking_and_ride_for_user
    booking, ride = load_booking(session, booking_id, user)
    terms = rideshare_detour.visible_agreements(booking)
    if booking.status not in (*LIVE, BookingStatus.pending):
        raise herr(404, "Согласование заезда недоступно", "Өҫтәмә инеүҙе килешеү мөмкин түгел",
                   code="detour_unavailable")
    now = utcnow()
    paused = seasonal.paused_sides(session, ride, seasonal.stored_choices(booking), config=config, now=now)
    pending = None
    if config.rideshare_detour_seasonal_branches and booking.meet_proposal:
        proposal = meeting_points._safe_proposal(booking.meet_proposal)
        if proposal and seasonal.proposal_is_paused(session, ride, booking, proposal, config=config, now=now):
            pending = {"proposal_id": proposal["proposal_id"], "proposal_version": booking.meet_version}
    if not (paused or pending or (booking.status in LIVE and (terms or rideshare_detour.enabled(booking, ride)))):
        raise herr(404, "Согласование заезда недоступно", "Өҫтәмә инеүҙе килешеү мөмкин түгел",
                   code="detour_unavailable")
    response.headers["Cache-Control"] = "no-store"
    passenger = booking.passenger_id == user.id
    fallbacks = rideshare_detour.fallback_options(booking, ride)
    state = {
        "fallbacks": fallbacks,
        "agreements": terms,
        "request_fallbacks": rideshare_detour.request_fallbacks(booking, ride, fallbacks, now) if passenger else {},
        "fulfillable": [kind for kind in rideshare_detour.fulfillment_options(booking, ride, terms) if kind not in paused]
        if passenger else [],
    }
    if paused:
        state["paused_points"] = sorted(paused)
        state["paused_agreements"] = sorted(kind for kind in paused & terms.keys() if not terms[kind].get("fulfilled_at"))
    if pending is not None:
        state["paused_proposal"] = pending
    if (terms and driver_refusal_enabled(session, config) and driver_refusal_enabled(session, settings)
            and driver_refusal_applicable(booking, ride) and not is_blocked(session, booking.passenger_id, ride.driver_id)):
        state["driver_refusal_enabled"] = True
    if read_contributions:
        preparation = read_prepared_booking_under_locks(session, ride, booking, config=config) if passenger else None
        contributions = read_fixed_detour_contributions_under_locks(session, ride, booking, config=config)
        state["contributions"] = [result.public_state() for result in contributions]
        choices = preparation.results.get(booking.id, contributions) if preparation is not None else contributions
        if (passenger and cover_consent_enabled(session, config) and cover_consent_enabled(session, settings)
                and cover_shortfall(choices, terms) is not None):
            state["shortfall_cover_consent_enabled"] = True
        if detour_shortfall_cancel_available(session, ride, booking, user.id, config=config, results=choices):
            state["shortfall_cancel_available"] = True
        if (passenger and shortfall_junction_choice_enabled(session, config)
                and shortfall_junction_choice_enabled(session, settings)):
            independent = {item.sides[0]: item.minimum_status for item in choices if len(item.sides) == 1}
            if set(terms) == independent.keys():
                # Only a hint to fetch the private preview; the server still checks the chosen side.
                shortfalls = [side for side, status in independent.items() if status == "shortfall"]
                if shortfalls:
                    state["shortfall_junction_sides"] = shortfalls
                    if len(terms) == 1 and len(choices) == 1:
                        state["shortfall_junction_preview_enabled"] = True
    if cap_mode := detour_cap_mode(session, config):
        state["cap_mode"] = cap_mode
    if (cap_mode == "required" and joint_detour_cap_enabled(config) and booking.status == BookingStatus.confirmed
            and rideshare_detour.before_departure(ride) and "pickup" in terms and "dropoff" in terms):
        state["joint_cap_enabled"] = True
    if terms and booking.onboard_at is not None:
        state["boarding_at"] = rideshare_detour.boarding_token(booking)
    if passenger and terms and booking.traveler_name is not None:
        state["requires_owner_contact"] = True
        state["owner_answers"] = {
            kind: answer.model_dump(mode="json")
            for kind in ("pickup", "dropoff")
            if (answer := rideshare_detour_owner_response.target(session, booking, ride, kind)) is not None
        }
    return state


def _lock_fallback_booking(session: Session, booking_id: int, user: User) -> tuple[Booking, Ride]:
    _, ride = booking_and_ride_for_user(session, booking_id, user)
    ride_reschedule.lock_sqlite_ride(session, ride.id)
    return lock_booking_and_ride_for_user(session, booking_id, user)


@router.get("/bookings/{booking_id}/detour/fallback-offer")
def read_fallback_offer(booking_id: int, response: Response, user: User = Depends(current_user),
                        session: Session = Depends(get_session),
                        offer_id: Annotated[str | None, Query(min_length=1, max_length=40)] = None):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    response.headers["Cache-Control"] = "no-store"
    if offer_id is not None:
        return {"receipt": rideshare_detour_fallback.read_receipt(booking, offer_id)}
    return rideshare_detour_fallback.state(booking, ride, driver=ride.driver_id == user.id)


@router.post("/bookings/{booking_id}/detour/fallback-offer")
def propose_fallback_offer(body: rideshare_detour_fallback.NewOffer, booking_id: int, response: Response,
                           user: User = Depends(current_user), session: Session = Depends(get_session)):
    booking, ride = _lock_fallback_booking(session, booking_id, user)
    receipt = rideshare_detour_fallback.propose(booking, ride, user.id, body)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return receipt


@router.post("/bookings/{booking_id}/detour/fallback-offer/answer")
def answer_fallback_offer(body: rideshare_detour_fallback.AnswerOffer, booking_id: int, response: Response,
                          user: User = Depends(current_user), session: Session = Depends(get_session)):
    booking, ride = _lock_fallback_booking(session, booking_id, user)
    receipt, accepted = rideshare_detour_fallback.answer(booking, ride, user.id, body)
    if accepted:
        rideshare_detour_fallback.restore_original_stop(booking, body.kind)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return receipt



@router.post("/bookings/{booking_id}/detour/fulfilled")
def confirm_detour_fulfillment(
    booking_id: int, body: DetourFulfillmentIn, response: Response, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise herr(403, "Выполнение заезда подтверждает пассажир этой брони.",
                   "Өҫтәмә инеүҙе ошо брондағы юлсы раҫлай.", code="detour_fulfillment_passenger_required")
    ride_reschedule.lock_sqlite_ride(session, ride.id)
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    owner_answer_path_required = False
    if booking.traveler_name is not None:
        reference = rideshare_detour_cases.DetourReference(
            kind=body.kind, proposal_id=body.proposal_id, proposal_version=body.proposal_version,
        )
        owner_answer_path_required = rideshare_detour_owner_response.requires_answer_command(session, booking, reference)
    fulfilled_at = rideshare_detour.record_fulfillment(
        booking, ride, body.kind, body.proposal_id, body.proposal_version, body.boarding_at,
        contacted_traveler=body.contacted_traveler, owner_answer_path_required=owner_answer_path_required,
        before_record=lambda: seasonal.require_stored_side(session, ride, booking, body.kind,
                                                           config=settings, now=utcnow()),
    )
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"kind": body.kind, "fulfilled_at": fulfilled_at}


@router.post("/bookings/{booking_id}/detour/owner-response/commands/v1")
def answer_for_detour_traveler(
    booking_id: int, body: rideshare_detour_owner_response.OwnerAnswer, response: Response,
    intent: Annotated[idempotency.CommandInput, Depends(idempotency.require_wire_command)],
    user: User = Depends(current_user), session: Session = Depends(get_session),
):
    response.headers["Cache-Control"] = "no-store"
    owner_id = user.id
    command = intent.command(idempotency.Scope.BOOKING_DETOUR_OWNER_RESPONSE, booking_id, body)

    def apply() -> idempotency.Applied:
        booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
        if booking.passenger_id != owner_id:
            raise herr(403, "Ответ может отправить заказчик поездки.",
                       "Яуапты сәфәргә заказ биргән кеше ебәрә ала.", code="detour_owner_response_owner_required")
        result, notice = rideshare_detour_owner_response.apply_answer(session, booking, ride, body, command.key)
        return idempotency.Applied(
            booking.id, booking.created_at, result,
            after_commit=(lambda: send_recorded_notification(session, notice)) if notice is not None else None,
        )

    refusals = rideshare_detour_owner_response.REFUSALS
    return idempotency.execute(
        session, owner_id, command, apply, final_refusals=refusals,
        rejected_response=lambda code: rideshare_detour_owner_response.refusal(code) if code in refusals else None,
    )


@router.post("/bookings/{booking_id}/meeting-point")
def propose(body: ProposeIn, booking_id: int,
            user: User = Depends(current_user), session: Session = Depends(get_session)):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise herr(403, "Менять место может только пассажир", "Урынды тик пассажир үҙгәртә ала")
    status = booking.status
    if status in (BookingStatus.done, BookingStatus.cancelled):
        raise herr(409, "Поездка закрыта — место уже не меняется",
                   "Сәфәр ябыҡ — урын инде үҙгәртелмәй", code="meeting_point_closed")
    ride_booking_policy.require_unchanged_roadway_pin(booking)
    if body.kind not in ("pickup", "dropoff"):
        raise herr(400, "Место бывает «посадка» или «высадка»", "Урын «ултырыу» йәки «төшөү» була")
    if status == BookingStatus.onboard and body.kind == "pickup":
        raise herr(409, "Ты уже в машине — место посадки не меняется",
                   "Һин инде машиналаһың — ултырыу урыны үҙгәртелмәй", code="meeting_point_onboard")
    if body.detour_fallback is not None:
        rideshare_detour.require_open(booking, ride)
    # Валидация точки (модерация пояснения может закоммитить сессию — перезахват ниже).
    stop_name = (booking.pickup_stop or "") if body.kind == "pickup" else (booking.dropoff_stop or "")
    point = meeting_points.validate_meeting(session, ride, body.kind, body.point,
                                            stop_name=stop_name, user_id=user.id, booking_id=booking.id,
                                            skip_moderation=body.detour_fallback is not None and booking.traveler_name is not None)
    booking, ride = _relock(session, booking_id, ride.id)
    status = booking.status
    if status in (BookingStatus.done, BookingStatus.cancelled):
        raise herr(409, "Поездка закрыта — место уже не меняется",
                   "Сәфәр ябыҡ — урын инде үҙгәртелмәй", code="meeting_point_closed")
    if status == BookingStatus.onboard and body.kind == "pickup":
        raise herr(409, "Ты уже в машине — место посадки не меняется",
                   "Һин инде машиналаһың — ултырыу урыны үҙгәртелмәй", code="meeting_point_onboard")
    stop_name = (booking.pickup_stop or "") if body.kind == "pickup" else (booking.dropoff_stop or "")
    point = meeting_points.validate_meeting(session, ride, body.kind, body.point,
                                            stop_name=stop_name, user_id=user.id,
                                            booking_id=booking.id, skip_moderation=True)
    proposal = _proposal_body(body.kind, body.point, point)
    if body.detour_fallback is not None:
        proposal["detour_fallback"] = rideshare_detour.require_fallback(
            booking, ride, body.kind, body.detour_fallback, point,
        )
        if body.proposal_id and any(term["proposal_id"] == body.proposal_id
                                    for term in rideshare_detour.agreements(booking).values()):
            raise herr(409, "Заезд уже согласован — перечитай условия",
                       "Өҫтәмә инеү килешелгән инде — шарттарҙы яңынан уҡы", code="detour_agreed_point")
    else:
        rideshare_detour.protect_agreed_point(booking, body.kind)
    # Повтор своего же предложения: тот же id и то же содержимое — без побочек.
    if status in LIVE and booking.meet_proposal:
        try:
            old = json.loads(booking.meet_proposal)
        except (ValueError, TypeError):
            old = None
        if old and body.proposal_id and old.get("proposal_id") == body.proposal_id:
            if (old.get("point") == proposal["point"] and old.get("kind") == body.kind
                    and old.get("detour_fallback") == proposal.get("detour_fallback")):
                return _dto(session, booking_id, ride, user.id, already=True)
            raise herr(409, "Место только что изменилось — посмотри ещё раз",
                       "Урын хәҙер генә үҙгәрҙе — тағы ҡара", code="meeting_point_stale")
    if status == BookingStatus.pending:
        prefix = "meet_" if body.kind == "pickup" else "alight_"
        stored = tuple(getattr(booking, prefix + field) for field in ("lat", "lng", "note", "landmark_id"))
        if meeting_points.same_point(stored, point):
            return _dto(session, booking_id, ride, user.id, already=True)
    seasonal.require_available(session, ride, {body.kind: seasonal.choice(stop_name, point)},
                               config=settings, now=utcnow())
    if booking.meet_changes >= settings.meeting_point_max_changes and not (body.point and body.point.clear):
        raise herr(409, "Место уже меняли много раз — договорись в чате",
                   "Урын күп тапҡыр үҙгәртелде инде — чатта килеш", code="meeting_point_changes_limit")
    if status == BookingStatus.pending:
        # Ждёт подтверждения — применяем сразу (водитель ещё ничего не обещал).
        values = meeting_points.meeting_point_values(body.kind, point)
        values["meet_version"] = booking.meet_version + 1
        values["meet_changes"] = booking.meet_changes + 1
        values["meet_proposal"] = ""
        result = session.execute(
            update(Booking).where(Booking.id == booking.id,
                                  Booking.meet_version == body.base_version,
                                  Booking.status == BookingStatus.pending)
            .values(**values))
        if result.rowcount == 0:
            raise herr(409, "Место только что изменилось — посмотри ещё раз",
                       "Урын хәҙер генә үҙгәрҙе — тағы ҡара", code="meeting_point_stale")
        session.commit()
        return _dto(session, booking_id, ride, user.id)
    # confirmed/onboard — предложение; действует прежняя точка.
    now = utcnow()
    if body.detour_fallback is not None:
        rideshare_detour.require_new_passenger_detour(booking.traveler_name)
        rideshare_detour.require_requests_open(ride)
        deadline = rideshare_detour.require_submission_window(ride, now)
        proposal["submission_proof"] = {
            "submitted_at": now.isoformat(),
            "deadline_at": deadline.isoformat() if deadline is not None else None,
        }
    proposal_id = body.proposal_id or meeting_points.new_proposal_id()
    proposal.update({"proposal_id": proposal_id, "kind": body.kind,
                     "created_at": now.isoformat(), "author_id": user.id})
    result = session.execute(
        update(Booking).where(Booking.id == booking.id,
                              Booking.meet_version == body.base_version,
                              Booking.status.in_((BookingStatus.confirmed,) if body.kind == "pickup" else LIVE),
                              Booking.meet_proposal == booking.meet_proposal)
        .values(meet_proposal=json.dumps(proposal, ensure_ascii=False, sort_keys=True),
                meet_version=booking.meet_version + 1,
                meet_changes=booking.meet_changes + 1))
    if result.rowcount == 0:
        raise herr(409, "Место только что изменилось — посмотри ещё раз",
                   "Урын хәҙер генә үҙгәрҙе — тағы ҡара", code="meeting_point_stale")
    session.commit()
    _push(session, ride.driver_id, "Новое предложение", "Яңы тәҡдим",
          "Пассажир предлагает другое место встречи", "Пассажир башҡа осрашыу урынын тәҡдим итә", booking_id)
    return _dto(session, booking_id, ride, user.id)


def _detour_answer_already_saved(booking: Booking, body: AnswerIn) -> bool:
    return body.confirm_detour and body.accept and any(
        term["proposal_id"] == body.proposal_id and term["proposal_version"] == body.base_version
        for term in rideshare_detour.agreements(booking).values()
    )


def _require_answer_driver(ride: Ride, viewer_id: int) -> None:
    if ride.driver_id != viewer_id:
        raise herr(403, "Отвечать на предложение может только водитель",
                   "Тәҡдимгә тик йөрөтөүсе яуап бирә ала")


def _detour_measurement_unavailable():
    return herr(409, "Заезды на этом маршруте недоступны",
                "Был маршрутта өҫтәмә инеүҙәр әлегә мөмкин түгел.", code="detour_route_unavailable")


_LandmarkVersion = tuple[datetime, str]
_AddressMeasurement = tuple[AddressMeasurementPolicy, AddressDetourSnapshot, DetourMeasurement, _LandmarkVersion | None]


def _trusted_detour_landmark(
    session: Session, snapshot: AddressDetourSnapshot, *, lock: bool = False,
) -> _LandmarkVersion | None:
    if snapshot.landmark_id is None:
        return None
    query = select(PickupPoint.is_seed, PickupPoint.lat, PickupPoint.lng, PickupPoint.created_at, PickupPoint.city).where(
        PickupPoint.id == snapshot.landmark_id,
    )
    row = session.exec(query.with_for_update(read=True) if lock else query).one_or_none()
    if row is None:
        return None
    is_seed, lat, lng, created_at, city = row
    if is_seed is not True or (lat, lng) != snapshot.pin:
        return None
    return created_at, city


def _measure_pending_detour(
    session: Session, ride: Ride, booking: Booking, consent: AddressDetourAnswer,
) -> _AddressMeasurement | None:
    try:
        config = settings.model_copy()
        policy = read_address_measurement_policy(config)
        catalog = geo._entry(session)
        axis = select_address_axis(ride, catalog, policy.axes)
        snapshot = prepare_address_detour_snapshot(
            ride, booking, consent, catalog=catalog, axis=axis,
            agreement_enabled=config.rideshare_detour_agreement_enabled,
            v52_policy_enabled=config.rideshare_booking_policy_v52,
        )
        router = configured_osrm_router(config)
        if router is None:
            return None
        landmark = _trusted_detour_landmark(session, snapshot)
        # End the read transaction before OSRM. Only detached values are used until re-locking.
        session.rollback()
        road = snapshot.context
        measured = router.measure_address(road.before, snapshot.pin, road.after)
        return policy, snapshot, measured, landmark
    except DetourMeasurementUnavailable:
        return None


def _verify_address_measurement(
    session: Session, ride: Ride, booking: Booking, measurement: _AddressMeasurement | None,
) -> tuple[dict[str, str], dict[str, int | str] | None]:
    if measurement is None:
        raise _detour_measurement_unavailable()
    before, snapshot, measured, landmark = measurement
    try:
        config = settings.model_copy()
        policy = read_address_measurement_policy(config)
        if policy != before:
            raise _detour_measurement_unavailable()
        catalog = geo._entry(session)
        axis = select_address_axis(ride, catalog, policy.axes)
        recheck_address_detour_snapshot(
            snapshot, ride, booking, catalog=catalog, axis=axis,
            agreement_enabled=config.rideshare_detour_agreement_enabled,
            v52_policy_enabled=config.rideshare_booking_policy_v52,
        )
    except DetourMeasurementUnavailable:
        raise _detour_measurement_unavailable() from None
    proof = rideshare_detour.road_measurement_proof(measured)
    if proof is None:
        raise _detour_measurement_unavailable()
    if measured.extra_seconds > policy.max_extra_seconds:
        raise herr(409, "Заезды займут слишком много времени. Убери один.",
                   "Өҫтәмә инеүҙәр оҙаҡҡа һуҙыла. Берәйһен алып ташла.", code="detour_duration_limit")
    if (not measured.on_route and landmark is not None
            and landmark == _trusted_detour_landmark(session, snapshot, lock=True)):
        return proof, snapshot.shared_branch_passage()
    return proof, None


def _cap_unavailable():
    error = herr(409, "Заезды на этом маршруте недоступны",
                 "Был маршрутта өҫтәмә инеүҙәр әлегә мөмкин түгел.", code="detour_cap_unavailable")
    error.headers = {"Cache-Control": "no-store"}
    return error


def _update_answer_values(session, booking: Booking, base_version: int, values: dict) -> None:
    result = session.execute(
        update(Booking).where(Booking.id == booking.id, Booking.meet_version == base_version,
                              Booking.status.in_(LIVE), Booking.meet_proposal == booking.meet_proposal)
        .values(**values))
    if result.rowcount == 0:
        raise herr(409, "Место только что изменилось — посмотри ещё раз",
                   "Урын хәҙер генә үҙгәрҙе — тағы ҡара", code="meeting_point_stale")


def _answer_with_cap(session: Session, booking_id: int, user: User, body: AnswerIn):
    viewer_id = user.id
    try:
        verified = prepare_driver_cap_answer(
            session, booking_id, user, DriverCapAnswer(body.proposal_id, body.base_version,
                                                       body.cap_offer_id, body.cap_maximum_rubles),
        )
        if isinstance(verified, ReplayedDetourCapAnswer):
            return _dto(session, booking_id, verified.ride, viewer_id, already=True, detour_cap=detour_cap_receipt_out(verified.cap))

        booking, ride = verified.current.booking, verified.current.ride
        snap, cap = verified.current.evidence.snapshot, verified.cap
        proposal = json.loads(snap.raw_proposal)
        rideshare_detour.require_fallback(booking, ride, cap.kind, proposal["detour_fallback"], snap.pin)
        values = _apply_values_from_proposal(booking, cap.kind, proposal)
        values.update(
            meet_version=booking.meet_version + 1, meet_proposal="",
            detour_agreements_json=rideshare_detour.approved_terms(
                booking, cap.kind, proposal, body.base_version, shared_branch=snap.shared_branch_passage(),
                road_measurement=rideshare_detour.road_measurement_proof(verified.road.measurement),
                confirmed_at=verified.confirmed_at,
            ),
        )
        _update_answer_values(session, booking, body.base_version, values)
        recorded = finalize_driver_cap_after_agreement(session, verified)
        session.commit()
    except DetourMeasurementUnavailable:
        session.rollback()
        raise _cap_unavailable() from None
    _push(session, recorded.passenger_id, "Ответ водителя", "Йөрөтөүсөнөң яуабы",
          "Водитель согласился на новое место", "Йөрөтөүсе яңы урынға риҙа", booking_id)
    return _dto(session, booking_id, ride, viewer_id, detour_cap=detour_cap_receipt_out(recorded))


@router.post("/bookings/{booking_id}/meeting-point/answer")
def answer(body: AnswerIn, booking_id: int,
           user: User = Depends(current_user), session: Session = Depends(get_session)):
    if body.cap_offer_id is not None:
        return _answer_with_cap(session, booking_id, user, body)

    viewer_id = user.id
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    _require_answer_driver(ride, viewer_id)
    ride_id = ride.id
    detour_consent = body.accept and body.confirm_detour
    requires_measurement = (detour_consent and settings.rideshare_detour_address_measurement_enabled
                            and not settings.rideshare_detour_cap_http_enabled)
    measurement = None
    if (requires_measurement and booking.traveler_name is None
            and not _detour_answer_already_saved(booking, body)
            and not seasonal.proposal_is_paused(session, ride, booking, meeting_points._safe_proposal(booking.meet_proposal)
                                                or {}, config=settings, now=utcnow())):
        consent = AddressDetourAnswer(viewer_id, body.proposal_id, body.base_version, body.accept, body.confirm_detour)
        measurement = _measure_pending_detour(session, ride, booking, consent)

    booking, ride = _relock(session, booking_id, ride_id)
    if booking is None or ride is None or booking.ride_id != ride.id:
        raise herr(404, "Бронь не найдена", "Урын һаҡлау табылманы")
    _require_answer_driver(ride, viewer_id)
    if _detour_answer_already_saved(booking, body):
        if settings.rideshare_detour_cap_http_enabled and any(
            proof is not None and proof.proposal_id == body.proposal_id
            for proof in (read_detour_cap_receipt(session, booking_id, kind, body.base_version) for kind in ("pickup", "dropoff"))
        ):
            raise _cap_unavailable()
        return _dto(session, booking_id, ride, viewer_id, already=True)
    if detour_consent and settings.rideshare_detour_cap_http_enabled:
        raise _cap_unavailable()
    if not booking.meet_proposal and not body.confirm_detour:
        return _dto(session, booking_id, ride, viewer_id, already=True)
    try:
        proposal = json.loads(booking.meet_proposal)
    except (ValueError, TypeError):
        proposal = None
    if not proposal or proposal.get("proposal_id") != body.proposal_id:
        raise herr(409, "Место только что изменилось — посмотри ещё раз",
                   "Урын хәҙер генә үҙгәрҙе — тағы ҡара", code="meeting_point_stale")
    kind = proposal.get("kind")
    if booking.status == BookingStatus.onboard and kind != "dropoff":
        raise herr(409, "Пассажир уже в машине — меняется только высадка",
                   "Пассажир инде машинала — тик төшөү урыны үҙгәрә", code="meeting_point_onboard")
    if booking.status not in LIVE:
        raise herr(409, "Поездка закрыта — место уже не меняется",
                   "Сәфәр ябыҡ — урын инде үҙгәртелмәй", code="meeting_point_closed")
    values = {"meet_version": booking.meet_version + 1, "meet_proposal": ""}
    if body.accept:
        fallback = proposal.get("detour_fallback")
        if body.confirm_detour != (fallback is not None):
            raise herr(409, "Проверь условия и отдельно подтверди заезд",
                       "Шарттарҙы тикшер һәм өҫтәмә инеүҙе айырым раҫла", code="detour_consent_required")
        choices = seasonal.proposal_choices(booking, proposal)
        if fallback is not None:
            rideshare_detour.require_new_passenger_detour(booking.traveler_name)
            point = proposal["point"]
            rideshare_detour.require_fallback(booking, ride, kind, fallback, (point.get("lat"), point.get("lng")))
            shared_branch = None
            road_measurement = None
            if requires_measurement or settings.rideshare_detour_address_measurement_enabled:
                if measurement is None:
                    # The preflight deliberately skips routing to a paused proposal.
                    seasonal.require_available(session, ride, choices, config=settings, now=utcnow())
                road_measurement, shared_branch = _verify_address_measurement(session, ride, booking, measurement)
            values["detour_agreements_json"] = rideshare_detour.approved_terms(
                booking, kind, proposal, body.base_version, shared_branch=shared_branch, road_measurement=road_measurement,
            )
        else:
            rideshare_detour.protect_agreed_point(booking, kind)
        values.update(_apply_values_from_proposal(booking, kind, proposal))
        seasonal.require_available(session, ride, choices, config=settings, now=utcnow())
    _update_answer_values(session, booking, body.base_version, values)
    session.commit()
    if body.accept:
        _push(session, booking.passenger_id, "Ответ водителя", "Йөрөтөүсөнөң яуабы",
              "Водитель согласился на новое место", "Йөрөтөүсе яңы урынға риҙа", booking_id)
    else:
        _push(session, booking.passenger_id, "Ответ водителя", "Йөрөтөүсөнөң яуабы",
              "Водитель оставил прежнее место — договоритесь в чате", "Йөрөтөүсе иҫке урынды ҡалдырҙы — чатта килешегеҙ", booking_id)
    return _dto(session, booking_id, ride, viewer_id)


@router.post("/bookings/{booking_id}/meeting-point/withdraw")
def withdraw(body: WithdrawIn, booking_id: int,
             user: User = Depends(current_user), session: Session = Depends(get_session)):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise herr(403, "Отозвать предложение может только пассажир",
                   "Тәҡдимде тик пассажир кире ала ала")
    booking, ride = _relock(session, booking_id, ride.id)
    if booking.status not in LIVE:
        raise herr(409, "Поездка закрыта — место уже не меняется",
                   "Сәфәр ябыҡ — урын инде үҙгәртелмәй", code="meeting_point_closed")
    if not booking.meet_proposal:
        return _dto(session, booking_id, ride, user.id, already=True)
    try:
        proposal = json.loads(booking.meet_proposal)
    except (ValueError, TypeError):
        proposal = None
    if not proposal or proposal.get("proposal_id") != body.proposal_id:
        raise herr(409, "Место только что изменилось — посмотри ещё раз",
                   "Урын хәҙер генә үҙгәрҙе — тағы ҡара", code="meeting_point_stale")
    if booking.status == BookingStatus.onboard and proposal.get("kind") != "dropoff":
        raise herr(409, "Ты уже в машине — отзывается только высадка",
                   "Һин инде машиналаһың — тик төшөү урыны кире алына", code="meeting_point_onboard")
    result = session.execute(
        update(Booking).where(Booking.id == booking.id,
                              Booking.meet_version == body.base_version,
                              Booking.status.in_(LIVE),
                              Booking.meet_proposal == booking.meet_proposal)
        .values(meet_proposal="", meet_version=booking.meet_version + 1))
    if result.rowcount == 0:
        raise herr(409, "Место только что изменилось — посмотри ещё раз",
                   "Урын хәҙер генә үҙгәрҙе — тағы ҡара", code="meeting_point_stale")
    session.commit()
    _push(session, ride.driver_id, "Предложение отозвано", "Тәҡдим кире алынды",
          "Пассажир отозвал предложение о месте", "Пассажир урын тәҡдимен кире алды", booking_id)
    return _dto(session, booking_id, ride, user.id)


def _proposal_body(kind: str, raw: Optional[MeetingIn], validated: Optional[tuple]) -> dict:
    """Публичное тело предложения: точка уже проверена; clear — «снять свою точку»."""
    if raw is not None and raw.clear:
        return {"point": {"clear": True}}
    if validated is None:
        return {"point": {"clear": True}}
    lat, lng, note, landmark_id = validated
    return {"point": {"lat": lat, "lng": lng, "note": note, "landmark_id": landmark_id, "clear": False}}


def _apply_values_from_proposal(booking: Booking, kind: str, proposal: dict) -> dict:
    p = proposal.get("point") or {}
    point = None if p.get("clear") else (p.get("lat"), p.get("lng"), p.get("note") or "", p.get("landmark_id"))
    values = meeting_points.meeting_point_values(kind, point)
    if kind == "pickup" and (values["meet_lat"], values["meet_lng"]) != (booking.meet_lat, booking.meet_lng):
        values.update(meeting_points.reset_pickup_arrival(booking))
    return values
