// ================================================================
//  «Быстрый заказ» — такси, пассажир. RequireAuth → /taxi
//  (зеркало backend routers/instant.py + taxi.py).
//
//  Поток: гейт города (availability) → «Куда едем» (точка Б + карта,
//  быстрые адреса Дом/Работа/недавние) → оценка цены (estimate,
//  класс Эконом/Комфорт) → «Сейчас / На время» → «Вызвать» →
//  «Ищем машину» (поллинг) → «Водитель едет» (карта A→B, ETA,
//  телефон ПОСЛЕ accept, чат, отмена). Восстановление активного заказа.
//
//  Мягкая деградация: instant/* появятся на проде после мержа
//  release-2026-07 → до этого 404/405 → «Такси скоро».
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { loadTaxiRoute, saveTaxiRoute, discardTaxiRoute } from "../utils/taxiRouteDraft";
import { classPickupMinutes, pickupObservationRemaining, startPickupObservation } from "../utils/taxiPickupTiming";
import { useTaxiNearbyMap } from "./useTaxiNearbyMap";
import { useLocation, useNavigate, type NavigateFunction } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { usePassengerCancellation } from "../components/usePassengerCancellation";
import { BOARDING_NO_TRIP_TITLE, closedWithoutBoarding, taxiCancellation } from "../utils/taxiCancellation";
import { preorderTimedOut, PREORDER_TIMEOUT_TITLE, PREORDER_TIMEOUT_BODY } from "../utils/taxiPreorder";
import { TAXI_ATTEMPT_PREFIX } from "../utils/privacy";
import { storageOperation } from "../utils/storageHealth";
import { taxiSosState } from "../utils/sosLink";
import { ApiError, getAccountSession, getSessionGeneration } from "../api/client";
import { requireNoPendingTaxiAttempt, taxiAttemptKeyForGeneration } from "../api/taxiAttempt";
import { useFeatures } from "../features";
import {
  fetchTaxiAvailability,
  instantEstimate,
  createInstantOrder,
  acknowledgeTaxiAttempt,
  pendingTaxiAttempt,
  TaxiAttemptUnknown,
  createScheduledOrder,
  fetchMyOrders,
  fetchInstantOrder,
  isPassengerOrderSnapshot,
  ACTIVE_PASSENGER_STATUSES,
  isUnlocked,
  fetchAlternatives,
  addAlternative,
  type InstantOrder,
  type EstimateInput,
  type EstimateResult,
  type TaxiCategory,
  type FallbackOption,
  type PaymentMethod,
} from "../api/instant";
import {
  fetchSavedPlaces,
  fetchRecentPlaces,
  addRecentPlace,
  markSavedPlaceUsed,
} from "../api/places";
import { geocode, reverseGeocode } from "../api/discovery";
import { track } from "../analytics";
import { SubHeader } from "./ConsentsScreen";
import WeatherWarningCard, { useRouteWeather } from "../components/WeatherWarningCard";
import ShareTripCard from "../components/ShareTripCard";
import TaxiGuestAccessCard from "../components/TaxiGuestAccessCard";
import TaxiTripActions, { isQueueSnapshot, WaitForCarCard } from "../components/TaxiTripActions";
import { isOlderBoardingSnapshot, useTaxiBoardingDispute } from "../components/TaxiBoardingDispute";
import { isOlderEarlyExitSnapshot, useTaxiEarlyExit } from "../components/TaxiEarlyExit";
import PriceComplaint from "../components/PriceComplaint";
import PriceFactors from "../components/PriceFactors";
import TaxiPriceConsent from "../components/TaxiPriceConsent";
import PayMethodPicker, { rememberedPayMethod } from "../components/PayMethodPicker";
import { TaxiOptions, TaxiRoundTrip, TaxiStops, type OrderStop } from "../components/TaxiOrderExtras";
import WaitlistForm from "../components/WaitlistForm";
import { LoadingList } from "../components/States";
import YandexMap, { type GeoPoint } from "../components/YandexMap";
import { IconCar, IconStar, IconPhone, IconChat, IconHome, IconWork, IconPin, IconClock, IconBolt, IconChevron, IconClose, IconProfile, IconShield } from "../components/Icons";
import { YuMoon, YuWomenOnly } from "../components/BrandIcons";
import { priceLabel, kopExactLabel } from "../utils/format";
import { serverMs } from "../utils/serverTime";
import { pickupStatus } from "../utils/taxiArrival";
import { taxiRequest } from "../utils/taxiRequest";
import { taxiMapPoint, validTaxiPoints } from "../utils/taxiPoints";
import { minDateTimeNow, maxDateTimeInDays } from "../utils/dateInput";
import { setActiveTaxiOrder, setTaxiOrderOnScreen } from "../navSignals";
import TaxiTripProgress from "../components/TaxiTripProgress";
import TaxiPassengerCompleted from "./TaxiPassengerCompletedScreen";
import TaxiSheet, { TaxiSheetOverlayButton, type TaxiSheetStop } from "../components/TaxiSheet";
import { useSheetExit } from "../components/useSheetExit";

/** Класс машины человеческой строкой (подписи живут в клиенте, коды — на сервере). */
function categoryLabel(cat: string, appText: (ru: string, ba: string) => string): string {
  switch (cat) {
    case "standard":
      return appText("Эконом", "Эконом");
    case "comfort":
      return appText("Комфорт", "Комфорт");
    case "business":
      return appText("Бизнес", "Бизнес");
    case "minivan":
      return appText("Минивэн", "Минивэн");
    default:
      return cat;
  }
}

type Point = { lat: number; lng: number; text: string };
type View = "boot" | "error" | "attemptUnknown" | "gate" | "compose" | "tracking";

function locateTaxiPickup(onPoint: (point: GeoPoint | null) => void) {
  if (!navigator.geolocation) {
    onPoint(null);
    return;
  }
  navigator.geolocation.getCurrentPosition(
    p => onPoint({ lat: p.coords.latitude, lng: p.coords.longitude }),
    () => onPoint(null),
    { timeout: 8000, maximumAge: 60000 },
  );
}

/**
 * «Такси скоро в твоём городе» — карточка закрытого такси. Обычная функция, а не компонент:
 * экран вызывает её на месте (хуки у него свои), а App показывает ту же карточку гостю,
 * когда такси выключено целиком, — вместо просьбы войти ради «скоро».
 */
export function taxiGateView({
  appText,
  ru,
  navigate,
  message,
  city,
  afterBreakdown = false,
  scheduledUnknown = false,
  instantAttemptSeen = false,
}: {
  appText: (ru: string, ba: string) => string;
  ru: boolean;
  navigate: NavigateFunction;
  message: { ru: string; ba: string } | null;
  city: string;
  afterBreakdown?: boolean;
  scheduledUnknown?: boolean;
  instantAttemptSeen?: boolean;
}) {
  return (
    <>
      <SubHeader title={appText("Такси Юлдаш", "Юлдаш такси")} onBack={() => navigate(-1)} />
      <div className="state" style={{ paddingTop: 40 }}>
        <div className="state__icon"><IconCar size={34} /></div>
        <h2>{appText("Такси скоро в твоём городе 🚕", "Такси тиҙҙән ҡалаңда 🚕")}</h2>
        <p>
          {message
            ? (ru ? message.ru : message.ba)
            : appText(
                "Мы уже готовим быстрый заказ в твоём городе. Загляни чуть позже — а пока попутки ждут на карте.",
                "Тиҙ заказды әҙерләйбеҙ. Аҙыраҡ һуңынан кил — әлегә юлдаштар картала көтә."
              )}
        </p>
        {/* Почему именно тут пусто. Иначе выглядит как «до нас не дошли руки»,
            а причина обратная: пускаем город, только когда машины реально рядом. */}
        <p className="demand__quiet">
          {appText(
            "Мы подключаем города по очереди, чтобы машины точно были рядом. А попутка уже работает по всей республике.",
            "Ҡалаларҙы сиратлап тоташтырабыҙ — машиналар яҡында булһын өсөн. Ә юлдаш инде бөтә республикала эшләй."
          )}
        </p>
        {afterBreakdown && <BreakdownOrderHelp notCreated={!scheduledUnknown && !instantAttemptSeen} />}
        {scheduledUnknown && <BreakdownPreorderUnknown />}

        {/* Дверь вместо тупика: город включают, когда в нём набирается достаточно людей.
            Оставленный номер — это и есть тот набор, а для человека — обещание позвать. */}
        <WaitlistForm city={city} />

        <button type="button" className="btn-primary" onClick={() => navigate("/map")}>
          {appText("К попуткам", "Юлдаштарға")}
        </button>
      </div>
    </>
  );
}

function pendingBreakdownPreorderKey(generation: string | undefined, orderId: number | null) {
  if (!generation || orderId === null) return null;
  const owner = getAccountSession();
  return owner?.generation === generation
    ? `${TAXI_ATTEMPT_PREFIX}scheduled.${generation}.${owner.userId}.${orderId}`
    : null;
}

function hasPendingBreakdownPreorder(key: string | null) {
  try { return key !== null && storageOperation(() => localStorage.getItem(key)) === "1"; }
  catch { return false; }
}

function clearPendingBreakdownPreorder(key: string | null) {
  try { if (key !== null) storageOperation(() => localStorage.removeItem(key)); }
  catch { /* При недоступном хранилище сохраняем возможность сверки. */ }
}

function BreakdownPreorderUnknown() {
  const { appText } = useLang();
  const navigate = useNavigate();
  return (
    <div className="notice">
      <p role="status">{appText("Статус заказа неизвестен.", "Заказдың хәле билдәһеҙ.")}</p>
      <button type="button" className="btn-soft" onClick={() => navigate("/scheduled")}>
        {appText("Предзаказы", "Алдан заказдар")}
      </button>
    </div>
  );
}

function BreakdownOrderHelp({ message, onRetry, notCreated = true }: {
  message?: string;
  onRetry?: () => void;
  notCreated?: boolean;
}) {
  const { appText } = useLang();
  const navigate = useNavigate();
  return (
    <div className="notice">
      {message && <p>{message}</p>}
      {notCreated && <p>{appText("Новый заказ не создан.", "Яңы заказ булдырылманы.")}</p>}
      {onRetry && (
        <button type="button" className="btn-soft" onClick={onRetry}>{appText("Повторить", "Ҡабатлау")}</button>
      )}
      <button type="button" className="btn-soft" onClick={() => navigate("/help")}>
        {appText("Помощь", "Ярҙәм")}
      </button>
    </div>
  );
}

const POLL_MS = 3500;
/** Насколько вперёд сервер принимает предзаказ (`scheduled_max_days` в конфиге). */
const SCHEDULE_MAX_DAYS = 7;

function passengerOrderIsActive(order: InstantOrder): boolean {
  if (preorderTimedOut(order)) return false;
  return ACTIVE_PASSENGER_STATUSES.includes(order.status)
    || (order.status === "expired" && serverMs(order.wait_until) > Date.now());
}

// Сервер может вернуть тот же заказ в поиск после отказа водителя.
function canRefreshOrder(order: InstantOrder): boolean {
  if (order.status === "done") return false;
  return order.status !== "cancelled" || (order.cancel_by === "driver" && !order.no_show);
}

