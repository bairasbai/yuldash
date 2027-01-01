import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from app.db import engine


def test_breakdown_stop_migration_preserves_existing_orders():
    module_path = Path(__file__).resolve().parents[1] / "alembic/versions/ez_taxi_breakdown_stop.py"
    spec = importlib.util.spec_from_file_location("taxi_breakdown_migration", module_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    migration_engine = engine if engine.dialect.name == "postgresql" else create_engine("sqlite://")
    with migration_engine.connect() as connection, connection.begin() as transaction:
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql("CREATE SCHEMA taxi07_test_migration")
            connection.exec_driver_sql("SET LOCAL search_path TO taxi07_test_migration")
        connection.exec_driver_sql("CREATE TABLE instantorder (id INTEGER PRIMARY KEY, to_text VARCHAR NOT NULL)")
        connection.execute(text("INSERT INTO instantorder (id, to_text) VALUES (1, 'Existing destination')"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        assert inspect(connection).get_columns("instantorder")[-1]["name"] == "breakdown_stop"
        assert connection.execute(text("SELECT to_text, breakdown_stop FROM instantorder")).one() == (
            "Existing destination", None,
        )
        transaction.rollback()
    if migration_engine is not engine:
        migration_engine.dispose()
