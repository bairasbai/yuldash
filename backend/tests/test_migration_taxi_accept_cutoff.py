"""The additive cutoff does not change existing order rows."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_upgrade_downgrade_upgrade_keeps_populated_orders(tmp_path, monkeypatch):
    spec = spec_from_file_location(
        "cutoff_migration",
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "di_taxi_accept_cutoff.py",
    )
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    db = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    try:
        with db.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE instantorder (id INTEGER PRIMARY KEY, status TEXT)")
            connection.exec_driver_sql("INSERT INTO instantorder VALUES (7, 'offered')")
            monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
            migration.upgrade()
            migration.upgrade()
            assert connection.exec_driver_sql("SELECT * FROM instantorder").one() == (7, "offered", None)
            migration.downgrade()
            assert connection.exec_driver_sql("SELECT * FROM instantorder").one() == (7, "offered")
            migration.upgrade()
            assert connection.exec_driver_sql("SELECT * FROM instantorder").one() == (7, "offered", None)
    finally:
        db.dispose()
