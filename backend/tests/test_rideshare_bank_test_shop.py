from collections.abc import Callable

import httpx
import pytest

from app.rideshare_bank_provider import (
    BankOutcomeUnknown,
    BankRequestRejected,
    YooKassaSafeDeal,
    prepare_deal,
    prepare_payment,
    prepare_payout,
    prepare_refund,
)

SHOP_ID = "12345"
PAYMENT_ID = "synthetic-marker"
MARKER_PATH = f"/v3/payments/{PAYMENT_ID}"


def marker(**changes):
    return {"id": PAYMENT_ID, "test": True, "recipient": {"account_id": SHOP_ID}, **changes}


@pytest.mark.parametrize("test_mode", [False, True])
def test_transport_without_verified_test_shop_cannot_post(test_mode):
    calls = []

    def transport(request):
        calls.append(request.method)
        return httpx.Response(409)

    with httpx.Client(transport=httpx.MockTransport(transport), trust_env=False) as client:
        provider = YooKassaSafeDeal(client, shop_id=SHOP_ID, secret_key="synthetic-secret", test_mode=test_mode)
        with pytest.raises(PermissionError, match="read-only"):
            provider.submit(prepare_deal("synthetic-operation", "synthetic-key"))
    assert calls == []


def test_production_transport_cannot_be_constructed_with_test_marker():
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Unexpected HTTP request"))) as client:
        with pytest.raises(ValueError):
            YooKassaSafeDeal(client, shop_id=SHOP_ID, secret_key="synthetic-secret", test_mode=False,
                            test_shop_payment_id=PAYMENT_ID)


@pytest.mark.parametrize("bad_marker", [
    "",
    "../other",
    "marker?test=true",
])
def test_invalid_marker_id_cannot_create_a_write_capable_transport(bad_marker):
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Unexpected HTTP request"))) as client:
        with pytest.raises(ValueError):
            YooKassaSafeDeal(client, shop_id=SHOP_ID, secret_key="synthetic-secret", test_mode=True,
                            test_shop_payment_id=bad_marker)


@pytest.mark.parametrize("response", [
    lambda: httpx.Response(200, json=marker(test=False)),
    lambda: httpx.Response(200, json=marker(test=1)),
    lambda: httpx.Response(200, json={"id": PAYMENT_ID, "recipient": {"account_id": SHOP_ID}}),
    lambda: httpx.Response(200, json=marker(id="another-marker")),
    lambda: httpx.Response(200, json=marker(recipient={"account_id": "54321"})),
    lambda: httpx.Response(200, json=marker(recipient={"account_id": int(SHOP_ID)})),
    lambda: httpx.Response(200, json=marker(recipient=None)),
    lambda: httpx.Response(200, text="<html>synthetic upstream failure</html>"),
    lambda: httpx.Response(304),
    lambda: httpx.Response(302, headers={"location": "https://other.example"}),
    lambda: httpx.Response(403, text="sensitive upstream failure"),
    lambda: httpx.Response(503),
])
def test_unconfirmed_test_shop_never_sends_a_bank_post(response: Callable[[], httpx.Response]):
    requests = []

    def transport(request):
        requests.append((request.method, request.url.host, request.url.path))
        return response()

    with httpx.Client(transport=httpx.MockTransport(transport), follow_redirects=True, trust_env=False) as client:
        provider = YooKassaSafeDeal(client, shop_id=SHOP_ID, secret_key="synthetic-secret", test_mode=True,
                                   test_shop_payment_id=PAYMENT_ID)
        with pytest.raises(BankOutcomeUnknown, match="test shop") as error:
            provider.submit(prepare_deal("synthetic-operation", "synthetic-key"))
    assert requests == [("GET", "api.yookassa.ru", MARKER_PATH)]
    assert "sensitive" not in str(error.value)


