import { useLayoutEffect, useRef, useState } from "react";
import { getAccountSession, isAccountSession } from "../api/client";
import {
  changeTaxiEarlyExit, fetchInstantOrder, isPassengerOrderSnapshot,
  type InstantOrder, type TaxiEarlyExit, type TaxiEarlyExitAction,
} from "../api/instant";
import { useLang } from "../i18n/lang";
import { driverOrderState } from "../utils/driverActiveOrder";
import { taxiRequest } from "../utils/taxiRequest";
import AlertDialog from "./AlertDialog";

export const TAXI_EARLY_EXIT_COMPLETED = [
  "Поездка завершена досрочно по просьбе пассажира.",
  "Юлсы үтенесе буйынса сәфәр иртәрәк тамамланды.",
] as const;

const states = new Set<TaxiEarlyExit["state"]>([null, "pending", "withdrawn", "declined", "confirmed", "route_changed"]);
const outcomes = {
  request: "pending",
  withdraw: "withdrawn",
  decline: "declined",
  confirm: "confirmed",
} as const;

function snapshot(order: InstantOrder | null): TaxiEarlyExit | null {
  const value = order?.early_exit;
  return value && Number.isSafeInteger(value.version) && value.version >= 0 && states.has(value.state) ? value : null;
}

function sameAssignment(next: InstantOrder | null, current: InstantOrder): next is InstantOrder {
  return !!next && next.id === current.id && next.role === current.role && next.driver_id === current.driver_id &&
    (next.reassigns ?? 0) === (current.reassigns ?? 0) &&
    (next.boarding_revision ?? 0) === (current.boarding_revision ?? 0);
}

export function isOlderEarlyExitSnapshot(next: InstantOrder, current: InstantOrder): boolean {
  const before = snapshot(current);
  if (!before || !sameAssignment(next, current)) return false;
  const after = snapshot(next);
  return after ? after.version < before.version ||
    (after.version === before.version && next.status === "onboard" && before.state !== after.state)
    : next.status === "onboard";
}

export function pendingTaxiEarlyExit(order: InstantOrder | null): boolean {
  return order?.status === "onboard" && snapshot(order)?.state === "pending";
}

type Session = NonNullable<ReturnType<typeof getAccountSession>>;
type Attempt = { initial: InstantOrder; version: number; action: TaxiEarlyExitAction; owner: Session };
type Feedback = "idle" | "sending" | "reading" | "unknown" | "failed";

function exactEffect(order: InstantOrder, attempt: Attempt): boolean {
  const state = snapshot(order);
  if (state?.version !== attempt.version + 1 || state.state !== outcomes[attempt.action]) return false;
  return attempt.action === "confirm"
    ? order.status === "done" && order.early_finish_reason === "passenger_request"
    : order.status === "onboard";
}

function canPost(order: InstantOrder, action: TaxiEarlyExitAction): boolean {
  const state = snapshot(order);
  if (order.status !== "onboard" || order.boarding_dispute_id || !state || state.state === "confirmed") return false;
  return order.role === "passenger"
    ? action === "request" ? state.state !== "pending" : action === "withdraw" && state.state === "pending"
    : order.role === "driver" && state.state === "pending" && (action === "confirm" || action === "decline");
}

