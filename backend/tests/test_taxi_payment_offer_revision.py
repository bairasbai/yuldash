"""Changing payment agreement on an offered trip rebinds the driver's decision."""

from pathlib import Path

import test_taxi_accept_v2
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command

offered = test_taxi_accept_v2.offered
fake_redis = test_taxi_accept_v2.fake_redis


def test_passenger_payment_change_preserves_deadline_but_requires_fresh_driver_terms(client, offered):
    driver, passenger, oid, old_terms, _ = offered
    driver_auth = driver["auth"]
    base = f"/instant/orders/{oid}"

    def read_offer():
        return client.get("/instant/driver/offer", headers=driver_auth).json()["offer"]

    before = read_offer()
    method = "sbp" if before["payment_method"] != "sbp" else "cash"
    changed = client.post(f"{base}/payment", headers=passenger["auth"], json={"method": method})
    assert changed.status_code == 200
    assert changed.json() == {"payment_method": method, "changed": True}

    revised = read_offer()
    assert revised["id"] == before["id"] == oid
    assert revised["offer_expires_at"] == old_terms["offer_expires_at"]
    assert revised["payment_method"] == method != before["payment_method"]
    assert revised["accept_offer_revision"] != old_terms["offer_revision"]
    assert revised["accept_offer_proof"] != before["accept_offer_proof"]

    for action in ("accept", "decline"):
        response = client.post(f"{base}/{action}/v3", headers=driver_auth, json=old_terms)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "taxi_offer_changed"
    assert client.get("/instant/driver/current-order", headers=driver_auth).json() == {"order_id": None}
    assert read_offer()["accept_offer_revision"] == revised["accept_offer_revision"]

    fresh_terms = {
        "offer_expires_at": revised["offer_expires_at"],
        "offer_revision": revised["accept_offer_revision"],
    }
    accepted = client.post(f"{base}/accept/v3", headers=driver_auth, json=fresh_terms)
    assert accepted.status_code == 200
    assert accepted.json()["payment_method"] == method
    assert accepted.json()["status"] == "accepted"
    assert client.get("/instant/driver/current-order", headers=driver_auth).json() == {"order_id": oid}
    status_path = "/instant/driver/accept-status/v2"
    assert client.get(status_path, headers=driver_auth, params={
        "order_id": oid, **old_terms,
    }).json() == {"state": "unknown"}
    assert client.get(status_path, headers=driver_auth, params={
        "order_id": oid, **fresh_terms,
    }).json() == {"state": "committed"}


def test_restored_payment_terms_do_not_restore_the_original_offer_identity(client, offered):
    driver, passenger, oid, old_terms, _ = offered
    endpoint = f"/instant/orders/{oid}"
    auth = driver["auth"]
    before = client.get("/instant/driver/offer", headers=auth).json()["offer"]
    payment = before["payment_method"]
    other = "sbp" if payment != "sbp" else "cash"

    def change_payment(method, *, changed):
        response = client.post(f"{endpoint}/payment", headers=passenger["auth"], json={"method": method})
        assert response.json() == {"payment_method": method, "changed": changed}
        return client.get("/instant/driver/offer", headers=auth).json()["offer"]

    assert change_payment(payment, changed=False)["accept_offer_revision"] == before["accept_offer_revision"]
    second = change_payment(other, changed=True)
    restored = change_payment(payment, changed=True)
    assert len({o["accept_offer_revision"] for o in (before, second, restored)}) == 3
    assert len({o["accept_offer_proof"] for o in (before, second, restored)}) == 3
    assert {o["offer_expires_at"] for o in (before, second, restored)} == {old_terms["offer_expires_at"]}
    assert change_payment(payment, changed=False)["accept_offer_revision"] == restored["accept_offer_revision"]
    assert restored["payment_changed"] is False  # No driver acknowledgement before assignment.

    for action in ("accept", "decline"):
        late = client.post(f"{endpoint}/{action}/v3", headers=auth, json=old_terms)
        assert late.status_code == 409 and late.json()["detail"]["code"] == "taxi_offer_changed"
    current = client.post(f"{endpoint}/accept/v3", headers=auth, json={
        "offer_expires_at": restored["offer_expires_at"], "offer_revision": restored["accept_offer_revision"],
    })
    assert current.status_code == 200 and current.json()["payment_method"] == payment


