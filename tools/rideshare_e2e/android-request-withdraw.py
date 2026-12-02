"""Verify request-feed withdrawal on an installed, disposable Android emulator against real FastAPI/SQLite.

Use Python 3.12 with backend/requirements.txt, Node, adb, and APKs built for the pinned
http://127.0.0.1:8000 API. The emulator must already reject non-loopback app traffic
with the test UID rules used by the device runner. Each call creates its own stand.
"""
import argparse
from contextlib import ExitStack, closing, contextmanager
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
API = "http://127.0.0.1:8000"
UPSTREAM = "http://127.0.0.1:8010"
CONTROL = "http://127.0.0.1:8099"
PACKAGE = "com.yuldash.app"
CLASS = PACKAGE + ".RequestFeedWithdrawLiveInstrumentedTest"
FEED = "GET /requests/feed"
DELETE = "DELETE /responses/7101"
HISTORY = "GET /responses/mine"


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


http = build_opener(ProxyHandler({}), NoRedirect())


def request(url, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    with http.open(Request(url, data=data, headers=headers), timeout=8) as res:
        return json.load(res)


@contextmanager
def process(argv, **kwargs):
    proc = subprocess.Popen(argv, **kwargs)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


@contextmanager
def stand(directory):
    db = directory / "stand.db"
    env = {k: os.environ[k] for k in ("PATH", "TMPDIR", "LANG", "SYSTEMROOT") if k in os.environ}
    env.update(HOME=str(directory), PYTHONPATH=str(ROOT / "backend"), ENV="dev",
               DATABASE_URL=f"sqlite:///{db}", JWT_SECRET=secrets.token_urlsafe(48), SMS_PROVIDER="mock",
               PAYMENTS_PROVIDER="mock", SEED_DEMO="false", WEATHER_WARNINGS_ENABLED="false",
               DAILY_DIGEST_ENABLED="false", MEDIA_BASE_URL=API, PUBLIC_BASE_URL=API,
               RATE_LIMIT_PER_MIN="5000", PROXY_PORT="8000", UPSTREAM_PORT="8010", PROXY_CONTROL_PORT="8099")
    with ExitStack() as stack:
        log = stack.enter_context((directory / "stand.log").open("w"))
        def start(argv):
            return stack.enter_context(process(argv, cwd=directory, env=env, stdout=log, stderr=subprocess.STDOUT))
        backend = start([sys.executable, "-B", str(HERE / "qa_server.py"), str(db), "8010"])
        proxy = start(["node", str(HERE / "proxy.mjs")])
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            check(backend.poll() is None and proxy.poll() is None, "QA backend or proxy exited during startup")
            try:
                if request(UPSTREAM + "/health/ready").get("ready") and request(API + "/health/ready").get("ready"):
                    break
            except URLError:
                pass
            time.sleep(0.25)
        else:
            raise RuntimeError("Loopback services did not become ready")
        proof = request(API + "/__qa/stand")
        check(proof == request(UPSTREAM + "/__qa/stand") and Path(proof["database"]).resolve(strict=True) == db
              and re.fullmatch(r"[0-9a-f]{32}", proof["run_id"]) and proof["sms"] == "mock"
              and proof["external"] == "blocked", "Unexpected QA server, providers or database")
        probe = "probe_" + secrets.token_hex(16)
        offset = len(request(CONTROL + "/log"))
        check(request(API + "/__qa/stand?" + probe + "=1") == proof, "Stand changed before login")
        check(any(e["path"] == "/__qa/stand?" + probe + "=…" and e.get("status") == 200
                  for e in request(f"{CONTROL}/log?from={offset}")), "Control port does not observe this stand")
        yield proof["run_id"], db


def prepare(db):
    # The only database written here is the newly created, preflight-verified temporary SQLite.
    sys.path.insert(0, str(ROOT / "backend"))
    from sqlmodel import Session, create_engine, select
    from app.models import RequestResponse, RideRequest, User, UserRole
    from app.timeutil import utcnow

    phone = "+79999" + f"{secrets.randbelow(10**6):06}"
    passenger_phone = "+79998" + f"{secrets.randbelow(10**6):06}"
    otp = request(API + "/auth/request-code", {"phone": passenger_phone, "channel": "sms"})
    passenger = request(API + "/auth/verify", {"phone": passenger_phone, "code": otp["dev_code"], "name": "Пассажир проверки"})
    engine = create_engine(f"sqlite:///{db}")
    try:
        with Session(engine) as session:
            check(session.exec(select(User.id)).all() == [passenger["user"]["id"]]
                  and session.exec(select(RideRequest.id)).first() is None
                  and session.exec(select(RequestResponse.id)).first() is None, "Expected a fresh test database")
            driver = User(name="Водитель проверки", phone=phone, role=UserRole.driver)
            session.add(driver)
            for rid, origin, dest in [(101, "Уфа", "Баймак"), (102, "Сибай", "Акъяр")]:
                session.add(RideRequest(id=rid, passenger_id=passenger["user"]["id"], from_city=origin,
                                        to_city=dest, desired_at=utcnow() + timedelta(days=3)))
            session.flush()
            driver_id = driver.id
            for response_id, rid in [(7100, 102), (7101, 101)]:
                session.add(RequestResponse(id=response_id, request_id=rid, driver_id=driver_id, price=800, current_price=800))
            session.commit()
    finally:
        engine.dispose()
    return phone, driver_id, passenger["access_token"]


def device(args, stack):
    check(re.fullmatch(r"emulator-\d+", args.serial), "Select a disposable emulator explicitly")
    command = [args.adb, "-s", args.serial]
    def adb(*argv):
        return subprocess.check_output([*command, *argv], text=True, timeout=45).strip()
    check(adb("shell", "getprop", "ro.kernel.qemu") == "1", "Expected an emulator")
    listing = adb("shell", "cmd", "package", "list", "packages", "-U", PACKAGE)
    uid = re.search(r"^package:com\.yuldash\.app uid:(1[0-9]{4})$", listing, re.M)
    check(uid, "App UID outside isolated range")
    first_rules = {}
    for firewall in ("iptables", "ip6tables"):
        adb("shell", firewall, "-w", "-C", "OUTPUT", "!", "-o", "lo", "-m", "owner", "--uid-owner", "10000-19999", "-j", "REJECT")
        # Only rules ahead of this rejection could otherwise exempt the app.
        first = next((line for line in adb("shell", firewall, "-S", "OUTPUT").splitlines() if line.startswith("-A ")), "")
        check(first.startswith("-A OUTPUT ! -o lo -m owner --uid-owner 10000-19999 -j REJECT"), "App rejection must be first")
        first_rules[firewall] = first
    hashes = {}
    for package, apk in ((PACKAGE, args.apk), (PACKAGE + ".test", args.test_apk)):
        path = adb("shell", "pm", "path", package).removeprefix("package:")
        check(re.fullmatch(r"/data/app/[a-zA-Z0-9.~_=/+-]+/base.apk", path), "Expected one base APK")
        with apk.open("rb") as fp:
            digest = hashlib.file_digest(fp, "sha256").hexdigest()
        check(adb("shell", "sha256sum", path).split()[0] == digest, "Wrong installed APK for " + package)
        hashes[package] = digest
    mappings = {p[1]: p[2] for l in adb("reverse", "--list").splitlines() if len(p := l.split()) == 3}
    for port in ("tcp:8000", "tcp:8099"):
        if port in mappings:
            check(mappings[port] == port, "An occupied adb mapping targets another port")
        else:
            adb("reverse", "--no-rebind", port, port)
            stack.callback(adb, "reverse", "--remove", port)
    return command, {"api_level": adb("shell", "getprop", "ro.build.version.sdk"), "apk_sha256": hashes,
                     "app_uid": int(uid.group(1)), "first_output_rules": first_rules}


def verify_stage(stage, events, db, driver, passenger, failure, trial):
    android = [e for e in events if e.get("client") == "android"]
    guest = {}
    if stage == "kept":
        paths = ("/__qa/stand", "/health/ready", "/config/features", "/auth/request-code", "/auth/verify")
        observed = [{k: e[k] for k in ("method", "path", "status")} for e in android
                    if e["path"] in paths and e.get("status") == 200]
        check([r["method"] + " " + r["path"] for r in observed] ==
              [f"GET {p}" for p in paths[:3]] + [f"POST {p}" for p in paths[3:]],
              "Missing Android guest preflight or sign-in")
        guest["guest_and_auth_requests"] = observed
    wire = [{k: e[k] for k in ("method", "path", "status", "outcome", "fault") if k in e}
            for e in android if e["path"].split("?")[0].startswith(("/requests/", "/responses/"))]
    expected = [FEED]
    if stage == "withdrawn":
        expected = [DELETE, HISTORY, FEED] if failure == "after" else [DELETE, FEED]
    check([r["method"] + " " + r["path"] for r in wire] == expected and all(r.get("status") == 200 for r in wire),
          f"Unexpected Android traffic at {stage}: {wire}")
    for row in wire:
        lost = row["method"] == "DELETE" and failure == "after"
        check(row.get("outcome") == ("response_dropped_after_server" if lost else None)
              and row.get("fault") == (trial if lost else None), "Unexpected fault outcome")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        rows = connection.execute("SELECT id,request_id,driver_id,status FROM requestresponse ORDER BY id").fetchall()
    kept = stage == "kept"
    check(rows == [(7100, 102, driver, "offered"), (7101, 101, driver, "offered" if kept else "withdrawn")],
          "SQLite status or ownership disagrees at " + stage)
    visible = {str(rid): [r["id"] for r in request(f"{UPSTREAM}/requests/{rid}/responses", token=passenger)] for rid in (101, 102)}
    check(visible == {"101": [7101] if kept else [], "102": [7100]}, "Unexpected passenger view at " + stage)
    return {"stage": stage, **guest, "android_requests": wire, "sqlite_id_request_driver_status": rows, "passenger_response_ids": visible}


def run(args):
    stages = ["kept", "withdrawn", "reopened"]
    trial = secrets.token_hex(8)
    with ExitStack() as stack:
        command, info = device(args, stack)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="yuldash-android-withdraw-"))).resolve()
        run_id, db = stack.enter_context(stand(directory))
        phone, driver, passenger = prepare(db)
        offset = len(request(CONTROL + "/log"))
        journey = []
        options = {"class": CLASS, "withdrawLive": "local", "trial": trial, "run": run_id,
                   "language": args.language, "phone": phone}
        flags = [word for key, value in options.items() for word in ("-e", key, value)]
        cmd = [*command, "shell", "am", "instrument", "-w", "-r", *flags, PACKAGE + ".test/androidx.test.runner.AndroidJUnitRunner"]
        # An adb client exiting early does not stop instrumentation on the device.
        def stop_failed_trial(exc_type, exc, traceback):
            if exc_type is not None:
                subprocess.run([*command, "shell", "am", "force-stop", PACKAGE], timeout=10, check=False)
        stack.push(stop_failed_trial)
        proc = stack.enter_context(process(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
        lines = queue.Queue()
        def collect():
            with proc.stdout as stream:
                for line in stream:
                    lines.put(line.strip())
            lines.put(None)
        threading.Thread(target=collect, daemon=True).start()
        deadline = time.monotonic() + 270
        passed = False
        diagnosis = ""
        while time.monotonic() < deadline:
            try:
                line = lines.get(timeout=1)
            except queue.Empty:
                continue
            if line is None:
                break
            if line.startswith("INSTRUMENTATION_STATUS: withdrawStage="):
                stage = line.split("=", 1)[1]
                check(len(journey) < len(stages) and stage == stages[len(journey)], "Unexpected UI checkpoint")
                events = request(f"{CONTROL}/log?from={offset}")
                offset += len(events)
                journey.append(verify_stage(stage, events, db, driver, passenger, args.failure, trial))
                if stage == "kept" and args.failure == "after":
                    request(CONTROL + "/fault", {"mode": "drop", "method": "DELETE", "path": "^/responses/7101$", "count": 1, "tag": trial})
                request(CONTROL + "/fault", {"mode": "up", "tag": trial + "-" + stage})
                print(args.language, args.failure, stage, flush=True)
            if line == "OK (1 test)":
                passed = True
            if frame := re.search(r"RequestFeedWithdrawLiveInstrumentedTest\.kt:(\d+)", line):
                diagnosis = " at test line " + frame.group(1)
        check(passed and len(journey) == len(stages) and proc.wait(timeout=3) == 0,
              "Incomplete instrumentation after " + str([j["stage"] for j in journey]) + diagnosis)
        trailing = request(f"{CONTROL}/log?from={offset}")
        check(not any(e.get("client") == "android" and e["method"] != "GET" and
                      e["path"].startswith(("/requests/", "/responses/")) for e in trailing), "Unexpected trailing mutation")
        return {"result": "PASS", "stand": run_id, "trial": trial, "language": args.language, "failure": args.failure,
                "android": info, "screen": "RequestsFeedScreen", "checkpoints": journey}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--test-apk", type=Path, required=True)
    parser.add_argument("--language", choices=("ru", "ba"), required=True)
    parser.add_argument("--failure", choices=("direct", "after"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("--output must be a new file")
    result = run(args)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
        out.write("\n")
    print("PASS", args.language, args.failure)
