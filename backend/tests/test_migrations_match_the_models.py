"""Сторож выката: миграции накатываются с нуля, голова одна, лишнего в моделях нет.

Зачем. Тесты гоняются на базе, которую SQLModel создаёт прямо из моделей. Сервер живёт иначе:
там база меняется только миграциями. Всё, что ломает выкат, обычные тесты не видят —
это всплывает уже на проде, когда человек жмёт кнопку и получает пятисотку.

**Чего этот тест НЕ умеет — и почему.** Поймать «добавил поле в модель и забыл миграцию» он
не может: базовая миграция создаёт таблицы вызовом `create_all` прямо из моделей, поэтому
на чистой базе схема сходится всегда, какое поле ни добавь. На живом сервере, где базовая
миграция накатана год назад, такое поле не появится — и ручка упадёт. Проверить это
автоматически можно, только если базовую миграцию когда-нибудь зафиксируют явным SQL;
пока правило простое и человеческое: **добавил поле в модель — напиши миграцию**.

Что тест всё-таки стережёт, и это не мало:

* цепочка ревизий проходит с нуля без ошибок — битую миграцию видно здесь, а не на выкате;
* голова ровно одна. Две головы — это «alembic upgrade head» падает на сервере; в истории
  проекта такое уже случалось (отсюда merge-ревизии);
* в моделях нет полей, которых нет в базе после миграций, и наоборот.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlmodel import SQLModel, Session, create_engine

import app.models  # noqa: F401 — импорт регистрирует все таблицы в metadata

BACKEND = Path(__file__).resolve().parents[1]


def _config(db_url: str | None = None) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    if db_url:
        cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
def fresh_db_url() -> str:
    return f"sqlite:///{(Path(tempfile.mkdtemp()) / 'deploy_check.db').as_posix()}"


def _upgrade_and_diff(db_url: str):
    old = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    try:
        command.upgrade(_config(db_url), "head")
        with create_engine(db_url).connect() as conn:
            return compare_metadata(MigrationContext.configure(conn), SQLModel.metadata)
    finally:
        if old is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old


def test_миграции_накатываются_на_чистую_базу(fresh_db_url):
    """Главное про выкат: цепочка из девяноста с лишним ревизий проходит с нуля."""
    _upgrade_and_diff(fresh_db_url)   # битая миграция → исключение прямо здесь

    with create_engine(fresh_db_url).connect() as conn:
        tables = inspect(conn).get_table_names()
    assert len(tables) > 40, f"после миграций в базе всего {len(tables)} таблиц — что-то не накатилось"


def test_stop_revision_migration_preserves_an_existing_order(fresh_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    config = _config(fresh_db_url)
    command.upgrade(config, "ep_booking_baggage_fare")
    engine = create_engine(fresh_db_url)
    try:
        with Session(engine) as session:
            passenger = app.models.User(phone="+70000000042", name="Synthetic migration passenger")
            session.add(passenger)
            session.flush()
            order = app.models.InstantOrder(
                passenger_id=passenger.id, from_lat=54.7, from_lng=55.9,
                to_lat=54.8, to_lng=56.0, price_estimate=300, waiting_fee_kop=2100,
            )
            session.add(order)
            session.flush()
            order_id = order.id
            session.commit()
        with engine.begin() as conn:
            # Baseline migration reads today's models. Reproduce a table from before the new column.
            conn.execute(text("ALTER TABLE instantorder DROP COLUMN stop_revision"))
        command.upgrade(config, "head")
        with Session(engine) as session:
            updated = session.get(app.models.InstantOrder, order_id)
            assert (updated.stop_revision, updated.price_estimate, updated.waiting_fee_kop) == (0, 300, 2100)
    finally:
        engine.dispose()


def test_голова_миграций_одна(fresh_db_url):
    """Две головы — это «upgrade head» падает на сервере: alembic не знает, куда идти.
    В проекте так уже было, поэтому в истории есть merge-ревизии."""
    heads = ScriptDirectory.from_config(_config()).get_heads()

    assert len(heads) == 1, (
        f"у миграций {len(heads)} головы: {heads}. Сведи их merge-ревизией, иначе выкат упадёт "
        "на 'Multiple head revisions are present'."
    )


@pytest.mark.parametrize("previous_head", ["ee_detour_review_followup", "ei_detour_junction_transition"])
def test_detour_rules_and_review_upgrade_from_either_head(fresh_db_url, monkeypatch, previous_head):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    config = _config(fresh_db_url)
    command.upgrade(config, previous_head)

    engine = create_engine(fresh_db_url)
    try:
        with engine.begin() as conn:
            assert MigrationContext.configure(conn).get_current_heads() == (previous_head,)
            conn.execute(text("UPDATE detourschedulercursor SET after_ride_id = 123 WHERE stage = 'observe'"))

        command.upgrade(config, "ej_detour_rules_and_review")
        with engine.connect() as conn:
            inspection = inspect(conn)
            assert MigrationContext.configure(conn).get_current_heads() == ("ej_detour_rules_and_review",)
            assert inspection.has_table("detourreviewfollowup")
            assert inspection.has_table("detourcontributionobservation")
            assert "detour_junction_transition_json" in {c["name"] for c in inspection.get_columns("booking")}
            assert dict(conn.execute(text("SELECT stage, after_ride_id FROM detourschedulercursor")).all()) == {
                "seal": 0, "observe": 123, "price": 0,
            }
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "previous_head", ["ed_child_restraint_review", "es_roadway_pin_booking", "es_replacement_support"],
)
def test_v5205_execution_upgrade_from_each_parent(fresh_db_url, monkeypatch, previous_head):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    config = _config(fresh_db_url)
    command.upgrade(config, previous_head)

    engine = create_engine(fresh_db_url)
    try:
        with engine.connect() as conn:
            assert MigrationContext.configure(conn).get_current_heads() == (previous_head,)

        command.upgrade(config, "et_v5205_execution")
        with engine.connect() as conn:
            assert MigrationContext.configure(conn).get_current_heads() == ("et_v5205_execution",)
            inspection = inspect(conn)
            assert {"child_restraint_mode", "roadway_pin"} <= {field["name"] for field in inspection.get_columns("booking")}
            assert "replacement_booking_id" in {field["name"] for field in inspection.get_columns("supportticket")}
    finally:
        engine.dispose()


def test_в_моделях_нет_полей_которых_нет_в_базе(fresh_db_url):
    """Слабая, но не бесполезная проверка: см. оговорку в шапке файла."""
    diff = _upgrade_and_diff(fresh_db_url)

    missing = [f"{d[2]}.{d[3].name}" for d in diff if d[0] == "add_column"]
    assert not missing, f"этих колонок нет в базе после миграций: {missing}"

    extra = [f"{d[2]}.{d[3].name}" for d in diff if d[0] == "remove_column"]
    assert not extra, (
        f"эти колонки есть в базе, но пропали из моделей: {extra}. "
        "Либо верни поле, либо убери колонку миграцией — иначе следующий читатель не поймёт, "
        "заполняется оно ещё или уже нет."
    )
