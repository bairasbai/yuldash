import { apiCommand, isAccountSession } from "./client";

type Owner = Parameters<typeof isAccountSession>[0];
export type DriverAcceptStatus = "pending" | "assigned" | "finished" | "unknown" | "unavailable" | "session-changed";

/** Exact server deadline, not a Date round-trip (which can lose microseconds). */
export async function readDriverAcceptStatus(
  owner: Owner,
  orderId: number,
  offerExpiresAt: string,
  signal: AbortSignal,
): Promise<DriverAcceptStatus> {
  const valid = () => !signal.aborted && isAccountSession(owner);
  if (!valid()) return "session-changed";
  if (!Number.isInteger(orderId) || orderId <= 0 || orderId > 2_147_483_647 ||
      typeof offerExpiresAt !== "string" || offerExpiresAt.length < 1 || offerExpiresAt.length > 40) {
    return "unavailable";
  }
  const query = new URLSearchParams({ order_id: String(orderId), offer_expires_at: offerExpiresAt });
  let payload: { state?: unknown } | undefined;
  try {
    payload = await apiCommand("/instant/driver/accept-status/v1?" + query, owner, {
      method: "GET", oneShot: true, signal,
    });
  } catch {
    return valid() ? "unavailable" : "session-changed";
  }
  if (!valid()) return "session-changed";
  switch (payload?.state) {
    case "pending": case "assigned": case "finished": case "unknown":
      return payload.state;
    default:
      return "unavailable";
  }
}
