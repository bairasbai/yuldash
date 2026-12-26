// ================================================================
//  Центр уведомлений → /notifications (RequireAuth).
//  Вкладки Все/Поездки/Сообщения/Система, непрочитанные сверху
//  (порядок с бэка), относительное время. Тап → mark-read + deep-link
//  (booking→/booking/:id, request→отклики, support→/support/:id).
//  «Прочитать всё». Все состояния: загрузка / пусто / ошибка.
// ================================================================
import { useCallback, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { useAuth } from "../auth/AuthProvider";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchNotifications,
  markAllRead,
  markRead,
  type AppNotification,
  type NotificationsOut,
  type ReadResult,
} from "../api/notifications";
import { formatRelative } from "../utils/format";
import { SubHeader } from "./ConsentsScreen";
import { LoadingList } from "../components/States";
import {
  IconChat,
  IconCar,
  IconRoute,
  IconBell,
  IconWarn,
} from "../components/Icons";

type Tab = "all" | "trips" | "delivery" | "messages" | "system";
type Load = "loading" | "ok" | "error";
type Owner = NonNullable<ReturnType<typeof getAccountSession>>;
type ReadIntent = number | "all";
type ReadProblem = { kind: "rejected" | "unknown" | "partial" };
type Queue = { tail: Promise<void>; pending: Set<ReadIntent> };

// Активированные нажатия могут завершиться после перехода по ссылке.
const readQueues = new Map<string, Queue>();

type RetiredReads = { scope: string; problems: Map<ReadIntent, ReadProblem>; unsubscribe: () => void };
let retiredReads: RetiredReads | null = null;

function forgetRetired(scope: string, confirmed: (intent: ReadIntent) => boolean) {
  const retired = retiredReads;
  if (!retired || retired.scope !== scope) return;
  for (const intent of retired.problems.keys()) {
    if (confirmed(intent)) retired.problems.delete(intent);
  }
  if (retired.problems.size) return;
  retiredReads = null;
  retired.unsubscribe();
}

function rememberRetired(owner: Owner, scope: string, intent: ReadIntent, problem: ReadProblem) {
  if (!isAccountSession(owner)) return;
  if (!retiredReads || retiredReads.scope !== scope) {
    if (retiredReads) forgetRetired(retiredReads.scope, () => true);
    const unsubscribe = subscribeSessionChanges(() => {
      if (!isAccountSession(owner)) forgetRetired(scope, () => true);
    });
    retiredReads = { scope, problems: new Map(), unsubscribe };
  }
  retiredReads.problems.set(intent, problem);
}


function confirmedRead(reply: ReadResult): boolean {
  return reply?.ok === true && Number.isSafeInteger(reply.unread) && reply.unread >= 0;
}

function validFeed(result: NotificationsOut): boolean {
  return !!result && Number.isSafeInteger(result.unread) && result.unread >= 0 &&
    Array.isArray(result.items) && result.items.every(item => item && Number.isSafeInteger(item.id) &&
      item.id > 0 && typeof item.read === "boolean") &&
    new Set(result.items.map(item => item.id)).size === result.items.length;
}

/**
 * Куда ведёт уведомление.
 *
 * Карточка пружинит под пальцем — то есть обещает переход. Если по половине событий
 * тап не ведёт никуда, человек читает «Курьер забрал посылку», жмёт и остаётся на том же
 * месте: приложение соврало. Поэтому обработаны ВСЕ виды, которые шлёт сервер
 * (`ref_kind` в backend/app), а не только те, под которые нашёлся экран за минуту.
 *
 * Часть видов ведёт не на «свою» страницу, а туда, где событие видно целиком: посылка —
 * в список доставок, такси-заказ — на экран заказа (он сам подхватит активный), долг —
 * в кабинет водителя. Это осознанно: отдельной страницы у них нет, а привести человека
 * к нужному месту важнее, чем к точному адресу.
 */
