"""Run `python webapp/tests/browser/request-feed-withdraw/stand.py` from a backend venv.
Requires installed webapp dependencies, Node 22+, Playwright, and Chromium (or CHROMIUM_PATH).
"""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]


def fixture(phase, run_id, driver_id, passenger_id):
    from datetime import datetime, timedelta
    from sqlmodel import Session, select
    from app.config import settings
    from app.db import engine
    from app.models import Booking, BookingStatus, Rating, RequestResponse, Ride, RideCategory, RideRequest, RideStatus, User, UserRole
    from app.services import CITY_COORDS
    from app.timeutil import utcnow

    db = Path(os.environ["STAND_DB"]).resolve()
    assert db.name == "stand.db" and db.parent.resolve() == Path.cwd()
    assert db.parent.parent == Path(tempfile.gettempdir()).resolve() and db.parent.name.startswith("yuldash-withdraw-")
    assert settings.env == "dev" and engine.dialect.name == "sqlite" and Path(engine.url.database).resolve() == db
    api = "http://127.0.0.1:" + str(int(os.environ["QA_API_PORT"]))
    with urlopen(api + "/__qa/stand", timeout=5) as response:
        proof = json.load(response)
    assert proof["run_id"] == run_id and Path(proof["database"]).resolve() == db
    assert proof["sms"] == "mock" and proof["external"] == "blocked"

    with Session(engine) as session:
        driver = session.get(User, int(driver_id))
        passenger = session.get(User, int(passenger_id))
        assert driver and driver.name == "Водитель проверки" and passenger and passenger.name == "Пассажир проверки"
        assert driver.id != passenger.id
        if phase == "prepare":
            assert session.exec(select(RideRequest)).first() is None and session.exec(select(RequestResponse)).first() is None
            driver.role = UserRole.driver
            session.add(driver)
            for rid, start, end in [(101, "Уфа", "Баймак"), (102, "Сибай", "Акъяр")]:
                session.add(RideRequest(id=rid, passenger_id=passenger.id, from_city=start, to_city=end,
                                        desired_at=utcnow() + timedelta(days=3)))
            session.flush()
            session.add(RequestResponse(id=7100, request_id=102, driver_id=driver.id, price=800, current_price=800))
            session.commit()
        elif phase == "full-card":
            # A real feed response with a priced intermediate pickup, aggregated passenger rating, and preferences.
            passenger.verified = True
            session.add(passenger)
            for stars, days_ago in [(4, 40), (5, 3)]:
                day = utcnow() - timedelta(days=days_ago)
                past = Ride(driver_id=driver.id, from_city="Сибай", to_city="Акъяр", depart_at=day,
                            seats_total=2, seats_left=1, status=RideStatus.done)
                session.add(past)
                session.flush()
                booking = Booking(ride_id=past.id, passenger_id=passenger.id, status=BookingStatus.done)
                session.add(booking)
                session.flush()
                session.add(Rating(booking_id=booking.id, rater_id=driver.id, ratee_id=passenger.id, stars=stars, created_at=day))
            depart = datetime(2099, 1, 14, 5, 30)
            km = CITY_COORDS
            ride = Ride(id=31, driver_id=driver.id, from_city="Сибай", to_city="Акъяр", waypoints="Ургаза",
                        from_lat=km["Сибай"][0], from_lng=km["Сибай"][1],
                        to_lat=km["Акъяр"][0], to_lng=km["Акъяр"][1],
                        depart_at=depart, price=700, stop_prices_json="[200]", seats_total=3, seats_left=3,
                        category=RideCategory.hospital, child_seat=True, baggage=True)
            request = RideRequest(id=103, passenger_id=passenger.id, from_city="Ургаза", to_city="Акъяр",
                                  from_lat=km["Ургаза"][0], from_lng=km["Ургаза"][1],
                                  to_lat=km["Акъяр"][0], to_lng=km["Акъяр"][1],
                                  desired_at=depart, seats=2, max_price=750, category=RideCategory.hospital,
                                  child_seat=True, baggage=True, non_smoking=True, comment="Встречаемся у остановки.")
            session.add_all([ride, request])
            session.flush()
            session.add(RequestResponse(id=9105, request_id=request.id, driver_id=driver.id, price=500, current_price=500))
            session.commit()
        elif phase != "read":
            raise ValueError(phase)
        rows = session.exec(select(RequestResponse).order_by(RequestResponse.id)).all()
        print(json.dumps([[row.id, row.request_id, row.driver_id, row.status] for row in rows]))


