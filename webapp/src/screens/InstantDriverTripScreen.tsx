// ================================================================
//  Такси, водитель «на линии». RequireAuth → /taxi-drive
//  (зеркало backend routers/instant.py: presence, offer, accept/
//  arrived/onboard/done + taxi.py gate).
//
//  Вид — зеркало Android: пока тумблер выключен, это часть кабинета водителя
//  (тумблер «Я на линии», дашборд смены, зона); на линии — полноэкранная карта
//  со шторкой InstantDriverWaitingScreen; оффер — InstantOfferOverlay; поездка —
//  экран «Поездка» с картой сверху, после посадки — навигатор TaxiDriverOnboardNavigator;
//  финал — TaxiDriverCompletedScreen / TaxiDriverCancelledScreen.
//
//  • Гейт: одобренная заявка таксиста (580-ФЗ) — иначе → онбординг.
//  • Тумблер «Я на линии» (POST /driver/online).
//  • Пока на линии: presence-heartbeat (геолокация) + опрос оффера + спрос раз в минуту.
//  • Оффер: таймер по серверному дедлайну, «Принять»/«Пропустить» (на вебе — звук/вибро вместо звонка).
//  • Активная поездка: «Я на месте» → «Пассажир сел» → «Завершить», телефон и чат после accept.
// ================================================================
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type Ref } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, getSessionGeneration } from "../api/client";
import { canJoinTaxiLine, confirmSaved } from "../utils/taxiAdmission";
import { taxiSosState } from "../utils/sosLink";
import { fetchDriverStatus, setDriverOnline, type DriverStatus } from "../api/driver";
import { commissionLabel } from "../utils/commissionLabel";
import {
  fetchTaxiApplication,
  fetchTaxiDriverAssignment,
  isUnlocked,
  type TaxiApplication,
  sendPresence,
  fetchDriverOffer,
  fetchInstantOrder,
  acceptOrder,
  declineOrder,
  recordDeclineReason,
  DECLINE_REASONS,
  type DeclineReason,
  arrivedOrder,
  onboardOrder,
  doneOrder,
  finishBreakdownOrder,
  cancelInstantOrder,
  fetchDemand,
  fetchPretrip,
  fetchWorkday,
  fetchWorkZone,
  type InstantOrder,
  type DemandZone,
  type PretripState,
  type Workday,
  type WorkZone,
} from "../api/instant";
import { SubHeader } from "./ConsentsScreen";
import { LoadingList } from "../components/States";
import YandexMap, { type GeoPoint } from "../components/YandexMap";
import TaxiSheet, { type TaxiSheetStop } from "../components/TaxiSheet";
import RouteTimeline from "../components/RouteTimeline";
import TaxiTripProgress from "../components/TaxiTripProgress";
import AlertDialog from "../components/AlertDialog";
import { SettingsGroup, SettingSwitchRow } from "../components/cabinetUi";
import {
  IconCar,
  IconStar,
  IconPhone,
  IconChat,
  IconWarn,
  IconProfile,
  IconShield,
  IconClock,
  IconClose,
  IconCloudOff,
  IconGift,
  IconLocate,
  IconMap,
  IconPin,
  IconSearch,
} from "../components/Icons";
import { YuMoon, YuRoute } from "../components/BrandIcons";
import { formatWhen, kopExactLabel, pluralRu } from "../utils/format";
import DebtCard from "../components/DebtCard";
import WorkZoneCard from "../components/WorkZoneCard";
import TaxiDriverTripActions from "../components/TaxiDriverTripActions";
import TaxiGuestAccessCard from "../components/TaxiGuestAccessCard";
import { isOlderBoardingSnapshot, useTaxiBoardingDispute } from "../components/TaxiBoardingDispute";
import { isOlderEarlyExitSnapshot, pendingTaxiEarlyExit, useTaxiEarlyExit } from "../components/TaxiEarlyExit";
import { serverMs } from "../utils/serverTime";
import { arrivalFix, pickupPosition } from "../utils/taxiArrival";
import { taxiRequest as assignmentRequest } from "../utils/taxiRequest";
import { taxiMapPoint } from "../utils/taxiPoints";
import { TAXI_ATTEMPT_PREFIX } from "../utils/privacy";
import { track } from "../analytics";
import {
  canRestoreDriverOrder,
  driverOrderState,
  clearStoredDriverOrder,
  isCurrentDriverOrderPoll,
  isReleasedDriverOrderStatus,
} from "../utils/driverActiveOrder";
import { DriverOfferExpiry } from "../utils/driverOfferExpiry";
import { openNavigator } from "../utils/navigator";
import TaxiDriverCompleted, { passengerPayKop } from "./TaxiDriverCompletedScreen";
import TaxiDriverCancelled, { PayMethodIcon } from "./TaxiDriverCancelledScreen";
import TaxiDriverOnboardNavigator from "./TaxiDriverNavigationScreen";

type Boot = "loading" | "error" | "need-approval" | "ready";
const PRESENCE_MS = 15000;
const OFFER_POLL_MS = 3000;
const DEMAND_MS = 60000; // карта спроса — авто-обновление раз в минуту на линии
const ACTIVE_KEY = "yuldash.taxi.activeOrder";

function pendingAssignment(key: string): number | null {
  const value = localStorage.getItem(key);
  if (value === null) return null;
  const id = Number(value);
  if (!Number.isSafeInteger(id) || id <= 0) throw new Error("Invalid pending assignment");
  return id;
}

function clearAssignment(key: string | null, id: number | null) {
  if (!key || id == null) return;
  try { clearStoredDriverOrder(localStorage, key, id); } catch { /* Повторная сверка безопасна. */ }
}

/** DriverBlockedStrip: коды приходят с сервера, подписи живут здесь — язык переключается кнопкой. */
const BLOCKED_COPY: Record<string, { title: [string, string]; detail: [string, string] }> = {
  presence_denied: {
    title: ["Новые заказы недоступны", "Яңы заказдар алып булмай"],
    detail: ["Проверим ещё раз автоматически", "Үҙебеҙ ҡабатлап тикшерербеҙ"],
  },
  pretrip: {
    title: ["Подтверди готовность к смене", "Сменаға әҙерлегеңде раҫла"],
    detail: ["Открой предрейсовую проверку", "Рейс алдынан тикшереүҙе ас"],
  },
  not_approved: {
    title: ["Допуск к такси приостановлен", "Таксиға рөхсәт туҡтатылған"],
    detail: ["Проверь заявку и документы", "Ғаризаны һәм документтарҙы тикшер"],
  },
  debt: {
    title: ["Линия на паузе из-за комиссии", "Комиссия арҡаһында линия паузала"],
    detail: ["Проверь статус комиссии в кабинете", "Кабинетта комиссияның торошон тикшер"],
  },
  rest: {
    title: ["Сейчас время отдыха", "Хәҙер ял ваҡыты"],
    detail: ["Линия откроется, когда отдых закончится", "Ял бөткәс линия асыла"],
  },
  quality_pause: {
    title: ["Такси на паузе по жалобам", "Ялыуҙар буйынса такси паузала"],
    detail: ["Подробности — в Центре справедливости", "Ентеклеләр — Ғәҙеллек үҙәгендә"],
  },
  review_pause: {
    title: ["Идёт разбор — такси на паузе", "Тикшереү бара — такси паузала"],
    detail: ["Ответим, как только разберём", "Тикшереп бөткәс яуап бирербеҙ"],
  },
};

// Короткий сигнал оффера (WebAudio) + вибрация — вместо звонка на вебе.
function ringOffer() {
  try {
    const AC = (window as any).AudioContext || (window as any).webkitAudioContext;
    if (AC) {
      const ctx = new AC();
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.connect(g);
      g.connect(ctx.destination);
      o.type = "sine";
      o.frequency.value = 880;
      g.gain.setValueAtTime(0.001, ctx.currentTime);
      g.gain.exponentialRampToValueAtTime(0.25, ctx.currentTime + 0.05);
      g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.6);
      o.start();
      o.stop(ctx.currentTime + 0.65);
    }
  } catch {
    /* звук не критичен */
  }
  try {
    navigator.vibrate?.([200, 100, 200]);
  } catch {
    /* вибро не критично */
  }
}

/** «1,5» — километры с запятой (formatOfferKm). */
function km1(value: number): string {
  return value.toFixed(1).replace(".", ",");
}
/** «2 ч 15 мин» / «2 сәғ 15 мин» (instantWaitingDurationRu/Ba). */
function durationLabel(seconds: number, ru: boolean): string {
  const safe = Math.max(0, seconds);
  const h = Math.floor(safe / 3600);
  const m = Math.floor((safe % 3600) / 60);
  return ru ? `${h} ч ${m} мин` : `${h} сәғ ${m} мин`;
}
/** Полное название способа расчёта (PayMethods.title): знает и карту, и счёт. */
function payMethodTitle(method: string | undefined, appText: (ru: string, ba: string) => string): string {
  switch (method) {
    case "cash":
      return appText("Наличными", "Наличный менән");
    case "sbp":
      return appText("Переводом по СБП", "СБП аша күсереү");
    case "card":
      return appText("Картой в приложении", "Ҡушымтала карта менән");
    case "corporate":
      return appText("Корпоративный счёт", "Корпоратив иҫәп");
    default:
      return appText("Договоримся на месте", "Урында килешәбеҙ");
  }
}
function categoryTitle(cat: string, appText: (ru: string, ba: string) => string): string {
  switch (cat) {
    case "comfort":
      return appText("Комфорт", "Комфорт");
    case "business":
      return appText("Бизнес", "Бизнес");
    case "minivan":
      return appText("Минивэн", "Минивэн");
    default:
      return appText("Эконом", "Эконом");
  }
}
/** Тикающее «сейчас» раз в секунду — для живых таймеров (rememberNowMs). */
function useNowMs(active = true): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const iv = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(iv);
  }, [active]);
  return now;
}

function offerWindow(order: InstantOrder) {
  return `${order.id}:${order.offer_expires_at ?? ""}`;
}