def test_payment_offer_generation_migration_keeps_existing_payment(monkeypatch, tmp_path):
    url = f"sqlite:///{tmp_path / 'old-taxi.db'}"
    backend = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "alembic"))
    monkeypatch.setenv("DATABASE_URL", url)
    db = create_engine(url)
    previous, target = "dj_taxi_skip_feedback", "dk_taxi_payment_offer_gen"
    try:
        with db.begin() as connection:
            connection.execute(text("CREATE TABLE instantorder (id INTEGER PRIMARY KEY, payment_method TEXT)"))
            connection.execute(text("INSERT INTO instantorder VALUES (1, 'sbp')"))
        command.stamp(cfg, previous)
        for _ in range(2):
            command.upgrade(cfg, target)
            with db.connect() as connection:
                assert connection.execute(text(
                    "SELECT payment_method, payment_offer_generation FROM instantorder WHERE id = 1"
                )).one() == ("sbp", None)
            command.downgrade(cfg, previous)
            assert "payment_offer_generation" not in {c["name"] for c in inspect(db).get_columns("instantorder")}
    finally:
        db.dispose()


def test_retire_only_the_proven_payment_predecessor_before_the_shared_deadline(client, offered):
    driver, passenger, oid, original, _ = offered
    auth = driver["auth"]
    base = f"/instant/orders/{oid}"
    offer_path = "/instant/driver/offer"
    retirement = f"{base}/accept-retirement/v3"

    def read_offer():
        return client.get(offer_path, headers=auth).json()["offer"]

    a = read_offer()
    original_body = {**original, "offer_proof": a["accept_offer_proof"]}
    assert client.post(retirement, headers=auth, json=original_body).json() == {"state": "unknown"}
    method = "sbp" if a["payment_method"] != "sbp" else "cash"
    assert client.post(f"{base}/payment", headers=passenger["auth"], json={"method": method}).json()["changed"]
    b = read_offer()
    assert b["offer_expires_at"] == a["offer_expires_at"]
    current = {"offer_expires_at": b["offer_expires_at"], "offer_revision": b["accept_offer_revision"]}
    assert client.post(retirement, headers=auth, json={
        **current, "offer_proof": b["accept_offer_proof"],
    }).json() == {"state": "unknown"}
    assert client.post(retirement, headers=auth, json={
        **original_body, "offer_proof": b["accept_offer_proof"],
    }).json() == {"state": "unknown"}
    assert client.post(retirement, headers=auth, json=original_body).json() == {"state": "retired"}
    assert client.post(retirement, headers=auth, json=original_body).json() == {"state": "retired"}
    assert read_offer()["accept_offer_revision"] == current["offer_revision"]
    assert client.post(f"{base}/accept/v3", headers=auth, json=original).status_code == 409
    assigned = client.post(f"{base}/accept/v3", headers=auth, json=current)
    assert assigned.status_code == 200 and assigned.json()["payment_method"] == method
    assert client.post(retirement, headers=auth, json={
        **current, "offer_proof": b["accept_offer_proof"],
    }).json() == {"state": "committed"}


