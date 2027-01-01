import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { fetchBookingDetails, fetchTripState, type ControlCallTerms, type TripState } from "../api/bookings";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { controlCallScope, readControlCallContact, retireInvalidControlCall, settleControlCall, type CallResolution } from "../api/controlCall";
import { useLang } from "../i18n/lang";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { readUnresolvedCallEpoch } from "../utils/controlCallStore";
import type { TripPassOwner } from "../utils/tripPass";
import { dayMonthClock } from "../utils/format";
import { openPhoneDialer } from "../utils/phoneDialer";

interface Props {
  bookingId: number; terms: ControlCallTerms; busy: boolean;
  onStarted: (result: ControlCallTerms) => void; onRefresh: () => void;
  recoveryOnly?: boolean;
  afterBoarding?: boolean;
}

export function ControlCallTripRecovery({ bookingId, generation, terms, busy, onRefresh }: {
  bookingId: number; generation: string; terms: TripState; busy: boolean; onRefresh: () => void;
}) {
  useEffect(() => {
    const owner = getAccountSession();
    if (!owner || owner.generation !== generation || terms.role !== "driver") return;
    const controller = new AbortController();
    void retireInvalidControlCall(bookingId, terms, owner, controller.signal).catch(() => undefined);
    return () => controller.abort();
  }, [bookingId, generation, terms]);

  if (terms.role !== "driver" || terms.status !== "onboard" || !terms.control_call_review_pending) return null;
  return <ControlCallAction bookingId={bookingId} terms={terms} busy={busy} afterBoarding
    onRefresh={onRefresh} onStarted={onRefresh} />;
}

export function OfflineControlCallAction({ bookingId, onRefresh }: { bookingId: number; onRefresh: () => void }) {
  const { appText } = useLang();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const [found, setFound] = useState<{ bookingId: number; generation: string; epoch: number | null; error?: true }>();
  useEffect(() => {
    const owner = getAccountSession();
    if (!owner || !Number.isSafeInteger(bookingId) || bookingId < 1) return;
    let alive = true;
    readUnresolvedCallEpoch(controlCallScope(bookingId, 0, owner)).then(epoch => {
      if (alive && isAccountSession(owner)) setFound({ bookingId, generation, epoch });
    }).catch(() => {
      if (alive && isAccountSession(owner)) setFound({ bookingId, generation, epoch: null, error: true });
    });
    return () => { alive = false; };
  }, [bookingId, generation]);
  if (found?.bookingId !== bookingId || found.generation !== generation) return null;
  if (found.error) return <p className="notice" role="alert">{appText(
    "Не удалось прочитать сохранённую попытку звонка.", "Һаҡланған шылтыратырға тырышыуҙы уҡып булманы.",
  )}</p>;
  if (found.epoch == null) return null;
  return <ControlCallAction bookingId={bookingId} terms={{ control_call_epoch: found.epoch }} busy={false}
    recoveryOnly onStarted={onRefresh} onRefresh={onRefresh} />;
}

export default function ControlCallAction(props: Props) {
  const { appText } = useLang();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const owner = getAccountSession();
  const epoch = props.terms.control_call_epoch;
  if (!owner || epoch == null) return (
    <div className="act-card" role="status">
      {appText("Обнови бронь, чтобы проверить звонок.", "Шылтыратыуҙы тикшерер өсөн бронде яңырт.")}
    </div>
  );
  return <CallAction key={`${generation}:${props.bookingId}:${epoch}`} {...props} epoch={epoch} owner={owner} />;
}

