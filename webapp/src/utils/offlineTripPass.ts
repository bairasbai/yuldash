import { API_BASE } from "../api/base";
import { getAccountSession, isAccountSession } from "../api/client";
import { reconcileSession } from "./sessionCredentials";
import { offlineStorageTrusted, reportStorageFailure } from "./storageHealth";
import { serverDate } from "./serverTime";
import { sameBoardingTimestamp } from "./boardingUndo";
import { IN_TRANSIT_MARKER_TTL_MS, inTransitHelpAvailable } from "./inTransitCancel";
import {
  acceptTripPassState, closeTripPass, newTripPassRecord, positiveTripId, tripPassExpiresAt, validTripPass,
  type TripPass, type TripPassOwner, type TripPassRecord, type TripPassSnapshot, type TripPassState,
} from "./tripPass";
import { editTripRecords, publishTripPassChange, readTripRecords } from "./tripPassStore";

const deniedCopies = new Set<string>();
const tripPassStoragePrefix = "yuldash.tripPass.";
const deniedCopyKey = (copyId: string) => tripPassStoragePrefix + "denied." + copyId;
const memoryAccessRefusals = new Map<string, string>();
const accessRefusalPrefix = (owner: TripPassOwner) =>
  tripPassStoragePrefix + "access." + JSON.stringify([API_BASE, owner.userId, owner.generation]) + ".";
const accessRefusalKey = (owner: TripPassOwner, bookingId: number) => accessRefusalPrefix(owner) + bookingId;

function currentOwner(owner: TripPassOwner): boolean {
  try { return offlineStorageTrusted() && isAccountSession(owner); } catch { return false; }
}

function closeCopy(record: Exclude<TripPassRecord, { status: "terminal" }>, revision: string = crypto.randomUUID()): TripPassRecord {
  // An already-started server read cannot replace this invalidated copy.
  return { ...record, revision, pass: undefined, clockCheckedAt: undefined };
}

function readAccessRefusal(owner: TripPassOwner, bookingId: number): string | undefined {
  const key = accessRefusalKey(owner, bookingId);
  const inMemory = memoryAccessRefusals.get(key);
  if (inMemory) return inMemory;
  try { return localStorage.getItem(key) ?? undefined; }
  catch { return undefined; }
}

function revokeRecord(previous: TripPassRecord | undefined, accessRevision: string): TripPassRecord {
  const record = previous?.status === "terminal" ? previous : closeCopy(previous ?? newTripPassRecord(), accessRevision);
  return { ...record, accessRevision };
}

function applyAccessRefusal(owner: TripPassOwner, bookingId: number, record: TripPassRecord | undefined) {
  const refusal = readAccessRefusal(owner, bookingId);
  // A later committed decision supersedes the fallback without erasing another tab's marker.
  return refusal && refusal !== record?.accessRevision && refusal !== record?.supersededAccessRefusal
    ? revokeRecord(record, refusal) : record;
}

function copyWasDenied(copyId: string): boolean {
  if (deniedCopies.has(copyId)) return true;
  try { return localStorage.getItem(deniedCopyKey(copyId)) === "1"; }
  catch { return true; }
}

function copyAllowed(
  pass: TripPass, clockCheckedAt: number | undefined, owner: TripPassOwner, bookingId: number, now = Date.now(),
): boolean {
  return validTripPass(pass, owner, bookingId, API_BASE, now) &&
    typeof clockCheckedAt === "number" && Number.isFinite(clockCheckedAt) &&
    clockCheckedAt >= pass.savedAt && now >= clockCheckedAt && !copyWasDenied(pass.copyId);
}

