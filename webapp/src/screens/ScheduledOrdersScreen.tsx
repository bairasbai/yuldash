// ================================================================
//  «Мои предзаказы» — такси на время. RequireAuth → /scheduled
//  (зеркало android/ScheduledOrdersScreen.kt и backend routers/instant.py:
//  GET /instant/scheduled, activate, cancel).
//
//  • маршрут + время подачи + обратный отсчёт («через 2 ч 10 мин» / «время подошло»);
//  • «Начать поиск сейчас» (activate → живой поиск) и «Отменить» с подтверждением;
//  • «Пора ехать» — уже активированные ко времени (сервер сам перевёл в поиск),
//    в том числе подхваченные из истории заказов;
//  • опрос раз в 30 с; сбой обновления виден плашкой, а не молчит.
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import TaxiGuestAccessCard from "../components/TaxiGuestAccessCard";
import TaxiPriceConsent from "../components/TaxiPriceConsent";
import { kopExactLabel } from "../utils/format";
import { ApiError, getAccountSession, getSessionGeneration } from "../api/client";
import {
  fetchScheduled,
  fetchMyOrders,
  fetchInstantOrder,
  isPassengerOrderSnapshot,
  activateScheduled,
  cancelScheduled,
  type InstantOrder,
} from "../api/instant";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton, ErrorState, EmptyStateCard } from "../components/States";
import { MobilityScreenIntro } from "../components/parcelForm";
import RouteTimeline from "../components/RouteTimeline";
import AlertDialog from "../components/AlertDialog";
import { IconClock, IconCloudOff, IconInfo } from "../components/Icons";
import { serverDate, serverMs } from "../utils/serverTime";
import { pickupStatus } from "../utils/taxiArrival";
import { preorderTimedOut, PREORDER_TIMEOUT_TITLE, PREORDER_TIMEOUT_BODY } from "../utils/taxiPreorder";

type Status = "loading" | "ready";
const REFRESH_DEADLINE_MS = 12_000; // Оба списка и детали вместе, меньше интервала опроса.

/** Воркер мог активировать предзаказ до открытия экрана — подхватываем его из истории. */
export function shouldShowActivatedScheduled(status: string, scheduledAt: string | null, waitUntil?: string | null): boolean {
  if (!scheduledAt || status === "scheduled") return false;
  const terminal = status === "done" || status === "cancelled" || status === "expired";
  const waitingQueue = status === "expired" && serverMs(waitUntil) > Date.now();
  return !terminal || waitingQueue;
}

/** Положительное время округляем вверх; 0 означает, что время подошло. */
function minutesUntil(iso: string | null, nowMs: number): number | null {
  const ms = serverMs(iso);
  if (Number.isNaN(ms)) return null;
  return Math.max(0, Math.ceil((ms - nowMs) / 60_000));
}

/** «13.09, 08:30» — formatDepart из приложения: местное время человека. */
function formatDepart(iso: string | null): string {
  const d = serverDate(iso);
  if (!d) return "—";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}, ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function CountdownChip({ minutes }: { minutes: number | null }) {
  const { appText } = useLang();
  let label: string;
  if (minutes == null) label = appText("на время", "ваҡытҡа");
  else if (minutes === 0) label = appText("Время подошло", "Ваҡыт етте");
  else if (minutes < 60) label = appText(`через ${minutes} мин`, `${minutes} мин эсендә`);
  else {
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    label = m === 0 ? appText(`через ${h} ч`, `${h} сәғәт эсендә`) : appText(`через ${h} ч ${m} мин`, `${h} сәғәт ${m} мин эсендә`);
  }
  return <span className="sched-chip">{label}</span>;
}