export default function InstantOrderScreen() {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const features = useFeatures();

  const [view, setView] = useState<View>("boot");
  const [gateMsg, setGateMsg] = useState<{ ru: string; ba: string } | null>(null);
  /** Город, который сервер узнал по координатам, — подставим в форму раннего доступа. */
  const [gateCity, setGateCity] = useState("");

  // Точка А — «моё место» (геолокация). Точка Б — назначение.
  const [from, setFrom] = useState<Point | null>(null);
  const [to, setTo] = useState<Point | null>(null);

  const [order, setOrder] = useState<InstantOrder | null>(null);
  const [ownerGeneration] = useState(getSessionGeneration);
  const { state } = useLocation();
  const scheduledOrderId: number | null = state?.generation === ownerGeneration
    && Number.isSafeInteger(state.scheduledOrderId) && state.scheduledOrderId > 0
    ? state.scheduledOrderId : null;
  const breakdownOrderId: number | null = state?.generation === ownerGeneration
    && Number.isSafeInteger(state.breakdownOrderId) && state.breakdownOrderId > 0
    ? state.breakdownOrderId : null;
  const preorderKey = pendingBreakdownPreorderKey(ownerGeneration, breakdownOrderId);
  const [seenInstantSources, setSeenInstantSources] = useState<ReadonlySet<string>>(() => new Set());
  const instantAttemptSeen = preorderKey !== null && seenInstantSources.has(preorderKey);
  useEffect(() => {
    if (preorderKey === null) return;
    const scopedKey = taxiAttemptKeyForGeneration(ownerGeneration);
    if (scopedKey === null) return;
    const attemptKey = scopedKey;
    const source = preorderKey;
    function remember() {
      if (taxiAttemptKeyForGeneration(ownerGeneration) !== attemptKey) return;
      setSeenInstantSources(seen => seen.has(source) ? seen : new Set([...seen, source]));
    }
    function refresh() {
      try { if (localStorage.getItem(attemptKey) !== null) remember(); }
      catch { /* При сбое чтения экран сохраняет уже известное состояние. */ }
    }
    function syncStorage(event: StorageEvent) {
      // При снятии отметки другая вкладка могла уже показать подтверждённый заказ.
      if (event.storageArea === localStorage && event.key === attemptKey) remember();
    }
    refresh();
    window.addEventListener("storage", syncStorage);
    window.addEventListener("pageshow", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.removeEventListener("storage", syncStorage);
      window.removeEventListener("pageshow", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [ownerGeneration, preorderKey]);
  const [breakdownForOther, setBreakdownForOther] = useState(false);
  const sosTrip = useRef<{ id: number; orderId: number | null } | null>(null);
  useLayoutEffect(() => {
    sosTrip.current = view === "tracking" && order && isUnlocked(order.status)
      ? { id: order.id, orderId: order.role === "passenger" ? order.id : null }
      : null;
    return () => { sosTrip.current = null; };
  }, [view, order]);
  const [draft, setDraft] = useState<ReturnType<typeof loadTaxiRoute>>(null);
  const manualPickup = useRef(false);
  useEffect(() => {
    if (view === "tracking" && order) {
      acknowledgeTaxiAttempt(order);
    }
  }, [order, view, ownerGeneration]);

  // Как в Android: во время поиска и самой поездки нижние вкладки уходят, чтобы
  // случайный тап не выбросил человека из критического сценария.
  const liveTaxiOnScreen =
    view === "tracking" && !!order && ACTIVE_PASSENGER_STATUSES.includes(order.status);
  useEffect(() => {
    setTaxiOrderOnScreen(liveTaxiOnScreen);
    return () => setTaxiOrderOnScreen(false);
  }, [liveTaxiOnScreen]);

  // Android держит принятую поездку в NavSignals: при уходе на вкладки остаётся живая
  // полоска, а экран способов оплаты знает номер текущего заказа без query-параметра.
  useEffect(() => {
    if (order && ["accepted", "arriving", "onboard"].includes(order.status)) {
      setActiveTaxiOrder(order);
    } else if (order && ["done", "cancelled", "expired"].includes(order.status)) {
      setActiveTaxiOrder(null);
    }
  }, [order]);

  const seedPickupPoint = useCallback((point: GeoPoint | null, current: () => boolean) => {
    if (!point || !current() || manualPickup.current) return;
    const origin = { lat: point.lat, lng: point.lng, text: appText("Моё место", "Урыным") };
    setFrom(origin);
    // Геокодер уточняет подпись только пока это всё ещё автоматически выбранная точка.
    reverseGeocode(origin.lat, origin.lng)
      .then(r => {
        if (current() && r.title) setFrom(previous => previous === origin ? { ...origin, text: r.title } : previous);
      })
      .catch(() => {});
  }, [appText]);

  const seedBreakdownRoute = useCallback((completed: InstantOrder, saved: ReturnType<typeof loadTaxiRoute>) => {
    const stop = taxiMapPoint(completed.breakdown_stop?.lat, completed.breakdown_stop?.lng);
    const destination = taxiMapPoint(completed.to_lat, completed.to_lng);
    // GPS заказчика здесь не подменяет фактическую точку остановки машины.
    const pickup = saved ? saved.from : stop && { ...stop, text: appText("Место остановки", "Туҡтаған урын") };
    manualPickup.current = Boolean(pickup);
    setFrom(pickup);
    setTo(saved ? saved.to : destination && { ...destination, text: completed.to_text });
    setBreakdownForOther(Boolean(completed.for_other));
    setDraft(saved);
    return pickup;
  }, [appText]);

  // ---------------- boot: восстановление активного заказа, затем форма нового ----------------
  const bootController = useRef<AbortController | null>(null);
  const clearingBreakdownEntry = useRef(false);
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;
  const showCreatedOrder = useCallback((created: InstantOrder) => {
    if (getSessionGeneration() !== ownerGeneration) return;
    bootController.current?.abort();
    setOrder(created);
    setView("tracking");
    if (breakdownOrderId !== null) {
      clearingBreakdownEntry.current = true;
      navigateRef.current("/taxi", { replace: true });
    }
  }, [ownerGeneration, breakdownOrderId]);
  const boot = useCallback(() => {
    if (getSessionGeneration() !== ownerGeneration) return;
    bootController.current?.abort();
    const controller = new AbortController();
    bootController.current = controller;
    const current = () => !controller.signal.aborted && getSessionGeneration() === ownerGeneration;
    setView("boot");
    const bootRevision = loadTaxiRoute(ownerGeneration)?.revision ?? null;
    const restoreTrip = (locatePickup: boolean) => {
      if (!current()) return;
      taxiRequest(signal => fetchMyOrders(5, signal, true), controller.signal)
        .then(async (list) => {
          if (!current()) return;
          const live = list.find(passengerOrderIsActive);
          if (live) {
            discardTaxiRoute(ownerGeneration, bootRevision);
            setOrder(live);
            setView("tracking");
            return;
          }
          if (breakdownOrderId !== null) {
            const owner = getAccountSession();
            if (!owner || owner.generation !== ownerGeneration) throw new Error("Session changed");
            const completed = await taxiRequest(signal => fetchInstantOrder(breakdownOrderId, signal, ownerGeneration), controller.signal);
            if (!current()) return;
            if (getAccountSession()?.userId !== owner.userId || completed?.id !== breakdownOrderId ||
                !isPassengerOrderSnapshot(completed, owner.userId) || completed.status !== "done" ||
                completed.early_finish_reason !== "breakdown") throw new Error("Unexpected breakdown order");
            setOrder(null);
            const saved = loadTaxiRoute(ownerGeneration);
            checkAvailability(seedBreakdownRoute(completed, saved?.breakdownOrderId === breakdownOrderId ? saved : null), true);
            return;
          }
          if (scheduledOrderId !== null) {
            const owner = getAccountSession();
            if (!owner || owner.generation !== ownerGeneration) throw new Error("Session changed");
            const selected = await taxiRequest(signal => fetchInstantOrder(scheduledOrderId, signal, ownerGeneration), controller.signal);
            if (!current()) return;
            if (getAccountSession()?.userId !== owner.userId || selected?.id !== scheduledOrderId
              || !isPassengerOrderSnapshot(selected, owner.userId) || !Number.isFinite(serverMs(selected.scheduled_at))
              || selected.status === "scheduled") throw new Error("Unexpected scheduled order");
            if (passengerOrderIsActive(selected)) discardTaxiRoute(ownerGeneration, bootRevision);
            setOrder(selected);
            setView("tracking");
            return;
          }
          const stored = loadTaxiRoute(ownerGeneration);
          const awaitingPreorderCheck = hasPendingBreakdownPreorder(
            pendingBreakdownPreorderKey(ownerGeneration, stored?.breakdownOrderId ?? null),
          );
          const saved = awaitingPreorderCheck ? null : stored;
          setDraft(saved);
          if (awaitingPreorderCheck) {
            manualPickup.current = false;
            setFrom(null);
            setTo(null);
            setBreakdownForOther(false);
          }
          if (saved) {
            if (saved.from) {
              manualPickup.current = true;
              setFrom(saved.from);
            }
            setTo(saved.to);
          }
          const openNewOrder = (pt: GeoPoint | null) => {
            if (!current()) return;
            seedPickupPoint(pt, current);
            checkAvailability(saved?.from ?? pt);
          };
          if (locatePickup && !saved?.from) {
            locateTaxiPickup(openNewOrder);
          } else {
            openNewOrder(null);
          }
        })
        // Пока свои заказы не прочитаны, отсутствие активной поездки неизвестно.
        .catch(() => { if (current()) setView("error"); });
    };
    const checkAvailability = (pt: GeoPoint | null, afterBreakdown = false) => {
      taxiRequest(signal => fetchTaxiAvailability(pt?.lat, pt?.lng, signal), controller.signal)
        .then((av) => {
          if (!current()) return;
          // Без точки city_off означает, что сервер ещё не знает район подачи.
          if (av.enabled || (afterBreakdown && !pt && av.reason === "city_off")) setView("compose");
          else {
            setGateMsg(av.message);
            setGateCity(av.city ?? "");
            setView("gate");
          }
        })
        .catch((e) => {
          if (!current()) return;
          // Старый сервер без функции — гейт; временный отказ — повтор загрузки.
          if (e instanceof ApiError && (e.status === 404 || e.status === 405)) {
            setGateMsg(null);
            setView("gate");
          } else setView("error");
        });
    };

    const pending = pendingTaxiAttempt();
    if (pending) {
      pending.then(restored => {
        if (!current()) return;
        if (restored) {
          discardTaxiRoute(ownerGeneration, bootRevision);
          showCreatedOrder(restored);
        } else restoreTrip(false);
      }).catch(() => {
        if (current()) setView("attemptUnknown");
      });
      return;
    }
    restoreTrip(true);
  }, [ownerGeneration, scheduledOrderId, breakdownOrderId, seedBreakdownRoute, seedPickupPoint, showCreatedOrder]);

  useEffect(() => {
    if (clearingBreakdownEntry.current) {
      clearingBreakdownEntry.current = false;
      // Снятие метки входа не должно стереть результат только что созданного заказа.
      if (breakdownOrderId === null && scheduledOrderId === null) return;
    }
    boot();
    return () => bootController.current?.abort();
  }, [boot, breakdownOrderId, scheduledOrderId]);

  // Поллинг и ручное обновление могут ответить в обратном порядке.
  const requested = useRef(0);
  const applied = useRef(0);
  const applyRefresh = useCallback((next: InstantOrder, sequence = ++requested.current) => {
    if (next?.role !== "passenger" || getSessionGeneration() !== ownerGeneration || !validTaxiPoints(next)) return;
    if (sequence <= applied.current) return;
    applied.current = sequence;
    setOrder(current => {
      if (!current || current.id !== next.id || !canRefreshOrder(current)) return current;
      if ((current.status === "expired" || current.wait_until) && !isQueueSnapshot(next, current.id)) return current;
      if ((next.reassigns ?? 0) < (current.reassigns ?? 0)) return current;
      if (isOlderBoardingSnapshot(next, current) || isOlderEarlyExitSnapshot(next, current)) return current;
      return next;
    });
  }, [ownerGeneration]);

  // ---------------- Поллинг активного заказа ----------------
  const pollingId = view === "tracking" && order && canRefreshOrder(order) ? order.id : null;
  useEffect(() => {
    if (pollingId == null) return;
    let alive = true;
    const tick = () => {
      const sequence = ++requested.current;
      fetchInstantOrder(pollingId, undefined, ownerGeneration)
        .then((o) => alive && applyRefresh(o, sequence))
        .catch(() => {});
    };
    const iv = window.setInterval(tick, POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(iv);
    };
  }, [pollingId, applyRefresh, ownerGeneration]);

  function backToCompose() {
    if (getSessionGeneration() !== ownerGeneration) return;
    setDraft(null);
    setBreakdownForOther(false);
    setActiveTaxiOrder(null);
    setOrder(null);
    setTo(null);
    setView("compose");
    if (!from && !manualPickup.current) {
      bootController.current?.abort();
      const controller = new AbortController();
      bootController.current = controller;
      const current = () => !controller.signal.aborted && getSessionGeneration() === ownerGeneration;
      locateTaxiPickup(point => seedPickupPoint(point, current));
    }
  }

  /**
   * Перечитать заказ прямо сейчас, не дожидаясь очередного круга поллинга.
   *
   * Нужно после действий в поездке: человек сменил адрес — и должен увидеть новую
   * цену сразу, а не через несколько секунд. Ошибку глотаем: заказ жив, следующий
   * круг поллинга подтянет его сам.
   */
  const refreshOrder = useCallback((confirmedUntil?: string) => {
    if (!order || ownerGeneration !== getSessionGeneration()) return Promise.resolve(false);
    if (confirmedUntil) {
      // POST уже подтвердил очередь. Предыдущий GET не должен отменить это подтверждение.
      applied.current = ++requested.current;
      setOrder(current => current?.id === order.id && current.status === "expired"
        ? { ...current, wait_until: confirmedUntil } : current);
    }
    const sequence = ++requested.current;
    const queue = order.status === "expired" || !!order.wait_until;
    const read = (signal?: AbortSignal) => fetchInstantOrder(order.id, signal, ownerGeneration);
    return (queue ? taxiRequest(read) : read())
      .then(o => {
        if (ownerGeneration !== getSessionGeneration() || sequence <= applied.current ||
            o?.id !== order.id || o.role !== "passenger" || !validTaxiPoints(o) ||
            (o.reassigns ?? 0) < (order.reassigns ?? 0) ||
            isOlderBoardingSnapshot(o, order) || isOlderEarlyExitSnapshot(o, order) ||
            (queue && !isQueueSnapshot(o, order.id))) return false;
        applyRefresh(o, sequence);
        return true;
      })
      .catch(() => false);
  }, [order, applyRefresh, ownerGeneration]);

  const deadline = order?.status === "expired" ? serverMs(order.wait_until) : 0;
  const [, tickDeadline] = useState(0);
  useEffect(() => {
    if (!Number.isFinite(deadline) || deadline <= 0) return;
    let timer: ReturnType<typeof setTimeout>;
    const check = () => {
      const remaining = deadline - Date.now();
      if (remaining > 0) timer = setTimeout(check, Math.min(remaining, 2_147_483_647));
      else tickDeadline(deadline);
    };
    check();
    return () => clearTimeout(timer);
  }, [deadline]);

  // Живой заказ сохраняется; отсутствие флага закрывает только новую форму.
  const scheduledUnknown = hasPendingBreakdownPreorder(preorderKey);
  if (view === "compose" && !features.taxi) {
    if (!features.ready) return <LoadingList count={2} />;
    return taxiGateView({ appText, ru, navigate, message: null, city: gateCity, afterBreakdown: breakdownOrderId !== null, scheduledUnknown, instantAttemptSeen });
  }

  // ---------------- Рендер по фазам ----------------
  if (view === "boot") {
    return (
      <>
        <SubHeader title={appText("Такси Юлдаш", "Юлдаш такси")} onBack={() => navigate(-1)} />
        <LoadingList count={2} />
      </>
    );
  }

  if (view === "error" || view === "attemptUnknown") {
    return (
      <>
        <SubHeader title={appText("Такси Юлдаш", "Юлдаш такси")} onBack={() => navigate(-1)} />
        <div className="state" role="alert">
          <p>{view === "attemptUnknown"
            ? appText("Статус заказа неизвестен. Нажми ещё раз для проверки.", "Заказдың хәле билдәһеҙ. Тикшереү өсөн тағы баҫ.")
            : appText("Не получилось загрузить такси. Проверь сеть и повтори.", "Таксиҙы йөкләп булманы. Селтәрҙе тикшереп ҡабатла.")}</p>
          <button type="button" className="btn-primary" onClick={boot}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
          {(view === "attemptUnknown" || breakdownOrderId !== null) && <BreakdownOrderHelp notCreated={false} />}
          {scheduledUnknown && <BreakdownPreorderUnknown />}
        </div>
      </>
    );
  }

  if (view === "gate") {
    return taxiGateView({ appText, ru, navigate, message: gateMsg, city: gateCity, afterBreakdown: breakdownOrderId !== null, scheduledUnknown, instantAttemptSeen });
  }

  if (view === "tracking" && order) {
    const newOrder = () => {
      if (order.role !== "passenger" || order.status !== "done" || order.early_finish_reason !== "breakdown") {
        backToCompose();
        return;
      }
      if (getSessionGeneration() !== ownerGeneration) return;
      navigate("/taxi", { state: { generation: ownerGeneration, breakdownOrderId: order.id } });
    };
    return (
      <TrackingView
        key={order.id}
        order={order}
        onSafety={() => {
          const current = getSessionGeneration();
          const trip = sosTrip.current;
          if (current !== ownerGeneration || trip?.id !== order.id) return;
          navigate("/sos", { state: taxiSosState(trip.orderId, ownerGeneration, current) });
        }}
        onClosed={applyRefresh}
        onCancelled={backToCompose}
        onNewOrder={newOrder}
        onRefresh={refreshOrder}
        onOpenChat={() => navigate(`/taxi-chat/${order.id}`)}
      />
    );
  }

  return (
    <ComposeView
      from={from}
      to={to}
      draft={draft}
      breakdownOrderId={breakdownOrderId}
      preorderKey={preorderKey ?? pendingBreakdownPreorderKey(ownerGeneration, draft?.breakdownOrderId ?? null)}
      initiallyScheduledUnknown={scheduledUnknown}
      instantAttemptSeen={instantAttemptSeen}
      onPendingDraft={boot}
      breakdownForOther={breakdownForOther}
      setFrom={(point, manual = true) => {
        if (!manual && manualPickup.current) return;
        manualPickup.current = manual && !!point;
        setFrom(point);
      }}
      setTo={setTo}
      onPickupInteraction={() => bootController.current?.abort()}
      onOrdered={showCreatedOrder}
      onUnknown={() => setView("attemptUnknown")}
      ownerGeneration={ownerGeneration}
      onScheduled={() => navigate("/scheduled")}
    />
  );
}

// ================================================================
//  Составление заказа: точка Б, оценка, класс, «Сейчас/На время».
// ================================================================
export function ComposeView({
  draft,
  breakdownOrderId = null,
  preorderKey = null,
  initiallyScheduledUnknown = false,
  instantAttemptSeen = false,
  onPendingDraft,
  breakdownForOther = false,
  from,
  to,
  setFrom,
  setTo,
  onPickupInteraction,
  onOrdered,
  onUnknown,
  ownerGeneration,
  onScheduled,
}: {
  from: Point | null;
  to: Point | null;
  draft?: ReturnType<typeof loadTaxiRoute>;
  breakdownOrderId?: number | null;
  preorderKey?: string | null;
  initiallyScheduledUnknown?: boolean;
  instantAttemptSeen?: boolean;
  onPendingDraft?: () => void;
  breakdownForOther?: boolean;
  setFrom: (p: Point | null, manual?: boolean) => void;
  setTo: (p: Point | null) => void;
  onPickupInteraction?: () => void;
  onOrdered: (o: InstantOrder) => void;
  onUnknown?: () => void;
  ownerGeneration?: string;
  onScheduled: () => void;
}) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const afterBreakdown = breakdownOrderId !== null;
  const draftOrderId = breakdownOrderId ?? draft?.breakdownOrderId;

  /** Место не дали — без точки А машину не вызвать, и это надо сказать словами. */
  const [geoNote, setGeoNote] = useState("");
  const [category, setCategory] = useState<TaxiCategory>(draft?.category ?? "standard");
  const [quote, setQuote] = useState<{
    input: EstimateInput; result: EstimateResult | null;
  } | null>(null);
  const [quoteRetry, setQuoteRetry] = useState(0);
  const [changedQuote, setChangedQuote] = useState<EstimateInput | null>(null);
  // Положение шторки: пока нет назначения — развёрнута (адреса и подсказки), после выбора —
  // наполовину: карта важнее длинной формы. Тронул руками — больше не переключаем сами.
  const [sheetStop, setSheetStop] = useState<TaxiSheetStop>("full");
  const sheetTouched = useRef(false);
  useEffect(() => {
    if (!sheetTouched.current) setSheetStop(to ? "half" : "full");
  }, [to]);
  const [when, setWhen] = useState<"now" | "later">(draft?.when ?? "now");
  const [schedAt, setSchedAt] = useState(draft?.schedAt ?? "");
  const [busy, setBusy] = useState(false);
  const [scheduledUnknown, setScheduledUnknown] = useState(initiallyScheduledUnknown);
  const submitting = useRef(false);
  const refreshPendingPreorder = useCallback(() => {
    if (preorderKey === null) return false;
    const pending = hasPendingBreakdownPreorder(preorderKey);
    if (pending && !afterBreakdown && !submitting.current) onPendingDraft?.();
    else setScheduledUnknown(pending);
    return pending;
  }, [afterBreakdown, onPendingDraft, preorderKey]);
  useEffect(() => {
    if (preorderKey === null) return;
    function syncStorage(event: StorageEvent) {
      if (event.storageArea === localStorage && (event.key === preorderKey || event.key === null)) refreshPendingPreorder();
    }
    refreshPendingPreorder();
    window.addEventListener("storage", syncStorage);
    window.addEventListener("pageshow", refreshPendingPreorder);
    document.addEventListener("visibilitychange", refreshPendingPreorder);
    return () => {
      window.removeEventListener("storage", syncStorage);
      window.removeEventListener("pageshow", refreshPendingPreorder);
      document.removeEventListener("visibilitychange", refreshPendingPreorder);
    };
  }, [preorderKey, refreshPendingPreorder]);

  // «Как меня найти» — свёрнуто по умолчанию: большинству хватает адреса,
  // а кому нужно — там подъезд, ориентир и заказ для другого человека.
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [entrance, setEntrance] = useState("");
  const [comment, setComment] = useState("");
  const [forOther, setForOther] = useState(breakdownForOther);
  const [forName, setForName] = useState("");
  const [forPhone, setForPhone] = useState("");
  const [womenOnly, setWomenOnly] = useState(draft?.womenOnly ?? false);
  /** Опции салона: кресло, коляска, животное. Фильтр жёсткий — см. TaxiOrderExtras. */
  const [options, setOptions] = useState<string[]>(draft?.options ?? []);
  /** Заезды по пути: A → точки → B, максимум три. */
  const [stops, setStops] = useState<OrderStop[]>(draft?.stops ?? []);
  /** Круговой рейс: отвезти, подождать, вернуть обратно. Только межгород. */
  const [roundTrip, setRoundTrip] = useState(draft?.roundTrip ?? false);
  const [returnWaitMin, setReturnWaitMin] = useState(draft?.returnWaitMin ?? 60);
  const [manual, setManual] = useState(!!draft?.from || (afterBreakdown && from != null));
  const pickupEdit = useRef(0);
  function markPickupInteraction() {
    pickupEdit.current++;
    onPickupInteraction?.();
  }
  const [saving, setSaving] = useState(!!draft);
  const [saveFailed, setSaveFailed] = useState(false);
  const revision = useRef(draft?.revision ?? null);
  const ended = useRef(false);
  const route = useMemo(() => ({
    breakdownOrderId: draftOrderId,
    from: manual ? from : null, to, stops, category, options, womenOnly,
    roundTrip, returnWaitMin, when, schedAt,
  }), [draftOrderId, manual, from, to, stops, category, options, womenOnly, roundTrip, returnWaitMin, when, schedAt]);
  const previous = useRef(saving ? JSON.stringify(route) : "");
  useEffect(() => {
    if (!ownerGeneration || !saving || ended.current) return;
    const fields = JSON.stringify(route);
    if (previous.current === fields) return;
    revision.current = saveTaxiRoute(ownerGeneration, route, revision.current);
    if (!revision.current) {
      setSaving(false);
      setSaveFailed(true);
    } else previous.current = fields;
  }, [ownerGeneration, saving, route]);
  /**
   * Чем рассчитаемся. Начинаем с прошлого выбора: человек платит одинаково почти всегда,
   * и спрашивать заново каждый заказ — лишний шаг там, где и так спешат.
   */
  const [payMethod, setPayMethod] = useState<PaymentMethod>(() => rememberedPayMethod());
  const [error, setError] = useState<string | null>(null);
  const [pickupCheck, setPickupCheck] = useState<{
    pickup: Point;
    attempt: number;
    enabled?: boolean;
    message?: { ru: string; ba: string };
  } | null>(() => afterBreakdown && from ? { pickup: from, attempt: 0, enabled: true } : null);
  const [pickupCheckAttempt, retryPickupCheck] = useState(0);
  const currentPickupCheck = pickupCheck?.pickup === from && pickupCheck.attempt === pickupCheckAttempt
    ? pickupCheck : null;
  // У входа из результата уже проверена исходная точка. Новый выбор требует своего ответа.
  useEffect(() => {
    if (!afterBreakdown || !from || currentPickupCheck) return;
    const controller = new AbortController();
    const current = () => !controller.signal.aborted &&
      (ownerGeneration === undefined || getSessionGeneration() === ownerGeneration);
    void taxiRequest(signal => fetchTaxiAvailability(from.lat, from.lng, signal), controller.signal)
      .then(result => {
        if (typeof result?.enabled !== "boolean") throw new Error("Invalid taxi availability");
        if (current()) setPickupCheck({ pickup: from, attempt: pickupCheckAttempt,
          enabled: result.enabled, message: result.message });
      })
      .catch(() => {
        if (current()) setPickupCheck({ pickup: from, attempt: pickupCheckAttempt });
      });
    return () => controller.abort();
  }, [afterBreakdown, from, currentPickupCheck, ownerGeneration, pickupCheckAttempt]);

  const pickupAvailable = !afterBreakdown || currentPickupCheck?.enabled === true;
  // Пустой ответ для текущей точки отличается от ошибки и ожидания ответа.
  const nearby = useTaxiNearbyMap(pickupAvailable ? from?.lat : undefined, pickupAvailable ? from?.lng : undefined, afterBreakdown);

  // Один снимок для оценки и отправки. Меняется сразу при редактировании формы,
  // поэтому старый ответ не виден даже до запуска эффекта (включая A → B → A).
  const scheduledMs = when === "later" && schedAt ? Date.parse(schedAt) : NaN;
  const scheduledAt = Number.isFinite(scheduledMs) && scheduledMs > Date.now() ? new Date(scheduledMs).toISOString() : undefined;
  const quoteInput = useMemo<EstimateInput | null>(() => {
    if (!from || !to || !pickupAvailable || (when === "later" && !scheduledAt)) return null;
    return {
      from_lat: from.lat,
      from_lng: from.lng,
      to_lat: to.lat,
      to_lng: to.lng,
      from_text: from.text,
      to_text: to.text,
      category,
      ...(options.length ? { options } : {}),
      ...(stops.length ? { waypoints: stops.map(({ lat, lng, text }) => ({ lat, lng, text })) } : {}),
      ...(roundTrip ? { round_trip: true, return_wait_min: returnWaitMin } : {}),
      ...(scheduledAt ? { scheduled_at: scheduledAt } : {}),
    };
  }, [from, to, category, options, stops, roundTrip, returnWaitMin, when, scheduledAt, pickupAvailable]);
  const [pickupObservation, setPickupObservation] = useState<{
    input: typeof quoteInput;
    started: ReturnType<typeof startPickupObservation>;
  } | null>(null);
  const currentPickup = pickupObservation?.input === quoteInput
    && pickupObservationRemaining(pickupObservation.started) > 0;
  const showPickupPreview = currentPickup && when === "now" && !womenOnly && !options.length;
  useEffect(() => {
    if (!pickupObservation || typeof window === "undefined") return;
    let timer: number;
    const recheck = () => {
      window.clearTimeout(timer);
      const remaining = pickupObservationRemaining(pickupObservation.started);
      if (remaining > 0) timer = window.setTimeout(recheck, remaining);
      else setPickupObservation((current) => current === pickupObservation ? null : current);
    };
    recheck();
    document.addEventListener("visibilitychange", recheck);
    window.addEventListener("pageshow", recheck);
    window.addEventListener("focus", recheck);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", recheck);
      window.removeEventListener("pageshow", recheck);
      window.removeEventListener("focus", recheck);
    };
  }, [pickupObservation]);


  const currentQuote = quote?.input === quoteInput ? quote : null;
  const estimate = currentQuote?.result ?? null;
  const payable = estimate?.price_with_discount ?? estimate?.price;
  const estimating = !!quoteInput && !currentQuote;

  useEffect(() => {
    if (!quoteInput) return;
    let alive = true;
    setError(null);
    const pickupStarted = startPickupObservation();
    instantEstimate(quoteInput)
      .then((result) => {
        if (!alive) return;
        const amount = result?.price_with_discount ?? result?.price;
        if (!result || !Number.isSafeInteger(result.price) || !Number.isSafeInteger(amount)
          || amount < 0 || amount > result.price || !Number.isSafeInteger(amount * 100)
          || ((result.promo_discount_kop ?? 0) > 0 && result.price_with_discount == null)) {
          throw new Error("Missing taxi estimate price");
        }
        setQuote({ input: quoteInput, result });
        setPickupObservation(result.options?.some(o => classPickupMinutes(o) !== null)
          ? { input: quoteInput, started: pickupStarted } : null);
      })
      .catch((e) => {
        if (!alive) return;
        setQuote({ input: quoteInput, result: null });
        setError(
          e instanceof ApiError && e.status === 404
            ? appText("Оценка появится после обновления сервиса.", "Баһалау яңыртыуҙан һуң күренәсәк.")
            : e instanceof ApiError && e.message
              ? e.message
              : appText("Не получилось оценить поездку.", "Сәфәрҙе баһаларға булманы.")
        );
      });
    return () => {
      alive = false;
    };
  }, [quoteInput, quoteRetry]); // eslint-disable-line react-hooks/exhaustive-deps

  // ❄️ Погода на маршруте заказа — по координатам точек (сервер округляет их до ~5 км).
  const weather = useRouteWeather({
    fromLat: from?.lat ?? null,
    fromLng: from?.lng ?? null,
    toLat: to?.lat ?? null,
    toLng: to?.lng ?? null,
    at: scheduledAt,
  });

  function priceFor(cat: TaxiCategory): number | null {
    const opt = estimate?.options?.find((o) => o.category === cat);
    return cat === category ? payable ?? null : opt?.price ?? null;
  }

  // «Подача уточняется» может быть частью успешного ответа; отсутствие цены — нет.
  const classClosed = (cat: TaxiCategory) => estimate?.options?.some(o => o.category === cat && o.open === false);
  const canOrder = !!estimate && !classClosed(category) && !busy && !scheduledUnknown && (!roundTrip || estimate.round_trip_available === true);

  function checkPendingPreorderBeforePost() {
    if (preorderKey === null || pendingBreakdownPreorderKey(ownerGeneration, draftOrderId ?? null) !== preorderKey) {
      throw new Error("Order is outside the current pre-order scope");
    }
    if (storageOperation(() => localStorage.getItem(preorderKey)) !== null) {
      throw new Error("Breakdown pre-order already awaits verification");
    }
  }

  async function order() {
    if (!canOrder || !quoteInput || payable == null || submitting.current) return;
    if (preorderKey !== null && refreshPendingPreorder()) return;
    if (when === "later" && !(scheduledMs > Date.now())) {
      setSchedAt("");
      return;
    }
    if (ownerGeneration !== undefined && getSessionGeneration() !== ownerGeneration) return;
    submitting.current = true;
    setChangedQuote(null);
    setBusy(true);
    setError(null);
    // Начало заказа такси — без координат/адресов, только безопасный контекст.
    track("taxi_order_start", { category, when });
    const body = {
      ...quoteInput,
      max_price_kop: payable * 100,
      // «Как меня найти» и «для кого» уходят вместе с заказом: чат откроется
      // только после того, как водитель примет, — до этого сказать нечего.
      comment: comment.trim() || undefined,
      entrance: entrance.trim() || undefined,
      for_name: forOther ? forName.trim() || undefined : undefined,
      for_phone: forOther ? forPhone.trim() || undefined : undefined,
      for_other: forOther || undefined,
      women_only: womenOnly || undefined,
      payment_method: payMethod,
    };
    let scheduledSent = false;
    try {
      if (quoteInput.scheduled_at) {
        await createScheduledOrder({ ...body, scheduled_at: quoteInput.scheduled_at }, preorderKey !== null ? () => {
          checkPendingPreorderBeforePost();
          requireNoPendingTaxiAttempt(ownerGeneration);
          storageOperation(() => localStorage.setItem(preorderKey, "1"));
          scheduledSent = true;
        } : undefined);
        if (scheduledSent) clearPendingBreakdownPreorder(preorderKey);
        ended.current = true;
        if (ownerGeneration) discardTaxiRoute(ownerGeneration, revision.current);
        track("instant_order_schedule", { category });
        onScheduled();
      } else {
        const o = await createInstantOrder(body, preorderKey === null ? undefined : checkPendingPreorderBeforePost);
        ended.current = true;
        if (ownerGeneration) discardTaxiRoute(ownerGeneration, revision.current);
        if (ownerGeneration !== undefined && getSessionGeneration() !== ownerGeneration) return;
        track("instant_order_create", { category });
        onOrdered(o);
      }
    } catch (e) {
      if (ownerGeneration !== undefined && getSessionGeneration() !== ownerGeneration) return;
      if (e instanceof TaxiAttemptUnknown && onUnknown) {
        onUnknown();
        return;
      }
      submitting.current = false;
      if (!scheduledSent && preorderKey !== null && refreshPendingPreorder()) {
        setBusy(false);
        return;
      }
      const uncertain = !(e instanceof ApiError) || e.status === 0 || e.status === 408 || e.status >= 500;
      if (scheduledSent) {
        if (uncertain) {
          setScheduledUnknown(true);
          setBusy(false);
          return;
        }
        clearPendingBreakdownPreorder(preorderKey);
        setScheduledUnknown(false);
      }
      if (e instanceof ApiError && e.status === 409 && e.code === "price_changed") {
        setChangedQuote(quoteInput);
        setQuote(null);
        setQuoteRetry(n => n + 1);
        setBusy(false);
        return;
      }
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось создать заказ. Попробуй снова.", "Заказ булманы. Ҡабат ҡара.")
      );
      setBusy(false);
    }
  }

  /* Как в Android: форма заказа живёт в шторке над картой (TaxiSheetScaffold, halfBodyFraction 0.32).
     Пока нет назначения — шторка развёрнута, после выбора — наполовину, карта важнее длинной формы. */
  return (
    <div className="taxi-passenger-order">
      <TaxiSheet
        stop={sheetStop}
        onStopChange={(next) => { sheetTouched.current = true; setSheetStop(next); }}
        halfBodyFraction={0.32}
        map={
          <YandexMap
            from={from}
            to={to}
            route={!!(from && to)}
            markers={
              !to
                ? (nearby ?? []).map((d, i) => ({ id: `d${i}`, lat: d.lat, lng: d.lng, kind: "me" as const }))
                : undefined
            }
            height="100%"
          />
        }
        overlay={
          <TaxiSheetOverlayButton position="left" label={appText("Назад", "Артҡа")} onClick={() => navigate(-1)}>
            <span style={{ display: "inline-flex", transform: "rotate(180deg)" }}><IconChevron size={22} /></span>
          </TaxiSheetOverlayButton>
        }
        header={
      <div className="taxi-route">
        <PlacePicker
          origin
          value={from}
          locationNote={geoNote}
          onEdit={markPickupInteraction}
          onPick={(p) => { markPickupInteraction(); setGeoNote(""); setManual(!!p); setFrom(p); }}
          onUseMyLocation={
            from || afterBreakdown
              ? undefined
              : () => {
                  markPickupInteraction();
                  const request = pickupEdit.current;
                  const reportFailure = () => {
                    if (request !== pickupEdit.current) return;
                    setGeoNote(
                      appText(
                        "Не видим твоё место. Введи адрес подачи в поле «Откуда».",
                        "Урыныңды билдәләй алманыҡ. «Ҡайҙан» яланына адрес яҙ."
                      )
                    );
                  };
                  const geolocation = navigator.geolocation;
                  if (!geolocation) {
                    reportFailure();
                    return;
                  }
                  geolocation.getCurrentPosition(
                    (p) => {
                      if (request !== pickupEdit.current) return;
                      setGeoNote("");
                      setManual(false);
                      setFrom({
                        lat: p.coords.latitude,
                        lng: p.coords.longitude,
                        text: appText("Моё место", "Урыным"),
                      }, false);
                    },
                    reportFailure,
                    { timeout: 8000, maximumAge: 60000 }
                  );
                }
          }
        />
        <PlacePicker value={to} onPick={setTo} />
      </div>
        }
        body={
          <>
      {afterBreakdown && from && !currentPickupCheck && (
        <p className="notice" role="status">
          {appText("Проверяем доступность такси…", "Такси бармы икәнен тикшерәбеҙ…")}
        </p>
      )}
      {afterBreakdown && currentPickupCheck && !currentPickupCheck.enabled && (
        <BreakdownOrderHelp
          message={currentPickupCheck.enabled === false
            ? (ru ? currentPickupCheck.message?.ru : currentPickupCheck.message?.ba) ||
                appText("Такси сейчас недоступно.", "Такси әлегә эшләмәй.")
            : appText("Не получилось загрузить такси. Проверь сеть и повтори.", "Таксиҙы йөкләп булманы. Селтәрҙе тикшереп ҡабатла.")}
          onRetry={() => retryPickupCheck(attempt => attempt + 1)}
          notCreated={!busy && !scheduledUnknown && !instantAttemptSeen}
        />
      )}
      {afterBreakdown && when === "now" && nearby?.length === 0 && (
        <BreakdownOrderHelp
          message={appText("Свободных машин рядом не видно.", "Яҡында буш машиналар күренмәй.")}
          notCreated={!busy && !scheduledUnknown && !instantAttemptSeen}
        />
      )}
      {scheduledUnknown && <BreakdownPreorderUnknown />}
      {draft && saving && (
        <p role="status">{appText("Черновик восстановлен. Проверь маршрут.", "Ҡаралама тергеҙелде. Маршрутты тикшер.")}</p>
      )}
      {when === "later" && schedAt && !scheduledAt && (
        <p role="alert">{appText("Выбери новое время подачи.", "Машина килеүҙең яңы ваҡытын һайла.")}</p>
      )}

      {/* ❄️ Погода на маршруте — до заказа, а не когда машина уже едет */}
      <WeatherWarningCard weather={weather} />

      {/* Классы с ценами */}
      {to && (
        <div className="taxi-classes">
          {(["standard", "comfort"] as TaxiCategory[]).map((cat) => {
            const closed = classClosed(cat);
            const price = priceFor(cat);
            const pickupMinutes = showPickupPreview
              ? classPickupMinutes(estimate?.options?.find(o => o.category === cat))
              : null;
            const active = category === cat;
            return (
              <button
                key={cat}
                type="button"
                className={"taxi-class" + (active ? " is-active" : "")}
                disabled={closed}
                onClick={() => { if (!closed) setCategory(cat); }}
              >
                {/* TaxiServiceClassTile: та же картинка тарифа, что в Android (res/drawable), чип «N мин» на ней. */}
                <span className="taxi-class__car">
                  <img src={cat === "standard" ? "/tariffs/economy.webp" : "/tariffs/comfort.webp"} alt="" />
                  {pickupMinutes != null && (
                    <span className="taxi-class__eta">{appText(`${pickupMinutes} мин`, `${pickupMinutes} мин`)}</span>
                  )}
                </span>
                <span className="taxi-class__name">
                  {cat === "standard" ? appText("Эконом", "Эконом") : appText("Комфорт", "Комфорт")}
                </span>
                <span className="taxi-class__row">
                  <span className="taxi-class__price">
                    {closed ? appText("Недоступно", "Әлегә юҡ") : estimating && price == null
                      ? "…"
                      : price != null
                        ? kopExactLabel(price * 100)
                        : "—"}
                  </span>
                  {/* Чем классы отличаются — иначе выбор между ними вслепую */}
                  <span className="taxi-class__hint">
                    {!active && !closed && (estimate?.promo_discount_kop ?? 0) > 0
                      ? appText("до скидки", "ташламаға тиклем")
                      : cat === "standard"
                      ? appText("обычная машина", "ғәҙәти машина")
                      : appText("новее и просторнее", "яңыраҡ һәм киңерәк")}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      )}

      {/* Сурж */}
      {to && estimate?.surge_note && (
        <div className="taxi-surge">
          <IconBolt size={14} /> {ru ? estimate.surge_note.ru : estimate.surge_note.ba}
        </div>
      )}

      {/* Дорога водителя к пассажиру — отдельные деньги в цене (2026-08-23).
          Без этой строки человек видит только выросшее число и не понимает, за что платит. */}
      {to && estimate && ((estimate.pickup_fee ?? 0) > 0 || (estimate.options_fee ?? 0) > 0
        || (estimate.weather_fee ?? 0) > 0) && (
        <div className={`taxi-pickup${estimate.pickup_enroute ? " taxi-pickup--win" : ""}`}>
          {appText(
            [
              `Поездка ${estimate.ride_price ?? estimate.price} ₽`,
              (estimate.pickup_fee ?? 0) > 0 ? `дорога водителя ${estimate.pickup_fee} ₽` : "",
              (estimate.options_fee ?? 0) > 0 ? `опции ${estimate.options_fee} ₽` : "",
              (estimate.weather_fee ?? 0) > 0 ? `зимняя дорога ${estimate.weather_fee} ₽` : "",
            ].filter(Boolean).join(" + "),
            [
              `Сәфәр ${estimate.ride_price ?? estimate.price} һум`,
              (estimate.pickup_fee ?? 0) > 0 ? `водитель юлы ${estimate.pickup_fee} һум` : "",
              (estimate.options_fee ?? 0) > 0 ? `өҫтәмәләр ${estimate.options_fee} һум` : "",
              (estimate.weather_fee ?? 0) > 0 ? `ҡышҡы юл ${estimate.weather_fee} һум` : "",
            ].filter(Boolean).join(" + ")
          )}
          {estimate.pickup_note && (
            <div>
              <b>{ru ? estimate.pickup_note.ru : estimate.pickup_note.ba}</b>
            </div>
          )}
        </div>
      )}

      {/* Из чего сложилась цена. Человек не спорит с суммой, которую понимает:
          одно число без объяснения читается как «сколько захотели». */}
      {to && estimate && <PriceFactors factors={estimate.price_factors} />}

      {/* «Цена кажется несправедливой» — тихая ссылка под счётом. Человек, которому
          не с чем спорить, просто уходит: мы не узнаём ни что дорого, ни какая строка
          непонятна. Тариф надо менять по фактам, а факты приходят только отсюда. */}
      {to && estimate && (
        <PriceComplaint
          price={estimate.price}
          breakdown={{
            ride_price: estimate.ride_price ?? estimate.price,
            pickup_fee: estimate.pickup_fee ?? 0,
            options_fee: estimate.options_fee ?? 0,
            weather_fee: estimate.weather_fee ?? 0,
            price: estimate.price,
          }}
        />
      )}

      {/* Рядом никого: точной суммы не существует. Говорим потолок и про бесплатную отмену —
          обещать цифру, которой у нас нет, значит соврать в первом же заказе. */}
      {to && estimate?.pickup_pending && estimate.pickup_note && (
        <div className="taxi-pickup">
          {ru ? estimate.pickup_note.ru : estimate.pickup_note.ba}
        </div>
      )}

      {/* Как и прогноз минут, подсказка не подтверждает наличие кресла и фильтр водителя. */}
      {to && showPickupPreview && estimate?.pickup_wait_hint && (
        <div className="taxi-pickup taxi-pickup--win">
          🚗 {ru ? estimate.pickup_wait_hint.ru : estimate.pickup_wait_hint.ba}
        </div>
      )}

      {/* Промокод сработал. Вводить ничего не надо — сервер применил сам.
          Отдельно говорим, кто платит скидку: иначе водитель думает, что
          недоплатили ему, и спорит с пассажиром на ровном месте. */}
      {to && estimate && (estimate.promo_discount_kop ?? 0) > 0 && (
        <div className="promo-hit">
          <div className="promo-hit__head">
            <span className="promo-hit__title">{appText("Промокод сработал", "Промокод эшләне")}</span>
            <span className="promo-hit__sum">
              −{kopExactLabel(estimate.promo_discount_kop ?? 0)}
            </span>
          </div>
          {estimate.promo_code && (
            <div className="promo-hit__code">
              {appText(`Код ${estimate.promo_code} · один раз`, `Код ${estimate.promo_code} · бер тапҡыр`)}
            </div>
          )}
          <p className="promo-hit__note">
            {estimate.promo_note
              ? ru
                ? estimate.promo_note.ru
                : estimate.promo_note.ba
              : appText(
                  "Скидку оплачивает Юлдаш из своей комиссии — водитель получит своё полностью.",
                  "Ташламаны Юлдаш үҙ комиссияһынан түләй — йөрөтөүсе үҙенекен тулыһынса ала."
                )}
          </p>
        </div>
      )}

      {/* Из чего сложилась цена. Показываем ДО вызова машины: «Юлдаш накрутил» — самое
          частое подозрение к такси, и отвечать на него надо заранее, а не после поездки. */}
      {to && estimate && (
        <details className="price-why">
          <summary>{appText("Цена рассчитана программой", "Хаҡты программа иҫәпләй")}</summary>
          <div className="info-list">
            {estimate.base_price > 0 && (
              <div className="info-row">
                <span className="info-row__k">{appText("База", "Нигеҙ")}</span>
                <span className="info-row__v">{priceLabel(estimate.base_price, ru)}</span>
              </div>
            )}
            <div className="info-row">
              <span className="info-row__k">{appText("Расстояние", "Ара")}</span>
              <span className="info-row__v">
                {estimate.distance_km.toFixed(1)} {appText("км", "км")}
              </span>
            </div>
            <div className="info-row">
              <span className="info-row__k">{appText("В пути", "Юлда")}</span>
              <span className="info-row__v">
                {Math.round(estimate.eta_min)} {appText("мин", "мин")}
              </span>
            </div>
            <div className="info-row">
              <span className="info-row__k">{appText("Наценка", "Өҫтәмә")}</span>
              <span className="info-row__v">
                {estimate.dynamic_k && estimate.dynamic_k > 1.01
                  ? `×${estimate.dynamic_k.toFixed(2)}`
                  : appText("Наценки сейчас нет", "Хәҙер өҫтәмә юҡ")}
              </span>
            </div>
            {estimate.night_note && (
              <div className="info-row">
                <span className="info-row__k">{appText("Ночь", "Төн")}</span>
                <span className="info-row__v">
                  {ru ? estimate.night_note.ru : estimate.night_note.ba}
                </span>
              </div>
            )}
            {estimate.pricing_cap_k && (
              <div className="info-row">
                <span className="info-row__k">{appText("Потолок наценки", "Өҫтәмә түшәме")}</span>
                <span className="info-row__v">×{estimate.pricing_cap_k.toFixed(1)}</span>
              </div>
            )}
          </div>
          <p className="act-card__text" style={{ margin: "10px 0 0" }}>
            {appText(
              "Цену считаем мы — по расстоянию, времени и спросу. Вручную её никто не накручивает.",
              "Хаҡты беҙ иҫәпләйбеҙ — ара, ваҡыт һәм һорау буйынса. Уны ҡулдан бер кем дә арттырмай."
            )}
          </p>
        </details>
      )}

          </>
        }
        extra={
          <>
      {/* Сейчас / На время */}
      {to && (
        <>
          <div className="taxi-when">
            <button
              type="button"
              className={"taxi-when__tab" + (when === "now" ? " is-active" : "")}
              onClick={() => setWhen("now")}
            >
              {appText("Сейчас", "Хәҙер")}
            </button>
            <button
              type="button"
              className={"taxi-when__tab" + (when === "later" ? " is-active" : "")}
              onClick={() => setWhen("later")}
            >
              <IconClock size={16} /> {appText("На время", "Ваҡытҡа")}
            </button>
          </div>
          {when === "later" && (
            <label className="field" style={{ marginTop: 10 }}>
              <span className="field__label">{appText("Время подачи", "Килеү ваҡыты")}</span>
              <input
                className="field__input"
                type="datetime-local"
                min={minDateTimeNow()}
                max={maxDateTimeInDays(SCHEDULE_MAX_DAYS)}
                value={schedAt}
                onChange={(e) => setSchedAt(e.target.value)}
              />
            </label>
          )}
        </>
      )}

      {/* Только женщина за рулём. В попутках такой выбор был с начала, а в такси —
          нет, хотя ночью в чужую машину садятся именно здесь. Фильтр жёсткий,
          поэтому честно предупреждаем: ждать можно дольше или не дождаться. */}
      {/* Что нужно в салоне и куда заехать по пути. Обе вещи входят в цену —
          поэтому стоят до кнопки заказа, а не после. */}
      {to && (
        <TaxiOptions
          selected={options}
          prices={Object.fromEntries(
            (estimate?.option_catalog ?? []).map((o) => [o.code, o.price])
          )}
          onToggle={(code) =>
            setOptions((prev) =>
              prev.includes(code) ? prev.filter((x) => x !== code) : [...prev, code]
            )
          }
        />
      )}
      {/* Чем рассчитаемся — до заказа, а не на высадке. Водитель увидит выбор сразу. */}
      {to && <PayMethodPicker value={payMethod} onChange={setPayMethod} />}

      {to && <TaxiStops stops={stops} onChange={setStops} />}
      <label className="taxi-women taxi-draft">
        <input className="checkbox" type="checkbox" checked={saving} disabled={busy} onChange={e => {
          if (!e.target.checked && ownerGeneration) {
            discardTaxiRoute(ownerGeneration, revision.current);
            revision.current = null;
            previous.current = "";
          } else if (afterBreakdown && ownerGeneration) {
            revision.current = loadTaxiRoute(ownerGeneration)?.revision ?? null;
          }
          setSaveFailed(false);
          setSaving(e.target.checked);
        }} />
        <span className="taxi-women__main">
          <span className="taxi-women__title">{appText("Сохранять черновик на этом устройстве", "Ҡараламаны ошо ҡоролмала һаҡларға")}</span>
          <span className="taxi-women__sub">{appText("Маршрут и настройки на 24 часа. Сними галочку, чтобы удалить.", "Маршрут һәм көйләүҙәр 24 сәғәткә. Юйыу өсөн билдәне ал.")}</span>
        </span>
      </label>
      {saveFailed && <p role="alert">{appText("Не получилось сохранить черновик.", "Ҡараламаны һаҡлап булманы.")}</p>}

      {/* «Обратно тоже»: сервер сам решает, бывает ли такое на этом маршруте —
          в городе порожняка нет, и скидке взяться неоткуда. */}
      {to && (
        <TaxiRoundTrip
          available={estimate ? estimate.round_trip_available === true : undefined}
          discountPercent={estimate?.round_trip_discount_percent}
          maxWaitHours={estimate?.round_trip_max_wait_hours}
          checked={roundTrip}
          waitMin={returnWaitMin}
          onChecked={setRoundTrip}
          onWaitMin={setReturnWaitMin}
        />
      )}

      {to && (
        <label className="taxi-women">
          <input
            type="checkbox"
            checked={womenOnly}
            onChange={(e) => setWomenOnly(e.target.checked)}
          />
          <span className="taxi-women__main">
            <span className="taxi-women__title">
              <YuWomenOnly size={16} className="amenity-ic" />{" "}
              {appText("Только женщина за рулём", "Тик ҡатын-ҡыҙ йөрөтөүсе")}
            </span>
            <span className="taxi-women__sub">
              {appText(
                "Заказ увидят только женщины-водители. Их меньше — машину можно ждать дольше или не дождаться.",
                "Заказды тик ҡатын-ҡыҙ йөрөтөүселәр күрә. Улар аҙыраҡ — машинаны оҙағыраҡ көтөргә йәки көтөп алмаҫҡа мөмкин."
              )}
            </span>
          </span>
        </label>
      )}

      {/* Как меня найти. В селе «Ленина 12» — пять домов без табличек, а чат
          откроется только после принятия заказа: сказать водителю больше негде. */}
      {to && (
        <div className="taxi-details">
          <button
            type="button"
            className="taxi-details__head"
            onClick={() => setDetailsOpen((v) => !v)}
            aria-expanded={detailsOpen}
          >
            <span>
              <span className="taxi-details__title">
                {appText("Как меня найти", "Мине нисек табырға")}
              </span>
              <span className="taxi-details__sub">
                {appText(
                  "Подъезд, ориентир, заказ для другого",
                  "Подъезд, ориентир, башҡа кеше өсөн заказ"
                )}
              </span>
            </span>
            <span className={"taxi-details__chev" + (detailsOpen ? " is-open" : "")}>
              <IconChevron size={20} />
            </span>
          </button>

          {detailsOpen && (
            <div className="taxi-details__body">
              <label className="field">
                <span className="field__label">{appText("Подъезд, квартира, этаж", "Подъезд, фатир, ҡат")}</span>
                <input
                  className="field__input"
                  value={entrance}
                  maxLength={60}
                  onChange={(e) => setEntrance(e.target.value)}
                  placeholder={appText("2 подъезд, 14 кв.", "2-се подъезд, 14-се фатир")}
                />
              </label>

              <label className="field">
                <span className="field__label">{appText("Комментарий водителю", "Йөрөтөүсегә иҫкәрмә")}</span>
                <input
                  className="field__input"
                  value={comment}
                  maxLength={300}
                  onChange={(e) => setComment(e.target.value)}
                  placeholder={appText("«За магазином, синие ворота»", "«Магазин артында, зәңгәр ҡапҡа»")}
                />
              </label>

              <label className="admin-check">
                <input
                  type="checkbox"
                  checked={forOther}
                  onChange={(e) => setForOther(e.target.checked)}
                />
                <span>{appText("Заказ для другого человека", "Башҡа кеше өсөн заказ")}</span>
              </label>
              <div className="taxi-details__note">
                {appText("Без номера пассажира водитель свяжется с тобой.", "Пассажирҙың номеры булмаһа, йөрөтөүсе һиңә шылтыратыр.")}
              </div>

              {forOther && (
                <>
                  <label className="field">
                    <span className="field__label">{appText("Кого везём (имя)", "Кемде алып барабыҙ (исем)")}</span>
                    <input
                      className="field__input"
                      value={forName}
                      maxLength={120}
                      onChange={(e) => setForName(e.target.value)}
                    />
                  </label>
                  <label className="field">
                    <span className="field__label">{appText("Телефон пассажира (необязательно)", "Пассажирҙың телефоны (мотлаҡ түгел)")}</span>
                    <input
                      className="field__input"
                      type="tel"
                      value={forPhone}
                      maxLength={32}
                      onChange={(e) => setForPhone(e.target.value)}
                      placeholder="+7 917 000-00-00"
                    />
                  </label>
                  <div className="taxi-details__note">
                    {appText(
                      "Телефон увидит только водитель и только после того, как примет заказ.",
                      "Телефонды тик йөрөтөүсе, тик заказды алғандан һуң күрә."
                    )}
                  </div>
                </>
              )}
            </div>
          )}
        </div>
      )}

      {estimate && (
        <div className="taxi-estimate-hint">
          {appText(
            `≈ ${Math.round(estimate.eta_min)} мин в пути · ${estimate.distance_km} км`,
            `≈ ${Math.round(estimate.eta_min)} мин юлда · ${estimate.distance_km} км`
          )}
        </div>
      )}
          </>
        }
        footer={
          to ? (
            <>
              {changedQuote && changedQuote === quoteInput && <div className="auth__error" role="alert">
                {appText("Цена изменилась. Проверь новую сумму и нажми «Заказать» ещё раз.",
                  "Хаҡ үҙгәрҙе. Яңы сумманы тикшер ҙә «Заказ итеү»гә тағы баҫ.")}
              </div>}
              {error && <div className="auth__error" role="alert">{error}</div>}
              {currentQuote?.result === null && (
                <button type="button" className="btn-soft" onClick={() => {
                  setQuote(null);
                  setQuoteRetry((attempt) => attempt + 1);
                }}>
                  {appText("Повторить расчёт", "Ҡабат иҫәпләү")}
                </button>
              )}
              <div className="taxi-order-footer">
                {/* Чип способа оплаты 54dp (InstantControlShape) + «Заказать» CanonGreen2/CanonOnFilled, как в Android. */}
                <PayMethodPicker value={payMethod} onChange={setPayMethod} orderFooter />
                <button
                  type="button"
                  className="btn-primary submit-btn taxi-order-footer__cta"
                  onClick={order}
                  disabled={!canOrder}
                >
                  {busy
                    ? appText("Отправляем…", "Ебәрәбеҙ…")
                    : estimating
                      ? appText("Считаем цену…", "Хаҡты иҫәпләйбеҙ…")
                      : payable != null
                        ? appText(`Заказать · до ${kopExactLabel(payable * 100)}`, `${kopExactLabel(payable * 100)} тиклем — заказ итеү`)
                        : when === "later" && !scheduledAt
                          ? appText("Выбери время подачи", "Килеү ваҡытын һайла")
                          : appText("Заказать", "Заказ итеү")}
                </button>
              </div>
            </>
          ) : (
            <button type="button" className="btn-soft" onClick={() => navigate("/scheduled")}>
              <IconClock size={18} /> {appText("Мои предзаказы", "Алдан заказдарым")}
            </button>
          )
        }
      />
    </div>
  );
}

// ----------------------------- Выбор точки Б -----------------------------
function PlacePicker({
  value,
  onPick,
  onEdit,
  onUseMyLocation,
  locationNote,
  origin = false,
}: {
  value: Point | null;
  onPick: (p: Point | null) => void;
  onEdit?: () => void;
  onUseMyLocation?: () => void;
  locationNote?: string;
  origin?: boolean;
}) {
  const { appText } = useLang();
  const [query, setQuery] = useState({ text: "" });
  const [searchResult, setSearchResult] = useState<{
    query: typeof query;
    hits: { title: string; lat: number; lng: number }[];
  } | null>(null);
  const hits = searchResult?.query === query ? searchResult.hits : [];
  const [saved, setSaved] = useState<
    { id?: number; label: string; kind: string; lat: number; lng: number; address: string }[]
  >([]);
  const [focus, setFocus] = useState(false);

  // Быстрые адреса (Дом/Работа/недавние) — мягко, 404 = просто без чипов.
  useEffect(() => {
    // Человек мог уйти с экрана, пока адреса летели: тогда ответ уже никому не нужен.
    let alive = true;
    Promise.all([
      fetchSavedPlaces().catch(() => []),
      fetchRecentPlaces().catch(() => []),
    ]).then(([sv, rc]) => {
      if (!alive) return;
      const list: typeof saved = [];
      sv.forEach((s) => {
        if (s.lat != null && s.lng != null)
          list.push({
            id: s.id,
            label: s.label || s.address,
            kind: s.kind as string,
            lat: s.lat,
            lng: s.lng,
            address: s.address,
          });
      });
      rc.slice(0, 3).forEach((r) => {
        if (r.lat != null && r.lng != null)
          list.push({ label: r.address, kind: "recent", lat: r.lat, lng: r.lng, address: r.address });
      });
      setSaved(list);
    });
    return () => {
      alive = false;
    };
  }, []);

  // Подсказки принадлежат конкретному вводу, даже если человек позже набрал тот же текст.
  useEffect(() => {
    const text = query.text.trim();
    if (text.length < 3) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      geocode(text, controller.signal)
        .then(({ items }) => {
          if (controller.signal.aborted) return;
          setSearchResult({
            query,
            hits: items.map(({ title, lat, lon }) => ({ title, lat, lng: lon })),
          });
        })
        .catch(() => {});
    }, 350);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query]);

  /**
   * Человек выбрал точку.
   *
   * Кроме самого выбора делаем две тихие вещи, без которых быстрый список мёртв:
   * запоминаем адрес в «недавние» и отмечаем, что сохранённым местом воспользовались.
   * По этим отметкам список сортируется — иначе он навсегда застывает в том виде,
   * в каком его однажды завели. Обе ручки необязательные: не ушло — молчим.
   */
  function pick(p: Point, savedId?: number) {
    onPick(p);
    setQuery({ text: "" });
    setFocus(false);
    if (savedId) markSavedPlaceUsed(savedId).catch(() => {});
    if (p.text) addRecentPlace({ address: p.text, lat: p.lat, lng: p.lng }).catch(() => {});
  }

  const kindIcon = (kind: string) =>
    kind === "home" ? <IconHome size={18} /> : kind === "work" ? <IconWork size={18} /> : <IconPin size={18} />;

  return (
    <div
      className={"taxi-route__row taxi-route__row--pick" + (locationNote ? " taxi-route__row--location-note" : "")}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setFocus(false);
      }}
    >
      <span className={"taxi-route__dot taxi-route__dot--" + (origin ? "a" : "b")} aria-hidden />
      <div className="taxi-route__text" style={{ width: "100%" }}>
        <span className="taxi-route__label">{origin ? appText("Откуда", "Ҡайҙан") : appText("Куда", "Ҡайҙа")}</span>
        {value ? (
          <button type="button" className="taxi-route__chosen" onClick={() => onPick(null)}>
            <span className="taxi-route__value">{value.text || appText("Точка на карте", "Картала нөктә")}</span>
            <span className="taxi-route__change">{appText("Изменить", "Үҙгәртеү")}</span>
          </button>
        ) : (
          <input
            className="taxi-route__input"
            value={query.text}
            onChange={(e) => {
              onEdit?.();
              setQuery({ text: e.target.value });
            }}
            onFocus={() => setFocus(true)}
            placeholder={appText("Адрес или место", "Адрес йәки урын")}
            aria-label={origin ? appText("Откуда едем", "Ҡайҙан барабыҙ") : appText("Куда едем", "Ҡайҙа барабыҙ")}
            autoComplete="off"
          />
        )}
      </div>

      {locationNote && <div className="notice" role="status" tabIndex={-1}>{locationNote}</div>}
      {!value && focus && (hits.length > 0 || saved.length > 0 || onUseMyLocation) && (
        <div className="taxi-suggest" onMouseDown={(e) => e.preventDefault()}>
          {hits.map((h, i) => (
            <button
              key={`h${i}`}
              type="button"
              className="taxi-suggest__row"
              onClick={() => pick({ lat: h.lat, lng: h.lng, text: h.title })}
            >
              <IconPin size={18} />
              <span>{h.title}</span>
            </button>
          ))}
          {hits.length === 0 &&
            saved.map((s, i) => (
              <button
                key={`s${i}`}
                type="button"
                className="taxi-suggest__row"
                onClick={() => pick({ lat: s.lat, lng: s.lng, text: s.label }, s.id)}
              >
                {kindIcon(s.kind)}
                <span>{s.label}</span>
              </button>
            ))}
          {onUseMyLocation && (
            <button type="button" className="taxi-suggest__row" onClick={onUseMyLocation}>
              <IconPin size={18} /> <span>{appText("Определить моё место", "Урынымды билдәләү")}</span>
            </button>
          )}
        </div>
      )}
    </div>
  );
}

