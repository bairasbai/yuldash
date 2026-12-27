const DATABASE = "yuldash-control-call";
const STORE = "attempts";

export type CallAttempt = "attempted" | "continued" | "closed";
export interface CallAttemptScope {
  origin: string;
  userId: number;
  bookingId: number;
  epoch: number;
}

interface StoredCall { epoch: number; attempt: CallAttempt }

export function controlCallKey(scope: Omit<CallAttemptScope, "epoch">): string {
  return JSON.stringify([scope.origin, scope.userId, scope.bookingId]);
}

function openStore(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => resolve(request.result);
  });
}

async function access(scope: CallAttemptScope, next?: CallAttempt | "release" | "accept" | "retire"): Promise<CallAttempt | null> {
  const db = await openStore();
  try {
    return await new Promise((resolve, reject) => {
      const tx = next ? db.transaction(STORE, "readwrite", { durability: "strict" }) : db.transaction(STORE, "readonly");
      const store = tx.objectStore(STORE);
      const key = controlCallKey(scope);
      let previous: CallAttempt | null = null;
      const request = store.get(key);
      tx.oncomplete = () => resolve(previous);
      tx.onabort = () => reject(tx.error ?? new Error("Control call storage transaction aborted"));
      request.onsuccess = () => {
        const row: StoredCall | undefined = request.result;
        if (row && row.epoch > scope.epoch) {
          previous = "closed";
          return;
        }
        previous = row?.epoch === scope.epoch ? row.attempt : null;
        if (next === "release") {
          if (previous === "attempted") store.delete(key);
        } else if (next === "accept") {
          if (previous !== "continued" && previous !== "closed") store.put({ epoch: scope.epoch, attempt: "closed" } satisfies StoredCall, key);
        } else if (next === "retire") {
          if (previous && previous !== "closed") store.put({ epoch: scope.epoch, attempt: "closed" } satisfies StoredCall, key);
        } else if (next && previous !== "closed" && (next !== "attempted" || previous === null)) {
          store.put({ epoch: scope.epoch, attempt: next } satisfies StoredCall, key);
        }
      };
    });
  } finally {
    db.close();
  }
}

export const readCallAttempt = (scope: CallAttemptScope) => access(scope);
export const claimCallAttempt = async (scope: CallAttemptScope) => await access(scope, "attempted") === null;
export const continueCallAttempt = async (scope: CallAttemptScope) => await access(scope, "continued") !== "closed";
export const closeCallAttempt = (scope: CallAttemptScope) => access(scope, "closed");
export const retireCallAttempt = (scope: CallAttemptScope) => access(scope, "retire");
export const acceptCallAttempt = (scope: CallAttemptScope) => access(scope, "accept");
export const releaseRefusedAttempt = (scope: CallAttemptScope) => access(scope, "release");

export async function readUnresolvedCallEpoch(scope: Omit<CallAttemptScope, "epoch">): Promise<number | null> {
  const db = await openStore();
  try {
    return await new Promise((resolve, reject) => {
      const request = db.transaction(STORE).objectStore(STORE).get(controlCallKey(scope));
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        const row: StoredCall | undefined = request.result;
        resolve(row && row.attempt !== "closed" ? row.epoch : null);
      };
    });
  } finally {
    db.close();
  }
}
