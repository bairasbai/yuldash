import { useEffect, useRef, useState } from "react";
import { getSessionGeneration } from "../api/client";
import { cancelPassengerOrder, fetchInstantOrder, type InstantOrder } from "../api/instant";
import { cancelFeeDetails } from "../utils/taxiCancellation";
import { serverMs } from "../utils/serverTime";
import { preorderTimedOut } from "../utils/taxiPreorder";

type Props = {
  order: InstantOrder;
  generation: string;
  enabled: boolean;
  appText: (ru: string, ba: string) => string;
  onClosed: (order: InstantOrder) => void;
  onCancelled: () => void;
  onRefresh: () => void;
};

function quote(order: InstantOrder) {
  const fee = order.status === "accepted" || order.status === "arriving" ? order.cancel_fee_now_kop : 0;
  return {
    id: order.id,
    boardingRevision: order.boarding_revision ?? 0,
    feeKop: Number.isSafeInteger(fee) && fee > 0 ? fee : 0,
    cancel_fee_parts: order.cancel_fee_parts && { ...order.cancel_fee_parts },
  };
}

export function usePassengerCancellation({
  order, generation, enabled, appText, onClosed, onCancelled, onRefresh,
}: Props) {
  const [shown, setShown] = useState<ReturnType<typeof quote> | null>(null);
  const [reason, setReason] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState<"price" | "read" | "cancel" | null>(null);
  const request = useRef<AbortController | null>(null);
  const needsReadback = useRef(false);
  const active = useRef<ReturnType<typeof quote> | null>(null);

  function display(next: ReturnType<typeof quote> | null) {
    active.current = next;
    setShown(next);
  }

  useEffect(() => {
    setShown(null);
    setBusy(false);
    return () => {
      active.current = null;
      needsReadback.current = false;
      request.current?.abort();
      request.current = null;
    };
  }, [order.id, order.boarding_revision, generation, enabled]);

  function open() {
    if (!enabled || request.current || generation !== getSessionGeneration()) return;
    setIssue(needsReadback.current ? "read" : null);
    setReason(null);
    display(quote(order));
  }

  async function confirm() {
    if (!shown || active.current !== shown || request.current || !enabled ||
        generation !== getSessionGeneration() || shown.id !== order.id ||
        shown.boardingRevision !== (order.boarding_revision ?? 0)) return;
    const searching = ["created", "searching", "offered"].includes(order.status);
    if (!needsReadback.current && searching && serverMs(order.scheduled_pickup_deadline) <= Date.now()) {
      display(null);
      onRefresh();
      return;
    }
    const pending = new AbortController();
    request.current = pending;
    const current = () => request.current === pending && generation === getSessionGeneration();
    setBusy(true);
    try {
      if (!needsReadback.current) {
        needsReadback.current = true;
        try {
          const stopped = await cancelPassengerOrder(shown.id, reason ?? "", shown.feeKop, generation, pending.signal,
            shown.boardingRevision);
          if (!current()) return;
          const timedOut = preorderTimedOut(stopped);
          if (stopped.id !== shown.id || stopped.role !== "passenger" || (stopped.status !== "cancelled" && !timedOut) ||
              (stopped.boarding_revision ?? 0) < shown.boardingRevision) {
            throw new Error("cancellation not confirmed");
          }
          needsReadback.current = false;
          display(null);
          if (timedOut || stopped.cancel_fee_kop > 0 || stopped.no_show) onClosed(stopped);
          else onCancelled();
          return;
        } catch {
          if (!current()) return;
        }
      }

      // Неясный результат POST сверяем чтением. Новая попытка требует отдельного нажатия.
      if (active.current !== shown) return;
      setIssue("read");
      const fresh = await fetchInstantOrder(shown.id, pending.signal, generation);
      if (!current()) return;
      if (fresh.id !== shown.id || fresh.role !== "passenger" ||
          (fresh.boarding_revision ?? 0) < shown.boardingRevision) throw new Error("wrong order");
      needsReadback.current = false;
      if (fresh.status === "cancelled" || fresh.status === "done" || preorderTimedOut(fresh)) {
        display(null);
        onClosed(fresh);
      } else if (active.current !== shown || fresh.boarding_dispute_id || (fresh.boarding_revision ?? 0) !== shown.boardingRevision) {
        display(null);
        onRefresh();
      } else if (["created", "searching", "offered", "accepted", "arriving"].includes(fresh.status)) {
        const next = quote(fresh);
        setIssue(next.feeKop > shown.feeKop ? "price" : "cancel");
        display(next);
      } else {
        display(null);
        onRefresh();
      }
    } catch {
      if (current()) {
        // Старое нажатие не должно повторить POST, пока исход отмены не сверён.
        if (active.current === shown) display({ ...shown });
        setIssue("read");
        onRefresh();
      }
    } finally {
      if (request.current === pending) {
        request.current = null;
        setBusy(false);
      }
    }
  }

  const note = issue === "price"
    ? appText("Цена отмены выросла. Проверь новую сумму и подтверди отмену ещё раз.",
        "Кире алыу хаҡы артты. Яңы сумманы тикшер ҙә кире алыуҙы тағы бер тапҡыр раҫла.")
    : issue === "read"
      ? appText("Не удалось проверить заказ. Попробуй ещё раз.",
          "Заказды тикшереп булманы. Тағы бер тапҡыр һынап ҡара.")
      : issue === "cancel"
        ? appText("Не удалось подтвердить отмену. Проверь заказ и попробуй снова.",
            "Заказды кире алыуҙы раҫлап булманы. Тикшер ҙә тағы ҡабатла.")
        : "";

  return {
    busy, open,
    sheet: shown && enabled && shown.id === order.id && generation === getSessionGeneration() ? {
      feeKop: shown.feeKop,
      details: cancelFeeDetails(shown, shown.feeKop, appText),
      busy, reason, note: issue === "read" && busy ? "" : note, retryRead: issue === "read",
      onPick: setReason,
      onClose: () => { if (active.current === shown) display(null); },
      onConfirm: confirm,
    } : null,
  };
}
