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
import TaxiPriceConsent from "../components/TaxiPriceConsent";
import { kopExactLabel } from "../utils/format";
import { ApiError, getAccountSession, getSessionGeneration } from "../api/client";
import {
  fetchScheduled,
  fetchMyOrders,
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

type Status = "loading" | "ready";
const REFRESH_DEADLINE_MS = 12_000; // Обе части списка вместе; меньше интервала опроса.

/** Воркер мог активировать предзаказ до открытия экрана — подхватываем его из истории. */
export function shouldShowActivatedScheduled(status: string, scheduledAt: string | null, waitUntil?: string | null): boolean {
  if (!scheduledAt || status === "scheduled") return false;
  const terminal = status === "done" || status === "cancelled" || status === "expired";
  const waitingQueue = !!waitUntil && status !== "done" && status !== "cancelled";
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

  const load = useCallback(async (showLoading = true) => {
    request.current?.abort();
    const ac = new AbortController();
    request.current = ac;
    const generation = getSessionGeneration();
    if (owner.current !== generation) {
      owner.current = generation;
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
      confirmedScheduled.current = new Set(recent ? loaded.scheduled.map(row => row.id) : []);
      setCancelTarget(target => target && confirmedScheduled.current.has(target.id) ? target : null);
      setRows(loaded.scheduled);
      setActionNote(note => note && loaded.scheduled.some(o => o.id === note.id) ? note : null);
      const already = recent?.filter((o) => shouldShowActivatedScheduled(o.status, o.scheduled_at, o.wait_until));
      setActivated((previous) => {
        const seen = new Set(loaded.scheduled.map((o) => o.id));
        return [...loaded.activated, ...(already ?? previous)].filter((o) => {
          if (seen.has(o.id)) return false;
          seen.add(o.id);
          return true;
        });
      });
      setStale(recent == null);
      setStatus("ready");
    } catch (e) {
      if (request.current !== ac) return;
      confirmedScheduled.current.clear();
      setCancelTarget(null);
      // 404: старый сервер. 401 и смена сессии: не оставляем карточки прошлого аккаунта.
      if (generation !== getSessionGeneration() || (e instanceof ApiError && (e.status === 404 || e.status === 401))) {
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
  const restartPoll = useCallback(() => {
    window.clearInterval(poll.current);
    poll.current = window.setInterval(() => {
      setNowMs(Date.now());
      if (!request.current && !action.current) void load(false);
    }, 30_000);
  }, [load]);

  useEffect(() => {
    void load();
    restartPoll();
    return () => {
      action.current = null;
      confirmedScheduled.current.clear();
      window.clearInterval(poll.current);
      const pending = request.current;
      request.current = null;
      pending?.abort();
    };
  }, [load, restartPoll]);

  const actionFail = appText("Не получилось. Проверь интернет и повтори.", "Булманы. Интернетты тикшереп ҡабатла.");
  function serverSaid(e: unknown): string {
    return e instanceof ApiError && e.message ? e.message : actionFail;
  }

  async function act(id: number, kind: "activate" | "cancel") {
    if (action.current || !confirmedScheduled.current.has(id)) return;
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
        if (result.id !== id || result.role !== "passenger" || result.status !== "cancelled") {
          throw new Error(actionFail);
        }
        confirmedScheduled.current.delete(id);
        setRows((cur) => cur.filter((r) => r.id !== id));
        void load(false);
        return;
      }
      const result = await activateScheduled(id);
      if (!current()) return;
      if (result.status === "scheduled") {
        if (result.price_consent) {
          const session = getAccountSession();
          if (!session || session.generation !== generation || result.id !== id || result.role !== "passenger"
            || (result.passenger_id != null && result.passenger_id !== session.userId)) {
            void load(false);
            return;
          }
          setRows(rows => rows.map(row => row.id === id ? result : row));
          restartPoll();
          return;
        }
        setActionNote({ id, message: appText("Поиск машины пока не подтверждён.", "Машина эҙләү әлегә раҫланмаған.") });
        restartPoll();
        return;
      }
      navigate("/taxi");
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

  return (
    <>
      <SubHeader title={appText("Мои предзаказы", "Минең алдан заказдар")} onBack={() => navigate(-1)} />

      <div className="sched">
        {stale && !empty && (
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
                <h2 className="sched__title">{stale ? appText("Статус уточняется", "Статус асыҡлана") : appText("Пора ехать", "Барыр ваҡыт")}</h2>
                {activated.map((o) => (
                  <button key={`act-${o.id}`} type="button" className="sched-live" onClick={() => navigate("/taxi")}>
                    <span className="sched-live__dot" aria-hidden />
                    <span className="sched-live__text">
                      <strong>
                        {stale ? appText("Проверить заказ", "Заказды тикшерергә")
                          : o.status === "accepted" || o.status === "arriving"
                          ? appText("Водитель едет к тебе", "Йөрөтөүсе һиңә килә")
                          : o.status === "onboard"
                            ? appText("Поездка началась", "Сәфәр башланды")
                            : appText("Пора ехать — ищем машину", "Барыр ваҡыт — машина эҙләйбеҙ")}
                      </strong>
                      <small>
                        {o.from_text.trim() || appText("Точка А", "А нөктәһе")} → {o.to_text.trim() || appText("Точка Б", "Б нөктәһе")}
                      </small>
                    </span>
                    <span className="sched-live__open">{appText("Открыть", "Асыу")}</span>
                  </button>
                ))}
              </>
            )}

            {rows.length > 0 && (
              <>
                <h2 className="sched__title">{appText("Предзаказы", "Алдан заказдар")}</h2>
                {rows.map((o) => {
                  const minutes = minutesUntil(o.scheduled_at, nowMs);
                  const near = minutes != null && minutes > 0 && minutes <= 5;
                  return (
                    <article key={o.id} className={"sched-card" + (near ? " is-ready" : "")}>
                      <RouteTimeline from={o.from_text} to={o.to_text} compact />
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
                      {o.price_consent ? (
                        <TaxiPriceConsent key={o.price_consent.id} order={o} generation={owner.current}
                          onActivated={() => { if (!action.current) navigate("/taxi"); }}
                          disabled={busyId !== 0 || stale} refresh={() => { if (!action.current) void load(false); }} />
                      ) : o.price_estimate > 0 && (
                        <p className="sched-card__price">
                          {kopExactLabel(o.passenger_price_kop ?? o.price_estimate * 100)}
                        </p>
                      )}
                      <div className="sched-card__actions">
                        {!o.price_consent && <button type="button" className="btn-primary sched-card__btn" onClick={() => void act(o.id, "activate")} disabled={busyId !== 0}>
                          {busyId === o.id ? <span className="spinner spinner--sm spinner--on-filled" aria-hidden /> : appText("Начать поиск сейчас", "Хәҙер эҙләргә")}
                        </button>}
                        <button type="button" className="btn-soft sched-card__btn" onClick={() => setCancelTarget(o)} disabled={busyId !== 0}>
                          {appText("Отменить", "Кире алыу")}
                        </button>
                      </div>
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
