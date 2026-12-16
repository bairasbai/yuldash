from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.db import engine as test_engine
from test_migrations_match_the_models import _config


@pytest.mark.parametrize("dialect", ("sqlite", "postgresql"))
def test_followup_migration_keeps_cases_and_requires_preserving_assignments(dialect):
    if dialect == "postgresql" and test_engine.dialect.name != dialect:
        pytest.skip("requires an isolated PostgreSQL database")
    revision = ScriptDirectory.from_config(_config()).get_revision("ee_detour_review_followup").module
    engine = create_engine("sqlite://") if dialect == "sqlite" else test_engine
    with engine.connect() as db, db.begin() as transaction:
        if dialect == "sqlite":
            db.execute(text("PRAGMA foreign_keys=ON"))
        else:
            schema = f"qa_detour_duty_{uuid4().hex}"
            db.execute(text(f"CREATE SCHEMA {schema}"))
            db.execute(text(f"SET LOCAL search_path TO {schema}"))
        db.execute(text('CREATE TABLE "user" (id INTEGER PRIMARY KEY)'))
        db.execute(text("CREATE TABLE incident (id INTEGER PRIMARY KEY)"))
        db.execute(text('INSERT INTO "user" (id) VALUES (1), (2)'))
        db.execute(text("INSERT INTO incident (id) VALUES (1), (2)"))

        with Operations.context(MigrationContext.configure(db)):
            revision.upgrade()
            revision.upgrade()
            assert db.execute(text("SELECT id FROM incident ORDER BY id")).scalars().all() == [1, 2]
            assert {index["column_names"][0] for index in inspect(db).get_indexes("detourreviewfollowup")} == {
                "responsible_id", "handoff_to_id", "next_review_at",
            }
            db.execute(text(
                "INSERT INTO detourreviewfollowup (incident_id, responsible_id, handoff_to_id, delay_reason) "
                "VALUES (1, 1, 2, 'Сверка')",
            ))
            with pytest.raises(RuntimeError, match="Preserve detour review assignments"):
                revision.downgrade()
            db.execute(text('DELETE FROM "user" WHERE id = 2'))
            assert db.execute(text("SELECT responsible_id, handoff_to_id, delay_reason FROM detourreviewfollowup")).one() == (
                1, None, "Сверка",
            )
            db.execute(text("DELETE FROM incident WHERE id = 1"))
            assert db.execute(text("SELECT COUNT(*) FROM detourreviewfollowup")).scalar_one() == 0
            revision.downgrade()
            assert not inspect(db).has_table("detourreviewfollowup")
            assert db.execute(text("SELECT id FROM incident")).scalar_one() == 2
        transaction.rollback()
    if dialect == "sqlite":
        engine.dispose()
