import { rideDriverRating } from "../utils/rideDriverRating";
// ================================================================
//  Нижняя шторка с деталями поездки + бронирование.
//  Открывается тапом по поездке на витрине (Home). Гость → на вход.
//  Бронь: сохранённая команда → pending открывает /booking/{id}, иначе /trip/{id}.
//  «Закрыть», затемнение и Esc уводят шторку вниз (useSheetExit); бронь и «Открыть поездку»
//  закрывают её сразу — их движение — переход на экран поездки, ждать нечего.
// ================================================================
import { useEffect, useRef, useState } from "react";
import { getFeatures, useFeatures } from "../features";
import { isRideCategoryOpen } from "../featureRules";
import ComingSoon from "./ComingSoon";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { useOwnBooking, useRefreshOwnBookings } from "../booking/OwnBookingsProvider";
import type { BookingRow, ChildRestraintCount, CreateBookingInput, MeetingPointInput, PayMethod } from "../api/bookings";
import { MAX_BAGGAGE_SURCHARGE_RUBLES, readBaggageSurchargeCapability } from "../api/baggageFareAgreement";
import { BookingCommandProblem, CHILD_RESTRAINT_BOOKING_UNAVAILABLE, bookingCommandOwner, createBooking,
  createRoadwayBooking, fetchChildRestraintCapability, readBookingCommand, reconcileBookingCommand,
  restorePublicBookingInput, restoreRoadwayBookingInput, type BookingCommand } from "../api/bookingCommands";
import { readRoadwayCapability, type RoadwayBookingInput, type RoadwayQuote } from "../api/roadwayPin";
import { BOOKING_TRAVELER_DETOUR_UNAVAILABLE, bookingRefusalMessage } from "../utils/bookingCommandLabels";
import { BOOKING_TRAVELER_COUNT_UNAVAILABLE } from "../utils/bookingComposition";
import { rememberGuestBookingDraft, type GuestBookingOptions, type GuestBookingSelection } from "../utils/guestBookingDraft";
import { track } from "../analytics";
import type { Ride } from "../api/rides";
import { fetchRide } from "../api/rides";
import { formatWhen, payMethodLabel, pluralRu, priceLabel, rideshareFareLabel } from "../utils/format";
import { IconArrow, IconCheck } from "./Icons";
import { YuStar, YuWomenOnly, YuLuggage, YuChildSeat } from "./BrandIcons";
import { FrontSeatChoice, SeatBadges } from "./SeatOptions";
import { useSheetExit } from "./useSheetExit";
import { isBookingTimingValid, useRideBookingMode } from "./useRideBookingMode";
import { frontSeatState } from "../utils/seatOptions";
import { initialSegment, keepDropoffAfterPickup, routePlaces, segmentReady, withoutRideMatch, seatsOnSpan, segmentPriceRub } from "../utils/pickupStops";
import { DropoffStopChoice, PickupStopChoice, BookingSegmentNote } from "./PickupStopChoice";
import { MeetingPointPicker } from "./MeetingPointPicker";
import { RoadwayBookingSummary, RoadwayPinChoice } from "./RoadwayPinChoice";
import { BookingScamTip, BookingTerms } from "./BookingTerms";
import { BookingCompositionChoice, BookingCompositionSummary } from "./BookingComposition";
import { BaggageFareRows } from "./BaggageFareAgreement";
import { BookingChildRestraintChoice, BookingChildRestraintSummary, childRestraintUnavailable, EMPTY_CHILD_RESTRAINT_COUNT, type ChildRestraintChoice } from "./BookingChildRestraint";
import { validChildRestraintCount, validChildRestraintSelection } from "../utils/childRestraint";
import RideCloseBoardingAction from "./RideCloseBoardingAction";
import RideSeatReviewAction from "./RideSeatReviewAction";
import CodriverName from "./CodriverName";
import { loadFilters } from "../filterPrefs";

