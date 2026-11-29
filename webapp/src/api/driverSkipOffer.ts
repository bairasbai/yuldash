import { readDriverAcceptPending } from "../utils/driverAcceptPending";
import { ApiError, apiCommand, isAccountSession } from "./client";
import type { InstantOrder } from "./instant";

type Owner = Parameters<typeof isAccountSession>[0];

type ShownOffer = Pick<InstantOrder, "id" | "offer_expires_at" | "accept_offer_revision">;
type Identity = Readonly<{ id: number; deadline: string; revision: string }>;
export type DriverSkipFeedback = Readonly<{ orderId: number; receipt: string }>;
export type DriverSkipReason = "far" | "cheap" | "direction" | "busy" | "break" | "other";
export type DriverSkipResult =
  | { outcome: "released"; feedback: DriverSkipFeedback }
  | { outcome: "changed" | "unknown" | "not-sent" | "session-changed" | "accept-pending" };

const receiptPattern = /^[1-9][0-9]{0,11}\.[0-9a-f]{64}\.[0-9a-f]{64}$/;
const validId = (id: number) => Number.isInteger(id) && id > 0 && id <= 2_147_483_647;

/** Use the server deadline verbatim. Date conversion discards offer identity precision. */
export function shownDriverOfferIdentity(offer: ShownOffer): Identity | null {
  const { id, offer_expires_at: deadline, accept_offer_revision: revision } = offer;
  return validId(id) && typeof deadline === "string" && deadline.length >= 1 && deadline.length <= 40 &&
    typeof revision === "string" && /^[0-9a-f]{64}$/.test(revision)
    ? { id, deadline, revision } : null;
}

export async function skipShownDriverOffer(
  owner: Owner, offer: ShownOffer, signal: AbortSignal,
): Promise<DriverSkipResult> {
  const sameOwner = () => !signal.aborted && isAccountSession(owner);
  if (!sameOwner()) return { outcome: "session-changed" };
  const identity = shownDriverOfferIdentity(offer);
  if (!identity) return { outcome: "not-sent" };
  const { id, deadline, revision } = identity;
  const admission: { denied?: "not-sent" | "accept-pending" } = {};
  try {
    const data = await apiCommand<{ order_id?: unknown; released?: unknown; feedback_receipt?: unknown }>(
      `/instant/orders/${id}/decline/v3`, owner, {
        method: "POST", oneShot: true, signal,
        body: JSON.stringify({ offer_expires_at: deadline, offer_revision: revision }),
        allowAttempt: async () => {
          // Tabs share this login's durable Accept reservation. Compare exact terms so
          // an unrelated old reservation does not suppress a new version of the order.
          try {
            const pending = await readDriverAcceptPending(owner.generation);
            if (!sameOwner()) return false;
            if (pending?.orderId === id && pending.deadline === deadline && pending.offerRevision === revision) {
              admission.denied = "accept-pending";
              return false;
            }
            return true;
          } catch {
            admission.denied = "not-sent";
            return false;
          }
        },
      },
    );
    if (!sameOwner()) return { outcome: "session-changed" };
    return data?.order_id === id && data.released === true &&
      typeof data.feedback_receipt === "string" && receiptPattern.test(data.feedback_receipt)
      ? { outcome: "released", feedback: { orderId: id, receipt: data.feedback_receipt } }
      : { outcome: "unknown" };
  } catch (error) {
    if (!sameOwner()) return { outcome: "session-changed" };
    if (admission.denied) return { outcome: admission.denied };
    return { outcome: error instanceof ApiError && error.status === 409 && error.code === "taxi_offer_changed"
      ? "changed" : "unknown" };
  }
}

/** Only the dedicated endpoint can receive a reason. Never retry Skip to send feedback. */
export async function sendDriverSkipFeedback(
  owner: Owner, feedback: DriverSkipFeedback, reason: DriverSkipReason, signal: AbortSignal,
): Promise<"submitted" | "not-sent" | "unknown" | "session-changed"> {
  const sameOwner = () => !signal.aborted && isAccountSession(owner);
  if (!sameOwner()) return "session-changed";
  if (!validId(feedback.orderId) || !receiptPattern.test(feedback.receipt)) return "not-sent";
  try {
    const response = await apiCommand<unknown>(
      `/instant/orders/${feedback.orderId}/decline-feedback/v1`, owner, {
        method: "POST", oneShot: true, signal,
        body: JSON.stringify({ receipt: feedback.receipt, reason }),
      },
    );
    if (!sameOwner()) return "session-changed";
    return response === undefined ? "submitted" : "unknown";
  } catch {
    return sameOwner() ? "unknown" : "session-changed";
  }
}
