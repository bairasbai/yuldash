import { ApiError, apiCommand, isAccountSession } from "./client";
import type { DetourReference, Incident } from "./incidents";
import { fetchBookingDetour } from "./bookingDetour";
import { BOOKING_RETRY_WINDOW } from "./bookingCommands";
import {
  DETOUR_OWNER_ANSWER_SCOPE, readDetourOwnerCommand, releaseDetourOwnerCommand, reserveDetourOwnerCommand,
  type BookingCommandOwner, type SavedDetourOwnerCommand,
} from "../utils/bookingCommandStore";
import { commandFingerprint } from "../utils/commandFingerprint";

export const detourOwnerOutcomes = ["fulfilled", "not_fulfilled", "cannot_verify"] as const;
export type DetourOwnerOutcome = typeof detourOwnerOutcomes[number];

export interface DetourOwnerAnswerTarget extends DetourReference {
  booking_id: number;
  boarding_at: string;
  expected_owner_response_version: number;
  expected_detour_revision: number | null;
}

export interface DetourOwnerCaseAnswer {
  outcome: DetourOwnerOutcome;
  boarding_at: string;
  responded_at: string;
  contact_claimed: boolean;
}

export interface DetourOwnerAnswerReceipt {
  kind: DetourReference["kind"];
  outcome: DetourOwnerOutcome;
  effect: "fulfilled" | "recorded" | "under_review";
  version: number;
  responded_at: string;
  incident_id: number | null;
}

export type DetourOwnerAnswerResult =
  | { state: "applied"; receipt: DetourOwnerAnswerReceipt }
  | { state: "unseen" | "gone" | "closed" | "changed" }
  | { state: "rejected"; reason?: ApiError };

type IntentReceipt = {
  state: string; scope: string | null; current: unknown;
  ref_kind: string | null; ref_id: number | null; result_code: string | null;
};

function active(owner: BookingCommandOwner, signal: AbortSignal) {
  signal.throwIfAborted();
  if (!isAccountSession(owner)) throw new Error("Detour answer session changed");
}

export function sameDetourAnswerTarget(left: DetourOwnerAnswerTarget, right: DetourOwnerAnswerTarget | undefined): boolean {
  return !!right && left.booking_id === right.booking_id && left.kind === right.kind &&
    left.proposal_id === right.proposal_id && left.proposal_version === right.proposal_version &&
    left.boarding_at === right.boarding_at && left.expected_owner_response_version === right.expected_owner_response_version &&
    left.expected_detour_revision === right.expected_detour_revision;
}

export function canRepeatDetourOwnerAnswer(command: SavedDetourOwnerCommand): boolean {
  const age = Date.now() - command.createdAt;
  return age >= 0 && age < BOOKING_RETRY_WINDOW;
}

function answerFingerprint(target: DetourOwnerAnswerTarget, outcome: DetourOwnerOutcome, contacted: boolean) {
  if (outcome !== "cannot_verify" && !contacted) throw new Error("Detour answer requires contact");
  return commandFingerprint(DETOUR_OWNER_ANSWER_SCOPE, target.booking_id, {
    kind: target.kind, proposal_id: target.proposal_id, proposal_version: target.proposal_version,
    boarding_at: target.boarding_at, expected_owner_response_version: target.expected_owner_response_version,
    expected_detour_revision: target.expected_detour_revision, outcome,
    contacted_traveler: outcome !== "cannot_verify" && contacted,
  });
}

export async function prepareDetourOwnerAnswer(owner: BookingCommandOwner, target: DetourOwnerAnswerTarget,
    outcome: DetourOwnerOutcome, contacted: boolean, signal: AbortSignal) {
  const bookingId = target.booking_id;
  const { payloadHash, wireBody } = await answerFingerprint(target, outcome, contacted);
  if (wireBody === undefined) throw new Error("Missing detour answer");
  active(owner, signal);
  const saved = await reserveDetourOwnerCommand(owner, {
    bookingId, kind: target.kind, outcome, version: target.expected_owner_response_version + 1,
    hash: payloadHash, wireBody,
  });
  active(owner, signal);
  return saved;
}

function readReceipt(result: unknown, command: SavedDetourOwnerCommand): DetourOwnerAnswerReceipt {
  if (!result || typeof result !== "object") throw new Error("Unknown detour answer receipt");
  const receipt = result as DetourOwnerAnswerReceipt;
  const forOpenCase = JSON.parse(command.wireBody).expected_detour_revision !== null;
  const hasReview = receipt.incident_id !== null && Number.isSafeInteger(receipt.incident_id) && receipt.incident_id > 0;
  if (receipt.kind !== command.kind || receipt.outcome !== command.outcome || receipt.version !== command.version ||
      typeof receipt.responded_at !== "string" || (forOpenCase && receipt.effect !== "under_review") ||
      !(receipt.effect === "under_review" ? hasReview
        : receipt.incident_id === null && (receipt.effect === "recorded" ||
          (receipt.effect === "fulfilled" && receipt.outcome === "fulfilled")))) {
    throw new Error("Unknown detour answer receipt");
  }
  return receipt;
}

