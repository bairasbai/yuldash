import { useEffect, useRef, useState } from "react";
import { getSessionGeneration } from "../api/client";
import { fetchInstantOrder, openBoardingDispute, type InstantOrder } from "../api/instant";
import { useLang } from "../i18n/lang";
import { validTaxiPoints } from "../utils/taxiPoints";
import { taxiRequest } from "../utils/taxiRequest";

export function isOlderBoardingSnapshot(next: InstantOrder, current: InstantOrder): boolean {
  if (next.id !== current.id) return false;
  const nextRevision = next.boarding_revision ?? 0;
  const currentRevision = current.boarding_revision ?? 0;
  return nextRevision < currentRevision ||
    (nextRevision === currentRevision && current.boarding_reviewed === true && next.boarding_reviewed !== true);
}

type Feedback = "idle" | "sending" | "reading" | "read" | "failed";

export function useTaxiBoardingDispute(
  order: InstantOrder | null, generation: string, onRead: (fresh: InstantOrder) => void,
) {
  const [feedback, setFeedback] = useState<Feedback>("idle");
  const latest = useRef(order);
  latest.current = order;
  const request = useRef<AbortController | null>(null);
  const unverified = useRef<number | null>(null);
  const id = order?.id;

  useEffect(() => {
    setFeedback("idle");
    return () => {
      request.current?.abort();
      request.current = null;
      unverified.current = null;
    };
  }, [id, generation]);

  const boardingRevision = order?.boarding_revision ?? 0;
  const reviewed = order?.boarding_reviewed === true;
  useEffect(() => {
    if (reviewed) {
      request.current?.abort();
      request.current = null;
      unverified.current = null;
      setFeedback("idle");
      return;
    }
    if (feedback === "read" && unverified.current !== null && boardingRevision > unverified.current) {
      // Опрос уже подтвердил, что сервер перешёл на новую версию отметки.
      unverified.current = null;
      setFeedback("idle");
    }
  }, [boardingRevision, feedback, reviewed]);

  async function act() {
    if (!order || reviewed || request.current || latest.current !== order || getSessionGeneration() !== generation) return;
    const retryRead = unverified.current !== null;
    if (!retryRead && (order.status !== "onboard" || order.boarding_dispute_id)) return;
    const controller = new AbortController();
    request.current = controller;
    const revision = order.boarding_revision ?? 0;
    const current = () => request.current === controller && getSessionGeneration() === generation &&
      latest.current?.id === order.id && latest.current.role === order.role &&
      latest.current.driver_id === order.driver_id;
    const valid = (fresh: InstantOrder) => current() && fresh?.id === order.id && fresh.role === order.role &&
      fresh.driver_id === order.driver_id && validTaxiPoints(fresh) &&
      (fresh.reassigns ?? 0) >= (latest.current?.reassigns ?? order.reassigns ?? 0) &&
      !isOlderBoardingSnapshot(fresh, latest.current ?? order);
    try {
      if (!retryRead) {
        unverified.current = revision;
        setFeedback("sending");
        try {
          const opened = await taxiRequest(signal => openBoardingDispute(order.id, revision, generation, signal), controller.signal);
          if (valid(opened) && opened.boarding_dispute_id && (opened.boarding_revision ?? 0) > revision) {
            onRead(opened);
            unverified.current = null;
            setFeedback("idle");
            return;
          }
        } catch {
          // A missing reply says nothing about whether the server opened the dispute.
        }
      }
      if (!current()) return;
      setFeedback("reading");
      const fresh = await taxiRequest(signal => fetchInstantOrder(order.id, signal, generation), controller.signal);
      if (!valid(fresh)) return;
      onRead(fresh);
      const unchanged = !fresh.boarding_dispute_id && fresh.boarding_reviewed !== true && fresh.status === "onboard" &&
        (fresh.boarding_revision ?? 0) === unverified.current;
      unverified.current = null;
      setFeedback(unchanged ? "failed" : "idle");
    } catch {
      if (current()) setFeedback("read");
    } finally {
      if (request.current === controller) {
        if (unverified.current !== null && current()) setFeedback("read");
        request.current = null;
      }
    }
  }

  return {
    blocked: !!order?.boarding_dispute_id || (!reviewed && (feedback === "sending" || feedback === "reading" || feedback === "read")),
    canChange: () => !latest.current?.boarding_dispute_id &&
      (latest.current?.boarding_reviewed === true || (!request.current && unverified.current === null)),
    card: order && (order.boarding_dispute_id || (!reviewed && (order.status === "onboard" || feedback === "read")))
      ? <TaxiBoardingDisputeCard disputeId={order.boarding_dispute_id} feedback={feedback} onAct={act} />
      : null,
  };
}

function TaxiBoardingDisputeCard({ disputeId, feedback, onAct }: {
  disputeId?: number | null; feedback: Feedback; onAct: () => Promise<void>;
}) {
  const { appText } = useLang();
  const busy = feedback === "sending" || feedback === "reading";
  return (
    <div className={disputeId ? "act-card act-card--warn" : "act-card"}>
      {disputeId ? (
        <div role="status">
          <div className="act-card__title">
            {appText(`Разбор посадки открыт · №${disputeId}`, `Ултырыу буйынса бәхәс асылды · №${disputeId}`)}
          </div>
          <p className="act-card__text">
            {appText("Поддержка проверяет отметку. Пока поездку нельзя завершить.", "Ярҙам хеҙмәте билдәне тикшерә. Әлегә сәфәрҙе тамамлап булмай.")}
          </p>
        </div>
      ) : (
        <>
          {feedback === "reading" && <p role="status">{appText("Проверяем заказ…", "Заказды тикшерәбеҙ…")}</p>}
          {feedback === "failed" && <p role="alert">{appText("Разбор не открыт. Попробуй ещё раз.", "Бәхәс асылманы. Тағы бер тапҡыр һынап ҡара.")}</p>}
          {feedback === "read" && <p role="alert">{appText("Пока не удалось проверить, открыт ли разбор.", "Бәхәс асылғанмы икәнен әлегә тикшереп булманы.")}</p>}
          <button type="button" className="btn-soft trip-btn" disabled={busy} aria-busy={busy}
            onClick={() => void onAct()}>
            {feedback === "read" ? appText("Проверить заказ", "Заказды тикшерергә")
              : appText("Посадка отмечена ошибочно", "Ултырыу яңылыш билдәләнгән")}
          </button>
        </>
      )}
    </div>
  );
}
