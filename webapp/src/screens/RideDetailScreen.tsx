import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { fetchRide, type Ride } from "../api/rides";
import type { ReplacementRideChoice } from "../api/rideshareReplacement";
import { ApiError, getSessionGeneration } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { useOwnBookingQuery } from "../booking/OwnBookingsProvider";
import { useLang } from "../i18n/lang";
import RideSheet from "../components/RideSheet";
import { BookingCommandRecovery } from "../components/BookingCommandRecovery";
import ScreenHeader from "../components/ScreenHeader";
import { ErrorState, LoadingList } from "../components/States";
import { preserveRideMatch, segmentReady, staleExactRideMatch } from "../utils/pickupStops";
import { consumeGuestBookingDraft, clearRestoredGuestBookingDraft, type GuestBookingSelection } from "../utils/guestBookingDraft";

/** Прямая ссылка сохраняет выбор поездки; гостевой выбор переносится один раз после входа. */
export default function RideDetailScreen() {
  const { id } = useParams();
  const rideId = Number(id);
  const navigate = useNavigate();
  const location = useLocation();
  // Subscribe to session changes even when this public route stays mounted.
  const { isAuthed, user, status: authStatus, retrySession } = useAuth();
  const { booking: ownBooking, status: ownBookingStatus, retry: retryOwnBooking } = useOwnBookingQuery(rideId);
  const ownerGeneration = getSessionGeneration();
  const { appText } = useLang();
  const [ride, setRide] = useState<Ride | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error" | "gone">("loading");
  const [loadedRoute, setLoadedRoute] = useState({ owner: ownerGeneration, rideId });
  const requestVersion = useRef(0);
  const rideRead = useRef<AbortController | null>(null);
  const restored = useRef<{ rideId: number; owner: string; nonce: unknown; selection: GuestBookingSelection | null } | null>(null);
  const [restoredSelection, setRestoredSelection] = useState<GuestBookingSelection | null>(null);
  const guestNonce = (location.state as { guestBookingNonce?: unknown } | null)?.guestBookingNonce;
  const guestBooking = (location.state as { guestBooking?: unknown } | null)?.guestBooking === true || guestNonce !== undefined;
  const guestRouteActive = useRef({ active: false, nonce: guestNonce });
  useEffect(() => {
    guestRouteActive.current = { active: true, nonce: guestNonce };
    return () => {
      guestRouteActive.current.active = false;
      queueMicrotask(() => {
        if (!guestRouteActive.current.active || guestRouteActive.current.nonce !== guestNonce) {
          clearRestoredGuestBookingDraft(guestNonce);
        }
      });
    };
  }, [guestNonce]);
  const load = useCallback(() => {
    const owner = ownerGeneration;
    if (owner !== getSessionGeneration()) return;
    rideRead.current?.abort();
    const controller = new AbortController();
    rideRead.current = controller;
    const { signal } = controller;
    const version = ++requestVersion.current;
    setStatus("loading");
    setRide(null);
    setRestoredSelection(null);
    setLoadedRoute({ owner, rideId });
    if (!Number.isSafeInteger(rideId) || rideId <= 0) { setStatus("error"); return; }
    fetchRide(rideId, signal).then(value => {
      if (signal.aborted || version !== requestVersion.current || owner !== getSessionGeneration()) return;
      if (!restored.current || restored.current.rideId !== rideId || restored.current.owner !== owner || restored.current.nonce !== guestNonce) {
        restored.current = { rideId, owner, nonce: guestNonce, selection: consumeGuestBookingDraft(guestNonce, rideId, owner) };
      }
      setRestoredSelection(restored.current.selection);
      // A guest nonce can never fall back to reusable history metadata after consume/expiry.
      setRide(guestBooking ? value : preserveRideMatch(value, location.state, owner));
      setStatus("ready");
    }).catch(err => {
      if (signal.aborted || version !== requestVersion.current || owner !== getSessionGeneration()) return;
      // «Нет такой / нет доступа / удалена» — повтор не поможет (так сервер отвечает и про поездку
      // заблокированного водителя). Честно «недоступна», как в Android, а не «проверь связь».
      const gone = err instanceof ApiError && [403, 404, 410].includes(err.status);
      setStatus(gone ? "gone" : "error");
    });
  }, [rideId, location.state, ownerGeneration, guestNonce, guestBooking]);
  useEffect(() => {
    load();
    return () => {
      rideRead.current?.abort();
      rideRead.current = null;
      requestVersion.current++;
    };
  }, [load]);
  const close = () => navigate("/map");
  const currentRoute = loadedRoute.owner === ownerGeneration && Object.is(loadedRoute.rideId, rideId);
  const activeRide = ride && (!ride.status || ride.status === "active");
  const isDriver = activeRide && isAuthed && user?.id === ride.driver_id;
  const available = activeRide && (isDriver || ride.seats_left > 0 || ride.seats_by_leg?.some(free => free > 0) ||
    (ride.boarding_closed && ownBooking !== null));
  const lookupStatus = authStatus === "loading" || authStatus === "unavailable" ? authStatus : ownBookingStatus;
  const closedRideLookup = activeRide && ride.boarding_closed && !isDriver && !ownBooking ? lookupStatus : "idle";
  const showRecovery = currentRoute && Number.isSafeInteger(rideId) && rideId > 0 &&
    (status === "gone" || status === "error" || (status === "ready" && !available));
  // A changed route invalidates the old span and its points, while the passenger and seat choices still apply.
  const guestSelection = ride && restoredSelection &&
    segmentReady(ride, restoredSelection.pickupStop, restoredSelection.dropoffStop) ? restoredSelection : null;
  const replacement = (location.state as { replacementRide?: ReplacementRideChoice } | null)?.replacementRide;
  const currentReplacement = !guestBooking && isAuthed && replacement?.rideId === rideId && replacement.owner === ownerGeneration &&
    Number.isSafeInteger(replacement.seats) && replacement.seats > 0 ? replacement : null;
  let replacementSelection: GuestBookingSelection | null = null;
  if (ride && currentReplacement) {
    const pickupStop = currentReplacement.pickupStop || ride.from_city;
    const dropoffStop = currentReplacement.dropoffStop || ride.to_city;
    const endpointsUnchanged = (currentReplacement.pickupStop || currentReplacement.fromCity === ride.from_city) &&
      (currentReplacement.dropoffStop || currentReplacement.toCity === ride.to_city);
    if (endpointsUnchanged && segmentReady(ride, pickupStop, dropoffStop)) {
      replacementSelection = { pickupStop, dropoffStop, seats: currentReplacement.seats, meeting: null, alighting: null };
    }
  }
  const initialGuestOptions = restoredSelection ? {
    minor: restoredSelection.minor, frontSeat: restoredSelection.frontSeat,
    ...(restoredSelection.forAnother && { forAnother: true }),
    ...(restoredSelection.largeBaggage && { largeBaggage: true }),
    ...(restoredSelection.baggageSeats !== undefined && { baggageSeats: restoredSelection.baggageSeats }),
    ...(restoredSelection.boardingAssistance && { boardingAssistance: true }),
    ...(restoredSelection.childRestraintMode !== undefined && { childRestraintMode: restoredSelection.childRestraintMode }),
    ...(restoredSelection.childRestraintRequest !== undefined && { childRestraintRequest: restoredSelection.childRestraintRequest }),
    ...(restoredSelection.routeDetour && { routeDetour: true }),
  } : undefined;
  return <>
    <ScreenHeader title={appText("Поездка", "Сәфәр")} />
    {(!currentRoute || status === "loading") && <LoadingList count={1} />}
    {currentRoute && status === "error" && <ErrorState onRetry={load} />}
    {currentRoute && status === "gone" && <p role="status" className="sheet__note">{appText("Поездка недоступна", "Сәфәрҙе асып булмай")}</p>}
    {currentRoute && status === "ready" && ride && staleExactRideMatch(ride, location.state, ownerGeneration) &&
      <p role="status" className="notice">{appText("Маршрут после поиска изменился. Снова проверь остановки.",
        "Эҙләгәндән һуң маршрут үҙгәрҙе. Туҡталыштарҙы яңынан тикшер.")}</p>}
    {currentRoute && status === "ready" && ride && (
      closedRideLookup === "loading" ? <LoadingList count={1} />
      : closedRideLookup === "unavailable" ? <ErrorState onRetry={retrySession} />
      : closedRideLookup === "error" ? <ErrorState onRetry={retryOwnBooking} />
      : available ? <RideSheet key={ownerGeneration + ":" + ride.id} ride={ride} onClose={close}
          initialSeats={restoredSelection?.seats ?? currentReplacement?.seats}
          initialSelection={guestSelection ?? replacementSelection} initialGuestOptions={initialGuestOptions}
          initialRouteChanged={(restoredSelection !== null && guestSelection === null) ||
            (currentReplacement !== null && replacementSelection === null)} />
      : <p role="status" className="sheet__note">{appText("Поездка больше недоступна для бронирования.", "Сәфәрҙе бүтән бронлап булмай.")}</p>)}
    {showRecovery && <BookingCommandRecovery rideId={rideId} />}
    <button type="button" className="btn-ghost" onClick={close}>{appText("К поездкам", "Сәфәрҙәргә")}</button>
  </>;
}
