import { type DriverAcceptPending, readDriverAcceptPending, releaseDriverAccept, reserveDriverAccept, validDriverAcceptPending } from "../utils/driverAcceptPending";
import { serverMs } from "../utils/serverTime";
import { ApiError, apiCommand, isAccountSession } from "./client";
import type { DriverAcceptResult } from "./driverAcceptOffer";
import type { InstantOrder } from "./instant";

type Owner = Parameters<typeof isAccountSession>[0];
type ProofBinding = Extract<DriverAcceptPending, { writeProtocol: "v3" }>;
export type DriverRecordedOutcome = "committed" | "retired" | "unknown" | "unavailable" | "session-changed";

function protectedBinding(value: unknown): value is ProofBinding {
  return validDriverAcceptPending(value) && value.writeProtocol === "v3";
}

function sameProofBinding(current: unknown, expected: ProofBinding): boolean {
  return protectedBinding(current) && current.attempt === expected.attempt && current.orderId === expected.orderId &&
    current.deadline === expected.deadline && current.offerRevision === expected.offerRevision && current.offerProof === expected.offerProof;
}

/** Bind the decision to the exact terms visible at the time of the tap. */
export function bindShownDriverAccept(
  offer: Pick<InstantOrder, "id" | "offer_expires_at" | "accept_offer_revision" | "accept_offer_proof">,
): ProofBinding | null {
  if (typeof globalThis.crypto?.randomUUID !== "function") return null;
  const binding = {
    orderId: offer.id, deadline: offer.offer_expires_at, offerRevision: offer.accept_offer_revision,
    offerProof: offer.accept_offer_proof, writeProtocol: "v3", attempt: globalThis.crypto.randomUUID(),
  };
  return protectedBinding(binding) ? binding : null;
}

export type DriverRecordedTapResult = DriverAcceptResult | { outcome: "already-pending" };

/** Explicit tap only. Recovery callers must use the read-only adapter below. */
export async function acceptRecordedDriverTap(
  owner: Owner,
  input: ProofBinding,
  signal: AbortSignal,
): Promise<DriverRecordedTapResult> {
  const valid = () => !signal.aborted && isAccountSession(owner);
  if (!valid()) return { outcome: "session-changed" };
  if (!protectedBinding(input)) return { outcome: "not-sent" };
  const binding = { ...input };
  try {
    const reserved = await reserveDriverAccept(owner.generation, binding);
    if (!valid()) return { outcome: "session-changed" };
    if (!reserved) return { outcome: "already-pending" };
  } catch {
    return { outcome: valid() ? "not-sent" : "session-changed" };
  }
  const result = await submitRecordedDriverAccept(owner, binding, signal);
  if (result.outcome === "not-sent" && valid()) {
    // The wire gate denied this tap. Clear only its reservation, never another tab's
    // replacement or a tap whose POST may have reached the server.
    await releaseDriverAccept(owner.generation, binding.attempt).catch(() => false);
  }
  return valid() ? result : { outcome: "session-changed" };
}

/** Only the caller that created the row enters this path. */
async function submitRecordedDriverAccept(
  owner: Owner,
  input: ProofBinding,
  signal: AbortSignal,
): Promise<DriverAcceptResult> {
  const valid = () => !signal.aborted && isAccountSession(owner);
  if (!valid()) return { outcome: "session-changed" };
  if (!protectedBinding(input)) return { outcome: "not-sent" };
  const { orderId, deadline, offerRevision } = input;
  let deniedBeforeWire = false;
  try {
    const order = await apiCommand<InstantOrder>(`/instant/orders/${orderId}/accept/v3`, owner, {
      method: "POST", signal, oneShot: true,
      body: JSON.stringify({ offer_expires_at: deadline, offer_revision: offerRevision }),
      allowAttempt: async () => {
        const saved = await readDriverAcceptPending(owner.generation).catch(() => null);
        const matches = valid() && sameProofBinding(saved, input);
        deniedBeforeWire = !matches;
        return matches;
      },
    });
    if (!valid()) return { outcome: "session-changed" };
    return order?.id === orderId && order.driver_id === owner.userId &&
      order.role === "driver" && order.status === "accepted"
      ? { outcome: "accepted", order } : { outcome: "unknown" };
  } catch (error) {
    if (!valid()) return { outcome: "session-changed" };
    if (deniedBeforeWire) return { outcome: "not-sent" };
    return { outcome: error instanceof ApiError && error.status === 409 && error.code === "taxi_offer_changed"
      ? "changed" : "unknown" };
  }
}