async function editSavedCopies<Result>(
  owner: TripPassOwner,
  current: () => boolean,
  edit: (
    rows: ReadonlyMap<number, TripPassRecord>, closedRides: ReadonlySet<number>, closedCopyIds: Set<string>,
  ) => { result: Result; trips?: Map<number, TripPassRecord>; notify?: boolean },
  denied: Result,
  knownClosedCopies: Iterable<string> = [],
): Promise<Result> {
  const closedCopyIds = new Set(knownClosedCopies);
  try {
    const result = await editTripRecords(owner, current, (rows, closedRides) => edit(rows, closedRides, closedCopyIds), denied);
    for (const id of closedCopyIds) {
      deniedCopies.delete(id);
      try { localStorage.removeItem(deniedCopyKey(id)); } catch { /* The main record is already closed. */ }
    }
    return result;
  } catch (error) {
    // Keep a veto on the exact copy even when IndexedDB could not save its removal.
    for (const id of closedCopyIds) {
      deniedCopies.add(id);
      try { localStorage.setItem(deniedCopyKey(id), "1"); } catch { /* Keep the in-memory veto and fence storage. */ }
    }
    if (closedCopyIds.size && currentOwner(owner)) reportStorageFailure();
    throw error;
  }
}

function checkCopy(
  record: TripPassRecord | undefined, owner: TripPassOwner, bookingId: number, now: number, closedCopyIds: Set<string>,
  rememberClock = false,
): TripPassRecord | undefined {
  if (!record || record.status === "terminal" || !record.pass) return record;
  if (!copyAllowed(record.pass, record.clockCheckedAt, owner, bookingId, now)) {
    if (typeof record.pass.copyId === "string" && record.pass.copyId) closedCopyIds.add(record.pass.copyId);
    return closeCopy(record);
  }
  return rememberClock && record.clockCheckedAt !== now ? { ...record, clockCheckedAt: now } : record;
}

function copyClosed(before: TripPassRecord | undefined, after: TripPassRecord | undefined): boolean {
  return !!before && before.status !== "terminal" && !!before.pass &&
    !!after && after.status !== "terminal" && !after.pass;
}

async function readClockCheckedTrips(
  owner: TripPassOwner, bookingId: number | undefined, rememberClock: boolean,
): Promise<ReadonlyMap<number, TripPassRecord> | null> {
  const rows = await readTripRecords(owner, () => currentOwner(owner));
  if (!rows) return null;
  const observedAt = Date.now();
  const rejected = new Map<number, string>();
  let mustWrite = false;
  for (const [id, record] of rows) {
    if ((bookingId !== undefined && id !== bookingId) || record.status === "terminal" || !record.pass) continue;
    if (!copyAllowed(record.pass, record.clockCheckedAt, owner, id, observedAt)) {
      if (typeof record.pass.copyId === "string" && record.pass.copyId) rejected.set(id, record.pass.copyId);
      mustWrite = true;
    } else if (rememberClock && observedAt !== record.clockCheckedAt) {
      mustWrite = true;
    }
  }
  if (!mustWrite) return rows;

  return editSavedCopies<ReadonlyMap<number, TripPassRecord> | null>(owner, () => currentOwner(owner), (currentRows, _, closedCopyIds) => {
    const now = Date.now();
    let trips: Map<number, TripPassRecord> | undefined;
    let notify = false;
    for (const [id, previous] of currentRows) {
      if (bookingId !== undefined && id !== bookingId) continue;
      if (previous.status === "terminal" || !previous.pass) continue;
      const copyId = previous.pass.copyId;
      const observed = rows.get(id);
      const sameObservedCopy = !!copyId && observed?.status !== "terminal" && observed?.pass?.copyId === copyId;
      const rolledBack = rememberClock && now < observedAt && sameObservedCopy;
      const reject = rolledBack || (rejected.has(id) && rejected.get(id) === copyId);
      if (reject) closedCopyIds.add(copyId);
      const checked = reject ? closeCopy(previous) : checkCopy(previous, owner, id, now, closedCopyIds, rememberClock);
      if (!checked || checked === previous) continue;
      trips ??= new Map(currentRows);
      trips.set(id, checked);
      notify ||= copyClosed(previous, checked);
    }
    return { result: trips ?? currentRows, trips, notify };
  }, null, rejected.values());
}

