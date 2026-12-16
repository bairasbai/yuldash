"""Exercise the early choice against measured, unsealed synthetic evidence."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import rideshare_detour_departure_preparation
from app.config import Settings, settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride
from app.routers import bookings, meeting_shortfall_junction, rides
from app.rideshare_detour_contribution_measurement import measure_detour_contribution
from app.rideshare_detour_contribution_models import DetourContributionObservation
from app.rideshare_detour_contribution_observation import store_detour_contribution_observation
from app.rideshare_detour_preparation_models import DetourDeparturePreparation
from app.rideshare_detour_scheduled_seal import seal_observed_detour_group_under_ride_lock
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride, read_detour_snapshot
from test_rideshare_detour_contribution_measurement import (
    _confirm, _measure, _record_composition, _set_minimum, contribution_case,  # noqa: F401
)
from test_rideshare_detour_cover_consent import _body as _cover_body, _money, _submit
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import joint_offer  # noqa: F401
from test_rideshare_detour_joint_measurement import _transport
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401
from test_rideshare_detour_shortfall_cancel import _post as _cancel, _preview as _cancel_preview
from test_rideshare_independent_detour_shortfall import (
    _choose_side, _preview_side, _road_for_side, _set_independent_edges, migrated_contribution_case,  # noqa: F401
)


_PREPARATION = "rideshare_detour_early_departure_preparation_enabled"


def _driver(client, case, *, prepare=False, role="driver"):
    method = client.post if prepare else client.get
    return method(f"/rides/{case.ride_id}/detour/departure-preparation", headers=case.actors[role]["auth"])


def _passenger(client, case, *, role="passenger"):
    return client.get(f"/bookings/{case.booking_id}/detour/departure-preparation", headers=case.actors[role]["auth"])


def _depart(client, case):
    return client.post(f"/rides/{case.ride_id}/depart", headers=case.actors["driver"]["auth"])


def _enable_preparation(case, monkeypatch):
    for flag in (
        "rideshare_booking_policy_v52", "rideshare_detour_agreement_enabled", "rideshare_detour_address_measurement_enabled",
        "rideshare_detour_address_axes", "rideshare_detour_address_limit_seconds", "rideshare_detour_osrm_enabled",
        "rideshare_detour_osrm_url", "rideshare_detour_osrm_max_snap_meters", "rideshare_detour_contribution_observation_enabled",
        "rideshare_detour_cap_rate_generation", "rideshare_detour_cap_rubles_per_km",
        "rideshare_detour_cap_receipts_enabled", "rideshare_detour_cap_http_enabled", "rideshare_detour_cap_quote_seconds",
    ):
        monkeypatch.setattr(settings, flag, getattr(case.config, flag))
    for flag in (
        _PREPARATION, "rideshare_enabled", "rideshare_detour_contribution_read_enabled",
        "rideshare_detour_shortfall_cancel_enabled", "rideshare_detour_shortfall_cover_preview_enabled",
        "rideshare_detour_shortfall_cover_consent_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)
    monkeypatch.setattr(rideshare_detour_departure_preparation, "detour_observation_time", lambda _: case.clock[0])
    monkeypatch.setattr(rides, "utcnow", lambda: case.clock[0])
    monkeypatch.setattr(bookings, "utcnow", lambda: case.clock[0])


def _seed_early_proof(case, monkeypatch, min_travelers):
    _set_minimum(case, min_travelers)
    _confirm(case)
    _record_composition(case)
    transport, _ = _transport()
    measured = _measure(case, transport)
    assert measured is not None
    with Session(engine) as session, session.begin():
        evidence = store_detour_contribution_observation(session, measured, config=case.config)
        assert evidence is not None and evidence.confirmed_travelers == 2
        observation_id = evidence.id
    case.clock[0] += timedelta(seconds=1)
    _enable_preparation(case, monkeypatch)
    return observation_id, measured.capture.cutoff_at


def test_early_preparation_defaults_off(client, user_factory):
    assert Settings.model_fields[_PREPARATION].default is False
    auth = user_factory("Отключённая подготовка")["auth"]
    for method, path in (
        (client.get, "/rides/1/detour/departure-preparation"),
        (client.post, "/rides/1/detour/departure-preparation"),
        (client.get, "/bookings/1/detour/departure-preparation"),
    ):
        response = method(path, headers=auth)
        assert response.status_code == 404 and response.headers["cache-control"] == "no-store"
        assert response.json()["detail"]["code"] == "detour_departure_preparation_off"


@postgres
def test_driver_preparation_and_owner_cover_allow_one_departure(client, migrated_contribution_case, monkeypatch):  # noqa: F811
    case = migrated_contribution_case
    identifier, _ = _seed_early_proof(case, monkeypatch, 3)
    with Session(engine) as session:
        before = session.get(Booking, case.booking_id).model_dump()
    assert _driver(client, case).json()["state"] == "preparation_required"
    assert _depart(client, case).json()["detail"]["code"] == "detour_departure_preparation_required"
    assert _passenger(client, case).json() == {"preparation_id": None, "shortfalls": [], "choice_pending": False}
    assert _driver(client, case, prepare=True, role="passenger").status_code == 403
    assert _passenger(client, case, role="driver").status_code == 403
    assert _passenger(client, case, role="other").status_code == 403

    first = _driver(client, case, prepare=True)
    assert first.status_code == 200, first.text
    state = first.json()
    assert state["state"] == "passenger_choice_pending" and state["pending_bookings"] == 1
    assert _driver(client, case, prepare=True).json() == _driver(client, case).json() == state
    assert _passenger(client, case).json() == {
        "preparation_id": state["preparation_id"], "choice_pending": True,
        "shortfalls": [{"sides": ["pickup", "dropoff"], "confirmed_travelers": 2, "minimum_travelers": 3}],
    }
    assert _depart(client, case).json()["detail"]["code"] == "detour_departure_passenger_choice_pending"
    with Session(engine) as session:
        assert session.get(Ride, case.ride_id).actual_departed_at is None
        assert session.get(Booking, case.booking_id).model_dump() == before
        assert session.get(DetourContributionObservation, identifier).fixed_at is None
        assert read_detour_snapshot(session, case.ride_id) is None
        rows = session.exec(select(DetourDeparturePreparation).where(DetourDeparturePreparation.ride_id == case.ride_id)).all()
        assert [row.id for row in rows] == [state["preparation_id"]]

    body = _cover_body(client, case)
    assert _submit(client, case, body, key=f"cmd1_{uuid4()}", role="driver").status_code == 403
    key = f"cmd1_{uuid4()}"
    accepted = _submit(client, case, body, key=key)
    assert accepted.status_code == 200, accepted.text
    assert _submit(client, case, body, key=key).json() == accepted.json()
    assert _driver(client, case).json() == {**state, "pending_bookings": 0, "state": "ready"}
    assert _passenger(client, case).json()["choice_pending"] is False
    with Session(engine) as session:
        assert session.get(Booking, case.booking_id).model_dump() == before
    assert _money(case) == ([], [])
    departed = _depart(client, case)
    assert departed.status_code == 200, departed.text
    assert _depart(client, case).json() == departed.json()
    assert _passenger(client, case).status_code == 409


@postgres
def test_cutoff_closes_preparation_and_uses_the_scheduled_snapshot(client, migrated_contribution_case, monkeypatch):  # noqa: F811
    case = migrated_contribution_case
    _, cutoff = _seed_early_proof(case, monkeypatch, 3)
    assert _driver(client, case, prepare=True).json()["state"] == "passenger_choice_pending"
    early = _cancel_preview(client, case).json()["terms_key"]
    case.clock[0] = cutoff + timedelta(seconds=1)
    with Session(engine) as session, session.begin():
        ride = lock_detour_snapshot_ride(session, case.ride_id)
        snapshot = seal_observed_detour_group_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
        assert snapshot is not None and snapshot.reason == "scheduled"
    assert _driver(client, case).json() == {"state": "scheduled", "preparation_id": None, "pending_bookings": 0}
    assert _passenger(client, case).json()["shortfalls"] == []
    assert _cancel(client, case, early, f"cmd1_{uuid4()}").status_code == 409
    with Session(engine) as session:
        assert session.get(Ride, case.ride_id).actual_departed_at is None
        assert session.get(Booking, case.booking_id).status == BookingStatus.confirmed
    final = _cancel_preview(client, case).json()["terms_key"]
    assert early != final
    assert _cancel(client, case, final, f"cmd1_{uuid4()}").status_code == 200


@postgres
@pytest.mark.parametrize("reason", ["met", "cancellation_disabled", "booking_changed", "payment_obligation"])
def test_unaffected_departure_stays_available(client, migrated_contribution_case, monkeypatch, reason):  # noqa: F811
    case = migrated_contribution_case
    _seed_early_proof(case, monkeypatch, 2 if reason == "met" else 3)
    if reason == "cancellation_disabled":
        monkeypatch.setattr(settings, "rideshare_detour_shortfall_cancel_enabled", False)
    if reason == "payment_obligation":
        with Session(engine) as session, session.begin():
            session.get(Booking, case.booking_id).paid = True
    if reason == "booking_changed":
        assert _driver(client, case, prepare=True).json()["state"] == "passenger_choice_pending"
        early = _cancel_preview(client, case).json()["terms_key"]
        with Session(engine) as session, session.begin():
            session.get(Booking, case.booking_id).meet_version += 1
        assert _cancel(client, case, early, f"cmd1_{uuid4()}").status_code == 409
    assert _driver(client, case).json() == {"state": "clear", "preparation_id": None, "pending_bookings": 0}
    assert _depart(client, case).status_code == 200


@postgres
def test_prepared_shortfall_allows_free_cancel_without_departure(client, migrated_contribution_case, monkeypatch):  # noqa: F811
    case = migrated_contribution_case
    _seed_early_proof(case, monkeypatch, 3)
    assert _driver(client, case, prepare=True).json()["state"] == "passenger_choice_pending"
    preview = _cancel_preview(client, case)
    assert preview.status_code == 200 and preview.json()["consequence"] == "no_penalty"
    terms_key, command_key = preview.json()["terms_key"], f"cmd1_{uuid4()}"
    cancelled = _cancel(client, case, terms_key, command_key)
    assert cancelled.status_code == 200, cancelled.text
    assert _cancel(client, case, terms_key, command_key).json() == cancelled.json()
    assert _passenger(client, case).status_code == 409
    with Session(engine) as session:
        assert session.get(Ride, case.ride_id).actual_departed_at is None
        assert session.get(Booking, case.booking_id).status == BookingStatus.cancelled
        assert read_detour_snapshot(session, case.ride_id) is None
    assert _money(case) == ([], [])
    assert _driver(client, case).json()["state"] == "clear"


@postgres
def test_prepared_shortfall_uses_a_verified_junction(client, migrated_contribution_case, monkeypatch):  # noqa: F811
    case = migrated_contribution_case
    passages = _set_independent_edges(case, {"pickup"})
    _record_composition(case)
    for side, passage in passages.items():
        transport, seen, expected = _road_for_side(side, passage[2])
        measured = measure_detour_contribution(engine, case.ride_id, passage, config=case.config, transport=transport)
        assert measured is not None and seen == expected
        with Session(engine) as session, session.begin():
            evidence = store_detour_contribution_observation(session, measured, config=case.config)
            assert evidence is not None and evidence.junction_proof_json
    case.clock[0] += timedelta(seconds=1)
    _enable_preparation(case, monkeypatch)
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", True)
    monkeypatch.setattr(meeting_shortfall_junction, "send_recorded_notification", lambda *_a, **_kw: None)
    assert _driver(client, case, prepare=True).json()["state"] == "passenger_choice_pending"
    assert _preview_side(client, case, side="dropoff").status_code == 409
    preview = _preview_side(client, case, side="pickup")
    assert preview.status_code == 200, preview.text
    terms_key, command_key = preview.json()["terms_key"], f"cmd1_{uuid4()}"
    chosen = _choose_side(client, case, "pickup", terms_key, key=command_key)
    assert chosen.status_code == 200, chosen.text
    assert _choose_side(client, case, "pickup", terms_key, key=command_key).json() == chosen.json()
    with Session(engine) as session:
        assert session.get(Ride, case.ride_id).actual_departed_at is None
        assert session.get(Booking, case.booking_id).status == BookingStatus.confirmed
        assert read_detour_snapshot(session, case.ride_id) is None
    assert _money(case) == ([], [])
