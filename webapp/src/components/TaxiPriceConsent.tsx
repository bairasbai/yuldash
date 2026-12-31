import { useEffect, useRef, useState } from "react";
import { apiCommand, apiGet, getAccountSession, isAccountSession } from "../api/client";
import type { InstantOrder } from "../api/instant";
import { useLang } from "../i18n/lang";
import { kopExactLabel } from "../utils/format";
import { serverMs } from "../utils/serverTime";
import { preorderTimedOut } from "../utils/taxiPreorder";

export default function TaxiPriceConsent({ order, generation, disabled, checkingDeadline, refresh, onActivated, onTimedOut }: {
  order: InstantOrder;
  generation: string;
  disabled?: boolean;
  checkingDeadline?: boolean;
  refresh: () => void;
  onActivated?: () => void;
  onTimedOut?: (order: InstantOrder) => void;
}) {
  const { appText } = useLang();
  const [state, setState] = useState<"idle" | "sending" | "checking" | "retry">("idle");
  const sent = useRef(false);
  const mounted = useRef(true);
  const latest = useRef(order);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const proposal = order.price_consent;
  // До нового снимка заказа повторное подтверждение недоступно.
  useEffect(() => {
    if (latest.current !== order && state === "checking") {
      sent.current = false;
      setState("retry");
    }
    latest.current = order;
  }, [order, state]);
  if (checkingDeadline) return null;
  if (!proposal || order.role !== "passenger" || !["created", "searching", "offered", "scheduled"].includes(order.status)
    || !Number.isSafeInteger(order.id) || order.id <= 0 || typeof proposal.id !== "string" || !proposal.id.trim()
    || !["pickup", "scheduled"].includes(proposal.reason)
    || !Number.isSafeInteger(proposal.previous_kop) || proposal.previous_kop < 0
    || !Number.isSafeInteger(proposal.total_kop) || proposal.total_kop <= proposal.previous_kop) {
    return <p role="status">{appText("Уточняем цену поездки", "Сәфәр хаҡын асыҡлайбыҙ")}</p>;
  }
  const total = kopExactLabel(proposal.total_kop);
  const previous = kopExactLabel(proposal.previous_kop);
  async function confirm() {
    const owner = getAccountSession();
    if (!proposal || !mounted.current || latest.current !== order || disabled || sent.current || !owner || owner.generation !== generation
      || (order.passenger_id != null && order.passenger_id !== owner.userId)) return;
    if (serverMs(order.scheduled_pickup_deadline) <= Date.now()) {
      refresh();
      return;
    }
    sent.current = true;
    setState("sending");
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 15000);
    let result: InstantOrder | undefined;
    try {
      result = await apiCommand<InstantOrder>(`/instant/orders/${order.id}/price-consent`, owner, {
        method: "POST", oneShot: true,
        body: JSON.stringify({ proposal_id: proposal.id, max_price_kop: proposal.total_kop }),
        signal: controller.signal,
      });
    } catch {
      // Команда могла пройти. Решаем только по свежему состоянию заказа.
    } finally {
      window.clearTimeout(timer);
    }
    if (!mounted.current || !isAccountSession(owner)) return;
    setState("checking");
    if (onActivated || onTimedOut) {
      // После активации заказ уже не входит в scheduled, а история может быть недоступна.
      if (!result) {
        const read = new AbortController();
        const deadline = window.setTimeout(() => read.abort(), 12000);
        try {
          result = await apiGet<InstantOrder>(`/instant/orders/${order.id}`,
            { signal: read.signal, _generation: generation, cache: "no-store" });
        } catch { /* Ниже остаётся сверка по спискам. */ }
        finally { window.clearTimeout(deadline); }
      }
      if (!mounted.current || !isAccountSession(owner)) return;
      if (result?.id === order.id && result.role === "passenger"
        && (result.passenger_id == null || result.passenger_id === owner.userId)) {
        if (onTimedOut && preorderTimedOut(result)) {
          onTimedOut(result);
          return;
        }
        if (onActivated && ["created", "searching", "offered", "accepted", "arriving", "onboard"].includes(result.status)) {
          onActivated();
          return;
        }
      }
    }
    refresh();
  }
  return <div className="act-card act-card--warn">
    <p className="act-card__title" role="status">{proposal.reason === "pickup"
      ? appText("Подача машины стала дороже", "Машина килтереү ҡиммәтләнде")
      : appText("Цена предзаказа выросла", "Алдан бирелгән заказдың хаҡы артты")}</p>
    <p className="act-card__text">{appText(`Было ${previous}. Теперь к оплате ${total}.`,
      `Элек ${previous} ине. Хәҙер ${total} түләргә.`)}</p>
    {state === "retry" && <p role="alert">{appText("Цена пока не подтверждена. Попробуй ещё раз.",
      "Хаҡ әлегә раҫланмаған. Ҡабатлап ҡара.")}</p>}
    <button type="button" className="btn-primary" disabled={disabled || state === "sending" || state === "checking"} onClick={confirm}>
      {state === "idle" || state === "retry" ? appText(`Подтвердить ${total}`, `${total} раҫларға`)
        : appText("Проверяем заказ…", "Заказды тикшерәбеҙ…")}
    </button>
  </div>;
}
