import { API_BASE, authSessionId, isAccountSession } from "../api/client";
import { decodeBankCommand, type BankCommand } from "../api/ownerBankTest";

const DATABASE = "yuldash-owner-bank-test-v1";
const STORE = "pending";

export function bankPendingOwner(owner: { userId: number; generation: string }, testScope: string) {
  const sid = authSessionId();
  return sid && isAccountSession(owner) ? { ...owner, sid, testScope } : null;
}

type PendingOwner = NonNullable<ReturnType<typeof bankPendingOwner>>;

export function bankPendingOwnerActive(owner: PendingOwner) {
  return isAccountSession(owner) && authSessionId() === owner.sid;
}

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => resolve(request.result);
  });
}

async function update(owner: PendingOwner, mutation?: (store: IDBObjectStore, key: string, old: BankCommand | null) => void) {
  if (!bankPendingOwnerActive(owner)) throw new Error("Owner session changed");
  const db = await open();
  try {
    return await new Promise<BankCommand | null>((resolve, reject) => {
      const tx = db.transaction(STORE, mutation ? "readwrite" : "readonly", mutation ? { durability: "strict" } : undefined);
      const store = tx.objectStore(STORE);
      const key = JSON.stringify([API_BASE, owner.userId, owner.generation, owner.sid, owner.testScope]);
      let existing: BankCommand | null = null;
      let error: unknown;
      tx.onabort = () => reject(error ?? tx.error);
      tx.onerror = () => reject(tx.error);
      tx.oncomplete = () => resolve(existing);
      const load = store.get(key);
      load.onsuccess = () => {
        try {
          if (!bankPendingOwnerActive(owner)) throw new Error("Owner session changed");
          existing = load.result ?? null;
          if (existing) decodeBankCommand(existing);
          mutation?.(store, key, existing);
        } catch (cause) {
          error = cause;
          tx.abort();
        }
      };
    });
  } finally {
    db.close();
  }
}

export function readBankPending(owner: PendingOwner) {
  return update(owner);
}

export async function keepBankPending(owner: PendingOwner, command: BankCommand) {
  decodeBankCommand(command);
  const occupied = await update(owner, (store, key, existing) => {
    if (!existing) store.put(command, key);
  });
  return occupied === null;
}

export async function clearBankPending(owner: PendingOwner, command: BankCommand) {
  await update(owner, (store, key, existing) => {
    if (existing?.wire === command.wire && existing.checkoutId === command.checkoutId && existing.kind === command.kind) {
      store.delete(key);
    }
  });
}
