"""Migration adds a nullable, unique feedback identity to populated rows."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_upgrade_downgrade_upgrade_preserves_old_reasons(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "dj_taxi_skip_feedback.py"
    spec = spec_from_file_location("feedback_migration", script)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    db = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    try:
        with db.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE offerdecline (id INTEGER PRIMARY KEY, reason TEXT)")
            connection.exec_driver_sql("INSERT INTO offerdecline VALUES (1, 'far'), (2, 'cheap')")
            monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(connection)))
            module.upgrade()
            module.upgrade()
            legacy = [(1, "far", None), (2, "cheap", None)]
            assert connection.exec_driver_sql("SELECT * FROM offerdecline ORDER BY id").all() == legacy
            connection.exec_driver_sql("UPDATE offerdecline SET feedback_slot = 'slot' WHERE id = 1")
            with pytest.raises(sa.exc.IntegrityError):
                connection.exec_driver_sql("UPDATE offerdecline SET feedback_slot = 'slot' WHERE id = 2")
            module.downgrade()
            assert connection.exec_driver_sql("SELECT * FROM offerdecline ORDER BY id").all() == [
                (1, "far"), (2, "cheap"),
            ]
            module.upgrade()
            assert connection.exec_driver_sql("SELECT * FROM offerdecline ORDER BY id").all() == legacy
    finally:
        db.dispose()