// ================================================================
//  Отслеживание заказа: поиск → водитель едет → в пути → завершено.
// ================================================================
export function TrackingView({
  order,
  onSafety,
  onClosed,
  onCancelled,
  onNewOrder,
  onRefresh,
  onOpenChat,
}: {
  order: InstantOrder;
  onSafety: () => void;
  onClosed: (order: InstantOrder) => void;
  onCancelled: () => void;
  onNewOrder: () => void;
  /** Перечитать заказ сразу после действия в поездке (смена адреса, остановки, оплата). */
  onRefresh: (confirmedUntil?: string) => Promise<boolean>;
  onOpenChat: () => void;
}) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const [generation] = useState(getSessionGeneration);
  const boarding = useTaxiBoardingDispute(order, generation, onClosed);
  const earlyExit = useTaxiEarlyExit(order, generation, boarding.canChange, onClosed);
  // «В твоём классе никого нет» — что предложить взамен. null = предлагать нечего.
  const [alts, setAlts] = useState<FallbackOption[] | null>(null);
  const [altBusy, setAltBusy] = useState(false);

  const s = order.status;
  const hasRecordedWait = !boarding.blocked && (s === "arriving" || s === "onboard") && order.waiting_fee_kop > 0;
  const discountedRideOnly = order.promo_discount_kop > 0
    && Number.isSafeInteger(order.passenger_price_kop);
  const searching = s === "searching" || s === "offered" || s === "created";
  const deadline = searching ? serverMs(order.scheduled_pickup_deadline) : NaN;
  const [deadlineNow, setDeadlineNow] = useState(Date.now);
  const checkingDeadline = deadline <= deadlineNow;
  useEffect(() => {
    if (!Number.isFinite(deadline)) return;
    const update = () => setDeadlineNow(Date.now());
    update();
    const timer = window.setTimeout(update, Math.max(0, deadline - Date.now()));
    window.addEventListener("focus", update);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focus", update);
    };
  }, [deadline]);
  const approved = order.role === "passenger" && order.price_consent_approved_kop != null
    && Number.isSafeInteger(order.price_consent_approved_kop) && order.price_consent_approved_kop > 0
    ? kopExactLabel(order.price_consent_approved_kop) : null;
  const canSuggest = searching && !checkingDeadline && !order.price_consent && !approved;
  const enRoute = s === "accepted" || s === "arriving";
  const unlocked = isUnlocked(s);

  const fromPt = taxiMapPoint(order.from_lat, order.from_lng);
  const toPt = taxiMapPoint(order.to_lat, order.to_lng);

  // Пока ищем — спрашиваем сервер, есть ли что предложить в соседнем класcе.
  // Сервер сам решает, когда пора (after_sec); молчаливой подмены класса нет.
  useEffect(() => {
    if (!canSuggest) {
      setAlts(null);
      return;
    }
    const ac = new AbortController();
    let alive = true;
    let timer = 0;
    const ask = () => {
      fetchAlternatives(order.id, ac.signal)
        .then((r) => {
          if (!alive) return;
          setAlts(r.options.length ? r.options : null);
          if (!r.options.length) timer = window.setTimeout(ask, 15000);
        })
        .catch(() => {
          if (alive) setAlts(null); // 404 до деплоя / нет сети → блок скрыт
        });
    };
    ask();
    return () => {
      alive = false;
      window.clearTimeout(timer);
      ac.abort();
    };
  }, [canSuggest, order.id]);

  async function pickAlternative(category: string) {
    if (altBusy || !canSuggest || deadline <= Date.now()) return;
    setAltBusy(true);
    try {
      await addAlternative(order.id, category);
      track("instant_alternative_add");
      setAlts(null); // согласились — дальше ищем шире, цена уже пересчитана
    } catch {
      /* заказ уже не в поиске — экран обновится поллингом */
    } finally {
      setAltBusy(false);
    }
  }

  /**
   * Отмена всегда через вопрос «почему»: ответ не обязателен, но без него
   * мы не знаем, машины подъезжают долго или адрес был не тот.
   * Платная отмена объясняется прямо тут — счёт постфактум люди не прощают.
   */
  const cancellation = usePassengerCancellation({
    order, generation, enabled: order.role === "passenger" && !boarding.blocked && (searching || enRoute),
    appText, onClosed, onCancelled, onRefresh,
  });
  const cancelSheet = !checkingDeadline && cancellation.sheet && <CancelSheet {...cancellation.sheet} />;

  // --- Поиск машины ---
  if (searching) {
    const deadlineLabel = Number.isFinite(deadline) && !checkingDeadline
      ? new Date(deadline).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })
      : "";
    return (
      <>
        {/* TaxiSearchingScreen: карта во весь экран, поверх — шторка. Шапка: «Ищем машину» + чип-секундомер;
            тело: статус, полоска прогресса, примерная цена; подвал: отмена поиска. */}
        <TaxiSheet
          halfBodyFraction={0.32}
          map={<YandexMap from={fromPt} to={null} height="100%" />}
          overlay={
            <TaxiSheetOverlayButton position="left" label={appText("Назад", "Артҡа")} onClick={() => navigate(-1)}>
              <span style={{ display: "inline-flex", transform: "rotate(180deg)" }}><IconChevron size={22} /></span>
            </TaxiSheetOverlayButton>
          }
          header={
            <div className="taxi-search__head">
              <h2 className="taxi-search__title">{checkingDeadline
                ? appText("Проверяем заказ…", "Заказды тикшерәбеҙ…") : appText("Ищем машину", "Машина эҙләйбеҙ")}</h2>
              {!checkingDeadline && <SearchElapsedChip startedAt={order.created_at} />}
            </div>
          }
          body={
            <div className="taxi-search">
              {deadlineLabel && <p className="taxi-search__note">{order.price_consent
                ? appText(`Новую цену можно принять до ${deadlineLabel}`, `Яңы хаҡты ${deadlineLabel} ваҡытына тиклем ҡабул итеп була`)
                : appText(`Поиск машины до ${deadlineLabel}`, `Машина эҙләү ${deadlineLabel} ваҡытына тиклем`)}</p>}
              {order.price_consent ? (
                <TaxiPriceConsent key={order.price_consent.id} order={order} generation={generation}
                  checkingDeadline={checkingDeadline} onTimedOut={onClosed}
                  disabled={cancellation.busy || !!cancellation.sheet} refresh={onRefresh} />
              ) : checkingDeadline ? null : approved ? (
                <p className="taxi-search__note" role="status">
                  {appText(`Подтверждено до ${approved}, ждём водителя`, `${approved} тиклем раҫланды, йөрөтөүсене көтәбеҙ`)}
                </p>
              ) : <>
              <p>{appText("Подбираем водителя", "Йөрөтөүсе эҙләйбеҙ")}</p>
              <div className="taxi-search__bar" aria-hidden><span /></div>
              {/* Заказ вернулся в поиск после того, как назначенный водитель отменил. Без этой
                  строки человек видит просто «ищем машину» там, где минуту назад к нему ехала
                  машина, — и решает, что приложение сбросило заказ. Главное сказать: делать
                  ничего не надо, адрес и цена прежние. */}
              {(order.reassigns ?? 0) > 0 && (
                <div className="taxi-search__note">
                  {appText(
                    "Первый водитель отменил — ищем другую машину. Адрес и цена те же.",
                    "Беренсе йөрөтөүсе баш тартты — башҡа машина эҙләйбеҙ. Адрес та, хаҡ та шул уҡ."
                  )}
                </div>
              )}
              <div className="taxi-fare-line">
                <span>{appText("Цена поездки", "Сәфәр хаҡы")}</span>
                <b>{Number.isSafeInteger(order.passenger_price_kop)
                  ? kopExactLabel(order.passenger_price_kop) : priceLabel(order.price_estimate, ru)}</b>
              </div>
              </>}
            </div>
          }
          extra={<>
            {order.for_other && <TaxiGuestAccessCard orderId={order.id} />}
            {/* Никого в выбранном классе — предлагаем соседний. Решает пассажир, цену видит заранее. */}
            {canSuggest && alts && alts.length > 0 ? (
          <div className="act-card act-card--warn">
            <div className="act-card__title">
              <IconCar size={18} /> {appText("В твоём классе пока никого", "Һайлаған класта әлегә бер кем юҡ")}
            </div>
            <p className="act-card__text">
              {order.promo_discount_kop > 0
                ? appText("Указана цена до скидки. При смене класса скидку пересчитаем.",
                    "Хаҡ ташламаға тиклем күрһәтелгән. Класты алмаштырғанда ташламаны яңынан иҫәпләйбеҙ.")
                : appText("Можем поискать машину и в другом классе.", "Башҡа класта ла машина эҙләй алабыҙ.")}
            </p>
            {alts.map((o) => (
              <button
                key={o.category}
                type="button"
                className="btn-soft"
                style={{ width: "100%", marginBottom: 8 }}
                onClick={() => pickAlternative(o.category)}
                disabled={altBusy}
              >
                {categoryLabel(o.category, appText)} · {priceLabel(o.price, ru)}
                {!(order.promo_discount_kop > 0) && o.price_diff !== 0 && (
                  <span className="money-row__op">
                    {" "}
                    {o.price_diff > 0
                      ? appText(`(+${o.price_diff} ₽)`, `(+${o.price_diff} һ)`)
                      : appText(`(${o.price_diff} ₽)`, `(${o.price_diff} һ)`)}
                  </span>
                )}
              </button>
            ))}
          </div>
            ) : null}
          </>}
          footer={
            /* Во время поиска отмена бесплатна — но «почему» спрашиваем так же:
               «долго ждать» на этой фазе и есть самый ценный ответ. */
            <button
              type="button"
              className="btn-soft"
              style={{ width: "100%" }}
              onClick={checkingDeadline ? () => { void onRefresh(); } : cancellation.open}
              disabled={cancellation.busy}
            >
              {checkingDeadline ? appText("Проверить заказ", "Заказды тикшерергә")
                : appText("Отменить поиск", "Эҙләүҙе туҡтатыу")}
            </button>
          }
        />
        {cancelSheet}
      </>
    );
  }

  // --- Поиск закончился или заказ ещё ждёт в очереди ---
  if (s === "expired") {
    const preorderClosed = preorderTimedOut(order);
    // A later wait deadline can retain a prior system timeout. Neither one proves
    // that the most recent search ended because no drivers were available.
    const ambiguousExpiry = order.cancel_by === "system" && order.cancel_reason === "stuck_timeout";
    const waiting = !preorderClosed && passengerOrderIsActive(order);
    const title = preorderClosed ? appText(...PREORDER_TIMEOUT_TITLE) : waiting
      ? appText("Ищем машину дальше", "Машинаны эҙләүҙе дауам итәбеҙ")
      : ambiguousExpiry
        ? appText("Поиск завершён", "Эҙләү тамамланды")
        : appText("Рядом пока никого", "Яҡында әлегә бер кем юҡ");
    const description = preorderClosed ? appText(...PREORDER_TIMEOUT_BODY) : waiting
      ? appText("Поиск продолжается.", "Эҙләү дауам итә.")
      : ambiguousExpiry
        ? appText(
            "Можно продолжить поиск или попробовать ещё раз.",
            "Эҙләүҙе дауам итергә йәки ҡабат ҡарарға мөмкин."
          )
        : order.women_only
          ? appText(
              "Свободных женщин-водителей рядом не нашли. Мы не подставим вместо них другого водителя — ты просила именно женщину. Можем подождать: как только кто-то освободится, пришлём уведомление.",
              "Яҡында буш ҡатын-ҡыҙ йөрөтөүсе табылманы. Уның урынына башҡа йөрөтөүсене тәҡдим итмәйбеҙ — һин нәҡ ҡатын-ҡыҙ һораның. Көтә алабыҙ: берәйһе бушаныу менән хәбәр итәбеҙ."
            )
          : appText(
              "Свободных машин рядом не нашлось. Попробуй ещё раз через пару минут.",
              "Яҡында буш машина табылманы. Бер-ике минуттан ҡабат ҡара."
            );
    return (
      <>
        <SubHeader title={appText("Такси Юлдаш", "Юлдаш такси")} onBack={() => navigate(-1)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon"><YuMoon size={34} /></div>
          <h2>{title}</h2>
          <p>{description}</p>
          {order.for_other && <TaxiGuestAccessCard orderId={order.id} closed={!waiting} />}
          {/* Ждать — это ТРЕТИЙ ответ, между «попробовать снова» и «уехать попуткой».
              Ночью в райцентре машины освобождаются через десять минут, и человек
              обычно готов их дождаться, если ему не надо для этого сидеть в экране. */}
          {preorderClosed ? (
            <button type="button" className="btn-primary" onClick={onNewOrder}>
              {appText("Новый заказ", "Яңы заказ")}
            </button>
          ) : <WaitForCarCard key={order.id} order={order} waiting={waiting} onWaiting={onRefresh} onClosed={onClosed} onCancelled={onCancelled} onNewOrder={onNewOrder} />}
          {/* Машин нет — но в ту же сторону кто-то и так едет. Попутка дешевле
              и часто быстрее, чем ждать такси, которого в селе может не быть вовсе. */}
          <button type="button" className="btn-soft" onClick={() => navigate("/map")}>
            <IconCar size={18} /> {appText("Поехали попуткой", "Юлдаш менән киттек")}
          </button>
        </div>
      </>
    );
  }

  // --- Отменён: InstantFinalCard (красный круг, честный текст про плату/страйки, «Новый заказ») ---
  if (s === "cancelled") {
    const { passengerNote, details } = taxiCancellation(order, appText);
    const boardingNoTrip = closedWithoutBoarding(order);
    const cancelledTitle = boardingNoTrip ? appText(...BOARDING_NO_TRIP_TITLE) : appText("Заказ отменён", "Заказ кире алынды");
    return (
      <>
        <SubHeader title={cancelledTitle} onBack={() => navigate(-1)} />
        <div className="ifinal ifinal--bad">
          <span className="ifinal__icon appear" style={{ "--i": 0 } as React.CSSProperties} aria-hidden><IconClose size={40} /></span>
          <h2 className="appear" style={{ "--i": 1 } as React.CSSProperties}>
            {order.no_show ? appText("Поездка не состоялась", "Сәфәр булманы") : cancelledTitle}
          </h2>
          <p className="appear" style={{ "--i": 3 } as React.CSSProperties}>{passengerNote}</p>
          {details && <p className="ifinal__soft">{details}</p>}
          {order.for_other && <TaxiGuestAccessCard orderId={order.id} closed />}
          {/* Телефон/чат уже открывались → мягко напоминаем завершать поездку в приложении. */}
          {order.contact_then_cancel && !boardingNoTrip && (
            <p className="ifinal__soft appear" style={{ "--i": 4 } as React.CSSProperties}>
              {appText(
                "Договорились ехать? Заверши поездку в приложении — так работает защита и SOS 💚",
                "Барырға һөйләштегеҙме? Сәфәрҙе ҡушымтала тамамла — шулай яҡлау һәм SOS эшләй 💚"
              )}
            </p>
          )}
          <button type="button" className="btn-primary ifinal__action appear" style={{ "--i": 5 } as React.CSSProperties} onClick={onNewOrder}>
            {appText("Новый заказ", "Яңы заказ")}
          </button>
          <button type="button" className="ifinal__close appear" style={{ "--i": 6 } as React.CSSProperties} onClick={() => navigate(-1)}>
            {appText("Закрыть", "Ябыу")}
          </button>
        </div>
      </>
    );
  }

  // --- Завершено: водитель, оценка, «Итого», чек, «забыл вещь» (TaxiPassengerCompletedScreen) ---
  if (s === "done") {
    const completed = (
      <TaxiPassengerCompleted
        order={order}
        onClose={() => navigate(-1)}
        onNewOrder={onNewOrder}
        onOpenReceipt={() => navigate(`/taxi-receipt/${order.id}`)}
        onOpenChat={onOpenChat}
      />
    );
    if (order.early_finish_reason !== "breakdown") return completed;
    return <>
      <div className="notice" role="status">
        <p>{appText("Поездка завершена досрочно. Машина сломалась.", "Сәфәр иртәрәк тамамланды. Машина ватылды.")}</p>
        <button type="button" className="btn-soft" onClick={onNewOrder}>
          {appText("Новый заказ", "Яңы заказ")}
        </button>
        <button type="button" className="btn-ghost" onClick={() => navigate(`/taxi-receipt/${order.id}`, { state: { generation: getSessionGeneration(), disputeOrderId: order.id } })}>
          {appText("Оспорить итог", "Йомғаҡҡа ҡаршы сығырға")}
        </button>
      </div>
      {completed}
    </>;
  }

  // --- Водитель едет / в пути ---
  const pickup = pickupStatus(order, appText);
  const phaseTitle = pickup?.title ?? (enRoute
    ? appText("Водитель едет к тебе", "Йөрөтөүсе һиңә килә")
    : appText("В пути", "Юлда"));

  /* TaxiTripScreen Android: карта во весь экран, шторка с положениями. Шапка — статус и рельса;
     тело — водитель и маршрут с ценой; развёрнутая — «поделиться», ожидание, действия в пути;
     поверх карты — «свернуть» слева и SOS справа. */
  return (
    <>
      <TaxiSheet
        halfBodyFraction={order.status === "onboard" ? 0.44 : 0.36}
        map={<YandexMap from={fromPt} to={toPt} route={!!(fromPt && toPt)} height="100%" />}
        overlay={
          <>
            <TaxiSheetOverlayButton position="left" label={appText("Свернуть поездку", "Сәфәрҙе йыйыу")} onClick={() => navigate(-1)}>
              <span style={{ display: "inline-flex", transform: "rotate(90deg)" }}><IconChevron size={22} /></span>
            </TaxiSheetOverlayButton>
            <TaxiSheetOverlayButton position="right" label={appText("Экстренная помощь", "Ашығыс ярҙам")} onClick={onSafety} large>
              <span className="taxi-sheet__sos">SOS</span>
            </TaxiSheetOverlayButton>
          </>
        }
        header={order.boarding_dispute_id ? boarding.card : (
          <div className="taxi-trip-head">
            <h1 className="taxi-trip-head__title">{phaseTitle}</h1>
            {!(pickup?.note && hasRecordedWait) && (
              <p className="taxi-trip-head__sub">
                {pickup ? pickup.note || appText("Можно выходить", "Сығырға була") : enRoute
                  ? appText(`≈ ${Math.round(order.eta_min)} мин до подачи`, `≈ ${Math.round(order.eta_min)} мин килеүгә`)
                  : appText("Хорошей дороги 🌿", "Юлың уң булһын 🌿")}
              </p>
            )}
            {/* Рельса прогресса — как TaxiTripProgress в шапке поездки Android. */}
            <TaxiTripProgress status={order.status} />
          </div>
        )}
        body={
          <>
      {/* Карточка водителя */}
      {unlocked && (
        <div className="taxi-driver">
          <div className="taxi-driver__avatar">
            <IconProfile size={22} />
          </div>
          <div className="taxi-driver__info">
            <div className="taxi-driver__name">
              {order.driver_name || appText("Водитель", "Йөрөтөүсе")}
              {order.driver_verified && (
                <span className="taxi-driver__verified" aria-label={appText("Проверен", "Тикшерелгән")}>
                  <IconShield size={16} />
                </span>
              )}
            </div>
            <div className="taxi-driver__meta">
              {order.driver_car && <span>{order.driver_car}</span>}
              {order.driver_rating > 0 && (
                <span className="taxi-driver__rating">
                  <IconStar size={14} /> {order.driver_rating.toFixed(1)}
                </span>
              )}
            </div>
            {order.driver_plate && <span className="taxi-driver__plate">{order.driver_plate}</span>}
          </div>
          <div className="taxi-driver__actions">
            <button
              type="button"
              className="taxi-icon-btn"
              onClick={onOpenChat}
              aria-label={appText("Чат с водителем", "Йөрөтөүсе менән чат")}
            >
              <IconChat size={20} />
            </button>
            {order.driver_phone && (
              <a
                className="taxi-icon-btn taxi-icon-btn--call"
                href={`tel:${order.driver_phone}`}
                aria-label={appText("Позвонить водителю", "Йөрөтөүсегә шылтыратыу")}
              >
                <IconPhone size={20} />
              </a>
            )}
          </div>
        </div>
      )}

      {/* Маршрут + цена */}
      <div className="info-list">
        <div className="info-row">
          <span className="info-row__k">{appText("Маршрут", "Юл")}</span>
          <span className="info-row__v">
            {order.from_text || appText("Точка А", "А нөктә")} → {order.to_text || appText("Точка Б", "Б нөктә")}
          </span>
        </div>
        <div className="info-row">
          <span className="info-row__k" style={hasRecordedWait ? { flex: "0 1 auto", minWidth: 0, overflowWrap: "anywhere" } : undefined}>
            {hasRecordedWait ? appText("За поездку без ожидания", "Сәфәр өсөн (көтөүһеҙ)") : appText("Цена", "Хаҡ")}
          </span>
          <span className="info-row__v" style={hasRecordedWait ? { flexShrink: 0, whiteSpace: "nowrap" } : undefined}>
            {discountedRideOnly ? kopExactLabel(order.passenger_price_kop) : priceLabel(order.price_estimate, ru)}
          </span>
        </div>
        {hasRecordedWait && (
          <div className="info-row">
            <span className="info-row__k">{appText("Ожидание", "Көтөү")}</span>
            <span className="info-row__v">{kopExactLabel(order.waiting_fee_kop)}</span>
          </div>
        )}
        {order.category === "comfort" && (
          <div className="info-row">
            <span className="info-row__k">{appText("Класс", "Класс")}</span>
            <span className="info-row__v">{appText("Комфорт", "Комфорт")}</span>
          </div>
        )}
      </div>
      {!order.boarding_dispute_id && boarding.card}

          </>
        }
        extra={
          <>
      {order.for_other && <TaxiGuestAccessCard orderId={order.id} />}
      {/* Поделиться поездкой с близким: живая карта у него в браузере, без приложения */}
      {unlocked && <ShareTripCard orderId={order.id} />}

      {/* Сервер хранит время начала и после посадки, когда ожидание уже закончено. */}
      {s === "arriving" && !boarding.blocked && <WaitCounter order={order} />}

      {/* Всё, что человек может сделать в пути: «уже выхожу», новый адрес, остановки,
          способ расчёта, помощь на трассе. Что именно показать — решает сам блок
          по статусу заказа. */}
      {earlyExit.card}
      <TaxiTripActions order={order} onChanged={onRefresh} boardingBlocked={boarding.blocked} />

      {enRoute && !boarding.blocked && (
        <button
          type="button"
          className="btn-ghost"
          style={{ marginTop: 12 }}
          onClick={cancellation.open}
          disabled={cancellation.busy}
        >
          {order.cancel_fee_now_kop > 0
            ? appText(
                `Отменить (${kopExactLabel(order.cancel_fee_now_kop)})`,
                `Кире алыу (${kopExactLabel(order.cancel_fee_now_kop)})`
              )
            : appText("Отменить заказ", "Заказды кире алыу")}
        </button>
      )}

      <p className="taxi-note">
        {appText(
          "Юлдаш — такси между своими. Береги водителя, води себя по-доброму 🤝",
          "Юлдаш — үҙебеҙ араһында такси. Йөрөтөүсегә иғтибарлы бул 🤝"
        )}
      </p>
          </>
        }
      />

      {cancelSheet}
    </>
  );
}