type RejectedCopy = readonly [bookingId: number, copyId: string];

async function closeObservedCopies(owner: TripPassOwner, rejected: readonly RejectedCopy[]): Promise<void> {
  await editSavedCopies(owner, () => currentOwner(owner), rows => {
    let trips: Map<number, TripPassRecord> | undefined;
    for (const [id, copyId] of rejected) {
      const current = rows.get(id);
      if (!current || current.status === "terminal" || current.pass?.copyId !== copyId) continue;
      trips ??= new Map(rows);
      const checked = applyAccessRefusal(owner, id, current);
      trips.set(id, checked && checked !== current ? checked : closeCopy(current));
    }
    return { result: undefined, trips };
  }, undefined, rejected.map(([, copyId]) => copyId));
}

async function change<Result>(
  owner: TripPassOwner, bookingId: number,
  update: (record: TripPassRecord | undefined, closedRides: ReadonlySet<number>) => { result: Result; record?: TripPassRecord },
  denied: Result,
  signal?: AbortSignal,
): Promise<Result> {
  if (!positiveTripId(bookingId) || !currentOwner(owner) || signal?.aborted) return denied;
  return editSavedCopies(owner, () => !signal?.aborted && currentOwner(owner), (rows, closedRides, closedCopyIds) => {
    const previous = rows.get(bookingId);
    const checked = checkCopy(applyAccessRefusal(owner, bookingId, previous), owner, bookingId, Date.now(), closedCopyIds);
    const { result, record = checked } = update(checked, closedRides);
    if (record === undefined || record === previous) return { result };
    const trips = new Map(rows);
    trips.set(bookingId, record);
    return { result, trips, notify: record !== checked || copyClosed(previous, record) };
  }, denied);
}

export async function readTripPassStamp(owner: TripPassOwner | null, bookingId: number) {
  if (!owner || !positiveTripId(bookingId) || !currentOwner(owner)) return;
  try {
    const rows = await readClockCheckedTrips(owner, bookingId, false);
    if (!rows || !currentOwner(owner)) return;
    const stored = rows.get(bookingId);
    const record = applyAccessRefusal(owner, bookingId, stored);
    if (record?.status === "terminal" || record?.cancellationKey) {
      return { revision: undefined, pauseRevision: null, accessRevision: record.accessRevision };
    }
    return { revision: record?.revision ?? null, pauseRevision: record?.pauseRevision ?? null,
      accessRevision: record?.accessRevision };
  } catch {
    const refusal = currentOwner(owner) ? readAccessRefusal(owner, bookingId) : undefined;
    if (refusal) return { revision: undefined, pauseRevision: null, accessRevision: refusal };
  }
}

export async function readTripPassRevision(owner: TripPassOwner | null, bookingId: number): Promise<string | null | undefined> {
  return (await readTripPassStamp(owner, bookingId))?.revision;
}

/** A server access refusal takes precedence over reads already started for this login. */
export async function revokeTripPassAccess(owner: TripPassOwner | null, bookingId: number): Promise<void> {
  if (!owner || !positiveTripId(bookingId) || !currentOwner(owner)) return;
  const accessRevision = crypto.randomUUID();
  try {
    await editSavedCopies(owner, () => currentOwner(owner), rows => {
      const record = revokeRecord(rows.get(bookingId), accessRevision);
      const supersededAccessRefusal = readAccessRefusal(owner, bookingId);
      const trips = new Map(rows).set(bookingId, { ...record, supersededAccessRefusal });
      return { result: undefined, trips, notify: false };
    }, undefined);
  } catch {
    if (!currentOwner(owner)) return;
    const key = accessRefusalKey(owner, bookingId);
    try {
      localStorage.setItem(key, accessRevision);
      memoryAccessRefusals.delete(key);
    } catch {
      memoryAccessRefusals.set(key, accessRevision);
      reportStorageFailure();
    }
  }
  publishTripPassChange({ ...owner, kind: "access-refused", bookingId, apiBase: API_BASE, accessRevision });
}

