// ================================================================
//  «Сел» — посадку отмечает ВОДИТЕЛЬ (решение Александра 17.10.2026).
//  Зеркало Android RideshareBoarding.kt; сервер — bookings.py: driver-status «boarded»
//  и /bookings/{id}/boarded/undo.
//
//  Раньше пассажир сам жал «Я сел»: нажать можно было из дома, чтобы водитель уже не
//  отметил «Не пришёл», а нажатое по ошибке было не вернуть. Теперь «Сел» жмёт водитель —
//  на карточке подтверждённого пассажира («Едут с тобой») и на экране поездки.
//
//  Промахнулся карточкой — запросить исправление в первые 5 минут. Посадку снимает только
//  согласие пассажира; просьба и отказ сохраняют защиту «в пути». Сколько
//  осталось, говорит сервер (`boarding_undo_sec`): часы телефона врут на минуты, а обратный
//  отсчёт от сервера — нет. Отсчёт кончился — вместо «Отменить» показываем то, что передал
//  родитель (`children`): в кабинете это разбор («Сообщить о проблеме»).
// ================================================================
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useLang } from "../i18n/lang";
import { ApiError } from "../api/client";
import { markBoarded, undoBoarded, type BoardingResult, type BoardingUndoTerms, type BookingStatus } from "../api/bookings";
import { IconCheck } from "./Icons";
import { beginDriverClick, finishDriverClick } from "../utils/driverActions";

/** Секунды → «4:59» — сколько ещё можно отменить отметку. */
export function undoClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

type BoardingWait = { bookingKey: string; onboardAt: string | null; requestId: string | null; deadline: number | null };

function sameWaitingRequest(
  wait: BoardingWait, bookingKey: string, onboardAt: string | null, requestId: string | null,
): boolean {
  return wait.bookingKey === bookingKey && (!wait.onboardAt || !onboardAt || wait.onboardAt === onboardAt) &&
    (!requestId || !wait.requestId || wait.requestId === requestId);
}

function observeBoardingWait(
  previous: BoardingWait | null, bookingKey: string, onboardAt: string | null,
  requestId: string | null, seconds: number | undefined, now: number,
): BoardingWait {
  const current = previous && sameWaitingRequest(previous, bookingKey, onboardAt, requestId) ? previous : null;
  const deadline = typeof seconds === "number" && Number.isFinite(seconds) ? now + Math.max(0, seconds) * 1000 : null;
  return {
    bookingKey,
    onboardAt: onboardAt ?? current?.onboardAt ?? null,
    requestId: requestId ?? current?.requestId ?? null,
    deadline: deadline == null ? current?.deadline ?? null : Math.min(deadline, current?.deadline ?? deadline),
  };
}

