import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from sqlmodel import Session

from app.db import engine as isolated_engine
from app.models import InstantOrder, User


PREVIOUS = "fa_merge_taxi07_v5207"
EARLY_EXIT = "fb_taxi_early_exit_request"
HEAD = "fc_taxi_payment_dispute"


def test_early_exit_migration_keeps_existing_order_and_a_single_head(tmp_path, monkeypatch):
    url = isolated_engine.url
    if url.get_backend_name() == "postgresql":
        ephemeral_loopback = (
            url.host == "127.0.0.1" and url.port is not None and url.port >= 49152
        )
        ci_service = (
            os.environ.get("GITHUB_ACTIONS") == "true"
            and (url.host, url.port, url.username, url.database)
            == ("localhost", 5432, "yuldash", "yuldash_run")
        )
        assert ephemeral_loopback or ci_service, "Migration tests require a separate PostgreSQL test database"
        with isolated_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("CREATE DATABASE taxi08_migration")
        url = url.set(database="taxi08_migration")
    else:
        assert url.get_backend_name() == "sqlite"
        url = make_url(f"sqlite:///{(tmp_path / 'taxi08_migration.db').as_posix()}")

    monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
    backend = Path.cwd()
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == [HEAD]
    engine = create_engine(url)
    try:
        # The old baseline creates up-to-date tables on a fresh database.
        command.upgrade(config, HEAD)
        with Session(engine) as session:
            customer = User(phone="+70000000058", name="Synthetic customer")
            session.add(customer)
            session.flush()
            order = InstantOrder(
                passenger_id=customer.id, from_lat=52.7, from_lng=58.5, to_lat=52.8, to_lng=58.6,
                to_text="Финиш стенда", price_estimate=300, for_other=True,
                breakdown_stop={"lat": 52.75, "lng": 58.55},
            )
            session.add(order)
            session.flush()
            order_id = order.id
            session.commit()
        command.downgrade(config, EARLY_EXIT)
        with engine.connect() as connection:
            assert "uq_incident_taxi_payment" not in {i["name"] for i in inspect(connection).get_indexes("incident")}
        command.downgrade(config, PREVIOUS)
        with engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_heads() == (PREVIOUS,)
            assert "early_exit_request" not in {c["name"] for c in inspect(connection).get_columns("instantorder")}

        command.upgrade(config, HEAD)
        with engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_heads() == (HEAD,)
            index = next(i for i in inspect(connection).get_indexes("incident") if i["name"] == "uq_incident_taxi_payment")
            assert index["unique"] and index["column_names"] == ["order_id"]
            assert "taxi_payment_dispute" in str(index["dialect_options"][f"{connection.dialect.name}_where"])
        with Session(engine) as session:
            stored = session.get(InstantOrder, order_id)
            assert (stored.to_text, stored.price_estimate, stored.for_other) == ("Финиш стенда", 300, True)
            assert stored.breakdown_stop == {"lat": 52.75, "lng": 58.55}
            assert stored.early_exit_request is None
    finally:
        engine.dispose()
