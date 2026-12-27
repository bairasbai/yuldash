// ================================================================
//  «Долг уже закрыт» — отдельный ответ сервера (`already: true`) на
//  подтвердить / отклонить / списать долг за такси.
//
//  Сервер так отвечает, когда долг закрыли другим путём, пока админ смотрел
//  на строку: банк подтвердил оплату картой, долг закрыт кошельком или
//  разбором жалобы (лист 1.2c). Раньше экран рисовал на это обычное
//  «Оплата подтверждена», и лишний перевод по СБП админ видел только
//  в журнале сервера. Тексты — те же, что в приложении (AdminDebtMsgs.kt).
// ================================================================

import type { DebtActionResult } from "../api/admin";

export type DebtAction = "confirm" | "reject" | "forgive";

export function isExpectedDebtResult(res: DebtActionResult | null | undefined, action: DebtAction, amountKop: number) {
  if (res?.ok !== true || (res.already !== undefined && typeof res.already !== "boolean")) return false;
  if (action === "forgive") {
    return res.status === "paid" && (res.already === true
      || (typeof res.forgiven_kop === "number" && Number.isSafeInteger(res.forgiven_kop) && res.forgiven_kop >= 0));
  }
  const closedKop = action === "confirm" ? res.paid_kop : res.unpaid_kop;
  if (res.already === true) return res.status === "paid" && closedKop === 0;
  return res.status === (action === "confirm" ? "paid" : "unpaid") && closedKop === amountKop;
}

/** Ответ сервера — «уже оплачено, ничего не изменилось»? */
export function isDebtAlreadySettled(res: unknown): boolean {
  return typeof res === "object" && res !== null && (res as { already?: unknown }).already === true;
}

// BA — черновик, на проверке у Александра (docs/tasks.md, «Переводы на проверку»).
export const DEBT_ALREADY: Record<DebtAction, { ru: string; ba: string }> = {
  confirm: {
    ru: "Долг уже закрыт — подтверждать нечего. Если водитель ещё и перевёл по СБП, верни ему этот перевод.",
    ba: "Бурыс инде ябылған — раҫларға бер нәмә лә юҡ. Йөрөтөүсе СБП аша ла күсергән булһа, был күсереүҙе уға кире ҡайтар.",
  },
  reject: {
    ru: "Долг уже закрыт — отклонять нечего.",
    ba: "Бурыс инде ябылған — кире ҡағырға бер нәмә лә юҡ.",
  },
  forgive: {
    ru: "Долг уже закрыт — списывать нечего.",
    ba: "Бурыс инде ябылған — һүндерергә бер нәмә лә юҡ.",
  },
};
