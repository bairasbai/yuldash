import { API_BASE, authSessionId, isAccountSession } from "../api/client";
import { jointDetourPendingKey, SESSION_CURRENT_KEY } from "./sessionRecord";
import { AUTH_STORE, openTripDatabase } from "./tripPassStore";
import type { JointDetourCommand, JointDetourRole } from "./jointDetourCapCommand";
import type { TripPassOwner } from "./tripPass";

const RETENTION_MS = 24 * 60 * 60 * 1000;
const LEASE_MS = 30 * 1000;
export const JOINT_DETOUR_REQUEST_MS = 20 * 1000;

export interface JointDetourPending {
  command: JointDetourCommand;
  attemptId: string;
  createdAt: number;
  lockedUntil: number;
}

export function jointPendingOwner(owner: TripPassOwner, bookingId: number, role: JointDetourRole) {
  const sid = authSessionId();
  return sid && isAccountSession(owner) ? { ...owner, sid, bookingId, role } : null;
}

export type JointPendingOwner = NonNullable<ReturnType<typeof jointPendingOwner>>;

export function jointPendingOwnerActive(owner: JointPendingOwner): boolean {
  return isAccountSession(owner) && authSessionId() === owner.sid;
}

type PendingRows = Record<string, JointDetourPending>;
type Change = (old: JointDetourPending | undefined, now: number) => JointDetourPending | null | undefined;

/** Every read or update checks the same durable session record changed by logout. */
async function edit(owner: JointPendingOwner, change?: Change): Promise<JointDetourPending | undefined> {
  if (!jointPendingOwnerActive(owner)) throw new Error("Joint detour session changed");
  const db = await openTripDatabase();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(AUTH_STORE, "readwrite", { durability: "strict" });
      const auth = tx.objectStore(AUTH_STORE);
      const key = jointDetourPendingKey(owner.generation);
      const rowKey = JSON.stringify([API_BASE, owner.userId, owner.sid, owner.role, owner.bookingId]);
      let result: JointDetourPending | undefined;
      let cause: unknown;
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject(cause ?? tx.error ?? new Error("Joint detour storage unavailable"));
      const session = auth.get(SESSION_CURRENT_KEY);
      const all = auth.get(key);
      all.onsuccess = () => {
        try {
          if (!jointPendingOwnerActive(owner) || session.result?.generation !== owner.generation || !session.result?.access) {
            throw new Error("Joint detour session changed");
          }
          const now = Date.now();
          const rows: PendingRows = all.result ?? {};
          let modified = false;
          for (const [id, entry] of Object.entries(rows)) {
            if (!entry || !Number.isFinite(entry.createdAt) || now - entry.createdAt >= RETENTION_MS) {
              delete rows[id];
              modified = true;
            }
          }
          const old = rows[rowKey];
          const next = change?.(old, now);
          if (next === null) delete rows[rowKey];
          else if (next !== undefined) rows[rowKey] = next;
          if (modified || next !== undefined) {
            if (Object.keys(rows).length) auth.put(rows, key);
            else auth.delete(key);
          }
          result = change ? next ?? undefined : old;
        } catch (error) {
          cause = error;
          tx.abort();
        }
      };
    });
  } finally {
    db.close();
  }
}

export function readJointPending(owner: JointPendingOwner) {
  return edit(owner);
}

/** A transaction claims one send across tabs. A closed tab's lease eventually expires. */
export function claimJointPending(owner: JointPendingOwner, command: JointDetourCommand, retry?: JointDetourPending) {
  return edit(owner, (old, now) => {
    if (retry) {
      if (old?.attemptId !== retry.attemptId || old.lockedUntil > now) return;
      return { ...old, attemptId: crypto.randomUUID(), lockedUntil: now + LEASE_MS };
    }
    if (old) return;
    return { command, attemptId: crypto.randomUUID(), createdAt: now, lockedUntil: now + LEASE_MS };
  });
}

export async function releaseJointPending(owner: JointPendingOwner, pending: JointDetourPending) {
  await edit(owner, old => old?.attemptId === pending.attemptId ? { ...old, lockedUntil: 0 } : undefined);
}

export async function clearJointPending(owner: JointPendingOwner, pending: JointDetourPending) {
  await edit(owner, old => old?.attemptId === pending.attemptId ? null : undefined);
}
