"""Догонялка локальной базы: старая база подхватывает новые поля моделей.

Что это. На сервере схему меняют миграциями. Но на ноутбуке разработчика база живёт
месяцами и отстаёт: в коде у поездки появилось поле «багаж», а в локальной таблице его нет —
и приложение падает на любом запросе поездок. Эта догонялка добавляет недостающие колонки
сама, чтобы локальная разработка не требовала каждый раз сносить базу.

Проверяем именно то, что ломается молча: подбор типа колонки и значения по умолчанию.
Ошибка здесь выглядит как «у всех поездок багаж почему-то NULL» — не падение, а тихая
неправильность, которую замечают через неделю.
"""
from __future__ import annotations

import enum
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import Boolean, Column, DateTime, Float, Integer, MetaData, Numeric, String, Table, Text, inspect

from sqlalchemy.exc import ProgrammingError

from app import db


class _Kind(str, enum.Enum):
    regular = "regular"


@pytest.mark.parametrize(
    "column, expected, why",
    [
        (Column("a", Integer()), "INTEGER", "число мест"),
        (Column("b", Boolean()), "INTEGER", "галочка «можно с животными» — в SQLite это 0/1"),
        (Column("c", Float()), "REAL", "рейтинг водителя"),
        (Column("d", Numeric()), "REAL", "деньги"),
        (Column("e", DateTime()), "DATETIME", "время выезда"),
        (Column("f", String()), "TEXT", "город"),
        (Column("g", Text()), "TEXT", "комментарий"),
    ],
)
def test_тип_колонки_подбирается_под_sqlite(column, expected, why):
    assert db._sqlite_coltype(column) == expected, why


def test_без_значения_по_умолчанию_ставится_null():
    assert db._sqlite_default(Column("x", Integer())) == "NULL"


def test_вычисляемое_значение_по_умолчанию_не_попадает_в_ddl():
    # default=utcnow — функция; её нельзя записать литералом в ALTER TABLE.
    assert db._sqlite_default(Column("x", DateTime(), default=lambda: 1)) == "NULL"


def test_галочка_превращается_в_ноль_и_единицу():
    assert db._sqlite_default(Column("x", Boolean(), default=True)) == "1"
    assert db._sqlite_default(Column("x", Boolean(), default=False)) == "0"


def test_числа_пишутся_как_есть():
    assert db._sqlite_default(Column("x", Integer(), default=4)) == "4"
    assert db._sqlite_default(Column("x", Float(), default=1.5)) == "1.5"


def test_строка_экранируется():
    # Апостроф в значении по умолчанию иначе разорвал бы SQL-запрос пополам.
    assert db._sqlite_default(Column("x", String(), default="Ленина")) == "'Ленина'"
    assert db._sqlite_default(Column("x", String(), default="д'Артаньян")) == "'д''Артаньян'"


def test_перечисление_берёт_своё_значение():
    assert db._sqlite_default(Column("x", String(), default=_Kind.regular)) == "'regular'"


def test_догонялка_идемпотентна():
    # Второй прогон на уже догнанной базе не должен ничего делать и не должен падать.
    db._migrate_sqlite_add_columns()
    db._migrate_sqlite_add_columns()


def test_инициализация_базы_повторяема():
    # init_db зовётся при каждом старте процесса; на нескольких воркерах — одновременно.
    db.init_db()
    db.init_db()


@pytest.fixture
def schema_startup(monkeypatch):
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    calls = []
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "settings", SimpleNamespace(is_prod=True))
    monkeypatch.setattr(db, "_migrate_sqlite_add_columns", lambda: calls.append("migrate"))
    return engine, calls


def ddl_error(code):
    original = RuntimeError("synthetic driver diagnostic")
    original.pgcode = code
    return ProgrammingError("synthetic statement", None, original)


def test_startup_retries_duplicate_table_then_migrates(monkeypatch, schema_startup, caplog):
    engine, calls = schema_startup

    def create_all(target):
        assert target is engine
        calls.append("create")
        if len(calls) == 1:
            raise ddl_error("42P07")

    monkeypatch.setattr(db.SQLModel.metadata, "create_all", create_all)
    db.init_db()

    assert calls == ["create", "create", "migrate"]
    assert "42P07" in caplog.text
    assert "synthetic driver diagnostic" not in caplog.text


@pytest.mark.parametrize(("dialect", "code"), [
    ("postgresql", "42501"),
    ("postgresql", None),
    ("sqlite", "42P07"),
])
def test_startup_propagates_other_programming_errors(monkeypatch, schema_startup, dialect, code):
    engine, calls = schema_startup
    engine.dialect.name = dialect
    failure = ddl_error(code)

    def create_all(_engine):
        calls.append("create")
        raise failure

    monkeypatch.setattr(db.SQLModel.metadata, "create_all", create_all)
    with pytest.raises(ProgrammingError) as raised:
        db.init_db()

    assert raised.value is failure
    assert calls == ["create"]


def test_startup_propagates_duplicate_table_after_one_retry(monkeypatch, schema_startup):
    _engine, calls = schema_startup
    first = ddl_error("42P07")
    second = ddl_error("42P07")

    def create_all(_engine):
        calls.append("create")
        raise first if len(calls) == 1 else second

    monkeypatch.setattr(db.SQLModel.metadata, "create_all", create_all)
    with pytest.raises(ProgrammingError) as raised:
        db.init_db()

    assert raised.value is second
    assert calls == ["create", "create"]


@pytest.mark.skipif(db.engine.dialect.name != "postgresql", reason="requires transactional PostgreSQL DDL")
def test_postgres_startup_recreates_a_table_rolled_back_with_duplicate(monkeypatch):
    engine = db.engine
    metadata = MetaData()
    suffix = uuid4().hex
    missing = Table(f"startup_missing_{suffix}", metadata, Column("id", Integer, primary_key=True))
    existing = Table(f"startup_exists_{suffix}", metadata, Column("id", Integer, primary_key=True))
    attempts = []

    def create_all(target):
        assert target is engine
        attempts.append(target)
        if len(attempts) == 1:
            with engine.begin() as connection:
                missing.create(connection)
                existing.create(connection)
        else:
            assert not inspect(engine).has_table(missing.name)
            metadata.create_all(engine)

    existing.create(engine)
    try:
        monkeypatch.setattr(db, "settings", SimpleNamespace(database_url="postgresql://", is_prod=True))
        monkeypatch.setattr(db.SQLModel.metadata, "create_all", create_all)
        db.init_db()
        assert attempts == [engine, engine]
        assert inspect(engine).has_table(missing.name)
        assert inspect(engine).has_table(existing.name)
    finally:
        metadata.drop_all(engine)


def test_сессия_отдаётся_и_закрывается():
    gen = db.get_session()
    session = next(gen)
    assert session is not None
    with pytest.raises(StopIteration):
        next(gen)
