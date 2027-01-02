// ================================================================
//  Проверки логики, которую нельзя увидеть глазами.
//
//  Запуск:  npm run check
//
//  Здесь не «тесты ради тестов»: каждый набор появился из настоящей поломки,
//  которая доходила до человека и которую не ловили ни сборка, ни типы.
//  Время сервера, очередь без сети, черновики форм, чистка при выходе,
//  возврат из банка, тексты ошибок, язык дат, повтор по видимости экрана.
//
//  Без новых зависимостей: модуль собирается тем же esbuild, что и сайт,
//  браузерные вещи (localStorage, document) подделываются в самом наборе.
// ================================================================
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { build } from "esbuild";
import { countChecks } from "./count-checks.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
// Только для run-count-test: прогнать ЭТОТ ЖЕ run.mjs по подставным наборам из чужой папки (набор с нулём проверок,
// падающий набор) — не трогая настоящие сборки в tests/.bundles. В обычном запуске переменной нет.
const SANDBOX = process.env.YULDASH_TESTS_SANDBOX || null;
const SUITE_DIR = SANDBOX ?? HERE;
const OUT = join(SUITE_DIR, ".bundles");

/** набор → что для него собрать (модуль сайта → имя файла сборки). */
const ALL_SUITES = [
  { test: "request-restraint-offer-test", src: null, out: null, bundle: false },
  { test: "request-minor-accompaniment-test", src: null, out: null, bundle: false },
  { test: "own-api-url-test", src: null, out: null, bundle: false },
  { test: "api-error-format-test", src: null, out: null, bundle: false },
  { test: "alert-dialog-dismissal-test", src: null, out: null, bundle: false },
  { test: "guest-booking-draft-test", src: null, out: null, bundle: false },
  { test: "ride-rating-count-test", src: null, out: null, bundle: false },
  { test: "multiseat-booking-test", src: null, out: null, bundle: false },
  { test: "session-record-test", src: null, out: null, bundle: false },
  { test: "scoped-logout-test", src: null, out: null, bundle: false },
  { test: "storage-boundary-test", src: null, out: null, bundle: false },
  { test: "theme-durability-test", src: null, out: null, bundle: false },
  { test: "trip-pass-durability-test", src: null, out: null, bundle: false },
  { test: "control-call-recovery-test", src: null, out: null, bundle: false },
  { test: "admin-control-call-review-test", src: null, out: null, bundle: false },
  { test: "admin-partner-review-test", src: null, out: null, bundle: false },
  { test: "update-banner-test", src: null, out: null, bundle: false },
  { test: "full-offline-trip-test", src: null, out: null, bundle: false },
  { test: "boarding-code-contrast-test", src: null, out: null, bundle: false },
  { test: "rideshare-local-regression-test", src: null, out: null, bundle: false },
  { test: "rideshare-acceptance-labels-test", src: null, out: null, bundle: false },
  { test: "receipt-owner-test", src: null, out: null, bundle: false },
  { test: "receipt-lost-item-test", src: null, out: null, bundle: false },
  { test: "login-flow-test", src: null, out: null, bundle: false },
  { test: "honest-promises-test", src: null, out: null, bundle: false },
  { test: "onboarding-flow-test", src: null, out: null, bundle: false },
  { test: "intro-motion-test", src: null, out: null, bundle: false },
  { test: "intro-behavior-test", src: null, out: null, bundle: false },
  { test: "splash-navigation-test", src: null, out: null, bundle: false },
  { test: "session-caches-test", src: null, out: null, bundle: false },
  { test: "taxi-rating-recovery-test", src: null, out: null, bundle: false },
  { test: "parcel-rating-recovery-test", src: null, out: null, bundle: false },
  { test: "courier-completion-test", src: null, out: null, bundle: false },
  { test: "taxi-bootstrap-test", src: null, out: null, bundle: false },
  { test: "taxi-boarding-dispute-test", src: null, out: null, bundle: false },
  { test: "taxi-early-exit-test", src: null, out: null, bundle: false },
  { test: "taxi-route-draft-test", src: null, out: null, bundle: false },
  { test: "taxi-attempt-test", src: null, out: null, bundle: false },
  { test: "taxi-guest-test", src: null, out: null, bundle: false },
  { test: "driver-taxi-history-test", src: null, out: null, bundle: false },
  { test: "taxi-debt-copy-test", src: null, out: null, bundle: false },
  { test: "taxi-current-estimate-test", src: null, out: null, bundle: false },
  { test: "taxi-active-search-copy-test", src: null, out: null, bundle: false },
  { test: "taxi-nearby-map-test", src: null, out: null, bundle: false },
  { test: "courier-goods-error-test", src: null, out: null, bundle: false },
  { test: "tab-personal-storage-test", src: null, out: null, bundle: false },
  { test: "outbox-session-boundary-test", src: null, out: null, bundle: false },
  { test: "outbox-cross-tab-test", src: null, out: null, bundle: false },
  { test: "outbox-id-test", src: null, out: null, bundle: false },
  { test: "outbox-idb-test", src: null, out: null, bundle: false },
  { test: "outbox-save-ui-test", src: null, out: null, bundle: false },
  { test: "chat-ws-ack-test", src: null, out: null, bundle: false },
  { test: "chat-intent-ui-test", src: null, out: null, bundle: false },
  { test: "chat-ws-outbox-test", src: null, out: null, bundle: false },
  { test: "outbox-delivery-key-test", src: null, out: null, bundle: false },
  { test: "outbox-legacy-collision-test", src: null, out: null, bundle: false },
  { test: "outbox-transient-error-test", src: null, out: null, bundle: false },
  { test: "refresh-outage-test", src: null, out: null, bundle: false },
  { test: "refresh-replay-test", src: null, out: null, bundle: false },
  { test: "auth-unavailable-gate-test", src: null, out: null, bundle: false },
  { test: "taxi-unavailable-gate-test", src: null, out: null, bundle: false },
  { test: "offline-banner-measure-test", src: null, out: null, bundle: false },
  { test: "install-prompt-storage-test", src: null, out: null, bundle: false },
  { test: "draft-owner-test", src: null, out: null, bundle: false },
  { test: "consent-mirror-owner-test", src: null, out: null, bundle: false },
  { test: "sos-account-boundary-test", src: null, out: null, bundle: false },
  { test: "sos-network-retry-test", src: null, out: null, bundle: false },
  { test: "roadside-network-retry-test", src: null, out: null, bundle: false },
  { test: "consents-account-boundary-test", src: null, out: null, bundle: false },
  { test: "auth-provider-cross-tab-test", src: null, out: null, bundle: false },
  { test: "cross-tab-session-test", src: null, out: null, bundle: false },
  { test: "web-push-session-test", src: null, out: null, bundle: false },
  { test: "push-toggle-test", src: null, out: null, bundle: false },
  { test: "auth-provider-session-test", src: null, out: null, bundle: false },
  { test: "session-boundary-test", src: null, out: null, bundle: false },
  { test: "trip-rating-submit-test", src: null, out: null, bundle: false },
  { test: "notification-destinations-test", src: null, out: null, bundle: false },
  { test: "taxi-cancel-consent-test", src: null, out: null, bundle: false },
  { test: "taxi-cancellation-test", src: null, out: null, bundle: false },
  { test: "taxi-history-search-status-test", src: null, out: null, bundle: false },
  { test: "taxi-wait-cancel-test", src: null, out: null, bundle: false },
  { test: "taxi-origin-picker-test", src: null, out: null, bundle: false },
  { test: "ride-booking-path-test", src: null, out: null, bundle: false },
  { test: "command-fingerprint-test", src: null, out: null, bundle: false },
  { test: "booking-command-retry-test", src: null, out: null, bundle: false },
  { test: "booking-composition-test", src: null, out: null, bundle: false },
  { test: "driver-booking-decision-test", src: null, out: null, bundle: false },
  { test: "driver-pay-settings-test", src: null, out: null, bundle: false },
  { test: "driver-bank-recipient-test", src: null, out: null, bundle: false },
  { test: "card-switch-test", src: null, out: null, bundle: false },
  { test: "owner-bank-test", src: null, out: null, bundle: false },
  { test: "driver-stage-retry-test", src: null, out: null, bundle: false },
  { test: "detour-fallback-offer-test", src: null, out: null, bundle: false },
  { test: "driver-detour-refusal-test", src: null, out: null, bundle: false },
  { test: "detour-owner-answer-test", src: null, out: null, bundle: false },
  { test: "shortfall-cover-consent-test", src: null, out: null, bundle: false },
  { test: "detour-departure-preparation-test", src: null, out: null, bundle: false },
  { test: "detour-duty-recovery-test", src: null, out: null, bundle: false },
  { test: "joint-detour-cap-api-test", src: null, out: null, bundle: false },
  { test: "joint-detour-cap-recovery-test", src: null, out: null, bundle: false },
  { test: "detour-fare-agreement-test", src: null, out: null, bundle: false },
  { test: "baggage-fare-agreement-test", src: null, out: null, bundle: false },
  { test: "passenger-trip-status-test", src: null, out: null, bundle: false },
  { test: "ride-publication-retry-test", src: null, out: null, bundle: false },
  { test: "ride-series-retry-test", src: null, out: null, bundle: false },
  { test: "ride-series-recovery-content-test", src: null, out: null, bundle: false },
  { test: "ride-series-review-test", src: null, out: null, bundle: false },
  { test: "ride-template-test", src: null, out: null, bundle: false },
  { test: "booking-pending-refresh-test", src: null, out: null, bundle: false },
  { test: "pickup-stop-test", src: null, out: null, bundle: false },
  // RS-02 А/Б: цена и места участка на сайте — та же таблица, что у сервера и Android.
  { test: "segment-price-test", src: null, out: null, bundle: false },
  { test: "meeting-point-test", src: null, out: null, bundle: false },
  { test: "route-segment-test", src: null, out: null, bundle: false },
  { test: "driver-response-recovery-test", src: null, out: null, bundle: false },
  { test: "requests-route-test", src: null, out: null, bundle: false },
  { test: "create-ride-stops-test", src: null, out: null, bundle: false },
  { test: "own-front-seat-test", src: null, out: null, bundle: false },
  { test: "own-bookings-provider-test", src: null, out: null, bundle: false },
  { test: "driver-noshow-onboard-test", src: null, out: null, bundle: false },
  // Посадку отмечает водитель (17.10.2026): «Сел» → «Пассажир в машине» и «Отменить · 4:59»,
  // у пассажира «Водитель отметит посадку» и «Сообщить о проблеме», «Я сел» нет.
  { test: "boarding-undo-consent-test", src: null, out: null, bundle: false },
  { test: "my-trip-declined-test", src: null, out: null, bundle: false },
  { test: "driver-marks-boarding-test", src: null, out: null, bundle: false },
  // «Не вышел» — через 15 минут после выезда (срок от сервера, `no_show_at`) и с вопросом «Точно?» (18.10.2026).
  { test: "driver-noshow-wait-test", src: null, out: null, bundle: false },
  { test: "commission-label-test", src: null, out: null, bundle: false },
  // На «долг уже оплачен» (already: true) админка не рисует обычное «подтверждено».
  { test: "debt-already-test", src: null, out: null, bundle: false },
  { test: "map-lifecycle-test", src: null, out: null, bundle: false },
  { test: "logout-without-worker-test", src: null, out: null, bundle: false },
  { test: "st-test", src: "src/utils/serverTime.ts", out: "st-bundle.mjs", bundle: true },
  { test: "outbox-test", src: null, out: null, bundle: false },
  { test: "draft-test", src: "src/utils/formDraft.ts", out: "draft-bundle.mjs", bundle: true },
  { test: "privacy-test", src: "src/utils/privacy.ts", out: "privacy-bundle.mjs", bundle: true },
  { test: "pay-test", src: "src/utils/pendingPayment.ts", out: "pay-bundle.mjs", bundle: true },
  { test: "client-test", src: "src/api/client.ts", out: "client-bundle.mjs", bundle: true },
  { test: "fmt-test", src: "src/utils/format.ts", out: "fmt-bundle.mjs", bundle: true },
  { test: "seat-options-test", src: "src/utils/seatOptions.ts", out: "seat-options-bundle.mjs", bundle: true },
  // Хук трогает react — оставляем импорт нетронутым, набор подменяет его сам.
  { test: "vis-test", src: "src/utils/useVisibleInterval.ts", out: "vis-bundle.mjs", bundle: false },
  // Словарь читает исходники напрямую — собирать нечего.
  { test: "glossary-test", src: null, out: null, bundle: false },
  // Правила оформления читаются из CSS напрямую.
  { test: "ui-test", src: null, out: null, bundle: false },
  // Вес того, что скачивает человек: смотрим файлы, не сборку.
  { test: "budget-test", src: null, out: null, bundle: false },
  // Сверка описаний ответа с моделями сервера (если сервер лежит рядом).
  { test: "contract-test", src: null, out: null, bundle: false },
  { test: "contract-root-regression-test", src: null, out: null, bundle: false },
  // Сторож трёх поломок, которые уже случались и легко возвращаются.
  { test: "guard-test", src: null, out: null, bundle: false },
  // Правила, защищающие человека: чистка при выходе, уход на оплату, отказы.
  { test: "privacy-guard-test", src: null, out: null, bundle: false },
  // Состояния экрана: пустое ведёт, у загрузки есть ошибка, у ошибки — повтор.
  { test: "states-test", src: null, out: null, bundle: false },
  // Движение: приложение, PWA и сайт на одной шкале — числа сверяются, сырых нет.
  { test: "motion-test", src: null, out: null, bundle: false },
  // Цена нового адреса принадлежит только последнему выбранному адресу.
  { test: "destination-preview-test", src: null, out: null, bundle: false },
  // Уже отправленный зимний вопрос восстанавливается после reload до подтверждения.
  { test: "winter-check-reload-test", src: null, out: null, bundle: false },
  // Отправитель открывает спор из своей карточки, когда назначен курьер.
  { test: "parcel-sender-dispute-test", src: null, out: null, bundle: false },
  // Лёгкий live-статус обновляет приватные details только по значимому событию/редко.
  { test: "active-trip-details-sync-test", src: null, out: null, bundle: false },
  { test: "payment-draft-sync-test", src: null, out: null, bundle: false },
  // Отмена пассажиром освобождает экран водителя и не затирает следующий заказ.
  { test: "driver-cancelled-order-test", src: null, out: null, bundle: false },
  // Медленный accept не сопровождается противоречивым decline от таймера.
  { test: "driver-offer-accept-race-test", src: null, out: null, bundle: false },
  { test: "taxi-admission-test", src: null, out: null, bundle: false },
  { test: "taxi-review-version-test", src: null, out: null, bundle: false },
  // Чат поездки — отдельная страница: непрочитанные, «лента внизу», клавиатура (логика)…
  { test: "trip-chat-test", src: null, out: null, bundle: false },
  // …и структура: строка ввода прибита к низу экрана, входы из поездки и списка чатов.
  { test: "trip-chat-page-test", src: null, out: null, bundle: false },
  { test: "chat-mutation-unknown-test", src: null, out: null, bundle: false },
  { test: "chat-history-live-test", src: null, out: null, bundle: false },
  { test: "chat-receipts-test", src: null, out: null, bundle: false },
  { test: "voice-network-boundary-test", src: null, out: null, bundle: false },
  // Экран Android без маршрута PWA теперь ломает проверку в том же коммите.
  { test: "parity-test", src: null, out: null, bundle: false },
  // Токены сайта читаются из CanonTokens.kt: цвет, радиус, отступ, кегль разошлись — набор красный.
  { test: "canon-sync-test", src: null, out: null, bundle: false },
  // Запуск волнами: неизвестное = выключено, запомненное стареет, закрытые входы не открыты в обход.
  { test: "features-test", src: "src/featureRules.ts", out: "features-bundle.mjs", bundle: true },
  { test: "features-benefits-test", src: null, out: null, bundle: false },
  { test: "features-parcel-rides-test", src: null, out: null, bundle: false },
  // Паритет с Android, P0 (16.10.2026): безопасность и честные обещания.
  // Экраны SOS, контактов, «Поделиться» и помощи не обещают SMS близким (зеркало SosNoSmsPromiseGuardTest).
  { test: "sos-no-sms-promise-test", src: null, out: null, bundle: false },
  // Лента поездок идёт с токеном: заблокированных прячет сервер, «только для своих» видят свои.
  { test: "feed-with-token-test", src: null, out: null, bundle: false },
  // «Сбросить фильтры» в ленте снимает условия и города, но не «Только проверенные»; семь условий
  // приложения; сохранённое прежней версией (город, цена, старые имена) не ломает загрузку.
  { test: "filter-reset-keeps-trusted-test", src: null, out: null, bundle: false },
  // SOS из поездки передаёт бронь дежурному; после отправки показан ответ сервера (hint).
  { test: "sos-booking-link-test", src: null, out: null, bundle: false },
  // «Поделиться с близким»: ссылка на экране, «Скопировать» / «Отправить», без «отправлена» и «получили».
  { test: "share-trip-link-test", src: null, out: null, bundle: false },
  // Водитель по ссылке на бронь уходит в кабинет / на экран поездки, а не на пассажирскую «Бронь».
  { test: "booking-link-driver-test", src: null, out: null, bundle: false },
  // Паритет с Android, шаг 2 (16.10.2026): лента «Ближайшие поездки» как в приложении (PR #147/#148).
  // Что уходит на сервер (условия, проверенные, города, день, радиус), «Показать ещё» по count, состояния
  // ленты и сброс, «Показать N поездок» с плюралом, подписи чипов, подстраховка на старый сервер.
  { test: "nearby-feed-test", src: null, out: null, bundle: false },
  { test: "route-watch-identity-test", src: "src/api/routeWatch.ts", out: "route-watch-identity.mjs", bundle: true },
  { test: "route-watch-transport-test", src: null, out: null, bundle: false },
  { test: "route-watch-recovery-test", src: null, out: null, bundle: false },
  { test: "return-trip-plan-test", src: null, out: null, bundle: false },
  // «Откуда»/«Куда»: разбор /rides/cities, перечитывание не чаще раза в 2 минуты, подпись «Откуда · X +N».
  { test: "nearby-cities-test", src: null, out: null, bundle: false },
  { test: "search-history-test", src: null, out: null, bundle: false },
  { test: "recent-places-error-test", src: null, out: null, bundle: false },
  // Ряд из четырёх чипов и шторки: роли для читалки, диалог с Esc, семь условий, стили только со шкалы, цель ≥ 48.
  { test: "nearby-filters-ui-test", src: null, out: null, bundle: false },
  // …и настоящая разметка этих компонентов (react-dom/server): строки-флажки, aria-checked, подписи чипов на двух языках.
  { test: "nearby-filters-render-test", src: null, out: null, bundle: false },
  // Хвосты ленты (приёмки PR147/148/151): сменил фильтр при обрыве сети — «нет сети» с «Повторить», а не
  // старый список; тихое обновление того же поиска список держит; найденная и снятая деревня уходит,
  // когда шторку закрыли; шторка уезжает вниз и гаснет (Esc, затемнение, крестик, «Готово»), без движения — сразу.
  { test: "nearby-feed-tails-test", src: null, out: null, bundle: false },
  // Шторка поездки уходит вниз, как шторки ленты (useSheetExit); без движения — сразу; бронь и
  // «Открыть поездку» закрывают её в тот же миг и ведут на экран поездки, не дожидаясь движения.
  { test: "sheet-exit-test", src: null, out: null, bundle: false },
  // …и остальные нижние шторки сайта — такси (причина отмены, «почему не сможешь», жалоба на цену), посылки
  // (код вручения), оплата (способ расчёта), заявки (отклик, отмена): уходят вниз и гаснут, без движения —
  // сразу, из уходящей шторки ничего не отправить; сторож: голого className="sheet-backdrop" в сайте нет.
  { test: "sheet-exit-rest-test", src: null, out: null, bundle: false },
  // Паритет с Android, шаги 3–4 (17.10.2026). Наборы исполняют настоящие экраны на общем стенде
  // shallow-harness.mjs (экран поездки — active-trip-fixture.mjs).
  // «Едут с тобой» → «Открыть поездку»; звёзды только у завершённых; отменённых в блоке нет.
  { test: "driver-passengers-open-trip-test", src: null, out: null, bundle: false },
  // «Отклонить» бронь — сначала «Отклонить бронь?», как в Android (приёмка 18.10, п.6).
  { test: "driver-decline-confirm-test", src: null, out: null, bundle: false },
  { test: "driver-detour-close-test", src: null, out: null, bundle: false },
  // …а пассажиру пометка на экране брони — «Отклонена», не «Отменена», как текст «Водитель отклонил бронь» (приёмка PR210).
  { test: "booking-declined-pill-test", src: null, out: null, bundle: false },
  // …и «Мои поездки»: /bookings/mine отдаёт `declined`, карточка пишет «Отклонена» (приёмка PR210).
  // «Оценить водителя» в квитанции попутки — для тех, кто пропустил экран завершения (приёмка 18.10, п.7).
  { test: "receipt-rate-later-test", src: null, out: null, bundle: false },
  // Водитель звонит пассажиру после подтверждения (решение 23.10.2026).
  { test: "driver-calls-passenger-test", src: null, out: null, bundle: false },
  // Подпись роли в профиле по делу: «Водитель и пассажир», «Проверен» (просьба Александра 23.10.2026).
  { test: "profile-role-test", src: null, out: null, bundle: false },
  // Оценка пассажира в два шага, как в Android: выбрал → «Отправить оценку»; «Изменить» / «Отмена».
  { test: "driver-rating-two-step-test", src: null, out: null, bundle: false },
  // Отмена: на «Брони» — только ждущая и своим окном; подтверждённая — на экране поездки с причиной {reason}; «в пути» — никак.
  { test: "booking-cancel-reason-test", src: null, out: null, bundle: false },
  { test: "family-order-no-phone-test", src: null, out: null, bundle: false },
  // Точка водителя с сайта в канал /ws/trip/{id}/location: только в пути, без журнала и аналитики, отказ не роняет экран.
  { test: "driver-location-share-test", src: null, out: null, bundle: false },
  // Д2: точка водителя на весь рейс — «Завершить» по одному пассажиру не гасит её, пока у рейса есть живые брони;
  // только после шага водителя на этом устройстве, не дольше 6 ч, без утечки не севшей пассажирке (общий набор с Android).
  { test: "driver-ride-share-test", src: null, out: null, bundle: false },
  // …и сторожа приёмки PR155: без шторма соединений (лестница 1-2-4…30 с), отказ в ключе — ждём
  // обновлённый (отказ обновления — конец), без ключа — ни одного соединения, «online» — сразу.
  { test: "driver-location-share-guard-test", src: null, out: null, bundle: false },
  { test: "driver-device-grant-test", src: null, out: null, bundle: false },
  // Пассажир: машина на карте не замирает — после обрыва связи и истёкшего ключа приём возобновляется
  // (лестница 1…30 с, «online» — сразу); конец поездки, чужая бронь, блокировка — конец.
  { test: "passenger-trip-location-test", src: null, out: null, bundle: false },
  // Такси выключено (/config/features) — такси-пунктов нет в профиле и обоих кабинетах.
  { test: "taxi-flag-hides-test", src: null, out: null, bundle: false },
  // «Позвать помощь?» и «Завершить поездку?» — окно перед необратимым, как в Android.
  { test: "confirm-before-action-test", src: null, out: null, bundle: false },
  // Одно действие — одно событие аналитики (было: publish_ride, revoke_share, courier_online дважды).
  { test: "analytics-no-double-test", src: null, out: null, bundle: false },
  // Отчёт «N проверок» понимает все способы печати успеха («✓», «PASS», только итог); нулевой набор — провал.
  { test: "run-count-test", src: null, out: null, bundle: false },
  // Выбор посадки в истории вкладки (RideCard → RideDetail, гость → вход) принадлежит входу и не переживает выход (23.10.2026).
  { test: "login-return-owner-test", src: null, out: null, bundle: false },
  // «Выехал» без сети: если сервер потом отказал насовсем («Рано», «Поездка отменена»), очередь не снимает отметку
  // молча — отказ запоминается словами сервера и показывается плашкой поверх любого экрана (23.10.2026).
  { test: "outbox-refusal-test", src: null, out: null, bundle: false },
  { test: "outbox-refusal-banner-test", src: null, out: null, bundle: false },
  // …и экран поездки / карточка «Доехала» после отказа перестают обещать «отправим позже» (повторная проверка 23.10.2026).
  { test: "driver-queued-refusal-test", src: null, out: null, bundle: false },
  { test: "booking-refusal-hook-test", src: null, out: null, bundle: false },
  // Отменили, когда пассажир был в машине (23.10.2026): экран поездки ведёт к помощи (SOS, «Застряли», разбор,
  // машина и госномер), «Бронь» уводит туда же, «Снять поездку?» предупреждает про пассажиров в машине.
  { test: "cancelled-in-transit-test", src: null, out: null, bundle: false },
  // «Удалить аккаунт»: отказ сервера 409 (отмена в пути, комиссия, живая поездка) — его текст, а не «проверь связь».
  { test: "settings-delete-refusal-test", src: null, out: null, bundle: false },
];

