import { ApiError, apiCommand } from "./client";
import { readBaggageSurchargeCapability } from "./baggageFareAgreement";
import { CANCEL_REASONS, type BookingDetails, type BookingRow, type CancelReason } from "./bookings";
import type { DetourKind } from "./bookingDetour";
import { PROMISED_CHILD_RESTRAINT_MISSING, validChildRestraintVersion } from "../utils/childRestraint";
import { driverStep, emitDriverAction } from "../utils/driverActions";
import { commandFingerprint } from "../utils/commandFingerprint";
import { finishTripPass, holdTripPassCancellation, releaseTripPassCancellation } from "../utils/offlineTripPass";
import {
  isCurrentBookingOwner, isPassengerBookingDecision, readDriverDecisions, readDriverStageCommands, relatedCommandBlocks,
  reserveDriverDecision, resolveDriverDecision, type ChildRestraintAcknowledgement,
  type BookingCommandOwner, type BookingDecision, type BookingDecisionAction, type DriverBookingDecisionAction,
} from "../utils/bookingCommandStore";

const RETRY_WINDOW = 24 * 60 * 60 * 1000;
const statuses = ["pending", "confirmed", "onboard", "done", "cancelled"];
const passengerCancellation = (action: BookingDecisionAction) => action === "passenger_cancel" || action === "passenger_cancel_shortfall";
const scopeOf = (action: BookingDecisionAction) => action === "confirm" || action === "confirm_assisted" ||
  action === "confirm_baggage_surcharge" || action === "confirm_child_restraint" ? "booking.confirm"
  : action === "passenger_cancel_shortfall" ? "booking.detour_shortfall_cancel"
  : action === "passenger_shortfall_junction" ? "booking.detour_shortfall_junction" : "booking.cancel";
const termsPattern = /^[a-f0-9]{64}$/;
type DecisionBookingRow = BookingRow & { declined?: boolean; cancel_reason?: string; meeting_version?: number };
type BookingState = Pick<DecisionBookingRow, "id" | "status" | "declined" | "contact_then_cancel" | "meeting_version">;
export type PassengerCancellationReason = CancelReason | typeof PROMISED_CHILD_RESTRAINT_MISSING;
export type PassengerCancellationStatus = "pending" | "confirmed";
export interface PassengerCancellationTerms {
  owner: BookingCommandOwner;
  bookingId: number;
  status: PassengerCancellationStatus;
  consequence: "early" | "late" | "driver_departed" | "no_penalty";
  termsKey: string;
  promisedChildRestraintMeetingVersion?: number;
}

export interface ShortfallJunctionTerms {
  owner: BookingCommandOwner;
  bookingId: number;
  stop: string;
  side: DetourKind;
  sideExplicit?: true;
  meetingVersion: number;
  termsKey: string;
}

export type BookingDecisionOutcome = (
  | { state: "applied"; booking: BookingState | null; promisedChildRestraintRefusal?: true }
  | { state: "unseen" | "rejected" | "closed_no_effect"; original?: ApiError; rejectionCode?: string }
) & { junctionDetails?: BookingDetails | null };

export class BookingDecisionProblem extends Error {
  constructor(readonly kind: "pending" | "expired" | "changed" | "stale" | "storage" | "unsupported",
    readonly original?: ApiError) { super(kind); }
}

function bookingState(row: DecisionBookingRow, decision: BookingDecision, owner: BookingCommandOwner): BookingState {
  const passenger = isPassengerBookingDecision(decision.action);
  if (row.id !== decision.bookingId || !Number.isSafeInteger(row.passenger_id) || row.passenger_id <= 0 ||
      (row.passenger_id === owner.userId) !== passenger || !Number.isSafeInteger(row.ride_id) || row.ride_id <= 0 ||
      !statuses.includes(row.status)) throw new Error("Unexpected booking decision result");
  if (decision.action === "passenger_cancel_shortfall" && (row.status !== "cancelled" || row.cancel_reason !== "detour_shortfall")) {
    throw new Error("Unexpected shortfall cancellation result");
  }
  if (decision.action === "confirm_baggage_surcharge" && row.baggage_surcharge_requested !== true) {
    throw new Error("Unexpected baggage confirmation result");
  }
  return { id: row.id, status: row.status, declined: row.declined,
    ...(decision.action === "passenger_shortfall_junction" ? { meeting_version: row.meeting_version } : {}),
    ...(passenger ? { contact_then_cancel: decision.action === "passenger_cancel_shortfall" ? false : row.contact_then_cancel === true } : {}) };
}

