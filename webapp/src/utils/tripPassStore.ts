import { API_BASE } from "../api/base";
import { positiveTripId, type TripPassOwner, type TripPassRecord } from "./tripPass";

const DATABASE = "yuldash-trip-passes-v1";
export const TRIP_STORE = "sessions";
export const AUTH_STORE = "credentials";
const CHANNEL = "yuldash-trip-pass-changes";

type TripRecords = ReadonlyMap<number, TripPassRecord>;
type OwnedRow = { ownerId: number; trips: Map<number, TripPassRecord>; closedRides: Set<number> };
type SessionRow = OwnedRow | { revoked: true };
type Edit<Result> = { result: Result; row?: SessionRow; notify?: boolean };

type TripPassAccessRefusal = TripPassOwner & {
  kind: "access-refused";
  bookingId: number;
  apiBase: string;
  accessRevision: string;
};

const listeners = new Set<(refusal?: TripPassAccessRefusal) => void>();
let channel: BroadcastChannel | null = null;

function notifyTripPassChanges(value: unknown): void {
  const refusal = value && typeof value === "object" && "kind" in value && value.kind === "access-refused" &&
    "apiBase" in value && value.apiBase === API_BASE &&
    "bookingId" in value && positiveTripId(value.bookingId) && "userId" in value && positiveTripId(value.userId) &&
    "generation" in value && typeof value.generation === "string" &&
    "accessRevision" in value && typeof value.accessRevision === "string"
    ? value as TripPassAccessRefusal : undefined;
  listeners.forEach(notify => {
    try { notify(refusal); } catch { /* Rendering cannot change the result of a storage operation. */ }
  });
}

export function subscribeTripPassChanges(listener: (refusal?: TripPassAccessRefusal) => void): () => void {
  listeners.add(listener);
  if (!channel && typeof window !== "undefined" && typeof window.BroadcastChannel === "function") {
    channel = new window.BroadcastChannel(CHANNEL);
    channel.onmessage = event => notifyTripPassChanges(event.data);
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      channel?.close();
      channel = null;
    }
  };
}

export function publishTripPassChange(refusal?: TripPassAccessRefusal): void {
  notifyTripPassChanges(refusal);
  try {
    if (channel) {
      channel.postMessage(refusal ?? null);
    } else if (typeof window !== "undefined" && typeof window.BroadcastChannel === "function") {
      const sender = new window.BroadcastChannel(CHANNEL);
      try { sender.postMessage(refusal ?? null); } finally { sender.close(); }
    }
  } catch { /* Other tabs can still refresh on focus or navigation. */ }
}

export function openTripDatabase(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 2);
    let blocked = false;
    request.onupgradeneeded = event => {
      const db = request.result;
      if (event.oldVersion === 0) db.createObjectStore(TRIP_STORE);
      if (event.oldVersion < 2) db.createObjectStore(AUTH_STORE);
    };
    request.onerror = () => reject(request.error);
    request.onblocked = () => {
      blocked = true;
      reject(new Error("Trip pass storage blocked"));
    };
    request.onsuccess = () => {
      const db = request.result;
      if (blocked) db.close();
      else {
        db.onversionchange = () => db.close();
        resolve(db);
      }
    };
  });
}

async function access<Result>(
  generation: string,
  current: () => boolean,
  mode: "readonly" | "readwrite",
  edit: (row: SessionRow | undefined) => Edit<Result>,
): Promise<Result> {
  if (!current()) throw new Error("Trip session changed");
  const db = await openTripDatabase();
  try {
    return await new Promise<Result>((resolve, reject) => {
      if (!current()) throw new Error("Trip session changed");
      const tx = mode === "readwrite"
        ? db.transaction(TRIP_STORE, mode, { durability: "strict" })
        : db.transaction(TRIP_STORE, mode);
      const store = tx.objectStore(TRIP_STORE);
      let result: Result;
      let changed = false;
      tx.onabort = () => reject(tx.error ?? new Error("Trip pass transaction aborted"));
      tx.oncomplete = () => {
        try {
          if (changed) publishTripPassChange();
          if (!current()) throw new Error("Trip session changed");
          resolve(result);
        } catch (error) { reject(error); }
      };
      const request = store.get(generation);
      request.onsuccess = () => {
        try {
          if (!current()) throw new Error("Trip session changed");
          const update = edit(request.result);
          result = update.result;
          if (update.row !== undefined) {
            store.put(update.row, generation);
            changed = update.notify !== false;
          }
        } catch (error) {
          tx.abort();
          reject(error);
        }
      };
    });
  } finally {
    db.close();
  }
}

function ownedRow(row: SessionRow | undefined, owner: TripPassOwner): OwnedRow | null {
  if (row === undefined) return { ownerId: owner.userId, trips: new Map(), closedRides: new Set() };
  if (row && typeof row === "object" && "ownerId" in row && row.ownerId === owner.userId &&
      row.trips instanceof Map && row.closedRides instanceof Set) return row;
  return null;
}

export function readTripRecords(owner: TripPassOwner, current: () => boolean): Promise<TripRecords | null> {
  return access(owner.generation, current, "readonly", row => ({ result: ownedRow(row, owner)?.trips ?? null }));
}

export function editTripRecords<Result>(
  owner: TripPassOwner,
  current: () => boolean,
  edit: (rows: TripRecords, closedRides: ReadonlySet<number>) => {
    result: Result;
    trips?: Map<number, TripPassRecord>;
    closedRides?: Set<number>;
    notify?: boolean;
  },
  denied: Result,
): Promise<Result> {
  return access(owner.generation, current, "readwrite", row => {
    const previous = ownedRow(row, owner);
    if (!previous) return { result: denied };
    const update = edit(previous.trips, previous.closedRides);
    if (!update.trips && !update.closedRides) return { result: update.result };
    return { result: update.result, notify: update.notify, row: { ownerId: owner.userId,
      trips: update.trips ?? previous.trips, closedRides: update.closedRides ?? previous.closedRides } };
  });
}

/** Previous credentials may reappear after a browser crash. The old generation stays closed. */
export function revokeTripPassGeneration(generation: string, current: () => boolean): undefined | Promise<void> {
  if (!generation || typeof indexedDB === "undefined") return;
  return access(generation, current, "readwrite", row => ({
    result: undefined,
    ...(row && "revoked" in row && row.revoked ? {} : { row: { revoked: true } }),
  }));
}
