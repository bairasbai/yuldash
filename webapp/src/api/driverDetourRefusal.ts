import { fetchBookingDetour, type DetourKind } from "./bookingDetour";
import { ApiError, apiCommand } from "./client";
import type { TripPassOwner } from "../utils/tripPass";

export type RefusalRole = "driver" | "passenger";
export type RefusalDecision = "junction" | "cancel_without_penalty";

export interface RefusalIdentity {
  refusal_id: string;
  revision: number;
  kind: DetourKind;
}

interface AgreementTerms {
  kind: DetourKind;
  agreement_id: string;
  agreement_version: number;
  terms_key: string;
}

export interface RefusalTarget extends AgreementTerms {
  junction_stop: string | null;
  base_price_rubles: number;
}

export interface PendingRefusal extends RefusalTarget, RefusalIdentity {
  junction_terms_key: string | null;
  choices: RefusalDecision[];
}

export interface RefusalState {
  revision: number;
  targets: RefusalTarget[];
  pending: PendingRefusal | null;
  can_choose: boolean;
}

export interface RefusalReceipt extends RefusalIdentity {
  junction_stop: string | null;
  base_price_rubles: number;
  decision: RefusalDecision | null;
}

export type RefusalCommand =
  | { path: ""; body: AgreementTerms & { refusal_id: string; expected_revision: number } }
  | { path: "/answer"; kind: DetourKind; body: { refusal_id: string; revision: number; terms_key: string;
    decision: RefusalDecision; junction_terms_key?: string } };

const refusalPath = (bookingId: number) => `/bookings/${bookingId}/detour/driver-refusal`;
const token = (value: unknown) => typeof value === "string" && value.length >= 1 && value.length <= 40;
const termsKey = (value: unknown) => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
const nonNegative = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
const positive = (value: unknown) => nonNegative(value) && value > 0;
const stop = (value: unknown) => value === null || (typeof value === "string" && value.trim().length > 0);
const side = (value: unknown) => value === "pickup" || value === "dropoff";
const choice = (value: unknown) => value === "junction" || value === "cancel_without_penalty";

function parseTarget(value: unknown): RefusalTarget {
  const target = value as RefusalTarget | null;
  if (!target || !side(target.kind) || !token(target.agreement_id) || !nonNegative(target.agreement_version) ||
      !termsKey(target.terms_key) || !stop(target.junction_stop) || !nonNegative(target.base_price_rubles)) {
    throw new Error("Invalid driver detour refusal terms");
  }
  const { kind, agreement_id, agreement_version, terms_key, junction_stop, base_price_rubles } = target;
  return { kind, agreement_id, agreement_version, terms_key, junction_stop, base_price_rubles };
}

function parsePending(value: unknown): PendingRefusal {
  const target = parseTarget(value);
  const { refusal_id, revision, junction_terms_key, choices } = value as PendingRefusal;
  if (!token(refusal_id) || !positive(revision) || !Array.isArray(choices) || !choices.every(choice) ||
      new Set(choices).size !== choices.length ||
      (choices.includes("junction")
        ? !target.junction_stop || !termsKey(junction_terms_key)
        : junction_terms_key !== null || target.junction_stop !== null)) {
    throw new Error("Invalid driver detour refusal choices");
  }
  return { ...target, refusal_id, revision, junction_terms_key, choices };
}

function parseReceipt(value: unknown): RefusalReceipt {
  const receipt = value as RefusalReceipt | null;
  if (!receipt || !token(receipt.refusal_id) || !positive(receipt.revision) || !side(receipt.kind) ||
      !stop(receipt.junction_stop) || !nonNegative(receipt.base_price_rubles) ||
      (receipt.decision !== null && !choice(receipt.decision)) ||
      (receipt.decision === "junction" && !receipt.junction_stop)) {
    throw new Error("Invalid driver detour refusal receipt");
  }
  const { refusal_id, revision, kind, junction_stop, base_price_rubles, decision } = receipt;
  return { refusal_id, revision, kind, junction_stop, base_price_rubles, decision };
}

