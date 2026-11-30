# Доказательства аудита от 30 ноября 2026

Исходная ревизия main: `a0899641571f3b8ddf70e28ec89fc54ffeeba4e1`. Продуктовые исправления: `f56fff0e8211670420dc3af57a88a9664de8fb2f` и `b38029e7d9c7fbd489832da49813606c0b7a5268`. Локальный коммит `6f36312321728fe95c984efc29fb6c0bbe2096fe` имел то же дерево, что `b38029e7`; SHA различаются из-за записи через GitHub API. Последующие изменения зависимостей определяются lockfile и контрольными суммами в JSON.

Официальное состояние аудита ведётся в [реестре](../../docs/audit-blocks.md); эта папка содержит исходные наблюдения, а не отдельный список задач. Часть общих прогонов выполнялась после этого среза и видна в проверках PR. Ни один файл не доказывает приёмку всего приложения.

## Как воспроизвести

Backend запускается с установленным `backend/requirements-dev.txt`, синтетической базой, `ENV=dev`, `SEED_DEMO=false`, `PAYMENTS_PROVIDER=mock`, `SMS_PROVIDER=mock` и отключённой внешней сетью. В PostgreSQL-режиме нужна отдельная тестовая БД.

```sh
cd backend
ruff check app/ --select F
python -m pytest tests/test_delivery_assignment_reset.py tests/test_parcel_duplicate.py tests/test_instant_distance_starts_onboard.py -q
python -m pytest tests/ -q --maxfail=25 --cov=app --cov-report=term-missing --cov-fail-under=85
```

Из корня репозитория:

```sh
python -m pytest --noconftest backend/tests/test_restore_verify_encrypted_backup.py backend/tests/test_server_secrets_do_not_travel_naked.py -q
python -m unittest discover -s tools/tests -v
python -m unittest discover -s .github/tests -v
npm ci --prefix webapp
npm run check --prefix webapp
VITE_API_BASE=http://127.0.0.1:18765 npm run build --prefix webapp
npm ci --prefix web
npm run lint --prefix web
npm run check --prefix web
NEXT_TELEMETRY_DISABLED=1 npm run build --prefix web
```

## Как читать файлы

- `backend-*-restored.*`: те же 29 регрессий до и после восстановленных продуктовых правок; реальные локальные FastAPI/SQLite/WS, синтетические участники.
- `restore-*`: настоящий OpenSSL/gzip и синтетические SQL-инструменты. Это проверка передачи пароля/потока/обработки отказа, а не полное восстановление production-базы.
- `mutation-red.log` и `audit-tools-green.log`: регрессия повторного bytecode; один тест отдельной PostgreSQL пропущен без AUDIT_PG_BASE.
- `gemini-reviewer-tests.log`: 32 автономных теста с mocks. Строка Published в журнале принадлежит mock-тесту; реального вызова Gemini или публикации комментария не было.
- `migration-*`: одна голова и три стадии Alembic на чистой синтетической PostgreSQL 16.16.
- `pwa-payment-*`: 56 компонентных проверок с shallow harness и подменёнными ответами; не браузерный E2E.
- `before-dependency-update-*`: общий check/build до изменения lockfile; не доказательство совместимости нового Vite.
- `web-final-*`: чистые проверки нового Next; `web-final-checks.json` хранит коды выхода и SHA256 package/lock.
- `*-npm-audit.json`: исходные audit; `*-audit-after.log`: новые результаты registry. Их числа отражают затронутые пакеты и базу advisories на дату запроса, не количество доказанных атак.
- `secrets-scan-summary.json`: только типы/пути/номера строк потенциальных совпадений. Защищённые настройки исключены; значения не проверялись сетевыми сервисами, фактическая утечка не установлена.
- `traceability-baseline.json`: формальный запуск на исходной базе, 84 замечания полноты доказательств; это не 84 продуктовых бага.

Башкирские тексты переданы на проверку носителем через `docs/tasks.md`. Утраченные журналы предыдущей рабочей папки не восстановлены выдуманными данными и не используются.