/** Recover evidence, never a current trip: a committed offer may already have ended. */
export async function readRecordedDriverAccept(
  owner: Owner,
  input: ProofBinding,
  signal: AbortSignal,
): Promise<DriverRecordedOutcome> {
  const valid = () => !signal.aborted && isAccountSession(owner);
  if (!valid()) return "session-changed";
  if (!protectedBinding(input)) return "unavailable";

  const query = new URLSearchParams({
    order_id: String(input.orderId), offer_expires_at: input.deadline, offer_revision: input.offerRevision,
  });
  try {
    // Normal account-scoped auth refresh may repeat this read, but never the Accept.
    const payload = await apiCommand<{ state?: unknown }>("/instant/driver/accept-status/v2?" + query, owner, {
      method: "GET", signal,
    });
    if (!valid()) return "session-changed";
    const state = payload?.state;
    return state === "committed" || state === "retired" || state === "unknown" ? state : "unavailable";
  } catch {
    return valid() ? "unavailable" : "session-changed";
  }
}

type DriverRecordedEvidence = DriverRecordedOutcome | "none" | "legacy";
export type DriverRecordedRetirement = DriverRecordedOutcome | "obsolete" | "not-sent";

/** Foreground recovery only reads the outcome; current trip is looked up independently. */
export function recoverRecordedDriverAccept(owner: Owner, signal: AbortSignal): Promise<DriverRecordedEvidence> {
  return checkPreviousDriverAccept<never>(owner, signal);
}

/** Explicit recovery tap. Never submits or replays Accept, even if no pending attempt survives. */
export function resolvePreviousDriverAccept(owner: Owner, signal: AbortSignal) {
  return checkPreviousDriverAccept(owner, signal, binding => retireExpiredRecordedDriverAccept(owner, binding, signal));
}

async function checkPreviousDriverAccept<T extends DriverRecordedRetirement = never>(
  owner: Owner, signal: AbortSignal, onUnknown?: (binding: ProofBinding) => Promise<T>,
): Promise<DriverRecordedEvidence | T> {
  const valid = () => !signal.aborted && isAccountSession(owner);
  if (!valid()) return "session-changed";

  try {
    const stored = await readDriverAcceptPending(owner.generation);
    if (!valid()) return "session-changed";
    if (!protectedBinding(stored)) return stored ? "legacy" : "none";
    const evidence = await readRecordedDriverAccept(owner, stored, signal);
    if (!valid() || evidence === "session-changed") return "session-changed";
    if (evidence === "committed" || evidence === "retired") {
      // A new pending tap reserved by another tab cannot be removed by this response.
      await releaseDriverAccept(owner.generation, stored.attempt);
    }
    if (evidence === "unknown" && onUnknown) return await onUnknown(stored);
    return valid() ? evidence : "session-changed";
  } catch {
    return valid() ? "unavailable" : "session-changed";
  }
}

/** Explicit recovery action only. Obsolete fences the old write; it is not evidence of an active trip. */
export async function retireExpiredRecordedDriverAccept(
  owner: Owner, input: ProofBinding, signal: AbortSignal,
): Promise<DriverRecordedRetirement> {
  const valid = () => !signal.aborted && isAccountSession(owner);
  if (!valid()) return "session-changed";
  if (!protectedBinding(input)) return "not-sent";
  const binding = { ...input };
  const { orderId, deadline, offerRevision, offerProof, attempt } = binding;
  // Only the server decides expiry. The device clock may be ahead or behind.
  if (!Number.isFinite(serverMs(deadline))) return "not-sent";
  let deniedBeforeWire = false;
  try {
    const payload = await apiCommand<{ state?: unknown }>(`/instant/orders/${orderId}/accept-retirement/v3`, owner, {
      method: "POST", signal, oneShot: true,
      body: JSON.stringify({ offer_expires_at: deadline, offer_revision: offerRevision, offer_proof: offerProof }),
      allowAttempt: async () => {
        const stored = await readDriverAcceptPending(owner.generation).catch(() => null);
        deniedBeforeWire = !valid() || !sameProofBinding(stored, binding);
        return !deniedBeforeWire;
      },
    });
    if (!valid()) return "session-changed";
    const state = payload?.state;
    if (state === "committed" || state === "retired" || state === "obsolete") {
      await releaseDriverAccept(owner.generation, attempt);
      return valid() ? state : "session-changed";
    }
    return state === "unknown" ? "unknown" : "unavailable";
  } catch {
    if (!valid()) return "session-changed";
    return deniedBeforeWire ? "not-sent" : "unavailable";
  }
}
