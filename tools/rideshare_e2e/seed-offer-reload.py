"""Prepare a separate 450-ruble offer on the selected local qa_server.py stand."""
import json
import os
import re
import secrets
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path

import httpx
from sqlmodel import Session, create_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from app.models import RequestResponse, Ride, RideRequest, User, UserRole
from app.request_segments import snapshot
from app.timeutil import utcnow


def checked_stand(database):
    # qa_server.py itself refuses to start on an existing database. Verify both ends
    # of the wire proxy before opening the explicitly selected SQLite for writing.
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
        proofs = []
        for port in (8010, 8000):
            response = client.get(f"http://127.0.0.1:{port}/__qa/stand")
            response.raise_for_status()
            proofs.append(response.json())
    stand = proofs[0]
    if (stand != proofs[1] or not re.fullmatch(r"[0-9a-f]{32}", stand.get("run_id", ""))
            or stand.get("sms") != "mock" or stand.get("external") != "blocked"
            or Path(stand["database"]).resolve(strict=True) != database):
        raise RuntimeError("The proxy, backend and selected mock database must match")
    return stand["run_id"]


def seed(database, run_id):
    # mode=rw precludes silently creating a replacement if the stand has disappeared.
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(database.as_uri() + "?mode=rw", uri=True))
    with Session(engine) as session, session.begin():
        number = secrets.randbelow(10**6)
        driver = User(phone=f"+79990{number:06d}", name="Ильдар", verified=True, role=UserRole.driver)
        passenger = User(phone=f"+79991{number:06d}", name="Гульназ", verified=True, role=UserRole.passenger)
        session.add_all([driver, passenger])
        session.flush()
        depart = utcnow() + timedelta(days=4)
        ride = Ride(driver_id=driver.id, from_city="Сибай", to_city="Акъяр", waypoints="Ургаза | Бурибай",
                    depart_at=depart, seats_total=3, seats_left=3, price=700)
        request = RideRequest(passenger_id=passenger.id, from_city="Ургаза", to_city="Бурибай",
                              desired_at=depart, seats=1)
        session.add_all([ride, request])
        session.flush()
        offer = RequestResponse(request_id=request.id, driver_id=driver.id, ride_id=ride.id,
                                price=450, current_price=450, pickup_stop=request.from_city,
                                dropoff_stop=request.to_city, route_snapshot=snapshot(ride, request))
        session.add(offer)
        session.flush()
        return {
            "run_id": run_id, "ride_id": ride.id, "request_id": request.id, "response_id": offer.id,
            "driver": {"id": driver.id, "phone": driver.phone, "name": driver.name},
            "passenger": {"id": passenger.id, "phone": passenger.phone, "name": passenger.name},
        }


if __name__ == "__main__":
    path = Path(os.environ["STAND_DB"])
    if not path.is_absolute():
        raise ValueError("STAND_DB must be an absolute path to the running QA database")
    path = path.resolve(strict=True)
    print(json.dumps(seed(path, checked_stand(path))))
