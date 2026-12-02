"""Check Android route-watch recovery against a fresh loopback qa_server.py and proxy.mjs.

Build and install :app:assembleDebug and :app:assembleDebugAndroidTest with
YULDASH_NATIVE_QA_PINNED_API=true and YULDASH_DEBUG_API_BASE_URL=http://127.0.0.1:8000.
On a signed-out disposable emulator, turn airplane mode on, disable Wi-Fi and data, and set mobile_data=0 in global settings on AVDs without a SIM.
Set STAND_DB to the absolute SQLite path of the running stand (ports 8000/8010/8099).
Run with --serial emulator-5554 --apk android/app/build/outputs/apk/debug/app-debug.apk
--surface inline --language ru --failure after --output android-ru-after.json. Repeat for inline/list × ru/ba × before/after.
Requires Python 3.9+, adb (or --adb PATH), and the matching installed test APK.
"""
import argparse
import hashlib
import json
import os
import queue
import re
import secrets
import sqlite3
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

API = "http://127.0.0.1:8000"
UPSTREAM = "http://127.0.0.1:8010"
CONTROL = "http://127.0.0.1:8099"
CLASS = "com.yuldash.app.RouteWatchLiveInstrumentedTest"
PACKAGE = "com.yuldash.app"
TARGET = ("Уфа", "Баймак", None, "forward", "rides")
NEIGHBOR = ("Сибай", "Акъяр", None, "forward", "rides")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def request(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with http.open(req, timeout=10) as response:
        return json.load(response)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(args):
    db = Path(os.environ["STAND_DB"])
    check(db.is_absolute(), "STAND_DB must be an absolute path")
    db = db.resolve(strict=True)
    proof = request(API + "/__qa/stand")
    check(proof == request(UPSTREAM + "/__qa/stand") and proof["sms"] == "mock" and
          proof["external"] == "blocked" and Path(proof["database"]).resolve(strict=True) == db and
          re.fullmatch("[0-9a-f]{32}", proof["run_id"]), "Proxy, backend and selected mock database must match")
    # A different QA proxy can serve a valid /log. Bind control to this data plane
    # before installing any fault or entering a cleanup that could clear one.
    start = len(request(CONTROL + "/log"))
    name = "probe_" + secrets.token_hex(16)
    check(request(API + "/__qa/stand?" + name + "=1") == proof, "Proof changed during control probe")
    events = request(f"{CONTROL}/log?from={start}")
    check(any(e.get("method") == "GET" and e.get("path") == "/__qa/stand?" + name + "=…" and
              e.get("status") == 200 for e in events), "Control port does not observe the selected proxy")
    run_id = proof["run_id"]
    trial = secrets.token_hex(8)

    check(re.fullmatch(r"emulator-\d+", args.serial), "Select a disposable emulator explicitly")
    adb_cmd = [args.adb, "-s", args.serial]
    def adb(*cmd):
        return subprocess.check_output([*adb_cmd, *cmd], text=True, timeout=60).strip()

    check(adb("shell", "getprop", "ro.kernel.qemu") == "1" and
          adb("shell", "settings", "get", "global", "airplane_mode_on") == "1", "Expected an offline emulator")
    for setting in ("wifi_on", "mobile_data"):
        check(adb("shell", "settings", "get", "global", setting) == "0", f"Disable {setting} on the test AVD")
    def installed_hash(package):
        path = adb("shell", "pm", "path", package)
        check(re.fullmatch(r"package:/data/app/[A-Za-z0-9_~\-=/\.]+/base.apk", path), "Expected a single installed debug APK")
        return adb("shell", "sha256sum", path[len("package:"):]).split()[0]
    product = installed_hash(PACKAGE)
    check(product == file_hash(args.apk), "Installed product APK differs from --apk")
    test_apk = installed_hash(PACKAGE + ".test")
    phone = f"+79999{secrets.randbelow(10**6):06d}"
    connection = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    def owner():
        return connection.execute("SELECT id FROM user WHERE phone=?", (phone,)).fetchone()
    check(owner() is None, "Unexpected collision with a preexisting account")
    def snapshot():
        user = owner()
        check(user is not None, "The synthetic account did not sign in")
        return connection.execute("SELECT id,from_city,to_city,watch_date,direction,watch_kind "
                                  "FROM routewatch WHERE user_id=? ORDER BY id", user).fetchall()

    stages = ["initial", "created", "created_reopened", "deleted", "deleted_reopened"]
    if args.failure == "before":
        stages.insert(stages.index("created"), "create_retry")
        stages.insert(stages.index("deleted"), "delete_retry")
    evidence = []
    neighbor_id = target_id = None
    log_since = len(request(CONTROL + "/log"))
    def read_wire():
        nonlocal log_since
        events = request(f"{CONTROL}/log?from={log_since}")
        log_since += len(events)
        return [e for e in events if e.get("client") == "android"]
    baseline = []
    def observe(stage):
        nonlocal neighbor_id, target_id, baseline
        check(stage == stages[len(evidence)], "Unexpected device checkpoint " + stage)
        rows = snapshot()
        ids = {tuple(r[1:]): r[0] for r in rows}
        present = stage in ("created", "created_reopened", "delete_retry")
        check(len(rows) == 1 + int(present) and set(ids) == ({NEIGHBOR, TARGET} if present else {NEIGHBOR}),
              "Unexpected route subscriptions at " + stage)
        if stage == "initial":
            neighbor_id = ids[NEIGHBOR]
        check(neighbor_id == ids[NEIGHBOR], "Neighbor subscription ID changed")
        if stage == "created":
            target_id = ids[TARGET]
        if present:
            check(target_id == ids[TARGET] and target_id != neighbor_id, "Target subscription ID changed")

        events = read_wire()
        check(any(e["method"] == "GET" and e["path"] == "/route-watch" and e.get("status") == 200 for e in events),
              "Missing fresh Android GET at " + stage)
        writes = [{k: e[k] for k in ("method", "path", "status", "outcome") if k in e}
                  for e in events if e["path"].startswith("/route-watch") and e["method"] in ("POST", "DELETE")]
        create = stage in ("initial", "create_retry", "created")
        remove = stage in ("delete_retry", "deleted")
        check(len(writes) == int(create or remove), "Unrequested route mutations at " + stage)
        if writes:
            write = writes[0]
            check(write["method"] == ("POST" if create else "DELETE") and
                  write["path"] == ("/route-watch" if create else f"/route-watch/{target_id}"), "Wrong mutation target")
            if stage.endswith("_retry"):
                check(write.get("outcome") == "held_before_forward" and "status" not in write, "Expected pre-server cutoff")
            else:
                expected = "response_dropped_after_server" if args.failure == "after" and stage != "initial" else None
                check(write.get("status") == 200 and write.get("outcome") == expected, "Wrong server outcome")
        if stage == "initial":
            check(any(e["path"] == "/config/features" and e.get("status") == 200 for e in events), "Missing guest feature probe")
            baseline = writes
            writes = []  # The first POST deliberately created only the neighboring control row.
        evidence.append({"stage": stage, "sqlite": [dict(zip(("id", "from", "to", "date", "direction", "kind"), r)) for r in rows],
                         "target_writes": writes, "route_reads": sum(e["method"] == "GET" and e["path"] == "/route-watch" and
                                                                    e.get("status") == 200 for e in events)})
        print(args.surface, args.language, args.failure, stage, flush=True)
        tag = f"{trial}-{stage}"
        if stage in ("initial", "created_reopened"):
            op = "POST" if stage == "initial" else "DELETE"
            path = "/route-watch" if op == "POST" else f"/route-watch/{target_id}"
            request(CONTROL + "/fault", {"mode": "before-forward" if args.failure == "before" else "drop",
                    "method": op, "path": "^" + path + "$", "untilClear": args.failure == "before", "tag": tag})
        else:
            request(CONTROL + "/fault", {"mode": "clear", "tag": tag})

    cmd = [*adb_cmd, "shell", "am", "instrument", "-w", "-r", "-e", "class", CLASS, "-e", "routeWatchLive", "local",
           "-e", "surface", args.surface, "-e", "trial", trial, "-e", "run", run_id, "-e", "language", args.language, "-e", "failure", args.failure, "-e", "phone", phone,
           PACKAGE + ".test/androidx.test.runner.AndroidJUnitRunner"]
    ports = ("tcp:8000", "tcp:8099")
    managed_ports = []
    proc = None
    try:
        # Preserve existing matching reverses; never replace another mapping.
        mappings = {parts[1]: parts[2] for line in adb("reverse", "--list").splitlines() if len(parts := line.split()) == 3}
        for port in ports:
            if port in mappings:
                check(mappings[port] == port, "ADB reverse already points to a different port")
            else:
                adb("reverse", "--no-rebind", port, port)
                managed_ports.append(port)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        messages = queue.Queue()
        def collect():
            with proc.stdout as stream:
                for line in stream:
                    messages.put(line.strip())
            messages.put(None)
        threading.Thread(target=collect, daemon=True).start()
        deadline = time.monotonic() + 420
        passed = False
        diagnosis = ""
        while time.monotonic() < deadline:
            try:
                line = messages.get(timeout=1)
            except queue.Empty:
                continue
            if line is None:
                break
            if line.startswith("INSTRUMENTATION_STATUS: watchStage="):
                observe(line.split("=", 1)[1])
            if line == "OK (1 test)":
                passed = True
            if line.startswith(("java.lang.AssertionError", "java.lang.IllegalStateException", "androidx.compose.ui.test.ComposeTimeoutException")):
                diagnosis = line.split(":", 1)[0]
            if frame := re.search(r"RouteWatchLiveInstrumentedTest\.kt:(\d+)", line):
                if " at line " not in diagnosis:
                    diagnosis += " at line " + frame.group(1)
        check(passed and proc.wait(timeout=5) == 0 and len(evidence) == len(stages),
              "Android instrumentation did not finish the journey; completed " + str([e["stage"] for e in evidence]) + " " + diagnosis)
        check(not any(e["method"] in ("POST", "DELETE") and e["path"].startswith("/route-watch") for e in read_wire()),
              "Unexpected mutation after final reopening")
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
            adb("shell", "am", "force-stop", PACKAGE)
        try:
            request(CONTROL + "/fault", {"mode": "clear"})
        finally:
            for port in managed_ports:
                adb("reverse", "--remove", port)
            connection.close()

    writes = [w for stage in evidence for w in stage["target_writes"]]
    return {"status": "PASS", "language": args.language, "failure": args.failure, "application_apk_sha256": product,
            "test_apk_sha256": test_apk, "android_sdk": adb("shell", "getprop", "ro.build.version.sdk"),
            "ui": {"inline": "NearbyWatchButton", "list": "RouteWatchesScreen"}[args.surface],
            "reopen": "Component removed and added back to the Compose tree",
            "neighbor_setup": baseline, "neighbor_id": neighbor_id, "target_id": target_id,
            "target_attempts": {m: sum(w["method"] == m for w in writes) for m in ("POST", "DELETE")},
            "target_backend_responses": {m: sum(w["method"] == m and w.get("status") == 200 for w in writes)
                                          for m in ("POST", "DELETE")}, "checkpoints": evidence}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--surface", choices=("inline", "list"), required=True)
    parser.add_argument("--language", choices=("ba", "ru"), required=True)
    parser.add_argument("--failure", choices=("before", "after"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("--output must be a new file")
    result = run(args)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
        out.write("\n")
    print("PASS", args.language, args.failure, "target", result["target_id"], "neighbor", result["neighbor_id"])
