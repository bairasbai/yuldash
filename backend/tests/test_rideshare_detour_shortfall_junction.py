"""Read a sealed synthetic junction through the actual private HTTP endpoint."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from queue import Queue

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import Session

from app import geo, ride_stops, rideshare_detour
from app.config import settings
from app.db import engine
from app.models import Booking, PickupPoint, Ride, User
from app.rideshare_detour_contribution_models import DetourContributionObservation
from app.rideshare_detour_contribution_observation import store_detour_contribution_observation
from app.rideshare_detour_scheduled_seal import seal_observed_detour_group_under_ride_lock
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride
from app.routers.meeting_shortfall_junction import preview_shortfall_junction
from test_rideshare_detour_contribution_measurement import (
    _measure, _record_composition, _set_minimum, contribution_case,  # noqa: F401
)
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import joint_offer  # noqa: F401
from test_rideshare_detour_joint_passenger import _contend, _wait_on_holder
from test_rideshare_detour_osrm import _reply
from test_rideshare_detour_route import A, B, B_IN_DISTRICT, C, D, axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


JUNCTIONS = {"pickup": (B_IN_DISTRICT, B), "dropoff": ("Гамма", C)}


def _catalog_at_stop(source, name, point):
    row, = ride_stops._lookup_place(source, name)
    replacement = replace(row, lat=point[0], lng=point[1])
    return {
        "namesakes": {key: [replacement if item == row else item for item in entries]
                      for key, entries in source["namesakes"].items()},
        "with_district": {key: replacement if item == row else item for key, item in source["with_district"].items()},
    }


def _road(request):
    points = tuple(tuple(reversed(tuple(map(float, value.split(",")))))
                   for value in request.url.path.rsplit("/", 1)[1].split(";"))
    if len(points) == 4:
        return httpx.Response(200, json=_reply(points, (400, 900, 400), (40, 90, 30)))
    assert len(points) == 5
    return httpx.Response(200, json=_reply(points, (400, 650, 1349, 400), (40, 65, 65, 30)))


def _prepare(case, monkeypatch, side, minimum=3):
    fallback, point = JUNCTIONS[side]
    case.config.rideshare_detour_contribution_read_enabled = True
    with Session(engine) as session, session.begin():
        source = geo.fresh_catalog(session)
        ride = session.get(Ride, case.ride_id)
        ride.from_lat, ride.from_lng = A
        ride.to_lat, ride.to_lng = D
        ride.waypoints = f"{B_IN_DISTRICT} | Гамма"
        booking = session.get(Booking, case.booking_id)
        booking.pickup_stop = B_IN_DISTRICT
        selected = rideshare_detour.agreements(booking)[side]
        booking.detour_agreements_json = json.dumps({side: {**selected, "fallback": fallback}})
    monkeypatch.setattr(geo, "fresh_catalog", lambda _: _catalog_at_stop(source, fallback, point))
    _set_minimum(case, minimum, junction_stop=fallback)
    _record_composition(case)
    measured = _measure(case, httpx.MockTransport(_road))
    assert measured is not None
    with Session(engine) as session, session.begin():
        evidence = store_detour_contribution_observation(session, measured, config=case.config)
        assert evidence is not None and evidence.junction_proof_json and evidence.confirmed_travelers == 2
        identifier = evidence.id
    case.clock[0] = measured.capture.cutoff_at + timedelta(seconds=1)
    with Session(engine) as session, session.begin():
        ride = lock_detour_snapshot_ride(session, case.ride_id)
        assert seal_observed_detour_group_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
    for flag in (
        "rideshare_booking_policy_v52", "rideshare_detour_agreement_enabled", "rideshare_detour_address_measurement_enabled",
        "rideshare_detour_address_axes", "rideshare_detour_address_limit_seconds", "rideshare_detour_osrm_enabled",
        "rideshare_detour_osrm_url", "rideshare_detour_osrm_max_snap_meters",
        "rideshare_detour_contribution_observation_enabled", "rideshare_detour_contribution_read_enabled",
    ):
        monkeypatch.setattr(settings, flag, getattr(case.config, flag))
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_enabled", True)
    return identifier


def _preview(client, case, role="passenger"):
    headers = case.actors[role]["auth"] if role else {}
    return client.get(f"/bookings/{case.booking_id}/detour/shortfall/junction-preview", headers=headers)


def _state(case, identifier):
    with Session(engine) as session:
        booking = session.get(Booking, case.booking_id)
        ride = session.get(Ride, case.ride_id)
        evidence = session.get(DetourContributionObservation, identifier)
        return booking.model_dump(), ride.model_dump(), evidence.model_dump()


@postgres
@pytest.mark.parametrize("side", ["pickup", "dropoff"])
def test_passenger_gets_only_the_original_verified_fallback(client, contribution_case, monkeypatch, side):  # noqa: F811
    case = contribution_case
    identifier = _prepare(case, monkeypatch, side)
    before = _state(case, identifier)
    preview = _preview(client, case)
    assert preview.status_code == 200, preview.text
    assert preview.json() == {"stop": JUNCTIONS[side][0], "side": side}
    assert preview.headers["cache-control"] == "no-store"
    for role, status in (("driver", 403), ("other", 403), (None, 401)):
        refused = _preview(client, case, role)
        assert refused.status_code == status
        assert refused.headers["cache-control"] == "no-store"
        assert "stop" not in refused.json()
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_enabled", False)
    off = _preview(client, case)
    assert off.status_code == 404 and off.headers["cache-control"] == "no-store"
    assert _state(case, identifier) == before


@postgres
@pytest.mark.parametrize("change", [
    "unset", "unchecked", "other_district", "other_point", "moved_catalog", "old_policy",
    "other_side", "ordinary_offer", "detour_offer", "schedule", "departed", "paid", "minimum_met",
])
def test_junction_refuses_stale_or_conflicting_evidence(client, contribution_case, monkeypatch, change):  # noqa: F811
    case = contribution_case
    identifier = _prepare(case, monkeypatch, "pickup", minimum=2 if change == "minimum_met" else 3)
    if change == "moved_catalog":
        with Session(engine) as session:
            source = geo.fresh_catalog(session)
        monkeypatch.setattr(geo, "fresh_catalog", lambda _: _catalog_at_stop(source, B_IN_DISTRICT, (B[0], B[1] + 0.00001)))
    with Session(engine) as session, session.begin():
        evidence = session.get(DetourContributionObservation, identifier)
        booking = session.get(Booking, case.booking_id)
        if change == "unset":
            evidence.junction_proof_json = None
        elif change == "unchecked":
            evidence.junction_checked = False
        elif change in ("other_district", "other_point"):
            proof = json.loads(evidence.junction_proof_json)
            proof.update({"district": "чужой"} if change == "other_district" else {"point": [B[0], B[1] + 0.00001]})
            evidence.junction_proof_json = json.dumps(proof, separators=(",", ":"))
        elif change == "old_policy":
            evidence.policy_generation += 1
        elif change == "other_side":
            agreements = rideshare_detour.agreements(booking)
            agreements["dropoff"] = {"proposal_id": "other-agreement"}
            booking.detour_agreements_json = json.dumps(agreements)
        elif change == "ordinary_offer":
            booking.meet_proposal = '{"proposal_id":"other-point"}'
        elif change == "detour_offer":
            agreement = rideshare_detour.agreements(booking)["pickup"]
            booking.detour_fallback_offers_json = json.dumps([{
                "offer_id": "pending-junction", "kind": "pickup", "agreement_id": agreement["proposal_id"],
                "agreement_version": agreement["proposal_version"], "fallback": agreement["fallback"],
                "revision": 1, "offered_at": case.clock[0].isoformat(),
            }])
        elif change == "schedule":
            booking.schedule_offer_state = "pending"
        elif change == "departed":
            session.get(Ride, case.ride_id).actual_departed_at = case.clock[0]
        elif change == "paid":
            booking.paid = True
    before = _state(case, identifier)
    refused = _preview(client, case)
    assert refused.status_code == 409, refused.text
    assert refused.headers["cache-control"] == "no-store"
    assert _state(case, identifier) == before


@postgres
@pytest.mark.parametrize(("change", "expected"), [("departure", 409), ("off_at_ride", 404), ("off_at_landmark", 404)])
def test_junction_uses_authority_after_waiting_for_locks(contribution_case, monkeypatch, change, expected):  # noqa: F811
    case = contribution_case
    _prepare(case, monkeypatch, "pickup")
    waiting = Queue()

    def preview(session):
        user = session.get(User, case.actors["passenger"]["id"])
        with pytest.raises(HTTPException) as refused:
            preview_shortfall_junction(case.booking_id, user, session)
        return refused.value.status_code

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if change == "off_at_landmark":
            holder.get(PickupPoint, case.pickup_id, with_for_update=True)
        else:
            ride = holder.get(Ride, case.ride_id, with_for_update=True)
        pending_preview = pool.submit(_contend, waiting, preview)
        try:
            _wait_on_holder(holder, pid, waiting, pending_preview)
            if change == "departure":
                ride.actual_departed_at = case.clock[0]
            else:
                monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_enabled", False)
            holder.commit()
        finally:
            holder.rollback()
        assert pending_preview.result(timeout=5) == expected