function requestBody(decision: Pick<BookingDecision,
  "action" | "termsKey" | "reason" | "side" | "meetingVersion" | "childRestraintAcknowledgement">) {
  if (decision.action === "confirm") return undefined;
  if (decision.action === "confirm_assisted") return { boarding_assistance_seen: true };
  if (decision.action === "confirm_child_restraint") {
    const acknowledgement = decision.childRestraintAcknowledgement;
    if (!validChildRestraintVersion(acknowledgement?.termsVersion) ||
        typeof acknowledgement?.boardingAssistance !== "boolean") throw new BookingDecisionProblem("storage");
    return {
      child_restraint_confirmed: true, expected_terms_version: acknowledgement.termsVersion,
      ...(acknowledgement.boardingAssistance && { boarding_assistance_seen: true }),
    };
  }
  if (decision.action === "child_restraint_refusal") {
    if (!validChildRestraintVersion(decision.meetingVersion)) throw new BookingDecisionProblem("storage");
    return { reason: PROMISED_CHILD_RESTRAINT_MISSING, expected_meet_version: decision.meetingVersion };
  }
  if (!decision.termsKey || !termsPattern.test(decision.termsKey)) throw new BookingDecisionProblem("storage");
  if (decision.action === "confirm_baggage_surcharge") return { version: decision.termsKey, capacity_confirmed: true };
  if (decision.action === "passenger_shortfall_junction") {
    const side = decision.side;
    if (side !== undefined && side !== "pickup" && side !== "dropoff") throw new BookingDecisionProblem("storage");
    return { terms_key: decision.termsKey, ...(side === undefined ? {} : { side }) };
  }
  if (decision.action === "passenger_cancel_shortfall") {
    return { terms_key: decision.termsKey };
  }
  const reason = decision.action === "passenger_cancel" ? decision.reason : "";
  if (reason === PROMISED_CHILD_RESTRAINT_MISSING) {
    if (!validChildRestraintVersion(decision.meetingVersion)) throw new BookingDecisionProblem("storage");
    return { reason, expected_terms_key: decision.termsKey, expected_meet_version: decision.meetingVersion };
  }
  if (reason !== "" && !CANCEL_REASONS.some(option => option.code === reason)) throw new BookingDecisionProblem("storage");
  return { reason, expected_terms_key: decision.termsKey };
}

async function readJunctionDetails(
  owner: BookingCommandOwner, decision: BookingDecision, result: BookingDecisionOutcome, signal: AbortSignal,
): Promise<BookingDetails | null> {
  try {
    const details = await apiCommand<BookingDetails>(`/bookings/${decision.bookingId}/details`, owner, { method: "GET", signal });
    if (details.booking_id !== decision.bookingId || details.role !== "passenger" || !statuses.includes(details.status)) {
      throw new BookingDecisionProblem("changed");
    }
    if (result.state === "applied" && result.booking && ["confirmed", "onboard"].includes(result.booking.status)) {
      const version = result.booking.meeting_version;
      if (typeof version !== "number" || !Number.isSafeInteger(version) || version < 1 ||
          typeof details.meeting_version !== "number" || !Number.isSafeInteger(details.meeting_version) || details.meeting_version < version) {
        throw new BookingDecisionProblem("pending");
      }
    }
    return details;
  } catch (error) {
    if (error instanceof ApiError && (error.status === 403 || error.status === 404)) return null;
    throw error;
  }
}

