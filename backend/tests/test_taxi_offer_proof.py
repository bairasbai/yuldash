"""A recovery proof can be issued only to the driver who saw the exact offered terms."""

import test_instant
from sqlmodel import Session
from test_instant import _offered_order

from app.config import settings
from app.db import engine
from app.models import InstantOrder
from app.taxi_accept_attempt import offer_attempt, valid_offer_proof

fake_redis = test_instant.fake_redis


def test_proof_is_own_poll_only_and_bound_to_exact_offer(client, user_factory, fake_redis):
    driver, rider, order = _offered_order(client, user_factory, fake_redis)
    oid = order["id"]
    auth = driver["auth"]

    def poll():
        r = client.get("/instant/driver/offer", headers=auth)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        return r.json()["offer"]

    assert client.get("/instant/driver/offer").status_code == 401
    old = poll()
    proof = old["accept_offer_proof"]
    assert poll()["accept_offer_proof"] == proof
    rider_view = client.get(f"/instant/orders/{oid}", headers=rider["auth"]).json()
    assert "accept_offer_proof" not in rider_view
    assert "accept_offer_proof" not in client.get(f"/instant/orders/{oid}", headers=auth).json()
    assert client.get("/instant/driver/offer", headers=rider["auth"]).json()["offer"] is None
    secret = settings.jwt_secret.encode()
    deadline, revision = old["offer_expires_at"], old["accept_offer_revision"]

    def valid(identity, exact_order, exact_deadline, exact_revision, evidence=proof):
        return valid_offer_proof(offer_attempt(secret, identity, exact_order, exact_deadline, exact_revision),
                                 secret, evidence)

    assert valid(driver["id"], oid, deadline, revision)
    assert not valid(rider["id"], oid, deadline, revision)
    assert not valid(driver["id"], oid + 1, deadline, revision)
    assert not valid(driver["id"], oid, deadline + "Z", revision)
    assert not valid(driver["id"], oid, deadline, revision, revision)
    assert not valid(driver["id"], oid, deadline, revision, "broken")

    with Session(engine) as session:
        row = session.get(InstantOrder, oid)
        row.to_text = "Изменившийся адрес"
        session.add(row)
        session.commit()
    updated = poll()
    assert updated["offer_expires_at"] == deadline
    assert updated["accept_offer_proof"] != proof
    assert not valid(driver["id"], oid, deadline, updated["accept_offer_revision"])
    assert valid(driver["id"], oid, deadline, updated["accept_offer_revision"], updated["accept_offer_proof"])
