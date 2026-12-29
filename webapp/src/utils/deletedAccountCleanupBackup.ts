import { API_BASE } from "../api/client";
import type { BookingCommandOwner } from "./bookingCommandStore";

const ROOT = "yuldash.deletedAccountCleanup.v1.";
const prefix = () => ROOT + encodeURIComponent(API_BASE) + ":";
export function deletedAccountCleanupIdentity(owner: BookingCommandOwner): string {
  return JSON.stringify([owner.generation, owner.namespace]);
}

const keyFor = (owner: BookingCommandOwner) => prefix() + encodeURIComponent(deletedAccountCleanupIdentity(owner));

export function isDeletedAccountCleanupBackupKey(key: string): boolean {
  return key.startsWith(ROOT);
}

export function decodeDeletedAccountCleanupOwner(value: unknown): BookingCommandOwner | undefined {
  const row = value as Partial<BookingCommandOwner> | null;
  if (!row || typeof row.userId !== "number" || !Number.isSafeInteger(row.userId) || row.userId <= 0 ||
      typeof row.generation !== "string" || !row.generation || typeof row.namespace !== "string") return;
  try {
    const namespace: unknown = JSON.parse(row.namespace);
    if (!Array.isArray(namespace) || namespace.length !== 3 || namespace[0] !== API_BASE ||
        namespace[1] !== row.userId || typeof namespace[2] !== "string" || !namespace[2] ||
        JSON.stringify(namespace) !== row.namespace) return;
  } catch {
    return;
  }
  return { userId: row.userId, generation: row.generation, namespace: row.namespace };
}

export function decodeDeletedAccountCleanupRows(value: unknown): BookingCommandOwner[] {
  if (!Array.isArray(value)) return [];
  const owners: BookingCommandOwner[] = [];
  for (const row of value) {
    const owner = decodeDeletedAccountCleanupOwner(row);
    if (owner) owners.push(owner);
  }
  return owners;
}

export function backupDeletedAccountCleanup(owner: BookingCommandOwner): void {
  try { localStorage.setItem(keyFor(owner), JSON.stringify(owner)); }
  catch { /* The primary queue still attempts its own durable write. */ }
}

export function readDeletedAccountCleanupBackups(): { owners: BookingCommandOwner[]; complete: boolean } {
  const owners: BookingCommandOwner[] = [];
  try {
    const scope = prefix();
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (!key?.startsWith(scope)) continue;
      const raw = localStorage.getItem(key);
      if (!raw) continue;
      try {
        const owner = decodeDeletedAccountCleanupOwner(JSON.parse(raw));
        if (owner && key === keyFor(owner)) owners.push(owner);
      } catch { /* One malformed record must not hide other owners. */ }
    }
  } catch {
    return { owners, complete: false };
  }
  return { owners, complete: true };
}

export function removeDeletedAccountCleanupBackup(owner: BookingCommandOwner): void {
  try { localStorage.removeItem(keyFor(owner)); }
  catch { /* The next cleanup can remove the backup after repeating the idempotent purge. */ }
}
