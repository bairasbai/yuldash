from sqlalchemy import event, inspect, text
from sqlalchemy.exc import ProgrammingError
from sqlmodel import SQLModel, Session, create_engine

from .config import settings
from .logs import log

# Для SQLite нужен check_same_thread=False (FastAPI ходит из разных потоков).
_is_sqlite = settings.database_url.startswith("sqlite")
connect_args = {"check_same_thread": False} if _is_sqlite else {}

# Тюнинг пула под нагрузку (только Postgres). Критично: не плодить соединения сверх
# Postgres max_connections (дефолт 100). Формула — (pool_size+max_overflow)×воркеров ≤ лимит−резерв.
# Прод: 5 воркеров × (8+7)=15 = 75 < 100. Раньше было 25/воркер → 5×25=125 > 100 = отказ
# соединений на пике. Числа берём из config (env-настраиваемо), см. settings.db_pool_size.
# pool_pre_ping — отбрасывает соединения, оборвавшиеся после рестарта/таймаута БД
# (иначе первый запрос после простоя падает). pool_recycle — пересоздаёт раз в 30 мин.
_pool_kwargs = {} if _is_sqlite else {
    "pool_size": settings.db_pool_size,
    "max_overflow": settings.db_max_overflow,
    "pool_pre_ping": True,
    "pool_recycle": 1800,
    # Ждать свободное соединение дольше, чем ждёт телефон (15с), бессмысленно: человек уже
    # увидел ошибку, а соединение всё ещё занято под него. См. db_pool_timeout_sec в config.
    "pool_timeout": settings.db_pool_timeout_sec,
}
# hide_parameters: в тексте ошибки SQLAlchemy («[parameters: …]») не будет значений запроса —
# координат, телефонов, текста сообщений (лог читают шире, чем базу, §8). Это НЕ полная стена:
# psycopg2 подставляет значения на клиенте, и Postgres сам повторяет их в «LINE 1: …» / «DETAIL:
# Key (…)=(…)». Поэтому ошибку базы в лог пишем только видом — `type(e).__name__`, не `{e}`.
engine = create_engine(settings.database_url, echo=False, connect_args=connect_args,
                       hide_parameters=True, **_pool_kwargs)


if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(connection, _record):
        # SET NULL and CASCADE must work when the app runs without pytest.
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
        finally:
            cursor.close()


# Тип колонки SQLModel/SQLAlchemy → DDL-тип SQLite (для ALTER TABLE ADD COLUMN).
def _sqlite_coltype(col) -> str:
    t = col.type.__class__.__name__.lower()
    if "int" in t or "bool" in t:
        return "INTEGER"
    if "float" in t or "numeric" in t or "real" in t:
        return "REAL"
    if "datetime" in t or "date" in t or "time" in t:
        return "DATETIME"
    return "TEXT"


def _sqlite_default(col) -> str:
    """SQL-литерал значения по умолчанию для добавляемой колонки (NULL, если нет)."""
    default = getattr(col, "default", None)
    if default is None or getattr(default, "arg", None) is None or callable(getattr(default, "arg", None)):
        return "NULL"
    val = default.arg
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (int, float)):
        return str(val)
    # Enum со значением-строкой
    enum_value = getattr(val, "value", None)
    if enum_value is not None:
        val = enum_value
    return "'" + str(val).replace("'", "''") + "'"


def _migrate_sqlite_add_columns() -> None:
    """Добавляет недостающие колонки в существующие SQLite-таблицы.
    SQLModel.create_all не меняет уже созданные таблицы — это лёгкая dev-миграция,
    чтобы старая локальная БД догоняла модели. В проде используйте полноценные миграции.
    """
    if not settings.database_url.startswith("sqlite"):
        return
    is_dev = settings.env.strip().lower() in ("dev", "development")
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            have = {c["name"] for c in inspector.get_columns(table.name)}
            repair_user_epoch = is_dev and table.name == "user"
            for col in table.columns:
                if col.name in have:
                    continue
                # У auth_epoch дефолт задан в server_default, а не в Column.default.
                default = "0" if repair_user_epoch and col.name == "auth_epoch" else _sqlite_default(col)
                ddl = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {_sqlite_coltype(col)} DEFAULT {default}'
                if table.name == "supportticket" and col.name == "replacement_booking_id":
                    ddl += " REFERENCES booking (id) ON DELETE SET NULL"
                conn.execute(text(ddl))
            if table.name == "supportticket":
                # Match the Alembic migration on existing local SQLite databases.
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_supportticket_replacement_booking_id "
                    "ON supportticket (replacement_booking_id)"
                ))
            if repair_user_epoch and "auth_epoch" in have:
                # Старая dev-миграция оставляла NULL. Ненулевые эпохи отзыва сохраняем.
                conn.execute(text('UPDATE "user" SET auth_epoch = 0 WHERE auth_epoch IS NULL'))


def init_db() -> None:
    # импорт моделей регистрирует таблицы в metadata
    from . import models, parcel_reassignment  # noqa: F401
    try:
        SQLModel.metadata.create_all(engine)
    except ProgrammingError as exc:
        if engine.dialect.name != "postgresql" or getattr(exc.orig, "pgcode", None) != "42P07":
            raise
        # Конкурирующий воркер мог создать ту же таблицу. Первая транзакция
        # откатилась целиком, поэтому нужно повторно проверить всю схему.
        log.warning("[INIT_DB] PostgreSQL duplicate table (42P07), retrying schema creation")
        SQLModel.metadata.create_all(engine)
    _migrate_sqlite_add_columns()
    if not settings.is_prod:
        from .owner_switches import seed_login_settings

        with Session(engine) as session:
            seed_login_settings(session)
            session.commit()


def get_session():
    with Session(engine) as session:
        yield session
