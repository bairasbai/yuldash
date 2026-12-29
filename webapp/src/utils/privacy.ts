import { reportStorageFailure } from "./storageHealth";
// ================================================================
//  Что стирается с телефона при выходе из аккаунта.
//
//  В сёлах телефон часто один на семью: вышла мать — заходит сын. Всё, что
//  привязано к ЧЕЛОВЕКУ, обязано уйти вместе с ним. Всё, что привязано
//  к УСТРОЙСТВУ (язык, тема, размер шрифта), остаётся — это удобство, а не
//  чужие данные, и стирать его — только раздражать.
//
//  Приложение чистит то же самое (`clearLocalSession` в `ApiClient.kt`).
//  Токены, очередь исходящих и черновики анкет чистятся отдельно, там же,
//  где заводятся.
// ================================================================

export const SEARCH_HISTORY_KEY = "yuldash.searchHistory";
export const SCAM_TIP_SEEN_KEY = "yuldash.scamTipSeen";
export const TAXI_ATTEMPT_PREFIX = "yuldash.taxi.attempt.v1.";
export const TAXI_PRESENCE_REVOCATIONS_PREFIX = "yuldash.taxi.presence.revocations.";
const ADMIN_RESPONSE_PENDING_PREFIX = "yuldash.adminResponsePending.";

/** Ключи одного человека — уходят вместе с ним. */
const PERSONAL_KEYS = [
  "yuldash.sos.pending", // только ключ/отпечаток повтора SOS текущего входа, без текста и места
  "yuldash.outbox.changed", // только сигнал обновления очереди, без текста сообщений
  "yuldash.consents", // согласия 152-ФЗ: их даёт человек, а не телефон
  "yuldash.role", // пассажир/водитель — роль этого человека
  SEARCH_HISTORY_KEY, // последние выбранные маршруты
  SCAM_TIP_SEEN_KEY, // отметка о подсказке перед бронью в текущей сессии
  "yuldash.filterPrefs", // маршруты, которые он ищет: куда ездит — личное
  "yuldash.taxi.activeOrder", // номер его заказа такси
  "yuldash.push.web.enabled", // привязка уведомлений к его подписке
  "yuldash.cid", // его идентификатор в аналитике: иначе двое склеятся в одного
  "yuldash.pendingPayment", // платёж, ради которого он уходил в банк
  "yuldash.payMethod", // чем он платит водителю: наличные это привычка человека, не телефона
];

/**
 * Ключи вида «префикс + номер». Живут в sessionStorage — он умирает вместе
 * с вкладкой, но на телефоне вкладка не закрывается неделями, а «выйти и войти
 * другим» занимает минуту. Поэтому чистим и его.
 */
const PERSONAL_PREFIXES = [
  TAXI_ATTEMPT_PREFIX, // попытка заказа пассажира и сверка назначения водителю
  TAXI_PRESENCE_REVOCATIONS_PREFIX, // неподтверждённый отзыв геопозиции текущего входа
  "yuldash.winterAsk.", // «доехал?» по конкретным броням
  "yuldash.winterAskOrder.", // то же по такси-заказам: чей это был заказ — личное
  "yuldash.tracked.", // события и временная проба yuldash.tracked.storageProbe. — чистятся вместе
  "yuldash.scroll.", // где он остановился в ленте — след его просмотра
  // Офлайн-паспорт поездки: телефон водителя, госномер, код посадки. После выхода
  // из аккаунта это чужие персональные данные на общем телефоне — стираем целиком.
  "yuldash.tripPass.",
  // Отмена в пути, которую вкладка уже видела: номер брони, машина и госномер (без телефона).
  "yuldash.inTransit.",
  "yuldash.guestBooking.", // one-use guest selection; cleared at every account boundary
  "yuldash.driver.bank.recipient.setup.", // незавершённое подключение реквизита текущего входа
  ADMIN_RESPONSE_PENDING_PREFIX, // незавершённая сверка принятия отклика в текущем входе
];

type PendingAdminResponseOwner = { generation: string; userId: number };
const pendingAdminResponseFallback = new Map<string, number | null>();
let pendingAdminResponseGeneration: string | null = null;

function syncPendingAdminResponseMemory(generation: string): void {
  if (pendingAdminResponseGeneration === generation) return;
  pendingAdminResponseFallback.clear();
  pendingAdminResponseGeneration = generation;
}

function pendingAdminResponseKey(owner: PendingAdminResponseOwner, requestId: number): string {
  syncPendingAdminResponseMemory(owner.generation);
  return `${ADMIN_RESPONSE_PENDING_PREFIX}${owner.generation}.${owner.userId}.${requestId}`;
}

export function readPendingAdminResponse(owner: PendingAdminResponseOwner, requestId: number): number | null {
  const key = pendingAdminResponseKey(owner, requestId);
  if (pendingAdminResponseFallback.has(key)) return pendingAdminResponseFallback.get(key) ?? null;
  try {
    const responseId = Number(sessionStorage.getItem(key));
    return Number.isSafeInteger(responseId) && responseId > 0 ? responseId : null;
  } catch {
    return null;
  }
}

export function writePendingAdminResponse(
  owner: PendingAdminResponseOwner, requestId: number, responseId: number | null,
): void {
  const key = pendingAdminResponseKey(owner, requestId);
  try {
    if (responseId === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, String(responseId));
    pendingAdminResponseFallback.delete(key);
  } catch {
    // При отказе записи отметку держит память текущего входа.
    pendingAdminResponseFallback.set(key, responseId);
  }
}

/**
 * Стереть личное, оставить настройки устройства.
 *
 * Язык, тема, размер шрифта, простой режим и отметки «видел онбординг»
 * НЕ трогаем: следующему человеку с тем же телефоном они, скорее всего,
 * подходят, а вреда от них нет.
 */
function clearByPrefix(store: Storage): void {
  const doomed: string[] = [];
  for (let i = 0; i < store.length; i++) {
    const k = store.key(i);
    if (k && PERSONAL_PREFIXES.some((p) => k.startsWith(p))) doomed.push(k);
  }
  doomed.forEach((k) => store.removeItem(k));
}

/** Вкладка хранит своего владельца отдельно от общего localStorage. */
export function syncPersonalSession(generation: string): void {
  syncPendingAdminResponseMemory(generation);
  try {
    if (sessionStorage.getItem("yuldash.session") === generation) return;
    clearByPrefix(sessionStorage);
    sessionStorage.setItem("yuldash.session", generation);
  } catch {
    reportStorageFailure();
    /* Хранилище может быть недоступно в приватном режиме. */
  }
}

export function clearPersonalSearchHistory(): void {
  try { localStorage.removeItem(SEARCH_HISTORY_KEY); }
  catch { reportStorageFailure(); }
}

export function clearPersonalLocal(): void {
  pendingAdminResponseFallback.clear();
  pendingAdminResponseGeneration = null;
  try {
    PERSONAL_KEYS.forEach((k) => localStorage.removeItem(k));
    clearByPrefix(localStorage);
  } catch {
    reportStorageFailure();
    /* хранилище недоступно (приватный режим) — стирать нечего */
  }
  try {
    clearByPrefix(sessionStorage);
  } catch {
    reportStorageFailure();
    /* то же самое для сессионного */
  }
}
