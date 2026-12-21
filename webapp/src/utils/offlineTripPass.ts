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
import { editTripRecords, readTripRecords } from "./tripPassStore";

function currentOwner(owner: TripPassOwner): boolean {
  try { return offlineStorageTrusted() && isAccountSession(owner); } catch { return false; }
}

async function change<Result>(
  owner: TripPassOwner, bookingId: number,
  update: (record: TripPassRecord | undefined, closedRides: ReadonlySet<number>) => { result: Result; record?: TripPassRecord },
  denied: Result,
  signal?: AbortSignal,
): Promise<Result> {
  if (!positiveTripId(bookingId) || !currentOwner(owner) || signal?.aborted) return denied;
  return editTripRecords(owner, () => !signal?.aborted && currentOwner(owner), (rows, closedRides) => {
    const previous = rows.get(bookingId);
    const { result, record } = update(previous, closedRides);
    if (record === undefined || record === previous) return { result };
    const trips = new Map(rows);
    trips.set(bookingId, record);
    return { result, trips };
  }, denied);
}

export async function readTripPassStamp(owner: TripPassOwner | null, bookingId: number) {
  if (!owner || !positiveTripId(bookingId) || !currentOwner(owner)) return;
  try {
    const rows = await readTripRecords(owner, () => currentOwner(owner));
    if (!rows || !currentOwner(owner)) return;
    const record = rows.get(bookingId);
    if (record?.status === "terminal" || record?.cancellationKey) return;
    return { revision: record?.revision ?? null, pauseRevision: record?.pauseRevision ?? null };
  } catch {
    return undefined;
  }
}

export async function readTripPassRevision(owner: TripPassOwner | null, bookingId: number): Promise<string | null | undefined> {
  return (await readTripPassStamp(owner, bookingId))?.revision;
}

/** Data accepted from the authenticated details, role or action response only. */
export async function observeTripPass(
  owner: TripPassOwner | null, bookingId: number, state: TripPassState,
  revision: string | null | undefined, snapshot?: TripPassSnapshot, signal?: AbortSignal, pauseRevision: string | null = null,
): Promise<void> {
  if (!owner || state.status === "pending") return;
  try {
    await change(owner, bookingId, (previous, closedRides) => {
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
          validTripPass(previousPass, owner, bookingId, savedAt) ? previousPass.boardingCode : "";
        const candidate = { ...snapshot, ownerId: owner.userId, sessionGeneration: owner.generation, boardingCode, savedAt };
        if (matchingStage && validTripPass(candidate, owner, bookingId)) pass = candidate;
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

export async function readTripPassRevisions(owner: TripPassOwner | null): Promise<ReadonlyMap<number, string | null> | null> {
  if (!owner || !currentOwner(owner)) return null;
  try {
    const rows = await readTripRecords(owner, () => currentOwner(owner));
    if (!rows) return null;
    const revisions = new Map<number, string | null>();
    for (const [id, record] of rows) {
      if (record.status !== "terminal") revisions.set(id, record.revision);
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
  revisions?: ReadonlyMap<number, string | null> | null,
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
        const previous = trips.get(row.id);
        if (row.status === "onboard" && !sameBoardingTimestamp(row.onboard_at, row.onboard_at) &&
            (!revisions || (revisions.get(row.id) ?? null) !==
              (previous && previous.status !== "terminal" ? previous.revision : null))) continue;
        const record = acceptTripPassState(previous, row, revisions ? revisions.get(row.id) ?? null : undefined);
        if (record && record !== previous) {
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
          !record.pass || !validTripPass(record.pass, owner, bookingId)) {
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
      return validTripPass(pass, owner, bookingId)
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
      return { result: true, record: { ...(previous ?? newTripPassRecord()), hidden: true, pass: undefined } };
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
  pass: TripPass | null;
};

function visiblePass(record: TripPassRecord | undefined, owner: TripPassOwner, bookingId: number): TripPass | null {
  if (!record || record.status === "terminal" || record.hidden || record.cancellationKey || !record.pass) return null;
  const pass = { ...record.pass, pausedMeetingPoints: record.pausedMeetingPoints };
  if (!validTripPass(pass, owner, bookingId)) return null;
  return record.status === "onboard" ? { ...pass, boardingCode: "" } : pass;
}

export async function readOfflineTrip(bookingId: number): Promise<OfflineTripView | null> {
  const owner = getAccountSession();
  if (!positiveTripId(bookingId) || !owner || !currentOwner(owner)) return null;
  try {
    const rows = await readTripRecords(owner, () => currentOwner(owner));
    await reconcileSession();
    if (!rows || !currentOwner(owner)) return null;
    const record = rows.get(bookingId);
    const cancelledAt = record?.status === "terminal" ? record.cancelledInTransitAt : undefined;
    const cancelledInTransit = inTransitHelpAvailable(cancelledAt);
    const pass = visiblePass(record, owner, bookingId);
    const expiresAt = cancelledInTransit && cancelledAt !== undefined ? cancelledAt + IN_TRANSIT_MARKER_TTL_MS + 1
      : pass ? tripPassExpiresAt(pass) : undefined;
    return { generation: owner.generation,
      status: record && record.status !== "terminal" && record.cancellationKey ? "held" : record?.status ?? "confirmed",
      cancelledInTransit,
      expiresAt,
      revision: record?.status === "terminal" ? undefined : record?.revision ?? null,
      pass };
  } catch {
    return currentOwner(owner)
      ? { generation: owner.generation, status: "storage-unavailable", cancelledInTransit: false, pass: null }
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
    const rows = await readTripRecords(owner, () => currentOwner(owner));
    await reconcileSession();
    if (!rows || !currentOwner(owner)) return null;
    const trips: Array<OfflineTripOption & { savedAt: number }> = [];
    let expiresAt: number | undefined;
    for (const [id, record] of rows) {
      if (!positiveTripId(id)) continue;
      const pass = visiblePass(record, owner, id);
      if (!pass || !pass.fromCity.trim() || !pass.toCity.trim() || (pass.departAt && !serverDate(pass.departAt))) continue;
      const { bookingId, fromCity, toCity, departAt, savedAt } = pass;
      trips.push({ bookingId, fromCity, toCity, departAt, savedAt });
      const expiry = tripPassExpiresAt(pass);
      expiresAt = expiresAt === undefined ? expiry : Math.min(expiresAt, expiry);
    }
    trips.sort((a, b) => b.savedAt - a.savedAt || b.bookingId - a.bookingId);
    return { generation: owner.generation, expiresAt,
      trips: trips.map(({ bookingId, fromCity, toCity, departAt }) => ({ bookingId, fromCity, toCity, departAt })) };
  } catch {
    return null;
  }
}
