from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_manual_pause_migration_backfill_and_lossless_downgrade():
    path = Path(__file__).resolve().parents[1] / "alembic/versions/de_taxi_admin_pause.py"
    spec = spec_from_file_location("de_taxi_admin_pause_test", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    db = sa.create_engine("sqlite://")
    with db.begin() as con:
        con.exec_driver_sql("CREATE TABLE driverprofile (id INTEGER PRIMARY KEY, "
                            "taxi_paused_until DATETIME, taxi_pause_reason TEXT)")
        con.exec_driver_sql("INSERT INTO driverprofile VALUES "
                            "(1, '2027-12-12 00:00:00', 'admin'), (2, '2027-12-20 00:00:00', 'review')")
        with Operations.context(MigrationContext.configure(con)):
            migration.upgrade()
            migration.upgrade()
            assert con.exec_driver_sql("SELECT taxi_admin_paused_until FROM driverprofile ORDER BY id").all() == [
                ("2027-12-12 00:00:00",), (None,),
            ]
            con.exec_driver_sql("UPDATE driverprofile SET taxi_pause_reason = 'review' WHERE id = 1")
            with pytest.raises(RuntimeError, match="manual taxi pause"):
                migration.downgrade()
            con.exec_driver_sql("UPDATE driverprofile SET taxi_pause_reason = 'admin' WHERE id = 1")
            migration.downgrade()
            assert "taxi_admin_paused_until" not in {col["name"] for col in sa.inspect(con).get_columns("driverprofile")}
            migration.upgrade()
            assert con.exec_driver_sql("SELECT taxi_admin_paused_until FROM driverprofile WHERE id=1").scalar() == (
                "2027-12-12 00:00:00"
            )
    db.dispose()