export default function ScheduledOrdersScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [status, setStatus] = useState<Status>("loading");
  const [rows, setRows] = useState<InstantOrder[]>([]);
  const [activated, setActivated] = useState<InstantOrder[]>([]);
  /** Данные есть, но последнее обновление не дошло — говорим прямо, отсчёт мог устареть. */
  const [stale, setStale] = useState(false);
  const [busyId, setBusyId] = useState(0);
  const [actionNote, setActionNote] = useState<{ id: number; message: string } | null>(null);
  const [cancelTarget, setCancelTarget] = useState<InstantOrder | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const request = useRef<AbortController | null>(null);
  const action = useRef<symbol | null>(null);
  const owner = useRef(getSessionGeneration());
  const confirmedScheduled = useRef(new Set<number>());
  // /scheduled выдаёт результат автоактивации один раз, /mine ограничен пятью строками.
  const shown = useRef(new Map<number, InstantOrder>());
  const [unverified, setUnverified] = useState<Set<number>>(new Set());
  const rowGeneration = owner.current;
  function openOrder(id: number) {
    if (rowGeneration === getSessionGeneration() && Number.isSafeInteger(id) && id > 0) {
      navigate("/taxi", { state: { scheduledOrderId: id, generation: rowGeneration } });
    }
  }

  const load = useCallback(async (showLoading = true) => {
    request.current?.abort();
    const ac = new AbortController();
    request.current = ac;
    const generation = getSessionGeneration();
    if (owner.current !== generation) {
      owner.current = generation;
      shown.current.clear();
      setUnverified(new Set());
      confirmedScheduled.current.clear();
      setRows([]);
      setActivated([]);
      setCancelTarget(null);
      setActionNote(null);
    }
    const current = () => {
      if (request.current !== ac) return false;
      if (generation !== getSessionGeneration()) throw new Error("Session changed");
      return true;
    };
    if (showLoading) setStatus("loading");
    let deadlineId = 0;
    const deadline = new Promise<never>((_, reject) => {
      deadlineId = window.setTimeout(() => {
        reject(new DOMException("Scheduled refresh timed out", "TimeoutError"));
        ac.abort(); // освобождаем сеть; race завершится и при зависшем разборе ответа
      }, REFRESH_DEADLINE_MS);
    });
    try {
      const loaded = await Promise.race([fetchScheduled(ac.signal), deadline]);
      if (!current()) return;
      let recent: InstantOrder[] | null;
      try {
        recent = await Promise.race([fetchMyOrders(5, ac.signal, true), deadline]);
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) throw e;
        recent = null; // сбой запроса активных заказов не означает пустой список
      }
      if (!current()) return;
      const session = getAccountSession();
      if (!session || session.generation !== generation) throw new ApiError(401, "Session changed");
      const own = (o: InstantOrder) => isPassengerOrderSnapshot(o, session.userId)
        && Number.isFinite(serverMs(o.scheduled_at)) && typeof o.from_text === "string" && typeof o.to_text === "string";
      const live = (o: InstantOrder) => shouldShowActivatedScheduled(o.status, o.scheduled_at, o.wait_until);
      const visible = new Map<number, InstantOrder>();
      // /mine прочитан позже: поиск мог начаться между двумя ответами.
      for (const o of loaded.scheduled) if (own(o) && o.status === "scheduled") visible.set(o.id, o);
      for (const o of loaded.activated) if (own(o)) visible.set(o.id, o);
      for (const o of loaded.closed ?? []) if (own(o) && preorderTimedOut(o)) visible.set(o.id, o);
      for (const o of recent ?? []) {
        if (own(o) && o.status !== "scheduled" &&
          (preorderTimedOut(o) || live(o) || shown.current.has(o.id) || visible.has(o.id))) {
          visible.set(o.id, o);
        }
      }
      // Устаревшее подтверждение недействительно уже во время чтения других заказов.
      for (const id of confirmedScheduled.current) {
        if (!recent || visible.get(id)?.status !== "scheduled") confirmedScheduled.current.delete(id);
      }
      setCancelTarget(target => target && confirmedScheduled.current.has(target.id) ? target : null);
      const missing: InstantOrder[] = [];
      for (const previous of shown.current.values()) {
        if (visible.has(previous.id)) continue;
        if (previous.status === "scheduled" || live(previous)) missing.push(previous);
        else visible.set(previous.id, previous); // уже показанный итог остаётся до ухода с экрана
      }
      const failed = new Set<number>();
      const batch = recent && !ac.signal.aborted ? missing.splice(0, 5) : [];
      const details = await Promise.all(batch.map(async ({ id }) => {
        try {
          const o = await Promise.race([fetchInstantOrder(id, ac.signal, generation), deadline]);
          if (o?.id === id && own(o)) return o;
        } catch (e) {
          if (e instanceof ApiError && e.status === 401) throw e;
          if (e instanceof ApiError && (e.status === 403 || e.status === 404)) return null;
        }
        return undefined;
      }));
      if (!current()) return;
      if (session.userId !== getAccountSession()?.userId) throw new ApiError(401, "Session changed");
      details.forEach((o, index) => {
        if (o) visible.set(o.id, o);
        else if (o === undefined) missing.push(batch[index]); // сбой не задержит следующую пятёрку
      });
      for (const previous of missing) {
        failed.add(previous.id);
        visible.set(previous.id, previous);
      }
      shown.current = visible;
      setUnverified(failed);
      const all = Array.from(visible.values());
      const scheduled = all.filter(o => o.status === "scheduled" && !failed.has(o.id));
      confirmedScheduled.current = new Set(recent ? scheduled.map(row => row.id) : []);
      setCancelTarget(target => target && confirmedScheduled.current.has(target.id) ? target : null);
      setRows(scheduled);
      setActionNote(note => note && scheduled.some(o => o.id === note.id) ? note : null);
      setActivated(all.filter(o => o.status !== "scheduled" || failed.has(o.id)));
      setStale(recent == null);
      setStatus("ready");
    } catch (e) {
      if (request.current !== ac) return;
      ac.abort();
      confirmedScheduled.current.clear();
      setCancelTarget(null);
      // 404: старый сервер. 401 и смена сессии: не оставляем карточки прошлого аккаунта.
      if (generation !== getSessionGeneration() || (e instanceof ApiError && (e.status === 404 || e.status === 401))) {
        shown.current.clear();
        setUnverified(new Set());
        setRows([]);
        setActivated([]);
        setActionNote(null);
        setStale(false);
        setStatus("ready");
      } else {
        setStale(true);
        setStatus("ready");
      }
    } finally {
      window.clearTimeout(deadlineId);
      if (request.current === ac) request.current = null;
    }
  }, []);

  const poll = useRef<number | undefined>(undefined);
  const refreshClock = useCallback(() => {
    setNowMs(Date.now());
    if (!request.current && !action.current) void load(false);
  }, [load]);
  const restartPoll = useCallback(() => {
    setNowMs(Date.now());
    window.clearInterval(poll.current);
    poll.current = window.setInterval(refreshClock, 30_000);
  }, [refreshClock]);

  useEffect(() => {
    void load();
    restartPoll();
    window.addEventListener("focus", refreshClock);
    return () => {
      window.removeEventListener("focus", refreshClock);
      action.current = null;
      confirmedScheduled.current.clear();
      window.clearInterval(poll.current);
      const pending = request.current;
      request.current = null;
      pending?.abort();
    };
  }, [load, refreshClock, restartPoll]);

  const nextDeadline = [...rows, ...activated].reduce((nearest, o) => {
    const end = serverMs(o.scheduled_pickup_deadline);
    return end > nowMs && end < nearest ? end : nearest;
  }, Infinity);
  useEffect(() => {
    if (!Number.isFinite(nextDeadline) || nextDeadline - nowMs > 30_000) return;
    const timer = window.setTimeout(refreshClock, Math.max(0, nextDeadline - Date.now()));
    return () => window.clearTimeout(timer);
  }, [nextDeadline, nowMs, refreshClock]);

  const actionFail = appText("Не получилось. Проверь интернет и повтори.", "Булманы. Интернетты тикшереп ҡабатла.");
  function serverSaid(e: unknown): string {
    return e instanceof ApiError && e.message ? e.message : actionFail;
  }

  function showTimeout(order: InstantOrder) {
    if (getSessionGeneration() !== rowGeneration) return;
    confirmedScheduled.current.delete(order.id);
    shown.current.set(order.id, order);
    setRows(rows => rows.filter(row => row.id !== order.id));
    setActivated(rows => [order, ...rows.filter(row => row.id !== order.id)]);
    void load(false);
  }

  async function act(id: number, kind: "activate" | "cancel") {
    if (action.current || rowGeneration !== owner.current || !confirmedScheduled.current.has(id)) return;
    if (serverMs(shown.current.get(id)?.scheduled_pickup_deadline) <= Date.now()) {
      refreshClock();
      return;
    }
    const generation = getSessionGeneration();
    if (generation !== owner.current) {
      void load();
      return;
    }
    const token = Symbol();
    action.current = token;
    const current = () => action.current === token && generation === getSessionGeneration();
    request.current?.abort();
    request.current = null;
    setBusyId(id);
    setActionNote(null);
    try {
      if (kind === "cancel") {
        const result = await cancelScheduled(id, generation);
        if (!current()) return;
        const session = getAccountSession();
        if (!session || session.generation !== generation || result.id !== id || result.role !== "passenger"
          || (result.passenger_id != null && result.passenger_id !== session.userId)) {
          throw new Error(actionFail);
        }
        if (preorderTimedOut(result)) {
          showTimeout(result);
          return;
        }
        if (result.status !== "cancelled") throw new Error(actionFail);
        confirmedScheduled.current.delete(id);
        shown.current.delete(id);
        setRows((cur) => cur.filter((r) => r.id !== id));
        void load(false);
        return;
      }
      const result = await activateScheduled(id);
      if (!current()) return;
      const session = getAccountSession();
      if (!session || session.generation !== generation || result.id !== id || result.role !== "passenger"
        || (result.passenger_id != null && result.passenger_id !== session.userId)) {
        void load(false);
        return;
      }
      if (result.status === "scheduled") {
        if (result.price_consent) {
          setRows(rows => rows.map(row => row.id === id ? result : row));
          restartPoll();
          return;
        }
        setActionNote({ id, message: appText("Поиск машины пока не подтверждён.", "Машина эҙләү әлегә раҫланмаған.") });
        restartPoll();
        return;
      }
      if (preorderTimedOut(result)) {
        showTimeout(result);
        return;
      }
      openOrder(id);
    } catch (e) {
      if (!current()) return;
      setActionNote({ id, message: serverSaid(e) });
      // GET списка тоже запускает поиск для наступивших заказов.
      if (e instanceof ApiError && e.status === 409 && e.code === "scheduled_return_unavailable") {
        restartPoll();
        return;
      }
      void load();
    } finally {
      if (action.current === token) {
        action.current = null;
        setBusyId(0);
        if (generation !== getSessionGeneration()) void load();
      }
    }
  }

  const empty = rows.length === 0 && activated.length === 0;
  const uncertain = stale || unverified.size > 0;
  function resultTitle(o: InstantOrder) {
    if (preorderTimedOut(o)) return appText(...PREORDER_TIMEOUT_TITLE);
    if (stale || unverified.has(o.id)) return appText("Проверить заказ", "Заказды тикшерергә");
    if (o.status === "cancelled") return o.no_show ? appText("Поездка не состоялась", "Сәфәр булманы")
      : appText("Заказ отменён", "Заказ кире алынды");
    if (o.status === "done") return appText("Поездка завершена", "Сәфәр тамамланды");
    if (o.status === "expired") return serverMs(o.wait_until) > nowMs
      ? appText("Ищем машину дальше", "Машинаны эҙләүҙе дауам итәбеҙ") : appText("Поиск завершён", "Эҙләү тамамланды");
    const pickup = pickupStatus(o, appText);
    if (pickup) return pickup.note ? `${pickup.title} · ${pickup.note}` : pickup.title;
    if (o.status === "accepted") return appText("Водитель едет к тебе", "Йөрөтөүсе һиңә килә");
    if (o.status === "onboard") return appText("Поездка началась", "Сәфәр башланды");
    return appText("Пора ехать — ищем машину", "Барыр ваҡыт — машина эҙләйбеҙ");
  }

  return (
    <>
      <SubHeader title={appText("Мои предзаказы", "Минең алдан заказдар")} onBack={() => navigate(-1)} />

      <div className="sched">
        {uncertain && !empty && (
          <p className="app-notice" role="status">
            <IconCloudOff size={20} />
            <span>{appText("Не удалось обновить — время могло измениться. Повторим через полминуты.", "Яңырта алманыҡ — ваҡыт үҙгәргән булыуы мөмкин. Ярты минуттан ҡабатлайбыҙ.")}</span>
          </p>
        )}
        <MobilityScreenIntro
          mode="taxi"
          title={appText("Такси к нужному времени", "Кәрәкле ваҡытҡа такси")}
          subtitle={appText("Здесь можно проверить или отменить предзаказ.", "Алдан заказды бында тикшерергә йәки кире алырға мөмкин.")}
          badge={appText("Предзаказ", "Алдан заказ")}
        />

        {status === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}

        {/* Ошибка — это ошибка, а не «пусто»: иначе человек заказывает такси второй раз. */}
        {status === "ready" && empty && stale && (
          <ErrorState
            onRetry={() => load()}
            title={appText("Не удалось загрузить предзаказы", "Алдан заказдарҙы йөкләп булманы")}
            hint={appText("Проверь интернет и повтори", "Интернетты тикшереп ҡабатла")}
          />
        )}

        {status === "ready" && empty && !stale && (
          <EmptyStateCard
            icon={<IconClock size={36} />}
            title={appText("Пока предзаказов нет", "Әлегә алдан заказ юҡ")}
            text={appText("Закажи такси «на время» — в экране заказа выбери «На время».", "Такси «ваҡытҡа» заказ ит — заказ экранында «Ваҡытҡа» һайла.")}
          />
        )}

        {status === "ready" && !empty && (
          <>

            {/* «Пора ехать» — активированные ко времени (сервер уже перевёл в поиск). */}
            {activated.length > 0 && (
              <>
                <h2 className="sched__title">{uncertain ? appText("Статус уточняется", "Статус асыҡлана")
                  : activated.some(o => preorderTimedOut(o) || !shouldShowActivatedScheduled(o.status, o.scheduled_at, o.wait_until))
                    ? appText("Мои предзаказы", "Минең алдан заказдар") : appText("Пора ехать", "Барыр ваҡыт")}</h2>
                {activated.map((o) => {
                  const timedOut = preorderTimedOut(o);
                  const searching = !timedOut && (["created", "searching", "offered"].includes(o.status)
                    || (o.status === "expired" && serverMs(o.wait_until) > nowMs));
                  const deadline = o.scheduled_pickup_deadline;
                  const checkDeadline = searching && deadline != null && serverMs(deadline) <= nowMs;
                  const check = unverified.has(o.id) || checkDeadline;
                  const deadlineLabel = searching && deadline && !checkDeadline ? formatDepart(deadline) : "";
                  return (
                    <button key={`act-${o.id}`} type="button" className={timedOut ? "sched-live sched-live--closed" : "sched-live"}
                      onClick={() => check ? void load(false) : openOrder(o.id)}>
                      {!stale && !check && !timedOut && shouldShowActivatedScheduled(o.status, o.scheduled_at, o.wait_until)
                        && <span className="sched-live__dot" aria-hidden />}
                      <span className="sched-live__text">
                        <strong>{checkDeadline ? appText("Проверить заказ", "Заказды тикшерергә") : resultTitle(o)}</strong>
                        <small>
                          {o.from_text.trim() || appText("Точка А", "А нөктәһе")} → {o.to_text.trim() || appText("Точка Б", "Б нөктәһе")}
                        </small>
                        {timedOut && <small className="sched-live__timeout-description">{appText(...PREORDER_TIMEOUT_BODY)}</small>}
                        {deadlineLabel && <small>{appText(`Поиск машины до ${deadlineLabel}`, `Машина эҙләү ${deadlineLabel} ваҡытына тиклем`)}</small>}
                      </span>
                      <span className="sched-live__open">{check ? appText("Повторить", "Ҡабатлау") : appText("Открыть", "Асыу")}</span>
                    </button>
                  );
                })}
              </>
            )}

            {rows.length > 0 && (
              <>
                <h2 className="sched__title">{appText("Предзаказы", "Алдан заказдар")}</h2>
                {rows.map((o) => {
                  const minutes = minutesUntil(o.scheduled_at, nowMs);
                  const near = minutes != null && minutes > 0 && minutes <= 5;
                  const deadline = o.scheduled_pickup_deadline;
                  const deadlineLabel = deadline ? formatDepart(deadline) : "";
                  const checkingDeadline = deadline != null && serverMs(deadline) <= nowMs;
                  return (
                    <article key={o.id} className={"sched-card" + (near ? " is-ready" : "")}>
                      <RouteTimeline from={o.from_text} to={o.to_text} compact />
                      {o.for_other && !stale && !checkingDeadline && <TaxiGuestAccessCard orderId={o.id} />}
                      <div className="sched-card__when">
                        <IconClock size={18} />
                        <strong>{formatDepart(o.scheduled_at)}</strong>
                        <CountdownChip minutes={minutes} />
                      </div>
                      {actionNote?.id === o.id ? (
                        <p className="rcpt-msg rcpt-msg--err">{actionNote.message}</p>
                      ) : minutes === 0 && (
                        <p className="sched-card__price">
                          {appText("Поиск машины пока не подтверждён.", "Машина эҙләү әлегә раҫланмаған.")}
                        </p>
                      )}
                      {deadlineLabel && !checkingDeadline && (
                        <p className="sched-card__price">
                          {o.price_consent
                            ? appText(`Новую цену можно принять до ${deadlineLabel}`, `Яңы хаҡты ${deadlineLabel} ваҡытына тиклем ҡабул итеп була`)
                            : appText(`Поиск машины до ${deadlineLabel}`, `Машина эҙләү ${deadlineLabel} ваҡытына тиклем`)}
                        </p>
                      )}
                      {o.price_consent ? (
                        <TaxiPriceConsent key={o.price_consent.id} order={o} generation={owner.current}
                          onActivated={() => { if (!action.current) openOrder(o.id); }}
                          onTimedOut={showTimeout}
                          checkingDeadline={checkingDeadline}
                          disabled={busyId !== 0 || stale}
                          refresh={() => { if (!action.current) void load(false); }} />
                      ) : o.price_estimate > 0 && !checkingDeadline && (
                        <p className="sched-card__price">
                          {kopExactLabel(o.passenger_price_kop ?? o.price_estimate * 100)}
                        </p>
                      )}
                      {checkingDeadline || stale ? (
                        <button type="button" className="btn-soft sched-card__btn" disabled={busyId !== 0}
                          onClick={() => { void load(false); }}>
                          {appText("Проверить заказ", "Заказды тикшерергә")}
                        </button>
                      ) : (
                          <div className="sched-card__actions">
                            {!o.price_consent && <button type="button" className="btn-primary sched-card__btn" onClick={() => void act(o.id, "activate")} disabled={busyId !== 0}>
                              {busyId === o.id ? <span className="spinner spinner--sm spinner--on-filled" aria-hidden /> : appText("Начать поиск сейчас", "Хәҙер эҙләргә")}
                            </button>}
                            <button type="button" className="btn-soft sched-card__btn" onClick={() => setCancelTarget(o)} disabled={busyId !== 0}>
                              {appText("Отменить", "Кире алыу")}
                            </button>
                          </div>
                      )}
                    </article>
                  );
                })}
              </>
            )}

            <div className="info-card sched__info">
              <span className="info-card__icon" aria-hidden><IconInfo size={22} /></span>
              <span className="info-card__main">
                <strong>{appText("Можно закрыть приложение", "Ҡушымтаны ябырға мөмкин")}</strong>
                <small>
                  {appText(
                    "Ближе к поездке открой Юлдаш и проверь, начался ли поиск машины.",
                    "Сәфәр алдынан Юлдашты ас һәм машина эҙләү башланғанмы, тикшер."
                  )}
                </small>
              </span>
            </div>
          </>
        )}
      </div>

      {cancelTarget && (
        <AlertDialog
          title={appText("Отменить предзаказ?", "Алдан заказды кире алырғамы?")}
          text={appText("Поиск машины в назначенное время не начнётся.", "Билдәләнгән ваҡытта машина эҙләү башланмаясаҡ.")}
          onClose={() => busyId === 0 && setCancelTarget(null)}
          confirm={{
            label: appText("Отменить заказ", "Заказды кире алыу"),
            tone: "danger",
            disabled: busyId !== 0,
            onClick: () => {
              const id = cancelTarget.id;
              setCancelTarget(null);
              void act(id, "cancel");
            },
          }}
          dismiss={{ label: appText("Оставить", "Ҡалдырыу"), tone: "muted", onClick: () => setCancelTarget(null), disabled: busyId !== 0 }}
        />
      )}
    </>
  );
}
