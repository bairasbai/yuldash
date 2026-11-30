#!/usr/bin/env bash
# =============================================================================
# Юлдаш · Репетиция восстановления (restore drill)
# -----------------------------------------------------------------------------
# ЗАЧЕМ: бэкап, который никто ни разу не восстанавливал, — это НЕ бэкап, а надежда.
# Этот скрипт регулярно (по cron) проверяет, что свежий дамп реально
# разворачивается и данные внутри целы. Он:
#   1) берёт самый свежий бэкап (или файл из аргумента $1);
#   2) поднимает его во ВРЕМЕННУЮ базу (боевую НЕ трогает);
#   3) проверяет целостность: сколько таблиц, сколько строк в ключевых
#      (user / ride / booking);
#   4) сверяет единственную голову Alembic с единственной ревизией в дампе;
#      если сверка невозможна, по умолчанию это предупреждение, не успех сверки;
#   5) печатает итог OK / FAIL и гарантированно сносит временную базу.
#
# Секретов в скрипте нет — доступ к БД через peer (sudo -u postgres) или
# стандартные libpq-переменные окружения. Ничего в git не пишется.
#
# Запуск:
#   backend/ops/restore-verify.sh                 # проверить самый свежий дамп
#   backend/ops/restore-verify.sh /путь/дамп.sql.gz   # проверить конкретный файл
#
#   RESTORE_VERIFY_STRICT_SCHEMA=1 backend/ops/restore-verify.sh /путь/дамп.sql.gz
#
# Код возврата: 0 = восстановление прошло; 1 = провал проверки. В строгом
# режиме несовпадение или невозможность сверки схемы тоже дают 1.
# =============================================================================

set -uo pipefail  # без -e: часть проверок мы обрабатываем сами и хотим дойти до итога

# --- 0) Необязательный env-файл (тот же, что у backup.sh) -------------------
BACKUP_ENV_FILE="${BACKUP_ENV_FILE:-/opt/yuldash/.backup.env}"
if [ -f "$BACKUP_ENV_FILE" ]; then
  # shellcheck disable=SC1090
  . "$BACKUP_ENV_FILE"
fi

# --- 1) Настройки (всё переопределяемо через env) ---------------------------
DB_NAME="${DB_NAME:-yuldash}"                      # имя боевой базы (для имени файлов и таблиц)
BACKUP_DIR="${BACKUP_DIR:-/opt/yuldash/backups}"   # где искать свежий дамп
APP_DIR="${APP_DIR:-/opt/yuldash}"                 # где лежат alembic.ini + alembic
PSQL_AS="${PSQL_AS:-sudo -u postgres}"             # префикс запуска psql/createdb/dropdb
MIN_TABLES="${MIN_TABLES:-15}"                     # минимум таблиц в живой базе (у нас ~26)
STRICT_SCHEMA="${RESTORE_VERIFY_STRICT_SCHEMA:-0}"
# Команда alembic: на проде — из venv, иначе — системная.
if [ -n "${ALEMBIC_CMD:-}" ]; then
  :
elif [ -x "$APP_DIR/.venv/bin/alembic" ]; then
  ALEMBIC_CMD="$APP_DIR/.venv/bin/alembic"
else
  ALEMBIC_CMD="alembic"
fi

# Хелперы запуска psql: -tA = «голое» значение без рамок/заголовков.
psql_tmp()  { $PSQL_AS psql -tA -d "$TMPDB" -c "$1"; }
psql_adm()  { $PSQL_AS psql -tA -d postgres -c "$1"; }

fail() { echo "[verify] FAIL: $*" >&2; exit 1; }

case "$STRICT_SCHEMA" in
  0|1) ;;
  *) fail "RESTORE_VERIFY_STRICT_SCHEMA допускает только 0 или 1" ;;
esac

schema_unverified() {
  if [ "$STRICT_SCHEMA" = "1" ]; then
    fail "сверка схемы не пройдена: $*"
  fi
  echo "[verify] WARN: схема не подтверждена: $*" >&2
}

# --- 2) Выбираем дамп для проверки ------------------------------------------
if [ "${1:-}" != "" ]; then
  BACKUP="$1"
else
  # Самый свежий по времени файл нашей базы.
  BACKUP="$(ls -1t "$BACKUP_DIR/${DB_NAME}-"*.sql.gz 2>/dev/null | head -n1 || true)"
fi
[ -n "$BACKUP" ] && [ -f "$BACKUP" ] || fail "не нашёл ни одного бэкапа в $BACKUP_DIR (маска ${DB_NAME}-*.sql.gz)"

# Обычный gzip проверяем до разворачивания. Зашифрованный файл ещё не gzip:
# его целостность проверит ниже цепочка openssl → gunzip → psql с pipefail.
if [ "${BACKUP##*.}" != "enc" ]; then
  gzip -t "$BACKUP" 2>/dev/null || fail "битый gzip-архив: $BACKUP"
fi
echo "[verify] проверяю бэкап: $BACKUP ($(du -h "$BACKUP" | cut -f1))"

# --- 3) Временная база, принадлежащая только этому запуску -------------------
# Имя не зависит от DB_NAME и укладывается в лимит идентификатора PostgreSQL.
TMPDB="verify_$(date +%s)_${$}_${RANDOM}_${RANDOM}"
created=0
interrupted=0

cleanup() {
  [ "$created" = 1 ] || return 0
  if ! $PSQL_AS psql -X -q -v ON_ERROR_STOP=1 -d postgres -c "DROP DATABASE IF EXISTS \"$TMPDB\";" >/dev/null; then
    echo "[verify] FAIL: не удалось удалить временную базу $TMPDB" >&2
    return 1
  fi
  created=0
}

