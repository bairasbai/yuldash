import logging

import httpx
import pytest

import app.logs  # noqa: F401 — installs the HTTPX privacy filter


@pytest.mark.parametrize(
    ("origin", "query", "safe_query", "status", "reason"),
    [
        ("https://10.0.0.7:5000", "?overview=full", "?overview=<скрыто>", 200, "OK"),
        ("https://10.0.0.7", "", "", 503, "Service Unavailable"),
    ],
)
def test_httpx_route_coordinates_are_hidden(caplog, origin, query, safe_query, status, reason):
    coordinates = "57.123456,54.654321;-58.234567,55.765432"
    prefix = f"{origin}/route/v1/driving/"
    url = prefix + coordinates + query

    def respond(request):
        assert str(request.url) == url
        return httpx.Response(status)

    with caplog.at_level(logging.INFO, logger="httpx"):
        with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client:
            assert client.get(url).status_code == status

    [record] = [record for record in caplog.records if record.name == "httpx"]
    expected = f'HTTP Request: GET {prefix}<скрыто>{safe_query} "HTTP/1.1 {status} {reason}"'
    assert record.msg == expected
    assert record.args == ()
    assert expected in caplog.text
    for coordinate in ("57.123456", "54.654321", "-58.234567", "55.765432"):
        assert coordinate not in record.getMessage()
        assert coordinate not in caplog.text
