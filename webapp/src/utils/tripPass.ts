import type { BoardingUndoTerms, MeetingProposal } from "../api/bookings";
import { isConfirmedBoardingUndo, isNewBoardingUndo, isStaleBoardingAfterUndo, sameBoardingTimestamp } from "./boardingUndo";
import { serverDate } from "./serverTime";

export const TRIP_PASS_MAX_AGE_MS = 6 * 3_600_000;

export interface TripPassOwner {
  userId: number;
  generation: string;
}

/** Данные для встречи с машиной и пути. Хранятся только у текущего владельца брони. */
export interface TripPass {
  ownerId: number;
  sessionGeneration: string;
  apiBase: string;
  copyId: string;
  bookingId: number;
  rideId: number;
  fromCity: string;
  toCity: string;
  departAt: string;
  driverName: string;
  driverCar: string;
  driverPlate: string;
  driverPhone: string;
  boardingCode: string;
  pickup: string;
  savedMeeting?: { ru: string; ba: string };
  pausedMeetingPoints?: readonly MeetingProposal["kind"][];
  pickupStop?: string | null;
  dropoffStop?: string | null;
  rideHasStops?: boolean;
  price: number;
  seats: number;
  payMethod?: "cash" | "sbp" | "negotiate";
  savedAt: number;
}

export type TripPassSnapshot = Omit<TripPass,
  "ownerId" | "sessionGeneration" | "apiBase" | "copyId" | "boardingCode" | "savedAt" | "pausedMeetingPoints">;
export type TripPassState = BoardingUndoTerms & {
  status: "pending" | "confirmed" | "onboard" | "done" | "cancelled";
  role?: "driver" | "passenger";
  cancelled_in_transit?: boolean;
  cancelled_in_transit_at?: string | null;
  paused_points?: TripPass["pausedMeetingPoints"];
};
export type TripPassRecord = (
  | { status: "terminal"; cancelledInTransitAt?: number }
  | {
      status: "confirmed" | "onboard";
      rideId?: number;
      onboardAt?: string | null;
      undoAt?: string | null;
      undoId?: string | null;
      revision: string | null;
      cancellationKey?: string;
      closedCancellationKeys?: Set<string>;
      hidden?: true;
      pass?: TripPass;
      clockCheckedAt?: number;
      pausedMeetingPoints?: TripPass["pausedMeetingPoints"];
      pauseRevision?: string;
    }) & { accessRevision?: string; supersededAccessRefusal?: string };

export const newTripPassRecord = (): TripPassRecord & { status: "confirmed" } => ({
  status: "confirmed",
  revision: null,
});

export const positiveTripId = (value: unknown): value is number =>
  typeof value === "number" && Number.isSafeInteger(value) && value > 0;

export function tripPassExpiresAt(pass: TripPass): number {
  return pass.savedAt + TRIP_PASS_MAX_AGE_MS;
}

export function validTripPass(pass: TripPass, owner: TripPassOwner, bookingId: number, apiBase: string, now = Date.now()): boolean {
  return pass?.bookingId === bookingId && pass.ownerId === owner.userId && pass.sessionGeneration === owner.generation &&
    pass.apiBase === apiBase && typeof pass.copyId === "string" && !!pass.copyId &&
    Number.isFinite(pass.savedAt) && pass.savedAt > 0 && pass.savedAt <= now && now < tripPassExpiresAt(pass) &&
    Number.isFinite(pass.price) && pass.price >= 0 && positiveTripId(pass.seats) && positiveTripId(pass.rideId) &&
    [pass.fromCity, pass.toCity, pass.departAt, pass.driverName, pass.driverCar, pass.driverPlate,
      pass.driverPhone, pass.boardingCode, pass.pickup].every(value => typeof value === "string") &&
    (pass.savedMeeting === undefined ||
      (typeof pass.savedMeeting?.ru === "string" && typeof pass.savedMeeting?.ba === "string")) &&
    (pass.pausedMeetingPoints === undefined || (Array.isArray(pass.pausedMeetingPoints) &&
      pass.pausedMeetingPoints.every(side => side === "pickup" || side === "dropoff"))) &&
    (pass.payMethod === undefined || ["cash", "sbp", "negotiate"].includes(pass.payMethod)) &&
    [pass.pickupStop, pass.dropoffStop].every(value => value == null || typeof value === "string") &&
    (pass.rideHasStops === undefined || typeof pass.rideHasStops === "boolean");
}