// ----------------------------- Ожидание у подъезда -----------------------------
/** До окончания бесплатного окна показываем таймер, потом только ставку.
 * Клиент не знает серверного потолка: начисленную сумму не вычисляем по часам экрана. */
function WaitCounter({ order }: { order: InstantOrder }) {
  const { appText } = useLang();
  const [now, setNow] = useState(() => Date.now());

  const startedMs = serverMs(order.waiting_started_at);
  const running = !Number.isNaN(startedMs);

  useEffect(() => {
    if (!running) return;
    const iv = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(iv);
  }, [running]);

  if (!running) return null;

  const elapsedSec = Math.max(0, Math.floor((now - startedMs) / 1000));
  const freeSec = Math.max(0, (order.wait_free_min ?? 0) * 60);
  const isFree = elapsedSec < freeSec;

  if (isFree) {
    const left = freeSec - elapsedSec;
    const mmss = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    return (
      <div className="wait-counter">
        <div className="wait-counter__row">
          <IconClock size={18} />
          <b>{appText(`Бесплатное ожидание ${mmss}`, `Бушлай көтөү ${mmss}`)}</b>
        </div>
        <div className="wait-counter__bar" aria-hidden>
          <span style={{ width: `${Math.round((left / freeSec) * 100)}%` }} />
        </div>
      </div>
    );
  }

  const rate = order.wait_fee_rub_per_min;
  const showRate = Number.isFinite(rate) && rate > 0;
  return (
    <div className={"wait-counter" + (showRate ? " wait-counter--paid" : "")}>
      <div className="wait-counter__row">
        <IconClock size={18} />
        <b>
          {showRate
            ? appText(`Платное ожидание · +${rate} ₽/мин`, `Түләүле көтөү · +${rate} ₽/мин`)
            : appText("Ожидание", "Көтөү")}
        </b>
      </div>
    </div>
  );
}

