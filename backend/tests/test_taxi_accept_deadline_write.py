"""An unchanged offer can expire while pickup settlement prepares the write."""

from datetime import timedelta
from uuid import uuid4

import pytest
import test_instant
from sqlalchemy import literal
from sqlmodel import Session, select
from test_instant import _offered_order

from app import instant_service as isv
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S
from app.taxi_accept_attempt import AttemptKey, Outcome, stage
from app.taxi_accept_attempt_models import TaxiAcceptAttempt

fake_redis = test_instant.fake_redis


@pytest.mark.parametrize("stage_test_evidence", [False, True])
def test_offer_deadline_crossed_inside_pickup_work_aborts_assignment(
    client, user_factory, fake_redis, monkeypatch, stage_test_evidence,
):
    driver, _, order = _offered_order(client, user_factory, fake_redis)
    oid = order["id"]
    shown = client.get("/instant/driver/offer", headers=driver["auth"]).json()["offer"]
    with Session(engine) as reader:
        deadline = reader.get(InstantOrder, oid).offer_expires_at

    now = [deadline - timedelta(seconds=1)]
    ran = []

    def settle(session, *_args):
        assert now[0] < deadline
        ran.append("settle")
        if stage_test_evidence:
            key = AttemptKey(
                driver["id"], oid, str(uuid4()),
                shown["offer_expires_at"], shown["accept_offer_revision"],
            )
            assert stage(session, key, b"fixture only", Outcome.committed)
        now[0] = deadline + timedelta(seconds=1)
        return {"pickup_fee_kop": 12300}

    monkeypatch.setattr(isv, "utcnow", lambda: now[0])
    monkeypatch.setattr(isv, "_accept_write_clock", lambda _s: literal(now[0]), raising=False)
    monkeypatch.setattr(isv, "_settle_pickup_fee", settle)
    monkeypatch.setattr(isv, "_notify_transition", lambda *_: ran.append("notify"))
    monkeypatch.setattr(isv, "_cleanup_tried", lambda *_: ran.append("cleanup"))

    response = client.post(f"/instant/orders/{oid}/accept/v1", headers=driver["auth"], json={
        "offer_expires_at": shown["offer_expires_at"], "offer_revision": shown["accept_offer_revision"],
    })
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "taxi_offer_changed"
    with Session(engine) as reader:
        row = reader.get(InstantOrder, oid)
        assert (row.status, row.driver_id, row.current_offer_driver_id) == (S.offered, None, driver["id"])
        assert (row.offer_expires_at, row.accepted_at, row.pickup_fee_kop) == (deadline, None, 0)
        assert reader.exec(select(TaxiAcceptAttempt).where(TaxiAcceptAttempt.order_id == oid)).first() is None
    assert ran == ["settle"]
