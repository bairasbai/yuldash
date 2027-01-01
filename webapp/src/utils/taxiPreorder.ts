import type { InstantOrder } from "../api/instant";

export const PREORDER_TIMEOUT_TITLE = ["Время предзаказа прошло", "Алдан заказдың ваҡыты үтте"] as const;
export const PREORDER_TIMEOUT_BODY = [
  "Машина не назначена. Предзаказ закрыт без сбора.",
  "Машина тәғәйенләнмәне. Алдан заказ түләүһеҙ ябылды.",
] as const;

export function preorderTimedOut(order: Pick<InstantOrder, "status" | "cancel_reason">): boolean {
  return order.status === "expired" && order.cancel_reason === "scheduled_pickup_timeout";
}