// ----------------------------- Отмена: почему -----------------------------
/** Причины отмены — те же, что в приложении. Порядок неслучаен: сверху частое. */
const CANCEL_REASONS: Array<{ id: string; ru: string; ba: string }> = [
  { id: "long_wait", ru: "Долго ждать машину", ba: "Машинаны оҙаҡ көтөргә" },
  { id: "other_way", ru: "Уехал(а) другим способом", ba: "Башҡа юл менән киттем" },
  { id: "wrong_address", ru: "Ошибся адресом", ba: "Адресты яңылыш яҙҙым" },
  { id: "plans", ru: "Планы изменились", ba: "Пландар үҙгәрҙе" },
  { id: "other", ru: "Другая причина", ba: "Башҡа сәбәп" },
];

/**
 * Нижняя шторка «Почему отменяешь?». «Не отменять» / «Я выхожу» и тап по затемнению уводят её вниз
 * (useSheetExit); `onClose` убирает шторку со страницы, когда она ушла. «Отменить» не ждёт движения:
 * заказ отменён — экран меняется сам. Во время ухода отмена заперта.
 */
export function CancelSheet({
  retryRead,
  note,
  feeKop,
  details,
  busy,
  reason,
  onPick,
  onClose,
  onConfirm,
}: {
  retryRead?: boolean;
  note?: string;
  feeKop: number;
  details?: string;
  busy: boolean;
  reason: string | null;
  onPick: (id: string) => void;
  /** Шторка уже уехала — убери её со страницы. */
  onClose: () => void;
  onConfirm: () => void;
}) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const sheetRef = useRef<HTMLDivElement>(null);
  const exit = useSheetExit(onClose, sheetRef);

  return exit.portal(
    <div className={exit.backdropClass} onClick={exit.close}>
      <div
        ref={sheetRef}
        className="sheet"
        {...exit.dialogProps}
        aria-labelledby={exit.titleId}
        onClick={(e) => e.stopPropagation()}
        onAnimationEnd={exit.onAnimationEnd}
      >
        <h2 className="sheet__title" id={exit.titleId}>
          {retryRead
            ? appText("Отмена пока не подтверждена", "Кире алыу әлегә раҫланманы")
            : appText("Почему отменяешь?", "Ниңә кире алаһың?")}
        </h2>

        {!retryRead && <>
          {/* Платная отмена объясняется до нажатия, а не приходит счётом после. */}
          {feeKop > 0 && (
            <p className="sheet__comment">
              {appText(
                `Плата за отмену — ${kopExactLabel(feeKop)}. Переведи водителю напрямую. Частые платные отмены ставят такси на паузу.`,
                `Кире алыу өсөн түләү — ${kopExactLabel(feeKop)}. Йөрөтөүсегә туранан күсер. Йыш түләүле кире алыу таксины паузаға ҡуя.`
              )}
            </p>
          )}

          {feeKop > 0 && details && <p className="sheet__comment">{details}</p>}
          <div className="reason-list">
            {CANCEL_REASONS.map((r) => (
              <button
                key={r.id}
                type="button"
                className={"reason-chip" + (reason === r.id ? " is-active" : "")}
                aria-pressed={reason === r.id}
                onClick={() => onPick(r.id)}
              >
                {ru ? r.ru : r.ba}
              </button>
            ))}
          </div>

          <p className="sheet__comment">
            {appText(
              "Ответ не обязателен. Он нужен нам, чтобы машины подъезжали быстрее.",
              "Яуап мотлаҡ түгел. Ул машиналар тиҙерәк килһен өсөн кәрәк."
            )}
          </p>
        </>}

        {note && <p className="notice" role="alert">{note}</p>}
        <button
          type="button"
          className="btn-danger"
          onClick={() => {
            if (!exit.leaving) onConfirm(); // шторка уже уходит — отмену из неё не отправляем
          }}
          disabled={busy || exit.leaving}
        >
          {retryRead
            ? busy
              ? appText("Проверяем заказ…", "Заказды тикшерәбеҙ…")
              : appText("Проверить заказ", "Заказды тикшереү")
            : busy
            ? appText("Отменяем…", "Кире алабыҙ…")
            : feeKop > 0
              ? appText("Всё равно отменить", "Барыбер кире алыу")
              : appText("Отменить заказ", "Заказды кире алыу")}
        </button>
        <button type="button" className="btn-ghost sheet__dismiss" onClick={exit.close}>
          {retryRead ? appText("Закрыть", "Ябыу")
            : feeKop > 0 ? appText("Я выхожу", "Мин сығам") : appText("Не отменять", "Кире алмаҫҡа")}
        </button>
      </div>
    </div>
  );
}

/** Чип «Ищем mm:ss» — как Surface(CanonGreen2, 14dp) в шапке TaxiSearchingScreen: секунды считаются
 *  от серверного начала поиска, чтобы после перезагрузки счётчик не начинался с нуля. */
function SearchElapsedChip({ startedAt }: { startedAt?: string | null }) {
  const { appText } = useLang();
  const startedMs = startedAt ? Date.parse(startedAt) : NaN;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  const sec = Number.isFinite(startedMs) ? Math.floor((now - startedMs) / 1000) : NaN;
  const shown = Number.isFinite(sec) && sec >= 0 && sec <= 7200;
  const mmss = shown ? `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}` : "";
  return (
    <span className="taxi-search__chip" role="timer">
      {shown ? appText(`Ищем ${mmss}`, `${mmss} эҙләйбеҙ`) : appText("Ищем", "Эҙләйбеҙ")}
    </span>
  );
}
