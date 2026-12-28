// ================================================================
//  💵 Оплата состоявшейся поездки. Зеркало Android PayOnlineCard.
//
//  Наличные — не «платёж», а отметка: деньги пассажир отдаёт водителю из рук
//  в руки, платформа их не держит и вернуть не может. Так у нас между своими,
//  и говорить об этом надо прямо.
//
//  У попутки нет банковских кнопок. Карта и СБП остаются только у заказа
//  такси. При неизвестном исходе сверяем квитанцию.
//
//  Оплачено — карточки нет вовсе.
// ================================================================
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { fetchReceipt } from "../api/bookings";
import { fetchTaxiReceipt } from "../api/instant";
import { trustedCardCheckoutUrl } from "../api/rideshareCardCheckout";
import {
  payBooking,
  payInstantOrder,
  type PayMethodKey,
  type PayTripResult,
} from "../api/wallet";
import { IconWallet, IconCheck } from "./Icons";
import { rememberPayment } from "../utils/pendingPayment";
import {
  bookingCommandOwner,
  recordPaidTaxiReceipt,
  hasTaxiPaymentHold,
  ownsTaxiPaymentHold,
  releaseTaxiPaymentHold,
  reserveTaxiPaymentHold,
} from "../utils/bookingCommandStore";

const RECEIPT_CHECK_DELAY_MS = 2_000;
type PaymentAttempt = {
  owner: string;
  phase: "loading" | "ready" | "waiting" | "paid";
  busy: PayMethodKey | "check" | null;
  error: string | null;
  linkUnavailable?: boolean;
  storageUnavailable?: boolean;
};