/** Terminal history is permanent and has no snapshot. */
export function closeTripPass(previous: TripPassRecord | undefined, cancelledInTransitAt?: number): TripPassRecord {
  if (previous?.status === "terminal" && (previous.cancelledInTransitAt !== undefined || cancelledInTransitAt === undefined)) return previous;
  return { status: "terminal", ...(cancelledInTransitAt !== undefined && { cancelledInTransitAt }),
    ...(previous?.accessRevision && { accessRevision: previous.accessRevision }),
    ...(previous?.supersededAccessRefusal && { supersededAccessRefusal: previous.supersededAccessRefusal }) };
}

/** Change the stage and strip a used code in the same write. */
export function acceptTripPassState(
  previous: TripPassRecord | undefined,
  incoming: TripPassState,
  confirmedRevision: string | null | undefined,
): TripPassRecord | undefined {
  if (incoming.status === "done" || incoming.status === "cancelled") {
    const at = incoming.status === "cancelled" && incoming.role === "passenger" && incoming.cancelled_in_transit === true
      ? serverDate(incoming.cancelled_in_transit_at)?.getTime()
      : undefined;
    return closeTripPass(previous, at);
  }
  if (previous?.status === "terminal" || incoming.status === "pending") return previous;
  const current = previous ?? newTripPassRecord();
  const observed = { status: current.status, onboard_at: current.onboardAt,
    boarding_undo_onboard_at: current.undoAt, boarding_undo_confirmed_id: current.undoId };
  const unstampedBoarding = incoming.status === "onboard" && incoming.onboard_at == null &&
    current.status === "confirmed" && confirmedRevision !== undefined && confirmedRevision === current.revision;
  if (!unstampedBoarding && isStaleBoardingAfterUndo(observed, incoming)) return previous;
  if (incoming.status === "onboard") {
    const onboardAt = sameBoardingTimestamp(incoming.onboard_at, incoming.onboard_at) ? incoming.onboard_at : null;
    if (current.status === "onboard" && (current.onboardAt === onboardAt ||
        sameBoardingTimestamp(current.onboardAt, onboardAt))) return current;
    return { status: "onboard", onboardAt, rideId: current.rideId, revision: crypto.randomUUID(),
      accessRevision: current.accessRevision,
      supersededAccessRefusal: current.supersededAccessRefusal,
      hidden: current.hidden,
      cancellationKey: current.cancellationKey,
      closedCancellationKeys: current.closedCancellationKeys,
      pausedMeetingPoints: current.pausedMeetingPoints,
      pauseRevision: current.pauseRevision,
      clockCheckedAt: current.clockCheckedAt,
      pass: current.pass ? { ...current.pass, boardingCode: "" } : undefined };
  }
  if (confirmedRevision === undefined || confirmedRevision !== current.revision) return previous;
  if (current.status === "onboard") {
    if (!isConfirmedBoardingUndo(observed, incoming)) return current;
    return { status: "confirmed", rideId: current.rideId, undoAt: incoming.boarding_undo_onboard_at,
      undoId: incoming.boarding_undo_confirmed_id, revision: crypto.randomUUID(),
      accessRevision: current.accessRevision,
      supersededAccessRefusal: current.supersededAccessRefusal,
      hidden: current.hidden,
      cancellationKey: current.cancellationKey,
      closedCancellationKeys: current.closedCancellationKeys,
      pausedMeetingPoints: current.pausedMeetingPoints,
      pauseRevision: current.pauseRevision,
      clockCheckedAt: current.clockCheckedAt,
      pass: current.pass ? { ...current.pass, boardingCode: "" } : undefined };
  }
  if (isNewBoardingUndo(observed, incoming)) {
    return { ...current, undoAt: incoming.boarding_undo_onboard_at, undoId: incoming.boarding_undo_confirmed_id,
      revision: crypto.randomUUID(), pass: current.pass ? { ...current.pass, boardingCode: "" } : undefined };
  }
  return current;
}