/** Data accepted from the authenticated details, role or action response only. */
export async function observeTripPass(
  owner: TripPassOwner | null, bookingId: number, state: TripPassState,
  observedRevision: string | null | undefined | { revision: string | null | undefined; accessRevision?: string },
  snapshot?: TripPassSnapshot, signal?: AbortSignal, pauseRevision: string | null = null,
): Promise<void> {
  if (!owner || state.status === "pending") return;
  const participantRead = typeof observedRevision === "object" && observedRevision !== null;
  const revision = participantRead ? observedRevision.revision : observedRevision;
  try {
    await change(owner, bookingId, (previous, closedRides) => {
      if (participantRead && previous?.accessRevision !== observedRevision.accessRevision) return { result: false };
      if (snapshot && closedRides.has(snapshot.rideId)) return { result: true, record: closeTripPass(previous) };
      const record = acceptTripPassState(previous, state, revision);
      if (!record || record.status === "terminal" || record.hidden || record.cancellationKey) {
        return { result: true, record };
      }
      const previousRevision = previous && previous.status !== "terminal" ? previous.revision : null;
      const currentRead = revision !== undefined && revision === previousRevision;
      const previousPauses = record.pausedMeetingPoints ?? [];
      const observedPauses = state.paused_points ?? [];
      const samePauseRevision = pauseRevision === (record.pauseRevision ?? null);
      const confirmsPauses = observedPauses.length > 0 && previousPauses.every(side => observedPauses.includes(side));
      const previousPass = record.pass;
      let pass = previousPass;
      if (currentRead && (samePauseRevision || confirmsPauses) && snapshot &&
          snapshot.bookingId === bookingId && record.status === state.status) {
        const matchingStage = record.status === "onboard"
          ? !record.onboardAt || sameBoardingTimestamp(record.onboardAt, state.onboard_at)
          : !record.undoId || (record.undoId === state.boarding_undo_confirmed_id &&
            sameBoardingTimestamp(record.undoAt, state.boarding_undo_onboard_at));
        const savedAt = Date.now();
        const boardingCode = record.status === "confirmed" && previousPass &&
          copyAllowed(previousPass, record.clockCheckedAt, owner, bookingId, savedAt) ? previousPass.boardingCode : "";
        const candidate = { ...snapshot, ownerId: owner.userId, sessionGeneration: owner.generation,
          apiBase: API_BASE, copyId: crypto.randomUUID(), boardingCode, savedAt };
        if (matchingStage && validTripPass(candidate, owner, bookingId, API_BASE)) pass = candidate;
      }
      if (pass === previousPass && observedPauses.length === 0) return { result: true, record };
      const pausedMeetingPoints = pass !== previousPass && samePauseRevision
        ? observedPauses
        : [...new Set([...previousPauses, ...observedPauses])];

      return { result: true, record: {
        ...record,
        rideId: pass?.rideId ?? record.rideId,
        // Every observed pause invalidates in-flight meeting directions, without invalidating the boarding code.
        pauseRevision: observedPauses.length ? crypto.randomUUID() : record.pauseRevision,
        pausedMeetingPoints,
        clockCheckedAt: pass !== previousPass ? pass?.savedAt : record.clockCheckedAt,
        pass: pass && pausedMeetingPoints.includes("pickup")
          ? { ...pass, pickup: "", savedMeeting: undefined }
          : pass,
      } };
    }, false, signal);
  } catch {
    if (!signal?.aborted && currentOwner(owner) &&
        (state.paused_points?.length || state.status === "onboard" || state.status === "cancelled" || state.status === "done")) {
      reportStorageFailure();
    }
  }
}

type TripPassListRevision = { revision: string | null; accessRevision?: string };

