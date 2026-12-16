"""Two independently verified detours keep separate obligations when one falls short."""

import json
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlmodel import Session, select

from app import geo, ride_stops, rideshare_detour
from app.config import settings
from app.db import engine
from app.models import Booking, LedgerEntry, Payment, PickupPoint, Ride, Settlement
from app.rideshare_detour_cap_api import read_detour_cap_api_policy
from app.rideshare_detour_cap_models import DetourCapReceipt
from app.rideshare_detour_contribution_measurement import measure_detour_contribution
from app.rideshare_detour_contribution_models import (
    DetourContributionObservation,
    DetourContributionObservationMember,
)
from app.rideshare_detour_contribution_observation import store_detour_contribution_observation
from app.rideshare_detour_group import _passage_key
from app.rideshare_detour_route import current_shared_branch_passage
from app.rideshare_detour_scheduled_policy import active_scheduled_policy, activate_scheduled_detour_policy
from app.rideshare_detour_scheduled_seal import seal_observed_detour_group_under_ride_lock
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride
from app.routers import meeting_shortfall_junction
from test_rideshare_detour_contribution_measurement import _record_composition, contribution_case  # noqa: F401
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import joint_offer  # noqa: F401
from test_rideshare_detour_osrm import _reply
from test_rideshare_detour_route import A, B, B_IN_DISTRICT, C, D, axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401
from test_rideshare_detour_shortfall_junction import _notices


SIDES = {
    "pickup": ("junction-pickup", B_IN_DISTRICT, ("Альфа", B_IN_DISTRICT), (54.16, 56.16)),
    "dropoff": ("junction-dropoff", "Гамма", ("Гамма", "Дельта"), (54.36, 56.36)),
}


