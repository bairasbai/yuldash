#!/usr/bin/env bash
# Деплой лендинга Юлдаш на прод (yulbash.ru) — профессионально, без белого экрана.
#
# Почему так:
#  • HTML на проде кэшируется коротко (max-age=300, stale-while-revalidate) —
#    iPhone/Safari берёт страницу из кэша мгновенно и НЕ виснет на перепроверке
#    по LTE («второй раз не грузит»).
#  • Раз HTML кэшируется, старая версия HTML может ещё несколько минут ссылаться
#    на чанки предыдущей сборки. Поэтому при деплое мы НЕ стираем _next/static,
#    а НАКАПЛИВАЕМ: новые чанки + старые сосуществуют. Кэшированный HTML всегда
#    находит свои чанки → нет 404 → нет белого экрана.
#  • Старые чанки (не тронутые >2 дней) чистим — не растём бесконечно.
#  • ТСПУ роняет SSH → все шаги в retry-циклах.
#
# Запуск: параметры из docs/server.md, затем bash web/deploy.sh.

set -euo pipefail

HOST="${YULDASH_WEB_DEPLOY_SSH_TARGET:?Укажи пользователя и SSH-хост в YULDASH_WEB_DEPLOY_SSH_TARGET}"
KEY="${YULDASH_WEB_DEPLOY_SSH_KEY:?Укажи путь к SSH-ключу в YULDASH_WEB_DEPLOY_SSH_KEY}"
LIVE="${YULDASH_WEB_DEPLOY_DIR:?Укажи каталог выкладки в YULDASH_WEB_DEPLOY_DIR}"
HEALTH_URL="${YULDASH_WEB_HEALTH_URL:?Укажи HTTPS-адрес проверки в YULDASH_WEB_HEALTH_URL}"

invalid_config() {
  printf '%s\n' "$1" >&2
  exit 2
}

hostname_part='[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?'
hostname_pattern="$hostname_part(\.$hostname_part)*"
[[ $HOST =~ ^[A-Za-z_][A-Za-z0-9_.-]*@$hostname_pattern$ ]] ||
  invalid_config 'YULDASH_WEB_DEPLOY_SSH_TARGET должен иметь вид пользователь@хост.'
case "$KEY" in
  /*|[A-Za-z]:/*|[A-Za-z]:\\*) ;;
  *) invalid_config 'YULDASH_WEB_DEPLOY_SSH_KEY должен быть абсолютным путём.' ;;
esac
[[ -f "$KEY" && -r "$KEY" ]] ||
  invalid_config 'Файл YULDASH_WEB_DEPLOY_SSH_KEY недоступен для чтения.'
[[ $LIVE =~ ^(/[A-Za-z0-9_.-]+)+$ && $LIVE/ != */../* && $LIVE/ != */./* ]] ||
  invalid_config 'YULDASH_WEB_DEPLOY_DIR должен быть абсолютным каталогом без пробелов и переходов.'
[[ $HEALTH_URL =~ ^https://$hostname_pattern(:[0-9]{1,5})?(/[A-Za-z0-9._~/%-]*)?$ ]] ||
  invalid_config 'YULDASH_WEB_HEALTH_URL должен быть HTTPS-адресом без учётных данных, запроса и фрагмента.'
health_authority=${HEALTH_URL#https://}
health_authority=${health_authority%%/*}
if [[ $health_authority == *:* ]]; then
  port=${health_authority##*:}
  (( 10#$port >= 1 && 10#$port <= 65535 )) ||
    invalid_config 'Порт YULDASH_WEB_HEALTH_URL должен быть от 1 до 65535.'
fi

# Сохраняем доверие к ключу хоста после первого подключения.
SSH=(ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20 -i "$KEY")
SCP=(scp -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20 -i "$KEY")
TARBALL="/tmp/yuldash-out.tar.gz"

# перейти в web/ (скрипт может быть вызван из корня)
cd "$(dirname "$0")"

retry() { # retry <описание> <команда...>
  local desc="$1"; shift
  for i in 1 2 3 4 5; do
    echo ">>> $desc (попытка $i)"
    if "$@"; then return 0; fi
    echo "    неудача, пауза 5с..."; sleep 5
  done
  echo "!!! $desc — не удалось после 5 попыток"; return 1
}

echo "== 1/4 сборка =="
npm run build

echo "== 2/4 упаковка =="
tar czf "$TARBALL" -C out .

echo "== 3/4 загрузка =="
retry "scp tarball" "${SCP[@]}" "$TARBALL" "$HOST:$TARBALL"

echo "== 4/4 деплой (overlay + prune) =="
remote_deploy() {
  "${SSH[@]}" "$HOST" "bash -s" <<REMOTE
set -e
require_site_directory() {
  if [ ! -d "\$1" ] || [ -L "\$1" ]; then
    printf '%s\n' "Ожидался обычный каталог лендинга: \$1" >&2
    exit 1
  fi
}
require_site_directory "${LIVE}"
WORK=\$(mktemp -d -- "${LIVE}.deploy.XXXXXXXX")
NEW="\$WORK/new"
OLD="\$WORK/previous"
activated=no

cleanup() {
  if [ "\$activated" = no ] && { [ -e "\$OLD" ] || [ -L "\$OLD" ]; }; then
    if [ -e "${LIVE}" ] || [ -L "${LIVE}" ] || ! mv -T -- "\$OLD" "${LIVE}"; then
      printf '%s\n' "Не удалось восстановить сайт. Предыдущая версия сохранена: \$OLD" >&2
      return
    fi
  fi
  rm -rf -- "\$WORK"
}
trap cleanup EXIT

mkdir -- "\$NEW"
tar xzf "${TARBALL}" -C "\$NEW"
# Накопить чанки прошлой сборки, не перетирая новые.
if [ -d "${LIVE}/_next/static" ]; then
  mkdir -p "\$NEW/_next/static"
  cp -rn "${LIVE}/_next/static/." "\$NEW/_next/static/" || true
fi
mv -T -- "${LIVE}" "\$OLD"
require_site_directory "\$OLD"
mv -T -- "\$NEW" "${LIVE}"
activated=yes
# Прочистить чанки старше двух дней.
find "${LIVE}/_next/static" -type f -mtime +2 -delete 2>/dev/null || true
echo "DEPLOY_DONE, чанков: \$(ls "${LIVE}/_next/static/chunks/" | wc -l)"
REMOTE
}

retry "remote deploy" remote_deploy

echo "== проверка =="
retry "healthcheck" curl -sf -o /dev/null -w 'landing: %{http_code}\n' -- "$HEALTH_URL"
echo "Готово."
