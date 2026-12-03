import { useEffect, useMemo, useState } from "react";
import { confirmControlCall, fetchBookingDetails, type ControlCallTerms } from "../api/bookings";
import { ApiError, getSessionGeneration } from "../api/client";
import { useLang } from "../i18n/lang";
import { dayMonthClock } from "../utils/format";

export default function ControlCallAction({ bookingId, terms, busy, onStarted, onRefresh }: {
  bookingId: number; terms: ControlCallTerms; busy: boolean;
  onStarted: (result: ControlCallTerms) => void; onRefresh: () => void;
}) {
  const { appText } = useLang();
  const generation = getSessionGeneration();
  const [number, setNumber] = useState("");
  const [dialed, setDialed] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [elapsed, setElapsed] = useState(() => performance.now());
  const opens = useMemo(() => terms.control_call_wait_sec == null ? Infinity :
    performance.now() + Math.max(0, terms.control_call_wait_sec) * 1000,
  [terms.control_call_epoch, terms.control_call_opens_at, terms.control_call_wait_sec]);
  const waiting = (terms.control_call_wait_sec ?? 1) > 0 && elapsed < opens;
  useEffect(() => {
    if (!waiting || !Number.isFinite(opens)) return;
    const interval = window.setInterval(() => setElapsed(performance.now()), 1000);
    return () => window.clearInterval(interval);
  }, [opens, waiting]);

  async function showCall() {
    setWorking(true);
    setError("");
    try {
      const detail = await fetchBookingDetails(bookingId);
      if (getSessionGeneration() !== generation) return;
      const phone = detail.passenger_phone?.replace(/[^0-9+]/g, "") ?? "";
      if (detail.role !== "driver" || detail.status !== "confirmed" || !detail.contact_unlocked || !/^\+?\d{7,15}$/.test(phone)) {
        setError(appText("Связь по этой брони сейчас недоступна.", "Был бронь буйынса бәйләнеш хәҙер мөмкин түгел."));
        return;
      }
      setNumber(phone);
    } catch (cause) {
      if (getSessionGeneration() === generation) setError(cause instanceof ApiError && cause.message ? cause.message :
        appText("Не удалось открыть контакт. Попробуй ещё раз.", "Бәйләнеште асып булманы. Ҡабатлап ҡара."));
    } finally {
      setWorking(false);
    }
  }

  async function confirm() {
    if (!dialed || terms.control_call_epoch == null || getSessionGeneration() !== generation) return;
    setWorking(true);
    setError("");
    try {
      const result = await confirmControlCall(bookingId, terms.control_call_epoch, generation);
      if (getSessionGeneration() === generation) onStarted(result);
    } catch (cause) {
      if (getSessionGeneration() !== generation) return;
      if (cause instanceof ApiError && cause.status === 409) onRefresh();
      setError(cause instanceof ApiError && cause.message ? cause.message :
        appText("Не получилось подтвердить звонок. Попробуй ещё раз.", "Шылтыратыуҙы раҫлап булманы. Ҡабатлап ҡара."));
    } finally {
      setWorking(false);
    }
  }

  const locked = busy || working || waiting || terms.control_call_epoch == null;
  return (
    <div className="act-card">
      <p className="act-card__text">{waiting
        ? appText(`Контрольный звонок с ${dayMonthClock(terms.control_call_opens_at)}.`,
                  `Тикшереү шылтыратыуы ${dayMonthClock(terms.control_call_opens_at)} ваҡытынан.`)
        : appText("Позвони пассажиру и подтверди попытку. После этого начнётся ожидание.",
                  "Юлсыға шылтырат һәм шылтыратыуҙы раҫла. Шунан көтөү башлана.")}</p>
      <div className="act-card__actions">
        {number && !locked
          ? <a className="btn-soft" href={`tel:${number}`} onClick={() => { setDialed(true); setNumber(""); }}>
              {appText("Позвонить пассажиру", "Юлсыға шылтыратыу")}
            </a>
          : <button className="btn-soft" type="button" disabled={locked} onClick={() => void showCall()}>
              {appText("Контрольный звонок", "Тикшереү шылтыратыуы")}
            </button>}
        {dialed && <button className="btn-primary" type="button" disabled={locked} onClick={() => void confirm()}>
          {appText("Подтвердить попытку звонка", "Шылтыратырға тырышыуҙы раҫлау")}
        </button>}
      </div>
      {error && <p className="notice" role="alert">{error}</p>}
    </div>
  );
}