def _has_trigger(connection, table, trigger):
    return connection.execute(text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_trigger WHERE tgrelid = to_regclass(:table) AND tgname = :trigger
        )
    """), {"table": table, "trigger": trigger}).scalar_one()


@pytest.fixture
def migrated_contribution_case(client, request, monkeypatch):
    # TestClient creates tables from metadata. The historical PG tests also require
    # the real tracking triggers and the inactive policy singleton from migrations.
    revisions = ScriptDirectory.from_config(Config("alembic.ini"))
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        if not _has_trigger(connection, "detourgroupobservation", "detour_observation_enroll"):
            revisions.get_revision("dx_detour_observation_changes").module.upgrade()
        if not _has_trigger(connection, "pickuppoint", "detour_reference_insert"):
            revisions.get_revision("dy_detour_reference_revision").module.upgrade()
        revisions.get_revision("dz_detour_scheduled_policy").module.upgrade()
    # The original fixture activates its policy through the production API.
    fresh_catalog = geo.fresh_catalog
    case = request.getfixturevalue("contribution_case")
    synthetic = request.getfixturevalue("catalog")
    pickup, = ride_stops._lookup_place(synthetic, B_IN_DISTRICT)
    dropoff, = ride_stops._lookup_place(synthetic, "Гамма")
    junction_coordinates = {pickup.id: B, dropoff.id: C}
    rows = {row.id: row for group in synthetic["namesakes"].values() for row in group}

    # The measurement-only fixture replaces fresh_catalog with a partial index.
    # HTTP also needs the exact-name index, so let the real builder index test rows.
    with Session(engine) as session, session.begin():
        inserted = []
        for identifier, row in rows.items():
            lat, lng = junction_coordinates.get(identifier, (row.lat, row.lng))
            place = Settlement(
                name_ru=row.name_ru, name_ba=row.name_ba, district=row.district, region=row.region,
                kind=row.kind, lat=lat, lng=lng,
            )
            session.add(place)
            inserted.append(place)
        session.flush()
        inserted_ids = [place.id for place in inserted]
    monkeypatch.setattr(geo, "fresh_catalog", fresh_catalog)
    geo.invalidate_cache()
    try:
        yield case
    finally:
        with Session(engine) as session, session.begin():
            for identifier in inserted_ids:
                session.delete(session.get(Settlement, identifier))
        geo.invalidate_cache()


def _set_independent_edges(case, shortfalls):
    config = case.config
    config.rideshare_detour_contribution_read_enabled = True
    wire_axis, = json.loads(config.rideshare_detour_address_axes)
    wire_axis["slots"] = []
    wire_axis["shared_visit_orders"] = []
    with Session(engine) as session, session.begin():
        places = geo.fresh_catalog(session)
        ride = session.get(Ride, case.ride_id)
        ride.from_lat, ride.from_lng = A
        ride.to_lat, ride.to_lng = D
        ride.waypoints = f"{B_IN_DISTRICT} | Гамма"
        assert ride_stops.parse_stops(ride, places) == [B_IN_DISTRICT, "Гамма"]
        booking = session.get(Booking, case.booking_id)
        booking.pickup_stop, booking.dropoff_stop = B_IN_DISTRICT, "Гамма"
        original_terms = rideshare_detour.agreements(booking)
        landmarks = {
            "pickup": session.get(PickupPoint, booking.meet_landmark_id),
            "dropoff": session.get(PickupPoint, booking.alight_landmark_id),
        }
        for side, (branch, fallback, edge, point) in SIDES.items():
            landmark = landmarks[side]
            landmark.lat, landmark.lng = point
            prefix = "meet" if side == "pickup" else "alight"
            setattr(booking, f"{prefix}_lat", point[0])
            setattr(booking, f"{prefix}_lng", point[1])
            wire_axis["slots"].append({
                "stop": fallback,
                "kind": side,
                "edge": list(edge),
                "area": {
                    "latitude": [point[0] - 0.01, point[0] + 0.01],
                    "longitude": [point[1] - 0.01, point[1] + 0.01],
                },
                "shared_branches": [{"id": branch, "landmark_ids": [landmark.id]}],
            })
            wire_axis["shared_visit_orders"].append({
                "edge": list(edge),
                "branch_id": branch,
                "forward_landmark_ids": [landmark.id],
                "reverse_landmark_ids": [landmark.id],
                "minimum_travelers": 3 if side in shortfalls else 2,
                "junction_stop": fallback,
            })

        config.rideshare_detour_address_axes = json.dumps([wire_axis])
        selected_axis, = read_detour_cap_api_policy(config).address.axes
        passages = {}
        for side, (_, fallback, _, _) in SIDES.items():
            verified = current_shared_branch_passage(
                ride, booking, side, catalog=places, axis=selected_axis, landmark=landmarks[side],
            )
            passage = _passage_key(verified)
            assert passage is not None
            passages[side] = passage
            original_terms[side] = {**original_terms[side], "fallback": fallback, "shared_branch": verified}
        assert passages["pickup"][2] != passages["dropoff"][2]
        booking.detour_agreements_json = json.dumps(original_terms)
        generation, _ = active_scheduled_policy(session)
        assert activate_scheduled_detour_policy(session, config, expected_generation=generation)
    return passages


def _road_for_side(side, split):
    anchors = (A, B, C, D)
    pin = SIDES[side][3]
    via = anchors[:split] + (pin,) + anchors[split:]
    baseline_meters = (400, 900, 400)
    baseline_seconds = (40, 90, 30)
    requests = []

    def with_detour(values, extra):
        replaced = values[split - 1]
        first_half = replaced // 2
        return values[:split - 1] + (first_half, replaced - first_half + extra) + values[split:]

    def reply(request):
        raw_points = request.url.path.rsplit("/", 1)[1].split(";")
        points = tuple(tuple(reversed(tuple(map(float, value.split(","))))) for value in raw_points)
        requests.append(points)
        if points == anchors:
            return httpx.Response(200, json=_reply(points, baseline_meters, baseline_seconds))
        assert points == via
        return httpx.Response(200, json=_reply(
            points, with_detour(baseline_meters, 1099), with_detour(baseline_seconds, 40),
        ))

    return httpx.MockTransport(reply), requests, [anchors, via]


def _seal_both_proofs(case, passages, *, pickup_neighbor_id=None):
    _record_composition(case)
    evidence_ids = {}
    cutoffs = set()
    for side, passage in passages.items():
        transport, requests, expected_requests = _road_for_side(side, passage[2])
        measured = measure_detour_contribution(
            engine, case.ride_id, passage, config=case.config, transport=transport,
        )
        assert requests == expected_requests, f"{side}: incomplete OSRM requests ({len(requests)})"
        assert measured is not None, f"{side}: OSRM responses were not accepted"
        assert measured.capture.request.passage == passage
        expected = {(case.booking_id, side)}
        if side == "pickup" and pickup_neighbor_id is not None:
            expected.add((pickup_neighbor_id, side))
        agreements = measured.capture.request.agreements
        assert [(agreement.booking_id, agreement.kind) for agreement, _ in agreements] == sorted(expected)
        cutoffs.add(measured.capture.cutoff_at)
        with Session(engine) as session, session.begin():
            observation = store_detour_contribution_observation(session, measured, config=case.config)
            assert observation is not None and observation.junction_proof_json
            evidence_ids[side] = observation.id
    cutoff, = cutoffs
    case.clock[0] = cutoff + timedelta(seconds=1)
    with Session(engine) as session, session.begin():
        ride = lock_detour_snapshot_ride(session, case.ride_id)
        assert seal_observed_detour_group_under_ride_lock(session, ride, config=case.config, clock=lambda: case.clock[0])
    return evidence_ids


def _state(case, evidence_ids):
    with Session(engine) as session:
        booking = session.get(Booking, case.booking_id)
        ride = session.get(Ride, case.ride_id)
        evidence = {}
        members = {}
        for side, identifier in evidence_ids.items():
            evidence[side] = session.get(DetourContributionObservation, identifier).model_dump()
            members[side] = session.get(
                DetourContributionObservationMember, (identifier, case.booking_id),
            ).model_dump()
        caps = {
            receipt.kind: receipt.model_dump()
            for receipt in session.exec(select(DetourCapReceipt).where(DetourCapReceipt.booking_id == booking.id))
        }
        assert not session.exec(select(Payment.id).where(Payment.booking_id == booking.id)).all()
        assert not session.exec(select(LedgerEntry.id).where(LedgerEntry.booking_id == booking.id)).all()
        return (booking.model_dump(), ride.model_dump(), evidence, members, caps)


def _prepare_shortfall(case, monkeypatch, shortfalls):
    passages = _set_independent_edges(case, shortfalls)
    identifiers = _seal_both_proofs(case, passages)
    assert len(set(identifiers.values())) == 2
    _enable_shortfall_junction(case, monkeypatch)
    return identifiers


def _enable_shortfall_junction(case, monkeypatch):
    for key in (
        "rideshare_booking_policy_v52", "rideshare_detour_agreement_enabled", "rideshare_detour_address_measurement_enabled",
        "rideshare_detour_address_axes", "rideshare_detour_address_limit_seconds", "rideshare_detour_osrm_enabled",
        "rideshare_detour_osrm_url", "rideshare_detour_osrm_max_snap_meters",
        "rideshare_detour_contribution_observation_enabled", "rideshare_detour_contribution_read_enabled",
    ):
        monkeypatch.setattr(settings, key, getattr(case.config, key))
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", True)
    monkeypatch.setattr(meeting_shortfall_junction, "send_recorded_notification", lambda *_a, **_kw: None)


def _preview_side(client, case, side=None, role="passenger"):
    params = {} if side is None else {"side": side}
    return client.get(f"/bookings/{case.booking_id}/detour/shortfall/junction-preview",
                      headers=case.actors[role]["auth"], params=params)


def _choose_side(client, case, side, terms_key, key=None):
    return client.post(f"/bookings/{case.booking_id}/commands/v1/choose-detour-shortfall-junction",
                       headers={**case.actors["passenger"]["auth"], "Idempotency-Key": key or f"cmd1_{uuid4()}"},
                       json={"side": side, "terms_key": terms_key})


def _detour_state(client, case):
    response = client.get(f"/bookings/{case.booking_id}/detour", headers=case.actors["passenger"]["auth"])
    assert response.status_code == 200, response.text
    return response.json()


@postgres
@pytest.mark.parametrize("shortfall_side", ["pickup", "dropoff"])
def test_verified_junction_changes_only_its_independent_detour_side(
    client, migrated_contribution_case, monkeypatch, shortfall_side,
):
    case = migrated_contribution_case
    identifiers = _prepare_shortfall(case, monkeypatch, {shortfall_side})

    before, ride, evidence, members, caps = _state(case, identifiers)
    unchanged_side = "dropoff" if shortfall_side == "pickup" else "pickup"
    for side, minimum in ((shortfall_side, 3), (unchanged_side, 2)):
        assert evidence[side]["fixed_at"] is not None
        assert (evidence[side]["confirmed_travelers"], evidence[side]["minimum_travelers"]) == (2, minimum)
        assert members[side]["maximum_rubles"] == caps[side]["maximum_rubles"]
        assert members[side]["cap_offer_id"] == caps[side]["offer_id"]
    detour = _detour_state(client, case)
    assert {entry["sides"][0]: entry["minimum_status"] for entry in detour["contributions"]} == {
        shortfall_side: "shortfall",
        unchanged_side: "met",
    }
    assert detour["shortfall_junction_sides"] == [shortfall_side]
    assert "shortfall_junction_preview_enabled" not in detour

    assert _preview_side(client, case).status_code == 409
    assert _preview_side(client, case, unchanged_side).status_code == 409
    assert _preview_side(client, case, shortfall_side, role="driver").status_code == 403
    preview = _preview_side(client, case, shortfall_side)
    assert preview.status_code == 200, preview.text
    assert preview.headers["cache-control"] == "no-store"
    choice = preview.json()
    assert (choice["side"], choice["stop"], choice["meeting_version"]) == (
        shortfall_side, SIDES[shortfall_side][1], before["meet_version"],
    )
    assert _state(case, identifiers) == (before, ride, evidence, members, caps)
    notices_before = len(_notices(case))
    assert _choose_side(client, case, unchanged_side, choice["terms_key"]).status_code == 409
    key = f"cmd1_{uuid4()}"
    chosen = _choose_side(client, case, shortfall_side, choice["terms_key"], key)
    assert chosen.status_code == 200, chosen.text
    after, same_ride, same_evidence, same_members, same_caps = _state(case, identifiers)
    assert json.loads(after["detour_agreements_json"]) == {
        unchanged_side: json.loads(before["detour_agreements_json"])[unchanged_side],
    }
    changed_prefix, retained_prefix = ("meet_", "alight_") if shortfall_side == "pickup" else ("alight_", "meet_")
    for suffix in ("lat", "lng", "landmark_id", "note"):
        assert after[changed_prefix + suffix] == ("" if suffix == "note" else None)
        assert after[retained_prefix + suffix] == before[retained_prefix + suffix]
    assert after["meet_version"] == before["meet_version"] + 1
    for field in ("price", "pay_amount", "seats", "pay_method", "paid", "status", "pickup_stop", "dropoff_stop"):
        assert after[field] == before[field]
    assert (same_ride, same_evidence, same_members, same_caps) == (ride, evidence, members, caps)
    assert len(_notices(case)) == notices_before + 1
    assert _detour_state(client, case)["contributions"] == [
        entry for entry in detour["contributions"] if entry["sides"] == [unchanged_side]
    ]

    monkeypatch.setattr(settings, "rideshare_detour_shortfall_junction_choice_enabled", False)
    assert _choose_side(client, case, shortfall_side, choice["terms_key"], key).status_code == 200
    assert _state(case, identifiers) == (after, ride, evidence, members, caps)
    assert len(_notices(case)) == notices_before + 1


@postgres
@pytest.mark.parametrize("first_side, second_side", [("pickup", "dropoff"), ("dropoff", "pickup")])
def test_two_shortfalls_require_a_fresh_preview_for_the_second_junction(
    client, migrated_contribution_case, monkeypatch, first_side, second_side,
):
    case = migrated_contribution_case
    ids = _prepare_shortfall(case, monkeypatch, set(SIDES))
    assert set(_detour_state(client, case)["shortfall_junction_sides"]) == set(SIDES)
    before, ride, evidence, members, caps = _state(case, ids)
    old_second = _preview_side(client, case, second_side).json()["terms_key"]
    first = _preview_side(client, case, first_side).json()["terms_key"]
    notices = len(_notices(case))
    assert _choose_side(client, case, first_side, first).status_code == 200
    assert _choose_side(client, case, second_side, old_second).status_code == 409
    fresh = _preview_side(client, case, second_side)
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["meeting_version"] == before["meet_version"] + 1
    assert fresh.json()["terms_key"] != old_second
    assert _choose_side(client, case, second_side, fresh.json()["terms_key"]).status_code == 200
    after, *remaining = _state(case, ids)
    assert after["detour_agreements_json"] == ""
    assert after["meet_version"] == before["meet_version"] + 2
    assert (after["price"], after["seats"], after["pay_amount"]) == (
        before["price"], before["seats"], before["pay_amount"],
    )
    assert remaining == [ride, evidence, members, caps]
    assert len(_notices(case)) == notices + 2


@postgres
@pytest.mark.parametrize("changed", ["version", "pin"])
def test_junction_transition_never_reuses_a_stale_preserved_side(
    client, migrated_contribution_case, monkeypatch, changed,
):
    case = migrated_contribution_case
    _prepare_shortfall(case, monkeypatch, set(SIDES))
    chosen = _preview_side(client, case, "pickup").json()["terms_key"]
    assert _choose_side(client, case, "pickup", chosen).status_code == 200
    with Session(engine) as session, session.begin():
        booking = session.get(Booking, case.booking_id)
        if changed == "version":
            booking.meet_version += 1
        else:
            booking.alight_lat += 0.0001
    assert _detour_state(client, case)["contributions"] == []
    assert _preview_side(client, case, "dropoff").status_code == 409


def test_junction_transition_migration_keeps_older_bookings_and_recorded_choices():
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(
        "ei_detour_junction_transition",
    ).module
    temporary = create_engine("sqlite://")
    with temporary.begin() as connection:
        connection.execute(text("CREATE TABLE booking (id INTEGER PRIMARY KEY)"))
        connection.execute(text("INSERT INTO booking (id) VALUES (1)"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            assert connection.execute(text(
                "SELECT id, detour_junction_transition_json FROM booking",
            )).one() == (1, "")
            connection.execute(text("UPDATE booking SET detour_junction_transition_json = '{}'"))
            with pytest.raises(RuntimeError, match="Preserve recorded junction transitions"):
                migration.downgrade()
            connection.execute(text("UPDATE booking SET detour_junction_transition_json = ''"))
            migration.downgrade()
            assert [column["name"] for column in inspect(connection).get_columns("booking")] == ["id"]
            assert connection.execute(text("SELECT id FROM booking")).scalar_one() == 1
    temporary.dispose()
