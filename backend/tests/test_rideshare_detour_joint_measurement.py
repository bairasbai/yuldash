"""One private OSRM measurement followed by a separately owned PostgreSQL write check."""

from dataclasses import replace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app.config import Settings
from app.db import engine
from app.models import Booking, BookingStatus, PickupPoint, Ride, User
from app.rideshare_detour_joint_measurement import (
    JointDetourCapIntent, measure_joint_detour_cap, recheck_joint_detour_cap_under_locks,
)
from app.rideshare_detour_scheduled_policy import activate_scheduled_detour_policy
from app.rideshare_detour_snapshot_models import DetourGroupSnapshot, DetourReferenceRevision, DetourScheduledPolicy
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import CUTOFF, OBSERVED, joint_case  # noqa: F401
from test_rideshare_detour_osrm import _reply
from test_rideshare_detour_route import A, B, C, D, axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


def _intent(case):
    return JointDetourCapIntent(case.booking_id, "agreement-pickup", 1, "agreement-dropoff", 2)


def _transport(visit=None, failure=None):
    requests = []

    def respond(request):
        points = tuple(tuple(reversed(tuple(map(float, pair.split(",")))))
                       for pair in request.url.path.rsplit("/", 1)[1].split(";"))
        requests.append(points)
        if visit is not None:
            visit(len(requests))
        if len(points) == 4:
            return httpx.Response(200, json=_reply(points, (400, 900, 400), (40, 90, 30)))
        assert len(points) == 6
        if failure == "timeout":
            raise httpx.ReadTimeout("Synthetic OSRM timed out", request=request)
        version = "different-graph" if failure == "graph" else "synthetic-graph"
        return httpx.Response(200, json=_reply(
            points, (400, 300, 350, 1349, 400), (40, 30, 35, 55, 30), version=version,
        ))

    return httpx.MockTransport(respond), requests


def _measure(case, transport, *, actor="passenger", role="passenger", intent=None):
    return measure_joint_detour_cap(
        engine, _intent(case) if intent is None else intent, case.actors[actor]["id"],
        role=role, config=case.config, transport=transport,
    )


def _recheck(session, case, measured, *, actor="passenger", role="passenger", intent=None):
    return recheck_joint_detour_cap_under_locks(
        session, _intent(case) if intent is None else intent, session.get(User, case.actors[actor]["id"]),
        measured, role=role, config=case.config,
    )


@postgres
@pytest.mark.parametrize(
    "approved_request,actor,role,anchors",
    [(False, "passenger", "passenger", (A, B, C, D)), (True, "driver", "driver", (D, C, B, A))],
    indirect=["approved_request"],
)
def test_two_route_reads_release_every_lock_before_returning_a_writer_quote(current_joint, actor, role, anchors):
    def prove_unlocked(_):
        with Session(engine) as contender:
            ride = contender.exec(select(Ride).where(Ride.id == current_joint.ride_id).with_for_update(nowait=True)).one()
            booking = contender.exec(
                select(Booking).where(Booking.id == current_joint.booking_id).with_for_update(nowait=True),
            ).one()
            landmarks = (booking.meet_landmark_id, booking.alight_landmark_id)
            assert ride.id == booking.ride_id
            assert len(contender.exec(
                select(PickupPoint.id).where(PickupPoint.id.in_(landmarks)).order_by(PickupPoint.id)
                .with_for_update(nowait=True),
            ).all()) == 2
            assert contender.exec(select(DetourReferenceRevision.id).with_for_update(nowait=True)).one() == 1
            assert contender.exec(select(DetourScheduledPolicy.id).with_for_update(nowait=True)).one() == 1

    transport, requests = _transport(prove_unlocked)
    measured = _measure(current_joint, transport, actor=actor, role=role)
    assert measured is not None
    assert measured.intent == _intent(current_joint) and measured.actor_id == current_joint.actors[actor]["id"]
    assert requests == [anchors, (*anchors[:2], *measured.evidence.request.pins, *anchors[2:])]
    assert len(set(measured.evidence.request.pins)) == 2

    with Session(engine) as writer:
        result = _recheck(writer, current_joint, measured, actor=actor, role=role)
        assert result is not None and result.quote.road == measured.road
        assert result.quote.maximum_rubles == 10 and result.quote.rate == measured.policy.rate
        assert len(result.quote.evidence.request.members) == 1
        assert (result.current.booking.price, result.current.booking.pay_amount) == (700, 650)
        with Session(engine) as contender, pytest.raises(OperationalError) as held:
            contender.exec(select(Ride.id).where(Ride.id == current_joint.ride_id).with_for_update(nowait=True)).one()
        assert held.value.orig.pgcode == "55P03"
        writer.rollback()
        prove_unlocked(0)