async function settleDecision(
  owner: BookingCommandOwner, decision: BookingDecision, result: BookingDecisionOutcome, signal: AbortSignal,
): Promise<BookingDecisionOutcome> {
  if (!isCurrentBookingOwner(owner)) throw new BookingDecisionProblem("stale");
  try {
    if (decision.action === "passenger_shortfall_junction" && result.state !== "unseen") {
      const junctionDetails = await readJunctionDetails(owner, decision, result, signal);
      signal.throwIfAborted();
      if (!isCurrentBookingOwner(owner)) throw new BookingDecisionProblem("stale");
      if (!await releaseTripPassCancellation(owner, decision.bookingId, decision.key)) throw new BookingDecisionProblem("storage");
      result = { ...result, junctionDetails };
    } else if (result.state === "applied" && (result.booking?.status === "done" || result.booking?.status === "cancelled" ||
        (passengerCancellation(decision.action) && result.booking === null))) {
      if (!await finishTripPass(owner, decision.bookingId)) throw new BookingDecisionProblem("storage");
    } else if ((passengerCancellation(decision.action) || decision.action === "child_restraint_refusal") &&
        (result.state === "rejected" || result.state === "closed_no_effect")) {
      if (!await releaseTripPassCancellation(owner, decision.bookingId, decision.key)) throw new BookingDecisionProblem("storage");
    }
  } catch (error) {
    if (!isCurrentBookingOwner(owner)) throw new BookingDecisionProblem("stale");
    if (error instanceof BookingDecisionProblem) throw error;
    throw new BookingDecisionProblem("storage");
  }
  if (!await resolveDriverDecision(owner, decision, result.state === "unseen" ? "unknown" : result.state)) {
    throw new BookingDecisionProblem("stale");
  }
  if (result.state === "applied" && decision.action === "passenger_cancel" &&
      decision.reason === PROMISED_CHILD_RESTRAINT_MISSING) return { ...result, promisedChildRestraintRefusal: true };
  return result;
}

export async function checkDriverDecision(
  owner: BookingCommandOwner, decision: BookingDecision, close: boolean, signal: AbortSignal,
): Promise<BookingDecisionOutcome> {
  const existing = (await readDriverDecisions(owner)).find(row => row.bookingId === decision.bookingId);
  if (existing?.key !== decision.key || (close && existing.state !== "unknown")) throw new BookingDecisionProblem("stale");
  const scope = scopeOf(existing.action);
  const path = "/command-intents/" + encodeURIComponent(existing.key);
  const view = await apiCommand<{
    state: string; scope: string | null; ref_kind: string | null; ref_id: number | null;
    result_code: string | null; current: DecisionBookingRow | null;
    target_id?: number; payload_hash?: string;
  }>(path + (close ? "/close" : ""), owner, close ? {
    method: "POST", signal,
    body: JSON.stringify({ scope, target_id: existing.bookingId, payload_hash: existing.hash }),
  } : { method: "GET", signal });

  let result: BookingDecisionOutcome;
  if (view.state === "unseen" && !close && view.scope === null && view.current === null && view.ref_id === null) {
    result = { state: "unseen" };
  } else {
    if (view.scope !== scope) throw new Error("Unexpected driver decision scope");
    if (existing.action === "passenger_shortfall_junction" &&
        (view.target_id !== existing.bookingId || view.payload_hash !== existing.hash)) {
      throw new BookingDecisionProblem("stale");
    }
    if (view.state === "applied" && view.ref_kind === "booking" && view.ref_id === decision.bookingId) {
      if (view.current === null && view.result_code !== "idempotency_result_gone") throw new Error("Missing driver decision result");
      result = { state: "applied", booking: view.current === null ? null : bookingState(view.current, existing, owner) };
    } else if ((view.state === "rejected" || view.state === "closed_no_effect") &&
        view.ref_id === null && view.ref_kind === null && view.current === null) {
      result = view.state === "rejected" && view.result_code
        ? { state: view.state, rejectionCode: view.result_code } : { state: view.state };
    } else throw new Error("Unexpected driver decision receipt");
  }
  const settled = await settleDecision(owner, existing, result, signal);
  if (existing.action === "child_restraint_refusal" && settled.state === "applied" && settled.booking?.status === "cancelled") {
    emitDriverAction(existing.bookingId, true);
  }
  return settled;
}