async function settle(owner: BookingCommandOwner, command: SavedDetourOwnerCommand, signal: AbortSignal) {
  active(owner, signal);
  await releaseDetourOwnerCommand(owner, command);
  active(owner, signal);
}

export async function checkDetourOwnerAnswer(owner: BookingCommandOwner, command: SavedDetourOwnerCommand,
    signal: AbortSignal, close = false): Promise<DetourOwnerAnswerResult> {
  active(owner, signal);
  if (close && (await readDetourOwnerCommand(owner, command.bookingId, command.kind))?.key !== command.key) {
    throw new Error("Detour answer already replaced");
  }
  const path = "/command-intents/" + encodeURIComponent(command.key);
  const result = await apiCommand<IntentReceipt>(path + (close ? "/close" : ""), owner, close ? {
    method: "POST", signal, oneShot: true,
    body: JSON.stringify({ scope: DETOUR_OWNER_ANSWER_SCOPE, target_id: command.bookingId, payload_hash: command.hash }),
  } : { method: "GET", signal });
  active(owner, signal);
  if (!close && result.state === "unseen" && result.scope === null && result.ref_kind === null &&
      result.ref_id === null && result.current === null && result.result_code === null) return { state: "unseen" };
  if (result.scope !== DETOUR_OWNER_ANSWER_SCOPE) throw new Error("Unknown detour answer intent");
  if (result.state === "applied" && result.ref_kind === "booking" && result.ref_id === command.bookingId) {
    if (result.current === null && result.result_code === "idempotency_result_gone") {
      await settle(owner, command, signal);
      return { state: "gone" };
    }
    if (result.result_code !== null) throw new Error("Unknown detour answer result");
    const receipt = readReceipt(result.current, command);
    await settle(owner, command, signal);
    return { state: "applied", receipt };
  }
  if (result.ref_id === null && result.ref_kind === null && result.current === null) {
    if (result.state === "rejected" || result.state === "closed_no_effect") {
      await settle(owner, command, signal);
      return { state: result.state === "rejected" ? "rejected" : "closed" };
    }
  }
  throw new Error("Unknown detour answer intent");
}

export async function sendDetourOwnerAnswer(owner: BookingCommandOwner, command: SavedDetourOwnerCommand,
    signal: AbortSignal): Promise<DetourOwnerAnswerResult> {
  active(owner, signal);
  if (!canRepeatDetourOwnerAnswer(command)) return checkDetourOwnerAnswer(owner, command, signal);
  const fingerprint = await commandFingerprint(DETOUR_OWNER_ANSWER_SCOPE, command.bookingId, JSON.parse(command.wireBody));
  if (fingerprint.payloadHash !== command.hash) throw new Error("Detour answer fingerprint changed");
  active(owner, signal);
  const allowAttempt = async () => (await readDetourOwnerCommand(owner, command.bookingId, command.kind))?.key === command.key;
  try {
    const result = await apiCommand<unknown>(`/bookings/${command.bookingId}/detour/owner-response/commands/v1`, owner, {
      method: "POST", body: command.wireBody, key: command.key, signal, oneShot: true, allowAttempt,
    });
    const receipt = readReceipt(result, command);
    await settle(owner, command, signal);
    return { state: "applied", receipt };
  } catch (error) {
    active(owner, signal);
    const result = await checkDetourOwnerAnswer(owner, command, signal);
    return result.state === "rejected" && error instanceof ApiError ? { ...result, reason: error } : result;
  }
}

export async function retryDetourOwnerAnswer(owner: BookingCommandOwner, command: SavedDetourOwnerCommand,
    signal: AbortSignal, caseId?: number): Promise<DetourOwnerAnswerResult> {
  const existing = await checkDetourOwnerAnswer(owner, command, signal);
  if (existing.state !== "unseen" || !canRepeatDetourOwnerAnswer(command)) return existing;
  const target = caseId === undefined
    ? (await fetchBookingDetour(command.bookingId, owner, signal))?.owner_answers?.[command.kind]
    : (await apiCommand<Incident>(`/incidents/${caseId}`, owner, { method: "GET", signal })).detour_owner_answer_target;
  active(owner, signal);
  if (!target || target.booking_id !== command.bookingId || target.kind !== command.kind) return { state: "changed" };
  const contacted = JSON.parse(command.wireBody).contacted_traveler === true;
  const snapshot = await answerFingerprint(target, command.outcome, contacted);
  if (snapshot.payloadHash !== command.hash) return { state: "changed" };
  return sendDetourOwnerAnswer(owner, command, signal);
}