export async function readRefusalState(
  bookingId: number, owner: TripPassOwner, signal: AbortSignal, onAdvertised: (enabled: boolean) => void,
): Promise<RefusalState | null> {
  const detour = await fetchBookingDetour(bookingId, owner, signal);
  const advertised = detour?.driver_refusal_enabled === true;
  onAdvertised(advertised);
  if (!advertised) return null;
  try {
    const state = await apiCommand<RefusalState>(refusalPath(bookingId), owner, { method: "GET", signal });
    if (!state || !nonNegative(state.revision) || !Array.isArray(state.targets) || typeof state.can_choose !== "boolean") {
      throw new Error("Invalid driver detour refusal state");
    }
    const pending = state.pending === null ? null : parsePending(state.pending);
    if ((pending && (pending.revision !== state.revision || state.targets.length)) ||
        (state.can_choose && !pending?.choices.length)) throw new Error("Inconsistent driver detour refusal state");
    return { revision: state.revision, targets: state.targets.map(parseTarget), pending, can_choose: state.can_choose };
  } catch (failure) {
    if (failure instanceof ApiError && failure.status === 404) {
      onAdvertised(false);
      return null;
    }
    throw failure;
  }
}

export function refusalIdentity(command: RefusalCommand): RefusalIdentity {
  const { refusal_id } = command.body;
  return command.path === "/answer"
    ? { refusal_id, revision: command.body.revision, kind: command.kind }
    : { refusal_id, revision: command.body.expected_revision + 1, kind: command.body.kind };
}

export function matchesRefusal(identity: RefusalIdentity, receipt: RefusalIdentity): boolean {
  return identity.refusal_id === receipt.refusal_id && identity.kind === receipt.kind && identity.revision === receipt.revision;
}

export function sameRefusalCommand(left: RefusalCommand, right: RefusalCommand): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}

export async function readRefusalReceipt(
  bookingId: number, owner: TripPassOwner, signal: AbortSignal, identity: RefusalIdentity,
) {
  const query = new URLSearchParams({ refusal_id: identity.refusal_id });
  try {
    const receipt = parseReceipt(await apiCommand<unknown>(`${refusalPath(bookingId)}/receipt?${query}`, owner, { method: "GET", signal }));
    if (!matchesRefusal(identity, receipt)) throw new Error("Unexpected driver detour refusal receipt");
    return receipt;
  } catch (failure) {
    if (failure instanceof ApiError && failure.status === 404) return null;
    throw failure;
  }
}

export async function sendRefusalCommand(
  bookingId: number, owner: TripPassOwner, signal: AbortSignal, command: RefusalCommand, canSend: () => boolean,
) {
  const receipt = parseReceipt(await apiCommand<unknown>(refusalPath(bookingId) + command.path, owner, {
    method: "POST", signal, oneShot: true, body: JSON.stringify(command.body),
    allowAttempt: async () => canSend() && !signal.aborted,
  }));
  if (!matchesRefusal(refusalIdentity(command), receipt) ||
      (command.path === "/answer" && receipt.decision !== command.body.decision)) {
    throw new Error("Unexpected driver detour refusal outcome");
  }
  return receipt;
}

export function startRefusal(target: RefusalTarget, revision: number): RefusalCommand {
  const { kind, agreement_id, agreement_version, terms_key } = target;
  return { path: "", body: { refusal_id: crypto.randomUUID(), kind, agreement_id, agreement_version, expected_revision: revision, terms_key } };
}

export function answerRefusal(pending: PendingRefusal, decision: RefusalDecision): RefusalCommand {
  const { kind, refusal_id, revision, terms_key, junction_terms_key } = pending;
  return { path: "/answer", kind, body: { refusal_id, revision, terms_key, decision,
    ...(decision === "junction" && junction_terms_key ? { junction_terms_key } : {}) } };
}

export function refusalCommandAvailable(role: RefusalRole, command: RefusalCommand, fresh: RefusalState | null | undefined) {
  if (!fresh) return false;
  if (command.path === "/answer") {
    const body = command.body;
    const pending = fresh.pending;
    return role === "passenger" && fresh.can_choose && !!pending && matchesRefusal(refusalIdentity(command), pending) &&
      pending.terms_key === body.terms_key && pending.choices.includes(body.decision) &&
      (body.decision !== "junction" || pending.junction_terms_key === body.junction_terms_key);
  }
  const body = command.body;
  return role === "driver" && !fresh.pending && fresh.revision === body.expected_revision &&
    fresh.targets.some(target => target.kind === body.kind && target.agreement_id === body.agreement_id &&
      target.agreement_version === body.agreement_version && target.terms_key === body.terms_key);
}
