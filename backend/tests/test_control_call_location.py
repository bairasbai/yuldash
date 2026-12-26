"""Control-call privacy at the live WebSocket boundary, including missed wakeups."""

from contextlib import ExitStack
from datetime import timedelta

import fakeredis
import pytest
from sqlmodel import Session, select

from app import instant_service, trip_wake
from app.db import engine
from app.models import Booking, BookingStatus, Incident, Ride, UserRole
from app.routers import location
from app.timeutil import utcnow
from test_rideshare_control_call import clock, fixture, reconcile, review_revision
from test_segment_seats import _pax


@pytest.mark.parametrize("lost_wake", [False, True])
@pytest.mark.parametrize("support_first", [False, True])
def test_open_channels_recheck_disputed_seat(client, user_factory, clock, monkeypatch, lost_wake, support_first):
    clock[0] = utcnow() - timedelta(minutes=1)
    driver, passenger, rid, bid = fixture(user_factory, clock)
    other = _pax(user_factory, "Обычный пассажир")
    admin = user_factory("Модератор канала", role=UserRole.admin)
    with Session(engine) as session:
        session.get(Ride, rid).seats_left = 0
        second = Booking(ride_id=rid, passenger_id=other["id"], status=BookingStatus.confirmed)
        session.add(second)
        session.flush()
        second_id = second.id
        session.commit()

    monkeypatch.setattr(instant_service, "_redis_override", fakeredis.FakeStrictRedis(decode_responses=True))
    # Direct sends have an explicit quality acknowledgement. Inspect the fallback separately.
    monkeypatch.setattr(location, "CAR_FEED_SEC", 120)
    forwarded = []
    broadcast = location.manager.broadcast

    async def observe(key, frame):
        if frame.get("type") == "loc":
            forwarded.append((key, frame["ts"]))
        await broadcast(key, frame)

    monkeypatch.setattr(location.manager, "broadcast", observe)
    if lost_wake:
        monkeypatch.setattr(trip_wake, "poked_since", lambda *_: False)

    with ExitStack() as stack:
        def channel(booking_id, actor):
            ws = stack.enter_context(client.websocket_connect(f"/ws/trip/{booking_id}/location"))
            ws.send_json({"type": "auth", "token": actor["token"]})
            return ws

        def send(ws, target, seq, visible):
            ws.send_json({"type": "loc", "lat": 52.7, "lng": 58.6, "ts": seq, "seq": seq})
            assert ws.receive_json() == {"type": "location_quality", "seq": seq, "accepted": True}
            assert ((target, seq) in forwarded) is visible

        d = channel(bid, driver)
        ordinary = channel(second_id, driver)
        def both(seq, visible):
            send(p, -2 * bid, seq, visible)
            if visible:
                assert d.receive_json()["ts"] == seq
            send(d, -2 * bid - 1, seq + 1, visible)
            if visible:
                assert p.receive_json()["ts"] == seq + 1

        # The driver's socket must be registered before the first passenger transmission.
        send(d, -2 * bid - 1, 1, True)
        p = channel(bid, passenger)
        both(2, True)
        send(ordinary, -2 * second_id - 1, 4, True)
        assert reconcile(client, driver, bid, True).status_code == 200
        both(5, False)
        send(ordinary, -2 * second_id - 1, 7, True)
        with Session(engine) as session:
            assert location.driver_point_for_booking(session, session.get(Booking, bid), session.get(Ride, rid)) is None
            iid = session.exec(select(Incident.id).where(Incident.booking_id == bid)).one()
        if support_first:
            body = {"resolution": "boarded", "note": "Посадка подтверждена.",
                    "expected_control_call_review_revision": review_revision(client, admin, iid)}
            assert client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"], json=body).status_code == 200
        else:
            assert client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"],
                               json={"status": "boarded"}).status_code == 200
        both(8, True)
        if not support_first:
            assert client.post(f"/rides/{rid}/complete", headers=driver["auth"]).status_code == 200
            both(10, False)
