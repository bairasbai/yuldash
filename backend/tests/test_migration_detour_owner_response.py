from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.db import engine as test_engine
from test_migrations_match_the_models import _config


@pytest.mark.parametrize("dialect", ("sqlite", "postgresql"))
def test_detour_owner_response_migration_keeps_the_moderation_case_and_protects_replies(dialect):
    if dialect == "postgresql" and test_engine.dialect.name != dialect:
        pytest.skip("requires an isolated PostgreSQL database")
    revision = ScriptDirectory.from_config(_config()).get_revision("ed_detour_owner_response").module
    engine = create_engine("sqlite://") if dialect == "sqlite" else test_engine
    with engine.connect() as db, db.begin() as transaction:
        if dialect == "sqlite":
            db.execute(text("PRAGMA foreign_keys=ON"))
        else:
            schema = f"qa_owner_response_{uuid4().hex}"
            db.execute(text(f"CREATE SCHEMA {schema}"))
            db.execute(text(f"SET LOCAL search_path TO {schema}"))
        for table in ("user", "booking", "incident"):
            db.execute(text(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY)'))
            db.execute(text(f'INSERT INTO "{table}" (id) VALUES (1)'))

        with Operations.context(MigrationContext.configure(db)):
            revision.upgrade()
            revision.upgrade()
            assert set(column["name"] for column in inspect(db).get_columns("detourownerresponse")) == {
                "key_hash", "booking_id", "incident_id", "owner_id", "kind", "proposal_version",
                "boarding_at", "version", "outcome", "effect", "contact_claimed", "responded_at",
            }
            db.execute(text(
                "INSERT INTO detourownerresponse (key_hash, booking_id, incident_id, owner_id, kind, proposal_version, "
                "boarding_at, version, outcome, effect, contact_claimed, responded_at) VALUES "
                "(:hash, 1, 1, 1, 'dropoff', 2, :stamp, 1, 'cannot_verify', 'under_review', false, :stamp)",
            ), {"hash": "f" * 64, "stamp": "2026-12-13 08:00:00"})
            with pytest.raises(RuntimeError, match="Preserve detour owner responses"):
                revision.downgrade()
            db.execute(text("DELETE FROM booking WHERE id = 1"))
            assert db.execute(text("SELECT booking_id, incident_id FROM detourownerresponse")).one() == (None, 1)
            db.execute(text('DELETE FROM "user" WHERE id = 1'))
            assert db.execute(text("SELECT COUNT(*) FROM detourownerresponse")).scalar_one() == 0
            revision.downgrade()
            assert not inspect(db).has_table("detourownerresponse")
            assert db.execute(text("SELECT id FROM incident")).scalar_one() == 1
        transaction.rollback()
    if dialect == "sqlite":
        engine.dispose()
