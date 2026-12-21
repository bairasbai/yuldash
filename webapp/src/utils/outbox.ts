import { ApiError, getSessionGeneration } from "../api/client";
import { sendMessageRest, type ChatMessage } from "../api/chat";
import { fetchTripState } from "../api/bookings";
import { setDriverStatus, type DriverPhase } from "../api/driver";
import { fetchBookingShares } from "../api/family";
import {
  bookingCommandOwner, forgetLegacyPassengerGeneration, isCurrentBookingOwner,
  readLegacyPassengerGenerations, rememberLegacyPassengerGeneration, type BookingCommandOwner,
} from "./bookingCommandStore";
import { clearActions, insertAction, listActions, listLegacyPassengerTripStatusActions,
  preservePassengerTripStatusActions, removeAction } from "./outboxStore";

export type OutboxKind = "message" | "trip_status" | "driver_status";
export interface OutboxAction {
  id: string | number;
  session: string;
  bookingId: number;
  kind: OutboxKind;
  payload: string;
  createdAt: number;
  meetingVersion?: number;
}

const listeners = new Set<() => void>();

/**
 * Отметка из очереди («Выехал», «Доехала»), которую сервер потом отклонил насовсем: «Рано: можно
 * нажать за час до выезда», «Поездка отменена». Раньше такое действие молча снималось с очереди, а
 * человек думал, что пассажир уже знает. Теперь отказ запоминается — его показывает плашка в оболочке.
 * Только в памяти вкладки: отказ принадлежит входу и не переживает выход (`session`).
 */
export interface OutboxRefusal {
  key: string;
  session: string;
  bookingId: number;
  kind: OutboxKind;
  payload: string;
  /** Слова сервера на языке интерфейса в момент отказа (иначе общая фраза клиента по коду). */
  message: string;
}
let refusals: OutboxRefusal[] = [];
const refusalListeners = new Set<() => void>();
function notifyRefusals(): void { refusalListeners.forEach(fn => { try { fn(); } catch { /* Независимые подписчики. */ } }); }
export function subscribeOutboxRefusals(fn: () => void): () => void {
  refusalListeners.add(fn);
  return () => refusalListeners.delete(fn);
}
/** Отказы текущего входа, старые первыми. */
export function getOutboxRefusals(): OutboxRefusal[] {
  const session = getSessionGeneration();
  // Поколение входа не возвращается: отказы прошлых входов уже никому не покажем — выбрасываем.
  if (refusals.some(r => r.session !== session)) refusals = refusals.filter(r => r.session === session);
  return refusals.slice();
}
export function dismissOutboxRefusal(key: string): void {
  const before = refusals.length;
  refusals = refusals.filter(r => r.key !== key);
  if (refusals.length !== before) notifyRefusals();
}
function recordRefusal(action: OutboxAction, error: unknown): void {
  // Сообщения чата имеют свой путь (в чате видно, что не ушло); здесь — отметки о ходе поездки.
  if (action.kind === "message" || !(error instanceof ApiError)) return;
  const key = `${action.session}:${String(action.id)}`;
  if (refusals.some(r => r.key === key)) return;
  refusals = [...refusals, { key, session: action.session, bookingId: action.bookingId, kind: action.kind, payload: action.payload, message: error.message }];
  notifyRefusals();
}
const receiptListeners = new Set<(action: OutboxAction, receipt: ChatMessage) => void>();
let snapshot: OutboxAction[] = [], snapshotSession = "", readVersion = 0, clearVersion = 0;
let channel: BroadcastChannel | null = null;
let listening = false;
const SIGNAL = "yuldash.outbox.changed";
function notify(): void { listeners.forEach(fn => { try { fn(); } catch { /* Независимые подписчики. */ } }); }
function connect(): void {
  if (typeof window === "undefined") return;
  if (!listening) {
    window.addEventListener?.("storage", event => {
      if (event.key === SIGNAL) void refreshOutbox().catch(() => {});
    });
    listening = true;
  }
  try {
    if (!channel && "BroadcastChannel" in window) {
      channel = new BroadcastChannel("yuldash-outbox");
      channel.onmessage = () => { void refreshOutbox().catch(() => {}); };
    }
  } catch { /* Необязательный сигнал не меняет результат commit. */ }
}
function changed(): void {
  connect();
  try { channel?.postMessage(null); } catch { /* Есть запасной storage-сигнал. */ }
  try { localStorage.setItem(SIGNAL, createOutboxId()); } catch { /* При focus база перечитывается. */ }
}