export default function DriverBoarding({
  bookingId,
  rideId = 0,
  status,
  undoSec = 0,
  undoPending = false,
  undoTerms,
  variant = "card",
  onChanged,
  onError,
  onBoard,
  boardingBlocked = false,
  children,
}: {
  bookingId: number;
  rideId?: number;
  status: BookingStatus | string;
  /** Сколько секунд ещё можно отменить отметку — из /driver/bookings или /bookings/{id}/role. */
  undoSec?: number;
  undoPending?: boolean;
  undoTerms?: BoardingUndoTerms;
  /** «card» — карточка пассажира в кабинете («Сел»); «chip» — ряд статусов на экране поездки. */
  variant?: "card" | "chip";
  /** Отметка или отмена прошла (или сервер отказал 409) — перечитать список / состояние поездки. */
  onChanged: (result?: BoardingResult) => void | Promise<void>;
  /** Отказ сервера или сети — показывает родитель, рядом с остальными сообщениями. */
  onError: (text: string) => void;
  onBoard?: () => Promise<BoardingResult | null | undefined>;
  boardingBlocked?: boolean;
  /** Что показать «в пути», когда отменить уже нельзя (разбор в кабинете водителя). */
  children?: ReactNode;
}) {
  const { appText } = useLang();
  const [busy, setBusy] = useState(false);
  const operation = useRef<{ ticket: ReturnType<typeof beginDriverClick> } | null>(null);
  const bookingKey = `${rideId}:${bookingId}`;
  const onboardAt = undoTerms?.onboard_at ?? undoTerms?.boarding_undo_onboard_at ?? null;
  useLayoutEffect(() => {
    setBusy(false);
    return () => {
      const active = operation.current;
      operation.current = null;
      finishDriverClick(active?.ticket, false);
    };
  }, [bookingKey, onboardAt, status]);
  const [checkedAt, setCheckedAt] = useState(() => performance.now());
  const pending = undoTerms?.boarding_undo_pending ?? undoPending;
  const requestId = undoTerms?.boarding_undo_request_id ?? null;
  const waitSeconds = undoTerms?.boarding_undo_wait_sec;
  const [wait, setWait] = useState<BoardingWait | null>(() => pending && status === "onboard"
    ? observeBoardingWait(null, bookingKey, onboardAt, requestId, waitSeconds, checkedAt) : null);
  useEffect(() => {
    const now = performance.now();
    setWait(previous => pending && status === "onboard"
      ? observeBoardingWait(previous, bookingKey, onboardAt, requestId, waitSeconds, now) : null);
    setCheckedAt(now);
  }, [bookingKey, onboardAt, pending, requestId, status, waitSeconds]);
  const request = wait && sameWaitingRequest(wait, bookingKey, onboardAt, pending ? requestId : null) ? wait : null;
  const hasRequest = pending || request !== null;
  const waiting = request
    ? request.deadline === null || checkedAt < request.deadline
    : pending && (waitSeconds === undefined || !Number.isFinite(waitSeconds) || waitSeconds > 0);

  // Считаем от монотонного срока: фоновые вкладки пропускают срабатывания таймера.
  const undoDeadline = useMemo(() => performance.now() + undoSec * 1000, [bookingId, rideId, onboardAt, status, undoSec]);
  const left = Math.max(0, Math.min(undoSec, Math.ceil((undoDeadline - checkedAt) / 1000)));
  const counting = status === "onboard" && (left > 0 || (waiting && request?.deadline != null));
  useEffect(() => {
    if (!counting) return;
    const refresh = () => setCheckedAt(performance.now());
    const timer = setInterval(refresh, 1000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [counting, undoDeadline]);

  async function run(action: () => Promise<BoardingResult | null | undefined>, fail: { ru: string; ba: string }, boarding = false) {
    if (operation.current) return;
    const active = { ticket: boarding ? beginDriverClick(bookingId, rideId, false) : null };
    operation.current = active;
    setBusy(true);
    try {
      const result = await action();
      if (operation.current !== active) return;
      const ticket = active.ticket;
      active.ticket = null;
      finishDriverClick(ticket, result?.status === "onboard" || (!boarding && result != null));
      if (!result) return;
      const now = performance.now();
      setWait(previous => result.boarding_undo_pending ? observeBoardingWait(previous, bookingKey,
        result.onboard_at ?? result.boarding_undo_onboard_at ?? onboardAt,
        result.boarding_undo_request_id ?? null, result.boarding_undo_wait_sec, now) : null);
      setCheckedAt(now);
      await onChanged(result);
    } catch (e) {
      if (operation.current !== active) return;
      const ticket = active.ticket;
      active.ticket = null;
      finishDriverClick(ticket, false);
      onError(e instanceof ApiError && e.message ? e.message : appText(fail.ru, fail.ba));
      // 409 — бронь ушла вперёд (отменили, завершили, окно вышло): перечитываем правду.
      if (e instanceof ApiError && e.status === 409) await onChanged();
    } finally {
      if (operation.current === active) {
        operation.current = null;
        setBusy(false);
      }
    }
  }

  const chip = variant === "chip";
  if (status === "confirmed") {
    return (
      <button
        type="button"
        className={chip ? "chip" : "btn-soft btn-soft--sm"}
        disabled={busy || boardingBlocked}
        onClick={() =>
          void run(onBoard ?? (() => markBoarded(bookingId)), {
            ru: "Не получилось отметить. Проверь сеть.",
            ba: "Билдәләп булманы. Селтәрҙе тикшер.",
          }, true)
        }
      >
        <IconCheck size={16} /> {chip ? appText("Пассажир сел", "Пассажир ултырҙы") : appText("Сел", "Ултырҙы")}
      </button>
    );
  }
  if (status !== "onboard") return null;
  const clock = undoClock(left);
  return (
    <>
      <span className={chip ? "chip chip--on" : "notice"} role="status">
        <IconCheck size={16} /> {appText("Пассажир в машине", "Пассажир машинала")}
      </span>
      {left > 0 && !hasRequest && (
        <button
          type="button"
          className={chip ? "chip" : "btn-soft btn-soft--sm"}
          disabled={busy}
          onClick={() => {
            const now = performance.now();
            if (now >= undoDeadline) {
              setCheckedAt(now);
              return;
            }
            void run(() => undoBoarded(bookingId), {
              ru: "Не получилось отменить. Проверь сеть.",
              ba: "Кире алып булманы. Селтәрҙе тикшер.",
            });
          }}
        >
          {appText(`Исправить посадку · ${clock}`, `Ултырыуҙы төҙәтергә · ${clock}`)}
        </button>
      )}
      {waiting && <p role="status">{appText("Ждём подтверждения пассажира", "Пассажирҙың раҫлауын көтәбеҙ")}</p>}
      {!waiting && (left <= 0 || hasRequest) && children}
    </>
  );
}