async function sendDecision(
  owner: BookingCommandOwner, decision: BookingDecision, signal: AbortSignal,
): Promise<BookingDecisionOutcome> {
  const driverRefusal = decision.action === "child_restraint_refusal";
  if (driverRefusal && relatedCommandBlocks(await readDriverStageCommands(owner), decision.bookingId, "stages")) {
    throw new BookingDecisionProblem("pending");
  }
  const snap = await commandFingerprint(scopeOf(decision.action), decision.bookingId, requestBody(decision));
  if (snap.payloadHash !== decision.hash) throw new BookingDecisionProblem("storage");
  if (driverRefusal || isPassengerBookingDecision(decision.action)) {
    signal.throwIfAborted();
    const hold = await holdTripPassCancellation(owner, decision.bookingId, decision.key).catch(() => "blocked");
    if (hold === "closed" || !isCurrentBookingOwner(owner)) throw new BookingDecisionProblem("stale");
    if (hold !== "held") throw new BookingDecisionProblem("storage");
    signal.throwIfAborted();
  }
  const endpoint = decision.action === "confirm_child_restraint" ? "confirm-child-restraint"
    : decision.action === "confirm_baggage_surcharge" ? "confirm-baggage-surcharge"
    : decision.action === "confirm_assisted" ? "confirm-boarding-assistance"
    : decision.action === "confirm" ? "confirm" : decision.action === "passenger_cancel_shortfall" ? "cancel-detour-shortfall"
    : decision.action === "passenger_shortfall_junction" ? "choose-detour-shortfall-junction" : "cancel";
  const path = "/bookings/" + decision.bookingId + "/commands/v1/" + endpoint;
  let booking: BookingState;
  try {
    const send = async () => bookingState(await apiCommand<DecisionBookingRow>(path, owner, {
      method: "POST", signal, body: snap.wireBody, key: decision.key,
      oneShot: decision.action === "confirm_baggage_surcharge" || decision.action === "passenger_cancel_shortfall" ||
        decision.action === "passenger_shortfall_junction",
    }), decision, owner);
    booking = driverRefusal ? await driverStep(decision.bookingId, true, send) : await send();
  } catch (error) {
    if (signal.aborted) throw error;
    const refusal = error instanceof ApiError ? error : undefined;
    if (refusal && refusal.status >= 400 && refusal.status < 500 && ![401, 404, 405, 408, 429].includes(refusal.status)) {
      const checked = await checkDriverDecision(owner, decision, false, signal).catch(() => undefined);
      if (checked?.state === "applied") return checked;
      if (checked && checked.state !== "unseen") return { ...checked, original: refusal };
    }
    throw new BookingDecisionProblem("pending", refusal);
  }
  if (decision.action === "passenger_shortfall_junction") return checkDriverDecision(owner, decision, false, signal);
  return settleDecision(owner, decision, { state: "applied", booking }, signal);
}

export async function repeatDriverDecision(
  owner: BookingCommandOwner, decision: BookingDecision, signal: AbortSignal,
): Promise<BookingDecisionOutcome> {
  const saved = (await readDriverDecisions(owner)).find(row => row.bookingId === decision.bookingId);
  if (!saved || saved.key !== decision.key || saved.state !== "unknown") throw new BookingDecisionProblem("stale");
  const age = Date.now() - saved.createdAt;
  if (age < 0 || age >= RETRY_WINDOW) throw new BookingDecisionProblem("expired");
  return sendDecision(owner, saved, signal);
}