/** Снимок служит только для UI. Отправитель всегда читает транзакционную базу. */
export async function refreshOutbox(): Promise<void> {
  const generation = getSessionGeneration(), version = ++readVersion, cleared = clearVersion;
  const active = () => generation === getSessionGeneration() && cleared === clearVersion;
  const rows = await listActions(generation, active);
  if (!active() || version !== readVersion) return;
  snapshot = rows; snapshotSession = generation; notify();
}
export function subscribeOutbox(fn: () => void): () => void {
  connect(); listeners.add(fn);
  void refreshOutbox().catch(() => {});
  return () => listeners.delete(fn);
}

let seq = Date.now();
export function createOutboxId(): string {
  seq += 1;
  return typeof globalThis.crypto?.randomUUID === "function"
    ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}-${seq}`;
}

/** Promise завершается только после commit, ошибки записи не маскируются под успех. */
export async function enqueue(
  bookingId: number, kind: OutboxKind, payload: string, id: string = createOutboxId(), meetingVersion?: number,
): Promise<void> {
  const generation = getSessionGeneration(), cleared = clearVersion;
  const active = () => generation === getSessionGeneration() && cleared === clearVersion;
  await insertAction({ id, session: generation, bookingId, kind, payload, createdAt: Date.now(), meetingVersion }, active);
  changed();
  // Сохранение уже подтверждено. Сбой обновления счётчика не должен предлагать повтор записи.
  await refreshOutbox().catch(() => {});
}
export function outboxCount(bookingId: number, kind?: "message"): number {
  if (snapshotSession !== getSessionGeneration()) return 0;
  return snapshot.filter(action => action.bookingId === bookingId &&
    (kind ? action.kind === kind : action.kind !== "trip_status")).length;
}
export function hasPending(): boolean {
  return snapshotSession === getSessionGeneration() && snapshot.some(action => action.kind !== "trip_status");
}
export async function clearOutbox(): Promise<void> {
  const generation = getSessionGeneration();
  clearVersion++; readVersion++; snapshot = []; snapshotSession = generation; notify();
  refusals = []; notifyRefusals();
  await clearActions(generation);
  changed();
}
export function isPermanentRejection(error: unknown): boolean {
  // Таймаут, ограничение частоты, 5xx и нечитаемый ответ не подтверждают отказ.
  // Сохраняем действие и его ключ до следующей попытки отправки.
  return error instanceof ApiError && [400, 403, 404, 405, 409, 410, 413, 415, 422].includes(error.status);
}

/** Remove only this persisted intent and its original login, never a newer account's action. */
export async function acknowledgeMessage(bookingId: number, id: string, expectedGeneration: string): Promise<void> {
  const cleared = clearVersion;
  const active = () => expectedGeneration === getSessionGeneration() && cleared === clearVersion;
  if (!active()) return;
  const rows = await listActions(expectedGeneration, active);
  if (!active()) return;
  const action = rows.find(a => a.bookingId === bookingId && a.kind === "message" && String(a.id) === id);
  if (action) await removeAction(action, active);
  if (!active()) return;
  changed();
  await refreshOutbox().catch(() => {});
}

/** Bind unkeyed passenger entries to their verified owner before the session changes. */
export async function preserveLegacyTripStatuses(owner: BookingCommandOwner, signal?: AbortSignal) {
  const cleared = clearVersion;
  const active = () => isCurrentBookingOwner(owner) && !signal?.aborted && cleared === clearVersion;
  if (!active()) return;
  try {
    const moved = await preservePassengerTripStatusActions(owner.generation, owner.namespace, active);
    if (moved && active()) changed();
  } catch (error) {
    // Keep the verified owner binding when the move aborts. The original action stays in the outbox.
    if (active()) await rememberLegacyPassengerGeneration(owner);
    throw error;
  }
}

export async function preserveTripStatusesForUser(user: { id: number; created_at?: string } | null,
                                                  generation: string, signal?: AbortSignal) {
  const owner = bookingCommandOwner(user, generation);
  if (owner) await preserveLegacyTripStatuses(owner, signal);
}

export async function legacyTripStatuses(owner: BookingCommandOwner, bookingId: number, signal: AbortSignal) {
  await preserveLegacyTripStatuses(owner, signal);
  const active = () => isCurrentBookingOwner(owner) && !signal.aborted;
  for (const generation of await readLegacyPassengerGenerations(owner)) {
    const moved = await preservePassengerTripStatusActions(generation, owner.namespace, active);
    if (!active()) throw new Error("Queue session changed");
    await forgetLegacyPassengerGeneration(owner, generation);
    if (moved && active()) changed();
  }
  const rows = await listLegacyPassengerTripStatusActions(owner.namespace, active);
  return rows.filter(row => row.bookingId === bookingId);
}

export async function reconcileLegacyTripStatuses(owner: BookingCommandOwner, bookingId: number, signal: AbortSignal, forget = false) {
  const active = () => isCurrentBookingOwner(owner) && !signal.aborted;
  const rows = await legacyTripStatuses(owner, bookingId, signal);
  if (!active() || rows.length === 0) return rows;
  const trip = forget ? null : await fetchTripState(bookingId, signal);
  if (!active() || (trip && trip.role !== "passenger")) return rows;
  const shares = !forget && rows.some(row => row.payload === "arrived") ? await fetchBookingShares(bookingId, signal) : [];
  if (!active()) return rows;
  const arrivalObserved = shares.length > 0 && shares.every(share => share.last_status === "arrived" || share.last_status === "done");
  const remaining = [];
  for (const row of rows) {
    if (!active()) return rows;
    if (forget || (row.payload === "done" && trip?.status === "done") || (row.payload === "arrived" && arrivalObserved)) {
      await removeAction(row, active);
    } else {
      remaining.push(row);
    }
  }
  return remaining;
}

async function run(a: OutboxAction): Promise<void> {
  switch (a.kind) {
    case "message": {
      const receipt = await sendMessageRest(a.bookingId, a.payload, undefined, String(a.id), a.session);
      if (receipt?.hidden_for_me === true && a.session === getSessionGeneration()) receiptListeners.forEach(listener => {
        try { listener(a, receipt); } catch { /* A view cannot change confirmed delivery. */ }
      });
      return;
    }
    case "driver_status":
      if (a.payload === "done" || a.payload === "boarded") {
        // A legacy action without a key may already have committed. A new key would
        // turn it into a distinct command after an intervening boarding correction.
        const trip = await fetchTripState(a.bookingId);
        if (trip.role === "driver" && (trip.status === "done" || trip.status === "cancelled" ||
            (a.payload === "boarded" && trip.status === "onboard"))) return;
        throw new ApiError(409, "");
      }
      if (a.payload === "arriving") {
        const version = a.meetingVersion;
        if (version === undefined || !Number.isSafeInteger(version) || version < 0 || typeof a.id !== "string") {
          // A legacy row cannot say which point the driver was approaching.
          throw new ApiError(409, "");
        }
        await setDriverStatus(a.bookingId, "arriving", { version, key: a.id });
        return;
      }
      await setDriverStatus(a.bookingId, a.payload as DriverPhase);
      return;
    default:
      return; // неизвестный вид (старая версия сайта) — просто снимаем
  }
}

let flushing: string | null = null;
export async function flushOutbox(messageScope?: { bookingId: number; generation: string }): Promise<boolean> {
  const generation = getSessionGeneration(), cleared = clearVersion;
  if (messageScope && messageScope.generation !== generation) return false;
  if (flushing === generation) return false;
  flushing = generation;
  const active = () => generation === getSessionGeneration() && cleared === clearVersion;
  const drain = async () => {
    let sent = false;
    while (active()) {
      const rows = await listActions(generation, active);
      if (!active() || rows.length === 0) break;
      const action = rows.find(row => messageScope
        ? row.kind === "message" && row.bookingId === messageScope.bookingId
        : row.kind !== "trip_status");
      if (!action) break;
      try { await run(action); }
      catch (error) {
        if (!active()) return false;
        if (!isPermanentRejection(error)) break;
        recordRefusal(action, error); // отказ насовсем: действие снимаем, но человек должен о нём узнать
      }
      if (!active()) return false;
      await removeAction(action, active);
      sent = true; changed();
    }
    if (!active()) return false;
    await refreshOutbox();
    return sent;
  };
  try {
    if (typeof navigator !== "undefined" && navigator.locks) {
      return await navigator.locks.request(`yuldash-outbox:${generation}`, drain);
    }
    return await drain();
  } catch (error) {
    if (!active()) return false;
    throw error;
  } finally { if (flushing === generation) flushing = null; }
}

export function watchOutbox(onFlushed: () => void, onReceipt?: (bookingId: number, receipt: ChatMessage) => void): () => void {
  connect();
  const generation = getSessionGeneration();
  let stopped = false;
  let busy = false;
  let retry: ReturnType<typeof setTimeout> | null = null;
  const active = () => !stopped && generation === getSessionGeneration();
  const receiptListener = (action: OutboxAction, receipt: ChatMessage) => {
    if (active() && action.session === generation) onReceipt?.(action.bookingId, receipt);
  };
  receiptListeners.add(receiptListener);
  const clearRetry = () => {
    if (retry !== null) clearTimeout(retry);
    retry = null;
  };
  // Сервер может вернуться после 503, пока интернет всё время включён: события online не будет.
  // Повторяем только непустую очередь и только при открытой видимой вкладке, без параллельных отправок.
  const schedule = () => {
    if (!active() || !hasPending()) { clearRetry(); return; }
    if (busy || retry !== null) return;
    retry = setTimeout(() => { retry = null; tryFlush(); }, 7000);
  };
  const tryFlush = () => {
    if (!active() || busy) return;
    if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
    if (typeof navigator !== "undefined" && navigator.onLine === false) return;
    clearRetry();
    busy = true;
    // Начальный UI-снимок может быть пуст, хотя база содержит сохранённые действия.
    void flushOutbox().then(changed => {
      if (changed && active()) onFlushed();
    }).catch(() => { /* Запись остаётся в базе до следующей попытки. */ })
      .finally(() => { busy = false; schedule(); });
  };
  const visible = () => { if (typeof document === "undefined" || document.visibilityState === "visible") tryFlush(); };
  const unsubscribe = subscribeOutbox(schedule);
  tryFlush();
  window.addEventListener("online", tryFlush);
  window.addEventListener("focus", visible);
  if (typeof document !== "undefined") document.addEventListener?.("visibilitychange", visible);
  return () => {
    stopped = true;
    receiptListeners.delete(receiptListener);
    clearRetry();
    unsubscribe();
    window.removeEventListener("online", tryFlush);
    window.removeEventListener("focus", visible);
    if (typeof document !== "undefined") document.removeEventListener?.("visibilitychange", visible);
  };
}

/** Revoke in-memory actions without touching an unavailable disk. */
export function resetOutboxMemory(): void { clearVersion++; readVersion++; snapshot = []; snapshotSession = ""; notify(); refusals = []; notifyRefusals(); }
