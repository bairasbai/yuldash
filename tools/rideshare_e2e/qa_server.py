"""Local QA entry point for the existing Windows launcher."""
from contextlib import asynccontextmanager
import ipaddress
import os
from pathlib import Path
import socket
import sys
from uuid import uuid4

def loopback(host):
    if host in (None, "", "localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def guard(original, get_host):
    def checked(*args, **kwargs):
        if not loopback(get_host(*args, **kwargs)):
            raise OSError("Only loopback connections are allowed in the test stand")
        return original(*args, **kwargs)
    return checked


def host_argument(host, *args, **kwargs):
    return host


def connection_host(sock, address):
    return address[0] if sock.family in (socket.AF_INET, socket.AF_INET6) else None


socket.getaddrinfo = guard(socket.getaddrinfo, host_argument)
socket.gethostbyname = guard(socket.gethostbyname, host_argument)
socket.gethostbyname_ex = guard(socket.gethostbyname_ex, host_argument)
socket.socket.connect = guard(socket.socket.connect, connection_host)
socket.socket.connect_ex = guard(socket.socket.connect_ex, connection_host)

import uvicorn
from fastapi import Request
from sqlalchemy import text
from sqlmodel import Session

from qa_pg_read import QA_PORT, postgres_database_name

from app.config import settings
from app.db import engine
from app.main import app
from app.models import AppSetting, PickupPoint
from app.owner_switches import LOGIN_METHODS
from app.ride_stops import stop_point

database = Path(sys.argv[1]).resolve()
port = int(sys.argv[2])
telegram_secret = os.environ.get("RSACC_TELEGRAM_SECRET", "")
telegram_token = "synthetic-local-qa-bot" if telegram_secret else ""
bank_control_key = os.environ.get("RSACC_BANK_CONTROL_KEY", "")
if (
    settings.env != "dev"
    or settings.sms_provider != "mock"
    or settings.payments_provider != "mock"
    or any((settings.firebase_credentials, settings.sentry_dsn, settings.redis_url))
    or settings.telegram_bot_token != telegram_token
    or settings.telegram_webhook_secret != telegram_secret
    or database.exists()
):
    raise RuntimeError("The local stand requires fresh data and mock providers")

pg_url = os.environ.get("RSACC_PG_URL", "")
if pg_url:
    pg_name = postgres_database_name(pg_url)
    if engine.url.render_as_string(hide_password=False) != pg_url:
        raise RuntimeError("The stand requires the selected PostgreSQL QA database")
else:
    if engine.dialect.name != "sqlite" or Path(engine.url.database).resolve() != database:
        raise RuntimeError("The stand requires the selected local SQLite file")
    pg_name = None


PILOT_ORDER = {
    "Сибай": 0,
    "Мукасово 1-е (Баймакский р-н)": 1,
    "Мукасово 2-е (Баймакский р-н)": 1,
    "Ахмерово (Баймакский р-н)": 2,
    "1-е Туркменево (Баймакский р-н)": 3,
    "2-е Туркменево (Баймакский р-н)": 3,
    "Большебасаево (Баймакский р-н)": 4,
    "Исянбетово (Баймакский р-н)": 4,
    "Кусеево (Баймакский р-н)": 5,
}
pilot_route_order = os.environ.get("RSACC_PILOT_ROUTE_ORDER") == "1"
if pilot_route_order:
    # Synthetic positions. Named branches use their junction's rank.
    settings.rideshare_pilot_only = True
    settings.rideshare_pilot_stop_order = PILOT_ORDER
    if settings.rideshare_pilot_second_enabled:
        raise RuntimeError("The first-corridor stand requires the second corridor to be disabled")


def verify_postgres(connection):
    name, address, port_number = connection.execute(text(
        "SELECT current_database(), host(inet_server_addr()), inet_server_port()"
    )).one()
    if (name, address, port_number) != (pg_name, "127.0.0.1", QA_PORT):
        raise RuntimeError("The stand is connected to a different PostgreSQL database")


if pg_name:
    with engine.connect() as connection:
        verify_postgres(connection)
        populated = connection.execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'public')"
        )).scalar_one()
        if populated:
            raise RuntimeError("The selected PostgreSQL QA database is not empty")

run_id = uuid4().hex
app_lifespan = app.router.lifespan_context


def seed_detour_landmarks(session):
    # Distinct synthetic points near both pickup stops on the reversible pilot corridor.
    if not (settings.rideshare_booking_policy_v52 and settings.rideshare_detour_agreement_enabled):
        raise RuntimeError("The QA detour fixture requires detour consent on the test stand")
    for city in ("Мукасово 1-е (Баймакский р-н)", "1-е Туркменево (Баймакский р-н)"):
        point = stop_point({}, city)
        if point is None:
            raise RuntimeError(f"The QA detour stop is unavailable: {city}")
        session.add(PickupPoint(
            city=city, title_ru="Тестовые ворота", title_ba="Һынау ҡапҡаһы",
            lat=point.lat + 0.004, lng=point.lng, is_seed=True,
        ))


@asynccontextmanager
async def qa_lifespan(application):
    async with app_lifespan(application):
        # create_all deliberately skips data migrations. Seed the rows from ck_owner_switches.
        with Session(engine) as session:
            for method in LOGIN_METHODS:
                key = f"login.{method}"
                if session.get(AppSetting, key) is None:
                    session.add(AppSetting(key=key))
            if os.environ.get("RSACC_DETOUR_LANDMARKS") == "1":
                seed_detour_landmarks(session)
            session.commit()
        if pg_name:
            with database.open("x", encoding="utf-8") as marker:
                marker.write(run_id)
        yield


app.router.lifespan_context = qa_lifespan
if bank_control_key:
    from qa_bank import mount_synthetic_bank

    mount_synthetic_bank(app, engine, bank_control_key)


@app.middleware("http")
async def identify_probe(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/config/features":
        response.headers["X-Yuldash-QA-Run"] = run_id
    return response


@app.get("/__qa/stand", include_in_schema=False)
def qa_stand():
    with engine.connect() as connection:
        if pg_name:
            verify_postgres(connection)
            if database.read_text(encoding="utf-8") != run_id:
                raise RuntimeError("The PostgreSQL stand marker does not match this run")
        else:
            current = next(row.file for row in connection.exec_driver_sql("PRAGMA database_list") if row.name == "main")
            if Path(current).resolve() != database:
                raise RuntimeError("The stand is connected to a different SQLite database")
    return {
        "run_id": run_id, "database": str(database), "sms": "mock",
        **({"postgres_database": pg_name} if pg_name else {}),
        **({"pilot_stop_order": PILOT_ORDER, "pilot_second_enabled": settings.rideshare_pilot_second_enabled}
           if pilot_route_order else {}),
        "external": "blocked", "telegram_mock": bool(telegram_secret), "bank_mock": bool(bank_control_key),
    }


uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, proxy_headers=False)