def run(work):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node 22+ is required on PATH")
    # Ask the OS for two distinct loopback ports while both sockets are held.
    with socket.socket() as api_socket, socket.socket() as site_socket:
        api_socket.bind(("127.0.0.1", 0))
        site_socket.bind(("127.0.0.1", 0))
        api_port, site_port = api_socket.getsockname()[1], site_socket.getsockname()[1]
    db = work / "stand.db"
    api, web = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{site_port}"
    env = {key: os.environ[key] for key in (
        "PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TEMP", "TMP", "LANG", "NODE_PATH",
        "CHROMIUM_PATH", "PLAYWRIGHT_BROWSERS_PATH",
    ) if key in os.environ}
    env.update(HOME=str(work), USERPROFILE=str(work), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=str(ROOT / "backend"), DATABASE_URL=f"sqlite:///{db}", ENV="dev",
               STAND_DB=str(db), QA_API_PORT=str(api_port), QA_WEB_PORT=str(site_port), QA_PYTHON=sys.executable,
               JWT_SECRET=secrets.token_urlsafe(48), SMS_PROVIDER="mock", PAYMENTS_PROVIDER="mock",
               MEDIA_BASE_URL=api, PUBLIC_BASE_URL=api, CORS_ORIGINS=web, SEED_DEMO="false",
               WEATHER_WARNINGS_ENABLED="false", DAILY_DIGEST_ENABLED="false", RATE_LIMIT_PER_MIN="5000",
               VITE_API_BASE=api)
    cmd = [sys.executable, "-B", str(ROOT / "tools/rideshare_e2e/qa_server.py"), str(db), str(api_port)]
    with (work / "backend.log").open("w") as log, subprocess.Popen(cmd, cwd=work, env=env, stdout=log, stderr=log) as server:
        try:
            for _ in range(160):
                if server.poll() is not None:
                    raise RuntimeError(f"QA server exited with {server.returncode}. Check backend dependencies.")
                try:
                    with urlopen(api + "/health/ready", timeout=1) as reply:
                        if json.load(reply).get("ready") is True:
                            break
                except URLError:
                    time.sleep(0.25)
            else:
                raise RuntimeError("Isolated backend readiness timed out")
            webapp = ROOT / "webapp"
            build = [node, str(webapp / "node_modules/vite/bin/vite.js"), "build", "--outDir", str(work / "dist")]
            built = subprocess.run(build, cwd=webapp, env=env, capture_output=True, text=True, timeout=150)
            if built.returncode:
                raise RuntimeError("PWA build failed: " + built.stderr[-2000:])
            # Use the installed Playwright browser cache; browser profiles and the QA database are temporary.
            client_env = {**env, **{key: os.environ[key] for key in (
                "HOME", "USERPROFILE", "LOCALAPPDATA", "XDG_CACHE_HOME",
            ) if key in os.environ}}
            subprocess.run([node, str(HERE / "live.mjs")], cwd=work, env=client_env, check=True, timeout=240)
        finally:
            server.terminate()
            try:
                server.wait(timeout=8)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        fixture(*sys.argv[1:])
    else:
        with tempfile.TemporaryDirectory(prefix="yuldash-withdraw-") as tmp:
            run(Path(tmp).resolve())
