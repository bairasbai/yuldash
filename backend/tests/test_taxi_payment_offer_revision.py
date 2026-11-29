"""Changing payment agreement on an offered trip rebinds the driver's decision."""

import test_taxi_accept_v2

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
