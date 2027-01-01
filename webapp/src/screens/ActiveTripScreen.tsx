// ================================================================
//  Активная поездка (сшивает bookings.py + chat.py + location.py).
//  - Live-статус: поллинг GET /bookings/{id}/role (status + driver_phase).
//  - Карта: маршрут A→B + live-точка водителя (WS /ws/trip/{id}/location).
//  - Код посадки: GET /bookings/{id}/boarding-code (для confirmed/onboard).
//  - Чат брони — отдельная страница /trip/:id/chat (TripChatScreen.tsx);
//    здесь только карточка «Чат по поездке» (последнее сообщение + новые).
//  - Оценка при завершении: POST /bookings/{id}/rate.
//  - Договорённость об оплате: POST /bookings/{id}/pay-agreement —
//    запись «как решили платить», её правит любая сторона. SOS ведёт на /sos.
//  - Водитель двигает статус: POST /bookings/{id}/driver-status
//    («выехал / подъезжаю / завершил») — пассажир перестаёт гадать.
//  - «Поделиться поездкой с близким» + статусы для близких (family.py).
//  - Зимняя проверка «доехал?» (safety.py): по расчётной ETA пассажиру
//    показываем мягкий вопрос; «Доехал ✓» → POST winter-check/ok.
//  - Паритет с Android (16.10.2026, BookingActiveTripScreen.kt):
//    · «Завершить поездку» у водителя — через окно «Завершить поездку?»;
//    · пассажир отменяет ПОДТВЕРЖДЁННУЮ поездку с причиной (POST /bookings/{id}/cancel {reason});
//      после посадки отмены нет — только SOS и разбор;
//    · водитель в пути отправляет свою точку в канал поездки (DriverLocationShare).
//  - Посадку отмечает ВОДИТЕЛЬ (решение 17.10.2026): у него «Пассажир сел» и «Отменить» в первые
//    5 минут (DriverBoarding), у пассажира — «Водитель отметит посадку» и «Сообщить о проблеме»
//    (BoardingWait). Своего «Я сел» у пассажира нет: его можно было нажать из дома.
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import RideshareReplacement from "../components/RideshareReplacement";
import NotificationRating from "../components/NotificationRating";
import { useLang } from "../i18n/lang";
import { BookingSegmentNote } from "../components/PickupStopChoice";
import { RoadwayBookingSummary } from "../components/RoadwayPinChoice";
import BookingDriverRows from "../components/BookingDriverRows";
import CodriverName from "../components/CodriverName";
import { MeetingActions } from "../components/MeetingActions";
import { PassengerDetourActions } from "../components/PassengerDetourActions";
import { DetourOwnerAnswer } from "../components/DetourOwnerAnswer";
import { JointDetourCapActions } from "../components/JointDetourCapActions";
import { DetourFareAgreement } from "../components/DetourFareAgreement";
import { BaggageFareAgreement } from "../components/BaggageFareAgreement";
import { DriverProposalAnswer } from "../components/DriverProposalAnswer";
import { SeasonalDetourNotice } from "../components/SeasonalDetourNotice";
import { DetourFallbackOffer } from "../components/DetourFallbackOffer";
import { DriverDetourRefusal } from "../components/DriverDetourRefusal";
import type { RefusalDecision } from "../api/driverDetourRefusal";
import { detourKinds, type DetourKind } from "../api/bookingDetour";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  fetchBookingDetails,
  fetchTripState,
  fetchBoardingCode,
  rateBooking,
  ratingTags,
  setPayAgreement,
  type BoardingResult,
  type BoardingUndoTerms,
  type BookingDetails,
  type BookingStatus,
  type TripState,
} from "../api/bookings";
import { openTripLocation } from "../api/chat";
import { winterCheck, winterCheckOk } from "../api/safety";
import RoadsideHelp from "../components/RoadsideHelp";
import AlertDialog from "../components/AlertDialog";
import { usePassengerCancellation } from "../components/PassengerCancellation";
import DriverLocationShare from "../components/DriverLocationShare";
import { driverInTransit } from "../utils/tripLocationShare";
import { useRefreshOwnBookings } from "../booking/OwnBookingsProvider";
import { beginDriverClick, finishDriverClick } from "../utils/driverActions";
import { driverRideRemains, rideShareTerminal } from "../utils/driverRideShare";
import { requestRidingFocus, rideShareHandoff } from "../utils/rideShareStore";
import { sosPath } from "../utils/sosLink";
import { readOfflineTrip } from "../utils/offlineTripPass";
import { subscribeTripPassChanges } from "../utils/tripPassStore";
import { useStoredTripData } from "../utils/useStoredTripData";
import { openPhoneDialer } from "../utils/phoneDialer";
import OfflineTripPass from "../components/OfflineTripPass";
import { OfflineCancellationHelp } from "../components/OfflineTripFallback";
import { setDriverStatus, type DriverPhase } from "../api/driver";
import { LoadingList, ErrorState } from "../components/States";
import YandexMap, { type GeoPoint } from "../components/YandexMap";
import { StatusPill } from "../components/StatusPill";
import { SubHeader } from "./ConsentsScreen";
import WeatherWarningCard, { useRouteWeather } from "../components/WeatherWarningCard";
import ShareTripCard from "../components/ShareTripCard";
import { PassengerTripStatus } from "../components/PassengerTripStatus";
import { BookingTraveler } from "../components/BookingTraveler";
import { BookingCompositionSummary } from "../components/BookingComposition";
import { BookingChildRestraintSummary } from "../components/BookingChildRestraint";
import DriverBoarding from "../components/DriverBoarding";
import { ChildRestraintRefusal } from "../components/ChildRestraintRefusal";
import DriverNoShow from "../components/DriverNoShow";
import { ControlCallTripRecovery, OfflineControlCallAction } from "../components/ControlCallAction";
import { DriverStageRecovery } from "../components/DriverStageRecovery";
import { useDriverStages } from "../utils/useDriverStages";
import BoardingWait from "../components/BoardingWait";
import PassengerScheduleOffer from "../components/PassengerScheduleOffer";
import PassengerBoardingUndo from "../components/PassengerBoardingUndo";
import { isStaleBoardingAfterUndo, isConfirmedBoardingUndo, isNewBoardingUndo, sameBoardingTimestamp } from "../utils/boardingUndo";
import DriverBoardedDispute from "../components/DriverBoardedDispute";
import TripChatCard from "../components/TripChatCard";
import CancelledInTransitCard from "../components/CancelledInTransitCard";
import AgreedDetourReport from "../components/AgreedDetourReport";
import type { DetourReference } from "../api/incidents";
import { IconStar, IconPhone, IconWarn, IconCheck, IconCar, IconWallet, IconClose } from "../components/Icons";
import { formatWhen, priceLabel, payMethodLabel, pluralRu } from "../utils/format";
import { serverMs } from "../utils/serverTime";
import { createOutboxId, enqueue } from "../utils/outbox";
import { MeetingMapButton } from "../components/MeetingMapButton";
import { useBookingRefusal } from "../utils/useBookingRefusal";
import { useVisibleInterval } from "../utils/useVisibleInterval";
import { completedContactsVisible, useCompletedContactExpiry } from "../utils/completedBookingPrivacy";
import {
  forgetWinterCheck,
  rememberWinterCheck,
  wasWinterCheckAsked,
  winterCheckDelay,
  winterCheckNeedsAnswer,
} from "../utils/winterCheck.js";
import {
  isTerminalBookingStatus,
  shouldApplyBookingDetails,
  shouldRefreshBookingDetails,
  reconcilePaymentDraft,
  acceptPaymentDraft,
  type PaymentDraft,
} from "../utils/tripDetailsSync.js";

// ---- Зимняя проверка «доехал?» ----
const WINTER_ASKED_KEY = (id: number) => `yuldash.winterAsk.${id}`;
const WINTER_SPEED_KMH = 45; // средняя скорость по региональным дорогам
const WINTER_BUFFER_MS = 45 * 60_000; // запас 45 минут сверх расчётного пути
const WINTER_FALLBACK_MS = 3 * 60 * 60_000; // нет координат → спросим через 3 часа

/** Расстояние по прямой, км (хаверсин). */
function haversineKm(aLat: number, aLng: number, bLat: number, bLng: number): number {
  const rad = (d: number) => (d * Math.PI) / 180;
  const R = 6371;
  const dLat = rad(bLat - aLat);
  const dLng = rad(bLng - aLng);
  const s =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(rad(aLat)) * Math.cos(rad(bLat)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(s));
}

/** Когда пора мягко спросить «доехал?» (мс epoch) — ETA + запас; без координат — фолбэк. */
function winterDueAt(d: BookingDetails): number {
  const depart = serverMs(d.depart_at);
  if (isNaN(depart)) return Number.POSITIVE_INFINITY;
  if (d.from_lat != null && d.from_lng != null && d.to_lat != null && d.to_lng != null) {
    const km = haversineKm(d.from_lat, d.from_lng, d.to_lat, d.to_lng);
    const travelMs = (km / WINTER_SPEED_KMH) * 3_600_000;
    return depart + travelMs + WINTER_BUFFER_MS;
  }
  return depart + WINTER_FALLBACK_MS;
}

/**
 * Отмена закрывает контакт сразу, даже если полные детали больше не загрузятся.
 * После отмены в пути данные машины доступны пассажиру до срока из ответа деталей.
 */
function cancelledDetails(d: BookingDetails, inTransit = false): BookingDetails {
  const keepCar = inTransit && d.role === "passenger" && d.status === "cancelled" &&
    completedContactsVisible(d.cancelledCarDeadline);
  return {
    ...d, status: "cancelled", contact_unlocked: false,
    driver_phone: "",
    driver_car: keepCar ? d.driver_car : "",
    driver_car_color: keepCar ? d.driver_car_color : "",
    driver_plate: keepCar ? d.driver_plate : "",
    pickup: "", pickup_lat: null, pickup_lng: null,
    minor_guardian_name: "", minor_guardian_phone: "",
    traveler_name: null,
    pickup_stop: d.role === "driver" ? null : d.pickup_stop,
    dropoff_stop: d.role === "driver" ? null : d.dropoff_stop,
    cancelled_in_transit: inTransit || d.cancelled_in_transit === true,
  };
}

