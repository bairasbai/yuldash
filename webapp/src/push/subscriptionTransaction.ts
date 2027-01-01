const databaseName = "yuldash-web-push-order";
const storeName = "subscription";

interface SubscriptionRemoval {
  revision: string;
  pending: boolean;
}

function openSubscriptionOrder(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(databaseName, 1);
    let blocked = false;
    request.onblocked = () => {
      blocked = true;
      reject(new Error("Web Push subscription order is unavailable"));
    };
    request.onupgradeneeded = () => request.result.createObjectStore(storeName);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => {
      const db = request.result;
      if (blocked) db.close();
      else resolve(db);
    };
  });
}

async function accessRemoval(
  key: string,
  update?: (record: SubscriptionRemoval | undefined) => SubscriptionRemoval | undefined,
): Promise<SubscriptionRemoval | undefined> {
  const db = await openSubscriptionOrder();
  try {
    return await new Promise((resolve, reject) => {
      const transaction = db.transaction(storeName, update ? "readwrite" : "readonly");
      const store = transaction.objectStore(storeName);
      let current: SubscriptionRemoval | undefined;
      const request = store.get(key);
      request.onsuccess = () => {
        current = request.result as SubscriptionRemoval | undefined;
        const next = update?.(current);
        if (next) store.put(next, key);
      };
      transaction.oncomplete = () => resolve(current);
      transaction.onabort = () => reject(transaction.error ?? new Error("Web Push subscription order was interrupted"));
    });
  } finally {
    db.close();
  }
}

export function readSubscriptionRemoval(key: string): Promise<SubscriptionRemoval | undefined> {
  return accessRemoval(key);
}

export async function beginSubscriptionRemoval(key: string): Promise<string> {
  const revision = crypto.randomUUID();
  const previous = await accessRemoval(key, current => current?.pending ? undefined : { revision, pending: true });
  return previous?.pending ? previous.revision : revision;
}

export async function finishSubscriptionRemoval(key: string, revision: string): Promise<void> {
  // Keep the finished revision so an enable that began earlier can detect the change.
  await accessRemoval(key, current => current?.revision === revision ? { revision, pending: false } : undefined);
}