export async function readTripPassRevisions(owner: TripPassOwner | null): Promise<ReadonlyMap<number, TripPassListRevision> | null> {
  if (!owner || !currentOwner(owner)) return null;
  try {
    const rows = await readTripRecords(owner, () => currentOwner(owner));
    if (!rows) return null;
    const revisions = new Map<number, TripPassListRevision>();
    const ids = new Set(rows.keys());
    const refusalPrefix = accessRefusalPrefix(owner);
    const refusalKeys = new Set(memoryAccessRefusals.keys());
    try {
      for (let i = 0; i < localStorage.length; i++) {
        const key = localStorage.key(i);
        if (key?.startsWith(refusalPrefix)) refusalKeys.add(key);
      }
    } catch { /* IndexedDB still supplies the committed revisions. */ }
    for (const key of refusalKeys) {
      if (!key.startsWith(refusalPrefix)) continue;
      const id = Number(key.slice(refusalPrefix.length));
      if (positiveTripId(id)) ids.add(id);
    }
    for (const id of ids) {
      const record = applyAccessRefusal(owner, id, rows.get(id));
      if (record) revisions.set(id, {
        revision: record.status === "terminal" ? null : record.revision,
        accessRevision: record.accessRevision,
      });
    }
    return revisions;
  } catch {
    return null;
  }
}

export async function observeTripPassList(
  owner: TripPassOwner | null,
  bookings: ReadonlyArray<{ id: number } & TripPassState>,
  signal?: AbortSignal,
  revisions?: ReadonlyMap<number, TripPassListRevision> | null,
): Promise<void> {
  if (!owner || !currentOwner(owner) || signal?.aborted) return;
  const changes = bookings.filter(row => positiveTripId(row.id) &&
    (row.status === "done" || row.status === "cancelled" || row.status === "onboard"));
  if (!changes.length) return;
  try {
    await editTripRecords(owner, () => !signal?.aborted && currentOwner(owner), rows => {
      const trips = new Map(rows);
      let changed = false;
      for (const row of changes) {
        const stored = trips.get(row.id);
        const previous = applyAccessRefusal(owner, row.id, stored);
        const observed = revisions?.get(row.id);
        if (observed?.accessRevision !== previous?.accessRevision) continue;
        if (row.status === "onboard" && !sameBoardingTimestamp(row.onboard_at, row.onboard_at) &&
            (!revisions || (observed?.revision ?? null) !==
              (previous && previous.status !== "terminal" ? previous.revision : null))) continue;
        const record = acceptTripPassState(previous, row, revisions ? observed?.revision ?? null : undefined);
        if (record && record !== stored) {
          trips.set(row.id, record);
          changed = true;
        }
      }
      return { result: undefined, ...(changed && { trips }) };
    }, undefined);
  } catch {
    if (!signal?.aborted && currentOwner(owner)) reportStorageFailure();
  }
}

export async function saveTripPassCode(
  owner: TripPassOwner | null, bookingId: number, revision: string | null | undefined, code: string, signal?: AbortSignal,
): Promise<void> {
  if (!owner || revision === undefined || typeof code !== "string" || !code) return;
  try {
    await change(owner, bookingId, record => {
      if (record?.status !== "confirmed" || record.hidden || record.cancellationKey || record.revision !== revision ||
          !record.pass || !copyAllowed(record.pass, record.clockCheckedAt, owner, bookingId)) {
        return { result: false };
      }
      if (record.pass.boardingCode === code) return { result: true };
      return { result: true, record: { ...record, pass: { ...record.pass, boardingCode: code } } };
    }, false, signal);
  } catch { /* The online code is independent of saving a copy. */ }
}

export async function saveTripPassPayment(
  owner: TripPassOwner | null, bookingId: number, revision: string | null | undefined,
  payMethod: NonNullable<TripPass["payMethod"]>, price?: number | null,
): Promise<void> {
  if (!owner || revision === undefined) return;
  try {
    await change(owner, bookingId, record => {
      if (!record || record.status === "terminal" || record.hidden || record.cancellationKey || record.revision !== revision || !record.pass) {
        return { result: false };
      }
      const pass = { ...record.pass, payMethod, price: price ?? record.pass.price };
      return copyAllowed(pass, record.clockCheckedAt, owner, bookingId)
        ? { result: true, record: { ...record, pass } }
        : { result: false };
    }, false);
  } catch { /* Payment agreement was already returned by the server. */ }
}