export default function ActiveTripScreen() {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const { user } = useAuth();
  const sessionGeneration = useRef(getSessionGeneration()).current;
  const { id } = useParams();
  const bookingId = Number(id);
  const currentBookingIdRef = useRef(bookingId);
  currentBookingIdRef.current = bookingId;

  const [status, setStatus] = useState<"loading" | "error" | "ready">("loading");
  const [details, setDetails] = useState<BookingDetails | null>(null);
  const [trip, setTrip] = useState<TripState | null>(null);
  const [accessRefused, setAccessRefused] = useState(false);
  const [detourScope, setDetourScope] = useState<{ bookingId: number; driverId: number; options?: DetourReference[] } | null>(null);
  const detourRequested = useRef(0);
  const detourApplied = useRef(0);
  const [code, setCode] = useState<{ value: string; revision?: string | null; undoReceipt?: string | null } | null>(null);
  const readPass = useCallback(() => readOfflineTrip(bookingId), [bookingId]);
  const savedTrip = useStoredTripData(true, readPass, false);
  const accessRevision = savedTrip?.accessRevision;
  const needsFreshAccess = details !== null && accessRevision !== undefined && details.accessRevision !== accessRevision;
  const detailsLifetime = useRef<AbortController | null>(null);
  const [driverLoc, setDriverLoc] = useState<GeoPoint | null>(null);
  const [fallbackPendingDetails, setFallbackPendingDetails] = useState<{ bookingId: number; kind: DetourKind; version: number }>();
  const fallbackChangeSeq = useRef(0);
  const [rated, setRated] = useState(false);
  const [winterAskForId, setWinterAskForId] = useState<number | null>(null);
  const winterAsk = winterAskForId === bookingId; // вопрос принадлежит только текущей брони
  const [winterAnswerBusy, setWinterAnswerBusy] = useState(false);
  const [winterAnswerNote, setWinterAnswerNote] = useState("");
  const [phaseBusy, setPhaseBusy] = useState(false); // водитель отправляет «выехал/подъезжаю/завершил»
  const phaseSending = useRef(false);
  const pendingDriverClick = useRef<ReturnType<typeof beginDriverClick>>(null);
  useEffect(() => () => { finishDriverClick(pendingDriverClick.current, false); pendingDriverClick.current = null; }, [bookingId]);
  const [phaseNote, setPhaseNote] = useState("");
  // «Выехал» без сети ждал в очереди, а сервер потом отказал: «Нет сети — отправим позже» больше неправда — пишем отказ.
  useBookingRefusal(bookingId, (refusal) => { if (refusal.kind === "driver_status") setPhaseNote(refusal.message); });
  /** Окно «Завершить поездку?» — завершение нельзя вернуть, случайный тап его не делает. */
  const [confirmFinish, setConfirmFinish] = useState(false);
  // Отмена подтверждённой поездки пассажиром: окно с причиной (по желанию), как в Android.
  const refreshOwnBookings = useRefreshOwnBookings();
  // Договорённость об оплате — правит любая сторона, видят оба.
  const [payDraft, setPayDraft] = useState<PaymentDraft>({ bookingId, payMethod: "cash", payAmount: "", dirty: false });
  const { payMethod, payAmount } = payDraft;
  const driverPayMethods = details?.role === "passenger" ? details.driver_pay_methods : undefined;
  const allowedPayMethods = [...(driverPayMethods?.length ? driverPayMethods : ["cash", "sbp"] as const), "negotiate"] as const;
  const payMethodChanged = payMethod !== details?.pay_method;
  const payDraftSupported = !payMethodChanged || allowedPayMethods.includes(payMethod);
  const baggageFareRequested = details?.baggage_surcharge_requested === true;
  const payTripRecord = details?.route_detour === true || baggageFareRequested;
  const [payBusy, setPayBusy] = useState(false);
  const [payNote, setPayNote] = useState("");
  const tripRef = useRef<TripState | null>(null);
  const boardingSnapshotRef = useRef<(BoardingUndoTerms & { status: BookingStatus }) | null>(null);
  const detailsStatusRef = useRef<BookingStatus | null>(null);
  const detailsSyncBusyRef = useRef<number | null>(null);
  const detailsRequest = useRef(0);
  const guardianDial = useRef<AbortSignal | null>(null);
  const [guardianDialing, setGuardianDialing] = useState(false);
  const [guardianDialError, setGuardianDialError] = useState(false);
  const lastDetailsAtRef = useRef(Date.now());
  /** Счётчик «Сел» / «Отменить» водителя: опрос, начатый до действия, его ответ не перетирает. */
  const boardingSeqRef = useRef(0);
  /**
   * Отмена в пути (`cancelled_in_transit`) — признак из ЛЮБОЙ ручки: /role или /details, что пришло
   * первым. Признак включает помощь. Для машины и номера нужен срок от /details.
   */
  const inTransitRef = useRef(false);
  const rawDetailsRef = useRef<BookingDetails | null>(null);
  const inTransitDetailsAskedRef = useRef(false);

  const clearBookingAccess = useCallback(() => {
    detailsRequest.current++;
    boardingSeqRef.current++;
    detailsSyncBusyRef.current = null;
    detailsStatusRef.current = null;
    rawDetailsRef.current = null;
    tripRef.current = null;
    boardingSnapshotRef.current = null;
    inTransitRef.current = false;
    inTransitDetailsAskedRef.current = false;
    setDetails(null);
    setTrip(null);
    guardianDial.current = null;
    setGuardianDialing(false);
    setGuardianDialError(false);
    setDetourScope(null);
    setCode(null);
    setDriverLoc(null);
    setAccessRefused(true);
    setStatus("error");
  }, []);

  const handleBookingAccessError = useCallback((error: unknown, signal?: AbortSignal) => {
    if (!(error instanceof ApiError) || error.status !== 403) return false;
    if (!signal?.aborted && currentBookingIdRef.current === bookingId && getSessionGeneration() === sessionGeneration) {
      clearBookingAccess();
    }
    return true;
  }, [bookingId, clearBookingAccess, sessionGeneration]);

  useEffect(() => {
    const current = rawDetailsRef.current;
    if (accessRevision !== undefined && current?.booking_id === bookingId && current.accessRevision !== accessRevision) {
      clearBookingAccess();
    }
  }, [accessRevision, bookingId, clearBookingAccess]);

  useEffect(() => subscribeTripPassChanges(refusal => {
    if (refusal?.bookingId !== bookingId || refusal.userId !== user?.id || refusal.generation !== sessionGeneration ||
        getSessionGeneration() !== sessionGeneration || refusal.accessRevision === rawDetailsRef.current?.accessRevision) return;
    clearBookingAccess();
  }), [bookingId, clearBookingAccess, sessionGeneration, user?.id]);

  /** Признак отмены включает помощь по этой поездке. */
  const applyCancelledState = useCallback((inTransit = false) => {
    if (tripRef.current?.role === "driver" || rawDetailsRef.current?.role === "driver") rideShareTerminal(bookingId);
    if (inTransit) inTransitRef.current = true;
    const keep = inTransitRef.current;
    detailsStatusRef.current = "cancelled";
    if (tripRef.current) tripRef.current = { ...tripRef.current, status: "cancelled", driver_phase: "", arrival_verified: false };
    setTrip((current) => current ? { ...current, status: "cancelled", driver_phase: "", arrival_verified: false } : current);
    setDetails((current) => {
      const base = keep && rawDetailsRef.current ? rawDetailsRef.current : current;
      return base ? cancelledDetails(base, keep || base.cancelled_in_transit === true) : base;
    });
    setCode(null);
    setDriverLoc(null);
  }, [bookingId, sessionGeneration]);

  /** The server receipt redeems only its original boarding, including a saved offline flag. */
  const acceptBoardingSnapshot = useCallback((incoming: BoardingUndoTerms & { status: BookingStatus }) => {
    if (currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration) return false;
    const current = boardingSnapshotRef.current ?? tripRef.current ?? rawDetailsRef.current;
    const currentStatus = current?.status ?? detailsStatusRef.current;
    if ((isTerminalBookingStatus(currentStatus) || isTerminalBookingStatus(detailsStatusRef.current)) && incoming.status !== currentStatus) return false;
    if (isStaleBoardingAfterUndo(current, incoming)) return false;
    const undo = currentStatus === "onboard" && incoming.status === "confirmed" && isConfirmedBoardingUndo(current, incoming);
    if (!shouldApplyBookingDetails(currentStatus, incoming.status) && !undo) return false;
    if (incoming.status === "confirmed" && (undo || isNewBoardingUndo(current, incoming))) {
      boardingSeqRef.current += 1;
      setCode(null);
      if (undo) {
        detailsStatusRef.current = "confirmed";
        if (rawDetailsRef.current) rawDetailsRef.current = { ...rawDetailsRef.current, status: "confirmed", onboard_at: null };
        setDetails(previous => previous ? { ...previous, status: "confirmed", onboard_at: null } : previous);
      }
    }
    if (incoming.status === "onboard" && sameBoardingTimestamp(incoming.onboard_at, incoming.onboard_at) &&
      !sameBoardingTimestamp(current?.onboard_at, incoming.onboard_at)) boardingSeqRef.current += 1;
    boardingSnapshotRef.current = incoming;
    return true;
  }, [bookingId, sessionGeneration]);

  /** Один путь применения details: UI, форма оплаты и офлайн-паспорт не расходятся. */
  const applyBookingDetails = useCallback(
    (d: BookingDetails) => {
      if (currentBookingIdRef.current !== bookingId) return;
      if ((tripRef.current?.status === "cancelled" || detailsStatusRef.current === "cancelled") && d.status !== "cancelled") return;
      if (!acceptBoardingSnapshot(d)) return;
      detailsStatusRef.current = d.status;
      lastDetailsAtRef.current = Date.now();
      const previous = rawDetailsRef.current;
      if (previous && (d.meeting_version ?? 0) > (previous.meeting_version ?? 0) &&
        previous.meet_lat != null && d.meet_lat == null) setDriverLoc(null);
      rawDetailsRef.current = d;
      if (d.cancelled_in_transit === true) inTransitRef.current = true;
      setDetails(d.status === "cancelled" ? cancelledDetails(d, inTransitRef.current) : d);
      if (d.status === "cancelled") {
        applyCancelledState(inTransitRef.current);
        return;
      }
      if (d.status === "onboard" || isTerminalBookingStatus(d.status)) setCode(null);
      if (d.role === "driver" && isTerminalBookingStatus(d.status)) rideShareTerminal(bookingId);
    },
    [acceptBoardingSnapshot, applyCancelledState, bookingId]
  );

  // ---- Загрузка деталей ----
  const load = useCallback(
    (signal?: AbortSignal) => {
      if (!bookingId) {
        setStatus("error");
        return;
      }
      const boardingSeq = boardingSeqRef.current;
      const request = ++detailsRequest.current;
      setStatus("loading");
      fetchBookingDetails(bookingId, signal, true)
        .then((d) => {
          if (request !== detailsRequest.current || boardingSeq !== boardingSeqRef.current || currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration) return;
          applyBookingDetails(d);
          setAccessRefused(false);
          setStatus("ready");
        })
        .catch((e) => {
          if (handleBookingAccessError(e, signal)) return;
          if (request !== detailsRequest.current || signal?.aborted || e?.name === "AbortError" || boardingSeq !== boardingSeqRef.current || getSessionGeneration() !== sessionGeneration) return;
          setStatus("error");
        });
    },
    [applyBookingDetails, bookingId, handleBookingAccessError, sessionGeneration]
  );

  /** Фоновая сверка не переводит весь экран в loading и не скрывает старые данные при ошибке. */
  const syncBookingDetails = useCallback(async (force = false) => {
    if (!bookingId || currentBookingIdRef.current !== bookingId || (!force && detailsSyncBusyRef.current !== null)) return;
    const boardingSeq = boardingSeqRef.current;
    const request = ++detailsRequest.current;
    detailsSyncBusyRef.current = request;
    lastDetailsAtRef.current = Date.now();
    const signal = detailsLifetime.current?.signal;
    try {
      const fresh = await fetchBookingDetails(bookingId, signal, true);
      if (request !== detailsRequest.current || currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration || boardingSeq !== boardingSeqRef.current) return;
      applyBookingDetails(fresh);
      return rawDetailsRef.current === fresh;
    } catch (error) {
      handleBookingAccessError(error, signal);
    } finally {
      if (detailsSyncBusyRef.current === request) detailsSyncBusyRef.current = null;
    }
  }, [applyBookingDetails, bookingId, handleBookingAccessError, sessionGeneration]);

  async function dialGuardian() {
    const signal = detailsLifetime.current?.signal;
    if (!signal || signal.aborted || guardianDial.current === signal) return;
    const current = () => !signal.aborted && currentBookingIdRef.current === bookingId &&
      getSessionGeneration() === sessionGeneration;
    guardianDial.current = signal;
    setGuardianDialing(true);
    setGuardianDialError(false);
    try {
      const loaded = await syncBookingDetails(true);
      if (!current()) return;
      const fresh = rawDetailsRef.current;
      const status = tripRef.current?.status ?? fresh?.status;
      if (loaded !== true || !fresh || fresh.booking_id !== bookingId || fresh.role !== "driver" ||
          !fresh.minor_passenger || fresh.status !== status || status === "cancelled" ||
          (status !== "pending" && !fresh.contact_unlocked) ||
          (status === "done" && !completedContactsVisible(fresh.completedContactDeadline)) ||
          !fresh.minor_guardian_phone || !openPhoneDialer(fresh.minor_guardian_phone)) setGuardianDialError(true);
    } finally {
      if (guardianDial.current === signal) {
        guardianDial.current = null;
        if (current()) setGuardianDialing(false);
      }
    }
  }

  useEffect(() => {
    const lifetime = new AbortController();
    detailsLifetime.current = lifetime;
    setAccessRefused(false);
    setDetourScope(null);
    tripRef.current = null;
    boardingSnapshotRef.current = null;
    detailsStatusRef.current = null;
    inTransitRef.current = false;
    rawDetailsRef.current = null;
    inTransitDetailsAskedRef.current = false;
    detailsSyncBusyRef.current = null;
    lastDetailsAtRef.current = Date.now();
    return () => lifetime.abort();
  }, [bookingId]);

  useEffect(() => {
    const ac = new AbortController();
    load(ac.signal);
    return () => ac.abort();
  }, [load]);

  // Форму оплаты заполняем тем, о чём уже договорились: человек правит, а не вводит заново.
  useEffect(() => {
    if (!details) return;
    setPayDraft((current) => reconcilePaymentDraft(current, bookingId, details));
  }, [bookingId, details]);

  // ---- Живой статус поездки: раз в 10 сек, пока экран виден ----
  // В фоне телефон таймеры всё равно морозит, а тут ещё и трафик экономим.
  // Главное — при ВОЗВРАЩЕНИИ статус обновляется сразу: свернул на десять минут,
  // открыл — и видишь, что водитель уже выехал, а не то, что было при уходе.
  const tickTrip = useCallback((signal?: AbortSignal) => {
    if (!bookingId) return;
    const boardingSeq = boardingSeqRef.current;
    const reportRead = ++detourRequested.current;
    const fallbackSeq = fallbackChangeSeq.current;
    return fetchTripState(bookingId, signal)
      .then((fresh) => {
        if (signal?.aborted || currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration) return;
        // Опрос ушёл до «Сел» / «Отменить» водителя — его ответ старше ответа самого действия.
        if (boardingSeq !== boardingSeqRef.current || fallbackSeq !== fallbackChangeSeq.current) return;
        const previousStatus = tripRef.current?.status ?? detailsStatusRef.current;
        if (previousStatus === "cancelled" && fresh.status !== "cancelled") return;
        if (!acceptBoardingSnapshot(fresh)) return;
        if (fresh.cancelled_in_transit === true) inTransitRef.current = true;
        tripRef.current = fresh;
        setTrip(fresh);
        if (reportRead > detourApplied.current) {
          detourApplied.current = reportRead;
          const driverId = fresh.role === "passenger" ? fresh.peer_id : undefined;
          const options = fresh.detour_report_options;
          setDetourScope(previous => {
            if (!driverId || (!options?.length && (previous?.bookingId !== bookingId || previous.driverId !== driverId))) return null;
            // Keep an open form mounted when the options expire, so an uncertain send can be retried.
            return { bookingId, driverId, options };
          });
        }
        if (fresh.status === "onboard") setCode(null);
        if (isTerminalBookingStatus(fresh.status)) {
          if (fresh.role === "driver") rideShareTerminal(bookingId);
          setCode(null);
          setDriverLoc(null);
          if (fresh.status === "cancelled") applyCancelledState(inTransitRef.current);
          // Признак пришёл из /role, а машины и номера у экрана нет — один раз дочитать детали брони.
          const needCar = inTransitRef.current && !inTransitDetailsAskedRef.current &&
            !(rawDetailsRef.current?.status === "cancelled" &&
              (rawDetailsRef.current.driver_plate || rawDetailsRef.current.driver_car));
          if (needCar) inTransitDetailsAskedRef.current = true;
          if (previousStatus !== fresh.status || needCar ||
            (fresh.status === "done" && (rawDetailsRef.current?.status !== "done" || rawDetailsRef.current?.traveler_name))) void syncBookingDetails();
          return true;
        }
        const elapsed = Date.now() - lastDetailsAtRef.current;
        const details = rawDetailsRef.current;
        const hasMeetingPoint = details?.meet_lat != null || details?.alight_lat != null ||
          details?.meeting_proposal != null || Boolean(details?.paused_points?.length);
        if (details?.traveler_name || hasMeetingPoint || shouldRefreshBookingDetails(previousStatus, fresh.status, elapsed)) {
          void syncBookingDetails();
        }
        return true;
      })
      .catch((error) => {
        handleBookingAccessError(error, signal);
      });
  }, [acceptBoardingSnapshot, applyCancelledState, bookingId, handleBookingAccessError, syncBookingDetails, sessionGeneration]);

  useEffect(() => {
    if (status === "ready") tickTrip();
  }, [status, tickTrip]);

  const pendingFallbackKind = fallbackPendingDetails?.bookingId === bookingId &&
    (details?.meeting_version ?? 0) <= fallbackPendingDetails.version ? fallbackPendingDetails.kind : undefined;
  useVisibleInterval(10000, () => {
    if (pendingFallbackKind) void syncBookingDetails();
    return tickTrip();
  }, !!bookingId && status === "ready");

  const onFallbackChanged = useCallback((acceptedKind?: DetourKind) => {
    if (currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration) return;
    if (acceptedKind) {
      const version = rawDetailsRef.current?.meeting_version ?? 0;
      setFallbackPendingDetails({ bookingId, kind: acceptedKind, version });
      fallbackChangeSeq.current += 1;
      if (acceptedKind === "pickup") setDriverLoc(null);
    }
    void syncBookingDetails(Boolean(acceptedKind));
    void tickTrip();
  }, [bookingId, sessionGeneration, syncBookingDetails, tickTrip]);

  const onDriverRefusalChanged = useCallback((acceptedKind: DetourKind | undefined, decision: RefusalDecision) => {
    if (currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration) return;
    if (decision === "cancel_without_penalty") applyCancelledState();
    refreshOwnBookings();
    onFallbackChanged(acceptedKind);
  }, [applyCancelledState, bookingId, onFallbackChanged, refreshOwnBookings, sessionGeneration]);

  /**
   * Ответ на «Сел» / «Отменить» водителя — сразу на экран. Это ответ самого действия, а не
   * опроса: «Отменить» возвращает бронь из «в пути» в «подтверждена», а опрос назад по шкале
   * статусов не ходит (запоздавший ответ не должен откатывать посадку). Отказ сервера —
   * перечитываем как обычно.
   */
  const applyBoarding = useCallback(
    async (result?: BoardingResult) => {
      if (currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration) return;
      if (!result || !tripRef.current) {
        await tickTrip();
        return;
      }
      const current = tripRef.current;
      if (isTerminalBookingStatus(current.status) || detailsStatusRef.current === "cancelled") return;
      if (current.status === "onboard" && result.status === "onboard" && !sameBoardingTimestamp(current.onboard_at, result.onboard_at)) return;
      if (!acceptBoardingSnapshot(result)) return;
      boardingSeqRef.current += 1;
      if (result.status === "onboard") setCode(null);
      const next = { ...current, ...result };
      tripRef.current = next;
      setTrip(next);
    },
    [acceptBoardingSnapshot, tickTrip, bookingId, sessionGeneration]
  );

  const applyPassengerStatus = useCallback(async (serverStatus: BookingStatus) => {
    if (currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration) return;
    if (isTerminalBookingStatus(serverStatus) && acceptBoardingSnapshot({ status: serverStatus })) {
      boardingSeqRef.current += 1;
      if (serverStatus === "cancelled") {
        applyCancelledState(inTransitRef.current);
      } else {
        detailsStatusRef.current = "done";
        if (tripRef.current) tripRef.current = { ...tripRef.current, status: "done" };
        setTrip(current => current && { ...current, status: "done" });
        setDetails(current => current && {
          ...current, status: "done", contact_unlocked: false, driver_phone: "", traveler_name: null,
          driver_car: "", driver_car_color: "", driver_plate: "", pickup: "", pickup_lat: null, pickup_lng: null,
        });
        setCode(null);
        setDriverLoc(null);
      }
      void syncBookingDetails();
    }
    await tickTrip();
  }, [acceptBoardingSnapshot, applyCancelledState, bookingId, sessionGeneration, syncBookingDetails, tickTrip]);

  const st = trip?.status ?? details?.status;
  const active = st === "confirmed" || st === "onboard";
  const driverStages = useDriverStages(bookingId);
  const [restraintBlocked, setRestraintBlocked] = useState(false);
  const driverStageBlocked = !driverStages.ready || driverStages.busy || driverStages.pending.length > 0 || restraintBlocked;
  const completedDeadline = st === "done" && details?.status === "done" ? details.completedContactDeadline : undefined;
  const cancelledCarDeadline = st === "cancelled" ? details?.cancelledCarDeadline : undefined;
  useCompletedContactExpiry([completedDeadline, cancelledCarDeadline]);
  const completedAccess = st !== "done" || completedContactsVisible(completedDeadline);
  const contactUnlocked = details?.contact_unlocked && completedAccess;
  const driverSegmentHidden = details?.role === "driver" && !completedAccess;

  const needsBoardingCode = details?.role === "passenger" && st === "confirmed" &&
    (savedTrip?.status === "confirmed" || savedTrip?.status === "storage-unavailable");
  const codeRevision = savedTrip?.revision;
  const liveUndo = details && isNewBoardingUndo(trip, details) ? details : trip;
  const undoReceipt = liveUndo?.boarding_undo_confirmed_id;
  const visibleCode = code && code.revision === codeRevision && code.undoReceipt === undoReceipt ? code.value : undefined;

  // Отменили, когда пассажир был в машине: экран не прячет помощь (CancelledInTransitCard) и не
  // показывает ничего от живой поездки — ни чата с водителем, ни карты (приёмка PR207, №1).
  const inTransitCancel = details?.role === "passenger" && st === "cancelled" &&
    (trip?.cancelled_in_transit === true || details?.cancelled_in_transit === true || inTransitRef.current);
  const inTransitCarVisible = inTransitCancel && completedContactsVisible(cancelledCarDeadline);
  const inTransitCar = inTransitCarVisible ? [details?.driver_car_color, details?.driver_car].filter(Boolean).join(" ") : "";
  const inTransitPlate = inTransitCarVisible ? details?.driver_plate ?? "" : "";
  const savedInTransit = status !== "ready" && savedTrip?.cancelledInTransit === true;

  // ---- Код нужен пассажиру до посадки, не после неё ----
  useEffect(() => {
    if (!bookingId || !needsBoardingCode) {
      setCode(null);
      return;
    }
    const request = new AbortController();
    const boardingSeq = boardingSeqRef.current;
    const readCode = async () => {
      const before = await readOfflineTrip(bookingId);
      if (before?.status === "storage-unavailable") {
        const live = await fetchTripState(bookingId, request.signal);
        if (live.role !== "passenger" || live.status !== "confirmed") return;
      } else if (before?.status !== "confirmed" || before.revision !== codeRevision) return;
      const response = await fetchBoardingCode(bookingId, request.signal);
      return { value: response.code, revision: before.revision, undoReceipt };
    };
    void readCode()
      .then(async (r) => {
        if (!r) return;
        const latest = await readOfflineTrip(bookingId);
        if (request.signal.aborted || currentBookingIdRef.current !== bookingId || getSessionGeneration() !== sessionGeneration || boardingSeq !== boardingSeqRef.current ||
          (latest?.status !== "confirmed" && latest?.status !== "storage-unavailable") || latest.revision !== r.revision ||
          !shouldApplyBookingDetails(tripRef.current?.status, "confirmed") ||
          !shouldApplyBookingDetails(detailsStatusRef.current, "confirmed")) return;
        setCode(r);
      })
      .catch(() => {
        /* нет кода — не критично */
      });
    return () => request.abort();
  }, [bookingId, needsBoardingCode, codeRevision, undoReceipt, user?.id, sessionGeneration]);

  // ---- Live-точка водителя (WS) — только пока активна и только пассажиру ----
  // Водителю этот канал на приём не нужен: свою точку он отправляет сам (DriverLocationShare),
  // а точку пассажира экран сайта не рисует — лишнее соединение и лишние чужие координаты.
  const isPassenger = details?.role === "passenger";
  useEffect(() => {
    if (!bookingId || !active || !isPassenger || pendingFallbackKind === "pickup") return;
    const fallbackSeq = fallbackChangeSeq.current;
    const conn = openTripLocation(bookingId, (p) => {
      if (currentBookingIdRef.current === bookingId && fallbackSeq === fallbackChangeSeq.current &&
        detailsStatusRef.current !== "cancelled" && !isTerminalBookingStatus(tripRef.current?.status)) {
        setDriverLoc({ lat: p.lat, lng: p.lng });
      }
    });
    return () => conn.close();
  }, [bookingId, active, isPassenger, pendingFallbackKind, fallbackPendingDetails]);

  // ---- Зимняя проверка «доехал?» — только пассажиру, один раз на бронь ----
  useEffect(() => {
    setWinterAnswerNote("");
    if (!bookingId || !details) {
      setWinterAskForId(null);
      return;
    }
    if (details.role !== "passenger") {
      setWinterAskForId(null);
      return; // водителю не показываем
    }
    if (!(st === "confirmed" || st === "onboard")) {
      setWinterAskForId(null);
      return; // только живая поездка
    }
    const key = WINTER_ASKED_KEY(bookingId);
    const asked = wasWinterCheckAsked(key);

    const delay = winterCheckDelay(asked, winterDueAt(details));
    if (!isFinite(delay)) return;
    let alive = true;
    const timer = window.setTimeout(() => {
      // Сервер идемпотентен: шлёт пуш обеим сторонам / говорит «уже ок»/«рано».
      winterCheck(bookingId)
        .then((r) => {
          if (!alive) return;
          const needsAnswer = winterCheckNeedsAnswer(r.state);
          setWinterAskForId(needsAnswer ? bookingId : null);
          if (needsAnswer) rememberWinterCheck(key);
          else if (r.state === "ok" || r.state === "closed") forgetWinterCheck(key);
        })
        .catch(() => {
          if (alive && asked) setWinterAskForId(bookingId);
        });
    }, delay);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [bookingId, details, st]);

  // ❄️ Погода на маршруте. Хук зовём ДО ранних return — порядок хуков должен быть постоянным.
  // Поездка завершена/отменена → предупреждать уже поздно и незачем.
  const weather = useRouteWeather(
    {
      fromLat: details?.from_lat ?? null,
      fromLng: details?.from_lng ?? null,
      toLat: details?.to_lat ?? null,
      toLng: details?.to_lng ?? null,
      fromCity: details?.from_city ?? "",
      toCity: details?.to_city ?? "",
      at: details?.depart_at ?? undefined,
    },
    Boolean(details) && st !== "done" && st !== "cancelled"
  );

  /** Записать, как договорились платить. Это не платёж — только запись для обеих сторон. */
  async function savePay() {
    const current = () => currentBookingIdRef.current === bookingId && getSessionGeneration() === sessionGeneration;
    if (payBusy || !payDraftSupported || !current()) return;
    setPayBusy(true);
    setPayNote("");
    const submittedDraft = payDraft;
    try {
      const fixedAmount = baggageFareRequested || rawDetailsRef.current?.baggage_surcharge_requested === true;
      if (fixedAmount && !payMethodChanged) {
        const verified = await syncBookingDetails(true);
        if (current()) setPayNote(verified ? appText("Запись проверена.", "Яҙма тикшерелде.")
          : appText("Не удалось проверить запись. Попробуй ещё раз.", "Яҙманы тикшереп булманы. Тағы ҡабатлап ҡара."));
        return;
      }
      const amount = fixedAmount ? undefined : payAmount.trim() ? Math.max(0, Math.round(Number(payAmount))) : null;
      const agreement = await setPayAgreement(bookingId, payMethodChanged ? payMethod : undefined, amount);
      if (!current()) return;
      setPayDraft((current) => acceptPaymentDraft(current, submittedDraft, agreement));
      lastDetailsAtRef.current = Date.now();
      setDetails((current) =>
        current
          ? { ...current, pay_method: agreement.pay_method, pay_amount: agreement.pay_amount ?? current.pay_amount }
          : current
      );
      setPayNote(appText("Записали. Вторая сторона это видит.", "Яҙҙыҡ. Икенсе яҡ быны күрә."));
    } catch (e) {
      if (!current()) return;
      if (e instanceof ApiError && e.code === "pay_method_not_accepted") await syncBookingDetails();
      if (!current()) return;
      setPayNote(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не удалось сохранить. Проверь сеть.", "Һаҡлап булманы. Селтәрҙе тикшер.")
      );
    } finally {
      setPayBusy(false);
    }
  }

  /** Водитель: «выехал / подъезжаю / завершил». Ошибку показываем текстом, экран не ломаем. */
  async function sendPhase(phase: DriverPhase) {
    if (phaseSending.current || phaseBusy) return;
    const latest = rawDetailsRef.current;
    if (phase === "arriving" && (!details || details.role !== "driver" || !latest ||
        details.meeting_version !== latest.meeting_version || latest.paused_points?.includes("pickup"))) {
      void syncBookingDetails(true);
      return;
    }
    const arrival = phase === "arriving" ? { version: details?.meeting_version ?? 0, key: createOutboxId() } : undefined;
    phaseSending.current = true;
    const generation = getSessionGeneration();
    const currentSession = () => generation === getSessionGeneration();
    const click = beginDriverClick(bookingId, details?.ride_id ?? 0, phase === "done");
    pendingDriverClick.current = click;
    setPhaseBusy(true);
    setPhaseNote("");
    try {
      const staged = phase === "done" ? await driverStages.advance(bookingId, "done") : undefined;
      if (phase !== "done") await setDriverStatus(bookingId, phase, arrival);
      if (phase === "done" && (staged?.state !== "applied" || staged.trip?.status !== "done")) {
        finishDriverClick(click, false);
        pendingDriverClick.current = null;
        if (staged?.state === "applied") void tickTrip();
        return;
      }
      if (pendingDriverClick.current !== click || !currentSession() || currentBookingIdRef.current !== bookingId) return;
      finishDriverClick(click, true);
      pendingDriverClick.current = null;
      if (!currentSession()) return;
      if (phase === "done") rideShareHandoff();
      const fresh = staged?.state === "applied" && staged.trip ? staged.trip : await fetchTripState(bookingId);
      if (!currentSession() || currentBookingIdRef.current !== bookingId) return;
      const previousStatus = tripRef.current?.status ?? detailsStatusRef.current;
      if (previousStatus === "cancelled" && fresh.status !== "cancelled") return;
      if (!acceptBoardingSnapshot(fresh)) return;
      tripRef.current = fresh;
      setTrip(fresh);
      if (fresh.role === "driver" && isTerminalBookingStatus(fresh.status)) rideShareTerminal(bookingId);
      if (fresh.status === "cancelled") applyCancelledState(fresh.cancelled_in_transit === true);
      if (phase === "done") {
        setPhaseNote(appText("Поездка завершена", "Сәфәр тамамланды"));
        const remains = await driverRideRemains(bookingId);
        if (remains === true && currentSession() && currentBookingIdRef.current === bookingId) {
          requestRidingFocus(); navigate("/driver", { replace: true });
        }
      }
    } catch (e) {
      finishDriverClick(click, false);
      pendingDriverClick.current = null;
      if (!currentSession()) return;
      if (phase !== "done" && e instanceof ApiError && e.status === 0) {
        // Трасса без связи: отметка не пропадает — уйдёт сама, когда сеть вернётся.
        try {
          await enqueue(bookingId, "driver_status", phase, arrival?.key, arrival?.version);
          if (!currentSession()) return;
          setPhaseNote(appText("Нет сети — отправим позже", "Селтәр юҡ — һуңыраҡ ебәрербеҙ"));
        } catch {
          if (currentSession()) setPhaseNote(appText("Не получилось отправить. Проверь сеть.", "Ебәреп булманы. Селтәрҙе тикшер."));
        }
      } else {
        if (e instanceof ApiError && (e.code === "meeting_point_stale" || e.code === "detour_branch_paused")) {
          void syncBookingDetails(true);
        }
        setPhaseNote(
          e instanceof ApiError && e.message
            ? e.message
            : appText("Не получилось отправить. Проверь сеть.", "Ебәреп булманы. Селтәрҙе тикшер.")
        );
      }
    } finally {
      phaseSending.current = false;
      if (currentSession()) setPhaseBusy(false);
    }
  }

  async function winterAnswerOk() {
    if (winterAnswerBusy) return;
    setWinterAnswerBusy(true);
    setWinterAnswerNote("");
    try {
      await winterCheckOk(bookingId);
      forgetWinterCheck(WINTER_ASKED_KEY(bookingId));
      setWinterAskForId(null);
    } catch {
      setWinterAskForId(bookingId);
      setWinterAnswerNote(
        appText(
          "Не удалось подтвердить ответ. Проверь связь и попробуй ещё раз.",
          "Яуапты раҫлап булманы. Бәйләнеште тикшереп, тағы ҡабатла."
        )
      );
    } finally {
      setWinterAnswerBusy(false);
    }
  }

  /**
   * Оценка в два шага: сначала звёзды, потом метки. Метки зависят от оценки —
   * «Везёт аккуратно» после двойки было бы издевательством, поэтому набор
   * пересобирается, а выбранное сбрасывается при смене звёзд.
   */
  const [myStars, setMyStars] = useState(0);
  const [myTags, setMyTags] = useState<string[]>([]);
  const [rateText, setRateText] = useState("");
  const [rateBusy, setRateBusy] = useState(false);
  const [rateNote, setRateNote] = useState("");

  function pickStars(n: number) {
    setMyStars(n);
    setMyTags([]);
  }

  function toggleTag(key: string) {
    setMyTags((prev) =>
      prev.includes(key) ? prev.filter((t) => t !== key) : prev.length >= 5 ? prev : [...prev, key]
    );
  }

  async function sendRate() {
    if (!bookingId || myStars < 1 || rateBusy) return;
    setRateBusy(true);
    setRateNote("");
    try {
      await rateBooking(bookingId, myStars, rateText.trim(), myTags);
      setRated(true);
    } catch {
      setRateNote(appText("Не получилось отправить. Проверь сеть.", "Ебәреп булманы. Селтәрҙе тикшер."));
    } finally {
      setRateBusy(false);
    }
  }

  // Отмена в пути уже была видна этой вкладке: помощь сразу, пока грузимся или без сети.
  const savedInTransitCard = savedInTransit && (
    <OfflineCancellationHelp bookingId={bookingId} />
  );
  const passengerCancellation = usePassengerCancellation({
    bookingId, enabled: details?.role !== "driver",
    status: details?.role === "passenger" && st === "confirmed" ? "confirmed" : undefined,
    onChanged: result => {
      if (result?.junctionDetails !== undefined && currentBookingIdRef.current === bookingId &&
          getSessionGeneration() === sessionGeneration) {
        detailsRequest.current += 1;
        fallbackChangeSeq.current += 1;
        setDriverLoc(null);
        if (result.junctionDetails) {
          applyBookingDetails(result.junctionDetails);
          setStatus("ready");
        } else {
          rawDetailsRef.current = null;
          setDetails(null);
          setStatus("error");
        }
      }
      if (result?.state === "applied" && result.booking?.status === "cancelled") applyCancelledState();
      refreshOwnBookings();
      void tickTrip();
      void syncBookingDetails();
    },
  });

  if (sessionGeneration !== getSessionGeneration()) return null;
  if (accessRefused || needsFreshAccess) {
    return (
      <>
        <SubHeader title={appText("Поездка", "Сәфәр")} onBack={() => navigate(-1)} />
        {status === "loading" ? <LoadingList count={2} /> : <ErrorState onRetry={() => load()} />}
      </>
    );
  }
  if (passengerCancellation.junctionProtected ||
      (passengerCancellation.junctionReadUnverified && (details?.route_detour === true || savedTrip?.status === "held"))) {
    return (
      <>
        <SubHeader title={appText("Поездка", "Сәфәр")} onBack={() => navigate(-1)} />
        {passengerCancellation.checkingCommands && <LoadingList count={2} />}
        {passengerCancellation.content}
      </>
    );
  }
  if (status === "loading" || (details && details.booking_id !== bookingId)) {
    return (
      <>
        <SubHeader title={appText("Поездка", "Сәфәр")} onBack={() => navigate(-1)} />
        {savedInTransitCard || <LoadingList count={2} />}
      </>
    );
  }
  if (status === "error" || !details) {
    return (
      <>
        <SubHeader title={appText("Поездка", "Сәфәр")} onBack={() => navigate(-1)} />
        {savedInTransitCard}
        {/* Сервер не ответил — но если поездку уже открывали, снимок брони лежит рядом.
            Сверяют машину как раз там, где связи нет: перевал, ночная трасса, обочина
            у выезда из села. Пустой экран в этот момент — худшее, что можно показать. */}
        {!savedInTransit && <OfflineTripPass key={sessionGeneration + ":" + bookingId} pass={savedTrip?.pass ?? null} />}
        {!savedInTransit && <OfflineControlCallAction bookingId={bookingId} onRefresh={() => load()} />}
        <ErrorState onRetry={() => load()} />
      </>
    );
  }

  const from =
    details.from_lat != null ? { lat: details.from_lat, lng: details.from_lng ?? 0 } : null;
  const to =
    details.to_lat != null ? { lat: details.to_lat, lng: details.to_lng ?? 0 } : null;

  const header = (
    <SubHeader
      title={`${appText("Рейс водителя", "Йөрөтөүсенең сәфәре")}: ${details.from_city} → ${details.to_city}`}
      subtitle={formatWhen(details.depart_at, ru)}
      onBack={() => navigate(-1)}
    />
  );
  const passengerStatusCard = details.role === "passenger" && trip?.role !== "driver" && (
    <PassengerTripStatus bookingId={bookingId} bookingStatus={st ?? details.status}
      forAnother={Boolean(details.traveler_name)} onChanged={applyPassengerStatus} />
  );
  const detourReport = details.role === "passenger" && detourScope?.bookingId === bookingId && (
    <AgreedDetourReport key={`${sessionGeneration}:${bookingId}:${detourScope.driverId}`} bookingId={bookingId}
      driverId={detourScope.driverId} generation={sessionGeneration} options={detourScope.options}
      onRefresh={async signal => (await tickTrip(signal)) === true} />
  );
  const passengerCrew = details.role === "passenger" && details.codriver?.name?.trim()
    ? <BookingDriverRows driverName={details.driver_name} codriver={details.codriver} />
    : null;
  const currentTrip = tripRef.current;
  const callRecovery = currentTrip?.role === "driver" && (
    <ControlCallTripRecovery bookingId={bookingId} generation={sessionGeneration} terms={currentTrip} busy={phaseBusy || driverStageBlocked}
      onRefresh={() => void tickTrip()} />
  );
  if (inTransitCancel) {
    return (
      <>
        {header}
        {callRecovery}
        <CancelledInTransitCard
          bookingId={bookingId}
          car={inTransitCar}
          plate={inTransitPlate}
          driverId={trip?.peer_id}
          driverName={details.driver_name}
          problemReportSec={trip?.problem_report_sec ?? 0}
          /* Оценка водителя после отмены в пути (решение 24.10.2026) — из деталей брони. */
          canRate={details.can_rate === true}
          myStars={details.my_stars ?? 0}
        />
        {passengerCrew && <div className="info-list">{passengerCrew}</div>}
        {detourReport}
        {passengerStatusCard}
      </>
    );
  }

  return (
    <>
      {header}
      {callRecovery}

      {!driverSegmentHidden && (details.roadway_pin && (st === "pending" || st === "confirmed" || st === "onboard")
        ? <RoadwayBookingSummary booking={details.roadway_pin} pausedPoints={details.paused_points} />
        : <BookingSegmentNote pickupStop={details.pickup_stop} dropoffStop={details.dropoff_stop}
          rideHasStops={details.ride_has_stops} from={details.from_city} to={details.to_city} pausedMeetingPoints={details.paused_points} />)}
      {details.role === "passenger" && <BookingCompositionSummary seats={details.seats}
        travelerCount={details.traveler_count} baggageSeats={details.baggage_seats} />}
      <BookingChildRestraintSummary mode={details.child_restraint_mode} status={st ?? details.status}
        request={details.child_restraint_request} confirmed={details.child_restraint_confirmed} />
      {details.role === "passenger" && details.schedule_offer && <PassengerScheduleOffer
        key={`${bookingId}:${details.schedule_offer.version}`} id={bookingId} offer={details.schedule_offer}
        onChanged={() => { void tickTrip(); void syncBookingDetails(); }} />}
      {st !== "cancelled" && completedAccess && <BookingTraveler name={details.traveler_name}
        bookedBy={details.role === "driver" ? details.passenger_name : undefined} deadline={details.travelerNameDeadline} />}

      {details.role === "driver" && <DriverStageRecovery stages={driverStages} onChanged={async () => { await tickTrip(); }} />}

      {/* ❄️ Погода на маршруте — до выезда, а не когда машина уже на трассе */}
      <WeatherWarningCard weather={weather} />

      {/* Живой баннер статуса */}
      <div className="trip-banner">
        <StatusPill status={(trip?.status ?? details.status) as BookingDetails["status"]} phase={trip?.driver_phase} arrivalVerified={trip?.arrival_verified} declined={details.declined === true} />
        {st === "pending" && (
          <span className="trip-banner__hint">
            {appText("Ждём, пока водитель подтвердит.", "Йөрөтөүсе раҫлағанды көтәбеҙ.")}
          </span>
        )}
      </div>

      {details.role === "passenger" && st === "cancelled" && <RideshareReplacement bookingId={bookingId} />}

      {/* Зимняя проверка: мягкий вопрос «Ты доехал(а)?» по расчётной ETA */}
      {winterAsk && (
        <div className="winter-check">
          <div className="winter-check__title">
            {details.traveler_name ? appText("Пассажир доехал? ❄️", "Юлсы барып еттеме? ❄️")
              : appText("Ты доехал(а)? ❄️", "Барып еттеңме? ❄️")}
          </div>
          <p className="winter-check__hint">
            {appText(
              "По нашим расчётам поездка уже могла завершиться. Отметь, что всё хорошо — и близкие будут спокойны.",
              "Иҫәпләүебеҙсә, сәфәр тамамланырға тейеш ине. Барыһы ла яҡшы тип билдәлә — яҡындарың тыныс булыр."
            )}
          </p>
          <div className="winter-check__actions">
            <button type="button" className="btn-primary" onClick={winterAnswerOk} disabled={winterAnswerBusy}>
              <IconCheck size={17} /> {details.traveler_name ? appText("Пассажир доехал ✓", "Юлсы барып етте ✓")
                : appText("Доехал ✓", "Барып еттем ✓")}
            </button>
            <button
              type="button"
              className="btn-ghost"
              onClick={() => setWinterAskForId(null)}
              disabled={winterAnswerBusy}
            >
              {appText("Ещё в пути", "Әле юлда")}
            </button>
          </div>
          {winterAnswerNote && (
            <div className="notice" role="status">
              {winterAnswerNote}
            </div>
          )}
        </div>
      )}

      {(from || to || (active && driverLoc)) && (
        <div className="home-map" style={{ marginTop: 12 }}>
          <YandexMap
            from={from}
            to={to}
            route={!!(from && to)}
            me={active ? driverLoc : null}
            height={200}
          />
        </div>
      )}

      {/* Код посадки */}
      {needsBoardingCode && visibleCode && (
        <div className="code-card">
          <div className="code-card__label">
            {appText("Код посадки", "Ултырыу коды")}
          </div>
          <div className="code-card__value">{visibleCode}</div>
          <div className="code-card__hint">
            {appText("Назови его водителю при посадке", "Ултырғанда йөрөтөүсегә әйт")}
          </div>
        </div>
      )}

      {/* Посадку отмечает водитель: пассажиру — «Водитель отметит посадку» и разбор, если что не так.
          «В пути» разбор не пропадает: отмены у пассажира нет, а не садился — путь только этот (PR174). */}
      {details.role === "passenger" && (st === "confirmed" || st === "onboard") && (
        <BoardingWait
          bookingId={bookingId}
          driverId={trip?.peer_id}
          driverName={details.driver_name}
          stage={st === "onboard" ? "marked" : "waiting"}
        />
      )}

      {/* Оплата (read-only) + контакт */}
      <div className="info-list">
        {passengerCrew ?? <CodriverName codriver={details.codriver} />}
        {st !== "cancelled" && details.role === "passenger" && contactUnlocked && details.driver_car && (
          <div className="info-row">
            <span className="info-row__k">{appText("Машина", "Машина")}</span>
            <span className="info-row__v">{[details.driver_car_color, details.driver_car].filter(Boolean).join(" ")}</span>
          </div>
        )}
        {st !== "cancelled" && details.role === "passenger" && contactUnlocked && details.driver_plate && (
          <div className="info-row">
            <span className="info-row__k">{appText("Госномер", "Дәүләт номеры")}</span>
            <span className="info-row__v">{details.driver_plate}</span>
          </div>
        )}
        {details.front_seat && (
          <div className="info-row">
            <span className="info-row__k">{appText("Место", "Урын")}</span>
            <span className="info-row__v">
              {details.role === "driver"
                ? appText("Пассажир просит переднее место", "Юлсы алғы урынды һорай")
                : appText("Переднее место", "Алғы урын")}
            </span>
          </div>
        )}
        <div className="info-row">
          <span className="info-row__k">{payTripRecord
            ? appText("Запись об оплате", "Түләү яҙмаһы")
            : appText("Оплата", "Түләү")}</span>
          <span className="info-row__v">
            {payMethodLabel(details.pay_method, ru)}
            {" · "}
            {priceLabel(details.pay_amount ?? details.price, ru)}
          </span>
        </div>
        {st !== "cancelled" && details.role === "passenger" && contactUnlocked && details.driver_phone && (
          <a className="info-row info-row--link" href={`tel:${details.driver_phone}`}>
            <span className="info-row__k">{appText("Водитель", "Йөрөтөүсе")}</span>
            <span className="info-row__v" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <IconPhone size={16} /> {appText("Позвонить", "Шылтыратыу")}
            </span>
          </a>
        )}
        {/* Водителю — звонок пассажиру после подтверждения (решение 23.10.2026); сервер отдаёт номер по
            тому же окну, что телефон водителя пассажиру. */}
        {st !== "cancelled" && details.role === "driver" && contactUnlocked && details.passenger_phone && (
          <a className="info-row info-row--link" href={`tel:${details.passenger_phone}`}>
            <span className="info-row__k">{appText("Пассажир", "Пассажир")}</span>
            <span className="info-row__v" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <IconPhone size={16} /> {appText("Позвонить", "Шылтыратыу")}
            </span>
          </a>
        )}
        {/* Едет подросток. Водителю это нужно знать ДО посадки, а не когда тот сядет
            в машину: у него другой разговор с ребёнком и другая ответственность.
            Телефон взрослого сервер отдаёт только водителю этой брони и только пока
            бронь жива — отменили, и номер закрывается. */}
        {details.minor_passenger && (
          <div className="info-row">
            <span className="info-row__k">{appText("Пассажир", "Юлсы")}</span>
            <span className="info-row__v">
              {appText("младше 18, со взрослым на связи", "18-ҙән кесе, оло кеше бәйләнештә")}
            </span>
          </div>
        )}
        {st !== "cancelled" && completedAccess && details.role === "driver" &&
          details.minor_passenger && details.minor_guardian_phone && (
          <button type="button" className="info-row info-row--link" disabled={guardianDialing}
            onClick={() => void dialGuardian()}>
            <span className="info-row__k">{appText("Взрослый", "Оло кеше")}</span>
            <span className="info-row__v" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              {details.minor_guardian_name || appText("Позвонить", "Шылтыратыу")}
              <IconPhone size={16} />
            </span>
          </button>
        )}
        {guardianDialError && details.role === "driver" && details.minor_passenger &&
          <p className="notice" role="alert">{appText("Не удалось открыть контакт. Попробуй ещё раз.",
            "Бәйләнеште асып булманы. Ҡабатлап ҡара.")}</p>}

        {details.role === "driver" && st !== "cancelled" && contactUnlocked && details.pickup && !details.roadway_pin &&
          !details.paused_points?.includes("pickup") && (
          <div className="info-row">
            <span className="info-row__k">{appText("Точка", "Нөктә")}</span>
            <span className="info-row__v">{details.pickup}</span>
          </div>
        )}
        {details.role === "passenger" && st !== "cancelled" && (["pickup", "dropoff"] as const).map((kind) => {
          if (kind === pendingFallbackKind || details.paused_points?.includes(kind)) return null;
          const pickup = kind === "pickup";
          const lat = pickup ? details.meet_lat : details.alight_lat;
          const lng = pickup ? details.meet_lng : details.alight_lng;
          if (details.roadway_pin && (lat == null || lng == null)) return null;
          const ru = pickup ? details.meet_landmark_ru : details.alight_landmark_ru;
          const ba = pickup ? details.meet_landmark_ba : details.alight_landmark_ba;
          const note = pickup ? details.meet_note : details.alight_note;
          const ownLabel = [lang === "ba" ? (ba || ru) : ru, note].filter(Boolean).join(" · ");
          const hasOwn = lat != null || Boolean(ownLabel);
          const label = ownLabel || (lat != null ? appText("Точка на карте", "Карталағы нөктә") : pickup && contactUnlocked ? details.pickup : "");
          if (!hasOwn && !label) return null;
          return <div className="info-row" key={kind}>
            <span className="info-row__k">{pickup ? appText("Место посадки", "Ултырыу урыны") : appText("Место высадки", "Төшөү урыны")}</span>
            <span className="info-row__v">
              {!details.roadway_pin && label}
              {lat != null && lng != null && <MeetingMapButton bookingId={bookingId} role="passenger"
                version={details.meeting_version ?? 0} kind={kind} lat={lat} lng={lng}
                label={appText("На карте →", "Картала →")} onChanged={() => void syncBookingDetails(true)} />}
            </span>
          </div>;
        })}

      </div>

      {details.route_detour && st === "confirmed" && details.status === "confirmed" &&
        trip?.driver_phase !== "departed" && (!trip || details.role === trip.role) &&
        <DetourFallbackOffer bookingId={bookingId} role={details.role} meetingVersion={details.meeting_version}
          onChanged={onFallbackChanged} />}
      {(!trip || details.role === trip.role) && <DriverDetourRefusal bookingId={bookingId} role={details.role}
        canCheckCurrent={details.route_detour === true && st === "confirmed" && details.status === "confirmed" &&
          trip?.driver_phase !== "departed"}
        scope={JSON.stringify([st, details.meeting_version, trip?.driver_phase])} onChanged={onDriverRefusalChanged} />}

      {/* RS-03 А/Б: своё точное место встречи — пассажир меняет/предлагает и отзывает. */}
      {details.role === "passenger" && trip?.role !== "driver" && <>
        {!details.roadway_pin && <MeetingActions key={`meeting:${sessionGeneration}:${bookingId}`}
          details={{ ...details, status: st ?? details.status }} onChanged={syncBookingDetails} />}
        {details.route_detour && (st === "confirmed" || st === "onboard") &&
          <PassengerDetourActions key={`detour:${sessionGeneration}:${bookingId}`} details={details} status={st}
            phase={trip?.driver_phase} onChanged={syncBookingDetails}
            onCancelShortfall={passengerCancellation.openShortfall} onShortfallJunction={passengerCancellation.openJunction}
            readJunctionPreview={passengerCancellation.readJunctionPreview} cancellationDisabled={passengerCancellation.disabled} />}
        {details.route_detour && st === "done" && detourKinds.map(kind =>
          <DetourOwnerAnswer key={kind} bookingId={bookingId} kind={kind} />)}
      </>}
      {details.role === "driver" && active &&
        details.paused_points?.map(kind => <SeasonalDetourNotice key={kind} kind={kind} />)}
      {details.role === "driver" && trip?.role !== "passenger" && active &&
        (details.meeting_proposal?.detour_fallback || details.meeting_proposal?.branch_paused) &&
        <DriverProposalAnswer key={`driver-meeting:${sessionGeneration}:${bookingId}`}
          b={{ ...details, status: st ?? details.status }} onDone={syncBookingDetails} />}
      {details.role === "driver" && trip?.role !== "passenger" && active &&
        <JointDetourCapActions key={`driver-joint-cap:${sessionGeneration}:${bookingId}`} bookingId={bookingId}
          role="driver" revision={JSON.stringify([st, details.meeting_version, trip?.driver_phase])}
          showFixedShares={st === "confirmed" && !trip?.driver_phase && !(trip?.onboard_at || details.onboard_at)}
          canCheckCurrent={details.route_detour === true} />}

      {active && user?.id && !baggageFareRequested && (!trip || details.role === trip.role) &&
        <DetourFareAgreement
          key={JSON.stringify([sessionGeneration, bookingId, user.id, details.role, st, details.meeting_version, details.pay_method])}
          bookingId={bookingId} userId={user.id} generation={sessionGeneration} role={details.role}
          expected={details.route_detour === true}
          beforeBoarding={st === "confirmed" && !(trip?.onboard_at || details.onboard_at)} />}

      {active && user?.id && baggageFareRequested && (!trip || details.role === trip.role) &&
        <BaggageFareAgreement key={JSON.stringify([sessionGeneration, bookingId, user.id, details.role, st, details.meeting_version, details.pay_method])}
          bookingId={bookingId} owner={{ userId: user.id, generation: sessionGeneration }} role={details.role}
          phase={st === "confirmed" && !(trip?.onboard_at || details.onboard_at) ? "confirmed" : "history"} />}

      {details.role === "passenger" && trip?.status === "onboard" && <PassengerBoardingUndo key={bookingId} bookingId={bookingId} terms={trip} onChanged={applyBoarding} />}

      {/* Чат по поездке — отдельная страница, как в мессенджерах (строка ввода внизу экрана) */}
      <TripChatCard
        bookingId={bookingId}
        myId={user?.id ?? -1}
        onOpen={() => navigate(`/trip/${bookingId}/chat`, { state: { fromTrip: true } })}
      />

      {/* Как договорились платить. Это ЗАПИСЬ, а не платёж: деньги через приложение не идут.
          Менять может любая сторона — запись видна обоим и служит опорой в споре
          «мы же договаривались о 400». Раньше на сайте её можно было только читать. */}
      {active && (
        <div className="act-card">
          <div className="act-card__title">
            <IconWallet size={18} /> {payTripRecord
              ? appText("Запись об оплате", "Түләү яҙмаһы")
              : appText("Как договорились платить", "Түләү тураһында нисек килештек")}
          </div>
          <p className="act-card__text">
            {appText(
              "Это просто запись договорённости — деньги через приложение не проходят.",
              "Был — килешеү яҙмаһы ғына, аҡса ҡушымта аша үтмәй."
            )}
          </p>
          <div className="seg active-trip-pay-methods">
            {allowedPayMethods.map((m) => (
              <button
                key={m}
                type="button"
                className={"seg__item" + (payMethod === m ? " is-active" : "")}
                onClick={() => setPayDraft((current) => ({ ...current, payMethod: m, dirty: true }))}
              >
                {m === "cash"
                  ? appText("Наличными", "Наличный менән")
                  : m === "sbp"
                    ? appText("Перевод по СБП", "СБП аша күсереү")
                    : appText("Договоримся", "Килешербеҙ")}
              </button>
            ))}
          </div>
          {!baggageFareRequested && <label className="field" style={{ marginTop: 10 }}>
            <span className="field__label">{details.route_detour
              ? appText("Сумма в записи, ₽ (необязательно)", "Яҙмалағы сумма, ₽ (мотлаҡ түгел)")
              : appText("Сумма, ₽ (необязательно)", "Сумма, ₽ (мотлаҡ түгел)")}</span>
            <input
              className="field__input"
              type="number"
              inputMode="numeric"
              min={0}
              value={payAmount}
              onChange={(e) => {
                const value = e.target.value;
                setPayDraft((current) => ({ ...current, payAmount: value, dirty: true }));
              }}
              placeholder={String(details.pay_amount ?? details.price ?? "")}
            />
          </label>}
          <button
            type="button"
            className="btn-soft"
            style={{ width: "100%", marginTop: 10 }}
            onClick={savePay}
            disabled={payBusy || !payDraftSupported}
          >
            {payBusy
              ? appText("Сохраняем…", "Һаҡлайбыҙ…")
              : baggageFareRequested && !payMethodChanged
                ? appText("Проверить запись", "Яҙманы тикшерергә")
              : payTripRecord
                ? appText("Сохранить запись", "Яҙманы һаҡларға")
                : appText("Записать договорённость", "Килешеүҙе яҙып ҡуйыу")}
          </button>
          {payNote && <p className="demand__quiet">{payNote}</p>}
        </div>
      )}

      {/* Водитель двигает статус — пассажир перестаёт гадать, едут за ним или нет */}
      {details.role === "driver" && active && (
        <div className="act-card">
          <div className="act-card__title">
            <IconCar size={18} /> {appText("Сообщить пассажиру", "Пассажирға хәбәр итеү")}
          </div>
          <p className="act-card__text">
            {appText(
              "Он увидит, что ты уже в пути, и не будет гадать.",
              "Ул һинең юлда икәнеңде күрер, уйланып торманы."
            )}
          </p>
          <div className="chips">
            <button
              type="button"
              className={"chip" + (trip?.driver_phase === "departed" ? " chip--on" : "")}
              onClick={() => sendPhase("departed")}
              disabled={phaseBusy}
            >
              {appText("Выехал", "Сыҡтым")}
            </button>
            <button
              type="button"
              className={"chip" + (trip?.driver_phase === "arriving" ? " chip--on" : "")}
              onClick={() => sendPhase("arriving")}
              disabled={phaseBusy || details.paused_points?.includes("pickup")}
            >
              {appText("Подъезжаю", "Яҡынлашам")}
            </button>
            {/* «Пассажир сел» → «Пассажир в машине» и «Отменить» в первые 5 минут. */}
            <DriverBoarding
              bookingId={bookingId}
              rideId={details.ride_id}
              status={st ?? ""}
              undoSec={trip?.boarding_undo_sec ?? 0} undoPending={trip?.boarding_undo_pending}
              variant="chip"
              onChanged={applyBoarding}
              onError={setPhaseNote}
              boardingBlocked={driverStageBlocked || details.paused_points?.includes("pickup")}
              onBoard={async () => {
                const result = await driverStages.advance(bookingId, "boarded");
                if (result?.state !== "applied") return undefined;
                const fresh = result.trip;
                if (!fresh || fresh.status !== "onboard") {
                  void tickTrip();
                  return undefined;
                }
                return { ...fresh, ok: true, boarding_undo_sec: fresh.boarding_undo_sec ?? 0 };
              }}
            >
              {/* Окно «Отменить» вышло — разбор, как в кабинете (Q4, приёмка PR174). */}
              <DriverBoardedDispute bookingId={bookingId} passengerId={trip?.peer_id} onError={setPhaseNote} />
            </DriverBoarding>
            <button
              type="button"
              className="chip"
              onClick={() => setConfirmFinish(true)}
              disabled={phaseBusy || driverStageBlocked}
            >
              {appText("Завершить поездку", "Сәфәрҙе тамамлау")}
            </button>
          </div>
          {trip?.role === "driver" && st === "confirmed" && !details.paused_points?.includes("pickup") &&
            (trip.control_call_required || trip.control_call_started || trip.control_call_review_pending) && (
            <DriverNoShow bookingId={bookingId} control={trip} noShowAt={trip.no_show_at} noShowWaitSec={trip.no_show_wait_sec}
              needsArriving={trip.no_show_needs_arriving} arrivingOpensAt={trip.arriving_opens_at} arrivingWaitSec={trip.arriving_wait_sec}
              busy={phaseBusy || driverStageBlocked} onRefresh={() => void tickTrip()}
              onArriving={() => void sendPhase("arriving")}
              onConfirm={() => void driverStages.advance(bookingId, "no_show").then(() => tickTrip())
                .catch(() => setPhaseNote(appText("Не удалось отметить неявку.", "Килмәүҙе билдәләп булманы.")))} />
          )}
          {!trip && st === "confirmed" && !details.paused_points?.includes("pickup") && (
            <OfflineControlCallAction bookingId={bookingId} onRefresh={() => void tickTrip()} />
          )}
          <ChildRestraintRefusal key={bookingId} bookingId={bookingId}
            available={trip?.role === "driver" && st === "confirmed" && trip.child_restraint_refusal_available === true}
            disabled={phaseBusy || !driverStages.ready || driverStages.busy || driverStages.pending.length > 0}
            onChanged={() => { void tickTrip(); void syncBookingDetails(true); }} onBlocked={setRestraintBlocked} />
          {phaseNote && <p className="demand__quiet">{phaseNote}</p>}
          {/* Точка для пассажира: до «Выехал» — зачем, в пути — отправка и её состояние. */}
          <DriverLocationShare bookingId={bookingId} rideId={details.ride_id} inTransit={driverInTransit(details.role, st, trip?.driver_phase)} />
        </div>
      )}

      {confirmFinish && (
        <AlertDialog
          title={appText("Завершить поездку?", "Сәфәрҙе тамамларғамы?")}
          text={appText("Подтверди, что поездка действительно закончилась.", "Сәфәр ысынлап та тамамланғанын раҫла.")}
          onClose={() => setConfirmFinish(false)}
          confirm={{
            label: appText("Да, завершить", "Эйе, тамамларға"),
            tone: "green",
            onClick: () => {
              setConfirmFinish(false);
              void sendPhase("done");
            },
          }}
          dismiss={{ label: appText("Не завершать", "Тамамламаҫҡа"), tone: "muted", onClick: () => setConfirmFinish(false) }}
        />
      )}

      {/* Попутчики вышли — дальше человек едет вдвоём с водителем.
          Не тревога и не обвинение: тихая подсказка отправить близкому ссылку.
          Именно в этот момент SOS не нажимают — боятся «поднимать шум из-за слов». */}
      {active && details.role === "passenger" && trip?.alone_with_driver && (
        <div className="act-card act-card--mint">
          <div className="act-card__title">
            <IconCar size={18} />{" "}
            {appText("Попутчики вышли — дальше едешь одна(один)", "Юлдаштар төштө — артабан яңғыҙ бараһың")}
          </div>
          <p className="act-card__text" style={{ marginBottom: 0 }}>
            {appText(
              "Можно отправить близкому ссылку — он будет видеть, где ты едешь.",
              "Яҡыныңа һылтанма ебәрергә була — ул ҡайҙа барғаныңды күреп торор."
            )}
          </p>
        </div>
      )}

      {(active || (st === "pending" && details.traveler_name)) && details.role === "passenger" && (
        <ShareTripCard bookingId={bookingId} />
      )}
      {passengerStatusCard}

      {details.role === "passenger" && st === "confirmed" && <div className="trip-cancel">
          <button type="button" className="trip-cancel__btn" onClick={passengerCancellation?.open} disabled={passengerCancellation?.disabled}>
            <IconClose size={18} /> {appText("Отменить поездку", "Сәфәрҙе кире алыу")}
          </button>
      </div>}
      {passengerCancellation?.content}

      {/* «Застряли» — ступень мягче SOS: машина не едет, но никто не в опасности.
          Зимой между сёлами это самая частая беда, а красную кнопку в такой ситуации
          люди жать стесняются — и не зовут никого вообще. */}
      {active && <RoadsideHelp target={{ kind: "booking", id: bookingId }} />}

      {/* SOS — ведёт на настоящий экран помощи. Бронь едет в адресе: по ней дежурный
          узнаёт, в какой машине человек (без неё сигнал «человеку плохо» без адреса). */}
      {active && (
        <button type="button" className="sos-btn" onClick={() => navigate(sosPath(bookingId))}>
          <IconWarn size={16} /> {details.role === "passenger" && details.traveler_name
            ? appText("SOS — помощь пассажиру", "SOS — юлсыға ярҙам")
            : appText("SOS — нужна помощь", "SOS — ярҙам")}
        </button>
      )}

      {/* Оценка при завершении */}
      {st === "done" && details.booking_id === bookingId && user?.id && (
        <NotificationRating key={bookingId} bookingId={bookingId} userId={user.id} generation={sessionGeneration}
          onRated={() => setRated(true)} onEdit={() => setRated(false)} />
      )}
      {st === "done" && !rated && (
        <div className="rate-card">
          <div className="rate-card__title">
            {appText("Как прошла поездка?", "Сәфәр нисек үтте?")}
          </div>
          <div className="rate-stars">
            {[1, 2, 3, 4, 5].map((n) => (
              <button
                key={n}
                type="button"
                className={"rate-star" + (n <= myStars ? " is-on" : "")}
                onClick={() => pickStars(n)}
                aria-label={appText(`${n} ${pluralRu(n, "звезда", "звезды", "звёзд")}`, `${n} йондоҙ`)}
              >
                <IconStar size={34} />
              </button>
            ))}
          </div>

          {/* Метки — один тап вместо сочинения. Развёрнутый отзыв пишут единицы,
              а метку ставит почти каждый: из них и складывается портрет человека. */}
          {myStars > 0 && (
            <>
              <div className="chips rate-tags">
                {ratingTags(myStars, details.role === "passenger").map((t) => (
                  <button
                    key={t.key}
                    type="button"
                    className={"chip" + (myTags.includes(t.key) ? " chip--on" : "")}
                    onClick={() => toggleTag(t.key)}
                  >
                    {ru ? t.ru : t.ba}
                  </button>
                ))}
              </div>

              <label className="field" style={{ marginTop: 10 }}>
                <span className="field__label">
                  {appText("Пара слов о поездке (необязательно)", "Сәфәр хаҡында бер-ике һүҙ (мотлаҡ түгел)")}
                </span>
                <input
                  className="field__input"
                  value={rateText}
                  maxLength={500}
                  onChange={(e) => setRateText(e.target.value)}
                />
              </label>

              <button type="button" className="btn-primary" style={{ marginTop: 10 }} onClick={() => void sendRate()} disabled={rateBusy}>
                {rateBusy ? appText("Отправляем…", "Ебәрәбеҙ…") : appText("Отправить оценку", "Баһаны ебәрергә")}
              </button>
              {rateNote && <div className="consents__status error" role="alert">{rateNote}</div>}
            </>
          )}
        </div>
      )}
      {st === "done" && rated && (
        <div className="consents__status ok" style={{ marginTop: 14 }}>
          {appText("Спасибо за оценку! 🌿", "Баһаң өсөн рәхмәт! 🌿")}
        </div>
      )}
      {st === "done" && (
        <button
          type="button"
          className="btn-soft"
          style={{ marginTop: 12 }}
          onClick={() => navigate(`/receipt/${bookingId}`)}
        >
          {appText("Квитанция поездки", "Сәфәр квитанцияһы")}
        </button>
      )}
      {detourReport}
      {/* После поездки — «Сообщить о проблеме», пока сервер держит окно (6 часов, приёмка PR174):
          водитель мог отметить не того и сразу закрыть поездку. */}
      {st === "done" && details.role === "passenger" && (trip?.problem_report_sec ?? 0) > 0 && (
        <BoardingWait bookingId={bookingId} driverId={trip?.peer_id} driverName={details.driver_name} stage="after" />
      )}
      {st === "cancelled" && details.role === "passenger" && Boolean(details.overbooking_report_driver_id) && (
        <BoardingWait bookingId={bookingId} driverId={details.overbooking_report_driver_id ?? undefined}
          driverName={details.driver_name} stage="cancelled" />
      )}

    </>
  );
}
