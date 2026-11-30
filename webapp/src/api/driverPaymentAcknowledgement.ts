import { apiCommand, ApiError } from "./client";

type Owner = { generation: string; userId: number };
type Result = "acknowledged" | "changed" | "unconfirmed" | "not-sent";

/** Confirm only the payment change shown to the driver. No legacy fallback or automatic retry. */
export async function acknowledgeDisplayedPayment(
  owner: Owner,
  shown: { orderId: number; revision?: string | null; method?: string | null },
  signal?: AbortSignal,
): Promise<Result> {
  const { orderId, revision, method } = shown;
  if (!Number.isSafeInteger(orderId) || orderId <= 0 || typeof revision !== "string" ||
      revision.length !== 64 || !/^[0-9a-f]+$/.test(revision) || !method || signal?.aborted) {
    return "not-sent";
  }
  try {
    const response = await apiCommand<{ acked?: unknown; payment_method?: unknown }>(
      `/instant/orders/${orderId}/payment/ack/v2`, owner,
      { method: "POST", body: JSON.stringify({ revision }), oneShot: true, signal },
    );
    return response?.acked === true && response.payment_method === method ? "acknowledged" : "unconfirmed";
  } catch (error) {
    return error instanceof ApiError && error.status === 409 && error.code === "taxi_payment_changed"
      ? "changed" : "unconfirmed";
  }
}