export default function RideSheet({
  ride,
  onClose,
  initialSelection,
  initialSeats,
  initialGuestOptions,
  initialRouteChanged = false,
}: {
  ride: Ride;
  onClose: () => void;
  initialSelection?: GuestBookingSelection | null;
  initialSeats?: number;
  initialGuestOptions?: GuestBookingOptions;
  initialRouteChanged?: boolean;
}) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const { isAuthed, status: authStatus, user } = useAuth();
  const features = useFeatures();
  const parcelCategory = ride.category === "parcel" || ride.category === "cargo";
  const ownBooking = useOwnBooking(ride.id);
  const newBookingOpen = isRideCategoryOpen(ride.category, features);
  const refreshOwnBookings = useRefreshOwnBookings();
  const ownerGeneration = getSessionGeneration();
  const [busy, setBusy] = useState(false);
  const bookingInFlight = useRef(false);
  const dialogRef = useRef<HTMLDivElement>(null);
  // Фокус — на саму шторку (useSheetExit): читалка называет «Поездка», Esc и Tab работают в ней. Раньше фокус
  // ставился на «Закрыть», и тот же Enter, которым открыли поездку с карточки, сразу её закрывал.
  // Пока бронь в пути, Esc шторку не трогает.
  const exit = useSheetExit(onClose, dialogRef, { canClose: () => !bookingInFlight.current });
  const [error, setError] = useState<string | null>(null);
  const [command, setCommand] = useState<BookingCommand>();
  const [originalRequest, setOriginalRequest] = useState<{ key: string; input: CreateBookingInput; generation: string } | null>(null);
  const [recoveredBooking, setRecoveredBooking] = useState<BookingRow | null>(null);
  const [conflictBookingId, setConflictBookingId] = useState<number>();
  const [restoringCommand, setRestoringCommand] = useState(false);
  const [roadwayCapability, setRoadwayCapability] = useState("");
  const [roadwayMode, setRoadwayMode] = useState(false);
  const [roadwayQuote, setRoadwayQuote] = useState<RoadwayQuote | null>(null);
  const [roadwayConsent, setRoadwayConsent] = useState<string | null>(null);
  const [roadwayReview, setRoadwayReview] = useState(0);
  const [roadwayRetry, setRoadwayRetry] = useState<RoadwayBookingInput>();
  const owner = isAuthed ? bookingCommandOwner(user, ownerGeneration) : null;
  const unresolved = command?.state === "unknown";
  const retryInput = unresolved && isAuthed && originalRequest?.key === command.key &&
    originalRequest.generation === ownerGeneration && originalRequest.input.ride_id === ride.id
    ? originalRequest.input : null;
  const canRebook = recoveredBooking?.status === "cancelled" && !ownBooking;

  // Открыли карточку поездки — заинтересовался конкретной поездкой.
  useEffect(() => {
    track("open_ride", { category: ride.category ?? "regular" });
  }, [ride.category]);

  const [minor, setMinor] = useState(initialGuestOptions?.minor ?? false);
  const [minorAccompanied, setMinorAccompanied] = useState(
    initialGuestOptions?.minor === true && initialSelection?.minorAccompanied === true && !initialRouteChanged,
  );
  const [forAnother, setForAnother] = useState(initialGuestOptions?.forAnother ?? false);
  const [travelerName, setTravelerName] = useState("");
  const [guardName, setGuardName] = useState("");
  const [guardPhone, setGuardPhone] = useState("");
  /** «Хочу переднее место»: одно на машину, гонку двух нажатий разводит сервер. */
  const [frontSeat, setFrontSeat] = useState(initialGuestOptions?.frontSeat ?? false);
  const acceptedSelection = initialSelection && segmentReady(ride, initialSelection.pickupStop, initialSelection.dropoffStop) ? initialSelection : null;
  const [seats, setSeats] = useState(() => acceptedSelection?.seats ?? initialSeats ?? loadFilters()?.seats ?? 1);
  const [pickupStop, setPickupStop] = useState<string | null>(() => acceptedSelection?.pickupStop ?? initialSegment(ride).pickup);
  const [dropoffStop, setDropoffStop] = useState<string | null>(() => acceptedSelection?.dropoffStop ?? initialSegment(ride).dropoff);
  // RS-03 А: точное место встречи/высадки по желанию — сервер проверяет радиус от места.
  const [meetPickup, setMeetPickup] = useState<MeetingPointInput | null>(acceptedSelection?.meeting ?? null);
  const [meetDropoff, setMeetDropoff] = useState<MeetingPointInput | null>(acceptedSelection?.alighting ?? null);
  const selectionOwner = useRef(`${ownerGeneration}:${ride.id}`);
  const mounted = useRef(true);
  const bookingAbort = useRef<AbortController | null>(null);
  const [reviewedRoute, setReviewedRoute] = useState(() => initialRouteChanged ? null : JSON.stringify(routePlaces(ride)));
  // RS-02 А/Б: условия обновились после 409 (цена/места изменились) — показываем и шлём свежие.
  const [freshRide, setFreshRide] = useState<Ride | null>(null);
  const [selectedPayMethod, setPayMethod] = useState<PayMethod>(
    initialSelection?.payMethod ?? initialGuestOptions?.payMethod ?? "negotiate",
  );
  const [payAmount, setPayAmount] = useState("");
  const [payMethodsStatus, setPayMethodsStatus] = useState<"ready" | "loading" | "error">("ready");
  const hasBookingTiming = typeof ride.requires_manual_confirmation === "boolean";
  const needsFreshTerms = hasBookingTiming || features.rideshare_codriver ||
    ride.codriver != null || ride.codriver_crew_version != null;
  const [bookingModeStatus, setBookingModeStatus] = useState<"ready" | "loading" | "error">(needsFreshTerms ? "loading" : "ready");
  const modeRead = useRef(0);
  const [largeBaggage, setLargeBaggage] = useState(acceptedSelection?.largeBaggage ?? initialGuestOptions?.largeBaggage ?? false);
  const [baggageSeats, setBaggageSeats] = useState(acceptedSelection?.baggageSeats ?? initialGuestOptions?.baggageSeats ?? 0);
  const [surchargeCapability, setSurchargeCapability] = useState<{
    scope: string; state: "loading" | "available" | "unavailable" | "error";
  }>();
  const [retrySurchargeCapability, setRetrySurchargeCapability] = useState(0);
  const [useSurcharge, setUseSurcharge] = useState(false);
  const [surchargeInput, setSurchargeInput] = useState("");
  const [surchargeConsent, setSurchargeConsent] = useState<string | null>(null);
  const [compositionDenied, setCompositionDenied] = useState(false);
  const [routeDetour, setRouteDetour] = useState(initialGuestOptions?.routeDetour ?? false);
  const [boardingAssistance, setBoardingAssistance] = useState(acceptedSelection?.boardingAssistance ?? initialGuestOptions?.boardingAssistance ?? false);
  const [childRestraintMode, setChildRestraintMode] = useState<ChildRestraintChoice | undefined>(
    acceptedSelection?.childRestraintMode ?? initialGuestOptions?.childRestraintMode,
  );
  const [childRestraintRequest, setChildRestraintRequest] = useState<ChildRestraintCount>(
    acceptedSelection?.childRestraintRequest ?? initialGuestOptions?.childRestraintRequest ?? EMPTY_CHILD_RESTRAINT_COUNT,
  );
  const [childRestraintAttempt, setChildRestraintAttempt] = useState(0);
  const [childRestraintResult, setChildRestraintResult] = useState<{
    key: string; status: "on" | "off" | "error"; driver?: boolean;
  }>();
  const eff = freshRide ?? ride;
  const freshTermsPending = needsFreshTerms && freshRide === null && bookingModeStatus === "ready";
  const expectedCodriverVersion = eff.codriver?.name?.trim() && typeof eff.codriver_crew_version === "number" &&
    Number.isSafeInteger(eff.codriver_crew_version) && eff.codriver_crew_version >= 0
    ? eff.codriver_crew_version : undefined;
  const crewTermsMissing = (eff.codriver != null || eff.codriver_crew_version != null) && expectedCodriverVersion === undefined;
  const personalBookingReview = Boolean(eff.direct_booking_policy_v52 &&
    (largeBaggage || routeDetour || boardingAssistance || minor || forAnother || childRestraintMode === "driver"));
  const { mode: bookingMode, readMode } = useRideBookingMode(eff, personalBookingReview);
  const checkChildRestraint = !parcelCategory && eff.direct_booking_policy_v52 === true &&
    newBookingOpen && !ownBooking && user?.id !== eff.driver_id;
  const childRestraintKey = `${ownerGeneration}:${ride.id}:${childRestraintAttempt}`;
  const childRestraintStatus = !checkChildRestraint ? "off"
    : childRestraintResult?.key === childRestraintKey ? childRestraintResult.status : "loading";
  const childRestraintVersionAvailable = eff.terms_version !== undefined &&
    Number.isSafeInteger(eff.terms_version) && eff.terms_version >= 0;
  const compositionAvailable = !parcelCategory && !forAnother && eff.direct_booking_policy_v52 === true &&
    eff.traveler_count_available === true && !compositionDenied;
  const maxChildRestraints = compositionAvailable ? seats - baggageSeats : 1;
  const stock = eff.child_restraint_stock;
  const driverStock = childRestraintStatus === "on" && childRestraintResult?.driver === true &&
    validChildRestraintCount(stock) && stock.seats + stock.boosters > 0 ? stock : undefined;
  const childRestraintRequestInvalid = childRestraintMode === "driver" && (!driverStock ||
    !validChildRestraintSelection("driver", childRestraintRequest, maxChildRestraints) ||
    childRestraintRequest.seats > driverStock.seats || childRestraintRequest.boosters > driverStock.boosters);
  const surchargeRestraintConflict = useSurcharge && (childRestraintMode === "own" || childRestraintMode === "driver");
  const childRestraintBlocked = childRestraintMode === "mixed" || surchargeRestraintConflict || childRestraintStatus === "loading" || childRestraintStatus === "error" ||
    (childRestraintStatus === "on" && (!childRestraintMode || !childRestraintVersionAvailable || childRestraintRequestInvalid)) ||
    (childRestraintStatus === "off" && childRestraintMode !== undefined);
  const blockedComposition = !compositionAvailable && baggageSeats > 0;
  const minorNeedsComposition = !compositionAvailable && !useSurcharge && !!eff.direct_booking_policy_v52 && largeBaggage;
  const passengerSeats = seats - baggageSeats;
  const minorNeedsAdultSeat = childRestraintMode === "driver" &&
    childRestraintRequest.seats + childRestraintRequest.boosters >= passengerSeats;
  const minorSeatsReady = passengerSeats >= 2 && !minorNeedsComposition && !minorNeedsAdultSeat;
  const minorAccompanimentBlocked = minor && (!minorSeatsReady || !minorAccompanied ||
    (isAuthed && (!guardName.trim() || !guardPhone.trim())));
  const compositionWarning = bookingRefusalMessage(appText, BOOKING_TRAVELER_COUNT_UNAVAILABLE);
  const driverPayMethods = eff.driver_pay_methods;
  const payMethods: readonly PayMethod[] = [...(driverPayMethods?.length ? driverPayMethods : ["cash", "sbp"] as const), "negotiate"];
  const payMethod = payMethods.includes(selectedPayMethod) ? selectedPayMethod : "negotiate";
  const route = JSON.stringify(routePlaces(eff));
  const routeReviewRequired = reviewedRoute !== route;
  const pickupReady = segmentReady(eff, pickupStop, dropoffStop);
  const frontSeatConflict = frontSeat && frontSeatState(eff) !== "free";
  const minorConflict = minor && eff.no_minors === true;
  const travelerConflict = forAnother && eff.women_only === true;
  const travelerDetourConflict = !parcelCategory && !ownBooking && (!recoveredBooking || canRebook) && forAnother && routeDetour;
  const choiceConflict = frontSeatConflict || minorConflict || travelerConflict;
  const canRetry = command?.withRoadwayPin ? roadwayRetry !== undefined
    : !(command?.forAnother || command?.boardingAssistance || command?.withTravelerCount ||
        command?.withBaggageSurcharge || command?.childRestraintMode !== undefined) || retryInput !== null;
  const roadwayForm = roadwayMode && !ownBooking && !unresolved && (!recoveredBooking || canRebook);
  const roadwayPending = unresolved && command?.withRoadwayPin === true;
  const roadwayScope = JSON.stringify([owner?.namespace, ownerGeneration, ride.id]);
  const canLookUpRoadway = !!owner && owner.userId !== ride.driver_id && !parcelCategory && newBookingOpen;
  const roadwayIncompatible = Boolean(minor || forAnother || largeBaggage || baggageSeats > 0 ||
    routeDetour || boardingAssistance || useSurcharge || payAmount ||
    (childRestraintMode !== undefined && childRestraintMode !== "not_needed") ||
    meetPickup && !meetPickup.clear || meetDropoff && !meetDropoff.clear);
  const roadwayInput: RoadwayBookingInput | null = roadwayForm && roadwayQuote &&
    roadwayQuote.ride_terms_version === eff.terms_version ? {
      ride_id: ride.id, seats,
      catalog_version: roadwayQuote.catalog_version, ride_terms_version: roadwayQuote.ride_terms_version,
      pickup_id: roadwayQuote.pickup.id, dropoff_id: roadwayQuote.dropoff.id,
      expected_price_rub: roadwayQuote.price_rub,
      ...(bookingMode && { expected_booking_mode: bookingMode }),
      ...(expectedCodriverVersion !== undefined && { expected_codriver_version: expectedCodriverVersion }),
      ...(payMethod !== "negotiate" && { pay_method: payMethod }),
      ...(frontSeat && { front_seat: true }),
    } : null;
  const roadwayTerms = roadwayInput ? JSON.stringify(roadwayInput) : null;
  const roadwayAccepted = roadwayTerms !== null && roadwayConsent === roadwayTerms;
  const available = eff.boarding_closed ? 0 : roadwayForm
    ? Math.min(roadwayQuote?.available_seats ?? Math.max(eff.seats_left, ...(eff.seats_by_leg ?? [])), 8)
    : (seatsOnSpan(eff, pickupStop, dropoffStop) ?? eff.seats_left);
  const showBookingTerms = !parcelCategory && !ownBooking && !unresolved && !conflictBookingId &&
    (!recoveredBooking || canRebook) && available > 0;
  const perSeat = segmentPriceRub(eff, pickupStop, dropoffStop) ?? eff.price;
  const canCheckSurcharge = compositionAvailable && !!owner && !boardingAssistance && Number.isSafeInteger(perSeat) && perSeat > 0;
  const surchargeScope = JSON.stringify([ownerGeneration, owner?.userId, ride.id]);
  const surchargeCapabilityState = surchargeCapability?.scope === surchargeScope ? surchargeCapability.state : undefined;
  const surchargeAvailable = canCheckSurcharge && surchargeCapabilityState === "available";
  const surchargeRubles = Number(surchargeInput);
  const validSurcharge = /^\d{1,6}$/.test(surchargeInput) && surchargeRubles > 0 &&
    surchargeRubles <= MAX_BAGGAGE_SURCHARGE_RUBLES;
  const surchargeTerms = useSurcharge && validSurcharge ? JSON.stringify([
    ownerGeneration, ride.id, eff.terms_version, expectedCodriverVersion, pickupStop, dropoffStop,
    meetPickup, meetDropoff, perSeat, seats, surchargeRubles, routeDetour, payMethod,
  ]) : null;
  const surchargeAccepted = surchargeTerms !== null && surchargeConsent === surchargeTerms;
  const surchargeBlocked = useSurcharge && (!surchargeAvailable || !largeBaggage || !validSurcharge ||
    !surchargeAccepted || bookingMode !== "manual" || !Number.isSafeInteger(eff.terms_version) || (eff.terms_version ?? -1) < 0);
  const surchargeReview = useSurcharge ? JSON.stringify([surchargeTerms, surchargeBlocked]) : null;
  const currentSurchargeReview = useRef(surchargeReview);
  currentSurchargeReview.current = surchargeReview;

  useEffect(() => {
    setSurchargeConsent(current => current === surchargeTerms ? current : null);
  }, [surchargeTerms]);

  useEffect(() => {
    if (!owner || !canLookUpRoadway) return;
    const controller = new AbortController();
    void readRoadwayCapability(owner, controller.signal).then(available => {
      if (!controller.signal.aborted && ownerGeneration === getSessionGeneration()) {
        setRoadwayCapability(available ? roadwayScope : "");
      }
    }).catch(() => { /* Ordinary booking is available without a capability read. */ });
    return () => controller.abort();
  }, [roadwayScope, canLookUpRoadway]);

  useEffect(() => {
    setRoadwayConsent(current => current === roadwayTerms ? current : null);
  }, [roadwayTerms]);

  useEffect(() => {
    if (!owner || !largeBaggage || !canCheckSurcharge) return;
    const controller = new AbortController();
    setSurchargeCapability({ scope: surchargeScope, state: "loading" });
    void readBaggageSurchargeCapability(owner, controller.signal).then(supported => {
      if (!controller.signal.aborted) setSurchargeCapability({ scope: surchargeScope, state: supported ? "available" : "unavailable" });
    }).catch(() => {
      if (!controller.signal.aborted) setSurchargeCapability({ scope: surchargeScope, state: "error" });
    });
    return () => controller.abort();
  }, [surchargeScope, largeBaggage, canCheckSurcharge, retrySurchargeCapability]);

  useEffect(() => {
    mounted.current = true;
    const key = `${ownerGeneration}:${ride.id}`;
    if (selectionOwner.current !== key) {
      const sameOwner = selectionOwner.current.slice(0, selectionOwner.current.lastIndexOf(":")) === ownerGeneration;
      selectionOwner.current = key;
      const segment = initialSegment(withoutRideMatch(ride));
      setPickupStop(segment.pickup); setDropoffStop(segment.dropoff);
      bookingInFlight.current = false; setBusy(false);
      setMinor(false); setMinorAccompanied(false); setGuardName(""); setGuardPhone(""); setFrontSeat(false); setError(null);
      setForAnother(false); setTravelerName(""); setConflictBookingId(undefined);
      setLargeBaggage(false); setRouteDetour(false);
      setBaggageSeats(0); setCompositionDenied(false);
      setUseSurcharge(false); setSurchargeInput(""); setSurchargeConsent(null);
      setBoardingAssistance(false); setChildRestraintMode(undefined); setChildRestraintRequest(EMPTY_CHILD_RESTRAINT_COUNT);
      setSeats((sameOwner ? initialSeats : undefined) ?? loadFilters()?.seats ?? 1);
      setMeetPickup(null); setMeetDropoff(null); setFreshRide(null);
      setPayMethod("negotiate"); setPayAmount(""); setPayMethodsStatus("ready");
      setBookingModeStatus(needsFreshTerms ? "loading" : "ready");
      setReviewedRoute(JSON.stringify(routePlaces(ride)));
      setCommand(undefined); setRecoveredBooking(null); setRestoringCommand(false);
      setOriginalRequest(null);
      setRoadwayMode(false); setRoadwayQuote(null); setRoadwayConsent(null); setRoadwayRetry(undefined);
    }
    return () => { mounted.current = false; bookingAbort.current?.abort(); };
  }, [ownerGeneration, ride.id]);
  useEffect(() => {
    if (!checkChildRestraint) return;
    const controller = new AbortController();
    const update = (status: "on" | "off" | "error", driver = false) => {
      if (!controller.signal.aborted && ownerGeneration === getSessionGeneration()) {
        setChildRestraintResult({ key: childRestraintKey, status, driver });
      }
    };
    void fetchChildRestraintCapability(controller.signal).then(
      ({ enabled, driver }) => update(enabled ? "on" : "off", driver),
      () => update("error"),
    );
    return () => controller.abort();
  }, [checkChildRestraint, childRestraintKey, ownerGeneration]);
  useEffect(() => {
    if (!owner) return;
    const ac = new AbortController();
    const currentOwner = () => !ac.signal.aborted && mounted.current && ownerGeneration === getSessionGeneration();
    const active = () => currentOwner() && !bookingInFlight.current;
    setRestoringCommand(true);
    void readBookingCommand(owner, ride.id).then(async value => {
      if (!active() || !value) return;
      if (value.state === "unknown") {
        if (value.withRoadwayPin) {
          const input = await restoreRoadwayBookingInput(value).catch(() => undefined);
          if (!active()) return;
          setRoadwayRetry(input);
        } else {
          const input = await restorePublicBookingInput(value).catch(() => undefined);
          if (!active()) return;
          if (value.childRestraintMode !== undefined) setChildRestraintMode(value.childRestraintMode);
          if (validChildRestraintCount(value.childRestraintRequest)) setChildRestraintRequest(value.childRestraintRequest);
          if (input) setOriginalRequest(current => current ?? { key: value.key, input, generation: ownerGeneration });
        }
      }
      setCommand(current => current ?? value);
      if (value.state === "closed_no_effect") return;
      const result = await reconcileBookingCommand(owner, value, false, ac.signal);
      if (!active() || result.state === "unseen") return;
      const state = result.state;
      setCommand(current => current?.key === value.key ? { ...value, state } : current);
      setOriginalRequest(current => current?.key === value.key ? null : current);
      setRoadwayRetry(undefined);
      if (result.booking) setRecoveredBooking(result.booking);
      else if (result.state === "applied") setError(commandMessage("gone"));
      else if (result.state === "rejected") {
        setConflictBookingId(result.conflictBookingId);
        setError(result.code === CHILD_RESTRAINT_BOOKING_UNAVAILABLE
          ? childRestraintUnavailable(appText) : bookingRefusalMessage(appText, result.code));
        updateRideTerms(result.code, ac.signal);
      }
    }).catch(() => {}).finally(() => { if (currentOwner()) setRestoringCommand(false); });
    return () => ac.abort();
  }, [owner?.namespace, ownerGeneration, ride.id]);
  // Свободных мест стало меньше выбранного (смена участка, поездку обновили) — НЕ срезаем молча
  // (RS-02 В): отправка блокируется, человек сам жмёт «Уменьшить до K» или выбирает другую поездку.

  function openBooking(booking: BookingRow) {
    refreshOwnBookings();
    onClose();
    navigate(`${booking.status === "pending" ? "/booking" : "/trip"}/${booking.id}`);
  }

  function reviewRoadwayAgain() {
    setRoadwayQuote(null);
    setRoadwayConsent(null);
    setRoadwayReview(current => current + 1);
  }

  useEffect(() => {
    if (!newBookingOpen || ownBooking || unresolved || !needsFreshTerms) return;
    const controller = new AbortController();
    const refreshMode = () => {
      if (document.visibilityState !== "visible" || !mounted.current || bookingInFlight.current) return;
      const attempt = ++modeRead.current;
      const current = () => modeRead.current === attempt && mounted.current && !controller.signal.aborted &&
        ownerGeneration === getSessionGeneration() && selectionOwner.current === ownerGeneration + ":" + ride.id;
      setBookingModeStatus("loading");
      void fetchRide(ride.id, controller.signal).then(fresh => {
        if (!current()) return;
        if (hasBookingTiming && !isBookingTimingValid(fresh)) {
          setBookingModeStatus("error");
          return;
        }
        setFreshRide(fresh);
        setBookingModeStatus("ready");
      }).catch(() => { if (current()) setBookingModeStatus("error"); });
    };
    refreshMode();
    document.addEventListener("visibilitychange", refreshMode);
    return () => {
      controller.abort();
      document.removeEventListener("visibilitychange", refreshMode);
    };
  }, [newBookingOpen, ownBooking, ownerGeneration, ride.id, hasBookingTiming, needsFreshTerms, unresolved]);

  function updateRideTerms(code?: string | null, signal?: AbortSignal) {
    if (code === "booking_minor_accompaniment_required" || code === "booking_traveler_no_minors") {
      setMinorAccompanied(false);
    }
    if (code === BOOKING_TRAVELER_COUNT_UNAVAILABLE) {
      setCompositionDenied(true);
      return;
    }
    const paymentChanged = code === "pay_method_not_accepted";
    const termsChanged = ["booking_mode_changed", "ride_terms_changed", "codriver_confirmation_required",
      "codriver_booking_unavailable", "roadway_pin_terms_changed", "roadway_pin_price_changed",
      "roadway_pin_boarding_closed"].includes(code ?? "");
    const modeAttempt = termsChanged ? ++modeRead.current : undefined;
    if (!["pay_method_not_accepted", "price_changed", "ride_terms_changed", "seats_not_enough", "front_seat_taken", "booking_traveler_women_only",
      "booking_traveler_no_minors", "ride_boarding_closed", "child_restraint_stock_unavailable",
      "child_restraint_capacity_taken"].includes(code ?? "") && !termsChanged) return;
    const active = () => mounted.current && !signal?.aborted && ownerGeneration === getSessionGeneration() &&
      selectionOwner.current === `${ownerGeneration}:${ride.id}`;
    if (paymentChanged) setPayMethodsStatus("loading");
    if (termsChanged) setBookingModeStatus("loading");
    void fetchRide(ride.id, signal).then(fresh => {
      if (!active() || (termsChanged && modeRead.current !== modeAttempt)) return;
      if (termsChanged && hasBookingTiming && !isBookingTimingValid(fresh)) {
        setBookingModeStatus("error");
        return;
      }
      setFreshRide(fresh);
      if (termsChanged) setBookingModeStatus("ready");
      if (paymentChanged) {
        setPayMethod("negotiate");
        setPayMethodsStatus("ready");
      }
    }).catch(() => {
      if (termsChanged && active() && modeRead.current === modeAttempt) setBookingModeStatus("error");
      if (paymentChanged && active()) setPayMethodsStatus("error");
    });
  }

  function updateSeats(value: number) {
    setSeats(value);
    setBaggageSeats(current => Math.min(current, value - 1));
    setError(null);
  }

  function commandMessage(kind: BookingCommandProblem["kind"]) {
    switch (kind) {
      case "storage": return appText("Не удалось сохранить запрос на этом устройстве. Попробуй снова.",
        "Был ҡоролмала һорауҙы һаҡлап булманы. Ҡабатлап ҡара.");
      case "full": return appText("Слишком много незавершённых запросов. Сначала проверь предыдущие.",
        "Тамамланмаған һорауҙар күп. Тәүҙә алдағыларын тикшер.");
      case "changed": return appText("Данные изменились. Сначала проверь или закрой предыдущий запрос.",
        "Мәғлүмәт үҙгәрҙе. Тәүҙә алдағы һорауҙы тикшер йәки яп.");
      case "expired": return appText("Срок повтора истёк или время на устройстве изменилось. Проверь или закрой запрос.",
        "Ҡабатлау ваҡыты үтте йәки ҡоролмала ваҡыт үҙгәрҙе. Һорауҙы тикшер йәки яп.");
      case "gone": return appText("Результат бронирования больше недоступен.", "Бронлау һөҙөмтәһе бүтән асыҡ түгел.");
      case "closed": return appText("Запрос закрыт. Бронь по нему не создана.", "Һорау ябылды. Уның буйынса бронь яһалманы.");
      case "rejected": return bookingRefusalMessage(appText);
      case "unsupported": return useSurcharge || command?.withBaggageSurcharge
        ? appText("Заявка с доплатой сейчас недоступна.", "Өҫтәмә хаҡлы заявка әлегә мөмкин түгел.")
        : boardingAssistance || command?.boardingAssistance
        ? appText("Просьба о помощи при посадке сейчас недоступна.", "Ултырыуҙа ярҙам һорау әлегә мөмкин түгел.")
        : appText("Сервер пока не поддерживает бронь за другого. Попробуй позже.",
          "Сервер әлегә башҡа кеше өсөн бронлауҙы ҡабул итмәй. Һуңыраҡ ҡабатлап ҡара.");
      default: return appText("Не удалось подтвердить результат. Проверим, что сохранилось.",
        "Һөҙөмтәне раҫлап булманы. Нимә һаҡланғанын тикшерәйек.");
    }
  }

  async function checkCommand(close: boolean) {
    if (!owner || !command || !unresolved || bookingInFlight.current || exit.leaving ||
        ownerGeneration !== getSessionGeneration() || selectionOwner.current !== `${ownerGeneration}:${ride.id}`) return;
    const ac = new AbortController();
    bookingAbort.current = ac;
    bookingInFlight.current = true;
    setBusy(true);
    setError(null);
    const active = () => mounted.current && !ac.signal.aborted && ownerGeneration === getSessionGeneration();
    try {
      const result = await reconcileBookingCommand(owner, command, close, ac.signal);
      if (!active()) return;
      if (result.state === "unseen") {
        setError(appText("Сервер пока не видит результата. Можно проверить снова или закрыть запрос.",
          "Сервер һөҙөмтәне әлегә күрмәй. Ҡабат тикшерергә йәки һорауҙы ябырға була."));
        return;
      }
      const state = result.state;
      setCommand(current => current?.key === command.key ? { ...command, state } : current);
      setOriginalRequest(null);
      setRoadwayRetry(undefined);
      if (command.withRoadwayPin && state !== "applied") reviewRoadwayAgain();
      if (state === "closed_no_effect") setTravelerName("");
      if (result.booking) openBooking(result.booking);
      else if (result.state === "rejected") {
        setConflictBookingId(result.conflictBookingId);
        setError(result.code === CHILD_RESTRAINT_BOOKING_UNAVAILABLE
          ? childRestraintUnavailable(appText) : bookingRefusalMessage(appText, result.code));
        updateRideTerms(result.code, ac.signal);
      } else setError(commandMessage(result.state === "applied" ? "gone" : "closed"));
    } catch {
      if (active()) setError(commandMessage("unknown"));
    } finally {
      if (bookingAbort.current === ac) bookingInFlight.current = false;
      if (active()) setBusy(false);
    }
  }

  async function book(retry = false) {
    if (exit.leaving) return; // шторка уже уходит (Esc, затемнение) — бронь из неё не отправляем (приёмка PR154)
    if (bookingInFlight.current || !mounted.current || ownerGeneration !== getSessionGeneration() ||
        selectionOwner.current !== `${ownerGeneration}:${ride.id}` || (restoringCommand && !ownBooking)) return;
    if (retry && !canRetry) return;
    if (!retry && !ownBooking && (!isRideCategoryOpen(ride.category, getFeatures()) ||
        payMethodsStatus !== "ready" || bookingModeStatus !== "ready" || freshTermsPending || crewTermsMissing)) return;
    if (!retry && !ownBooking && (blockedComposition || surchargeBlocked || currentSurchargeReview.current !== surchargeReview)) return;
    if (!retry && !ownBooking && (!recoveredBooking || canRebook) &&
        (minorConflict || minorAccompanimentBlocked)) return;
    if (!retry && travelerDetourConflict) return;
    if (!retry && !ownBooking && (!recoveredBooking || canRebook) && childRestraintBlocked) return;
    if (!retry && !ownBooking && boardingAssistance && eff.boarding_assistance_available !== true) {
      setError(commandMessage("unsupported"));
      return;
    }
    if (!isAuthed) {
      if (travelerConflict || seats > available) return;
      const guestBookingNonce = authStatus === "guest"
        ? rememberGuestBookingDraft(ride.id, {
          seats, pickupStop, dropoffStop, meeting: meetPickup, alighting: meetDropoff, frontSeat, minor, forAnother, payMethod,
          ...(minor && minorAccompanied === true && { minorAccompanied: true }),
          largeBaggage, routeDetour, boardingAssistance,
          ...(childRestraintMode !== "mixed" && { childRestraintMode }), ...(baggageSeats > 0 && { baggageSeats }),
          ...(childRestraintMode === "driver" && { childRestraintRequest }),
        }, ownerGeneration)
        : undefined;
      if (authStatus === "guest" && (minor || childRestraintMode !== undefined) && !guestBookingNonce) {
        setError(commandMessage("storage"));
        return;
      }
      // All guest choices travel only inside the bounded, one-use draft, never independently in history.
      navigate("/login", { state: { from: "/rides/" + ride.id, guestBooking: true,
        ...(guestBookingNonce ? { guestBookingNonce } : {}) } });
      return;
    }
    if (ownBooking) {
      onClose();
      navigate(`${ownBooking.status === "pending" ? "/booking" : "/trip"}/${ownBooking.id}`);
      return;
    }
    if (recoveredBooking && !canRebook) { openBooking(recoveredBooking); return; }
    if ((!retry && (choiceConflict || routeReviewRequired)) || (parcelCategory && !getFeatures().parcels)) return;
    const originalInput = retry ? retryInput : null;
    const roadwayRequest = retry ? (roadwayPending ? roadwayRetry : undefined) : roadwayInput;
    if (retry && roadwayPending && !roadwayRequest) return;
    if (!retry && roadwayForm && (!roadwayRequest || !roadwayAccepted || roadwayIncompatible ||
        roadwayCapability !== roadwayScope)) return;
    if (!retry && readMode() !== bookingMode) return;
    if (!originalInput && forAnother && (!/\p{L}/u.test(travelerName) || /[\p{N}\p{C}]/u.test(travelerName))) {
      setError(appText("Укажи имя пассажира без цифр.", "Юлсының исемен һандарһыҙ күрһәт."));
      return;
    }
    if (!originalInput && !roadwayRequest && !pickupReady) {
      setError(appText("Выбери места посадки и высадки, чтобы забронировать.", "Бронлау өсөн ултырыу һәм төшөү урындарын һайла."));
      return;
    }
    if (!originalInput && !(retry && roadwayRequest) && (!Number.isInteger(seats) || seats < 1 || seats > available)) {
      setError(available < 1
        ? appText("Мест больше нет. Посмотри другие поездки.", "Буш урындар ҡалманы. Башҡа сәфәрҙәрҙе ҡара.")
        : appText(`Осталось мест на твоём участке: ${available}. Выбери меньше.`, `Һинең участкаңда ҡалған урындар: ${available}. Әҙерәк һайла.`));
      return;
    }
    if (!originalInput && minor && (!guardName.trim() || !guardPhone.trim())) {
      setError(
        appText(
          "Укажи взрослого: имя и телефон. Он отвечает за поездку, и водителю есть кому позвонить.",
          "Оло кешене күрһәт: исеме һәм телефоны. Ул сәфәр өсөн яуаплы, йөрөтөүсегә шылтыратырға кем булыр."
        )
      );
      return;
    }
    bookingInFlight.current = true;
    setBusy(true);
    setError(null);
    setConflictBookingId(undefined);
    track("booking_start");
    const ac = new AbortController();
    bookingAbort.current = ac;
    // The wire input may contain contact details. Keep it only in this mounted form,
    // and only when this send was bound to the exact unresolved key.
    let prepared: { key: string; input: CreateBookingInput } | undefined;
    try {
      const b = roadwayRequest
        ? await createRoadwayBooking(roadwayRequest, ac.signal, owner, command, retry)
        : await createBooking(originalInput ?? {
        ride_id: ride.id,
        seats,
        ...(!parcelCategory && payMethod !== "negotiate" ? { pay_method: payMethod } : {}),
        ...(!parcelCategory && !useSurcharge && payAmount !== "" ? { pay_amount: Number(payAmount) } : {}),
        minor_passenger: minor || undefined,
        ...(minor && minorAccompanied === true && { minor_accompanied: true }),
        minor_guardian_name: minor ? guardName.trim() : undefined,
        minor_guardian_phone: minor ? guardPhone.trim() : undefined,
        ...(forAnother ? { traveler_name: travelerName.trim().replace(/\s+/gu, " ") } : {}),
        // Только когда просили: обычная бронь уходит тем же телом, что и раньше.
        ...(frontSeat ? { front_seat: true } : {}),
        ...(eff.direct_booking_policy_v52 && largeBaggage ? { large_baggage: true } : {}),
        ...(compositionAvailable && { traveler_count: seats - baggageSeats, baggage_seats: baggageSeats }),
        ...(useSurcharge && {
          baggage_surcharge_rubles: surchargeRubles, baggage_fare_accepted: true,
          traveler_count: seats, baggage_seats: 0,
        }),
        ...(eff.direct_booking_policy_v52 && routeDetour ? { route_detour: true } : {}),
        ...(boardingAssistance ? { boarding_assistance: true } : {}),
        ...(!useSurcharge && childRestraintMode !== undefined && childRestraintMode !== "mixed" && { child_restraint_mode: childRestraintMode }),
        ...(!useSurcharge && childRestraintMode === "driver" && { child_restraint_request: childRestraintRequest }),
        pickup_stop: pickupStop!,
        dropoff_stop: dropoffStop!,
        // RS-03 А: точки встречи/высадки по желанию; clear не шлём вовсе при создании.
        ...(meetPickup && !meetPickup.clear ? { meeting: meetPickup } : {}),
        ...(meetDropoff && !meetDropoff.clear ? { alighting: meetDropoff } : {}),
        // RS-02 А/Б: цена участка и версия условий, которые человек видел на экране.
        expected_price: perSeat,
        expected_terms_version: eff.terms_version,
        ...(bookingMode && { expected_booking_mode: bookingMode }),
        ...(expectedCodriverVersion !== undefined && { expected_codriver_version: expectedCodriverVersion }),
      }, ac.signal, owner, command, retry, (key, input) => { prepared = { key, input }; }, parcelCategory ? undefined : routePlaces(eff));
      if (!mounted.current || ac.signal.aborted || ownerGeneration !== getSessionGeneration()) return;
      setOriginalRequest(null);
      setRoadwayRetry(undefined);
      setTravelerName("");
      track("booking_done");
      openBooking(b);
    } catch (failure) {
      if (!mounted.current || ac.signal.aborted || ownerGeneration !== getSessionGeneration()) return;
      if (failure instanceof BookingCommandProblem && failure.command) {
        setCommand(failure.command);
        if (failure.command.withRoadwayPin) {
          const input = await restoreRoadwayBookingInput(failure.command).catch(() => undefined);
          if (!mounted.current || ac.signal.aborted || ownerGeneration !== getSessionGeneration()) return;
          setRoadwayRetry(input);
        }
      }
      if (failure instanceof BookingCommandProblem) setConflictBookingId(failure.conflictBookingId);
      setOriginalRequest(failure instanceof BookingCommandProblem && ["unknown", "unsupported"].includes(failure.kind) &&
        prepared && failure.command?.key === prepared.key ? { ...prepared, generation: ownerGeneration } : null);
      const e = failure instanceof BookingCommandProblem ? failure.original : failure;
      // 409 «у тебя уже есть бронь» (другое число мест, остановка, подросток): сервер ответил, сеть есть —
      // перечитываем свои брони, и кнопка сама станет «Открыть поездку» (приёмка #189).
      if (e instanceof ApiError && e.status === 409) refreshOwnBookings();
      // Условия уехали (цена/места/маршрут): перечитываем поездку — следующее нажатие уже
      // подтверждает НОВЫЕ условия, а серверный текст объясняет, что именно поменялось (RS-02 В).
      const rejectionCode = failure instanceof BookingCommandProblem ? failure.code : e instanceof ApiError ? e.code : null;
      if (roadwayRequest && failure instanceof BookingCommandProblem && failure.kind === "rejected") reviewRoadwayAgain();
      updateRideTerms(rejectionCode, ac.signal);
      if (rejectionCode === CHILD_RESTRAINT_BOOKING_UNAVAILABLE) {
        setChildRestraintResult({ key: childRestraintKey, status: "off" });
      }
      const msg =
        rejectionCode === BOOKING_TRAVELER_COUNT_UNAVAILABLE ? compositionWarning
          : rejectionCode === CHILD_RESTRAINT_BOOKING_UNAVAILABLE ? childRestraintUnavailable(appText)
          : e instanceof ApiError && e.message ? e.message
          : failure instanceof BookingCommandProblem && failure.kind === "rejected" ? bookingRefusalMessage(appText, rejectionCode)
          : failure instanceof BookingCommandProblem ? commandMessage(failure.kind)
          : appText("Не получилось забронировать. Попробуй снова.", "Бронларға булманы. Ҡабат ҡара."); // DRAFT
      setError(msg);
    } finally {
      if (bookingAbort.current === ac) bookingInFlight.current = false;
      if (mounted.current && !ac.signal.aborted && ownerGeneration === getSessionGeneration()) setBusy(false);
    }
  }

  return exit.portal(
    <div className={exit.backdropClass} onClick={() => { if (!bookingInFlight.current) exit.close(); }} role="presentation">
      <div
        ref={dialogRef}
        className="sheet"
        onClick={(e) => e.stopPropagation()}
        onAnimationEnd={exit.onAnimationEnd}
        {...exit.dialogProps}
        aria-label={appText("Поездка", "Сәфәр")}
      >
        <div className="sheet__grip" aria-hidden />
        <button type="button" className="btn-ghost" onClick={exit.close} disabled={busy}>
          {appText("Закрыть", "Ябырға")}
        </button>
        {!newBookingOpen && !ownBooking && !unresolved && !bookingInFlight.current
          ? <ComingSoon kind={parcelCategory ? "delivery" : "rides"} variant="inline" /> : <>
        <p className="list-row__sub">{appText("Рейс водителя", "Йөрөтөүсенең сәфәре")}</p>
        <div className="ride-card__route" style={{ fontSize: "var(--font-heading)" }}>
          <span>{eff.from_city}</span>
          <span className="ride-card__arrow">
            <IconArrow size={20} />
          </span>
          <span>{eff.to_city}</span>
        </div>

        <div className="ride-card__meta" style={{ marginTop: 12 }}>
          <span>{formatWhen(eff.depart_at, ru)}</span>
          {!roadwayForm && !roadwayPending && <span>
            <b>{available}</b> {appText("мест", "урын")}
          </span>}
          {ride.women_only && (
            <span className="badge badge--woman">
              <YuWomenOnly size={13} className="amenity-ic" />
              {appText("Только для женщин", "Тик ҡатын-ҡыҙ өсөн")}
            </span>
          )}
          {ride.baggage && (
            <span className="badge badge--mint">
              <YuLuggage size={13} className="amenity-ic" />
              {appText("Багаж", "Багаж")}
            </span>
          )}
          {ride.child_seat && childRestraintStatus === "off" && childRestraintMode === undefined && (
            <span className="badge badge--mint">
              <YuChildSeat size={13} className="amenity-ic" />
              {appText("Детское кресло", "Бала урыны")}
            </span>
          )}
          <SeatBadges ride={eff} ownBooking={ownBooking} />
        </div>

        {ride.comment && <p className="sheet__comment">{ride.comment}</p>}
        {canLookUpRoadway && roadwayCapability === roadwayScope && !ownBooking && !unresolved && !conflictBookingId &&
          (!recoveredBooking || canRebook) && (roadwayForm || !eff.boarding_closed) && (
          <>
            <button type="button" className="btn-ghost" style={{ minHeight: 48 }} aria-pressed={roadwayForm}
              disabled={busy || restoringCommand || (!roadwayForm && (roadwayIncompatible || routeReviewRequired || childRestraintBlocked))}
              onClick={() => {
                setRoadwayMode(current => !current);
                setRoadwayQuote(null);
                setRoadwayConsent(null);
                setError(null);
              }}>
              {roadwayForm ? appText("Вернуться к остановкам рейса", "Рейс туҡталыштарына ҡайтыу")
                : appText("Найти безопасную точку на трассе", "Трассала хәүефһеҙ нөктә табыу")}
            </button>
            {roadwayIncompatible && <p className="sheet__note">
              {appText("Для брони с безопасной точкой убери дополнительные условия и отметки на карте.",
                "Хәүефһеҙ нөктә менән бронлау өсөн өҫтәмә шарттарҙы һәм карталағы тамғаларҙы алып ташла.")}
            </p>}
          </>
        )}
        {roadwayForm && owner && <RoadwayPinChoice key={`${roadwayScope}:${roadwayReview}`} owner={owner} rideId={ride.id}
          disabled={busy || eff.boarding_closed === true} onQuote={quote => {
            setRoadwayQuote(quote);
            setRoadwayConsent(null);
            setError(null);
          }} />}
        {!roadwayForm && !roadwayPending && (ownBooking
          ? <BookingSegmentNote pickupStop={ownBooking.pickup_stop} dropoffStop={ownBooking.dropoff_stop} rideHasStops={ownBooking.ride_has_stops} from={ride.from_city} to={ride.to_city} />
          : retryInput
          ? <BookingSegmentNote pickupStop={retryInput.pickup_stop} dropoffStop={retryInput.dropoff_stop} />
          : <>
            <PickupStopChoice ride={eff} picked={pickupStop} disabled={busy} onPick={place => { setPickupStop(place); setDropoffStop(current => keepDropoffAfterPickup(eff, place, current)); setError(null); }} />
            <DropoffStopChoice ride={eff} pickup={pickupStop} picked={dropoffStop} disabled={busy} onPick={place => { setDropoffStop(place); setError(null); }} />
            {routeReviewRequired && !unresolved && (
              <div className="sheet__note">
                <p role="status">{appText("Маршрут изменился. Проверь остановки и число мест.",
                  "Маршрут үҙгәрҙе. Туҡталыштарҙы һәм урындар һанын тикшер.")}</p>
                <button type="button" className="btn-ghost" disabled={busy} onClick={() => {
                  if (!pickupReady) {
                    const segment = initialSegment(withoutRideMatch(eff));
                    setPickupStop(segment.pickup);
                    setDropoffStop(segment.dropoff);
                  }
                  setMeetPickup(null);
                  setMeetDropoff(null);
                  setReviewedRoute(route);
                  setError(null);
                }}>
                  {appText("Подтвердить новый маршрут", "Яңы маршрутты раҫлау")}
                </button>
              </div>
            )}
            {!routeReviewRequired && <>
            {/* RS-03 А: точное место по желанию — водитель увидит после подтверждения. */}
            <MeetingPointPicker
              city={pickupStop || eff.from_city}
              title={appText("Где тебя забрать?", "Һине ҡайҙан алырға?")}
              value={meetPickup} disabled={busy} onChange={setMeetPickup} />
            <MeetingPointPicker
              city={dropoffStop || eff.to_city}
              title={appText("Где тебя высадить?", "Һине ҡайҙа төшөрөргә?")}
              value={meetDropoff} disabled={busy} onChange={setMeetDropoff} />
            <p className="sheet__note">{appText("Водитель увидит, где тебя забрать и высадить.", "Йөрөтөүсе һине ҡайҙан алырға һәм ҡайҙа төшөрөргә икәнен күрер.")}</p>
            </>}
          </>)}

        <div className={eff.codriver ? "sheet__driver sheet__driver--crew" : "sheet__driver"}>
          <button
            type="button"
            className="sheet__driver-link"
            onClick={() => navigate(`/drivers/${ride.driver_id}`)}
            aria-label={appText("Открыть профиль водителя", "Йөрөтөүсе профилен асыу")}
          >
            <span className="ride-card__avatar" aria-hidden>
              {(eff.driver_name || "?").trim().charAt(0).toUpperCase()}
            </span>
            <div style={{ minWidth: 0, flex: 1 }}>
              <div className="ride-card__driver-name">
                {eff.driver_name}
                {ride.driver_verified && (
                  <span className="badge badge--mint" style={{ marginLeft: 6 }}>
                    <IconCheck size={14} /> {appText("Проверен", "Тикшерелгән")}
                  </span>
                )}
              </div>
              <div className="ride-card__driver-sub">
                <YuStar size={13} className="star" /> {rideDriverRating(ride)?.toFixed(1) ?? appText("Нет оценок", "Баһалар юҡ")}
                {ride.driver_car ? ` · ${ride.driver_car}` : ""}
                <span className="sheet__driver-more">
                  {" · "}
                  {appText("профиль", "профиль")}
                </span>
              </div>
            </div>
          </button>
          {eff.codriver && <CodriverName codriver={eff.codriver} />}
          {!roadwayForm && !roadwayPending && <div className="ride-card__price">
            {priceLabel(retryInput?.expected_price ?? perSeat, ru)}
            {(eff.stop_prices?.length ?? 0) > 0 && (
              <div className="sheet__note">{appText("за место на твоём участке", "бер урын — һинең участкаңда")}</div>
            )}
          </div>}
        </div>

        {showBookingTerms && expectedCodriverVersion !== undefined && <p className="sheet__note">
          {appText("Подтверждая бронь, ты соглашаешься с указанными водителями.",
            "Бронде раҫлап, күрһәтелгән йөрөтөүселәргә ризалашаһың.")}
        </p>}
        {!ownBooking && !retryInput && !roadwayPending && <>
          {seats > available && available >= 1 ? (
            // RS-02 В: мест стало меньше выбранного — отправка заблокирована (не clamp молча);
            // человек сам решает: уменьшить или посмотреть другие поездки.
            <div className="sheet__note" role="alert">
              {baggageSeats > 0
                ? `${appText("Количество мест", "Урындар һаны")} ${seats}. ${appText(
                    `Осталось мест на твоём участке: ${available}.`, `Һинең участкаңда ҡалған урындар: ${available}.`
                  )}`
                : appText(`Вас ${seats}, свободно ${available} ${pluralRu(available, "место", "места", "мест")}.`,
                    `Һеҙ ${seats} кеше, ${available} буш урын бар.`)}
              <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => updateSeats(available)}>
                {appText(`Уменьшить до ${available}`, `${available} тиклем кәметеү`)}
              </button>
              <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={exit.close}>
                {appText("Найти другую поездку", "Башҡа сәфәр табыу")}
              </button>
            </div>
          ) : available > 0 ? (
            <label className="field sheet__seats">
              <span className="field__label">{appText("Количество мест", "Урындар һаны")}</span>
              <select className="field__input" style={{ minHeight: 48 }} value={seats} disabled={busy || available < 1}
                onChange={e => updateSeats(Number(e.target.value))}>
                {Array.from({ length: Math.max(0, available) }, (_, index) => index + 1).map(count => <option key={count} value={count}>{count}</option>)}
              </select>
            </label>
          ) : (
            <button type="button" className="btn-ghost" disabled={busy} onClick={exit.close}>
              {appText("Найти другую поездку", "Башҡа сәфәр табыу")}
            </button>
          )}
          {(!roadwayForm || available === 0) && !useSurcharge && <p className="sheet__note" aria-live="polite">
            {available > 0
              ? appText("Итого: ", "Бөтәһе: ") + priceLabel(perSeat * seats, ru)
              : appText("На твоём участке мест нет. Посмотри другие поездки.", "Һинең участкаңда урын юҡ. Башҡа сәфәрҙәрҙе ҡара.")}
          </p>}
        </>}

        {showBookingTerms && <>
          <BookingTerms hasDriverPayMethods={!!eff.driver_pay_methods?.length} />
          <label className="field">
            <span className="field__label">{appText("Способ оплаты", "Түләү ысулы")}</span>
            <select className="field__input" value={payMethod} disabled={busy || payMethodsStatus !== "ready"}
              onChange={(event) => setPayMethod(event.currentTarget.value as PayMethod)}>
              {payMethods.map((method) => <option key={method} value={method}>{payMethodLabel(method, ru)}</option>)}
            </select>
          </label>
          {isAuthed && !useSurcharge && !roadwayForm && <label className="field">
            <span className="field__label">{appText("Сумма, ₽ (необязательно)", "Сумма, ₽ (мотлаҡ түгел)")}</span>
            <input className="field__input" inputMode="numeric" value={payAmount} maxLength={6}
              disabled={busy || payMethodsStatus !== "ready"}
              onChange={(event) => setPayAmount(event.currentTarget.value.replace(/\D/g, "").slice(0, 6))} />
          </label>}
          {payMethodsStatus === "loading" && <p role="status">{appText("Обновляем способы оплаты…", "Түләү ысулдарын яңыртабыҙ…")}</p>}
          {payMethodsStatus === "error" && <button type="button" className="btn-ghost"
            onClick={() => updateRideTerms("pay_method_not_accepted")}>
            {appText("Проверить способы оплаты", "Түләү ысулдарын тикшерергә")}
          </button>}
        </>}

        {!retryInput && !roadwayPending && <FrontSeatChoice
          ride={eff}
          ownBooking={ownBooking}
          checked={frontSeat}
          onChange={(v) => {
            setFrontSeat(v);
            setError(null);
          }}
        />}
        {!ownBooking && !unresolved && frontSeatConflict && (
          <button type="button" className="btn-ghost" onClick={() => { setFrontSeat(false); setError(null); }}>
            {appText("Выбрать место сзади", "Арттағы урынды һайлау")}
          </button>
        )}

        {!roadwayForm && (eff.direct_booking_policy_v52 || blockedComposition) && !ownBooking && !unresolved && !conflictBookingId && (
          <fieldset style={{ border: 0, padding: 0 }}>
            <legend className="field__label">{appText("Условия поездки", "Сәфәр шарттары")}</legend>
            <label className="list-row list-row--check">
              <span className="list-row__title">{appText("Крупный багаж", "Ҙур багаж")}</span>
              <input type="checkbox" className="checkbox" checked={largeBaggage} disabled={busy}
                onChange={e => {
                  setLargeBaggage(e.target.checked);
                  if (!e.target.checked) { setBaggageSeats(0); setUseSurcharge(false); }
                  setError(null);
                }} />
            </label>
            {!useSurcharge && (compositionAvailable || blockedComposition) && <BookingCompositionChoice
              seats={seats} baggageSeats={baggageSeats} largeBaggage={largeBaggage}
              enabled={!busy} available={compositionAvailable}
              onChange={value => { setBaggageSeats(value); setError(null); }} />}
            {largeBaggage && canCheckSurcharge && surchargeCapabilityState === "loading" &&
              <p className="sheet__note" role="status">{appText("Проверяем доступность доплаты…", "Өҫтәмә хаҡ мөмкинме — тикшерәбеҙ…")}</p>}
            {largeBaggage && canCheckSurcharge && surchargeCapabilityState === "error" && <>
              <p className="sheet__note" role="status">{appText("Не удалось проверить доступность доплаты.", "Өҫтәмә хаҡ мөмкинме — тикшереп булманы.")}</p>
              <button className="btn-ghost" type="button" disabled={busy}
                onClick={() => setRetrySurchargeCapability(value => value + 1)}>{appText("Повторить", "Ҡабатларға")}</button>
            </>}
            {largeBaggage && (surchargeAvailable || useSurcharge) && <label className="list-row list-row--check">
              <span className="list-row__title">{appText("Предложить доплату за багаж", "Багаж өсөн өҫтәмә хаҡ тәҡдим итеү")}</span>
              <input type="checkbox" className="checkbox" checked={useSurcharge} disabled={busy}
                onChange={event => {
                  setUseSurcharge(event.currentTarget.checked);
                  if (event.currentTarget.checked) setBaggageSeats(0);
                  setError(null);
                }} />
            </label>}
            {useSurcharge && <>
              <BookingCompositionSummary seats={seats} travelerCount={seats} baggageSeats={0} />
              <label className="field">
                <span className="field__label">{appText("Доплата за багаж, ₽", "Багаж өсөн өҫтәмә хаҡ, ₽")}</span>
                <input className="field__input" inputMode="numeric" maxLength={6} value={surchargeInput} disabled={busy}
                  onChange={event => { setSurchargeInput(event.currentTarget.value); setError(null); }} />
              </label>
              {surchargeInput && !validSurcharge && <p className="sheet__note" role="status">{appText(
                `Укажи целую сумму от 1 до ${MAX_BAGGAGE_SURCHARGE_RUBLES} ₽.`,
                `1 алып ${MAX_BAGGAGE_SURCHARGE_RUBLES} һумға тиклем бөтөн сумма күрһәт.`)}</p>}
              {!surchargeAvailable && <p className="sheet__note" role="status">{commandMessage("unsupported")}</p>}
              {validSurcharge && surchargeAvailable && <>
                <BaggageFareRows fare={{ section_rubles: perSeat * seats, baggage_rubles: surchargeRubles,
                  detour_rubles: routeDetour ? null : 0, total_rubles: routeDetour ? null : perSeat * seats + surchargeRubles }} />
                <label className="list-row list-row--check">
                  <span className="list-row__title">{routeDetour ? appText(
                    "Согласен с ценой участка и доплатой. Итог согласуем после расчёта заезда.",
                    "Юл өлөшө хаҡы һәм өҫтәмә хаҡ менән ризамын. Инеү хаҡы иҫәпләнгәс, бөтә сумманы килешербеҙ.",
                  ) : appText("Согласен с показанной суммой", "Күрһәткән сумма менән ризамын")}</span>
                  <input type="checkbox" className="checkbox" checked={surchargeAccepted} disabled={busy}
                    onChange={event => setSurchargeConsent(event.currentTarget.checked ? surchargeTerms : null)} />
                </label>
              </>}
            </>}
            {blockedComposition && <p className="sheet__note" role="status">
              {compositionWarning}
            </p>}
            {eff.direct_booking_policy_v52 && <label className="list-row list-row--check">
              <span className="list-row__title">{appText("Нужен заезд с маршрута", "Юлдан ситкә инеү кәрәк")}</span>
              <input type="checkbox" className="checkbox" checked={routeDetour} disabled={busy || travelerDetourConflict}
                onChange={e => { setRouteDetour(e.target.checked); setError(null); }} />
            </label>}
            {(bookingMode === "manual" || personalBookingReview) && !boardingAssistance && <p className="sheet__note" role="status">
              {appText("Водитель должен подтвердить заявку. Место будет за тобой после подтверждения.",
                "Йөрөтөүсе заявканы раҫларға тейеш. Урын раҫлауҙан һуң һиңә ҡала.")}
            </p>}
          </fieldset>
        )}

        {!roadwayForm && (eff.boarding_assistance_available || boardingAssistance) && !ownBooking && !unresolved && !conflictBookingId && (
          <>
            <label className="list-row list-row--check">
              <span className="list-row__title">{appText("Нужна помощь при посадке", "Ултырырға ярҙам кәрәк")}</span>
              <input type="checkbox" className="checkbox" checked={boardingAssistance} disabled={busy || useSurcharge}
                onChange={e => { setBoardingAssistance(e.target.checked); setError(null); }} />
            </label>
            {boardingAssistance && <p className="sheet__note">
              {appText("Помощь бесплатна. Место будет за тобой после согласия водителя.",
                "Ярҙәм бушлай. Йөрөтөүсе ризалашҡас, урын һиңә ҡала.")}
            </p>}
          </>
        )}

        {showBookingTerms && (childRestraintStatus !== "off" || childRestraintMode !== undefined) && (
          <>
            {(childRestraintStatus === "on" || childRestraintMode !== undefined) &&
              <BookingChildRestraintChoice rideId={ride.id} mode={childRestraintMode}
                stock={driverStock} request={childRestraintRequest} maxTravelers={maxChildRestraints}
                isGroup={!forAnother && seats - baggageSeats > 1}
                disabled={busy || childRestraintStatus !== "on"}
                onChange={mode => { setChildRestraintMode(mode); setError(null); }}
                onRequestChange={value => { setChildRestraintRequest(value); setError(null); }} />}
            {childRestraintMode === "driver" && childRestraintStatus === "on" && childRestraintRequestInvalid &&
              <p role="status" className="sheet__note">{driverStock
                ? appText("Укажи нужные кресла и бустеры по числу пассажиров и запасу рейса.",
                    "Кәрәкле ултырғыстарҙы һәм бустерҙарҙы юлсылар һанына һәм рейстағы запасҡа ҡарап күрһәт.")
                : appText("Кресло водителя пока нельзя запросить. Выбери другой вариант.",
                    "Йөрөтөүсенең ултырғысын әлегә һорап булмай. Икенсе ысулды һайла.")}</p>}
            {surchargeRestraintConflict && <p role="status" className="sheet__note">
              {appText("Кресло и отдельную доплату за багаж пока нельзя указать в одной заявке.",
                "Ултырғысты һәм йөк өсөн айырым өҫтәмә хаҡты бер заявкала күрһәтеп булмай.")}
            </p>}
            {childRestraintStatus === "loading" && <p role="status" className="sheet__note">
              {appText("Проверяем условия для детского кресла…", "Балалар ултырғыһы шарттарын тикшерәбеҙ…")}
            </p>}
            {(childRestraintStatus === "error" || (childRestraintStatus === "off" && childRestraintMode !== undefined)) && <>
              <p role="status" className="sheet__note">{childRestraintUnavailable(appText)}</p>
              {checkChildRestraint && <button type="button" className="btn-ghost" onClick={() => {
                setError(null);
                setChildRestraintAttempt(attempt => attempt + 1);
              }}>{appText("Повторить проверку", "Ҡабат тикшерергә")}</button>}
            </>}
            {childRestraintStatus === "on" && !childRestraintVersionAvailable && <p role="status" className="sheet__note">
              {appText("Не удалось получить условия поездки. Открой поездку заново.",
                "Сәфәр шарттарын алып булманы. Сәфәрҙе яңынан ас.")}
            </p>}
          </>
        )}

        {!roadwayForm && !parcelCategory && !ownBooking && !unresolved && !conflictBookingId && (
          eff.women_only && !forAnother ? null : <>
            <label className="list-row list-row--check">
              <span className="list-row__title">{appText("Еду не я", "Мин бармайым")}</span>
              <input type="checkbox" className="checkbox" checked={forAnother} disabled={busy || useSurcharge}
                onChange={e => {
                  setForAnother(e.target.checked);
                  setMinorAccompanied(false);
                  if (e.target.checked) setBaggageSeats(0);
                  setTravelerName("");
                  setError(null);
                }} />
            </label>
            {travelerConflict && <p role="status" className="sheet__note">
              {bookingRefusalMessage(appText, "booking_traveler_women_only")}
            </p>}
            {travelerDetourConflict && <div className="sheet__note">
              <p role="status">{bookingRefusalMessage(appText, BOOKING_TRAVELER_DETOUR_UNAVAILABLE)}</p>
              {pickupReady && !routeReviewRequired ? <>
                <p>{pickupStop} → {dropoffStop}</p>
                {(meetPickup || meetDropoff) && <p>{appText("Сохраним выбранные остановки и уберём точки на карте.",
                  "Һайланған туҡталыштар ҡаласаҡ, карталағы нөктәләрҙе аласаҡбыҙ.")}</p>}
                <button type="button" className="btn-ghost" disabled={busy || restoringCommand} onClick={() => {
                  setRouteDetour(false);
                  setMeetPickup(null);
                  setMeetDropoff(null);
                  setError(null);
                }}>
                  {appText("Продолжить с остановками по маршруту", "Маршруттағы туҡталыштар менән дауам итеү")}
                </button>
              </> : <p>{appText("Выбери остановки посадки и высадки.", "Ултырыу һәм төшөү туҡталыштарын һайла.")}</p>}
            </div>}
            {forAnother && !travelerConflict && (isAuthed && selectionOwner.current === `${ownerGeneration}:${ride.id}` ? (
              <label className="field">
                <span className="field__label">{appText("Имя пассажира", "Юлсының исеме")}</span>
                <input className="field__input" value={travelerName} maxLength={120} autoComplete="off" disabled={busy}
                  onChange={e => { setTravelerName(e.target.value); setMinorAccompanied(false); }} />
                <span className="field__hint">
                  {appText("Водитель увидит имя пассажира. Связь, управление бронью и SOS остаются у тебя.",
                    "Йөрөтөүсе юлсының исемен күрер. Бәйләнеш, бронде идара итеү һәм SOS һиндә ҡала.")}
                </span>
              </label>
            ) : <p className="sheet__note">
              {appText("Имя пассажира понадобится после входа.", "Юлсының исеме ингәндән һуң кәрәк буласаҡ.")}
            </p>)}
          </>
        )}

        {!roadwayForm && !roadwayPending && !retryInput && (eff.no_minors ? (
          <>
            <p className="sheet__note" role="status">
              {bookingRefusalMessage(appText, "booking_traveler_no_minors")}
            </p>
            {!ownBooking && !unresolved && minorConflict && (
              <button type="button" className="btn-ghost" onClick={() => {
                setMinor(false); setMinorAccompanied(false); setGuardName(""); setGuardPhone(""); setError(null);
              }}>
                {appText("Поедет взрослый", "Оло кеше бара")}
              </button>
            )}
          </>
        ) : (
          <>
            <label className="list-row list-row--check" style={{ marginTop: 8 }}>
              <div className="list-row__main">
                <div className="list-row__title">
                  {appText("Поедет пассажир младше 18", "18-ҙән кесе юлсы бара")}
                </div>
              </div>
              <input
                type="checkbox"
                className="checkbox"
                checked={minor}
                disabled={busy || unresolved || !!ownBooking}
                onChange={(e) => {
                  setMinor(e.target.checked);
                  setMinorAccompanied(false);
                  if (!e.target.checked) { setGuardName(""); setGuardPhone(""); }
                  setError(null);
                }}
                aria-label={appText("Пассажир младше 18", "Юлсы 18-ҙән кесе")}
              />
            </label>
            {minor && <>
              <label className="list-row list-row--check">
                <span className="list-row__title">{appText("Взрослый едет вместе с подростком", "Оло кеше үҫмер менән бергә бара")}</span>
                <input type="checkbox" className="checkbox" checked={minorAccompanied}
                  disabled={busy || unresolved || !!ownBooking}
                  onChange={e => { setMinorAccompanied(e.currentTarget.checked); setError(null); }} />
              </label>
              <p className="sheet__note" role={minorSeatsReady ? undefined : "status"}>
                {appText("Нужно минимум два пассажирских места.", "Кәм тигәндә ике юлсы урыны кәрәк.")}
              </p>
              {minorNeedsComposition && <p className="sheet__note" role="status">
                {appText("Для крупного багажа должен быть указан состав брони. Сними отметку о багаже или выбери другую поездку.",
                  "Ҙур багаж менән брондә кемгә һәм нимәгә урын алынғаны күрһәтелергә тейеш. Багаж билдәһен ал йәки башҡа сәфәр һайла.")}
              </p>}
              {minorNeedsAdultSeat && <p className="sheet__note" role="status">
                {appText("Оставь взрослому место без детского кресла или бустера.",
                  "Оло кешегә балалар ултырғысы йәки бустерһыҙ урын ҡалдыр.")}
              </p>}
            </>}
            {minor && !isAuthed && (
              <p className="sheet__note">
                {appText("Имя и телефон взрослого понадобятся после входа.",
                  "Оло кешенең исеме һәм телефоны ингәндән һуң кәрәк буласаҡ.")}
              </p>
            )}
            {minor && isAuthed && (
              <>
                <label className="field">
                  <span className="field__label">{appText("Взрослый: имя", "Оло кеше: исеме")}</span>
                  <input
                    className="field__input"
                    value={guardName}
                    disabled={busy || unresolved || !!ownBooking}
                    onChange={(e) => setGuardName(e.target.value.slice(0, 120))}
                    placeholder={appText("Мама, Гульнара", "Әсәһе, Гөлнара")}
                    autoComplete="name"
                  />
                </label>
                <label className="field">
                  <span className="field__label">{appText("Его телефон", "Уның телефоны")}</span>
                  <input
                    className="field__input"
                    inputMode="tel"
                    value={guardPhone}
                    disabled={busy || unresolved || !!ownBooking}
                    onChange={(e) => setGuardPhone(e.target.value.slice(0, 32))}
                    placeholder="+7 …"
                    autoComplete="tel"
                  />
                  <span className="field__hint">
                    {appText(
                      "Номер увидит только этот водитель и только пока бронь жива.",
                      "Номерҙы тик ошо йөрөтөүсе һәм бронь йәшәгәндә генә күрә."
                    )}
                  </span>
                </label>
              </>
            )}
          </>
        ))}

        {roadwayForm && roadwayQuote && (roadwayInput ? <>
          <RoadwayBookingSummary booking={roadwayQuote} />
          <p className="sheet__note" aria-live="polite">
            {appText("Итого", "Бөтәһе")}{" · "}{rideshareFareLabel(roadwayQuote.price_rub * seats)}
          </p>
          <label className="list-row list-row--check" style={{ minHeight: 48 }}>
            <span className="list-row__title">{appText("Согласен с точками и ценой", "Нөктәләр һәм хаҡ менән ризамын")}</span>
            <input type="checkbox" className="checkbox" checked={roadwayAccepted}
              disabled={busy || crewTermsMissing || bookingModeStatus !== "ready" || freshTermsPending}
              onChange={event => setRoadwayConsent(event.currentTarget.checked ? roadwayTerms : null)} />
          </label>
        </> : <div className="sheet__note">
          <p role="status">{bookingRefusalMessage(appText, "roadway_pin_terms_changed")}</p>
          <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => {
            reviewRoadwayAgain();
            updateRideTerms("roadway_pin_terms_changed");
          }}>
            {appText("Выбрать точки заново", "Нөктәләрҙе яңынан һайлау")}
          </button>
        </div>)}

        {error && (!blockedComposition || error !== compositionWarning) && <div className="auth__error" role="status">{error}</div>}
        {conflictBookingId && <button type="button" className="btn-ghost" onClick={() => {
          if (ownerGeneration !== getSessionGeneration()) return;
          onClose();
          navigate(`/booking/${conflictBookingId}`);
        }}>{appText("Открыть свою бронь", "Үҙ бронеңде асыу")}</button>}
        {canRebook && recoveredBooking && (
          <button type="button" className="btn-ghost" onClick={() => openBooking(recoveredBooking)}>
            {appText("Открыть отменённую бронь", "Кире алынған бронде асыу")}
          </button>
        )}
        {unresolved && (
          <div className="sheet__note">
            <p role="status">{commandMessage("unknown")}</p>
            <p>{appText("Если бронь уже создана, покажем её.", "Бронь яһалған булһа, уны күрһәтербеҙ.")}</p>
            <BookingChildRestraintSummary mode={command.childRestraintMode} request={command.childRestraintRequest} status="selected" />
            {roadwayPending && roadwayRetry && <p>
              {appText("Безопасная точка на трассе", "Трассалағы хәүефһеҙ нөктә")}{" · "}
              {appText("Итого", "Бөтәһе")}{" · "}{rideshareFareLabel(roadwayRetry.expected_price_rub * roadwayRetry.seats)}
            </p>}
            {retryInput && !ownBooking && <>
              <p>{appText("Количество мест", "Урындар һаны")}: {retryInput.seats}</p>
              {retryInput.seats !== undefined && <BookingCompositionSummary seats={retryInput.seats}
                travelerCount={retryInput.traveler_count} baggageSeats={retryInput.baggage_seats} />}
              {retryInput.baggage_surcharge_rubles !== undefined && retryInput.expected_price !== undefined &&
                retryInput.seats !== undefined && <BaggageFareRows fare={{
                  section_rubles: retryInput.expected_price * retryInput.seats, baggage_rubles: retryInput.baggage_surcharge_rubles,
                  detour_rubles: retryInput.route_detour ? null : 0,
                  total_rubles: retryInput.route_detour ? null : retryInput.expected_price * retryInput.seats + retryInput.baggage_surcharge_rubles,
                }} />}
            </>}
            <button type="button" className="btn-ghost" disabled={busy} onClick={() => checkCommand(false)}>
              {appText("Проверить запрос", "Һорауҙы тикшереү")}
            </button>
            <button type="button" className="btn-ghost" disabled={busy} onClick={() => checkCommand(true)}>
              {appText("Закрыть запрос", "Һорауҙы ябыу")}
            </button>
          </div>
        )}

        {showBookingTerms && user?.books !== true && (
          <BookingScamTip key={JSON.stringify([owner?.userId, ownerGeneration])} owner={owner} />
        )}
        {owner && owner.userId === eff.driver_id ? (
          <>
            <RideCloseBoardingAction ride={eff} onClosed={() => setFreshRide({ ...eff, boarding_closed: true })} />
            <RideSeatReviewAction ride={eff} />
          </>
        ) : (!unresolved || canRetry || ownBooking) && !conflictBookingId && <button
          type="button"
          className="btn-primary sheet__cta"
          onClick={() => book(unresolved && !ownBooking)}
          disabled={busy || (!unresolved && travelerDetourConflict) ||
            (!unresolved && !ownBooking && (!recoveredBooking || canRebook) && (minorConflict || minorAccompanimentBlocked)) ||
            (!unresolved && !ownBooking && (!recoveredBooking || canRebook) && (blockedComposition || surchargeBlocked || childRestraintBlocked)) ||
            (roadwayForm && (!roadwayAccepted || roadwayIncompatible || roadwayCapability !== roadwayScope || seats > available)) ||
            (!isAuthed && (travelerConflict || seats > available)) || (isAuthed && !ownBooking && (restoringCommand ||
            ((!recoveredBooking || canRebook) && ((!retryInput && !roadwayPending &&
              ((!roadwayForm && !pickupReady) || seats < 1 || seats > available)) ||
              (unresolved && parcelCategory && !features.parcels) ||
              (!unresolved && (choiceConflict || routeReviewRequired || payMethodsStatus !== "ready" ||
                bookingModeStatus !== "ready" || freshTermsPending || crewTermsMissing))))))}
        >
          {(busy || (restoringCommand && !ownBooking))
            ? (unresolved || restoringCommand) ? appText("Проверяем запрос…", "Һорауҙы тикшерәбеҙ…") : appText("Бронируем…", "Бронлайбыҙ…")
            : isAuthed
              ? ownBooking || (recoveredBooking && !canRebook)
                ? appText("Открыть поездку", "Сәфәрҙе асыу")
                : unresolved
                  ? appText("Повторить тот же запрос", "Шул уҡ һорауҙы ҡабатлау")
                  : eff.boarding_closed
                    ? appText("Посадка закрыта", "Ултыртыу ябылған")
                  : roadwayForm
                    ? bookingMode === "manual"
                      ? appText("Отправить заявку с безопасной точкой", "Хәүефһеҙ нөктә менән заявка ебәреү")
                      : appText("Забронировать с безопасной точкой", "Хәүефһеҙ нөктә менән бронлау")
                  : bookingMode === "manual"
                    ? appText("Отправить заявку", "Заявка ебәреү")
                  : canRebook
                    ? appText("Забронировать снова", "Яңынан бронларға")
                : seats > 1
                  ? appText(`Забронировать ${seats} ${pluralRu(seats, "место", "места", "мест")}`, `${seats} урын бронларға`)
                  : appText("Забронировать место", "Урын бронларға")
              : eff.boarding_closed ? appText("Посадка закрыта", "Ултыртыу ябылған")
              : bookingMode === "manual" ? appText("Войти", "Инеү") : appText("Войти и забронировать", "Инеп бронларға")}
        </button>}
        {(bookingModeStatus === "loading" || freshTermsPending) && <p className="sheet__note" role="status">
          {appText("Проверяем условия поездки…", "Сәфәр шарттарын тикшерәбеҙ…")}
        </p>}
        {(bookingModeStatus === "error" || crewTermsMissing) && <button type="button" className="btn-ghost"
          onClick={() => updateRideTerms("booking_mode_changed")}>
          {appText("Проверить ещё раз", "Тағы бер тикшерергә")}
        </button>}
        <p className="sheet__note">
          {appText(
            "Телефон и точное место встречи откроются после подтверждения водителем.",
            "Телефон һәм осрашыу урыны йөрөтөүсе раҫлағас асыла."
          )}
        </p>
        </>}
      </div>
    </div>
  );
}
