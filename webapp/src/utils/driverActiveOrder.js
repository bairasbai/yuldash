import { validTaxiPoints } from "./taxiPoints.js";

const RELEASED_DRIVER_STATUSES = new Set(["cancelled", "expired"]);

/** Заказ уже не принадлежит водителю и не должен держать экран поездки. */
export function isReleasedDriverOrderStatus(status) {
  return RELEASED_DRIVER_STATUSES.has(status);
}

/** Ответ поллинга можно применить только к тому заказу, который всё ещё открыт. */
export function isCurrentDriverOrderPoll(currentOrderId, polledOrderId) {
  return currentOrderId != null && currentOrderId === polledOrderId;
}

/** Восстановление из localStorage допустимо, пока пользователь не открыл другой заказ. */
export function canRestoreDriverOrder(currentOrderId, savedOrderId) {
  return currentOrderId == null || currentOrderId === savedOrderId;
}

/** Не даём позднему ответу старого заказа стереть id уже принятого нового заказа. */
export function clearStoredDriverOrder(storage, key, orderId) {
  if (Number(storage.getItem(key) || 0) !== orderId) return false;
  storage.removeItem(key);
  return true;
}

/** Повреждённый ответ не подтверждает освобождение водителя. */
export function driverOrderState(order, expectedId, driverId) {
  if (order?.id !== expectedId || order.role !== "driver" || order.driver_id !== driverId || !validTaxiPoints(order)) return "unknown";
  if (["accepted", "arriving", "onboard"].includes(order.status)) return "active";
  if (isReleasedDriverOrderStatus(order.status) || order.status === "done") return "released";
  return "unknown";
}
