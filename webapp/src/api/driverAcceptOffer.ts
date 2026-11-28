import { ApiError, apiCommand, isAccountSession } from "./client";
import type { InstantOrder } from "./instant";

type Owner = Parameters<typeof isAccountSession>[0];
type ShownOffer = Pick<InstantOrder, "id" | "offer_expires_at" | "accept_offer_revision">;

export type DriverAcceptResult =
  | { outcome: "accepted"; order: InstantOrder }
  | { outcome: "changed" | "unknown" | "not-sent" | "session-changed" };

/** One user choice, one submission. An ambiguous result is recovered by status read only. */
export async function acceptShownDriverOffer(
  owner: Owner,
  offer: ShownOffer,
  signal: AbortSignal,
): Promise<DriverAcceptResult> {
  const valid = () => !signal.aborted && isAccountSession(owner);
  if (!valid()) return { outcome: "session-changed" };
  const { id, offer_expires_at: deadline, accept_offer_revision: revision } = offer;
  if (!Number.isInteger(id) || id <= 0 || id > 2_147_483_647 ||
      typeof deadline !== "string" || deadline.length < 1 || deadline.length > 40 ||
      typeof revision !== "string" || !/^[0-9a-f]{64}$/.test(revision)) return { outcome: "not-sent" };

  try {
    const order = await apiCommand<InstantOrder>(`/instant/orders/${id}/accept/v1`, owner, {
      method: "POST", oneShot: true, signal,
      body: JSON.stringify({ offer_expires_at: deadline, offer_revision: revision }),
    });
    if (!valid()) return { outcome: "session-changed" };
    return order?.id === id && order.driver_id === owner.userId &&
      order.role === "driver" && order.status === "accepted"
      ? { outcome: "accepted", order } : { outcome: "unknown" };
  } catch (error) {
    if (!valid()) return { outcome: "session-changed" };
    return { outcome: error instanceof ApiError && error.status === 409 && error.code === "taxi_offer_changed"
      ? "changed" : "unknown" };
  }
}
