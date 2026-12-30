"""Keep caller-controlled request data out of the Nginx access log."""

import json
import re
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
WEBAPP = DEPLOY.parents[1] / "webapp"
EXPECTED_FIELDS = {
    "time": "$time_iso8601",
    "request_id": "$request_id",
    "status": "$status",
    "body_bytes": "$body_bytes_sent",
    "duration_seconds": "$request_time",
}


def test_nginx_request_log_uses_only_expected_server_metrics():
    config = (DEPLOY / "nginx-yuldash-request-log.conf.example").read_text(encoding="utf-8")
    directives = "\n".join(line for line in config.splitlines() if not line.startswith("#")).strip()
    declaration = re.fullmatch(r"log_format yuldash_safe escape=json((?:\s+'[^']*')+);", directives)
    assert declaration is not None
    assert json.loads("".join(re.findall(r"'([^']*)'", declaration[1]))) == EXPECTED_FIELDS


def test_nginx_api_example_selects_safe_log_format():
    config = (DEPLOY / "nginx-yuldash-scale.conf.example").read_text(encoding="utf-8")
    example = re.search(r"^#   location @api \{\s*\n(.*?)^#   \}", config, re.M | re.S)
    assert example is not None
    assert re.findall(r"^#\s+access_log\s+([^;]+);", example[1], re.M) == [
        "/var/log/nginx/yuldash-access.log yuldash_safe",
    ]

def test_pwa_nginx_uses_safe_log_format_for_http_and_https():
    config = (WEBAPP / "nginx.conf.example").read_text(encoding="utf-8")
    declaration = re.search(r"^log_format yuldash_pwa_safe escape=json((?:\s+'[^']*')+);", config, re.M)
    assert declaration is not None
    assert json.loads("".join(re.findall(r"'([^']*)'", declaration[1]))) == EXPECTED_FIELDS
    servers = re.findall(r"^server \{\n(.*?)^\}", config, re.M | re.S)
    assert len(servers) == 2
    for server in servers:
        expected = ["/var/log/nginx/yuldash-pwa-access.log yuldash_pwa_safe"]
        assert re.findall(r"^    access_log\s+([^;]+);", server, re.M) == expected
        assert re.findall(r"^[ \t]*access_log\s+([^;]+);", server, re.M) == expected


def test_pwa_acme_bootstrap_disables_request_logging():
    script = (WEBAPP / "server-setup.sh").read_text(encoding="utf-8")
    config = re.search(r"^ *cat > .* <<'CONF'\n(.*?)^CONF$", script, re.M | re.S)
    assert config is not None
    assert re.findall(r"^\s*access_log\s+([^;]+);", config[1], re.M) == ["off"]