const SUITES = SANDBOX ? ALL_SUITES.filter((s) => existsSync(join(SANDBOX, `${s.test}.mjs`))) : ALL_SUITES;

// Значения, которые Vite подставляет при сборке сайта.
const ENV = '{"VITE_API_BASE":"https://yulbash.ru","DEV":false}';

rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });

let failed = 0;

/** Запустить набор и напечатать итог. */
function runSuite(s) {
  try {
    const out = execFileSync("node", [join(SUITE_DIR, `${s.test}.mjs`)], {
      cwd: SUITE_DIR,
      stdio: "pipe",
      env: { ...process.env },
    }).toString();
    // Наборы печатают успех по-разному («✓», «PASS», только итог «N passed» / «N cases») — см. count-checks.mjs.
    const passed = countChecks(out);
    if (passed === 0) {
      // Зелёный набор без единой распознанной проверки — тот же обман, что «0 проверок» в отчёте: не пропускаем.
      console.log(`  ✗ ${s.test} — набор ничего не проверил (формат вывода не распознан)`);
      console.log(out.split("\n").filter((l) => l.trim()).slice(-5).map((l) => "      " + l).join("\n"));
      failed++;
      return;
    }
    console.log(`  ✓ ${s.test} — ${passed} проверок`);
  } catch (e) {
    console.log(`  ✗ ${s.test} — ПРОВАЛ`);
    // Показываем, ЧТО именно не сошлось, а не только факт провала.
    const detail = String(e.stdout || "") + String(e.stderr || "");
    console.log(
      detail
        .split("\n")
        .filter((l) => l.trim())
        .slice(-12)
        .map((l) => "      " + l)
        .join("\n")
    );
    failed++;
  }
}

for (const s of SUITES) {
  // Набор без сборки (читает исходники сам) — сразу к запуску.
  if (!s.src) {
    runSuite(s);
    continue;
  }

  // Собираем тем же esbuild, что стоит за Vite — как модуль, а не как команду:
  // на Windows запуск .cmd из Node требует оболочки, а та съедает кавычки в --define.
  try {
    await build({
      absWorkingDir: join(HERE, ".."),
      entryPoints: [s.src],
      bundle: s.bundle,
      format: "esm",
      define: { "import.meta.env": ENV },
      outfile: join(OUT, s.out),
      logLevel: "silent",
    });
  } catch (e) {
    console.log(`  ✗ ${s.test} — не собрался`);
    console.log(String(e.message).trim().split("\n").slice(0, 5).join("\n"));
    failed++;
    continue;
  }

  runSuite(s);
}

console.log("");
if (failed) {
  console.log(`ПРОВАЛЕНО НАБОРОВ: ${failed}`);
  process.exit(1);
}
console.log("ВСЕ НАБОРЫ ПРОШЛИ");
