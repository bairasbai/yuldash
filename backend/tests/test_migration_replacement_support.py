from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.db import engine as test_engine
from app.rideshare_replacement import _is_duplicate_ticket
from test_migrations_match_the_models import _config


@pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
def test_migration_preserves_old_threads_and_applies_booking_constraints(dialect):
    if dialect == "postgresql" and test_engine.dialect.name != dialect:
        pytest.skip("requires isolated PostgreSQL")
    if dialect == "postgresql":
        assert test_engine.url.host in {"127.0.0.1", "localhost", "::1"}
    revision = ScriptDirectory.from_config(_config()).get_revision("es_replacement_support").module
    engine = create_engine("sqlite://") if dialect == "sqlite" else test_engine
    try:
        with engine.begin() as db:
            if dialect == "sqlite":
                db.execute(text("PRAGMA foreign_keys=ON"))
            else:
                schema = f"qa_replacement_support_{uuid4().hex}"
                db.execute(text(f"CREATE SCHEMA {schema}"))
                db.execute(text(f"SET LOCAL search_path TO {schema}"))

            db.execute(text("CREATE TABLE booking (id INTEGER PRIMARY KEY)"))
            db.execute(text("CREATE TABLE supportticket (id INTEGER PRIMARY KEY)"))
            db.execute(text(
                "CREATE TABLE supportmessage (id INTEGER PRIMARY KEY, "
                "ticket_id INTEGER NOT NULL REFERENCES supportticket (id))"
            ))
            db.execute(text("INSERT INTO supportticket (id) VALUES (1), (2)"))
            db.execute(text("INSERT INTO supportmessage (id, ticket_id) VALUES (1, 1), (2, 2)"))
            db.execute(text("INSERT INTO booking (id) VALUES (3)"))

            with Operations.context(MigrationContext.configure(db)):
                revision.upgrade()
                revision.upgrade()
                columns = {col["name"]: col for col in inspect(db).get_columns("supportticket")}
                assert columns["replacement_booking_id"]["nullable"]
                assert db.execute(text("SELECT replacement_booking_id FROM supportticket ORDER BY id")).scalars().all() == [None, None]
                db.execute(text("UPDATE supportticket SET replacement_booking_id = 3 WHERE id = 1"))
                with pytest.raises(IntegrityError) as duplicate, db.begin_nested():
                    db.execute(text("UPDATE supportticket SET replacement_booking_id = 3 WHERE id = 2"))
                assert _is_duplicate_ticket(duplicate.value)
                with pytest.raises(IntegrityError) as missing, db.begin_nested():
                    db.execute(text("UPDATE supportticket SET replacement_booking_id = 4 WHERE id = 2"))
                assert not _is_duplicate_ticket(missing.value)
                with pytest.raises(RuntimeError, match="Refusing to discard linked"):
                    revision.downgrade()

                db.execute(text("DELETE FROM booking WHERE id = 3"))
                assert db.execute(text("SELECT replacement_booking_id FROM supportticket ORDER BY id")).scalars().all() == [None, None]
                revision.downgrade()
                assert {col["name"] for col in inspect(db).get_columns("supportticket")} == {"id"}
                assert db.execute(text("SELECT ticket_id FROM supportmessage ORDER BY id")).scalars().all() == [1, 2]
                revision.upgrade()
            db.rollback()
    finally:
        if dialect == "sqlite":
            engine.dispose()