export async function decideDriverBooking(
  owner: BookingCommandOwner, bookingId: number, action: DriverBookingDecisionAction, signal: AbortSignal,
  details?: string | ChildRestraintAcknowledgement,
): Promise<BookingDecisionOutcome> {
  if (!Number.isSafeInteger(bookingId) || bookingId <= 0) throw new BookingDecisionProblem("storage");
  const saved = (await readDriverDecisions(owner)).find(row => row.bookingId === bookingId);
  if (saved && isPassengerBookingDecision(saved.action)) throw new BookingDecisionProblem("changed");
  if (saved?.state === "unknown" || (saved?.state === "applied" &&
      (action !== "child_restraint_refusal" || saved.action === action))) {
    return checkDriverDecision(owner, saved, false, signal);
  }

  let termsKey: string | undefined;
  let meetingVersion: number | undefined;
  let childRestraintAcknowledgement: ChildRestraintAcknowledgement | undefined;
  if (action === "confirm_child_restraint") {
    if (!details || typeof details === "string") throw new BookingDecisionProblem("changed");
    childRestraintAcknowledgement = details;
  } else if (action === "confirm_baggage_surcharge") {
    const baggageVersion = typeof details === "string" ? details : undefined;
    if (baggageVersion === undefined || !termsPattern.test(baggageVersion)) throw new BookingDecisionProblem("changed");
    if (!await readBaggageSurchargeCapability(owner, signal)) throw new BookingDecisionProblem("unsupported");
    termsKey = baggageVersion;
  } else if (action === "decline" || action === "child_restraint_refusal") {
    const actor = await apiCommand<{ role: string }>(
      "/bookings/" + bookingId + "/role", owner, { method: "GET", signal },
    );
    if (actor.role !== "driver") throw new BookingDecisionProblem("changed");
    const preview = await apiCommand<{
      booking_status: string; terms_key: string; child_restraint_refusal_available?: boolean; meeting_version?: number;
    }>(
      "/bookings/" + bookingId + "/cancel-preview", owner, { method: "GET", signal },
    );
    if (action === "child_restraint_refusal") {
      if (preview.booking_status !== "confirmed" || preview.child_restraint_refusal_available !== true ||
          !validChildRestraintVersion(preview.meeting_version)) throw new BookingDecisionProblem("changed");
      meetingVersion = preview.meeting_version;
    } else {
      if (preview.booking_status !== "pending") throw new BookingDecisionProblem("changed");
      termsKey = preview.terms_key;
    }
  }
  const restraint = { meetingVersion, childRestraintAcknowledgement };
  const snap = await commandFingerprint(scopeOf(action), bookingId, requestBody({ action, termsKey, ...restraint }));
  const decision = await reserveDriverDecision(owner, bookingId, action, snap.payloadHash, saved?.key, termsKey,
    undefined, undefined, restraint);
  if (!decision) throw new BookingDecisionProblem("stale");
  return sendDecision(owner, decision, signal);
}

export async function previewShortfallJunction(
  owner: BookingCommandOwner, bookingId: number, signal: AbortSignal, side?: DetourKind,
): Promise<ShortfallJunctionTerms | null> {
  if (!Number.isSafeInteger(bookingId) || bookingId <= 0) throw new BookingDecisionProblem("storage");
  const path = `/bookings/${bookingId}/detour/shortfall/junction-preview` + (side === undefined ? "" : `?side=${side}`);
  try {
    const preview = await apiCommand<{ stop?: unknown; side?: unknown; meeting_version?: unknown; terms_key?: unknown }>(
      path, owner, { method: "GET", signal },
    );
    if (!("terms_key" in preview)) return null;
    if (typeof preview.stop !== "string" || !preview.stop.trim() || preview.stop.length > 160 ||
        (preview.side !== "pickup" && preview.side !== "dropoff") || (side !== undefined && preview.side !== side) ||
        typeof preview.meeting_version !== "number" || !Number.isSafeInteger(preview.meeting_version) || preview.meeting_version < 0 ||
        typeof preview.terms_key !== "string" || !termsPattern.test(preview.terms_key)) throw new BookingDecisionProblem("storage");
    return { owner, bookingId, stop: preview.stop, side: preview.side, meetingVersion: preview.meeting_version, termsKey: preview.terms_key,
      ...(side === undefined ? {} : { sideExplicit: true }) };
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.code === "detour_shortfall_junction_unavailable")) return null;
    throw error;
  }
}

export async function chooseShortfallJunction(
  owner: BookingCommandOwner, terms: ShortfallJunctionTerms, signal: AbortSignal,
): Promise<BookingDecisionOutcome> {
  if (terms.owner.namespace !== owner.namespace || terms.owner.generation !== owner.generation || terms.owner.userId !== owner.userId) {
    throw new BookingDecisionProblem("stale");
  }
  const { bookingId, termsKey } = terms;
  const side = terms.sideExplicit ? terms.side : undefined;
  const saved = (await readDriverDecisions(owner)).find(row => row.bookingId === bookingId);
  if (saved?.state === "unknown") throw new BookingDecisionProblem("pending");
  const action = "passenger_shortfall_junction";
  const fingerprint = await commandFingerprint(scopeOf(action), bookingId, requestBody({ action, termsKey, side }));
  signal.throwIfAborted();
  const decision = await reserveDriverDecision(owner, bookingId, action, fingerprint.payloadHash, saved?.key, termsKey, undefined, side);
  if (!decision) throw new BookingDecisionProblem("stale");
  return sendDecision(owner, decision, signal);
}

