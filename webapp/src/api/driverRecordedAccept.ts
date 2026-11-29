import { type DriverAcceptPending, readDriverAcceptPending, releaseDriverAccept, reserveDriverAccept, validDriverAcceptPending } from "../utils/driverAcceptPending";
import { ApiError, apiCommand, isAccountSession } from "./client";
import type { DriverAcceptResult } from "./driverAcceptOffer";
import { type DriverCurrentOrder, readDriverCurrentOrder } from "./driverCurrentOrder";
import type { InstantOrder } from "./instant";

type Owner = Parameters<typeof isAccountSession>[0];
type ProofBinding = Extract<DriverAcceptPending, { writeProtocol: "v3" }>;
export type DriverRecordedOutcome = "committed" | "retired" | "unknown" | "unavailable" | "session-changed";

function protectedBinding(value: unknown): value is ProofBinding {
  return validDriverAcceptPending(value) && value.writeProtocol === "v3";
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
  return submitRecordedDriverAccept(owner, binding, signal);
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
  const { attempt, orderId, deadline, offerRevision, offerProof } = input;
  let deniedBeforeWire = false;
  try {
    const order = await apiCommand<InstantOrder>(`/instant/orders/${orderId}/accept/v3`, owner, {
      method: "POST", signal, oneShot: true,
      body: JSON.stringify({ offer_expires_at: deadline, offer_revision: offerRevision }),
      allowAttempt: async () => {
        const saved = await readDriverAcceptPending(owner.generation).catch(() => null);
        const matches = valid() && protectedBinding(saved) && saved.attempt === attempt && saved.orderId === orderId &&
          saved.deadline === deadline && saved.offerRevision === offerRevision && saved.offerProof === offerProof;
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

export type DriverRecordedRecovery = {
  evidence: DriverRecordedOutcome | "none" | "legacy";
  current: DriverCurrentOrder;
};

/** Read-only on the wire. A finished old assignment is not permission to open it as current. */
export async function recoverRecordedDriverAccept(owner: Owner, signal: AbortSignal): Promise<DriverRecordedRecovery> {
  const valid = () => !signal.aborted && isAccountSession(owner);
  const stopped = { evidence: "session-changed", current: { state: "session-changed" } } as const;
  if (!valid()) return stopped;

  let evidence: DriverRecordedRecovery["evidence"] = "unavailable";
  try {
    const stored = await readDriverAcceptPending(owner.generation);
    if (!valid()) return stopped;
    if (protectedBinding(stored)) {
      evidence = await readRecordedDriverAccept(owner, stored, signal);
      if (!valid() || evidence === "session-changed") return stopped;
      // Only exact terminal evidence retires this local attempt. A new pending tap
      // reserved in another context after this read cannot be removed by this response.
      if (evidence === "committed" || evidence === "retired") {
        await releaseDriverAccept(owner.generation, stored.attempt);
      }
    } else {
      evidence = stored ? "legacy" : "none";
    }
  } catch {
    evidence = "unavailable";
  }
  if (!valid()) return stopped;

  const current = await readDriverCurrentOrder(owner, signal);
  if (!valid() || current.state === "session-changed") return stopped;
  return { evidence, current };
}