/** Remove only this login's saved copy. Booking actions and terminal history retain their own state. */
export async function hideTripPass(owner: TripPassOwner, bookingId: number): Promise<boolean> {
  try {
    return await change(owner, bookingId, previous => {
      if (previous?.status === "terminal" || (previous?.hidden && !previous.pass)) return { result: true };
      return { result: true,
        record: { ...(previous ?? newTripPassRecord()), hidden: true, pass: undefined, clockCheckedAt: undefined } };
    }, false);
  } catch {
    return false;
  }
}

export function holdTripPassCancellation(owner: TripPassOwner, bookingId: number, key: string): Promise<"held" | "closed" | "blocked"> {
  return change<"held" | "closed" | "blocked">(owner, bookingId, previous => {
    if (previous?.status === "terminal" || previous?.cancellationKey === key) return { result: "held" };
    if (previous?.closedCancellationKeys?.has(key)) return { result: "closed" };
    if (previous?.cancellationKey) return { result: "blocked" };
    const record = previous ?? newTripPassRecord();
    return { result: "held", record: { ...record, pass: undefined, cancellationKey: key, revision: key } };
  }, "blocked");
}

export function releaseTripPassCancellation(owner: TripPassOwner, bookingId: number, key: string): Promise<boolean> {
  return change(owner, bookingId, previous => {
    if (previous?.status === "terminal" || previous?.closedCancellationKeys?.has(key)) return { result: true };
    const record = previous ?? newTripPassRecord();
    const closedCancellationKeys = new Set(record.closedCancellationKeys).add(key);
    if (record.cancellationKey && record.cancellationKey !== key) return { result: true, record: { ...record, closedCancellationKeys } };
    return { result: true, record: { ...record, closedCancellationKeys,
      pass: undefined, cancellationKey: undefined, revision: "closed:" + key } };
  }, false);
}

export function finishTripPass(owner: TripPassOwner, bookingId: number): Promise<boolean> {
  return change(owner, bookingId, previous => ({ result: true, record: closeTripPass(previous) }), false);
}

export async function finishTripPassRide(owner: TripPassOwner | null, rideId: number): Promise<void> {
  if (!owner || !positiveTripId(rideId) || !currentOwner(owner)) return;
  try {
    await editTripRecords(owner, () => currentOwner(owner), (rows, closedRides) => {
      if (closedRides.has(rideId)) return { result: undefined };
      const trips = new Map(rows);
      for (const [bookingId, record] of rows) {
        if (record.status !== "terminal" && record.rideId === rideId) trips.set(bookingId, closeTripPass(record));
      }
      return { result: undefined, trips, closedRides: new Set([...closedRides, rideId]) };
    }, undefined);
  } catch {
    if (currentOwner(owner)) reportStorageFailure();
  }
}

export type OfflineTripView = {
  generation: string;
  status: "confirmed" | "onboard" | "terminal" | "held" | "storage-unavailable";
  cancelledInTransit: boolean;
  expiresAt?: number;
  revision?: string | null;
  accessRevision?: string;
  pass: TripPass | null;
};

function visiblePass(record: TripPassRecord | undefined, owner: TripPassOwner, bookingId: number, now: number): TripPass | null {
  if (!record || record.status === "terminal" || record.hidden || record.cancellationKey || !record.pass) return null;
  const pass = { ...record.pass, pausedMeetingPoints: record.pausedMeetingPoints };
  if (!copyAllowed(pass, record.clockCheckedAt, owner, bookingId, now)) return null;
  return record.status === "onboard" ? { ...pass, boardingCode: "" } : pass;
}

