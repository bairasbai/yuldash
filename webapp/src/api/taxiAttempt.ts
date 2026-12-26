import { apiGet, apiPost, getAccountSession, isAccountSession } from "./client";
import type { InstantOrder, OrderInput } from "./instant";
import { TAXI_ATTEMPT_PREFIX } from "../utils/privacy";

type Owner = NonNullable<ReturnType<typeof getAccountSession>>;
const marker = (owner: Owner) => TAXI_ATTEMPT_PREFIX + owner.userId;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export class TaxiAttemptUnknown extends Error {}

function check(owner: Owner) {
  if (!isAccountSession(owner)) throw new TaxiAttemptUnknown();
}

function validate(order: InstantOrder, owner: Owner, id?: number) {
  check(owner);
  if (!Number.isSafeInteger(order?.id) || order.id <= 0 || (id !== undefined && order.id !== id)
    || order.role !== "passenger" || (order.passenger_id != null && order.passenger_id !== owner.userId)
    || !["created", "searching", "offered", "accepted", "arriving", "onboard", "done", "cancelled", "expired"].includes(order.status)) {
    throw new TaxiAttemptUnknown();
  }
  return order;
}

function clear(owner: Owner, key: string) {
  check(owner);
  if (localStorage.getItem(marker(owner)) === key) localStorage.removeItem(marker(owner));
}

// Ответ мог прийти после ухода со страницы. Удаляем ровно его маркер,
// только когда React действительно показал эту поездку владельцу.
const deliveries = new WeakMap<InstantOrder, { owner: Owner; key: string }>();
export function acknowledgeTaxiAttempt(order: InstantOrder) {
  const delivery = deliveries.get(order);
  if (!delivery || !isAccountSession(delivery.owner)) return;
  try {
    clear(delivery.owner, delivery.key);
    deliveries.delete(order);
  } catch { /* Если хранилище недоступно, повторное чтение заказа безопасно. */ }
}

// Закрываем возможность позднего POST. Уже созданный заказ это не отменяет.
async function resolveAttempt(owner: Owner, key: string): Promise<InstantOrder | null> {
  check(owner);
  if (!uuid.test(key)) throw new TaxiAttemptUnknown();
  const opts = { _generation: owner.generation };
  const result = await apiPost<{status: string; order_id: number | null}>(
    "/instant/orders/close-attempt/v1", { request_key: key }, opts);
  check(owner);
  let order: InstantOrder | null = null;
  if (result.status === "committed" && result.order_id && Number.isSafeInteger(result.order_id) && result.order_id > 0) {
    const id = result.order_id;
    order = validate(await apiGet<InstantOrder>("/instant/orders/" + id, opts), owner, id);
  } else if (result.status !== "closed" || result.order_id !== null) {
    throw new TaxiAttemptUnknown();
  }
  if (order) deliveries.set(order, { owner, key });
  else clear(owner, key);
  return order;
}

// Без Web Locks сериализуем только захват маркера между вкладками.
// IndexedDB служит очередью, адреса и ключи попыток в неё не пишем.
async function reserve(owner: Owner, key: string) {
  const write = () => {
    check(owner);
    if (localStorage.getItem(marker(owner)) !== null) throw new TaxiAttemptUnknown();
    localStorage.setItem(marker(owner), key);
    if (localStorage.getItem(marker(owner)) !== key) throw new TaxiAttemptUnknown();
  };
  if (navigator.locks) return write();
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const req = indexedDB.open("yuldash-taxi-mutex", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("mutex");
    req.onerror = () => reject(req.error);
    req.onsuccess = () => resolve(req.result);
  });
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction("mutex", "readwrite");
      tx.onabort = () => reject(new TaxiAttemptUnknown());
      tx.oncomplete = () => resolve();
      tx.objectStore("mutex").get(0).onsuccess = () => {
        try { write(); } catch { tx.abort(); }
      };
    });
  } finally { db.close(); }
}

// Вторая вкладка не должна перезаписать незавершённую попытку первой.
async function exclusive<T>(owner: Owner, task: () => Promise<T>): Promise<T> {
  if (!navigator.locks) return task();
  return await navigator.locks.request(marker(owner), { ifAvailable: true }, async lock => {
    if (!lock) throw new TaxiAttemptUnknown();
    return task();
  });
}

let boot: { generation: string; key: string; result: Promise<InstantOrder | null> } | null = null;

export function pendingTaxiAttempt(): Promise<InstantOrder | null> | null {
  try {
    const owner = getAccountSession();
    if (!owner) throw new TaxiAttemptUnknown();
    const key = localStorage.getItem(marker(owner));
    if (key === null) return null;
    if (boot?.generation === owner.generation && boot.key === key) return boot.result;
    const result = exclusive(owner, () => resolveAttempt(owner, key))
      .finally(() => { if (boot?.result === result) boot = null; });
    boot = { generation: owner.generation, key, result };
    return result;
  } catch {
    return Promise.reject(new TaxiAttemptUnknown());
  }
}

export async function createInstantOrder(body: OrderInput): Promise<InstantOrder> {
  const owner = getAccountSession();
  if (!owner) throw new TaxiAttemptUnknown();
  return exclusive(owner, async () => {
    check(owner);
    const key = crypto.randomUUID();
    await reserve(owner, key);
    check(owner);
    try {
      const order = validate(await apiPost<InstantOrder>("/instant/orders/attempt/v2",
        { ...body, request_key: key }, { _generation: owner.generation, oneShot: true }), owner);
      deliveries.set(order, { owner, key });
      return order;
    } catch (failure) {
      const restored = await resolveAttempt(owner, key).catch(() => { throw new TaxiAttemptUnknown(); });
      if (restored) return restored;
      throw failure;
    }
  });
}