export async function preparePassengerCancellation(
  owner: BookingCommandOwner, bookingId: number, status: PassengerCancellationStatus, signal: AbortSignal,
  shortfall = false,
): Promise<PassengerCancellationTerms> {
  if (!Number.isSafeInteger(bookingId) || bookingId <= 0) throw new BookingDecisionProblem("storage");
  const saved = (await readDriverDecisions(owner)).find(row => row.bookingId === bookingId);
  if (saved?.state === "unknown") throw new BookingDecisionProblem("pending");
  const path = "/bookings/" + bookingId;
  const actor = await apiCommand<{ role: string }>(path + "/role", owner, { method: "GET", signal });
  if (actor.role !== "passenger") throw new BookingDecisionProblem("changed");
  if (shortfall) {
    if (status !== "confirmed") throw new BookingDecisionProblem("changed");
    const preview = await apiCommand<{ consequence: string; terms_key: string }>(
      path + "/detour/shortfall/cancel-preview", owner, { method: "GET", signal },
    );
    if (preview.consequence !== "no_penalty") throw new BookingDecisionProblem("changed");
    if (typeof preview.terms_key !== "string" || !termsPattern.test(preview.terms_key)) throw new BookingDecisionProblem("storage");
    return { owner, bookingId, status, consequence: "no_penalty", termsKey: preview.terms_key };
  }
  const preview = await apiCommand<{
    booking_status: string; consequence: string; terms_key: string;
    promised_child_restraint_refusal_available?: boolean; meeting_version?: number;
  }>(
    path + "/cancel-preview", owner, { method: "GET", signal },
  );
  const { consequence } = preview;
  if (preview.booking_status !== status || (consequence !== "early" && consequence !== "late" && consequence !== "driver_departed")) {
    throw new BookingDecisionProblem("changed");
  }
  if (!termsPattern.test(preview.terms_key)) throw new BookingDecisionProblem("storage");
  const meetingVersion = preview.meeting_version;
  const promisedChildRestraintMeetingVersion = status === "confirmed" &&
    preview.promised_child_restraint_refusal_available === true && validChildRestraintVersion(meetingVersion)
    ? meetingVersion : undefined;
  return { owner, bookingId, status, consequence, termsKey: preview.terms_key, promisedChildRestraintMeetingVersion };
}

export async function cancelPassengerBooking(
  owner: BookingCommandOwner, terms: PassengerCancellationTerms, reason: PassengerCancellationReason, signal: AbortSignal,
): Promise<BookingDecisionOutcome> {
  if (terms.owner.namespace !== owner.namespace || terms.owner.generation !== owner.generation || terms.owner.userId !== owner.userId) {
    throw new BookingDecisionProblem("stale");
  }
  const { bookingId, termsKey } = terms;
  if (terms.consequence === "no_penalty" && terms.status !== "confirmed") throw new BookingDecisionProblem("changed");
  const saved = (await readDriverDecisions(owner)).find(row => row.bookingId === bookingId);
  if (saved && passengerCancellation(saved.action) && (saved.state === "unknown" || saved.state === "applied")) {
    return checkDriverDecision(owner, saved, false, signal);
  }
  if (saved?.state === "unknown") throw new BookingDecisionProblem("changed");
  const action = terms.consequence === "no_penalty" ? "passenger_cancel_shortfall" : "passenger_cancel";
  const promisedRefusal = reason === PROMISED_CHILD_RESTRAINT_MISSING;
  const meetingVersion = promisedRefusal ? terms.promisedChildRestraintMeetingVersion : undefined;
  if (promisedRefusal && (action !== "passenger_cancel" || terms.status !== "confirmed" || !validChildRestraintVersion(meetingVersion))) {
    throw new BookingDecisionProblem("changed");
  }
  const snapshot = await commandFingerprint(scopeOf(action), bookingId, requestBody({ action, termsKey, reason, meetingVersion }));
  const decision = await reserveDriverDecision(owner, bookingId, action, snapshot.payloadHash, saved?.key, termsKey,
    reason, undefined, promisedRefusal ? { meetingVersion } : undefined);
  if (!decision) throw new BookingDecisionProblem("stale");
  return sendDecision(owner, decision, signal);
}
