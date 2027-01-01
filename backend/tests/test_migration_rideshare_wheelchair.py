"""A migration keeps legacy wheelchair requests and never erases recorded types."""

from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.db import engine as test_engine
from test_migrations_match_the_models import _config


@pytest.mark.parametrize("dialect", ("sqlite", "postgresql"))
def test_wheelchair_migration_preserves_legacy_requests(dialect):
    if dialect == "postgresql" and test_engine.dialect.name != dialect:
        pytest.skip("requires an isolated PostgreSQL database")
    revision = ScriptDirectory.from_config(_config()).get_revision("ew_rideshare_wheelchair").module
    engine = create_engine("sqlite://") if dialect == "sqlite" else test_engine
    try:
        with engine.connect() as db, db.begin() as transaction:
            if dialect == "postgresql":
                schema = f"qa_wheelchair_{uuid4().hex}"
                db.execute(text(f"CREATE SCHEMA {schema}"))
                db.execute(text(f"SET LOCAL search_path TO {schema}"))
            db.execute(text("CREATE TABLE riderequest (id INTEGER PRIMARY KEY, wheelchair BOOLEAN NOT NULL)"))
            db.execute(text("INSERT INTO riderequest VALUES (1, true), (2, false)"))

            with Operations.context(MigrationContext.configure(db)):
                revision.upgrade()
                revision.upgrade()
                assert db.execute(text(
                    "SELECT wheelchair, wheelchair_type FROM riderequest ORDER BY id",
                )).all() == [(True, None), (False, None)]
                db.execute(text("UPDATE riderequest SET wheelchair_type='folded' WHERE id=1"))
                with pytest.raises(RuntimeError, match="Refusing to discard"):
                    revision.downgrade()
                assert db.execute(text("SELECT wheelchair_type FROM riderequest WHERE id=1")).scalar_one() == "folded"
                db.execute(text("UPDATE riderequest SET wheelchair_type=NULL"))
                revision.downgrade()
                assert [column["name"] for column in inspect(db).get_columns("riderequest")] == ["id", "wheelchair"]
                assert db.execute(text("SELECT wheelchair FROM riderequest ORDER BY id")).scalars().all() == [True, False]
            transaction.rollback()
    finally:
        if dialect == "sqlite":
            engine.dispose()
