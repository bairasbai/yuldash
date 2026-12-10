const RELEASED_DRIVER_STATUSES = new Set(["cancelled", "expired"]);
const ACTIVE_DRIVER_STATUSES = new Set(["accepted", "arriving", "onboard"]);
const NON_ACTIVE_DRIVER_STATUSES = new Set(["scheduled", "created", "searching", "offered", "done"]);

/** Неизвестный ответ не является подтверждением, что сохранённая поездка закончилась. */
export function driverOrderRestoreState(order, savedOrderId) {
  if (order?.id !== savedOrderId || (order.role !== "driver" && order.role !== "passenger")) return "unknown";
  if (ACTIVE_DRIVER_STATUSES.has(order.status)) {
    if (order.role !== "driver") return "released";
    // Активная карточка и навигатор читают эти строки, в том числе пока обновляется карта.
    if (![order.passenger_name, order.from_text, order.to_text].every((line) => typeof line === "string")) {
      return "unknown";
    }
    return "active";
  }
  if (NON_ACTIVE_DRIVER_STATUSES.has(order.status) || isReleasedDriverOrderStatus(order.status)) return "released";
  return "unknown";
}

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