function CallAction({ bookingId, terms, busy, onStarted, onRefresh, owner, epoch, recoveryOnly, afterBoarding }: Props & {
  owner: TripPassOwner; epoch: number;
}) {
  const { appText } = useLang();
  const [contact, setContact] = useState<{ guardian: boolean; signal: AbortSignal }>();
  const [dialed, setDialed] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [phase, setPhase] = useState<CallResolution["phase"] | "loading">("loading");
  const lifecycle = useRef<AbortController | null>(null);
  const running = useRef<AbortSignal | null>(null);
  const [elapsed, setElapsed] = useState(() => performance.now());
  const opens = useMemo(() => terms.control_call_wait_sec == null ? Infinity :
    performance.now() + Math.max(0, terms.control_call_wait_sec) * 1000,
  [terms.control_call_epoch, terms.control_call_opens_at, terms.control_call_wait_sec]);
  const waiting = (terms.control_call_wait_sec ?? 1) > 0 && elapsed < opens;
  const contactAllowed = phase === "ready" && !busy && !waiting && !recoveryOnly && !afterBoarding &&
    terms.control_call_required === true && !terms.control_call_started &&
    !terms.control_call_review_pending && !terms.no_show_needs_arriving;
  const latest = useRef({ terms, owner, appText, onRefresh, onStarted, contactAllowed });
  latest.current = { terms, owner, appText, onRefresh, onStarted, contactAllowed };

  useEffect(() => {
    if (!contactAllowed) setContact(undefined);
  }, [contactAllowed]);
  useEffect(() => {
    if (!waiting || !Number.isFinite(opens)) return;
    const interval = window.setInterval(() => setElapsed(performance.now()), 1000);
    return () => window.clearInterval(interval);
  }, [opens, waiting]);

  async function perform(work: (signal: AbortSignal) => Promise<void>) {
    const signal = lifecycle.current?.signal;
    if (!signal || signal.aborted || running.current === signal || !isAccountSession(owner)) return;
    running.current = signal;
    setWorking(true);
    setError("");
    try {
      await work(signal);
    } finally {
      if (running.current === signal) {
        running.current = null;
        if (!signal.aborted) setWorking(false);
      }
    }
  }

  function recover(action: "restore" | "confirm" | "continue" | "retry") {
    return perform(async signal => {
      const current = latest.current;
      try {
        const scope = controlCallScope(bookingId, epoch, current.owner);
        const result = await settleControlCall(scope, current.owner, signal, action, !!current.terms.control_call_review_pending);
        if (signal.aborted || !isAccountSession(current.owner)) return;
        setPhase(result.phase);
        if (result.refusal) {
          setDialed(false);
          setError(result.refusal);
        }
        if (result.unreachable) setError(current.appText(
          "Не удалось сверить звонок. Проверь связь.", "Шылтыратыуҙы тикшереп булманы. Селтәрҙе тикшер.",
        ));
        if (result.terms) latest.current.onStarted(result.terms);
        else if (result.phase === "ready" && current.terms.control_call_started && !current.terms.control_call_review_pending) {
          latest.current.onStarted(current.terms);
        } else if (result.phase === "changed" || (!recoveryOnly && (
          (result.phase === "review" && !current.terms.control_call_review_pending) ||
          (result.phase === "continued" && !current.terms.control_call_review_continued)
        ))) latest.current.onRefresh();
      } catch {
        if (signal.aborted || !isAccountSession(current.owner)) return;
        setError(current.appText(
          "Не удалось сохранить или прочитать попытку на устройстве. Попробуй ещё раз.",
          "Шылтыратырға тырышыуҙы ҡоролмала һаҡлап йәки уҡып булманы. Ҡабатлап ҡара.",
        ));
      }
    });
  }

  useEffect(() => {
    const controller = new AbortController();
    lifecycle.current = controller;
    const restore = () => { void recover("restore"); };
    restore();
    window.addEventListener("online", restore);
    window.addEventListener("focus", restore);
    return () => {
      controller.abort();
      window.removeEventListener("online", restore);
      window.removeEventListener("focus", restore);
    };
  }, [bookingId, epoch, terms.control_call_review_pending, terms.control_call_review_continued]);

  function canUseContact(signal: AbortSignal) {
    return !signal.aborted && isAccountSession(owner) && latest.current.contactAllowed;
  }

  function showCall() {
    return perform(async signal => {
      if (!canUseContact(signal)) return;
      const unavailable = () => setError(appText(
        "Связь по этой брони сейчас недоступна.", "Был бронь буйынса бәйләнеш хәҙер мөмкин түгел.",
      ));
      try {
        const detail = await fetchBookingDetails(bookingId, signal);
        if (!canUseContact(signal)) return;
        const guardian = detail.minor_passenger === true;
        const phone = guardian ? detail.minor_guardian_phone : detail.passenger_phone;
        const number = phone?.replace(/[^0-9+]/g, "") ?? "";
        if (detail.booking_id !== bookingId || detail.role !== "driver" || detail.status !== "confirmed" ||
            !detail.contact_unlocked || !/^\+?\d{7,15}$/.test(number)) {
          unavailable();
          return;
        }
        const fresh = await fetchTripState(bookingId, signal);
        if (!canUseContact(signal)) return;
        if (fresh.role !== "driver" || fresh.status !== "confirmed" || fresh.control_call_epoch !== epoch ||
            !fresh.control_call_required || fresh.control_call_started || fresh.control_call_review_pending ||
            fresh.no_show_needs_arriving || fresh.control_call_wait_sec !== 0) {
          unavailable();
          return;
        }
        setContact({ guardian, signal });
      } catch (cause) {
        if (!signal.aborted && isAccountSession(owner)) setError(cause instanceof ApiError && cause.message ? cause.message :
          appText("Не удалось открыть контакт. Попробуй ещё раз.", "Бәйләнеште асып булманы. Ҡабатлап ҡара."));
      }
    });
  }

  function dialContact() {
    if (!contact || !canUseContact(contact.signal)) return;
    return perform(async signal => {
      setContact(undefined);
      setDialed(false);
      try {
        const fresh = await readControlCallContact(bookingId, epoch, owner, signal);
        if (!canUseContact(signal)) return;
        if (fresh.guardian !== contact.guardian || !openPhoneDialer(fresh.number)) throw new ApiError(409, "");
        setDialed(true);
      } catch (cause) {
        if (canUseContact(signal)) setError(cause instanceof ApiError && cause.message ? cause.message :
          appText("Не удалось открыть контакт. Попробуй ещё раз.", "Бәйләнеште асып булманы. Ҡабатлап ҡара."));
      }
    });
  }

  if (phase !== "ready" || terms.control_call_review_pending) {
    const displayed = phase === "ready" ? "review" : phase;
    const status = {
      loading: appText("Проверяем попытку звонка…", "Шылтыратырға тырышыуҙы тикшерәбеҙ…"),
      pending: appText("Попытка сохранена. Нужна сверка, место за пассажиром.", "Шылтыратырға тырышыу һаҡланды. Тикшереү кәрәк, урын юлсыла ҡала."),
      review: appText("Звонок на сверке. Место за пассажиром.", "Шылтыратыу тикшерелә. Урын юлсыла ҡала."),
      continuing: appText("Можно ехать дальше с остальными. Сверка ждёт связи, место за пассажиром.", "Башҡа юлсылар менән юлды дауам итеп була. Тикшереү селтәр көтә, урын юлсыла ҡала."),
      continued: appText("Можно ехать дальше с остальными. Звонок на сверке, место за пассажиром.", "Башҡа юлсылар менән юлды дауам итеп була. Шылтыратыу тикшерелә, урын юлсыла ҡала."),
      closed: appText("Сверка звонка завершена.", "Шылтыратыуҙы тикшереү тамамланды."),
      changed: appText("Условия посадки изменились. Обнови бронь.", "Ултырыу шарттары үҙгәрҙе. Бронде яңырт."),
    }[displayed];
    return (
      <div className="act-card">
        <p className="act-card__text" role="status">{status}</p>
        <div className="act-card__actions">
          {!afterBoarding && (displayed === "pending" || displayed === "review") &&
            <button className="btn-primary" type="button" disabled={busy || working} onClick={() => void recover("continue")}>
              {appText("Продолжить с остальными", "Башҡа юлсылар менән дауам итеү")}
            </button>}
          {(displayed === "pending" || displayed === "continuing" || error) &&
            <button className="btn-soft" type="button" disabled={busy || working} onClick={() => void recover("retry")}>
              {appText("Проверить статус", "Торошон тикшереү")}
            </button>}
        </div>
        {error && <p className="notice" role="alert">{error}</p>}
      </div>
    );
  }

  if (recoveryOnly || afterBoarding) return null;
  const locked = busy || working || waiting;
  return (
    <div className="act-card">
      <p className="act-card__text">{waiting
        ? appText(`Контрольный звонок с ${dayMonthClock(terms.control_call_opens_at)}.`,
                  `Тикшереү шылтыратыуы ${dayMonthClock(terms.control_call_opens_at)} ваҡытынан.`)
        : appText("После звонка подтверди попытку. После этого начнётся ожидание.",
                  "Шылтыратҡандан һуң тырышыуҙы раҫла. Шунан көтөү башлана.")}</p>
      <div className="act-card__actions">
        {contact && !locked && canUseContact(contact.signal)
          ? <button className="btn-soft" type="button" onClick={() => void dialContact()}>
              {contact.guardian ? appText("Позвонить взрослому", "Оло кешегә шылтыратырға")
                : appText("Позвонить пассажиру", "Юлсыға шылтыратыу")}
            </button>
          : <button className="btn-soft" type="button" disabled={locked || !contactAllowed} onClick={() => void showCall()}>
              {appText("Контрольный звонок", "Тикшереү шылтыратыуы")}
            </button>}
        {dialed && <button className="btn-primary" type="button" disabled={locked} onClick={() => void recover("confirm")}>
          {appText("Подтвердить попытку звонка", "Шылтыратырға тырышыуҙы раҫлау")}
        </button>}
      </div>
      {error && <p className="notice" role="alert">{error}</p>}
    </div>
  );
}