export async function readOfflineTrip(bookingId: number): Promise<OfflineTripView | null> {
  const owner = getAccountSession();
  if (!positiveTripId(bookingId) || !owner || !currentOwner(owner)) return null;
  try {
    const rows = await readClockCheckedTrips(owner, bookingId, true);
    await reconcileSession();
    if (!rows || !currentOwner(owner)) return null;
    const stored = rows.get(bookingId);
    const record = applyAccessRefusal(owner, bookingId, stored);
    const cancelledAt = record?.status === "terminal" ? record.cancelledInTransitAt : undefined;
    const cancelledInTransit = inTransitHelpAvailable(cancelledAt);
    const now = Date.now();
    const pass = visiblePass(record, owner, bookingId, now);
    if (stored && stored.status !== "terminal" && stored.pass &&
        (stored !== record || !copyAllowed(stored.pass, stored.clockCheckedAt, owner, bookingId, now))) {
      await closeObservedCopies(owner, [[bookingId, stored.pass.copyId]]);
      if (!currentOwner(owner)) return null;
    }
    const expiresAt = cancelledInTransit && cancelledAt !== undefined ? cancelledAt + IN_TRANSIT_MARKER_TTL_MS + 1
      : pass ? tripPassExpiresAt(pass) : undefined;
    return { generation: owner.generation,
      status: record && record.status !== "terminal" && record.cancellationKey ? "held" : record?.status ?? "confirmed",
      cancelledInTransit,
      expiresAt,
      revision: record?.status === "terminal" ? undefined : record?.revision ?? null,
      accessRevision: record?.accessRevision,
      pass };
  } catch {
    return currentOwner(owner)
      ? { generation: owner.generation, status: "storage-unavailable", cancelledInTransit: false,
          accessRevision: readAccessRefusal(owner, bookingId), pass: null }
      : null;
  }
}

export type OfflineTripOption = Pick<TripPass, "bookingId" | "fromCity" | "toCity" | "departAt">;
export type OfflineTripOptions = { generation: string; trips: OfflineTripOption[]; expiresAt?: number };

/** The start screen gets only selection metadata from snapshots it can actually open. */
export async function listOfflineTripOptions(): Promise<OfflineTripOptions | null> {
  const owner = getAccountSession();
  if (!owner || !currentOwner(owner)) return null;
  try {
    const rows = await readClockCheckedTrips(owner, undefined, true);
    await reconcileSession();
    if (!rows || !currentOwner(owner)) return null;
    const trips: Array<OfflineTripOption & { savedAt: number }> = [];
    const rejected: RejectedCopy[] = [];
    const now = Date.now();
    let expiresAt: number | undefined;
    for (const [id, record] of rows) {
      if (!positiveTripId(id)) continue;
      if (applyAccessRefusal(owner, id, record) !== record) continue;
      if (record.status !== "terminal" && record.pass && !copyAllowed(record.pass, record.clockCheckedAt, owner, id, now)) {
        rejected.push([id, record.pass.copyId]);
        continue;
      }
      const pass = visiblePass(record, owner, id, now);
      if (!pass || !pass.fromCity.trim() || !pass.toCity.trim() || (pass.departAt && !serverDate(pass.departAt))) continue;
      const { bookingId, fromCity, toCity, departAt, savedAt } = pass;
      trips.push({ bookingId, fromCity, toCity, departAt, savedAt });
      const expiry = tripPassExpiresAt(pass);
      expiresAt = expiresAt === undefined ? expiry : Math.min(expiresAt, expiry);
    }
    if (rejected.length) {
      await closeObservedCopies(owner, rejected);
      // This read crossed a second storage boundary. Let the next read validate
      // the remaining copies against the clock and the current session again.
      return currentOwner(owner) ? { generation: owner.generation, trips: [] } : null;
    }
    trips.sort((a, b) => b.savedAt - a.savedAt || b.bookingId - a.bookingId);
    return { generation: owner.generation, expiresAt,
      trips: trips.map(({ bookingId, fromCity, toCity, departAt }) => ({ bookingId, fromCity, toCity, departAt })) };
  } catch {
    return null;
  }
}