export default function InstantDriverTripScreen() {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const [boot, setBoot] = useState<Boot>("loading");
  const account = useRef(getAccountSession()).current;
  const generation = useRef(getSessionGeneration()).current;
  // Приватный префикс очищается при выходе. Другой вход не наследует незавершённую команду.
  const assignmentKey = account ? `${TAXI_ATTEMPT_PREFIX}driver.${account.userId}.${generation}` : null;
  const breakdownKey = assignmentKey ? `${assignmentKey}.breakdown` : null;
  const [application, setApplication] = useState<TaxiApplication | null>(null);
  const [lineError, setLineError] = useState("");
  const lineChanging = useRef(false);
  const [bootAttempt, setBootAttempt] = useState(0);
  const [driver, setDriver] = useState<DriverStatus | null>(null);
  const [onlineBusy, setOnlineBusy] = useState(false);
  // Предрейсовая готовность на сегодня (580-ФЗ). null = сервер о ней не знает → блок скрыт.
  const [pretrip, setPretrip] = useState<PretripState | null>(null);
  // Смена: сколько на линии и сколько осталось до обязательного отдыха. null = сервер не знает.
  const [workday, setWorkday] = useState<Workday | null>(null);
  // Зона работы — в шапке шторки ожидания и в строке «Рабочая зона». null = не задана.
  const [zone, setZone] = useState<WorkZone | null>(null);

  const [offer, setOffer] = useState<InstantOrder | null>(null);
  // Запросы опроса могут вернуться в обратном порядке. Только новая карточка
  // меняет владельца ответа на «Принять», а пустой опрос лишь убирает её.
  const offerPoll = useRef({ requested: 0, applied: 0, lastNew: 0, visible: null as string | null });
  type ReasonPrompt = { orderId: number; eventId: number };
  const [askWhy, setAskWhy] = useState<ReasonPrompt | null>(null);
  const lastDecline = useRef<{ window: string; prompt: ReasonPrompt | null } | null>(null);
  /** Заказ берётся прямо сейчас — второй тап не должен слать второй запрос. */
  const [accepting, setAccepting] = useState(false);
  const pendingAccept = useRef(false);
  const uncertainOffer = useRef<number | null>(null);
  const [needsCheck, setNeedsCheck] = useState(false);
  const checkHeading = useRef<HTMLHeadingElement>(null);
  useLayoutEffect(() => {
    if (needsCheck) checkHeading.current?.focus();
  }, [needsCheck]);
  /** Почему не взяли: «уже взял другой» либо «проверь связь». Молчать тут нельзя. */
  const [acceptNote, setAcceptNote] = useState("");
  // Ответы старого опроса и действий не должны возвращать закрытую карточку.
  const closeOffer = useCallback(() => {
    lastDecline.current = null;
    setAskWhy(null);
    offerPoll.current.applied = offerPoll.current.requested;
    offerPoll.current.visible = null;
    offerPoll.current.lastNew = 0;
    setOffer(null);
  }, []);
  const [active, setActive] = useState<InstantOrder | null>(null);
  const focusAcceptedOrder = useRef<number | null>(null);
  const tripViewRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (focusAcceptedOrder.current == null || focusAcceptedOrder.current !== active?.id) return;
    focusAcceptedOrder.current = null;
    // После принятия кнопка экрана ожидания исчезает. Не фокусируем «Я на месте».
    const heading = tripViewRef.current?.querySelector("h1");
    if (!heading) return;
    heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
  }, [active?.id]);
  const activeIdRef = useRef<number | null>(null);
  const sosTrip = useRef<{ id: number; orderId: number | null } | null>(null);
  useLayoutEffect(() => {
    sosTrip.current = active && isUnlocked(active.status) ? {
      id: active.id,
      orderId: active.role === "driver" && account?.userId === active.driver_id ? active.id : null,
    } : null;
    return () => { sosTrip.current = null; };
  }, [active, account]);
  /** Почему прежний заказ исчез: сообщение остаётся на экране ожидания следующего. */
  const [ended, setEnded] = useState<"cancelled" | "inactive" | null>(null);
  /** Действие по активной поездке не прошло — сказать словами, а не ждать поллинга. */
  const [tripNote, setTripNote] = useState("");
  /** Кнопка фазы уже отправлена — вторая отправка не нужна. */
  const [tripBusy, setTripBusy] = useState(false);
  const [breakdownReadId, setBreakdownReadId] = useState<number | null>(null);
  const unverifiedBreakdown = useRef<number | null>(null);
  const [locating, setLocating] = useState(false);
  const arrivalRequest = useRef<AbortController | null>(null);
  const latestTrip = useRef<InstantOrder | null>(null);
  /** Позиция и в state: карта ожидания и навигатор перерисовываются по ней. */
  const [pos, setPos] = useState<GeoPoint | null>(null);
  /** Геолокацию не дали — «на линии» работать не будет. */
  const [geoNote, setGeoNote] = useState(false);
  /** Два подряд недошедших heartbeat: сервер уже может не видеть водителя. */
  const [presenceFails, setPresenceFails] = useState(0);
  const [presenceDenied, setPresenceDenied] = useState(false);
  /** Серверная причина, по которой офферов не будет, хотя тумблер включён. */
  const [offerBlocked, setOfferBlocked] = useState<string | null>(null);
  // Спрос рядом: агрегированные круги районов, без адресов и людей. Старые данные при сбое не стираем.
  const [demandZones, setDemandZones] = useState<DemandZone[]>([]);
  const [demandLoading, setDemandLoading] = useState(false);
  const [demandError, setDemandError] = useState(false);

  const activeRead = useRef({ issued: 0, applied: 0 });
  const cancelRequest = useRef<AbortController | null>(null);
  const unverifiedCancel = useRef<number | null>(null);
  useEffect(() => () => {
    cancelRequest.current?.abort();
    arrivalRequest.current?.abort();
    unverifiedCancel.current = null;
  }, [active?.id]);
  const setCurrentActive = useCallback((order: InstantOrder | null, sequence?: number) => {
    const previous = latestTrip.current;
    if (previous && order?.id === previous.id &&
        ((order.reassigns ?? 0) < (previous.reassigns ?? 0) ||
          isOlderBoardingSnapshot(order, previous) || isOlderEarlyExitSnapshot(order, previous))) return;
    if (previous && (previous.id !== order?.id || previous.status !== order.status ||
        (previous.reassigns ?? 0) !== (order.reassigns ?? 0) ||
        (previous.boarding_revision ?? 0) !== (order.boarding_revision ?? 0) ||
        (!previous.waiting_started_at && order.waiting_started_at))) {
      // Опрос уже подтвердил смену этапа или назначения. Старый замер больше не нужен.
      arrivalRequest.current?.abort();
      setTripNote("");
    }
    latestTrip.current = order;
    // Подтверждение действия закрывает все чтения, начатые до него.
    activeRead.current.applied = sequence ?? activeRead.current.issued;
    activeIdRef.current = order?.id ?? null;
    setActive(order);
    if (order?.status === "done" && order.early_finish_reason === "breakdown") {
      setDriver(driver => driver?.online ? { ...driver, online: false } : driver);
    }
  }, []);
  const boarding = useTaxiBoardingDispute(active, generation, fresh => {
    if (account && currentDriver() && activeIdRef.current === fresh.id &&
        driverOrderState(fresh, fresh.id, account.userId) !== "unknown") setCurrentActive(fresh);
  });
  const earlyExit = useTaxiEarlyExit(active, generation, () =>
    !tripBusy && !cancelRequest.current && unverifiedBreakdown.current === null && boarding.canChange() && currentDriver(),
  fresh => {
    if (account && currentDriver() && activeIdRef.current === fresh.id &&
        driverOrderState(fresh, fresh.id, account.userId) !== "unknown") setCurrentActive(fresh);
  });

  // Восстановление принятой поездки не зависит от допуска к новым заказам.
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const current = () => !signal.aborted && getSessionGeneration() === generation;
    setBoot("loading");

    async function load() {
      try {
        const assigned = await assignmentRequest(s => fetchTaxiDriverAssignment(s, generation), signal).catch(error => {
          if (error instanceof ApiError && error.status === 404) return undefined;
          throw error;
        });
        if (!current()) return;
        let pending: number | null = null;
        let pendingBreakdown: number | null = null;
        try {
          if (assignmentKey) pending = pendingAssignment(assignmentKey);
          if (breakdownKey) pendingBreakdown = pendingAssignment(breakdownKey);
        } catch (error) {
          // Сбой хранилища не должен скрывать поездку, которую уже нашёл сервер.
          if (!assigned) throw error;
        }
        const saved = assigned ?? pendingBreakdown ??
          (assigned === undefined && !pending ? Number(localStorage.getItem(ACTIVE_KEY) || 0) : null);
        if (saved) {
          if (!account) throw new Error("Missing driver session");
          const unavailable = Symbol("unavailable");
          const order = await assignmentRequest(s => fetchInstantOrder(saved, s, generation), signal).catch<typeof unavailable>(error => {
            if (error instanceof ApiError && (error.status === 403 || error.status === 404)) return unavailable;
            throw error;
          });
          if (!current()) return;
          if (canRestoreDriverOrder(activeIdRef.current, saved)) {
            if (order === unavailable) {
              clearStoredDriverOrder(localStorage, ACTIVE_KEY, saved);
              clearAssignment(breakdownKey, pendingBreakdown);
            } else {
              const state = driverOrderState(order, saved, account.userId);
              if (state === "unknown") throw new Error("Invalid driver assignment");
              if (state === "active") {
                setCurrentActive(order);
                clearAssignment(assignmentKey, pending);
                pending = null;
              } else {
                clearStoredDriverOrder(localStorage, ACTIVE_KEY, saved);
                if (saved === pendingBreakdown && order.status === "done" && order.early_finish_reason === "breakdown") {
                  setCurrentActive(order);
                }
              }
              clearAssignment(breakdownKey, pendingBreakdown);
            }
          }
        }

        // Несовпадение назначения и деталей тоже требует повторной сверки.
        if (pending) {
          uncertainOffer.current = pending;
          setNeedsCheck(true);
        }

        const [app, status] = await Promise.all([
          fetchTaxiApplication(signal, generation).catch(error => {
            if (error instanceof ApiError && error.status === 404) return null;
            throw error;
          }),
          fetchDriverStatus(signal, generation),
        ]);
        if (!current()) return;
        setApplication(app);
        const restored = latestTrip.current;
        setDriver(restored?.status === "done" && restored.early_finish_reason === "breakdown"
          ? { ...status, online: false } : status);
        setBoot(app || status.online || activeIdRef.current ? "ready" : "need-approval");
      } catch {
        if (current()) setBoot("error");
      }
    }
    void load();
    return () => controller.abort();
  }, [account, assignmentKey, breakdownKey, bootAttempt, generation, setCurrentActive]);

  // Готовность на сегодня, смена и зона — отдельными запросами: их отсутствие не должно ломать экран.
  useEffect(() => {
    if (boot !== "ready") return;
    const ac = new AbortController();
    fetchPretrip(ac.signal)
      .then(setPretrip)
      .catch(() => setPretrip(null)); // 404/403 → блок скрыт
    fetchWorkday(ac.signal)
      .then(setWorkday)
      .catch(() => setWorkday(null));
    fetchWorkZone(ac.signal)
      .then(setZone)
      .catch(() => setZone(null));
    return () => ac.abort();
  }, [boot]);

  const online = !!driver?.online && getSessionGeneration() === generation;

  // ---------------- Presence-heartbeat пока на линии ----------------
  useEffect(() => {
    const geo = navigator.geolocation;
    if (!online || !geo) {
      if (!online) setPresenceDenied(false);
      setPos(null);
      setGeoNote(online);
      setPresenceFails(0);
      return;
    }
    let alive = true;
    let fix: GeolocationPosition | null = null;
    let lastSent = 0;
    let revision = 0;
    const current = () => alive && getSessionGeneration() === generation;
    const lost = () => {
      if (!current()) return;
      revision++;
      fix = null;
      setPos(null);
      setGeoNote(true);
    };
    const fresh = (p: GeolocationPosition) =>
      p.timestamp > lastSent && p.timestamp <= Date.now() && Date.now() - p.timestamp <= PRESENCE_MS;
    const receive = (p: GeolocationPosition) => {
      if (!current() || (fix && p.timestamp < fix.timestamp)) return;
      if (!fresh(p)) return;
      revision++;
      fix = p;
      setPos({ lat: p.coords.latitude, lng: p.coords.longitude });
      setGeoNote(false);
    };
    let lastHeartbeat = 0;
    const send = (p: GeolocationPosition) => {
      const heartbeat = ++lastHeartbeat;
      lastSent = p.timestamp;
      const pos = p.coords;
      sendPresence(pos.latitude, pos.longitude)
        .then((r) => {
          if (!current() || heartbeat !== lastHeartbeat) return;
          if (r.ok) setPresenceDenied(false);
          setPresenceFails(0);
          // Смена тикает на сервере — подтягиваем её в шапку без отдельного запроса.
          setWorkday((wd) =>
            wd ? { ...wd, seconds_online: r.shift_seconds_online, remaining_sec: r.shift_remaining_sec } : wd
          );
        })
        .catch((e) => {
          // Отказ в приёме координат не меняет флаг линии. Оставляем водителю
          // возможность выключить её отдельным запросом.
          if (!current() || heartbeat !== lastHeartbeat) return;
          if (e instanceof ApiError && (e.status === 403 || e.status === 409)) {
            setPresenceFails(0);
            setPresenceDenied(true);
          } else {
            setPresenceFails((count) => Math.min(99, count + 1));
          }
        });
    };
    const options = { enableHighAccuracy: true, maximumAge: 0, timeout: 12000 };
    const id = geo.watchPosition(p => {
      const recovering = !fix;
      receive(p);
      if (recovering && fix === p && current() && fresh(p)) send(p);
    }, lost, options);
    const beat = () => {
      if (!current()) return;
      if (fix && fresh(fix)) return send(fix);
      // У стоящей машины watchPosition может молчать. Запрашиваем новый замер,
      // не продлевая присутствие повтором уже отправленной точки.
      const started = revision;
      geo.getCurrentPosition(p => {
        if (!current() || revision !== started) return;
        if (!fresh(p)) return lost();
        receive(p);
        send(p);
      }, () => { if (revision === started) lost(); }, options);
    };
    beat();
    const iv = window.setInterval(beat, PRESENCE_MS);
    return () => {
      alive = false;
      geo.clearWatch(id);
      window.clearInterval(iv);
    };
  }, [online, generation]);

  // ---------------- Опрос оффера (пока на линии и нет активной поездки) ----------------
  useEffect(() => {
    if (!online || active || needsCheck) {
      setOfferBlocked(null);
      return;
    }
    let alive = true;
    const tick = () => {
      if (getSessionGeneration() !== generation) return;
      const poll = ++offerPoll.current.requested;
      fetchDriverOffer()
        .then((r) => {
          if (!alive || getSessionGeneration() !== generation || poll <= offerPoll.current.applied) return;
          offerPoll.current.applied = poll;
          // Пустой ответ при назначении не должен открыть кнопку ухода с линии под Enter.
          // Новую карточку при этом принимаем, поздние ошибки отделяет lastNew.
          if (pendingAccept.current && !r.offer) return;
          setOfferBlocked(r.blocked ?? null);
          const next = r.offer ? offerWindow(r.offer) : null;
          // Опрос может обогнать запись отказа. Не возвращаем ту же карточку.
          if (next && next === lastDecline.current?.window) return;
          if (next && next !== offerPoll.current.visible) {
            lastDecline.current = null;
            setAskWhy(null);
            offerPoll.current.lastNew = poll;
            setAcceptNote("");
            ringOffer();
          }
          offerPoll.current.visible = next;
          setOffer(r.offer);
        })
        .catch(() => {});
    };
    tick();
    const iv = window.setInterval(tick, OFFER_POLL_MS);
    return () => {
      alive = false;
      lastDecline.current = null;
      window.clearInterval(iv);
    };
  }, [online, active, needsCheck]);

  // ---------------- Спрос рядом: раз в минуту, пока на линии без поездки ----------------
  useEffect(() => {
    if (!online || active) {
      setDemandZones([]);
      setDemandLoading(false);
      setDemandError(false);
      return;
    }
    let alive = true;
    let empty = true;
    const tick = () => {
      if (empty) setDemandLoading(true);
      fetchDemand()
        .then((d) => {
          if (!alive) return;
          empty = d.zones.length === 0;
          setDemandZones(d.zones);
          setDemandError(false);
        })
        .catch(() => {
          // 403 (не одобрен) / 404 (нет ручки) / сеть → старые данные остаются, пустые = ошибка.
          if (alive && empty) setDemandError(true);
        })
        .finally(() => alive && setDemandLoading(false));
    };
    tick();
    const iv = window.setInterval(tick, DEMAND_MS);
    return () => {
      alive = false;
      window.clearInterval(iv);
    };
  }, [online, active]);

  // ---------------- Поллинг активной поездки (статус пассажира: отмена и т.п.) ----------------
  useEffect(() => {
    if (!active || !account || driverOrderState(active, active.id, account.userId) !== "active") return;
    let alive = true;
    const orderId = active.id;
    const iv = window.setInterval(() => {
      if (cancelRequest.current || getSessionGeneration() !== generation) return;
      if (unverifiedCancel.current === orderId) return void cancelActive();
      if (unverifiedBreakdown.current === orderId) return void finishBreakdown();
      const sequence = ++activeRead.current.issued;
      const currentOrder = () => sequence > activeRead.current.applied &&
        isCurrentDriverOrderPoll(activeIdRef.current, orderId);
      fetchInstantOrder(orderId, undefined, generation)
        .then((o) => {
          if (!alive || getSessionGeneration() !== generation || !currentOrder() ||
              (latestTrip.current && (isOlderBoardingSnapshot(o, latestTrip.current) ||
                isOlderEarlyExitSnapshot(o, latestTrip.current))) ||
              driverOrderState(o, orderId, account.userId) === "unknown") return;
          if (isReleasedDriverOrderStatus(o.status)) {
            clearStoredDriverOrder(localStorage, ACTIVE_KEY, orderId);
            setTripNote("");
            setEnded(o.status === "cancelled" ? "cancelled" : "inactive");
            // Отмену показываем экраном (TaxiDriverCancelledScreen) — с маршрутом, фактами и
            // платой за подачу; «Вернуться на линию» там же. Истёкший заказ просто отпускаем.
            setCurrentActive(o.status === "cancelled" ? o : null, sequence);
            return;
          }
          setCurrentActive(o, sequence);
          if (o.status === "done") {
            clearStoredDriverOrder(localStorage, ACTIVE_KEY, orderId);
          }
        })
        .catch(error => {
          // Первая сверка могла обогнать отмену. Потеря доступа сама по себе не снимает заказ.
          if (!(error instanceof ApiError) || (error.status !== 403 && error.status !== 404) ||
              !alive || !currentDriver() || !currentOrder()) return;
          unverifiedCancel.current = orderId;
          void cancelActive();
        });
    }, OFFER_POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(iv);
    };
  }, [active?.id, active?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  async function toggleOnline() {
    const isCurrent = () => getSessionGeneration() === generation;
    if (!driver || lineChanging.current || !isCurrent()) return;
    const next = !driver.online;
    if (next && !lineAllowed) return;
    lineChanging.current = true;
    setOnlineBusy(true);
    setLineError("");
    try {
      await confirmSaved(
        () => setDriverOnline(next, generation),
        () => fetchDriverStatus(undefined, generation),
        value => value?.online === next,
        isCurrent,
      );
      if (isCurrent()) {
        if (!next) closeOffer();
        setDriver(previous => previous && { ...previous, online: next });
      }
    } catch (error) {
      if (isCurrent()) {
        setLineError(error instanceof ApiError && error.message ? error.message :
          appText("Не удалось изменить статус. Попробуй ещё раз.", "Статусты үҙгәртеп булманы. Ҡабат ҡара."));
      }
    } finally {
      lineChanging.current = false;
      if (isCurrent()) setOnlineBusy(false);
    }
  }

  function currentDriver() {
    const owner = getAccountSession();
    return !!account && owner?.generation === generation && owner.userId === account.userId;
  }

  function showAssignment(order: InstantOrder) {
    clearAssignment(assignmentKey, uncertainOffer.current ?? order.id);
    uncertainOffer.current = null;
    setNeedsCheck(false);
    focusAcceptedOrder.current = order.id;
    setCurrentActive(order);
    closeOffer();
    // Серверное назначение доступно и при отключённом хранилище.
    try { localStorage.setItem(ACTIVE_KEY, String(order.id)); } catch { /* необязательный кэш */ }
  }

  async function readAssignment(offeredId: number, retry: boolean): Promise<"accepted" | "closed"> {
    if (!account || !currentDriver()) return "closed";
    uncertainOffer.current = offeredId;
    try {
      const assigned = await assignmentRequest(s => fetchTaxiDriverAssignment(s, generation));
      if (!currentDriver()) return "closed";
      // Первый пустой ответ может обогнать запись назначения. При ручной
      // проверке дополнительно читаем исходный заказ, даже если карточка исчезла.
      if (assigned !== null || retry) {
        const id = assigned ?? offeredId;
        const unavailable = Symbol("unavailable");
        const order = await assignmentRequest(s => fetchInstantOrder(id, s, generation)).catch<typeof unavailable>(error => {
          if (assigned === null && error instanceof ApiError && (error.status === 403 || error.status === 404)) return unavailable;
          throw error;
        });
        if (!currentDriver()) return "closed";
        const state = order === unavailable ? "released" : driverOrderState(order, id, account.userId);
        if (order !== unavailable && state === "active") {
          showAssignment(order);
          return "accepted";
        }
        if (assigned === null && state === "released") {
          clearAssignment(assignmentKey, offeredId);
          uncertainOffer.current = null;
          setNeedsCheck(false);
          return "closed";
        }
      }
    } catch { /* Ошибка чтения не подтверждает отказ. */ }
    if (currentDriver()) {
      closeOffer();
      setNeedsCheck(true);
    }
    return "closed";
  }

  async function retryAssignment() {
    if (pendingAccept.current || uncertainOffer.current === null || !currentDriver()) return;
    pendingAccept.current = true;
    setAccepting(true);
    try {
      await readAssignment(uncertainOffer.current, true);
    } finally {
      pendingAccept.current = false;
      setAccepting(false);
    }
  }

  async function accept(): Promise<"accepted" | "retry" | "closed"> {
    if (!offer || !account || !assignmentKey || !currentDriver() || uncertainOffer.current !== null ||
        offer.price_consent_waiting || pendingAccept.current || offerPoll.current.visible !== offerWindow(offer)) return "closed";
    try {
      const previous = pendingAssignment(assignmentKey);
      if (previous) {
        uncertainOffer.current = previous;
        closeOffer();
        setNeedsCheck(true);
        return "closed";
      }
      localStorage.setItem(assignmentKey, String(offer.id));
      if (pendingAssignment(assignmentKey) !== offer.id) throw new Error("Intent not saved");
    } catch {
      setAcceptNote(appText("Не удалось сохранить номер заказа. Проверь память устройства.",
        "Заказ номерын һаҡлап булманы. Ҡоролма хәтерен тикшер."));
      return "retry";
    }
    pendingAccept.current = true;
    setAcceptNote("");
    setEnded(null);
    setAccepting(true);
    const startedFor = offerPoll.current.lastNew;
    try {
      const o = await assignmentRequest(s => acceptOrder(offer.id, s, generation), undefined, 30_000);
      if (!currentDriver()) return "closed";
      if (driverOrderState(o, offer.id, account.userId) !== "active") return await readAssignment(offer.id, false);
      showAssignment(o);
      return "accepted";
    } catch (e) {
      if (!currentDriver()) return "closed";
      const st = e instanceof ApiError ? e.status : -1;
      const pickupUnavailable = e instanceof ApiError && st === 503 && e.code === "pickup_position_unavailable";
      if (!pickupUnavailable && (st <= 0 || st === 408 || st >= 500)) return await readAssignment(offer.id, false);
      clearAssignment(assignmentKey, offer.id);
      if (offerPoll.current.lastNew !== startedFor) return "closed";
      if (e instanceof ApiError && st === 409 && e.code === "price_consent_required") {
        if (offerPoll.current.visible !== offerWindow(offer)) return "closed";
        offerPoll.current.applied = offerPoll.current.requested;
        setOffer({ ...offer, price_consent_waiting: true });
        return "retry";
      }
      if (pickupUnavailable) {
        setAcceptNote(appText("Обнови геопозицию и попробуй ещё раз.", "Урыныңды яңырт та ҡабатлап ҡара."));
        return offerPoll.current.visible ? "retry" : "closed";
      }
      closeOffer();
      setAcceptNote(e instanceof ApiError && e.message ? e.message :
        appText("Предложение больше недоступно", "Тәҡдим бүтән ғәмәлдә түгел"));
      return "closed";
    } finally {
      pendingAccept.current = false;
      setAccepting(false);
    }
  }

  /**
   * «Почему не взял?» — вопрос ПОСЛЕ отказа, а не вместо него.
   *
   * У оффера тикает обратный отсчёт: пока водитель за рулём выбирает причину,
   * пассажир ждёт машину, которая уже не приедет. Поэтому сначала отказываем,
   * и только потом спрашиваем — ответ необязателен.
   *
   * Без причин платформа видит только «не берут» и продолжает слать те же
   * заказы тем же людям.
   */
  async function skip(automatic = false) {
    if (!offer || !currentDriver() || pendingAccept.current || offerPoll.current.visible !== offerWindow(offer)) return;
    const { id, offer_expires_at: expiresAt } = offer;
    if (!automatic) setAcceptNote("");
    closeOffer();
    if (typeof expiresAt !== "string" || !expiresAt.trim()) return;
    const attempt = { window: offerWindow(offer), prompt: null as ReasonPrompt | null };
    lastDecline.current = attempt;
    try {
      const result = await assignmentRequest(s => declineOrder(id, expiresAt, !automatic, generation, s));
      if (automatic || lastDecline.current !== attempt || !currentDriver() || result?.id !== id) return;
      const eventId = result.decline_event_id;
      if (eventId == null || !Number.isSafeInteger(eventId) || eventId <= 0) return;
      attempt.prompt = { orderId: id, eventId };
      setAskWhy(attempt.prompt);
    } catch {
      /* Без подтверждения нет вопроса и повторного отказа. */
    }
  }

  async function finishReason(reason?: DeclineReason) {
    const attempt = lastDecline.current;
    if (!attempt || !askWhy || attempt.prompt !== askWhy || !currentDriver()) return;
    attempt.prompt = null;
    setAskWhy(null);
    if (!reason) return;
    try {
      await assignmentRequest(s => recordDeclineReason(askWhy.orderId, askWhy.eventId, reason, generation, s));
    } catch {
      /* причина — не критично: отказ уже прошёл */
    }
  }

  // ---------------- Активная поездка ----------------
  /**
   * Перечитать поездку сразу после действия, не дожидаясь круга поллинга.
   *
   * Нужно после ответа на смену адреса и после «Стоим»: водитель нажал — и должен
   * увидеть новое состояние, а не гадать, прошло ли. Ошибку глотаем: поездка жива,
   * следующий круг поллинга подтянет её сам.
   */
  function refreshActive() {
    if (!active || !account || !currentDriver() || activeIdRef.current !== active.id ||
        cancelRequest.current || unverifiedCancel.current === active.id ||
        driverOrderState(active, active.id, account.userId) !== "active") return;
    const orderId = active.id;
    const sequence = ++activeRead.current.issued;
    fetchInstantOrder(orderId, undefined, generation)
      .then((o) => {
        if (currentDriver() && sequence > activeRead.current.applied && isCurrentDriverOrderPoll(activeIdRef.current, orderId) &&
            driverOrderState(o, orderId, account.userId) !== "unknown") setCurrentActive(o, sequence);
      })
      .catch(() => {});
  }

  async function markArrival(order: InstantOrder, driverId: number) {
    const explicit = order.status === "arriving";
    const reassigns = order.reassigns ?? 0;
    const boardingRevision = order.boarding_revision ?? 0;
    if (arrivalRequest.current || (order.status !== "accepted" && !explicit) ||
        driverOrderState(order, order.id, driverId) !== "active" ||
        !Number.isSafeInteger(reassigns) || reassigns < 0 || Number.isFinite(serverMs(order.waiting_started_at))) return;
    const controller = new AbortController();
    arrivalRequest.current = controller;
    const current = () => !controller.signal.aborted && currentDriver() &&
      latestTrip.current?.id === order.id && latestTrip.current.status === order.status &&
      (latestTrip.current.reassigns ?? 0) === reassigns &&
      (latestTrip.current.boarding_revision ?? 0) === boardingRevision && !cancelRequest.current && boarding.canChange();
    const matches = (fresh: InstantOrder) => driverOrderState(fresh, order.id, driverId) !== "unknown" &&
      (fresh.reassigns ?? 0) === reassigns;
    setTripNote("");
    if (explicit) setLocating(true);
    else setTripBusy(true);
    let sending = false;
    try {
      const position = await pickupPosition(explicit, controller.signal);
      if (!current()) return;
      setTripBusy(true);
      sending = true;
      let fresh: InstantOrder;
      let failure: unknown;
      try {
        fresh = await assignmentRequest(s => arrivedOrder(order.id, reassigns, arrivalFix(position), generation, s, boardingRevision), controller.signal);
        if (!matches(fresh) || fresh.status !== "arriving") throw new Error("Invalid arrival");
      } catch (e) {
        if (!current()) return;
        failure = e;
        // Ответ мог потеряться после записи. Только чтение, без повтора команды или посадки.
        fresh = await assignmentRequest(s => fetchInstantOrder(order.id, s, generation), controller.signal)
          .catch(readError => { throw e instanceof ApiError && e.status === 409 ? e : readError; });
        if (!matches(fresh) || fresh.status === "accepted" || fresh.status === "expired") throw e;
      }
      if (!current()) return;
      setCurrentActive(fresh);
      if (explicit && fresh.status === "arriving" && !Number.isFinite(serverMs(fresh.waiting_started_at))) {
        setTripNote(failure instanceof ApiError && failure.message ? failure.message :
          appText("Не получилось подтвердить местоположение", "Урыныңды раҫлап булманы"));
      }
    } catch (e) {
      if (current()) setTripNote(e instanceof ApiError && e.message ? e.message :
        appText("Не получилось обновить поездку. Проверь сеть и повтори.", "Сәфәрҙе яңыртып булманы. Селтәрҙе тикшереп ҡабатла."));
    } finally {
      arrivalRequest.current = null;
      setLocating(false);
      if (!explicit || sending) setTripBusy(false);
    }
  }

  async function advance(next: "arrived" | "onboard" | "done") {
    if (!active || tripBusy || !account || !currentDriver() || activeIdRef.current !== active.id || !boarding.canChange() ||
        (active.boarding_revision ?? 0) !== (latestTrip.current?.boarding_revision ?? 0)) return;
    if (next === "done" && (!earlyExit.canFinishNormally() || pendingTaxiEarlyExit(latestTrip.current))) return;
    if (unverifiedCancel.current === active.id) return void cancelActive();
    if (unverifiedBreakdown.current === active.id || cancelRequest.current) return;
    if (next === "arrived") return markArrival(active, account.userId);
    arrivalRequest.current?.abort();
    setTripBusy(true);
    try {
      const fn = next === "onboard" ? onboardOrder : doneOrder;
      const o = await fn(active.id, active.boarding_revision ?? 0, generation);
      if (!currentDriver() || activeIdRef.current !== active.id) return;
      if (driverOrderState(o, active.id, account.userId) === "unknown") throw new Error("Invalid trip update");
      if (latestTrip.current && isOlderBoardingSnapshot(o, latestTrip.current)) return;
      setCurrentActive(o);
      setTripNote("");
      // «Готово» — экран финала (доход, оценка пассажира); чек — кнопкой с него.
      if (o.status === "done") clearStoredDriverOrder(localStorage, ACTIVE_KEY, o.id);
    } catch (e) {
      // Молчать нельзя, особенно на «Завершить»: водитель уверен, что закрыл
      // поездку, убирает телефон и уезжает — а заказ висит открытым.
      setTripNote(
        e instanceof ApiError && e.message
          ? e.message
          : appText(
              "Не получилось обновить поездку. Проверь сеть и повтори.",
              "Сәфәрҙе яңыртып булманы. Селтәрҙе тикшереп ҡабатла."
            )
      );
    } finally {
      setTripBusy(false);
    }
  }

  async function finishBreakdown(shareLocation?: boolean) {
    if (!active || active.status !== "onboard" || !account || !currentDriver() ||
        activeIdRef.current !== active.id || cancelRequest.current) return;
    const id = active.id;
    const needsRead = unverifiedBreakdown.current === id;
    const sending = shareLocation !== undefined;
    const boardingRevision = active.boarding_revision ?? 0;
    const reassigns = active.reassigns ?? 0;
    const canSend = () => latestTrip.current?.id === id && latestTrip.current.status === "onboard" &&
      (latestTrip.current.reassigns ?? 0) === reassigns &&
      (latestTrip.current.boarding_revision ?? 0) === boardingRevision && boarding.canChange();
    if (sending ? needsRead || tripBusy || unverifiedCancel.current === id || !canSend() : !needsRead) return;

    const controller = new AbortController();
    cancelRequest.current = controller;
    activeRead.current.applied = activeRead.current.issued;
    const current = () => !controller.signal.aborted && currentDriver() && activeIdRef.current === id;
    const valid = (order: InstantOrder) =>
      driverOrderState(order, id, account.userId) !== "unknown" &&
      (!latestTrip.current || !isOlderBoardingSnapshot(order, latestTrip.current));
    const apply = (order: InstantOrder) => {
      unverifiedBreakdown.current = null;
      clearAssignment(breakdownKey, id);
      setBreakdownReadId(null);
      setCurrentActive(order.status === "expired" ? null : order);
      if (["done", "cancelled", "expired"].includes(order.status)) {
        clearStoredDriverOrder(localStorage, ACTIVE_KEY, id);
      }
    };
    setTripBusy(true);
    try {
      if (sending) {
        const position = shareLocation ? await pickupPosition(true, controller.signal) : null;
        const permission = position
          ? await navigator.permissions?.query({ name: "geolocation" }).catch(() => undefined)
          : undefined;
        if (!current() || !canSend()) return;
        const fix = !permission || permission.state === "granted" ? arrivalFix(position) : null;
        unverifiedBreakdown.current = id;
        if (breakdownKey) {
          try { localStorage.setItem(breakdownKey, String(id)); } catch { /* Сверка также доступна на открытом экране. */ }
        }
        setBreakdownReadId(id);
        try {
          const order = await assignmentRequest(signal => finishBreakdownOrder(
            id, boardingRevision, reassigns, fix ? { ...fix, shared: true } : null, generation, signal,
          ), controller.signal);
          if (!current()) return;
          if (valid(order) && order.status === "done" && order.early_finish_reason === "breakdown") {
            apply(order);
            setTripNote("");
            return;
          }
        } catch { /* Сохранение могло пройти до потери ответа. */ }
      }
      if (!current()) return;
      setTripNote(appText(
        "Уточняем, завершилась ли поездка. Проверь связь.",
        "Сәфәрҙең тамамланыуын тикшерәбеҙ. Бәйләнеште тикшер.",
      ));
      const fresh = await assignmentRequest(signal => fetchInstantOrder(id, signal, generation), controller.signal);
      if (!current() || !valid(fresh)) return;
      apply(fresh);
      setTripNote(fresh.status === "onboard" ? appText(
        "Поездка ещё в пути. Можно снова подтвердить завершение.",
        "Сәфәр әле юлда. Тамамлауҙы яңынан раҫларға мөмкин.",
      ) : "");
    } catch {
      if (current()) setTripNote(appText(
        "Завершение пока не подтверждено. Проверь статус поездки.",
        "Тамамлау әлегә раҫланманы. Сәфәр торошон тикшер.",
      ));
    } finally {
      if (cancelRequest.current === controller) {
        cancelRequest.current = null;
        setTripBusy(false);
      }
    }
  }

  // Без причины — только сверка после потери ответа, в том числе из опроса.
  async function cancelActive(reason?: "driver_cancel" | "no_show") {
    if (!active || !account || !currentDriver() || activeIdRef.current !== active.id || cancelRequest.current ||
        (reason && (tripBusy || !boarding.canChange() ||
          (active.boarding_revision ?? 0) !== (latestTrip.current?.boarding_revision ?? 0) ||
          unverifiedBreakdown.current === active.id)) ||
        driverOrderState(active, active.id, account.userId) !== "active") return;
    const id = active.id;
    const boardingRevision = active.boarding_revision ?? 0;
    if (!reason && unverifiedCancel.current !== id) return;
    arrivalRequest.current?.abort();
    const controller = new AbortController();
    cancelRequest.current = controller;
    activeRead.current.applied = activeRead.current.issued;
    const current = () => !controller.signal.aborted && currentDriver() && activeIdRef.current === id;
    const close = (final: InstantOrder | null) => {
      clearStoredDriverOrder(localStorage, ACTIVE_KEY, id);
      unverifiedCancel.current = null;
      setTripNote("");
      setCurrentActive(final);
    };
    const uncertain = appText("Уточняем, отменилась ли поездка. Проверь связь.", "Сәфәрҙең кире алыныуын тикшерәбеҙ. Бәйләнеште тикшер.");
    setTripBusy(true);
    try {
      let failure = appText("Не получилось отменить. Проверь сеть и повтори.", "Кире алып булманы. Селтәрҙе тикшереп ҡабатла.");
      if (reason && unverifiedCancel.current !== id) {
        unverifiedCancel.current = id;
        const result = await assignmentRequest(s => cancelInstantOrder(id, reason, generation, s, boardingRevision), controller.signal)
          .catch(error => {
            if (error instanceof ApiError && error.message) failure = error.message;
            return null;
          });
        if (!current()) return;
        if (result?.id === id && result.role === "driver" && result.status === "cancelled" &&
            (latestTrip.current?.boarding_revision ?? 0) === boardingRevision) {
          if ("driver_released" in result) {
            if (result.driver_released === true && result.from_text === "" && result.to_text === "") {
              track("instant_order_cancel");
              return close(null);
            }
          } else if (driverOrderState(result, id, account.userId) === "released") {
            track("instant_order_cancel");
            return close(result);
          }
        }
      }
      const assigned = await assignmentRequest(s => fetchTaxiDriverAssignment(s, generation), controller.signal);
      if (!current()) return;
      if (assigned !== null && assigned !== id) {
        close(null);
        setBootAttempt(value => value + 1);
        return;
      }
      // Без нового назначения ещё возможен собственный итог неявки.
      const released = Symbol("released");
      const fresh = await assignmentRequest(s => fetchInstantOrder(id, s, generation), controller.signal).catch<typeof released>(error => {
        if (assigned === null && error instanceof ApiError && (error.status === 403 || error.status === 404)) return released;
        throw error;
      });
      if (!current()) return;
      if (fresh === released) return close(null);
      if (latestTrip.current && isOlderBoardingSnapshot(fresh, latestTrip.current)) return;
      const state = driverOrderState(fresh, id, account.userId);
      if (state === "released") return close(fresh.status === "expired" ? null : fresh);
      if (state === "active" && assigned === id) {
        unverifiedCancel.current = null;
        setCurrentActive(fresh);
        setTripNote(reason ? failure : "");
      } else setTripNote(uncertain);
    } catch {
      if (current()) setTripNote(uncertain);
    } finally {
      cancelRequest.current = null;
      setTripBusy(false);
    }
  }

  /** Финал закрыт: «Вернуться на линию» — экран ожидания, тумблер как был. */
  function releaseActive() {
    if (active) clearStoredDriverOrder(localStorage, ACTIVE_KEY, active.id);
    setCurrentActive(null);
    setTripNote("");
    setEnded(null); // отмену человек уже видел экраном — повторять её строкой незачем
  }
  /** «Завершить смену» на финале: сервер уже выключил линию — отражаем тумблер. */
  function shiftFinished() {
    releaseActive();
    setDriver((d) => (d ? { ...d, online: false } : d));
  }

  // ---------------- Рендер ----------------
  const lineAllowed = canJoinTaxiLine(application) && driver?.verified === true &&
    ["none", "verified"].includes(driver.docs_status);
  const blockedReason = !lineAllowed ? "not_approved" : offerBlocked || (presenceDenied ? "presence_denied" : null);
  const searching = online && !blockedReason;
  const endedNote = !ended ? "" : ended === "cancelled"
    ? searching
      ? appText("Пассажир отменил заказ. Ищем следующий.", "Пассажир заказды кире алды. Киләһе заказды эҙләйбеҙ.")
      : appText("Пассажир отменил заказ.", "Пассажир заказды кире алды.")
    : searching
      ? appText("Заказ больше не активен. Ищем следующий.", "Заказ инде әүҙем түгел. Киләһе заказды эҙләйбеҙ.")
      : appText("Заказ больше не активен.", "Заказ инде әүҙем түгел.");

  if (needsCheck && !active) {
    return (
      <>
        <SubHeader title={appText("Я на линии", "Мин линияла")} onBack={() => navigate(-1)} />
        <div className="state" aria-busy={accepting}>
          <h2 ref={checkHeading} tabIndex={-1} role="status">
            {appText("Пока не удалось проверить, назначен ли тебе заказ", "Заказдың һиңә бирелеүен әлегә тикшереп булманы")}
          </h2>
          <button className="btn-primary" type="button" disabled={accepting} onClick={retryAssignment}>
            {appText("Проверить ещё раз", "Ҡабат тикшерергә")}
          </button>
        </div>
      </>
    );
  }

  if (boot === "loading" && !active) {
    return (
      <>
        <SubHeader title={appText("Я на линии", "Мин линияла")} onBack={() => navigate(-1)} />
        <LoadingList count={2} />
      </>
    );
  }

  if (boot === "error" && !active) {
    return (
      <>
        <SubHeader title={appText("Я на линии", "Мин линияла")} onBack={() => navigate(-1)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon state__icon--warn"><IconWarn size={34} /></div>
          <h2>{appText("Не получилось загрузить", "Йөкләргә булманы")}</h2>
          <button type="button" className="btn-primary" onClick={() => setBootAttempt(value => value + 1)}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      </>
    );
  }

  if (boot === "need-approval" && !active) {
    return (
      <>
        <SubHeader title={appText("Такси Юлдаш", "Юлдаш такси")} onBack={() => navigate(-1)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon"><IconCar size={34} /></div>
          <h2>{appText("Сначала стань таксистом", "Башта таксист бул")}</h2>
          <p>
            {appText(
              "Чтобы возить пассажиров такси, нужна одобренная заявка (по 580-ФЗ). Это займёт пару минут.",
              "Такси юлаусыларын йөрөтөр өсөн хупланған ғариза кәрәк (580-ФЗ буйынса). Был бер-ике минут."
            )}
          </p>
          <button type="button" className="btn-primary" onClick={() => navigate("/taxi-onboarding")}>
            {appText("Стать таксистом Юлдаша", "Юлдаш таксисы булыу")}
          </button>
        </div>
      </>
    );
  }

  // Активная поездка перекрывает всё.
  if (active) {
    return (
      <DriverTrip
        viewRef={tripViewRef}
        order={active}
        onSafety={() => {
          const current = getSessionGeneration();
          const trip = sosTrip.current;
          if (current !== generation || activeIdRef.current !== active.id || trip?.id !== active.id) return;
          navigate("/sos", { state: taxiSosState(trip.orderId, generation, current) });
        }}
        pos={pos}
        note={tripNote}
        busy={tripBusy}
        boardingBlocked={boarding.blocked}
        boardingCard={boarding.card}
        earlyExitCard={earlyExit.card}
        earlyExitFinishBlocked={earlyExit.finishBlocked}
        locating={locating}
        onAdvance={advance}
        breakdownNeedsRead={breakdownReadId === active.id}
        onBreakdown={finishBreakdown}
        onCancel={() => void cancelActive("driver_cancel")}
        onNoShow={() => void cancelActive("no_show")}
        onRefresh={refreshActive}
        onChat={() => navigate(`/taxi-chat/${active.id}`)}
        onReturnToLine={releaseActive}
        onShiftFinished={shiftFinished}
      />
    );
  }

  // На линии без поездки — полноэкранная карта со шторкой (InstantDriverWaitingScreen).
  if (online) {
    return (
      <>
        <DriverWaiting
          pos={pos}
          geoNote={geoNote}
          demandZones={demandZones}
          demandLoading={demandLoading}
          demandError={demandError}
          workday={workday}
          zone={zone}
          connectionLost={presenceFails >= 2}
          blockedReason={blockedReason}
          endedNote={endedNote}
          acceptNote={!offer ? acceptNote : ""}
          lineError={lineError}
          onlineBusy={onlineBusy}
          onGoOffline={() => void toggleOnline()}
          declinePanel={
            <DeclineReasonPanel
              key={askWhy?.eventId}
              orderId={!offer && askWhy ? askWhy.orderId : null}
              onPick={(reason) => void finishReason(reason)}
              onDismiss={() => void finishReason()}
            />
          }
        />
        {/* Оффер — поверх всего: маршрут первым слоем решения, шторка с деньгами и кнопками. */}
        {offer && lineAllowed && (
          <OfferOverlay
            key={offerWindow(offer)}
            order={offer}
            accepting={accepting}
            note={acceptNote}
            onAccept={accept}
            onSkip={skip}
          />
        )}
      </>
    );
  }

  // Тумблер выключен — часть кабинета водителя: готовность, тумблер, зона, смена.
  return (
    <>
      <SubHeader title={appText("Я на линии (такси)", "Мин линияла (такси)")} onBack={() => navigate(-1)} />

      {endedNote && (
        <div className="notice" role="status">
          {endedNote}
        </div>
      )}

      {!lineAllowed && (
        <div className="act-card act-card--warn">
          <p className="act-card__text">{appText("Допуск к новым заказам пока закрыт.", "Яңы заказдарға рөхсәт әлегә ябыҡ.")}</p>
          <button type="button" className="btn-soft" onClick={() => navigate(
            application?.docs_expired ? "/taxi-docs" : application?.status === "approved" ? "/verify-driver" : "/taxi-onboarding"
          )}>
            {application?.docs_expired
              ? appText("Обновить документы", "Документтарҙы яңыртыу")
              : application?.status === "approved"
                ? appText("Проверка водителя", "Йөрөтөүсе тикшереүе")
                : appText("Открыть заявку", "Ғаризаны асыу")}
          </button>
        </div>
      )}

      {/* Готовность на сегодня. Показываем ДО тумблера: это про «можно ли вообще ехать». */}
      {pretrip && !pretrip.confirmed && (
        <div className={"act-card " + (pretrip.required ? "act-card--warn" : "act-card--mint")}>
          <div className="act-card__title">
            <IconShield size={18} /> {appText("Готовность к работе", "Эшкә әҙерлек")}
          </div>
          <p className="act-card__text">
            {pretrip.required
              ? appText(
                  "Отметь готовность на сегодня — самочувствие, машина, без алкоголя.",
                  "Бөгөнгә әҙерлекте билдәлә — үҙ хәлең, машина, эсемлекһеҙ."
                )
              : appText(
                  "Можешь отметить готовность на сегодня — это остаётся твоим следом.",
                  "Бөгөнгә әҙерлекте билдәләй алаһың — был һинең эҙең булып ҡала."
                )}
          </p>
          <button
            type="button"
            className={pretrip.required ? "btn-primary" : "btn-soft"}
            style={{ width: "100%" }}
            onClick={() => navigate("/pretrip")}
          >
            {appText("Отметить готовность", "Әҙерлекте билдәләү")}
          </button>
        </div>
      )}

      {/* Долг по комиссии: пока он висит, такси заблокировано. Показываем до
          тумблера «на линии» — иначе водитель жмёт его и не понимает, почему тихо. */}
      <DebtCard />

      <div className="tdrive">
        {/* SettingSwitchRow «Я на линии» — как в кабинете приложения. */}
        <SettingsGroup>
          <SettingSwitchRow
            icon={<IconCar size={24} />}
            title={appText("Я на линии", "Мин эштә")}
            subtitle={appText("Пассажиры видят, что ты сейчас на линии", "Пассажирҙар һинең линияла икәнеңде күрә")}
            checked={online}
            onChange={() => void toggleOnline()}
            disabled={onlineBusy || !lineAllowed || Boolean(workday?.blocked || workday?.week_blocked)}
          />
        </SettingsGroup>

        {lineError && <p role="alert" className="docs-notice is-error">{lineError}</p>}
        {/* Где брать заказы. Без зоны они сыплются отовсюду, и человек читает
            каждый вручную — именно это и выжигает водителей. */}
        <WorkZoneCard />

        {/* Смена и деньги за день: дашборд, отдых или прогресс к лимиту — как TaxiDashboardCard /
            TaxiRestCard / TaxiShiftProgressCard в кабинете приложения. */}
        {workday && (workday.seconds_online > 0 || workday.orders_today > 0) && <TaxiDashboardCard wd={workday} />}
        {workday && workday.blocked ? (
          <TaxiRestCard wd={workday} ru={ru} onCreateRide={() => navigate("/create-ride")} />
        ) : workday && workday.week_blocked ? (
          <TaxiWeekRestCard wd={workday} ru={ru} onCreateRide={() => navigate("/create-ride")} />
        ) : workday && workday.seconds_online > 0 ? (
          <TaxiShiftProgressCard wd={workday} ru={ru} />
        ) : null}

        {lineAllowed && !workday?.blocked && !workday?.week_blocked && (
          <div className="state tdrive__off">
            <div className="state__icon"><YuMoon size={34} /></div>
            <h2>{appText("Ты не на линии", "Һин линияла түгел")}</h2>
            <p>
              {appText(
                "Включи «Я на линии» — и начнём подбирать заказы поблизости.",
                "«Мин линияла»-ны ҡабыҙ — яҡындағы заказдарҙы табабыҙ."
              )}
            </p>
          </div>
        )}
      </div>
    </>
  );
}

// ----------------------------- Ожидание заказа: карта + шторка -----------------------------
/**
 * InstantDriverWaitingScreen: C = карта и короткая сводка (peek), A = подробности после свайпа
 * вверх (half). Поверх карты — пилюля «На линии · ищем заказ» и «вернуться к себе».
 */
function DriverWaiting({
  pos,
  geoNote,
  demandZones,
  demandLoading,
  demandError,
  workday,
  zone,
  connectionLost,
  blockedReason,
  endedNote,
  acceptNote,
  lineError,
  onlineBusy,
  onGoOffline,
  declinePanel,
}: {
  pos: GeoPoint | null;
  geoNote: boolean;
  demandZones: DemandZone[];
  demandLoading: boolean;
  demandError: boolean;
  workday: Workday | null;
  zone: WorkZone | null;
  connectionLost: boolean;
  blockedReason: string | null;
  endedNote: string;
  acceptNote: string;
  lineError: string;
  onlineBusy: boolean;
  onGoOffline: () => void;
  declinePanel: React.ReactNode;
}) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const [stop, setStop] = useState<TaxiSheetStop>("peek");
  const [recenterTick, setRecenterTick] = useState(0);
  const acceptNoteRef = useRef<HTMLParagraphElement>(null);
  useLayoutEffect(() => {
    // Layout effects run after the outgoing modal's cleanup restores native focus.
    if (acceptNote) acceptNoteRef.current?.focus({ preventScroll: true });
  }, [acceptNote]);

  const zoneName = zone?.work_district?.trim() || zone?.work_city?.trim() || appText("Рядом", "Яҡында");
  const income = workday ? kopExactLabel(Math.max(0, workday.net_today_kop)) : "—";
  const trips = workday?.orders_today;
  const todayLine =
    trips == null
      ? appText("Сегодня —", "Бөгөн —")
      : appText(`Сегодня ${income} · ${trips} ${pluralRu(trips, "поездка", "поездки", "поездок")}`, `Бөгөн ${income} · ${trips} сәфәр`);
  const shiftLine = workday
    ? appText(
        `Смена ${durationLabel(workday.seconds_online, true)} · отдых через ${durationLabel(workday.remaining_sec, true)}`,
        `Смена ${durationLabel(workday.seconds_online, false)} · ялға тиклем ${durationLabel(workday.remaining_sec, false)}`
      )
    : appText("Загружаем смену…", "Сменаны йөкләйбеҙ…");

  const problem = connectionLost || demandError;
  const requests = demandZones.reduce((sum, z) => sum + z.requests, 0);
  const demandHead = connectionLost
    ? appText("Нет связи", "Бәйләнеш юҡ")
    : demandLoading
      ? appText("Обновляем спрос рядом", "Яҡындағы ихтыяжды яңыртабыҙ")
      : demandError
        ? appText("Спрос пока не обновился", "Ихтыяж әлегә яңырманы")
        : demandZones.length === 0
          ? appText("Пока тихо рядом", "Яҡында әлегә тыныс")
          : appText("Спрос выше рядом", "Яҡында ихтыяж юғары");
  const demandDetail = problem
    ? appText("Повторим автоматически", "Үҙебеҙ ҡабатлап ҡарарбыҙ")
    : demandLoading
      ? appText("Никого не показываем — только общие зоны", "Кешеләрҙе күрһәтмәйбеҙ — тик дөйөм зоналар")
      : demandZones.length === 0
        ? appText("Сообщим, когда появится заказ", "Заказ барлыҡҡа килһә хәбәр итербеҙ")
        : appText(`Активных зон: ${demandZones.length} · запросов: ${requests}`, `Әүҙем зоналар: ${demandZones.length} · һорауҙар: ${requests}`);

  const pillText = connectionLost
    ? appText("Нет связи · переподключаемся", "Бәйләнеш юҡ · ҡабат тоташабыҙ")
    : blockedReason
      ? appText("На паузе", "Паузала")
      : !pos
        ? appText("Уточняем геолокацию", "Геолокацияны асыҡлайбыҙ")
        : appText("На линии · ищем заказ", "Линияла · заказ эҙләйбеҙ");
  const blocked = blockedReason
    ? BLOCKED_COPY[blockedReason] ?? {
        title: ["Допуск к такси сейчас закрыт", "Такси рөхсәте хәҙер ябыҡ"] as [string, string],
        detail: ["Проверь документы и разрешение в кабинете", "Кабинетта документтарҙы һәм рөхсәтте ҡара"] as [string, string],
      }
    : null;

  return (
    <TaxiSheet
      stop={stop}
      maxStop="half"
      onStopChange={setStop}
      halfBodyFraction={0.43}
      map={<YandexMap from={pos} to={null} me={null} height="100%" zones={demandZones} recenterTick={recenterTick} />}
      overlay={
        <>
          <div className={"tdw-pill" + (connectionLost || blocked || !pos ? " is-gold" : "")} role="status">
            <span className="tdw-pill__dot" aria-hidden><i /></span>
            <span>{pillText}</span>
          </div>
          <button
            type="button"
            className="taxi-sheet__overlay-btn taxi-sheet__overlay-btn--right tdw-recenter"
            onClick={() => setRecenterTick((n) => n + 1)}
            aria-label={appText("Вернуться к себе", "Үҙеңә ҡайтыу")}
          >
            <IconLocate size={21} />
          </button>
          {declinePanel}
        </>
      }
      header={
        blocked ? (
          <div className="tdw-blocked" role="status">
            <strong>{appText(blocked.title[0], blocked.title[1])}</strong>
            <span>{appText(blocked.detail[0], blocked.detail[1])}</span>
          </div>
        ) : stop === "peek" ? (
          <div className="tdw-head" key="compact">
            <h1>{todayLine}</h1>
            <p>{shiftLine}</p>
            <small>{appText(`Зона: ${zoneName}`, `Зона: ${zoneName}`)}</small>
          </div>
        ) : (
          <div className="tdw-head" key="detailed">
            <h1>{appText("Ищем заказ рядом", "Яҡында заказ эҙләйбеҙ")}</h1>
            <p>
              {connectionLost
                ? appText("Восстанавливаем связь с сервером", "Сервер менән бәйләнеште тергеҙәбеҙ")
                : appText("Можно заниматься своими делами — позовём", "Үҙ эшең менән бул — заказ килһә саҡырырбыҙ")}
            </p>
          </div>
        )
      }
      body={
        <>
          {/* Веб: без разрешения на геолокацию сервер водителя не видит — говорим прямо. */}
          {geoNote && (
            <div className="tdw-blocked tdw-blocked--warn" role="status">
              <strong>{appText("Не видим твоё место — заказы не придут", "Урыныңды күрмәйбеҙ — заказдар килмәйәсәк")}</strong>
              <span>{appText("Разреши геолокацию в настройках браузера", "Браузер көйләүҙәрендә геолокацияға рөхсәт бир")}</span>
            </div>
          )}
          {endedNote && <p className="tdw-note" role="status">{endedNote}</p>}
          {(!blocked || problem || demandLoading || demandZones.length > 0) && (
            <div className={"tdw-demand" + (problem ? " is-gold" : "")}>
              <span className="tdw-demand__icon" aria-hidden>{problem ? <IconCloudOff size={24} /> : <IconSearch size={24} />}</span>
              <span className="tdw-demand__text">
                <strong>{demandHead}</strong>
                <small>{demandDetail}</small>
              </span>
            </div>
          )}
          {workday ? (
            <div className="tdw-metrics">
              <Metric icon={<IconClock size={21} />} label={appText("Смена", "Смена")} value={durationLabel(workday.seconds_online, ru)} />
              <Metric icon={<IconShield size={21} />} label={appText("До отдыха", "Ялға тиклем")} value={durationLabel(workday.remaining_sec, ru)} />
              <Metric icon={<IconGift size={21} />} label={appText("Сегодня", "Бөгөн")} value={income} highlighted />
              <Metric icon={<IconCar size={21} />} label={appText("Поездок", "Сәфәр")} value={String(workday.orders_today)} />
            </div>
          ) : (
            <div className="tdw-skel" aria-hidden>
              <span className="skeleton" />
              <span className="skeleton" />
            </div>
          )}
          <div className="tdw-zone">
            <IconPin size={22} />
            <span className="tdw-zone__text">
              <small>{appText("Рабочая зона", "Эш зонаһы")}</small>
              <strong>{zoneName}</strong>
            </span>
          </div>
        </>
      }
      footer={
        <>
          {lineError && <p className="tdw-note" role="alert">{lineError}</p>}
          {acceptNote && <p ref={acceptNoteRef} tabIndex={-1} className="tdw-note" role="status">{acceptNote}</p>}
          <button type="button" className="btn-soft tdw__off" disabled={onlineBusy} onClick={onGoOffline}>
            {appText("Уйти с линии", "Линиянан сығыу")}
          </button>
        </>
      }
    />
  );
}

/** InstantWaitingMetric: плитка 92, иконка 21, подпись micro, значение Bold; «Сегодня» — мятная. */
function Metric({ icon, label, value, highlighted = false }: { icon: React.ReactNode; label: string; value: string; highlighted?: boolean }) {
  return (
    <div className={"tdw-metric" + (highlighted ? " is-hi" : "")}>
      <span className="tdw-metric__icon" aria-hidden>{icon}</span>
      <span className="tdw-metric__text">
        <small>{label}</small>
        <strong>{value}</strong>
      </span>
    </div>
  );
}

// ----------------------------- «Почему не взял?» — панель снизу -----------------------------
/**
 * InstantDeclineReasonPanel: отказ уже ушёл, панель ничего не держит — не ответил за десять
 * секунд, она молча исчезла. Шесть причин в две колонки, ответ одним касанием.
 */
function DeclineReasonPanel({
  orderId,
  onPick,
  onDismiss,
}: {
  orderId: number | null;
  onPick: (reason: DeclineReason) => void;
  onDismiss: () => void;
}) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const [picked, setPicked] = useState<string | null>(null);
  useEffect(() => {
    if (orderId == null) return;
    setPicked(null);
    const t = window.setTimeout(onDismiss, 10_000); // вопрос без ответа не висит над кабинетом
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [orderId]);
  if (orderId == null) return null;
  return (
    <section className="tdecl" aria-label={appText("Почему не взял?", "Ниңә алманың?")}>
      <div className="tdecl__head">
        <div className="tdecl__text">
          <strong>{appText("Почему не взял?", "Ниңә алманың?")}</strong>
          <span>
            {appText(
              "Заказ уже ушёл дальше. Ответ не обязателен — он помогает не слать тебе лишнее.",
              "Заказ артабан китте инде. Яуап мотлаҡ түгел — ул һиңә артыҡ заказ килмәһен өсөн."
            )}
          </span>
        </div>
        <button type="button" className="tdecl__close" onClick={onDismiss} aria-label={appText("Закрыть вопрос", "Һорауҙы ябыу")}>
          <IconClose size={20} />
        </button>
      </div>
      <div className="tdecl__grid">
        {DECLINE_REASONS.map((r) => (
          <button
            key={r.key}
            type="button"
            className={"tdecl__chip" + (picked === r.key ? " is-on" : "")}
            disabled={picked != null}
            onClick={() => {
              setPicked(r.key);
              onPick(r.key);
            }}
          >
            {ru ? r.ru : r.ba}
          </button>
        ))}
      </div>
    </section>
  );
}

// ----------------------------- Оффер: маршрут + шторка решения -----------------------------
/** InstantOfferOverlay: карта маршрута (48 % экрана, без жестов), шторка 66 % с таймером и решением. */
function OfferOverlay({
  order,
  accepting,
  note,
  onAccept,
  onSkip,
}: {
  order: InstantOrder;
  accepting: boolean;
  note: string;
  onAccept: () => Promise<"accepted" | "retry" | "closed">;
  onSkip: (automatic?: boolean) => void;
}) {
  const { appText } = useLang();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const mapRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (mapRef.current) mapRef.current.inert = true;
    // Нативная модальность отключает кнопки экрана ожидания и возвращает фокус при закрытии.
    dialog.showModal();
    return () => dialog.close();
  }, []);
  useLayoutEffect(() => {
    titleRef.current?.focus({ preventScroll: true });
  }, [order.id]);

  const noteRef = useRef<HTMLParagraphElement>(null);
  useLayoutEffect(() => {
    if (!note || !noteRef.current) return;
    noteRef.current.focus({ preventScroll: true });
    noteRef.current.scrollIntoView({ block: "start" });
  }, [note]);

  const expiryRef = useRef(new DriverOfferExpiry(order.id));
  if (expiryRef.current.orderId !== order.id) {
    expiryRef.current = new DriverOfferExpiry(order.id);
  }
  const onSkipRef = useRef(onSkip);
  onSkipRef.current = onSkip;
  // Окно решения фиксируем при появлении карточки: по нему считается кольцо таймера.
  const expMs = serverMs(order.offer_expires_at);
  const exp = Number.isNaN(expMs) ? Date.now() + 20000 : expMs;
  const windowRef = useRef<{ id: number; ms: number }>({ id: order.id, ms: Math.max(1, exp - Date.now()) });
  if (windowRef.current.id !== order.id) windowRef.current = { id: order.id, ms: Math.max(1, exp - Date.now()) };
  const now = useNowMs();
  const remaining = Math.max(0, exp - now);
  const stopCount = Array.isArray(order.stops) ? order.stops.length : 0;
  const secondsLeft = remaining <= 0 ? 0 : Math.ceil(remaining / 1000);
  const canAccept = remaining > 0 && !order.price_consent_waiting;
  const progress = Math.min(1, Math.max(0, remaining / windowRef.current.ms));

  const beginAccept = () => {
    if (!canAccept) return;
    if (!expiryRef.current.beginAccept(order.id)) return;
    // Кнопка станет disabled: не отдавать фокус странице и не повторять команду.
    titleRef.current?.focus({ preventScroll: true });
    void onAccept().then((result) => {
      const declineAfterFailure = expiryRef.current.finishAccept(order.id, result !== "retry");
      if (declineAfterFailure) onSkipRef.current(true);
    });
  };

  const skipOnce = () => {
    if (expiryRef.current.manualDecline(order.id)) onSkipRef.current();
  };

  useEffect(() => {
    // Дедлайн истёк (или пришёл битым) — безопасно пропускаем без вопросов.
    if (remaining <= 0 && expiryRef.current.expire(order.id)) onSkipRef.current(true);
  }, [remaining <= 0, order.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const fromPt = taxiMapPoint(order.from_lat, order.from_lng);
  const toPt = taxiMapPoint(order.to_lat, order.to_lng);

  const km = order.offer_pickup_km ?? null;
  const eta = order.offer_pickup_eta_min ?? null;
  const pickupLine =
    km != null && eta != null
      ? appText(`${km1(km)} км · ${eta} мин до пассажира`, `Пассажирға тиклем ${km1(km)} км · ${eta} мин`)
      : km != null
        ? appText(`${km1(km)} км до пассажира · время уточняется`, `Пассажирға тиклем ${km1(km)} км · ваҡыт асыҡлана`)
        : appText("Время подачи уточняется", "Килеп етеү ваҡыты асыҡлана");
  const tripMeta = [
    order.distance_km > 0 ? appText(`${km1(order.distance_km)} км поездка`, `${km1(order.distance_km)} км сәфәр`) : "",
    order.eta_min > 0 ? appText(`≈ ${Math.trunc(order.eta_min)} мин в пути`, `Юлда ≈ ${Math.trunc(order.eta_min)} мин`) : "",
  ]
    .filter(Boolean)
    .join("  ·  ");

  const gross = order.driver_gross_kop ?? 0;
  const hasServerNet = gross > 0;
  const income = hasServerNet ? kopExactLabel(order.driver_net_kop ?? 0) : `${order.price_estimate} ₽`;
  const feePct = order.driver_fee_percent ?? 0;
  const feePctLabel = String(Math.round(feePct * 100) / 100).replace(".", ",");
  // Рейтинг принадлежит аккаунту заказчика, не человеку, за которого заказали.
  const direct = order.for_other === false;
  const rating = order.passenger_rating;
  const stars = rating?.toFixed(1).replace(".", ",");
  const trustHead = order.for_other === true
    ? appText("Заказ для другого человека", "Икенсе кеше өсөн заказ")
    : !direct ? appText("Пассажир", "Пассажир")
    : stars != null ? appText(`Пассажир ★ ${stars}`, `Пассажир ★ ${stars}`) : appText("Пассажир · новичок", "Пассажир · яңы юлсы");
  const trustDetail = order.passenger_trips > 0 ? appText(`${order.passenger_trips} завершённых поездок`, `${order.passenger_trips} тамамланған сәфәр`) : appText("Первая поездка в Юлдаш", "Юлдашта тәүге сәфәр");
  const notes: string[] = [];
  const pickupUnpriced = order.pickup_pending === true;
  const pickupDisclosureId = useId();
  if (hasServerNet) {
    const fee = `${kopExactLabel(order.driver_fee_kop ?? 0)} (${feePctLabel}%)`;
    const sum = kopExactLabel(gross);
    notes.push(pickupUnpriced
      ? appText(`Без доплаты за подачу: ${sum} · комиссия ${fee}`, `Килеп алыу өҫтәмәһенән тыш: ${sum} · комиссия ${fee}`)
      : order.for_other && order.promo_discount_kop > 0
        ? appText(`До скидки ${sum} · комиссия ${fee}`, `Ташламаға тиклем ${sum} · комиссия ${fee}`)
      : order.for_other
        ? appText(`Заказчик платит ${sum} · комиссия ${fee}`, `Заказсы ${sum} түләй · комиссия ${fee}`)
        : appText(`Пассажир платит ${sum} · комиссия ${fee}`, `Пассажир ${sum} түләй · комиссия ${fee}`));
  }
  if ((order.pickup_fee_kop ?? 0) > 0)
    notes.push(appText(`Подача: ${kopExactLabel(order.pickup_fee_kop ?? 0)} тебе сверху, без комиссии`, `Килеп алыу: ${kopExactLabel(order.pickup_fee_kop ?? 0)} һиңә өҫтәмә, комиссияһыҙ`));
  if (order.pickup_enroute) notes.push(appText("Тебе по пути", "Юл ыңғайы"));
  if ((order.weather_fee_kop ?? 0) > 0)
    notes.push(appText(`Тяжёлая дорога: +${kopExactLabel(order.weather_fee_kop ?? 0)}, без комиссии`, `Ауыр юл: +${kopExactLabel(order.weather_fee_kop ?? 0)}, комиссияһыҙ`));
  if ((order.options_fee_kop ?? 0) > 0)
    notes.push(appText(`Кресло и опции: +${kopExactLabel(order.options_fee_kop ?? 0)}, без комиссии`, `Ултырғыс һәм өҫтәмәләр: +${kopExactLabel(order.options_fee_kop ?? 0)}, комиссияһыҙ`));
  if (order.promo_discount_kop > 0) {
    const pay = kopExactLabel(passengerPayKop(order));
    notes.push(pickupUnpriced
      ? appText(`Со скидкой без доплаты: ${pay}. Скидку оплачивает Юлдаш`, `Ташлама менән, өҫтәмәһеҙ: ${pay}. Ташламаны Юлдаш түләй`)
      : order.for_other
        ? appText(`Заказчик отдаст ${pay}: скидку оплачивает Юлдаш, твой доход не меняется`,
          `Заказсы ${pay} бирә: ташламаны Юлдаш түләй, һинең килем үҙгәрмәй`)
      : appText(`Пассажир отдаст ${pay}: скидку оплачивает Юлдаш, твой доход не меняется`,
        `Пассажир ${pay} бирә: ташламаны Юлдаш түләй, һинең килем үҙгәрмәй`));
  }

  // На низком экране при крупном шрифте даём сообщению ещё одну строку,
  // не сдвигая кнопки и предупреждение о доплате в область прокрутки.
  const minSheetHeight = note
    ? "min(95%, 352px, calc(100% - env(safe-area-inset-top)))"
    : `min(90%, ${stopCount > 0 && pickupUnpriced ? 320 : 300}px)`;
  const danger = !canAccept || secondsLeft <= 5;
  const R = 27;
  const C = 2 * Math.PI * R;

  return (
    <dialog
      ref={dialogRef}
      className="toffer"
      aria-label={appText("Входящий заказ", "Яңы заказ")}
      // Escape не подменяет «Пропустить» и не меняет решение по заказу.
      onCancel={(event) => event.preventDefault()}
      onKeyDown={(event) => {
        if (event.key !== "Tab") return;
        const dialog = event.currentTarget;
        const first = dialog.querySelector<HTMLElement>(".toffer__scroll");
        const buttons = dialog.querySelectorAll<HTMLButtonElement>(".toffer__actions button:enabled");
        const last = buttons[buttons.length - 1] ?? first;
        const focus = document.activeElement;
        const next = event.shiftKey && (focus === first || focus === titleRef.current)
          ? last : !event.shiftKey && focus === last ? first : null;
        if (next) {
          event.preventDefault();
          next.focus();
        }
      }}
      style={{ width: "100%", height: "100%", maxWidth: "none", maxHeight: "none",
        margin: 0, border: 0, padding: 0, color: "inherit" }}
    >
      {/* Карта не интерактивна: случайный свайп в последние секунды не отнимет «Принять». */}
      <div ref={mapRef} className="toffer__map" aria-hidden>
        <YandexMap from={fromPt} to={toPt} route={!!(fromPt && toPt)} height="100%" />
      </div>
      <div className="toffer__chip">
        <IconMap size={18} />
        <span>{appText("Маршрут A → Б", "Юл А → Б")}</span>
      </div>

      {/* На коротком экране оставляем место для маршрута, в том числе с крупным шрифтом. */}
      <section className="toffer__sheet" key={order.id} style={{ minHeight: minSheetHeight }}>
        <span className="toffer__handle" aria-hidden />
        <div className="toffer__head">
          <div className="toffer__title">
            <h1 ref={titleRef} tabIndex={-1}>{appText("Входящий заказ", "Яңы заказ")}</h1>
            <p className={canAccept ? "" : "is-red"}>
              {canAccept ? appText(`Решение за ${secondsLeft} сек`, `${secondsLeft} секундта хәл ит`) : appText("Время вышло", "Ваҡыт үтте")}
            </p>
            {stopCount > 0 && <p>{appText(`Остановки по пути: ${stopCount}`, `Юлдағы туҡталыштар: ${stopCount}`)}</p>}
          </div>
          {/* InstantOfferTimer: кольцо 62, штрих 4, красное на последних пяти секундах. */}
          <div className={"toffer__timer" + (danger ? " is-red" : "")} role="timer" aria-label={appText(`${secondsLeft} сек`, `${secondsLeft} сек`)}>
            <svg viewBox="0 0 62 62" aria-hidden>
              <circle className="toffer__track" cx="31" cy="31" r={R} />
              <circle className="toffer__ring" cx="31" cy="31" r={R} strokeDasharray={C} strokeDashoffset={C * (1 - progress)} />
            </svg>
            <b>{secondsLeft}</b>
            <small>{appText("сек", "сек")}</small>
          </div>
        </div>

        <div className="toffer__scroll" tabIndex={0}>
          {/* InstantOfferRouteCard */}
          <div className="toffer-card">
            <div className="toffer-card__row">
              <span className="toffer-card__pin" aria-hidden><IconPin size={22} /></span>
              <span className="toffer-card__text">
                <small>{appText("До пассажира", "Пассажирға тиклем")}</small>
                <strong>{pickupLine}</strong>
              </span>
            </div>
            <RouteTimeline from={order.from_text} to={order.to_text} fromLabel={appText("Точка A", "A нөктәһе")} toLabel={appText("Точка Б", "Б нөктәһе")} compact />
            {tripMeta && <p className="toffer-card__meta">{tripMeta}</p>}
          </div>

          {/* InstantOfferMoneyAndClass: две равные колонки одной высоты (116). */}
          <div className="toffer-money">
            <div className="toffer-money__income">
              <small>{appText("Предполагаемый доход", "Көтөлгән килем")}</small>
              <b>{income}</b>
              {order.promo_discount_kop > 0 && (
                <span>
                  {order.for_other ? appText(
                    `У заказчика промокод −${kopExactLabel(order.promo_discount_kop)}. Разницу платит Юлдаш.`,
                    `Заказсыла промокод −${kopExactLabel(order.promo_discount_kop)}. Айырманы Юлдаш түләй.`
                  ) : appText(
                    `Наличными от пассажира меньше: у него промокод −${kopExactLabel(order.promo_discount_kop)}, разницу платит Юлдаш`,
                    `Пассажирҙан наличный менән аҙыраҡ: унда промокод −${kopExactLabel(order.promo_discount_kop)}, айырманы Юлдаш түләй`
                  )}
                </span>
              )}
            </div>
            <div className="toffer-money__facts">
              <span className="toffer-fact">
                <IconCar size={19} />
                <span>{categoryTitle(order.category, appText)}</span>
              </span>
              <span className="toffer-fact">
                <PayMethodIcon method={order.payment_method} size={19} />
                <span>{payMethodTitle(order.payment_method, appText)}</span>
              </span>
            </div>
          </div>

          {/* InstantOfferPassengerTrust */}
          <div className="toffer-trust">
            <span className="toffer-trust__icon" aria-hidden>{!direct ? <IconProfile size={24} /> : <IconShield size={24} />}</span>
            <span className="toffer-trust__text">
              <strong>{trustHead}</strong>
              {direct && <small>{trustDetail}</small>}
            </span>
            {direct && <span className="toffer-trust__star" aria-label={appText("Рейтинг пассажира", "Пассажир рейтингы")}><IconStar size={24} /></span>}
          </div>

          {/* InstantOfferHonestDetails */}
          {notes.length > 0 && (
            <ul className="toffer-notes">
              {notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          )}

          {/* Не взяли и не поняли почему — худшее, что может быть за рулём. Говорим прямо. */}
          {order.price_consent_waiting && <p className="toffer__note" role="status">
            {order.for_other
              ? appText("Ждём согласия заказчика с ценой. Потом нажми «Принять» ещё раз.",
                "Заказсының хаҡҡа ризалығын көтәбеҙ. Аҙаҡ «Ҡабул итеү»гә тағы баҫ.")
              : appText("Ждём согласия пассажира с ценой. Когда кнопка станет доступна, нажми «Принять» ещё раз.",
                "Пассажирҙың хаҡҡа ризалығын көтәбеҙ. Төймә асылғас, «Ҡабул итеү»гә тағы баҫ.")}
          </p>}
          {note && !order.price_consent_waiting && (
            <p ref={noteRef} tabIndex={-1} className="toffer__note" role="status"
              style={{ padding: "var(--space-xs) var(--space-sm)" }}>{note}</p>
          )}
        </div>

        {pickupUnpriced && (
          <ul className="toffer-notes" style={{ padding: 0, background: "transparent" }}><li id={pickupDisclosureId}>{appText(
            "Доплата за подачу ещё не рассчитана и не входит в сумму.",
            "Килеп алыу өсөн өҫтәмә хаҡ әлегә иҫәпләнмәгән һәм суммаға инмәй."
          )}</li></ul>
        )}

        {/* Решение закреплено вне прокрутки: отказ не выглядит опасным, принятие — самое заметное. */}
        <div className="toffer__actions">
          <button type="button" className="btn-soft toffer__btn" onClick={skipOnce} disabled={accepting}>
            {appText("Пропустить", "Үткәреп ебәреү")}
          </button>
          <button type="button" className="btn-primary toffer__btn" onClick={beginAccept} disabled={accepting || !canAccept}
            aria-describedby={pickupUnpriced ? pickupDisclosureId : undefined}>
            {accepting ? <span className="spinner spinner--sm spinner--on-filled" aria-hidden /> : appText("Принять", "Ҡабул итеү")}
          </button>
        </div>
      </section>
    </dialog>
  );
}

// ----------------------------- Активная поездка водителя -----------------------------
/**
 * InstantDriverTripScreen: до посадки — шапка «Поездка», карта 36 % и карточка с прогрессом,
 * пассажиром, «Как найти», деньгами, навигатором и таймером ожидания; главный переход фазы
 * закреплён снизу. После посадки — навигатор; финал — экраны «завершена» / «отменён».
 */
function DriverTrip({
  viewRef,
  order,
  onSafety,
  pos,
  note,
  busy,
  boardingBlocked,
  boardingCard,
  earlyExitCard,
  earlyExitFinishBlocked,
  locating,
  onAdvance,
  breakdownNeedsRead,
  onBreakdown,
  onCancel,
  onNoShow,
  onRefresh,
  onChat,
  onReturnToLine,
  onShiftFinished,
}: {
  viewRef: Ref<HTMLDivElement>;
  order: InstantOrder;
  onSafety: () => void;
  pos: GeoPoint | null;
  /** Действие не прошло — показываем прямо у кнопок, а не где-то в стороне. */
  note: string;
  busy: boolean;
  boardingBlocked?: boolean;
  boardingCard?: ReturnType<typeof useTaxiBoardingDispute>["card"];
  earlyExitCard?: ReturnType<typeof useTaxiEarlyExit>["card"];
  earlyExitFinishBlocked?: boolean;
  locating: boolean;
  onAdvance: (n: "arrived" | "onboard" | "done") => void;
  breakdownNeedsRead: boolean;
  onBreakdown: (shareLocation?: boolean) => void;
  onCancel: () => void;
  onNoShow: () => void;
  /** Перечитать заказ сразу после ответа на смену адреса или «Стоим». */
  onRefresh: () => void;
  onChat: () => void;
  onReturnToLine: () => void;
  onShiftFinished: () => void;
}) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmNoShow, setConfirmNoShow] = useState(false);
  const [breakdownPrompt, setBreakdownPrompt] = useState<InstantOrder | null>(null);
  const [shareStop, setShareStop] = useState(false);
  const [emergencyCancel, setEmergencyCancel] = useState<InstantOrder | null>(null);
  const arrivalTap = useRef<{ id: number; reassigns: number; at: number } | null>(null);
  const s = order.status;
  const now = useNowMs(s === "arriving");

  if (s === "done") {
    const completed = (
      <TaxiDriverCompleted
        order={order}
        onReturnToLine={onReturnToLine}
        onShiftFinished={onShiftFinished}
        onOpenReceipt={() => navigate(`/taxi-receipt/${order.id}`)}
      />
    );
    if (order.early_finish_reason !== "breakdown") return completed;
    return <>
      <div className="notice" role="status">
        {appText("Поездка завершена досрочно. Машина сломалась.", "Сәфәр иртәрәк тамамланды. Машина ватылды.")}
      </div>
      {completed}
    </>;
  }
  if (s === "cancelled") {
    return <TaxiDriverCancelled order={order} onReturnToLine={onReturnToLine} onShiftFinished={onShiftFinished} />;
  }
  if (s === "onboard") {
    const actionsBlocked = busy || boardingBlocked || breakdownNeedsRead;
    const currentPrompt = (snapshot: InstantOrder | null) =>
      snapshot?.id === order.id && snapshot.reassigns === order.reassigns &&
      snapshot.boarding_revision === order.boarding_revision && !actionsBlocked;
    return (
      <>
        <TaxiDriverOnboardNavigator
          order={order}
          pos={pos}
          busy={busy}
          finishBlocked={boardingBlocked}
          earlyExitFinishBlocked={earlyExitFinishBlocked}
          finishNeedsRead={breakdownNeedsRead}
          actionError={note}
          onBack={() => navigate("/driver")}
          onChat={onChat}
          onSafety={onSafety}
          onOpenExternalNavigator={() => openNavigator(order.to_lat, order.to_lng)}
          onFinish={() => onAdvance("done")}
          boardingStatus={order.boarding_dispute_id ? boardingCard : null}
          tripControls={
            <>
              {!order.boarding_dispute_id && boardingCard}
              {earlyExitCard}
              {order.for_other && !boardingBlocked && <TaxiGuestAccessCard orderId={order.id} driver />}
              <TaxiDriverTripActions order={order} onChanged={onRefresh} boardingBlocked={boardingBlocked || breakdownNeedsRead || busy} />
              {breakdownNeedsRead ? (
                <button type="button" className="btn-soft trip-btn" disabled={busy} onClick={() => onBreakdown()}>
                  {appText("Проверить статус поездки", "Сәфәр торошон тикшерергә")}
                </button>
              ) : (
                <button type="button" className="btn-soft trip-btn" disabled={actionsBlocked} onClick={() => {
                  setShareStop(false);
                  setBreakdownPrompt(order);
                }}>
                  {appText("Машина сломалась", "Машина ватылды")}
                </button>
              )}
              <button type="button" className="btn-ghost trip-btn" disabled={actionsBlocked} onClick={() => setEmergencyCancel(order)}>
                {appText("Экстренная отмена", "Ашығыс кире алыу")}
              </button>
            </>
          }
        />
        {currentPrompt(breakdownPrompt) && (
          <AlertDialog modal
            title={appText("Машина сломалась", "Машина ватылды")}
            text={appText(
              "Завершим поездку и рассчитаем оплату за пройденный участок по доступным данным.",
              "Сәфәрҙе тамамларбыҙ һәм булған мәғлүмәт буйынса үтелгән юл өсөн хаҡты иҫәпләрбеҙ.",
            )}
            onClose={() => setBreakdownPrompt(null)}
            dismiss={{ label: appText("Продолжить поездку", "Сәфәрҙе дауам итеү"), onClick: () => setBreakdownPrompt(null) }}
            confirm={{ label: appText("Завершить досрочно", "Иртәрәк тамамларға"), onClick: () => {
              setBreakdownPrompt(null);
              onBreakdown(shareStop);
            } }}
          >
            <label className="sheet__comment">
              <input type="checkbox" className="checkbox" checked={shareStop} onChange={event => setShareStop(event.target.checked)} />
              {appText(
                "Передать заказчику точку остановки, если она определится",
                "Туҡтаған урын билдәләнһә, уны заказсыға ебәрергә",
              )}
            </label>
          </AlertDialog>
        )}
        {currentPrompt(emergencyCancel) && (
          <AlertDialog modal
            title={appText("Отменить поездку?", "Сәфәрҙе кире алаһыңмы?")}
            text={appText(
              "Пассажир уже в машине. Отменяй, только если продолжать небезопасно.",
              "Пассажир машинала. Дауам итеү хәүефле булһа ғына кире ал.",
            )}
            onClose={() => setEmergencyCancel(null)}
            dismiss={{ label: appText("Продолжить поездку", "Сәфәрҙе дауам итеү"), onClick: () => setEmergencyCancel(null) }}
            confirm={{ label: appText("Отменить поездку", "Сәфәрҙе кире алыу"), tone: "danger", onClick: () => {
              setEmergencyCancel(null);
              onCancel();
            } }}
          />
        )}
      </>
    );
  }

  const fromPt = taxiMapPoint(order.from_lat, order.from_lng);
  const toPt = taxiMapPoint(order.to_lat, order.to_lng);
  const primary =
    s === "accepted"
      ? { label: appText("Я на месте", "Мин урында"), next: "arrived" as const }
      : s === "arriving"
        ? { label: appText("Пассажир сел", "Пассажир ултырҙы"), next: "onboard" as const }
        : { label: appText("Обновить", "Яңыртыу"), next: null };
  const payToDriver = kopExactLabel(passengerPayKop(order));
  const waiting = !boardingBlocked && s === "arriving" && Number.isFinite(serverMs(order.waiting_started_at));
  const waitKop = !boardingBlocked && s === "arriving" ? order.waiting_fee_kop : 0;
  const noShowAt = serverMs(order.no_show_at);
  const noShowReady = waiting && !Number.isNaN(noShowAt) && now >= noShowAt;
  const hasBreakdown = (order.driver_gross_kop ?? 0) > 0;

  return (
    <>
      <div className="ttrip" ref={viewRef}>
        <SubHeader title={appText("Поездка", "Сәфәр")} onBack={() => navigate("/driver")} />
        <div className="ttrip__map">
          <YandexMap from={fromPt} to={toPt} me={pos} route={!!(fromPt && toPt)} height="100%" />
        </div>
        {/* Карточка 22 сверху с тенью sheet: прокручиваемые детали + закреплённая кнопка фазы. */}
        <div className="ttrip__card">
          <div className="ttrip__scroll">
            <TaxiTripProgress status={s} />
            {/* Смена адреса, способ расчёта, заезды — блок сам решает, что показать. */}
            {boardingCard}
            <TaxiDriverTripActions order={order} onChanged={onRefresh} boardingBlocked={boardingBlocked} />

            {/* Пассажир + телефон (после accept) */}
            <div className="ttrip-who">
              <span className="ttrip-who__icon" aria-hidden><IconProfile size={20} /></span>
              <span className="ttrip-who__text">
                <span className="ttrip-who__name">
                  <strong>{order.passenger_name.trim() || appText("Пассажир", "Пассажир")}</strong>
                  {/* Заказ ДЛЯ ДРУГОГО: везём не заказчика — имя и телефон того, кого забираем. */}
                  {order.for_other && <em>{appText("заказ для другого", "икенсе кеше өсөн")}</em>}
                </span>
                {order.contact_is_customer && <small>{appText("Связь через заказчика", "Заказсы аша бәйләнеш")}</small>}
                <small>
                  {order.from_text.trim() || appText("Точка А", "А нөктәһе")} → {order.to_text.trim() || appText("Точка Б", "Б нөктәһе")}
                </small>
              </span>
              <button type="button" className="ttrip-who__btn" onClick={onChat} aria-label={order.for_other ? appText("Написать заказчику", "Заказсыға яҙырға") : appText("Написать пассажиру", "Пассажирға яҙырға")}>
                <IconChat size={20} />
              </button>
              {order.passenger_phone && (
                <a className="ttrip-who__btn ttrip-who__btn--call" href={`tel:${order.passenger_phone}`} aria-label={order.contact_is_customer ? appText("Позвонить заказчику", "Заказсыға шылтыратыу") : appText("Позвонить пассажиру", "Пассажирға шылтыратыу")}>
                  <IconPhone size={20} />
                </a>
              )}
            </div>

            {/* «Как меня найти» — подъезд и комментарий: чат открывается только ПОСЛЕ принятия. */}
            {(order.comment?.trim() || order.entrance?.trim()) && (
              <div className="ttrip-find">
                <span className="ttrip-find__head">
                  <IconPin size={16} /> {appText("Как найти", "Нисек табырға")}
                </span>
                {order.entrance?.trim() && <strong>{order.entrance}</strong>}
                {order.comment?.trim() && <p>{order.comment}</p>}
              </div>
            )}

            <p className="ttrip__pay">
              {appText(
                `${order.for_other ? "Заказчик платит" : "Пассажир платит"}: ${payToDriver}${waitKop > 0 ? ` + ${kopExactLabel(waitKop)} ожидание` : ""} · наличными/переводом`,
                `${order.for_other ? "Заказсы түләй" : "Пассажир түләй"}: ${payToDriver}${waitKop > 0 ? ` + ${kopExactLabel(waitKop)} көтөү` : ""} · аҡсалата/күсереп`
              )}
            </p>
            {/* TaxiPromoPayRow (forDriver) */}
            {order.promo_discount_kop > 0 && (
              <div className="ttrip-promo">
                <span className="ttrip-promo__row">
                  <IconGift size={18} />
                  <strong>{waitKop > 0
                    ? appText(`За поездку без ожидания: ${payToDriver}`, `Сәфәр өсөн (көтөүһеҙ): ${payToDriver}`)
                    : order.for_other
                      ? appText(`К оплате водителю ${payToDriver}`, `Йөрөтөүсегә түләргә ${payToDriver}`)
                      : appText(`Пассажир отдаёт на руки ${payToDriver}`, `Пассажир ҡулға ${payToDriver} бирә`)}</strong>
                  <s>{kopExactLabel(Math.max(0, order.price_final ?? order.price_estimate) * 100)}</s>
                </span>
                <small>
                  {appText(
                    `Промокод −${kopExactLabel(order.promo_discount_kop)} оплачивает Юлдаш: разницу берём из своей комиссии, не хватит — доплатим тебе в кошелёк. Ты получаешь столько же, как без промокода.`,
                    `Промокод −${kopExactLabel(order.promo_discount_kop)} хаҡын Юлдаш түләй: айырманы үҙ комиссиябыҙҙан алабыҙ, етмәһә — кеҫәңә өҫтәйбеҙ. Һин промокодһыҙҙағы кеүек үк алаһың.`
                  )}
                </small>
              </div>
            )}
            {hasBreakdown ? (
              <p className="ttrip__net">
                {waiting ? appText(
                  `Ориентир чистыми: ${kopExactLabel(order.driver_net_kop ?? 0)} до платного ожидания`,
                  `Таҙа килем самаһы: ${kopExactLabel(order.driver_net_kop ?? 0)} түләүле көтөүгә тиклем`
                ) : appText(`Ориентир чистыми: ${kopExactLabel(order.driver_net_kop ?? 0)}`,
                  `Таҙа килем самаһы: ${kopExactLabel(order.driver_net_kop ?? 0)}`)}
              </p>
            ) : (
              /* Старый сервер без разбивки: честно говорим хотя бы ставку комиссии. */
              <p className="ttrip__pay">{appText(commissionLabel(order.driver_fee_percent).ru, commissionLabel(order.driver_fee_percent).ba)}</p>
            )}

            {/* «Навигатор»: до посадки ведём к подаче (А). */}
            <button type="button" className="ttrip-navi" disabled={!fromPt} onClick={() => openNavigator(order.from_lat, order.from_lng)}>
              <YuRoute size={17} />
              {appText("Навигатор · к пассажиру", "Навигатор · пассажирға")}
            </button>

            {waiting && <WaitingRow order={order} now={now} />}
            {s === "arriving" && !waiting && !boardingBlocked && (
              <div className="ttrip-wait">
                <span>{appText("Проверь местоположение, чтобы начать ожидание.", "Көтөү башланһын өсөн, урыныңды тикшер.")}</span>
                <button type="button" className="ttrip-navi" disabled={busy || locating || boardingBlocked} aria-busy={locating}
                  onClick={() => onAdvance("arrived")}>
                  {appText("Проверить местоположение", "Урынды тикшерергә")}
                </button>
              </div>
            )}

            {/* «Пассажир не вышел» — по честному таймингу сервера (5 бесплатных минут + 3 сверх). */}
            {noShowReady && (
              <button type="button" className="ttrip-noshow" onClick={() => setConfirmNoShow(true)}>
                {appText("Пассажир не вышел", "Пассажир сыҡманы")}
              </button>
            )}

            {note && (
              <p className="ttrip__err" role="alert">
                {note}
              </p>
            )}

            {/* InstantSafetyRow: SOS — безопасность водителя тоже продукт. */}
            <button type="button" className="ttrip-sos" onClick={onSafety}>
              <IconWarn size={18} /> {appText("SOS", "SOS")}
            </button>

            <button type="button" className="ttrip-cancel" onClick={() => !busy && setConfirmCancel(true)} disabled={busy || boardingBlocked}>
              {appText("Отменить заказ", "Заказды кире алыу")}
            </button>
          </div>

          {/* Главный переход фазы закреплён снизу — не уезжает за край и при крупном шрифте. */}
          <div className="ttrip__bar">
            <button
              type="button"
              className="btn-primary ttrip__primary"
              onKeyDown={event => {
                if (event.repeat && (event.key === "Enter" || event.key === " ")) event.preventDefault();
              }}
              onClick={event => {
                if (!primary.next || busy || boardingBlocked) return;
                const reassigns = order.reassigns ?? 0;
                const first = arrivalTap.current;
                // После быстрого ответа та же кнопка уже означает посадку. Двойной тап
                // может прийти как два одиночных клика, поэтому отсчитываем от первого.
                if (primary.next === "onboard" && first?.id === order.id && first.reassigns === reassigns &&
                    (event.detail > 1 || event.timeStamp - first.at < 500)) return;
                if (primary.next === "arrived") arrivalTap.current = { id: order.id, reassigns, at: event.timeStamp };
                onAdvance(primary.next);
              }}
              disabled={busy || boardingBlocked || !primary.next}
            >
              {busy ? <span className="spinner spinner--sm spinner--on-filled" aria-hidden /> : primary.label}
            </button>
          </div>
        </div>
      </div>

      {confirmCancel && !boardingBlocked && (
        <AlertDialog
          title={appText("Отменить поездку?", "Сәфәрҙе кире алаһыңмы?")}
          text={order.for_other ? appText(
            "Заказ закроется у тебя. Заказчик увидит отмену или продолжение поиска. Если отменять принятые заказы часто, новые предложения могут на время приостановиться.",
            "Заказ һиндә ябыла. Заказсы заказдың кире алыныуын йәки машина эҙләүҙең дауам итеүен күрер. Ҡабул ителгән заказҙарҙы йыш кире алһаң, яңы тәҡдимдәр бер аҙға килмәй торорға мөмкин."
          ) : appText(
            "Заказ закроется у тебя. Пассажир увидит отмену или продолжение поиска. Если отменять принятые заказы часто, новые предложения могут на время приостановиться.",
            "Заказ һиндә ябыла. Пассажир заказдың кире алыныуын йәки машина эҙләүҙең дауам итеүен күрер. Ҡабул ителгән заказҙарҙы йыш кире алһаң, яңы тәҡдимдәр бер аҙға килмәй торорға мөмкин."
          )}
          onClose={() => !busy && setConfirmCancel(false)}
          confirm={{
            label: appText("Отменить поездку", "Сәфәрҙе кире алыу"),
            tone: "danger",
            disabled: busy,
            onClick: () => {
              setConfirmCancel(false);
              onCancel();
            },
          }}
          dismiss={{ label: appText("Продолжить поездку", "Сәфәрҙе дауам итеү"), onClick: () => setConfirmCancel(false), disabled: busy }}
        />
      )}
      {confirmNoShow && noShowReady && (
        <AlertDialog
          title={appText("Пассажир не вышел?", "Пассажир сыҡманымы?")}
          text={order.for_other ? appText(
            "Заказ закроется. Заказчику зафиксируется плата за подачу. Уточни, успевает ли пассажир.",
            "Заказ ябыла. Заказсыға килеү хаҡы яҙыла. Пассажир өлгөрәме — шуны асыҡла.",
          ) : appText(
            "Заказ закроется, пассажиру зафиксируется плата за подачу. Позвони ему перед этим — вдруг уже бежит.",
            "Заказ ябыла, пассажирға килеү хаҡы яҙыла. Тәүҙә шылтыратып ҡара — бәлки, йүгереп килә лә."
          )}
          onClose={() => setConfirmNoShow(false)}
          confirm={{
            label: appText("Да, не вышел", "Эйе, сыҡманы"),
            tone: "danger",
            onClick: () => {
              setConfirmNoShow(false);
              onNoShow();
            },
          }}
          dismiss={{ label: appText("Ещё подожду", "Тағы көтәм"), onClick: () => setConfirmNoShow(false) }}
        />
      )}
    </>
  );
}

/** InstantWaitingRow: «Бесплатное ожидание 4:59» с убывающей полоской, потом «Платное ожидание · +N ₽/мин». */
function WaitingRow({ order, now }: { order: InstantOrder; now: number }) {
  const { appText } = useLang();
  const startMs = serverMs(order.waiting_started_at);
  if (Number.isNaN(startMs)) return null;
  const elapsed = Math.max(0, Math.floor((now - startMs) / 1000));
  const freeSec = order.wait_free_min * 60;
  const isFree = elapsed < freeSec;
  const left = freeSec - elapsed;
  const leftLabel = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  // Местный счётчик не знает общего потолка, поэтому на экране только ставка.
  const rate = order.wait_fee_rub_per_min;
  const showRate = Number.isFinite(rate) && rate > 0;
  const freeLeft = freeSec > 0 ? Math.min(1, Math.max(0, left / freeSec)) : 0;
  return (
    <div className={"ttrip-wait" + (!isFree && showRate ? " is-paid" : "")}>
      <span className="ttrip-wait__row">
        <IconClock size={18} />
        <strong>
          {isFree
            ? appText(`Бесплатное ожидание ${leftLabel}`, `Бушлай көтөү ${leftLabel}`)
            : showRate
              ? appText(`Платное ожидание · +${rate} ₽/мин`, `Түләүле көтөү · +${rate} ₽/мин`)
              : appText("Ожидание", "Көтөү")}
        </strong>
      </span>
      {isFree && (
        <span className="ttrip-wait__bar" aria-hidden>
          <i style={{ width: `${freeLeft * 100}%` }} />
        </span>
      )}
    </div>
  );
}

// ----------------------------- Кабинет: дашборд, отдых, прогресс смены -----------------------------
/** RU-плюрал «заказ/заказа/заказов». */
const ordersRu = (n: number) => pluralRu(n, "заказ", "заказа", "заказов");
const feePct = (v: number) => `${String(Math.round(v * 100) / 100).replace(".", ",")}%`;

/**
 * TaxiDashboardCard: тёмно-зелёная плашка «Чистыми сегодня» + лесенка комиссии по поездкам.
 * Комиссию показываем всегда — водитель видит, сколько с него берут, до конца дня.
 */
function TaxiDashboardCard({ wd }: { wd: Workday }) {
  const { appText } = useLang();
  const tiers = wd.fee_tiers?.length ? wd.fee_tiers : [3, 8, 15];
  const bounds = wd.fee_tier_trips ?? [];
  const activeIdx = bounds.length < 2 ? 0 : wd.trips_done < bounds[0] ? 0 : wd.trips_done < bounds[1] ? 1 : 2;
  const note = wd.promo_active
    ? (() => {
        const dl = wd.promo_days_left ?? 0;
        const after = wd.fee_after_promo_percent;
        return appText(
          `Сейчас ${feePct(wd.fee_percent)} — промо для первых водителей. Осталось ${dl} ${pluralRu(dl, "день", "дня", "дней")}.${after != null ? ` Потом — ${feePct(after)}.` : ""} Всё равно ниже, чем у агрегаторов.`,
          `Хәҙер ${feePct(wd.fee_percent)} — беренсе йөрөтөүселәр өсөн промо. ${dl} көн ҡалды.${after != null ? ` Шунан — ${feePct(after)}.` : ""} Барыбер агрегаторҙарҙан түбәнерәк.`
        );
      })()
    : wd.fee_next_percent != null && wd.fee_trips_to_next != null
      ? appText(
          `Сейчас ${feePct(wd.fee_percent)} — стартовая ставка. Через ${wd.fee_trips_to_next} ${pluralRu(wd.fee_trips_to_next, "поездку", "поездки", "поездок")} станет ${feePct(wd.fee_next_percent)}. Всё равно ниже, чем у агрегаторов.`,
          `Хәҙер ${feePct(wd.fee_percent)} — башланғыс. Тағы ${wd.fee_trips_to_next} юлдан ${feePct(wd.fee_next_percent)} булыр. Барыбер агрегаторҙарҙан түбәнерәк.`
        )
      : appText(`Текущая ставка комиссии — ${feePct(wd.fee_percent)}.`, `Хәҙерге комиссия ставкаһы — ${feePct(wd.fee_percent)}.`);
  return (
    <section className="tdash">
      <div className="tdash__hero">
        <div className="tdash__text">
          <small>{appText("Чистыми сегодня", "Бөгөн таҙа килем")}</small>
          <b>{kopExactLabel(wd.net_today_kop)}</b>
          <span>{appText(`${wd.orders_today} ${ordersRu(wd.orders_today)}`, `${wd.orders_today} заказ`)}</span>
          <em>
            {appText(
              `Пассажиры: ${kopExactLabel(wd.gross_today_kop)} · комиссия: ${kopExactLabel(wd.fee_today_kop)}`,
              `Пассажирҙар: ${kopExactLabel(wd.gross_today_kop)} · комиссия: ${kopExactLabel(wd.fee_today_kop)}`
            )}
          </em>
        </div>
        <span className="tdash__car" aria-hidden><IconCar size={30} /></span>
      </div>
      <div className="tdash__fee">
        <div className="tdash__fee-row">
          <span>{appText("Комиссия сервиса", "Сервис комиссияһы")}</span>
          <b>{feePct(wd.fee_percent)}</b>
        </div>
        <div className="tdash__tiers" aria-hidden>
          {tiers.map((t, i) => (
            <span key={i} className={"tdash__tier" + (i === activeIdx ? " is-on" : "")}>
              {feePct(t)}
            </span>
          ))}
        </div>
        <p>{note}</p>
      </div>
    </section>
  );
}

/** TaxiShiftProgressCard: «Смена за рулём», «За рулём 2 ч 15 мин», полоса к лимиту; последний час — тёплое предупреждение. */
function TaxiShiftProgressCard({ wd, ru }: { wd: Workday; ru: boolean }) {
  const { appText } = useLang();
  const warm = wd.remaining_sec <= 3600;
  const progress = Math.min(1, Math.max(0, wd.seconds_online / Math.max(1, wd.limit_sec)));
  return (
    <section className={"tshift" + (warm ? " is-warm" : "")}>
      <div className="tshift__head">
        <IconClock size={20} />
        <strong>{appText("Смена за рулём", "Руль артындағы смена")}</strong>
        <span>{appText(`из ${wd.limit_hours} ч`, `${wd.limit_hours} сәғәттән`)}</span>
      </div>
      <b className="tshift__time">{ru ? `За рулём ${durationLabel(wd.seconds_online, true)}` : `Руль артында ${durationLabel(wd.seconds_online, false)}`}</b>
      <span className="tshift__bar" aria-hidden>
        <i style={{ width: `${progress * 100}%` }} />
      </span>
      <p>
        {warm
          ? appText("До отдыха меньше часа 🌙 Спокойно заверши дела на линии.", "Ялға бер сәғәттән дә әҙерәк ҡалды 🌙 Линиялағы эштәреңде тыныс ҡына тамамла.")
          : appText(
              `Считаем поездки и доставки вместе. После ${wd.limit_hours} часов за рулём — отдых до утра. Попутка в лимит не входит: это твоя дорога, а не работа.`,
              `Сәфәрҙәрҙе һәм илтеүҙәрҙе бергә иҫәпләйбеҙ. Руль артында ${wd.limit_hours} сәғәттән һуң — иртәнгә тиклем ял. Юлдаш сәфәре иҫәпкә инмәй: был һинең юлың, эш түгел.`
            )}
      </p>
      {/* Неделя: день видно на полоске, а недельный потолок был невидим — говорим ДО блока. */}
      {(wd.week_seconds ?? 0) > 0 && (() => {
        const weekLimitH = wd.week_limit_hours ?? 0;
        const close = weekLimitH > 0 && (wd.week_seconds ?? 0) >= weekLimitH * 3600 - 4 * 3600;
        return (
          <p className={"tshift__week" + (close ? " is-close" : "")}>
            {ru
              ? `За неделю ${durationLabel(wd.week_seconds ?? 0, true)} из ${weekLimitH} ч${close ? " — недельный запас на исходе" : ""}`
              : `Аҙна эсендә ${durationLabel(wd.week_seconds ?? 0, false)}, ${weekLimitH} сәғәттән${close ? " — аҙналыҡ запас бөтөп бара" : ""}`}
          </p>
        );
      })()}
    </section>
  );
}

/** TaxiWeekRestCard: недельный потолок закрыл линию — окно скользящее, «завтра с 6» тут было бы враньём. */
function TaxiWeekRestCard({ wd, ru, onCreateRide }: { wd: Workday; ru: boolean; onCreateRide: () => void }) {
  const { appText } = useLang();
  const weekH = wd.week_limit_hours ?? 0;
  return (
    <section className="trest">
      <div className="trest__head">
        <span className="trest__moon" aria-hidden><YuMoon size={20} /></span>
        <strong>{appText("Недельный отдых", "Аҙналыҡ ял")}</strong>
      </div>
      <p>
        {ru
          ? `За неделю ты уже ${durationLabel(wd.week_seconds ?? 0, true)} за рулём — это потолок в ${weekH} часов 🌙 Линия откроется сама, как только самые старые часы выпадут из недели.`
          : `Аҙна эсендә һин ${durationLabel(wd.week_seconds ?? 0, false)} руль артында — был ${weekH} сәғәтлек сик 🌙 Иң иҫке сәғәттәр аҙнанан төшкәс, линия үҙе асыласаҡ.`}
      </p>
      {!wd.return_ride_used && (
        <button type="button" className="tdc__text-btn trest__text" onClick={onCreateRide}>
          {appText("Взять попутчика домой", "Өйгә юлдаш алырға")}
        </button>
      )}
    </section>
  );
}

/** TaxiRestCard: «Ты сегодня за рулём 8 часов 🌙», когда снова на линию, «один попутчик домой». */
function TaxiRestCard({ wd, ru, onCreateRide }: { wd: Workday; ru: boolean; onCreateRide: () => void }) {
  const { appText } = useLang();
  const unlock = wd.unlock_at ? formatWhen(wd.unlock_at, ru) : null;
  return (
    <section className="trest">
      <div className="trest__head">
        <span className="trest__moon" aria-hidden><YuMoon size={22} /></span>
        <strong>{appText(`Ты сегодня за рулём ${wd.limit_hours} часов 🌙`, `Һин бөгөн ${wd.limit_hours} сәғәт руль артында 🌙`)}</strong>
      </div>
      <p>
        {unlock
          ? appText(`Отдохни — снова на линию: ${unlock}. Хорошо поработал 👏`, `Ял ит — йәнә линияға: ${unlock}. Яҡшы эшләнең 👏`)
          : appText("Отдохни — завтра с 6 утра снова на линию. Хорошо поработал 👏", "Ял ит — иртәгә иртәнге 6-нан йәнә линияға. Яҡшы эшләнең 👏")}
      </p>
      {!wd.return_ride_used ? (
        <div className="trest__ride">
          <strong>{appText("Возьми одного попутчика домой", "Бер юлдашты өйгә алып ҡайт")}</strong>
          <p>
            {appText(
              "Машина всё равно едет назад — подвези земляка. Одна публикация попутки до конца отдыха.",
              "Машина барыбер кире ҡайта — яҡташыңды ултыртып ҡайт. Ял бөткәнсе бер генә юлдаш сәфәре."
            )}
          </p>
          <button type="button" className="btn-primary trest__btn" onClick={onCreateRide}>
            <IconCar size={20} /> {appText("Опубликовать поездку домой", "Өйгә сәфәр баҫтырыу")}
          </button>
        </div>
      ) : (
        <b className="trest__done">{appText("Попутчик домой уже опубликован 💚 Лёгкой дороги!", "Өйгә юлдаш инде баҫтырылған 💚 Юлың еңел булһын!")}</b>
      )}
    </section>
  );
}