def test_every_post_rechecks_shop_with_same_credentials_and_drops_stale_permission():
    requests = []
    allow_next_marker = True

    def transport(request):
        requests.append(request)
        if request.method == "GET":
            assert request.url.path == MARKER_PATH
            if not allow_next_marker:
                raise httpx.ReadTimeout("synthetic private details")
            return httpx.Response(200, json=marker())
        return httpx.Response(403)

    operations = [
        prepare_deal("synthetic-operation", "key-deal"),
        prepare_payment("synthetic-operation", "key-payment", deal_id="synthetic-deal",
                        amount_kop=45000, payout_kop=45000, return_url="https://app.example/receipt"),
        prepare_refund("synthetic-operation", "key-refund", payment_id="synthetic-payment", amount_kop=45000),
        prepare_payout("synthetic-operation", "key-payout", deal_id="synthetic-deal",
                       amount_kop=45000, payout_token="synthetic-token"),
    ]
    with httpx.Client(transport=httpx.MockTransport(transport), trust_env=False) as client:
        provider = YooKassaSafeDeal(client, shop_id=SHOP_ID, secret_key="synthetic-secret", test_mode=True,
                                   test_shop_payment_id=PAYMENT_ID)
        for operation in [*operations, operations[1]]:
            with pytest.raises(BankRequestRejected):
                provider.submit(operation)
            get, post = requests[-2:]
            assert (get.method, post.method) == ("GET", "POST")
            assert get.url.host == post.url.host == "api.yookassa.ru"
            assert get.headers["Authorization"] == post.headers["Authorization"]
            assert post.headers["Idempotence-Key"] == operation.key
            assert post.content == operation.body
        allow_next_marker = False
        with pytest.raises(BankOutcomeUnknown, match="test shop") as error:
            provider.submit(operations[1])
        assert error.value.__suppress_context__
    assert [request.method for request in requests] == ["GET", "POST"] * 5 + ["GET"]


@pytest.mark.parametrize(("changes", "bank_test", "exit_code"), [
    ({}, True, 0),
    ({}, False, 1),
    ({"env": " Production "}, True, 2),
    ({"env": "staging"}, True, 2),
    ({"rideshare_bank_test_shop_id": ""}, True, 2),
    ({"rideshare_bank_test_shop_secret": ""}, True, 2),
    ({"rideshare_bank_test_shop_payment_id": ""}, True, 2),
    ({"rideshare_bank_test_shop_payment_id": "../another"}, True, 2),
    ({"rideshare_bank_shop_id": SHOP_ID}, True, 2),
])
def test_cli_only_reads_the_marker_and_leaves_the_queue_and_database_alone(
        monkeypatch, caplog, changes, bank_test, exit_code):
    import builtins

    from app import rideshare_bank_worker as worker
    from app.config import Settings

    values = {
        "env": "dev",
        "rideshare_bank_test_shop_id": SHOP_ID,
        "rideshare_bank_test_shop_secret": "synthetic-secret",
        "rideshare_bank_test_shop_payment_id": PAYMENT_ID,
        **changes,
    }
    monkeypatch.setattr(worker, "settings", Settings(_env_file=None, **values))
    imports = builtins.__import__

    def forbid_worker_dependencies(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 1 and name in {"db", "rideshare_bank_queue", "rideshare_bank_runtime"}:
            pytest.fail(f"CLI imported a reconciliation dependency: {name}")
        return imports(name, globals, locals, fromlist, level)

    requests = []

    def transport(request):
        requests.append((request.method, request.url.host, request.url.path))
        return httpx.Response(200, json=marker(test=bank_test))

    real_client = httpx.Client

    def create_client(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        return real_client(transport=httpx.MockTransport(transport), **kwargs)

    monkeypatch.setattr(builtins, "__import__", forbid_worker_dependencies)
    monkeypatch.setattr(worker.httpx, "Client", create_client)
    assert worker.main(["--verify-test-shop"]) == exit_code
    assert requests == ([] if exit_code == 2 else [("GET", "api.yookassa.ru", MARKER_PATH)])
    assert "synthetic-secret" not in caplog.text and PAYMENT_ID not in caplog.text


def test_test_shop_settings_do_not_activate_the_application_bank():
    from app.config import Settings
    from app.rideshare_bank_runtime import configure_rideshare_bank

    settings = Settings(_env_file=None, env="dev", rideshare_bank_read_enabled=False,
                        rideshare_bank_test_shop_id=SHOP_ID, rideshare_bank_test_shop_secret="synthetic-secret",
                        rideshare_bank_test_shop_payment_id=PAYMENT_ID)
    assert configure_rideshare_bank(settings) is None