export function useTaxiEarlyExit(
  order: InstantOrder | null, generation: string, canAct: () => boolean, onRead: (order: InstantOrder) => void,
) {
  const [feedback, setFeedback] = useState<Feedback>("idle");
  const latest = useRef(order);
  latest.current = order;
  const allowed = useRef(canAct);
  allowed.current = canAct;
  const deliver = useRef(onRead);
  deliver.current = onRead;
  const attempt = useRef<Attempt | null>(null);
  const inFlight = useRef<AbortController | null>(null);
  const id = order?.id;
  const role = order?.role;
  const driverId = order?.driver_id;
  const reassigns = order?.reassigns ?? 0;
  const boardingRevision = order?.boarding_revision ?? 0;
  const state = snapshot(order);

  useLayoutEffect(() => {
    setFeedback("idle");
    return () => {
      inFlight.current?.abort();
      inFlight.current = null;
      attempt.current = null;
    };
  }, [id, role, driverId, boardingRevision, reassigns, generation]);

  // A live poll can resolve the action while its own response is still missing.
  useLayoutEffect(() => {
    const pending = attempt.current;
    if (!pending || !order || !sameAssignment(order, pending.initial)) return;
    if (state && (state.version > pending.version || order.status !== "onboard")) {
      inFlight.current?.abort();
      inFlight.current = null;
      attempt.current = null;
      setFeedback("idle");
    }
  }, [order, state]);

  async function act(action?: TaxiEarlyExitAction, shownVersion?: number) {
    if (inFlight.current) return;
    let pending = attempt.current;
    if (action !== undefined) {
      const owner = getAccountSession();
      const current = latest.current;
      const currentState = snapshot(current);
      if (pending || !owner || owner.generation !== generation || !order || !sameAssignment(current, order) || !currentState ||
          currentState.version !== shownVersion || !allowed.current() || !canPost(current, action) ||
          (current.role === "driver" ? current.driver_id !== owner.userId
            : !isPassengerOrderSnapshot(current, owner.userId))) return;
      pending = { initial: current, version: currentState.version, action, owner };
    }
    if (!pending || !isAccountSession(pending.owner) || !sameAssignment(latest.current, pending.initial)) return;
    const original = pending;
    attempt.current = original;
    const controller = new AbortController();
    inFlight.current = controller;

    const current = () => inFlight.current === controller && !controller.signal.aborted &&
      isAccountSession(original.owner) && sameAssignment(latest.current, original.initial);
    const valid = (fresh: InstantOrder) => current() && sameAssignment(fresh, original.initial) &&
      (fresh.role === "driver"
        ? driverOrderState(fresh, original.initial.id, original.owner.userId) !== "unknown"
        : isPassengerOrderSnapshot(fresh, original.owner.userId)) &&
      !isOlderEarlyExitSnapshot(fresh, latest.current ?? original.initial);
    const submitStillAllowed = () => {
      const shown = latest.current;
      if (!current() || !shown || !allowed.current() || !canPost(shown, original.action) ||
          snapshot(shown)?.version !== original.version) throw new DOMException("Taxi early exit changed", "AbortError");
    };
    try {
      if (action !== undefined) {
        setFeedback("sending");
        try {
          const fresh = await taxiRequest(signal => changeTaxiEarlyExit(original.initial.id, {
            action: original.action, version: original.version,
            boarding_revision: original.initial.boarding_revision ?? 0,
            reassigns: original.initial.reassigns ?? 0,
          }, generation, signal, submitStillAllowed), controller.signal);
          if (valid(fresh) && exactEffect(fresh, original)) {
            attempt.current = null;
            deliver.current(fresh);
            setFeedback("idle");
            return;
          }
        } catch {
          // Do not send again: the server may have accepted the command.
        }
      }
      if (!current()) return;
      setFeedback("reading");
      const fresh = await taxiRequest(signal => fetchInstantOrder(original.initial.id, signal, generation), controller.signal);
      if (!valid(fresh)) return;
      const read = snapshot(fresh);
      if (!read || read.version < original.version) return;
      attempt.current = null;
      deliver.current(fresh);
      setFeedback(exactEffect(fresh, original) || read.version > original.version || fresh.status !== "onboard" ? "idle" : "failed");
    } catch {
      // A failed read leaves the same command unresolved and the button read-only.
    } finally {
      if (inFlight.current === controller) {
        if (attempt.current && current()) setFeedback("unknown");
        inFlight.current = null;
      }
    }
  }

  return {
    canFinishNormally: () => !attempt.current && !pendingTaxiEarlyExit(latest.current),
    finishBlocked: !!attempt.current || pendingTaxiEarlyExit(order),
    card: order?.status === "onboard" && state
      ? <TaxiEarlyExitCard key={`${generation}:${id}:${role}:${driverId}:${reassigns}:${boardingRevision}`}
          state={state} role={order.role} feedback={feedback} canAct={canAct()} onAct={act} />
      : null,
  };
}