cleanup_on_exit() {
  local status=$?
  trap - EXIT
  trap '' INT TERM
  cleanup || { [ "$status" -ne 0 ] || status=1; }
  exit "$status"
}

# Во время CREATE сначала узнаём, принадлежит ли база этому запуску,
# затем обрабатываем отложенное прерывание.
trap cleanup_on_exit EXIT
trap 'interrupted=130' INT
trap 'interrupted=143' TERM
echo "[verify] создаю временную базу $TMPDB"
if psql_adm "CREATE DATABASE \"$TMPDB\";" >/dev/null; then
  created=1
else
  fail "создание временной базы $TMPDB не подтверждено; при обрыве подключения проверь её вручную"
fi
trap 'exit 130' INT
trap 'exit 143' TERM
[ "$interrupted" = 0 ] || exit "$interrupted"

# --- 4) Разворачиваем дамп во временную базу --------------------------------
# ON_ERROR_STOP=1 — падаем на первой же реальной ошибке SQL (битый дамп/несовместимость).
# Возможные безобидные NOTICE про роли/владельцев не считаются ошибками.
echo "[verify] восстанавливаю дамп во временную базу…"
# Дамп из облака зашифрован (волна 130): там персональные данные всего района, и в чужое
# хранилище он уходит только под шифром. Расшифровываем на лету тем же ключом, что и шифровали.
# Локальные дампы лежат как есть — они на нашем сервере, под правами yuldash.
if [ "${BACKUP##*.}" = "enc" ]; then
  if [ -z "${BACKUP_ENCRYPT_PASSPHRASE:-}" ]; then
    fail "дамп зашифрован, а BACKUP_ENCRYPT_PASSPHRASE не задан — расшифровать нечем.
       Ключ хранится ОТДЕЛЬНО от бэкапов (менеджер паролей), это и есть смысл шифрования."
  fi
  if ! BACKUP_ENCRYPT_PASSPHRASE="$BACKUP_ENCRYPT_PASSPHRASE" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:BACKUP_ENCRYPT_PASSPHRASE        -in "$BACKUP" | gunzip -c | $PSQL_AS psql -q -v ON_ERROR_STOP=1 -d "$TMPDB" >/dev/null; then
    fail "не удалось расшифровать или применить дамп — проверь ключ и целость файла"
  fi
elif ! gunzip -c "$BACKUP" | $PSQL_AS psql -q -v ON_ERROR_STOP=1 -d "$TMPDB" >/dev/null; then
  fail "psql не смог применить дамп (см. вывод выше) — бэкап негоден"
fi

# --- 5) Проверка целостности ------------------------------------------------
# 5.1 Сколько таблиц восстановилось.
TABLES="$(psql_tmp "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';" | tr -d '[:space:]')"
echo "[verify] таблиц в public: ${TABLES:-?}"
[ -n "$TABLES" ] && [ "$TABLES" -ge "$MIN_TABLES" ] 2>/dev/null \
  || fail "таблиц слишком мало (${TABLES:-0} < $MIN_TABLES) — дамп неполный"

# 5.2 Ключевые таблицы должны существовать и читаться. "user" — зарезервированное
#     слово, поэтому в кавычках. Пустая таблица (0 строк) — это ОК (новая база),
#     провал только если запрос падает (таблицы нет / данные битые).
CHECK_TABLES=("user" "ride" "booking")
for t in "${CHECK_TABLES[@]}"; do
  cnt="$(psql_tmp "SELECT count(*) FROM \"$t\";" 2>/dev/null | tr -d '[:space:]')"
  if [ -z "$cnt" ]; then
    fail "ключевая таблица \"$t\" отсутствует или не читается"
  fi
  echo "[verify]   $t: $cnt строк"
done

# --- 6) Сверка схемы с кодом (alembic) --------------------------------------
# Проверяем код завершения команды и все ревизии: ни `head -n1`, ни LIMIT 1.
verify_schema() {
  local heads db_stamps code_head db_rev
  local -a code_revs db_revs
  if [ ! -f "$APP_DIR/alembic.ini" ]; then
    schema_unverified "нет alembic.ini в $APP_DIR"
    return
  fi
  if ! heads="$(cd "$APP_DIR" && "$ALEMBIC_CMD" heads)"; then
    schema_unverified "не удалось выполнить 'alembic heads'"
    return
  fi
  mapfile -t code_revs < <(awk 'NF {print $1}' <<< "$heads")
  if [ "${#code_revs[@]}" -ne 1 ]; then
    schema_unverified "в коде ожидалась одна голова Alembic, получено: ${#code_revs[@]}"
    return
  fi
  code_head="${code_revs[0]}"
  if ! db_stamps="$(psql_tmp "SELECT version_num FROM public.alembic_version;" 2>/dev/null)"; then
    schema_unverified "не читается public.alembic_version"
    return
  fi
  mapfile -t db_revs < <(awk 'NF {print $1}' <<< "$db_stamps")
  if [ "${#db_revs[@]}" -ne 1 ]; then
    schema_unverified "в дампе ожидалась одна ревизия Alembic, получено: ${#db_revs[@]}"
    return
  fi
  db_rev="${db_revs[0]}"
  if [ "$db_rev" != "$code_head" ]; then
    schema_unverified "ревизия дампа ($db_rev) != голова кода ($code_head) — возможно, нужен upgrade"
    return
  fi
  echo "[verify] ревизия схемы совпадает с кодом ($db_rev)"
}

verify_schema

# --- 7) Итог ----------------------------------------------------------------
# Не печатаем OK до уборки. При ошибке не скрываем исходную причину.
trap '' INT TERM
cleanup || { trap - EXIT; exit 1; }
echo "[verify] OK: бэкап $BACKUP успешно восстановлен и прошёл проверку целостности."
exit 0