export default function PayTripCard({
  kind,
  id,
  amountLabel,
  onPaid,
  canAct,
}: {
  kind: "booking" | "order";
  id: number;
  /** Сумма человеческой строкой — считает вызывающий экран, он знает про скидку. */
  amountLabel: string;
  onPaid?: () => void;
  /** Receipt owner may change while an old button or bank request is retained. */
  canAct?: () => boolean;
}) {
  const { appText } = useLang();
  const { user } = useAuth();
  const generation = getSessionGeneration();
  const userId = user?.id;
  const createdAt = user?.created_at;
  const account = useMemo(
    () => bookingCommandOwner(userId === undefined ? null : { id: userId, created_at: createdAt }, generation),
    [userId, createdAt, generation],
  );
  const owner = `${generation}:${kind}:${id}:${kind === "order" ? account?.namespace ?? "" : ""}`;
  const currentOwner = useRef(owner);
  currentOwner.current = owner;
  const mounted = useRef(false);
  const operation = useRef<{ owner: string; controller: AbortController } | null>(null);
  const heldOwner = useRef<string | null>(null);
  const openPhase = kind === "order" ? "loading" : "ready";
  const initial: PaymentAttempt = { owner, phase: openPhase, busy: null, error: null };
  const [attempt, setAttempt] = useState(initial);
  const view = attempt.owner === owner ? attempt : initial;
  const { phase, busy, error, linkUnavailable, storageUnavailable } = view;
  const current = () => mounted.current && currentOwner.current === owner &&
    getSessionGeneration() === generation && canAct?.() !== false;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (operation.current?.owner === owner) operation.current.controller.abort();
    };
  }, [owner]);

  useEffect(() => {
    if (kind !== "order") return;
    let active = true;
    async function restore() {
      try {
        if (!account) throw new Error("Missing taxi payment owner");
        const waiting = await hasTaxiPaymentHold(account, id);
        if (active && current()) setAttempt({ owner, phase: waiting ? "waiting" : "ready", busy: null, error: null });
      } catch {
        if (active && current()) setAttempt({ owner, phase: "waiting", busy: null, error: null, storageUnavailable: true });
      }
    }
    void restore();
    return () => { active = false; };
  }, [account, id, kind, owner, canAct]);

  function start(method: PaymentAttempt["busy"]) {
    if (!current() || operation.current?.owner === owner) return null;
    const controller = new AbortController();
    operation.current = { owner, controller };
    setAttempt({ ...view, busy: method, error: null });
    return controller;
  }

  function finish(controller: AbortController) {
    if (operation.current?.controller !== controller) return;
    operation.current = null;
    if (current()) setAttempt(previous => ({ ...previous, busy: null }));
  }

  function markPaid() {
    heldOwner.current = owner;
    setAttempt({ owner, phase: "paid", busy: null, error: null });
    onPaid?.();
  }

  function waitForReceipt(error: string | null = null, linkUnavailable = false) {
    heldOwner.current = owner;
    setAttempt({ owner, phase: "waiting", busy: null, error, linkUnavailable });
  }

  async function checkReceipt() {
    if (phase !== "waiting") return;
    const controller = start("check");
    if (!controller) return;
    try {
      if (kind === "order") {
        const receipt = await fetchTaxiReceipt(id, controller.signal);
        if (!current() || receipt.order_id !== id || receipt.role !== "passenger") return;
        if (receipt.paid === true) {
          if (account) void recordPaidTaxiReceipt(account, id).catch(() => {});
          markPaid();
        } else if (account) {
          const waiting = await hasTaxiPaymentHold(account, id);
          if (!current()) return;
          if (!waiting) {
            heldOwner.current = null;
            setAttempt({ owner, phase: "ready", busy: null, error: null });
          } else if (storageUnavailable) {
            setAttempt({ ...view, storageUnavailable: false, busy: null, error: null });
          }
        }
      } else {
        const receipt = await fetchReceipt(id, controller.signal);
        if (current() && receipt.booking_id === id && receipt.role === "passenger" && receipt.paid === true) markPaid();
      }
    } catch (e) {
      if (current() && !controller.signal.aborted) {
        setAttempt({
          ...view, busy: null,
          error: appText("Квитанцию не удалось проверить. Попробуй ещё раз.", "Квитанцияны тикшереп булманы. Ҡабатлап ҡара."),
        });
      }
    } finally {
      finish(controller);
    }
  }
  const checkLatest = useRef(checkReceipt);
  checkLatest.current = checkReceipt;
  useEffect(() => {
    if (phase !== "waiting") return;
    const timer = setTimeout(() => void checkLatest.current(), RECEIPT_CHECK_DELAY_MS);
    return () => clearTimeout(timer);
  }, [owner, phase]);

  async function pay(method: PayMethodKey) {
    if (phase !== "ready" || heldOwner.current === owner || (kind === "booking" && method !== "cash")) return;
    const controller = start(method);
    if (!controller) return;
    const returnPath = window.location.pathname;
    let hold: Awaited<ReturnType<typeof reserveTaxiPaymentHold>> = null;
    let needsReconciliation = false;
    try {
      let r: PayTripResult;
      if (kind === "order") {
        if (!account) throw new Error("Missing taxi payment owner");
        const reservation = await reserveTaxiPaymentHold(account, id);
        hold = reservation;
        if (!current()) return;
        if (!reservation) {
          waitForReceipt();
          return;
        }
        r = await payInstantOrder(id, method, {
          owner: account, signal: controller.signal,
          allowAttempt: async () => {
            if (!current() || controller.signal.aborted) return false;
            const stillReserved = await ownsTaxiPaymentHold(account, reservation);
            needsReconciliation = stillReserved && current() && !controller.signal.aborted &&
              window.location.pathname === returnPath;
            return needsReconciliation;
          },
        });
      } else {
        r = await payBooking(id, method);
      }
      if (!current()) return;
      if (r.status === "paid" || r.status === "succeeded") {
        markPaid();
      } else if (method !== "cash" && r.status === "pending" && trustedCardCheckoutUrl(r.confirmation_url)) {
        waitForReceipt();
        if (window.location.pathname !== returnPath) return;
        if (typeof r.payment_id === "number" && Number.isSafeInteger(r.payment_id) && r.payment_id > 0) {
          rememberPayment(r.payment_id, "trip", returnPath);
        }
        window.location.href = r.confirmation_url;
      } else {
        waitForReceipt(null, method !== "cash" && r.status === "pending");
      }
    } catch (e) {
      // Only exact refusals known to precede a payment may release an already dispatched command.
      if (e instanceof ApiError && (e.status === 401 ||
          (e.status === 409 && e.code === "taxi_payment_not_started") ||
          (e.status === 503 && e.code === "taxi_cashless_unavailable"))) {
        needsReconciliation = false;
      }
      if (!current()) return;
      if (needsReconciliation) {
        const unavailable = method === "card" && e instanceof ApiError && e.status === 503;
        waitForReceipt(unavailable ? appText(
          "Оплата картой сейчас недоступна для повторной попытки.",
          "Карта менән түләү хәҙер мөмкин түгел, тәүҙә торошон тикшерәбеҙ."
        ) : null);
      } else if (e instanceof ApiError && e.code === "command_scope_changed") {
        waitForReceipt();
      } else if (kind === "order" && !hold) {
        setAttempt({ owner, phase: "waiting", busy: null, error: null, storageUnavailable: true });
      } else {
        setAttempt({ owner, phase: "ready", busy: method, error: e instanceof ApiError && e.message
          ? e.message : appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.") });
      }
    } finally {
      if (account && hold && !needsReconciliation) {
        try {
          await releaseTaxiPaymentHold(account, hold);
        } catch {
          if (current()) setAttempt({ owner, phase: "waiting", busy: null, error: null, storageUnavailable: true });
        }
      }
      finish(controller);
    }
  }

  if (phase === "loading") {
    return <section className="pay-trip" role="status">{appText("Проверяем…", "Тикшерәбеҙ…")}</section>;
  }
  if (phase === "paid") {
    return (
      <div className="consents__status ok" style={{ marginTop: 14 }}>
        <IconCheck size={16} /> {appText("Оплата отмечена", "Түләү билдәләнде")}
      </div>
    );
  }
  if (phase === "waiting") {
    return (
      <section className="pay-trip">
        <p role="status">{appText("Оплата пока не подтверждена", "Түләү әлегә раҫланмаған")}</p>
        {linkUnavailable && (
          <p className="pay-trip__note">
            {appText("Ссылка на оплату недоступна.", "Түләү һылтанмаһын асып булмай.")}
          </p>
        )}
        <p className="pay-trip__note">
          {storageUnavailable
            ? appText("Не удалось проверить предыдущую попытку оплаты на этом устройстве.", "Был ҡоролмала алдағы түләүҙе тикшереп булманы.")
            : appText("Проверим статус по квитанции. Пока не плати повторно.", "Торошон квитанция буйынса тикшерәбеҙ. Әлегә ҡабат түләмә.")}
        </p>
        {error && <p className="auth__error" role="alert">{error}</p>}
        <button type="button" className="btn-soft" disabled={busy !== null} onClick={() => void checkReceipt()}>
          {busy === "check" ? appText("Проверяем…", "Тикшерәбеҙ…") : appText("Проверить по квитанции", "Квитанция буйынса тикшерергә")}
        </button>
        {kind === "order" && (
          <Link className="btn-ghost" style={{ display: "inline-flex", alignItems: "center" }} to="/support">
            {appText("Написать в поддержку", "Ярҙәм хеҙмәтенә яҙырға")}
          </Link>
        )}
      </section>
    );
  }

  return (
    <section className="pay-trip">
      <div className="pay-trip__head">
        <IconWallet size={18} />
        <span>{appText("Как оплатил поездку?", "Сәфәрҙе нисек түләнең?")}</span>
        <b>{amountLabel}</b>
      </div>

      <button
        type="button"
        className="btn-primary"
        style={{ width: "100%" }}
        onClick={() => void pay("cash")}
        disabled={busy !== null}
      >
        {busy === "cash" ? appText("Отмечаем…", "Билдәләйбеҙ…") : appText("Наличными", "Наличный менән")}
      </button>
      <p className="pay-trip__note">
        {appText(
          "Деньги идут напрямую водителю — Юлдаш их не держит. Это отметка, а не платёж.",
          "Аҡса тура йөрөтөүсегә бара — Юлдаш уны тотмай. Был түләү түгел, билдәләү генә."
        )}
      </p>

      {kind === "order" && (
        <div className="field-row" style={{ marginTop: 10 }}>
          <button
            type="button"
            className="btn-soft"
            style={{ flex: 1 }}
            onClick={() => void pay("card")}
            disabled={busy !== null}
          >
            {busy === "card" ? appText("Открываем…", "Асабыҙ…") : appText("Картой", "Карта менән")}
          </button>
          <button
            type="button"
            className="btn-soft"
            style={{ flex: 1 }}
            onClick={() => void pay("sbp")}
            disabled={busy !== null}
          >
            {busy === "sbp" ? appText("Открываем…", "Асабыҙ…") : appText("СБП", "СБП")}
          </button>
        </div>
      )}

      {error && <div className="auth__error">{error}</div>}
    </section>
  );
}
