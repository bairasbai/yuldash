"""Check owner access and settlement commands through the public test-shop routes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlmodel import Session, select

from app import rideshare_bank_settlement as settlement
from app import rideshare_bank_worker as worker
from app.config import settings
from app.db import engine
from app.models import UserRole
from app.owner_switches import PAID_SWITCH
from app.rideshare_bank_dispatch import dispatch_bank_operation, reconcile_bank_operation
from app.rideshare_bank_models import RideshareBankCheckout, RideshareBankOperation, RideshareBankPosting, RideshareBankRecipient
from app.rideshare_bank_provider import BankResource
from app.rideshare_bank_recipient import save_bank_recipient
from app.rideshare_bank_runtime import configure_rideshare_test_checkout
from app.security import issue_tokens, revoke_auth_session
from app.timeutil import utcnow
from test_rideshare_bank_dispatch import bank_checkout as bank_checkout
from test_rideshare_bank_settlement import paid_checkout as paid_checkout
from test_rideshare_bank_test_cycle import shop_settings as shop_settings


ROOT = "/admin/rideshare-bank/checkouts"
COMMANDS = "/admin/rideshare-bank/commands"
SCOPE = "X-Yuldash-Bank-Scope"


@pytest.fixture
def test_owner_checkout(client, paid_checkout, shop_settings, monkeypatch):
    service, checkout_id, owner = paid_checkout
    # The mock transports do not share provider objects between fixtures on this database.
    isolated_shop = {**shop_settings, "rideshare_bank_test_shop_id": f"54001{checkout_id}"}
    for key, value in isolated_shop.items():
        monkeypatch.setattr(settings, key, value)
    config = configure_rideshare_test_checkout(settings)
    runtime = config.runtime
    with Session(engine) as session:
        checkout = session.get_one(RideshareBankCheckout, checkout_id)
        original = session.get_one(RideshareBankRecipient, service.driver["id"])
        recipient = save_bank_recipient(session, service.driver["id"], "isolated-owner-settlement-token",
                                        expected_version=original.version, cipher=runtime.cipher,
                                        scope=runtime.recipient_scope)
        checkout.recipient_version = recipient.version
        checkout.provider_account_id = runtime.provider_account_id
        deal = session.exec(select(RideshareBankOperation).where(
            RideshareBankOperation.checkout_id == checkout_id, RideshareBankOperation.resource == BankResource.deal.value,
        )).one()
        deal_id, provider_deal = deal.id, deal.provider_id
        session.commit()

    def transport(request):
        assert request.url.host == "api.yookassa.ru"
        if request.url.path == f"/v3/payments/{config.shop.payment_id}":
            assert request.method == "GET"
            return httpx.Response(200, json={
                "id": config.shop.payment_id, "test": True, "recipient": {"account_id": config.shop.shop_id},
            })
        return service.fake.handle(request)

    def mock_client(**kwargs):
        return httpx.Client(transport=httpx.MockTransport(transport), **kwargs)

    monkeypatch.setattr(worker, "httpx", SimpleNamespace(Client=mock_client))
    bank_deal = service.fake.objects[provider_deal]
    bank_deal["expires_at"] = (utcnow() + timedelta(hours=1)).replace(tzinfo=timezone.utc).isoformat()
    with mock_client(trust_env=False) as http:
        provider = config.shop.provider(http)

        def refresh_deal():
            return reconcile_bank_operation(engine, checkout_id, deal_id, runtime=runtime, provider=provider)

        assert refresh_deal() == "succeeded"
        page = client.get(ROOT, headers=owner["auth"])
        assert page.status_code == 200
        scope = page.json()["test_scope"]
        yield SimpleNamespace(
            id=checkout_id, owner=owner, service=service, runtime=runtime, provider=provider,
            bank_deal=bank_deal, scope=scope, headers={**owner["auth"], SCOPE: scope},
        )


def _page(client, case, **params):
    response = client.get(ROOT, headers=case.headers, params=params)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return response.json()


def _reserve(client, case, resource, amount_kop, *, command=None, switches=None, headers=None, checkout_id=None):
    return client.post(f"{ROOT}/{checkout_id or case.id}/{resource}", headers={**(headers or case.headers), SCOPE: case.scope},
                       json={"amount_kop": amount_kop, "command_id": str(command or uuid4()), "switches": switches})


def _settle(case, operation):
    service = case.service
    reference = service.fake.by_key[operation]
    service.fake.objects[reference]["status"] = "succeeded"
    assert reconcile_bank_operation(engine, case.id, operation, runtime=case.runtime, provider=case.provider,
                                    search_unknown=True) == "succeeded"
    with Session(engine) as session:
        assert session.get(RideshareBankPosting, operation) is not None


def _dispatch(case, operation):
    return dispatch_bank_operation(engine, case.id, runtime=case.runtime, provider=case.provider,
                                   settlement_operation_id=operation)


def test_owner_refunds_on_pause_then_pays_only_the_verified_balance(client, test_owner_checkout):
    case = test_owner_checkout
    service = case.service
    previous = _page(client, case)
    row = next(item for item in previous["items"] if item["id"] == case.id)
    assert row["refundable_kop"] == row["payable_kop"] == 45_000
    service.toggle(PAID_SWITCH, False)
    assert _page(client, case)["switches"] is None
    blocked = _reserve(client, case, "payouts", 45_000, switches=previous["switches"])
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "bank_paused"
    command = uuid4()
    refund = _reserve(client, case, "refunds", 10_000, command=command)
    assert refund.status_code == 200 and refund.json()["state"] == "queued"
    assert _reserve(client, case, "refunds", 10_000, command=command).json() == refund.json()
    assert _reserve(client, case, "refunds", 9_000, command=command).json()["detail"]["code"] == "bank_owner_command_conflict"
    refund_id = refund.json()["id"]
    assert worker.main(["--run-test-shop"]) == 0
    assert [item[1] for item in service.fake.requests if item[0] == "POST"].count("refunds") == 1
    _settle(case, refund_id)

    service.toggle(PAID_SWITCH, True)
    next_page = _page(client, case)
    row = next(item for item in next_page["items"] if item["id"] == case.id)
    assert row["refundable_kop"] == row["payable_kop"] == 35_000
    stale = _reserve(client, case, "payouts", 35_000, switches=previous["switches"])
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "bank_switch_revision_conflict"
    payout = _reserve(client, case, "payouts", 35_000, switches=next_page["switches"])
    assert payout.status_code == 200
    payout_id = payout.json()["id"]
    service.fake.lose_settlement_response.add("payouts")
    assert _dispatch(case, payout_id) == "needs_reconciliation"
    service.toggle(PAID_SWITCH, False)
    for paused in (True, False):
        if not paused:
            service.toggle(PAID_SWITCH, True)
        reply = _reserve(client, case, "refunds", 1_000)
        assert reply.status_code == 409 and reply.json()["detail"]["code"] == "bank_settlement_unavailable"
    _settle(case, payout_id)
    assert [item[1] for item in service.fake.requests if item[0] == "POST"].count("payouts") == 1


def test_owner_scope_header_is_allowed_in_pwa_preflight(client):
    response = client.options(f"{ROOT}/1/refunds", headers={
        "Origin": "https://owner-test.example",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "Authorization, Content-Type, X-Yuldash-Bank-Scope",
    })
    assert response.status_code == 200 and SCOPE.lower() in response.headers["access-control-allow-headers"].lower()


def test_owner_scope_expiry_and_detached_full_refund(client, test_owner_checkout, user_factory, monkeypatch):
    case = test_owner_checkout
    admin = user_factory("synthetic peer", role=UserRole.admin)
    assert client.get(ROOT, headers=admin["auth"]).status_code == 403
    assert _reserve(client, case, "refunds", 1_000, headers=admin["auth"]).status_code == 403
    with monkeypatch.context() as prod:
        prod.setattr(settings, "env", "prod")
        assert client.get(ROOT, headers=case.owner["auth"]).status_code == 409
        assert _reserve(client, case, "refunds", 1_000).status_code == 409
    with Session(engine) as session:
        foreign = RideshareBankCheckout(amount_kop=99_000, payout_kop=99_000, test_mode=True,
                                        provider_account_id="isolated-other-shop")
        session.add(foreign)
        session.flush()
        checkout = session.get_one(RideshareBankCheckout, case.id)
        checkout.booking_id = None
        foreign_id = foreign.id
        session.commit()
    state = _page(client, case, limit=1)
    row, = state["items"]
    assert row["id"] == case.id and row["detached"] and row["payable_kop"] == 0 and row["refundable_kop"] == 45_000
    assert _reserve(client, case, "refunds", 1_000, checkout_id=foreign_id).status_code == 409
    assert _reserve(client, case, "payouts", 45_000, switches=state["switches"]).status_code == 409
    command = uuid4()
    request = f"{COMMANDS}/{command}"
    assert client.get(request, headers=case.headers).status_code == 404
    assert client.get(request, headers=admin["auth"]).status_code == 403
    assert client.get(ROOT, headers=case.owner["auth"], params={"before": case.id}).status_code == 409
    with monkeypatch.context() as changed:
        changed.setattr(settings, "rideshare_bank_test_shop_id", "989898")
        assert client.get(request, headers=case.headers).status_code == 409
        assert _reserve(client, case, "refunds", 45_000, command=command).status_code == 409
    full = _reserve(client, case, "refunds", 45_000, command=command)
    assert full.status_code == 200
    refund_id = full.json()["id"]
    receipt = client.get(request, headers=case.headers)
    assert receipt.status_code == 200 and receipt.headers["cache-control"] == "no-store"
    assert receipt.json() == {"command_id": str(command), "checkout_id": case.id, "operation": full.json()}
    assert _dispatch(case, refund_id) == "pending"
    _settle(case, refund_id)
    case.bank_deal["status"] = "closed"
    case.service.toggle(PAID_SWITCH, False)
    before = len(case.service.fake.requests)
    assert worker.main(["--refresh-test-deal", str(foreign_id)]) == 2
    assert len(case.service.fake.requests) == before
    assert worker.main(["--refresh-test-deal", str(case.id)]) == 0
    assert [request[:2] for request in case.service.fake.requests[before:]] == [("GET", "deals")]
    row, = _page(client, case, limit=1)["items"]
    assert row["id"] == case.id and row["blocked_reason"] == "bank_deal_support_required"
    assert _reserve(client, case, "refunds", 1_000).json()["detail"]["code"] == "bank_deal_support_required"
    with Session(engine) as session:
        session.get_one(RideshareBankCheckout, case.id).closed_at = utcnow()
        session.commit()
    receipt = client.get(request, headers=case.headers).json()
    assert receipt["operation"] == {**full.json(), "state": "succeeded"}
    assert receipt["checkout_id"] == case.id and receipt["command_id"] == str(command)
    with Session(engine) as session:
        pair = issue_tokens(session, case.owner["id"], auth_method="telegram", auth_time=utcnow())
        assert revoke_auth_session(session, pair["logout_token"])
    revoked = client.get(request, headers={"Authorization": f"Bearer {pair['access_token']}", SCOPE: case.scope})
    assert revoked.status_code == 401


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires concurrent PostgreSQL sessions")
def test_concurrent_owner_refund_and_payout_admit_one_reservation(client, test_owner_checkout):
    case = test_owner_checkout
    revisions = _page(client, case)["switches"]
    collision = Barrier(2)

    def apply(resource):
        collision.wait(timeout=8)
        return _reserve(client, case, resource, 45_000, switches=revisions)

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(apply, resource) for resource in ("refunds", "payouts")]
        assert sorted(result.result(timeout=12).status_code for result in requests) == [200, 409]
    with Session(engine) as session:
        operations = session.exec(select(RideshareBankOperation).where(
            RideshareBankOperation.checkout_id == case.id,
            RideshareBankOperation.resource.in_([BankResource.refund.value, BankResource.payout.value]),
        )).all()
        operation, = operations
        assert operation.amount_kop == 45_000 and operation.state == "queued"
        assert session.get(RideshareBankPosting, operation.id) is None


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires concurrent PostgreSQL sessions")
def test_owner_cancel_races_first_worker_admission_and_uses_current_reapproval(client, test_owner_checkout):
    case = test_owner_checkout
    before = _page(client, case)["switches"]
    payout = _reserve(client, case, "payouts", 45_000, switches=before)
    assert payout.status_code == 200
    operation = payout.json()["id"]
    route = f"{ROOT}/{case.id}/payouts/{operation}"
    row = next(item for item in _page(client, case)["items"] if item["id"] == case.id)
    assert row["can_cancel_unsent"] and not row["can_reauthorize"]
    case.service.toggle(PAID_SWITCH, False)
    row = next(item for item in _page(client, case)["items"] if item["id"] == case.id)
    assert row["can_cancel_unsent"] and not row["can_reauthorize"]
    paused = client.post(f"{route}/reauthorize", headers=case.headers, json=before)
    assert paused.status_code == 409 and paused.json()["detail"]["code"] == "bank_paused"
    case.service.toggle(PAID_SWITCH, True)
    stale = client.post(f"{route}/reauthorize", headers=case.headers, json=before)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "bank_switch_revision_conflict"
    page = _page(client, case)
    fresh = page["switches"]
    row = next(item for item in page["items"] if item["id"] == case.id)
    assert row["can_cancel_unsent"] and row["can_reauthorize"]
    refreshed = client.post(f"{route}/reauthorize", headers=case.headers, json=fresh)
    assert refreshed.status_code == 200 and refreshed.json()["id"] == operation
    barrier = Barrier(2)

    def run_worker():
        barrier.wait(timeout=8)
        return _dispatch(case, operation)

    def cancel():
        barrier.wait(timeout=8)
        return client.post(f"{route}/cancel-unsent", headers=case.headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        worker_result = pool.submit(run_worker)
        owner_result = pool.submit(cancel)
        result, cancellation = worker_result.result(timeout=10), owner_result.result(timeout=10)
    posts = [entry for entry in case.service.fake.requests if entry[:2] == ("POST", "payouts")]
    if cancellation.status_code == 200:
        assert result is None and cancellation.json()["state"] == "canceled" and posts == []
    else:
        assert cancellation.status_code == 409 and result == "pending"
        only_post, = posts
        assert only_post[2] == operation


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires concurrent PostgreSQL sessions")
@pytest.mark.parametrize("preempted", ["owner_session", "switch_revision"])
def test_already_read_owner_permissions_are_rechecked_before_reserve(
        client, test_owner_checkout, monkeypatch, preempted):
    case = test_owner_checkout
    if preempted == "owner_session":
        with Session(engine) as db:
            pair = issue_tokens(db, case.owner["id"], auth_method="telegram", auth_time=utcnow())
        headers = {"Authorization": f"Bearer {pair['access_token']}"}
        lock = settlement.lock_refresh_user

        def rotate_before_lock(session, user_id):
            if user_id == case.owner["id"]:
                with Session(engine) as revoker:
                    assert revoke_auth_session(revoker, pair["logout_token"])
            return lock(session, user_id)

        monkeypatch.setattr(settlement, "lock_refresh_user", rotate_before_lock)
        failed = _reserve(client, case, "refunds", 10_000, headers=headers)
        assert failed.status_code == 401
    else:
        before = _page(client, case)["switches"]
        read_switches = settlement.bank_switches

        def rotate_before_lock(session, *, lock=False):
            if lock:
                case.service.toggle(PAID_SWITCH, False)
                case.service.toggle(PAID_SWITCH, True)
            return read_switches(session, lock=lock)

        monkeypatch.setattr(settlement, "bank_switches", rotate_before_lock)
        failed = _reserve(client, case, "payouts", 45_000, switches=before)
        assert failed.status_code == 409 and failed.json()["detail"]["code"] == "bank_switch_revision_conflict"

    with Session(engine) as db:
        assert db.exec(select(RideshareBankOperation.id).where(
            RideshareBankOperation.checkout_id == case.id,
            RideshareBankOperation.resource.in_([BankResource.refund.value, BankResource.payout.value]),
        )).first() is None
