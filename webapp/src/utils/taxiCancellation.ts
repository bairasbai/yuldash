import type { InstantOrder } from "../api/instant";
import { kopExactLabel } from "./format";

type AppText = (ru: string, ba: string) => string;

export const BOARDING_NO_TRIP_TITLE = ["Поездка не состоялась", "Сәфәр булманы"] as const;
export const BOARDING_NO_TRIP_NOTE = [
  "Поездка не состоялась. За отмену не начислено.", "Сәфәр булманы. Кире алған өсөн түләү иҫәпләнмәне.",
] as const;

export function closedWithoutBoarding(order: InstantOrder): boolean {
  return order.status === "cancelled" && order.cancel_by === "support" &&
    order.cancel_reason === "boarding_dispute_no_trip" && order.cancel_fee_kop === 0 && !order.no_show;
}

export function cancelFeeDetails(order: Pick<InstantOrder, "cancel_fee_parts">, amountKop: number, appText: AppText): string {
  const parts = order.cancel_fee_parts;
  if (!parts || !(amountKop > 0) || parts.total_kop !== amountKop) return "";
  const rows = [
    [parts.base_kop, appText("Подача", "Килеү")],
    [parts.pickup_kop, appText("Дальняя подача", "Алыҫтан килеү")],
    [parts.waiting_kop, appText("Ожидание", "Көтөү")],
  ] as const;
  // Старый ответ может содержать предварительный расчёт вместо итоговой разбивки.
  if (rows.some(([kop]) => !Number.isSafeInteger(kop) || kop < 0)) return "";
  if (rows.reduce((total, [kop]) => total + kop, 0) !== amountKop) return "";
  return rows.filter(([kop]) => kop > 0)
    .map(([kop, label]) => `${label} — ${kopExactLabel(kop)}`).join(" · ");
}

export function taxiCancellation(order: InstantOrder, appText: AppText) {
  const fee = order.cancel_fee_kop ?? 0;
  const hasFee = fee > 0;
  const amount = kopExactLabel(fee);
  const details = cancelFeeDetails(order, fee, appText);
  const label = hasFee
    ? appText("Плата за отмену", "Кире алыу өсөн түләү")
    : appText("Без компенсации", "Компенсацияһыҙ");
  if (closedWithoutBoarding(order)) {
    const note = appText(...BOARDING_NO_TRIP_NOTE);
    return { hasFee, amount, label, details, driverNote: note, passengerNote: note };
  }
  const driverNote = hasFee
    ? appText("Пассажиру выставлена эта сумма. Деньги не списываются автоматически.", "Пассажирға был сумма ҡуйылды. Аҡса автоматик рәүештә алынмай.")
    : order.no_show
      ? appText("Плата за отмену не начислена. Если это ошибка, открой проблему с заказом.", "Кире алыу өсөн түләү иҫәпләнмәгән. Был хата булһа, заказ буйынса проблема ас.")
      : order.cancel_by === "driver"
        ? appText("Заказ отменён тобой — плата пассажиру не выставляется.", "Заказды һин кире алдың — пассажирға түләү ҡуйылмай.")
        : appText("Плата за отмену не начислена.", "Кире алыу өсөн түләү иҫәпләнмәгән.");

  const passengerNote = [];
  if (order.no_show) {
    passengerNote.push(appText(
      `Водитель ждал ${order.wait_free_min}+ минут, но не дождался.`,
      `Йөрөтөүсе ${order.wait_free_min}+ минут көттө, тик көтөп еткермәне.`
    ));
  }
  if (hasFee) {
    passengerNote.push(appText(
      `Переведи водителю ${amount} за отмену.`,
      `Кире алыу өсөн йөрөтөүсегә ${amount} күсер.`
    ));
  } else if (order.no_show) {
    passengerNote.push(appText("Платы за отмену нет.", "Кире алыу бушлай."));
  } else {
    passengerNote.push(order.cancel_by === "driver"
      ? appText("Водитель отменил. Попробуй заказать снова.", "Йөрөтөүсе баш тартты. Ҡабат заказ ит.")
      : order.cancel_by === "passenger"
        ? appText("Ты отменил заказ — бесплатно.", "Һин заказды кире алдың — бушлай.")
        : order.cancel_by === "system"
          ? appText("Заказ закрыт автоматически.", "Заказ автоматик ябылды.")
          : appText("Не удалось уточнить, кто отменил заказ.", "Заказды кем кире алғанын асыҡлап булманы."));
  }
  if (order.no_show || hasFee) {
    passengerNote.push(appText("Частые такие отмены ставят такси на паузу.", "Йыш улай булһа — такси паузаға китә."));
  }
  return { hasFee, amount, label, details, driverNote, passengerNote: passengerNote.join(" ") };
}
