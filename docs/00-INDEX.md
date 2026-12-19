# 🧠 Второй мозг Юлдаш — карта знаний

> Актуальные статусы проверок ведутся в [audit-blocks.md](audit-blocks.md), планы и переводы — в [tasks.md](tasks.md). Применимость доказательства определяется версией и условиями прогона.

## Начать работу

**[Мастер-план Юлдаша V5.5](plans/Yuldash_Master_Plan_V5_5.md)** — правила поездок и доставки, организация первого маршрута, проверка спроса и затрат. В план входят [единое приложение V5.4](plans/Yuldash_Master_Plan_V5_4.md) и [условия V5.3](plans/Yuldash_Master_Plan_V5_3.md). Статусы проверок остаются в [едином реестре](audit-blocks.md).

1. Прочитай [правила проекта](../AGENTS.md) и относящийся к задаче раздел [надёжности](agent-reliability.md).
2. Сверь ветку, коммит, незакоммиченные файлы и [владельцев общих ресурсов](locks.md).
3. Ищи нужный экран/файл/ID в [карте кода](architecture.md); большие документы и код открывай только в найденном месте.
4. Для Попутки начни с мастер-плана, [состава сквозной приёмки](audit-traceability/rideshare-scope.md) и [реестра](audit-blocks.md). [Планы RS-01…16](plans/rideshare/00-index.md) — подробности реализации отдельных пакетов.

## Как пользоваться (агенту)

- Новый экран и его связи → [architecture.md](architecture.md).
- Решение и причина → [decisions.md](decisions.md).
- Ошибка и вывод → [lessons.md](lessons.md).
- План/прогресс и перевод на подтверждение → [tasks.md](tasks.md).
- Статус и доказательства проверки → [audit-blocks.md](audit-blocks.md) по [правилам аудита](audit-rules.md).
- Для обслуживания и передачи работы → [agent-workflow.md](agent-workflow.md). Не переносить старый результат автоматически на новую версию.

## Текущая работа и выпуск

Выбери задачу из [плана работы](tasks.md) и сверь в [реестре](audit-blocks.md), чего не хватает для выпуска выбранного режима. Работа на физических телефонах и доставка от внешних провайдеров подтверждаются отдельными прогонами.

## Файлы мозга

| Задача | Источник |
| --- | --- |
| Где устроены экраны, навигация и данные | [architecture.md](architecture.md), [system-design.md](system-design.md) — общая схема; реализацию сверять с кодом |
| Стиль, шкалы, карта и анимации | [design.md](design.md), [map-design.md](map-design.md), [android-references.md](android-references.md) |
| Русский/башкирский и согласованные термины | [glossary-ba.md](glossary-ba.md), [glossary.md](glossary.md); новые переводы — в [tasks.md](tasks.md) |
| Серверный код и контракты | [backend.md](backend.md), [README сервера](../backend/README.md), [route-tracking-contract.md](route-tracking-contract.md) |
| Как и чем проверять | [qa.md](qa.md), [testing.md](testing.md), [testing-prompt.md](testing-prompt.md), [гейт готовности](../.claude/skills/gotovo/SKILL.md) |
| Что считается полной приёмкой | [audit-rules.md](audit-rules.md), [составы и цепочки доказательств](audit-traceability/README.md) |
| Два настоящих телефона | [e2e-2phones-checklist.md](e2e-2phones-checklist.md), [wave1-phone-check.md](wave1-phone-check.md) |
| Окружения, сервер и миграции | [server.md](server.md), [staging.md](staging.md), [deploy-migrations.md](deploy-migrations.md), [release-runbook.md](release-runbook.md) — сначала границы применимости |
| Уведомления и способы входа | [fcm-setup.md](fcm-setup.md), [telegram-setup.md](telegram-setup.md) — настройка не доказывает живую доставку/вход |
| Доверие, безопасность и личные данные | [trust-safety.md](trust-safety.md), [trust-levels-backend.md](trust-levels-backend.md), [правила проекта](../AGENTS.md) |
| Денежный учёт и продуктовые планы | [payments-ledger-backend.md](payments-ledger-backend.md), [monetization.md](monetization.md); старые расчёты не являются текущим тарифом или разрешением на платежи |
| Реклама и партнёры | [ads-system.md](ads-system.md), [partner-sales.md](partner-sales.md) |

## Продолжение аудита, качества и безопасности

Начинай с текущего [реестра](audit-blocks.md), [карты кода](architecture.md) и правил проверки выше. Августовские handoff и старые слова «проверено и чисто» — история, которую можно использовать после проверки применимости. Они не предписывают заново выполнять уже завершённые шаги и не отменяют новые OPEN.

## Исторические материалы

- [Чек-лист беты от 20.07.2026](launch-readiness.md) — история первого аудита, не статус выпуска.
- [Прежнее полное оглавление и новости июня–октября](archive/index-history-through-2026-10.md): вся прежняя информация сохранена, включая ссылки на подробные аудиты и расчёты.
- [Июльский разбор старых веток](archive/branch-cleanup-2026-07.md).
- [Передача работы 08.08.2026](archive/handoff-2026-08-08.md).
- [Передача работы 24.09.2026](archive/HANDOFF-2026-09-24.md).
- [Аудиторский журнал](audit-journal.md), [подробный исторический отчёт](audit-main-full-report.md), [дизайн-аудит](audit-design-review.md). Даты/версии и ссылки на доказательства сохраняют свой исходный смысл.

## Проект в двух словах

Юлдаш — попутки между своими, русский и башкирский. Рабочие части: `android/` (Kotlin/Compose), `backend/` (FastAPI), `webapp/` (PWA), `web/` (лендинг). Старый Flutter `mobile/` не изменяется. Конкретную готовность, ограничения и следующий проверяемый шаг смотри в реестре, а не в старой новости.