function deepLink(n: AppNotification): string | null {
  // Старые сообщения подписчикам сохранены с ref_kind=request/ride.
  // Получатель заявки — водитель, а новой поездки — пассажир.
  if (n.type === "request_watch") return "/requests-feed";
  if ((n.type === "route_watch" || n.type === "ride_seat_review") && n.ref_kind === "ride") {
    return n.ref_id ? `/rides/${n.ref_id}` : null;
  }
  switch (n.ref_kind) {
    // --- события с собственной страницей ---
    case "booking_done":
      return n.ref_id ? `/trip/${n.ref_id}` : null;
    case "booking":
      // Адрес один для обеих ролей: экран «Бронь» сам уводит водителя поездки туда, где можно
      // подтвердить (кабинет водителя / экран поездки) — см. utils/bookingLink.ts. Так же
      // работает и веб-пуш: его адрес собирает сервер и роли там нет.
      return n.ref_id ? `/booking/${n.ref_id}` : null;
    case "request":
      return n.ref_id ? `/requests/${n.ref_id}/responses` : null;
    case "request_watch":
      return "/requests-feed";
    case "support":
      return n.ref_id ? `/support/${n.ref_id}` : null;
    // Разбор — самое тяжёлое, что бывает с аккаунтом: человеку надо видеть,
    // за что именно и на какой срок.
    case "incident":
      return n.ref_id ? `/incidents/${n.ref_id}` : null;

    // --- события без своей страницы: ведём туда, где они видны ---
    case "parcel":
      return "/parcels";
    case "instant":
      return "/taxi";
    // Поездка, которую человек опубликовал сам: живёт в кабинете водителя.
    case "ride":
      return "/driver";
    // Деньги и допуск к работе: долг, списание комиссии, пауза такси.
    case "debt":
      return "/driver";
    case "taxi_apply":
      return "/taxi-onboarding";
    case "courier_apply":
      return "/courier-onboarding";
    // Деньги бизнеса: человек заплатил и ждёт ответа. Сказать «одобрено»
    // и никуда не привести — половина дела.
    case "partner":
      return "/partner";
    case "ad":
      return "/ads";
    default:
      return null;
  }
}

const TRIP_NOTICE_TYPES = ["booking", "ride_reschedule", "ride", "ride_seat_review", "taxi", "instant"];

function matchesTab(n: AppNotification, tab: Tab): boolean {
  switch (tab) {
    // «Поездки» — это ВСЁ, чем человек куда-то ехал: попутка и такси.
    // Без такси половина событий не находилась ни на одной вкладке, кроме «Все».
    case "trips":
      return TRIP_NOTICE_TYPES.includes(n.type);
    case "delivery":
      return n.type === "parcel";
    case "messages":
      return n.type === "message";
    // «Система» — всё, что не про конкретную поездку: документы, деньги, безопасность,
    // реклама, приглашения. Раньше сюда попадал только один тип из шестнадцати.
    case "system":
      return !TRIP_NOTICE_TYPES.includes(n.type) && n.type !== "parcel" && n.type !== "message";
    default:
      return true;
  }
}

/** Линиевая иконка-маркер типа (спокойная, без цветовой перегрузки). */
function TypeIcon({ n }: { n: AppNotification }) {
  if (n.ref_kind === "support") return <IconChat size={20} />;
  switch (n.type) {
    case "ride_reschedule":
    case "booking":
      return <IconCar size={20} />;
    case "ride":
    case "ride_seat_review":
      return <IconRoute size={20} />;
    case "message":
      return <IconBell size={20} />;
    default:
      return <IconBell size={20} />;
  }
}

