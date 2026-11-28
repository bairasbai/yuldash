"""Check the dormant attempt schema on a populated, disposable SQLite database."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_upgrade_downgrade_upgrade_preserves_parent_rows(tmp_path, monkeypatch):
    spec = spec_from_file_location(
        "attempt_migration",
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "dh_taxi_accept_attempt.py",
    )
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    db = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    try:
        with db.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.exec_driver_sql('CREATE TABLE "user" (id INTEGER PRIMARY KEY)')
            connection.exec_driver_sql("CREATE TABLE instantorder (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql('INSERT INTO "user" (id) VALUES (1)')
            connection.exec_driver_sql("INSERT INTO instantorder (id) VALUES (2)")
            monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
            migration.upgrade()
            migration.upgrade()  # Same-schema dev metadata bootstrap is tolerated.
            connection.exec_driver_sql(
                "INSERT INTO taxiacceptattempt VALUES (1, 2, ?, ?, 'retired')",
                ("94a0d533-a357-42ba-993a-39a7bfaefe48", bytes(32)),
            )
            migration.downgrade()
            assert not sa.inspect(connection).has_table("taxiacceptattempt")
            migration.upgrade()
            assert connection.exec_driver_sql("SELECT count(*) FROM taxiacceptattempt").scalar_one() == 0
            assert connection.exec_driver_sql('SELECT id FROM "user"').scalar_one() == 1
            assert connection.exec_driver_sql("SELECT id FROM instantorder").scalar_one() == 2
    finally:
        db.dispose()
