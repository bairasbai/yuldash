"""Read a sealed synthetic junction through the actual private HTTP endpoint."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from queue import Queue
from threading import Barrier
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import Session, select

from app import geo, idempotency, ride_stops, rideshare_detour
from app.config import settings
from app.db import engine
from app.models import Booking, Notification, PickupPoint, Ride, User
from app.rideshare_detour_contribution_models import DetourContributionObservation
from app.rideshare_detour_contribution_observation import store_detour_contribution_observation
from app.rideshare_detour_scheduled_seal import seal_observed_detour_group_under_ride_lock
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride
from app.routers import meeting_shortfall_junction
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
    # The historical geometry fixture has only the two lookup indexes.
    # HTTP stop parsing uses the complete catalog, even on a cold cache.
    rows = source.get("rows")
    if rows is None:
        rows = dict.fromkeys(item for entries in source["namesakes"].values() for item in entries)
    exact = source.get("exact")
    if exact is None:
        exact = {key: entries[0] for key, entries in source["namesakes"].items() if entries}
    return {
        **source,
        "rows": [replacement if item == row else item for item in rows],
        "exact": {key: replacement if item == row else item for key, item in exact.items()},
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


def _choice(client, case, terms_key, key, role="passenger"):
    return client.post(
        f"/bookings/{case.booking_id}/commands/v1/choose-detour-shortfall-junction",
        headers={**case.actors[role]["auth"], "Idempotency-Key": key}, json={"terms_key": terms_key},
    )


def _intent(client, case, key):
    return client.get(f"/command-intents/{key}", headers=case.actors["passenger"]["auth"]).json()


def _notices(case):
    with Session(engine) as session:
        return session.exec(select(Notification).where(Notification.user_id == case.actors["driver"]["id"],
                            Notification.ref_kind == "booking", Notification.ref_id == case.booking_id)
                            .order_by(Notification.id)).all()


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


@postgres
@pytest.mark.parametrize("side", ["pickup", "dropoff"])
def test_explicit_choice_restores_only_the_original_stop_then_replays_after_off(
    client, contribution_case, monkeypatch, side,  # noqa: F811
):
    case = contribution_case
    identifier = _prepare(case, monkeypatch, side)
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", False)
    assert "terms_key" not in _preview(client, case).json()
    assert _choice(client, case, "1" * 64, f"cmd1_{uuid4()}").status_code == 404
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", True)
    staged = []
    monkeypatch.setattr(meeting_shortfall_junction, "send_recorded_notification",
                        lambda session, note, **_: staged.append(note.id))
    with Session(engine) as session, session.begin():
        booking = session.get(Booking, case.booking_id)
        booking.control_call_at = case.clock[0]
        booking.arriving_at = case.clock[0]
        booking.arrival_verified = True
    before, original_ride, original_proof = _state(case, identifier)
    old_notices = _notices(case)
    preview = _preview(client, case).json()
    assert preview["stop"] == JUNCTIONS[side][0] and preview["side"] == side
    assert preview["meeting_version"] == before["meet_version"]
    for role in ("passenger", "driver"):
        response = client.get(f"/bookings/{case.booking_id}/detour", headers=case.actors[role]["auth"])
        assert response.status_code == 200
        assert response.json().get("shortfall_junction_preview_enabled") is (True if role == "passenger" else None)
        assert "terms_key" not in response.json()
    terms = preview["terms_key"]
    assert _choice(client, case, terms, f"cmd1_{uuid4()}", "driver").status_code == 403
    invalid = f"cmd1_{uuid4()}"
    assert _choice(client, case, "0" * 64, invalid).status_code == 409
    rejected = _intent(client, case, invalid)
    assert rejected["state"] == "rejected" and rejected["target_id"] == case.booking_id
    assert rejected["payload_hash"] == idempotency.fingerprint(
        idempotency.Scope.BOOKING_DETOUR_SHORTFALL_JUNCTION, case.booking_id, {"terms_key": "0" * 64},
    )
    assert _state(case, identifier) == (before, original_ride, original_proof)

    key = f"cmd1_{uuid4()}"
    chosen = _choice(client, case, terms, key)
    assert chosen.status_code == 200 and chosen.headers["cache-control"] == "no-store", chosen.text
    current, ride, proof = _state(case, identifier)
    changed_prefix, retained_prefix = ("meet_", "alight_") if side == "pickup" else ("alight_", "meet_")
    for point_field, empty in (("lat", None), ("lng", None), ("note", ""), ("landmark_id", None)):
        assert current[changed_prefix + point_field] == empty
        assert current[retained_prefix + point_field] == before[retained_prefix + point_field]
    assert current["detour_agreements_json"] == ""
    assert current["meet_version"] == before["meet_version"] + 1
    for field in ("price", "seats", "pay_amount", "pay_method", "paid", "pickup_stop", "dropoff_stop", "status"):
        assert current[field] == before[field]
    if side == "pickup":
        assert current["arriving_at"] is current["control_call_at"] is None
        assert not current["arrival_verified"]
        assert current["control_call_epoch"] == before["control_call_epoch"] + 1
    else:
        for field in ("arriving_at", "control_call_at", "arrival_verified", "control_call_epoch"):
            assert current[field] == before[field]
    assert (ride, proof) == (original_ride, original_proof)
    assert _choice(client, case, terms, f"cmd1_{uuid4()}").status_code == 409

    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", False)
    replay = _choice(client, case, terms, key)
    assert replay.status_code == 200
    assert _choice(client, case, "0" * 64, key).status_code == 409
    receipt = _intent(client, case, key)
    assert (receipt["state"], receipt["scope"], receipt["ref_id"]) == (
        "applied", "booking.detour_shortfall_junction", case.booking_id,
    )
    assert receipt["target_id"] == case.booking_id
    assert receipt["payload_hash"] == idempotency.fingerprint(
        idempotency.Scope.BOOKING_DETOUR_SHORTFALL_JUNCTION, case.booking_id, {"terms_key": terms},
    )
    driver_view = client.get(f"/command-intents/{key}", headers=case.actors["driver"]["auth"]).json()
    assert driver_view["state"] == "unseen"
    assert "payload_hash" not in driver_view and "target_id" not in driver_view
    notices = _notices(case)
    assert len(notices) == len(old_notices) + 1 and staged == [notices[-1].id]
    assert _state(case, identifier) == (current, original_ride, original_proof)


@postgres
@pytest.mark.parametrize("same_key", [False, True])
def test_two_passenger_submissions_choose_once(client, contribution_case, monkeypatch, same_key):  # noqa: F811
    case = contribution_case
    identifier = _prepare(case, monkeypatch, "pickup")
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", True)
    monkeypatch.setattr(meeting_shortfall_junction, "send_recorded_notification", lambda *_, **__: None)
    preview = _preview(client, case)
    assert preview.status_code == 200, preview.text
    terms = preview.json()["terms_key"]
    old_booking, old_ride, old_proof = _state(case, identifier)
    count = len(_notices(case))
    gate = Barrier(2, timeout=10)
    first = f"cmd1_{uuid4()}"
    second = first if same_key else f"cmd1_{uuid4()}"

    def act(key):
        gate.wait()
        return _choice(client, case, terms, key).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = sorted(executor.map(act, (first, second)))
    assert results == ([200, 200] if same_key else [200, 409])
    booking, ride, proof = _state(case, identifier)
    assert booking["meet_version"] == old_booking["meet_version"] + 1
    assert (ride, proof) == (old_ride, old_proof)
    assert len(_notices(case)) == count + 1


@postgres
def test_junction_choice_and_penalty_free_cancellation_are_exclusive(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    identifier = _prepare(case, monkeypatch, "pickup")
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_cancel_enabled", True)
    monkeypatch.setattr(meeting_shortfall_junction, "send_recorded_notification", lambda *_, **__: None)
    junction = _preview(client, case)
    auth = case.actors["passenger"]["auth"]
    cancelled = client.get(f"/bookings/{case.booking_id}/detour/shortfall/cancel-preview", headers=auth)
    assert junction.status_code == cancelled.status_code == 200
    before, _, original_proof = _state(case, identifier)
    count = len(_notices(case))
    gate = Barrier(2, timeout=10)

    def choose():
        gate.wait()
        return _choice(client, case, junction.json()["terms_key"], f"cmd1_{uuid4()}").status_code

    def cancel():
        gate.wait()
        return client.post(
            f"/bookings/{case.booking_id}/commands/v1/cancel-detour-shortfall",
            headers={**auth, "Idempotency-Key": f"cmd1_{uuid4()}"}, json={"terms_key": cancelled.json()["terms_key"]},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        choice_future, cancel_future = executor.submit(choose), executor.submit(cancel)
        choice_status, cancel_status = choice_future.result(timeout=15), cancel_future.result(timeout=15)
    assert sorted((choice_status, cancel_status)) == [200, 409]
    booking, _, proof = _state(case, identifier)
    assert proof == original_proof
    if choice_status == 200:
        assert booking["status"] == "confirmed" and booking["detour_agreements_json"] == ""
        assert booking["meet_version"] == before["meet_version"] + 1
        assert len(_notices(case)) == count + 1
    else:
        assert booking["status"] == "cancelled" and booking["cancel_reason"] == "detour_shortfall"
        assert booking["meet_version"] == before["meet_version"]
        assert all(note.title_ru != "Пассажир выбрал запасную остановку" for note in _notices(case))


@postgres
@pytest.mark.parametrize(("change", "expected"), [("departure", 409), ("payment", 409), ("off", 404)])
def test_junction_choice_rechecks_after_waiting_for_mutations(client, contribution_case, monkeypatch, change, expected):  # noqa: F811
    case = contribution_case
    identifier = _prepare(case, monkeypatch, "pickup")
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", True)
    preview = _preview(client, case)
    assert preview.status_code == 200
    body = meeting_shortfall_junction.JunctionChoice(terms_key=preview.json()["terms_key"])
    key = f"cmd1_{uuid4()}"
    requested = idempotency.CommandInput(key, body.model_dump())
    before, _, original_proof = _state(case, identifier)
    notices = len(_notices(case))
    waiting = Queue()

    def choose(session):
        user = session.get(User, case.actors["passenger"]["id"])
        with pytest.raises(HTTPException) as refused:
            meeting_shortfall_junction.choose_shortfall_junction(case.booking_id, body, user, session, requested)
        return refused.value.status_code

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if change == "payment":
            booking = holder.get(Booking, case.booking_id, with_for_update=True)
        else:
            ride = holder.get(Ride, case.ride_id, with_for_update=True)
        pending_choice = pool.submit(_contend, waiting, choose)
        try:
            _wait_on_holder(holder, pid, waiting, pending_choice)
            if change == "departure":
                ride.actual_departed_at = case.clock[0]
            elif change == "payment":
                booking.paid = True
            else:
                monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", False)
            holder.commit()
        finally:
            holder.rollback()
        assert pending_choice.result(timeout=5) == expected
    booking_after, _, proof = _state(case, identifier)
    if change == "payment":
        assert booking_after["paid"]
        booking_after["paid"] = before["paid"]
    assert booking_after == before and proof == original_proof
    assert len(_notices(case)) == notices
    assert _intent(client, case, key)["state"] == ("unseen" if change == "off" else "rejected")


@postgres
def test_junction_choice_rolls_back_when_the_notice_cannot_be_saved(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    identifier = _prepare(case, monkeypatch, "pickup")
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", True)
    sent = []
    monkeypatch.setattr(meeting_shortfall_junction, "send_recorded_notification",
                        lambda session, note, **_: sent.append(note.id))
    terms = _preview(client, case).json()["terms_key"]
    key = f"cmd1_{uuid4()}"
    before = _state(case, identifier)
    count = len(_notices(case))
    stage_notice = meeting_shortfall_junction.stage_notification

    def fail_notice(session, *args, **kwargs):
        stage_notice(session, *args, **kwargs)
        session.flush()
        raise RuntimeError("synthetic notification write failure")

    with monkeypatch.context() as broken:
        broken.setattr(meeting_shortfall_junction, "stage_notification", fail_notice)
        with pytest.raises(RuntimeError, match="synthetic notification write failure"):
            _choice(client, case, terms, key)
    assert _intent(client, case, key)["state"] == "unseen"
    assert _state(case, identifier) == before and len(_notices(case)) == count and not sent

    assert _choice(client, case, terms, key).status_code == 200
    assert _intent(client, case, key)["state"] == "applied"
    assert len(_notices(case)) == count + 1 and sent == [_notices(case)[-1].id]