export default function NotificationsScreen() {
  const { status, user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const owner = getAccountSession();
  if (status !== "authed" || !owner || owner.userId !== user?.id || owner.generation !== generation) return null;
  const scope = JSON.stringify([owner.userId, owner.generation]);
  return <NotificationsForAccount key={scope} account={owner} scope={scope} />;
}

function NotificationsForAccount({ account, scope }: { account: Owner; scope: string }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const [owner] = useState(() => account);

  const [items, setItems] = useState<AppNotification[]>([]);
  const itemsNow = useRef(items);
  const [summary, setSummary] = useState({ unread: 0 });
  const summaryNow = useRef(summary);
  const { unread } = summary;
  const [loadState, setLoadState] = useState<{ phase: Load }>(() => ({ phase: "loading" }));
  const loadNow = useRef(loadState);
  const state = loadState.phase;
  const [tab, setTab] = useState<Tab>("all");
  const [problems, setProblems] = useState<ReadonlyMap<ReadIntent, ReadProblem>>(new Map());
  const problemsNow = useRef(problems);
  const [refreshState, setRefreshState] = useState({ pending: false, failed: false });
  const refreshNow = useRef(refreshState);
  const [pending, setPending] = useState<ReadonlySet<ReadIntent>>(new Set());
  const lifetime = useRef<AbortController | null>(null);
  const reading = useRef<AbortController | null>(null);
  const writeVersion = useRef(0);
  const navigating = useRef(false);
  const current = useCallback(() => !!lifetime.current && isAccountSession(owner), [owner]);

  const putItems = useCallback((next: AppNotification[]) => {
    itemsNow.current = next;
    setItems(next);
  }, []);

  const putCount = useCallback((unread: number) => {
    const next = { unread };
    summaryNow.current = next;
    setSummary(next);
  }, []);

  const putLoad = useCallback((phase: Load) => {
    const next = { phase };
    loadNow.current = next;
    setLoadState(next);
  }, []);

  const putRefresh = useCallback((pending: boolean, failed: boolean) => {
    const next = { pending, failed };
    refreshNow.current = next;
    setRefreshState(next);
  }, []);

  const updateProblems = useCallback((update: (next: Map<ReadIntent, ReadProblem>) => void) => {
    const next = new Map(problemsNow.current);
    update(next);
    problemsNow.current = next;
    setProblems(next);
  }, []);

  const load = useCallback(async (verify = false) => {
    const opened = lifetime.current;
    if (!opened || !current() || reading.current) return;
    if (verify && (loadNow.current.phase !== "ok" || refreshNow.current.pending)) return;
    const importedBatch = verify && retiredReads?.scope === scope ? retiredReads.problems.get("all") : undefined;
    const shownBatch = importedBatch === problemsNow.current.get("all") ? importedBatch : undefined;
    const request = new AbortController();
    reading.current = request;
    const active = () => lifetime.current === opened && current() &&
      reading.current === request && !request.signal.aborted;
    if (verify) putRefresh(true, false);
    else putLoad("loading");
    let failed = false;

    try {
      // При обычном возврате читаем один раз после ранее активированной команды.
      await readQueues.get(scope)?.tail;
      if (!active()) return;
      const version = writeVersion.current;
      const r = await fetchNotifications(request.signal, {
        owner, allowAttempt: async () => active() && version === writeVersion.current, oneShot: verify,
      });
      if (!active() || version !== writeVersion.current) return;
      if (!validFeed(r)) throw new Error("Invalid notification feed");
      const rows = r.unread === 0 ? r.items.map(item => item.read ? item : { ...item, read: true }) : r.items;
      putItems(rows);
      putCount(r.unread);
      const observed = (intent: ReadIntent) => intent === "all" ? r.unread === 0
        : rows.some(row => row.id === intent && row.read);
      // Свежий список разрешает новое явное действие, не подтверждая прежнюю общую отметку.
      forgetRetired(scope, intent => observed(intent) || (intent === "all" && shownBatch !== undefined &&
        retiredReads?.problems.get("all") === shownBatch));
      updateProblems(next => {
        for (const [intent, problem] of next) {
          if (problem.kind !== "unknown" || intent === "all" || observed(intent)) next.delete(intent);
        }
        if (retiredReads?.scope === scope) {
          for (const [intent, problem] of retiredReads.problems) next.set(intent, problem);
        }
      });
      putLoad("ok");
    } catch {
      if (!active()) return;
      failed = true;
      if (!verify) putLoad("error");
    } finally {
      if (active()) {
        reading.current = null;
        if (verify) putRefresh(false, failed);
      }
    }
  }, [current, owner, putCount, putItems, putLoad, putRefresh, scope, updateProblems]);

  useLayoutEffect(() => {
    const opened = new AbortController();
    lifetime.current = opened;
    void load();
    return () => {
      lifetime.current = null;
      opened.abort();
      reading.current?.abort();
      reading.current = null;
    };
  }, [load]);

  const tabs: { key: Tab; label: string }[] = [
    { key: "all", label: appText("Все", "Барыһы") },
    { key: "trips", label: appText("Поездки", "Сәфәрҙәр") },
    { key: "delivery", label: appText("Доставка", "Илтеү") },
    { key: "messages", label: appText("Сообщения", "Хәбәрҙәр") },
    { key: "system", label: appText("Система", "Система") },
  ];

  const shown = useMemo(
    () => items.filter((n) => matchesTab(n, tab)),
    [items, tab]
  );

  function enqueue(intent: ReadIntent) {
    const opened = lifetime.current;
    if (!opened || !current() || reading.current || loadNow.current !== loadState || state !== "ok") return;
    const blocking = problemsNow.current.get(intent);
    if (blocking !== problems.get(intent) || blocking?.kind === "unknown" || blocking?.kind === "partial") return;
    const queue = readQueues.get(scope) ?? { tail: Promise.resolve(), pending: new Set<ReadIntent>() };
    if (queue.pending.has(intent)) return;
    queue.pending.add(intent);
    readQueues.set(scope, queue);
    setPending(new Set(queue.pending));
    writeVersion.current++;
    updateProblems(next => next.delete(intent));
    const sameOpening = () => lifetime.current === opened && current();

    const run = async () => {
      if (!isAccountSession(owner)) return;
      // Если прошедшая отметка уже подтвердила строку, повторять её нет смысла.
      if (intent !== "all" && sameOpening() && itemsNow.current.some(item => item.id === intent && item.read)) return;
      let wireAllowed = false;
      const command = { owner, allowAttempt: async () => {
        wireAllowed = isAccountSession(owner) && queue.pending.has(intent);
        return wireAllowed;
      } };
      try {
        const result = await (intent === "all" ? markAllRead(command) : markRead(intent, command));
        if (!confirmedRead(result)) throw new Error("Unconfirmed read acknowledgement");
        forgetRetired(scope, saved => saved === intent && (intent !== "all" || result.unread === 0));
        if (!sameOpening()) return;
        if (result.unread === 0 || intent !== "all") {
          putItems(itemsNow.current.map(item => !item.read && (result.unread === 0 || item.id === intent)
            ? { ...item, read: true } : item));
        }
        putCount(result.unread);
        updateProblems(next => {
          if (result.unread === 0) next.clear();
          else if (intent === "all") next.set(intent, { kind: "partial" });
        });
      } catch (failure) {
        const rejected = failure instanceof ApiError && failure.status >= 400 && failure.status < 500 && failure.status !== 408;
        const problem: ReadProblem = { kind: rejected ? "rejected" : "unknown" };
        if (sameOpening()) updateProblems(next => next.set(intent, problem));
        else if (wireAllowed) rememberRetired(owner, scope, intent, problem);
      }
    };

    const task = queue.tail.then(run).finally(() => {
      queue.pending.delete(intent);
      if (queue.tail === task) readQueues.delete(scope);
      if (sameOpening()) setPending(new Set(queue.pending));
    });
    queue.tail = task;
  }

  function open(n: AppNotification) {
    if (!current() || navigating.current || !itemsNow.current.includes(n)) return;
    if (!n.read) enqueue(n.id);
    const to = deepLink(n);
    if (to) {
      navigating.current = true;
      navigate(to);
    }
  }

  function readAll() {
    if (!navigating.current && summaryNow.current === summary && unread > 0) enqueue("all");
  }

  const unknown = [...problems.values()].some(problem => problem.kind === "unknown");
  const rejected = [...problems.values()].some(problem => problem.kind === "rejected");
  const partial = problems.get("all")?.kind === "partial";

  return (
    <>
      <SubHeader
        title={appText("Уведомления", "Хәбәрҙәр")}
        subtitle={
          state === "ok" ? (
            unread > 0
              ? appText(`${unread} новых`, `${unread} яңы`)
              : appText("Всё прочитано", "Барыһы уҡылған")
          ) : undefined
        }
        onBack={() => navigate(-1)}
      />

      <div className="chips" role="tablist" aria-label={appText("Фильтр уведомлений", "Хәбәр фильтры")}>
        {tabs.map((tb) => (
          <button
            key={tb.key}
            type="button"
            role="tab"
            aria-selected={tab === tb.key}
            className={"chip" + (tab === tb.key ? " chip--on" : "")}
            onClick={() => setTab(tb.key)}
          >
            {tb.label}
          </button>
        ))}
      </div>

      {unread > 0 && state === "ok" && (
        <button
          type="button"
          className="link-btn notif-readall"
          disabled={pending.has("all") || problems.get("all")?.kind === "unknown" || partial || refreshState.pending}
          onClick={readAll}
        >
          {appText("Прочитать всё", "Барыһын уҡылған итергә")}
        </button>
      )}

      {rejected && (
        <p className="auth__error" role="alert">
          {appText("Не получилось отметить прочитанным.", "Уҡылған тип билдәләп булманы.")}
        </p>
      )}
      {unknown && (
        <p className="auth__error" role="alert">
          {appText("Не удалось подтвердить прочтение.", "Уҡылғанын раҫлап булманы.")}
        </p>
      )}
      {partial && (
        <p role="status">{appText("Появились новые уведомления. Обнови список.", "Яңы хәбәрҙәр бар. Исемлекте яңырт.")}</p>
      )}
      {(unknown || partial) && state === "ok" && (
        <button type="button" className="link-btn" disabled={refreshState.pending} onClick={() => {
          if (refreshNow.current === refreshState && problemsNow.current === problems) void load(true);
        }}>
          {refreshState.pending ? appText("Обновляем…", "Яңыртабыҙ…") : appText("Обновить список", "Исемлекте яңыртыу")}
        </button>
      )}
      {refreshState.failed && (
        <p className="auth__error" role="alert">
          {appText("Не получилось обновить список.", "Исемлекте яңыртып булманы.")}
        </p>
      )}

      {state === "loading" && <LoadingList count={5} />}

      {state === "error" && (
        <div className="state">
          <div className="state__icon state__icon--warn"><IconWarn size={34} /></div>
          <h2>{appText("Не удалось загрузить", "Йөкләп булманы")}</h2>
          <p>{appText("Проверь соединение и попробуй снова.", "Бәйләнеште тикшереп, ҡабат ҡара.")}</p>
          <button type="button" className="btn-primary" onClick={() => {
            if (loadNow.current === loadState) void load();
          }}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}

      {state === "ok" && shown.length === 0 && (
        <div className="state">
          <div className="state__icon"><IconBell size={34} /></div>
          <h2>{appText("Пока пусто", "Әлегә буш")}</h2>
          <p>
            {appText(
              "Здесь появятся отклики на поездки, сообщения и новости Юлдаша.",
              "Бында сәфәр яуаптары, хәбәрҙәр һәм Юлдаш яңылыҡтары күренәсәк."
            )}
          </p>
        </div>
      )}

      {state === "ok" && shown.length > 0 && (
        <div className="notif-list">
          {shown.map((n) => {
            const linked = deepLink(n) !== null;
            return (
              <button
                key={n.id}
                type="button"
                className={"notif-row" + (n.read ? "" : " notif-row--unread")}
                onClick={() => open(n)}
              >
                <span className="notif-row__ico" aria-hidden><TypeIcon n={n} /></span>
                <div className="notif-row__main">
                  <div className="notif-row__title">
                    {appText(n.title_ru, n.title_ba)}
                    {!n.read && <span className="notif-dot" aria-hidden />}
                  </div>
                  {(n.body_ru || n.body_ba) && (
                    <div className="notif-row__body">{appText(n.body_ru, n.body_ba)}</div>
                  )}
                  <div className="notif-row__meta">
                    <span>{formatRelative(n.created_at, ru)}</span>
                    {linked && (
                      <span className="notif-row__open">
                        {appText("Открыть", "Асыу")} ›
                      </span>
                    )}
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      )}
    </>
  );
}