function TaxiEarlyExitCard({ state, role, feedback, canAct, onAct }: {
  state: TaxiEarlyExit;
  role: InstantOrder["role"];
  feedback: Feedback;
  canAct: boolean;
  onAct: (action?: TaxiEarlyExitAction, shownVersion?: number) => Promise<void>;
}) {
  const { appText } = useLang();
  const [confirmation, setConfirmation] = useState<number | null>(null);
  const busy = feedback === "sending" || feedback === "reading";
  const pending = state.state === "pending";
  const confirmLabel = appText("Подтвердить высадку", "Төшөүҙе раҫларға");
  if (role === "driver" && !pending && feedback === "idle") return null;
  return (
    <div className="act-card">
      {pending && <p role="status">{role === "passenger"
        ? appText("Ждём подтверждения водителя", "Йөрөтөүсе раҫлауын көтәбеҙ")
        : appText("Пассажир просит закончить поездку раньше", "Юлсы сәфәрҙе иртәрәк тамамлауҙы һорай")}</p>}
      {role === "passenger" && state.state === "declined" && (
        <p role="status">{appText("Водитель не подтвердил просьбу. Поездка продолжается.", "Йөрөтөүсе үтенесте раҫламаны. Сәфәр дауам итә.")}</p>
      )}
      {role === "passenger" && state.state === "route_changed" && (
        <p role="status">{appText("Маршрут изменился. Можно попросить ещё раз.", "Маршрут үҙгәрҙе. Яңынан һорап була.")}</p>
      )}
      {feedback === "reading" && (
        <p role="status">{appText("Уточняем состояние поездки…", "Сәфәр торошон асыҡлайбыҙ…")}</p>
      )}
      {feedback === "unknown" && (
        <p role="status">{appText("Уточняем состояние поездки. Проверь связь.", "Сәфәр торошон асыҡлайбыҙ. Бәйләнеште тикшер.")}</p>
      )}
      {feedback === "failed" && (
        <p role="alert">{appText("Не получилось подтвердить действие.", "Ғәмәлде раҫлап булманы.")}</p>
      )}
      {feedback === "unknown" ? (
        <button type="button" className="btn-soft trip-btn" onClick={() => void onAct()}>
          {appText("Проверить статус поездки", "Сәфәр торошон тикшерергә")}
        </button>
      ) : role === "passenger" ? (
        <button type="button" className="btn-soft trip-btn" disabled={!canAct || busy} aria-busy={busy}
          onClick={() => void onAct(pending ? "withdraw" : "request", state.version)}>
          {pending
            ? appText("Отозвать просьбу", "Үтенесте кире алырға")
            : appText("Попросить закончить поездку", "Сәфәрҙе тамамлауҙы һорарға")}
        </button>
      ) : pending && (
        <div className="act-card__actions">
          <button type="button" className="btn-primary" disabled={!canAct || busy}
            onClick={() => setConfirmation(state.version)}>{confirmLabel}</button>
          <button type="button" className="btn-ghost" disabled={!canAct || busy}
            onClick={() => void onAct("decline", state.version)}>
            {appText("Отклонить просьбу", "Үтенесте кире ҡағырға")}
          </button>
        </div>
      )}
      {pending && canAct && !busy && feedback !== "unknown" && confirmation === state.version && (
        <AlertDialog modal title={appText("Пассажир уже вышел?", "Юлсы төштөмө?")}
          onClose={() => setConfirmation(null)}
          dismiss={{ label: appText("Назад", "Артҡа"), onClick: () => setConfirmation(null) }}
          confirm={{
            label: confirmLabel,
            onClick: () => { setConfirmation(null); void onAct("confirm", state.version); },
          }}
        />
      )}
    </div>
  );
}