def test_change_after_successor_read_does_not_write_retirement(client, offered, monkeypatch):
    from sqlmodel import Session

    from app import instant_service as isv
    from app.db import engine
    from app.models import InstantOrder

    driver, passenger, oid, original, _ = offered
    auth = driver["auth"]
    base = f"/instant/orders/{oid}"
    a = client.get("/instant/driver/offer", headers=auth).json()["offer"]
    method = "sbp" if a["payment_method"] != "sbp" else "cash"
    assert client.post(f"{base}/payment", headers=passenger["auth"], json={"method": method}).json()["changed"]
    capture = isv.superseding_payment_terms

    def change_after_capture(order, key):
        predicate = capture(order, key)
        assert predicate  # The application initially saw the correct successor.
        with Session(engine) as writer:
            fresh = writer.get(InstantOrder, oid)
            fresh.to_text = "Another synthetic revision"
            writer.commit()
        return predicate

    monkeypatch.setattr(isv, "superseding_payment_terms", change_after_capture)
    assert client.post(f"{base}/accept-retirement/v3", headers=auth, json={
        **original, "offer_proof": a["accept_offer_proof"],
    }).json() == {"state": "unknown"}
    assert client.get("/instant/driver/accept-status/v2", headers=auth, params={
        "order_id": oid, **original,
    }).json() == {"state": "unknown"}


def test_driver_acknowledges_only_the_displayed_in_trip_payment(client, offered):
    driver, passenger, oid, terms, _ = offered
    da, pa = driver["auth"], passenger["auth"]
    base = f"/instant/orders/{oid}"
    assert client.post(f"{base}/accept/v3", json=terms, headers=da).status_code == 200

    def show(method):
        assert client.post(f"{base}/payment", headers=pa, json={"method": method}).json()["changed"]
        shown = client.get(base, headers=da).json()
        assert (shown["payment_method"], shown["payment_changed"]) == (method, True)
        passenger_order = client.get(base, headers=pa).json()
        assert "payment_change_revision" not in passenger_order
        assert passenger_order["payment_changed"] is True
        return shown["payment_change_revision"]

    method_a, method_b = [m for m in ("cash", "sbp", "negotiate")
                          if m != client.get(base, headers=da).json()["payment_method"]]
    a1 = show(method_a)
    b = show(method_b)
    a2 = show(method_a)
    assert len({a1, b, a2}) == 3

    def ack(revision, auth=da):
        return client.post(f"{base}/payment/ack/v2", headers=auth, json={"revision": revision})

    assert ack(a2, pa).status_code == 403
    for old in (a1, b):
        stale = ack(old)
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "taxi_payment_changed"
        assert client.get(base, headers=pa).json()["payment_changed"] is True
    for _ in range(2):
        response = ack(a2)
        assert response.status_code == 200
        assert response.json() == {"payment_method": method_a, "acked": True}
    assert client.get(base, headers=pa).json()["payment_changed"] is False


def test_payment_ack_does_not_win_a_change_between_read_and_write(client, offered, monkeypatch):
    from sqlmodel import Session

    from app import instant_service as isv
    from app.db import engine
    from app.models import InstantOrder

    driver, passenger, oid, terms, _ = offered
    da, pa = driver["auth"], passenger["auth"]
    base = f"/instant/orders/{oid}"
    assert client.post(f"{base}/accept/v3", json=terms, headers=da).status_code == 200
    initial = client.get(base, headers=da).json()["payment_method"]
    first, successor = [m for m in ("cash", "sbp", "negotiate") if m != initial]
    assert client.post(f"{base}/payment", headers=pa, json={"method": first}).json()["changed"]
    old_revision = client.get(base, headers=da).json()["payment_change_revision"]
    capture = isv.payment_change_revision
    raced = False

    def change_after_first_read(order):
        nonlocal raced
        revision = capture(order)
        if not raced:
            raced = True
            with Session(engine) as writer:
                new = writer.get(InstantOrder, oid)
                new.payment_method = successor
                new.payment_offer_generation += 1
                writer.commit()
        return revision

    monkeypatch.setattr(isv, "payment_change_revision", change_after_first_read)
    response = client.post(f"{base}/payment/ack/v2", headers=da, json={"revision": old_revision})
    assert raced and response.status_code == 409
    assert response.json()["detail"]["code"] == "taxi_payment_changed"
    passenger_view = client.get(base, headers=pa).json()
    assert (passenger_view["payment_method"], passenger_view["payment_changed"]) == (successor, True)
