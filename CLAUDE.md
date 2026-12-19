@AGENTS.md

# CLAUDE.md — только особенности Claude Code (проект Юлдаш)

> «`CLAUDE.md` §N» означает `AGENTS.md` §N. Здесь только особенности Claude Code, без повторения общих правил.

## Режимы по команде Александра
- Только по команде Александра `/grill-me` вместо автопилота — вопросы раундами, код после «поехали».
- Перед отчётом «сделано» — [проверка `/gotovo`](.claude/skills/gotovo/SKILL.md) с фактическим выводом.

## Автоматика в `.claude/settings.json`
- После каждой правки хук `.claude/hooks/yuldash-post-edit.mjs` подсказывает: мёртвые импорты в `backend/app/` (ruff `--select F`, как CI), `Color(0x…)` и одноязычный `Text("…")` в новых строках экранов. Подсказку хука чини сразу, не жди CI.
- Запрещено (deny): правки `mobile/**`; чтение `local.properties`, `google-services.json`, `keystore.properties`, `*.jks`, `*.keystore`, сгенерированного `BuildConfig.java` (в нём ключ карты) — в любой папке, в т.ч. в основном чекауте из worktree. Хук `.claude/hooks/yuldash-secrets-guard.mjs` — сетка от случайного чтения: не даёт Bash/PowerShell прочитать, скопировать, упаковать, удалить или перезаписать эти файлы — по имени, маске, через конвейер или рекурсивный поиск по папкам с ключами и по папке сборки. Это не стена: по тексту команды всего не предусмотреть, граница — запрет Read и классификатор. Искать по коду — инструментом Grep или `rg` (без `-g` по `*.properties` / `*.json`). Отказ — не обходи. Таблица случаев — `.claude/hooks/yuldash-secrets-guard.test.mjs`.

## Модели: кому какую работу (Claude 5.5)
В Юлдаше Opus ведёт сложные задачи и проверяет приватность, Sonnet реализует согласованный план и делает QA-прогоны, Haiku проверяет однотипные фрагменты. Общий порядок выбора моделей и брифов — в `~/.claude/CLAUDE.md`. Fable — только по команде Александра. Независимая приёмка — по [шагу 4 `/gotovo`](.claude/skills/gotovo/SKILL.md).

## Скиллы и субагенты проекта
- UI → `yuldash-ui` и `docs/design.md`. Глобальные стили — только `web/` и `webapp/`. В Compose переноси принципы, не веб-код; §3–4 и `Canon*` важнее. Дополнительные [навыки](.claude/skills/README.md) — по задаче, не весь каталог.
- [Специалисты](.claude/agents/README.md): `yuldash-qa-verify` — прогоны, `yuldash-security-privacy` — приватность, доступ и платежи, `yuldash-bashkir-linguist` — черновики BA.
- Параллельно → `orchestration` (§12), нативные `Agent` с `isolation: "worktree"` и `Workflow`, не два окна вручную.