@postgres
@pytest.mark.parametrize("change", ["cancel", "terms", "rate", "landmark", "cutoff", "sealed", "policy"])
def test_writer_rejects_changes_between_measurement_authority_and_write(current_joint, change):
    def mutate(call_index):
        if call_index != 1:
            return
        if change == "rate":
            current_joint.config.rideshare_detour_cap_rate_generation += 1
        elif change == "cutoff":
            current_joint.clock[0] = CUTOFF
        else:
            with Session(engine) as session:
                ride = session.get(Ride, current_joint.ride_id)
                if change == "cancel":
                    session.get(Booking, current_joint.booking_id).status = BookingStatus.cancelled
                elif change == "terms":
                    ride.terms_version += 1
                elif change == "landmark":
                    session.get(PickupPoint, current_joint.pickup_id).lat += 0.002
                elif change == "sealed":
                    session.add(DetourGroupSnapshot(
                        ride_id=ride.id, ride_terms_version=ride.terms_version,
                        planned_depart_at=ride.depart_at, cutoff_at=CUTOFF,
                        captured_at=OBSERVED, reason="early_departure",
                    ))
                else:
                    current_joint.config.rideshare_detour_address_axes += " "
                    generation = session.get(DetourScheduledPolicy, 1).generation
                    assert activate_scheduled_detour_policy(session, current_joint.config, expected_generation=generation)
                session.commit()

    transport, requests = _transport(mutate)
    measured = _measure(current_joint, transport)
    assert measured is not None and len(requests) == 2
    with Session(engine) as writer:
        assert _recheck(writer, current_joint, measured) is None
        assert writer.in_transaction()
        booking = writer.get(Booking, current_joint.booking_id)
        assert (booking.price, booking.pay_amount) == (700, 650)


@postgres
@pytest.mark.parametrize("failure", ["timeout", "graph"])
def test_incomplete_measurement_produces_no_value_and_retries_on_a_fresh_measurement(current_joint, failure):
    transport, requests = _transport(failure=failure)
    assert _measure(current_joint, transport) is None
    assert len(requests) == 2
    retry, retry_requests = _transport()
    measured = _measure(current_joint, retry)
    assert measured is not None and len(retry_requests) == 2
    with Session(engine) as writer:
        assert _recheck(writer, current_joint, measured) is not None


@postgres
@pytest.mark.parametrize("actor,role", [("other", "participant"), ("passenger", "driver"), ("driver", "passenger")])
def test_forbidden_actors_cannot_start_an_osrm_request(current_joint, actor, role):
    transport, requests = _transport()
    with pytest.raises(HTTPException) as denied:
        _measure(current_joint, transport, actor=actor, role=role)
    assert denied.value.status_code == 403
    assert requests == []


@postgres
def test_different_intent_actor_or_role_does_not_consume_the_caller_transaction(current_joint):
    transport, requests = _transport()
    measured = _measure(current_joint, transport)
    assert measured is not None and len(requests) == 2
    changed = replace(_intent(current_joint), dropoff_proposal_version=1)
    with Session(engine) as writer:
        booking = writer.get(Booking, current_joint.neighbor_id)
        previous_version = booking.meet_version
        booking.meet_version += 1
        assert _recheck(writer, current_joint, measured, intent=changed) is None
        assert _recheck(writer, current_joint, measured, actor="driver", role="driver") is None
        assert _recheck(writer, current_joint, measured, role="participant") is None
        assert writer.in_transaction() and booking.meet_version == previous_version + 1
        with Session(engine) as reader:
            assert reader.get(Booking, booking.id).meet_version == previous_version


@postgres
def test_an_old_side_or_disabled_policy_cannot_start_an_osrm_request(current_joint):
    transport, requests = _transport()
    changed = replace(_intent(current_joint), dropoff_proposal_id="old-dropoff")
    assert _measure(current_joint, transport, intent=changed) is None
    current_joint.config.rideshare_detour_cap_http_enabled = False
    assert _measure(current_joint, transport) is None
    assert requests == []


@pytest.mark.skipif(engine.dialect.name == "postgresql", reason="requires SQLite")
def test_sqlite_cannot_start_an_osrm_request():
    intent = JointDetourCapIntent(1, "p", 1, "d", 2)
    transport, requests = _transport()
    assert measure_joint_detour_cap(
        engine, intent, 1, role="participant", config=Settings(_env_file=None), transport=transport,
    ) is None
    assert requests == []
