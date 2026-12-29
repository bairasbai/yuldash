// ================================================================
//  Детали брони (GET /bookings/{id}/details). Требует вход (участник).
//  Телефон и точная точка встречи открываются только после
//  подтверждения водителем (contact_unlocked). Карта концов маршрута.
//
//  Экран — для ПАССАЖИРА. Водитель этой поездки, открывший ссылку на бронь (пуш «новая
//  бронь»), уходит туда, где с ней можно что-то сделать: кабинет водителя («Подтвердить»)
//  или экран поездки — см. utils/bookingLink.ts (зеркало Android BookingLinkDestination.kt).
//
//  Отмена — как в Android (BookingActiveTripScreen.kt): здесь отменяют только бронь, которая
//  ЖДЁТ ответа водителя, и только пассажир — через своё окно на двух языках, а не системное
//  окно браузера. Подтверждённую поездку отменяют на экране поездки, с причиной; после
//  «Я сел» отмены нет вовсе (паритет 16.10.2026).
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, useNavigate, useParams } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, getSessionGeneration } from "../api/client";
import { BaggageFareAgreement } from "../components/BaggageFareAgreement";
import {
  fetchBookingDetails,
  fetchTripState,
  type BookingDetails,
} from "../api/bookings";
import { LoadingList, ErrorState } from "../components/States";
import YandexMap from "../components/YandexMap";
import { SubHeader } from "./ConsentsScreen";
import { StatusPill } from "../components/StatusPill";
import { IconArrow, IconPhone, IconPin, IconLock } from "../components/Icons";
import { formatWhen, priceLabel, payMethodLabel } from "../utils/format";
import { PartnerAdSlot } from "../components/PartnerAd";
import { usePassengerCancellation } from "../components/PassengerCancellation";

import { useRefreshOwnBookings } from "../booking/OwnBookingsProvider";
import { bookingLinkPath } from "../utils/bookingLink";
import { BookingSegmentNote } from "../components/PickupStopChoice";
import { RoadwayBookingSummary } from "../components/RoadwayPinChoice";
import BookingDriverRows from "../components/BookingDriverRows";
import { useVisibleInterval } from "../utils/useVisibleInterval";
import { subscribeTripPassChanges } from "../utils/tripPassStore";
import { completedContactsVisible, useCompletedContactExpiry } from "../utils/completedBookingPrivacy";
import { BookingTraveler } from "../components/BookingTraveler";
import { BookingCompositionSummary } from "../components/BookingComposition";
import { BookingChildRestraintSummary } from "../components/BookingChildRestraint";
import BoardingWait from "../components/BoardingWait";
import PassengerScheduleOffer from "../components/PassengerScheduleOffer";
import ShareTripCard from "../components/ShareTripCard";
import RideshareReplacement from "../components/RideshareReplacement";
import AgreedDetourReport from "../components/AgreedDetourReport";
import { SeasonalDetourNotice } from "../components/SeasonalDetourNotice";
import type { DetourReference } from "../api/incidents";
function shouldRefreshDetails(details: BookingDetails): boolean {
  return details.status === "pending" || details.status === "confirmed" || details.status === "onboard" ||
    (details.status === "done" && Boolean(details.traveler_name));
}

export default function BookingScreen() {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const { id } = useParams();
  const bookingId = Number(id);
  const generation = getSessionGeneration();
  const ownerId = getAccountSession()?.userId;
  const refreshOwnBookings = useRefreshOwnBookings();

  const [status, setStatus] = useState<"loading" | "error" | "ready">("loading");
  const [d, setD] = useState<BookingDetails | null>(null);
  const [loadedAccount, setLoadedAccount] = useState({ generation, ownerId });
  const [detourScope, setDetourScope] = useState<{ bookingId: number; driverId: number; options?: DetourReference[] } | null>(null);
  const deadline = d?.status === "done" ? d.completedContactDeadline : undefined;
  const cancelledInTransit = d?.status === "cancelled" && d.cancelled_in_transit === true;
  const cancelledCarDeadline = cancelledInTransit ? d.cancelledCarDeadline : undefined;
  useCompletedContactExpiry([deadline, cancelledCarDeadline]);
  const completedAccess = d?.status !== "done" || completedContactsVisible(deadline);
  const passengerCarAccess = !cancelledInTransit || completedContactsVisible(cancelledCarDeadline);
  const contactUnlocked = d?.contact_unlocked && completedAccess;
  const driverCar = passengerCarAccess ? d?.driver_car : undefined;
  const driverCarColor = completedAccess && passengerCarAccess ? d?.driver_car_color : undefined;
  const driverPlate = completedAccess && passengerCarAccess ? d?.driver_plate : undefined;
  const requestVersion = useRef(0);
  const activeRequest = useRef<AbortController | null>(null);
  const activeLoad = useRef<AbortController | null>(null);
  const latest = useRef({ bookingId, status, d, cancelling: false });

  const currentScope = useCallback(() => Object.is(latest.current.bookingId, bookingId) &&
    generation === getSessionGeneration() && ownerId === getAccountSession()?.userId,
  [bookingId, generation, ownerId]);

  const abortRequest = useCallback(() => {
    requestVersion.current++;
    activeRequest.current?.abort();
    activeRequest.current = null;
    activeLoad.current?.abort();
    activeLoad.current = null;
  }, []);

  const refuseBookingAccess = useCallback(() => {
    abortRequest();
    setD(null);
    setDetourScope(null);
    setStatus("error");
  }, [abortRequest]);

  useEffect(() => subscribeTripPassChanges(refusal => {
    if (!currentScope() || refusal?.bookingId !== bookingId || refusal.generation !== generation ||
        refusal.userId !== ownerId || refusal.accessRevision === latest.current.d?.accessRevision) return;
    refuseBookingAccess();
  }), [bookingId, currentScope, generation, ownerId, refuseBookingAccess]);

  const load = useCallback(
    (keepVisible = false) => {
      if (!currentScope()) return;
      if (!bookingId) {
        setStatus("error");
        return;
      }
      abortRequest();
      const version = requestVersion.current;
      const controller = new AbortController();
      activeLoad.current = controller;
      if (!keepVisible) {
        setStatus("loading");
        setD(null);
      }
      fetchBookingDetails(bookingId, controller.signal)
        .then((res) => {
          if (controller.signal.aborted || version !== requestVersion.current || !currentScope()) return;
          setLoadedAccount({ generation, ownerId });
          setD(res);
          setStatus("ready");
        })
        .catch((error) => {
          if (controller.signal.aborted || version !== requestVersion.current || !currentScope() || error?.name === "AbortError") return;
          if (error instanceof ApiError && error.status === 403) refuseBookingAccess();
          else if (!keepVisible) setStatus("error");
        }).finally(() => {
          if (activeLoad.current === controller) activeLoad.current = null;
        });
    },
    [bookingId, abortRequest, currentScope, generation, ownerId, refuseBookingAccess]
  );

  useEffect(() => {
    load();
    return abortRequest;
  }, [abortRequest, load]);

  const passengerCancellation = usePassengerCancellation({
    bookingId, enabled: d?.role === "passenger",
    status: status === "ready" && d?.status === "pending" ? "pending" : undefined,
    onSendingStart: abortRequest,
    onChanged: result => {
      if (result?.state === "applied" && result.booking?.status === "cancelled") {
        setD(current => current?.booking_id === bookingId && current.status === "pending"
          ? { ...current, status: "cancelled", traveler_name: null } : current);
      }
      refreshOwnBookings();
      load(true);
    },
  });
  const cancelling = passengerCancellation?.sending === true;
  latest.current = { bookingId, status, d, cancelling };
  const refreshDetails = status === "ready" && d?.booking_id === bookingId && !cancelling &&
    shouldRefreshDetails(d);
  const refreshVisibleDetails = useCallback(() => {
    const current = latest.current;
    if (document.visibilityState !== "visible" || !currentScope() || current.status !== "ready"
      || !current.d || !shouldRefreshDetails(current.d) ||
      current.cancelling || activeLoad.current || activeRequest.current) return;
    const controller = new AbortController();
    activeRequest.current = controller;
    const version = ++requestVersion.current;
    fetchBookingDetails(bookingId, controller.signal).then(res => {
      if (controller.signal.aborted || version !== requestVersion.current || !currentScope()) return;
      setD(res);
      if (res.status !== current.d?.status) refreshOwnBookings();
    }).catch(error => {
      if (!controller.signal.aborted && version === requestVersion.current && currentScope() &&
          error instanceof ApiError && error.status === 403) refuseBookingAccess();
    }).finally(() => {
      if (activeRequest.current === controller) activeRequest.current = null;
    });
  }, [bookingId, currentScope, refreshOwnBookings, refuseBookingAccess]);
  useVisibleInterval(10000, refreshVisibleDetails, refreshDetails);
  useEffect(() => {
    if (!refreshDetails) return;
    const onVisibility = () => { if (document.visibilityState !== "visible") abortRequest(); };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      if (activeRequest.current) abortRequest();
    };
  }, [bookingId, refreshDetails, abortRequest]);

  // Водитель по ссылке на бронь — не на пассажирскую «Бронь» с «Отменить бронь». Пассажир, которого
  // высадили в пути (`cancelled_in_transit`, 23.10.2026), — на экран поездки: там SOS, «Застряли» и машина.
  const currentDetails = d?.booking_id === bookingId && loadedAccount.generation === generation &&
    loadedAccount.ownerId === ownerId;
  const driverPath = status === "ready" && d && currentDetails ? bookingLinkPath(d.role, d.status, bookingId, d.cancelled_in_transit === true) : null;
  const inspectCancelledDetour = status === "ready" && currentDetails && d?.role === "passenger" &&
    d.status === "cancelled" && !d.cancelled_in_transit;
  const refreshCancelledDetour = useCallback(async (signal: AbortSignal) => {
    const version = requestVersion.current;
    try {
      const trip = await fetchTripState(bookingId, signal);
      if (signal.aborted || version !== requestVersion.current || !currentScope()) return false;
      const driverId = trip.role === "passenger" && trip.status === "cancelled" && !trip.cancelled_in_transit
        ? trip.peer_id : undefined;
      const options = trip.detour_report_options;
      setDetourScope(previous => driverId &&
        (options?.length || (previous?.bookingId === bookingId && previous.driverId === driverId))
        ? { bookingId, driverId, options }
        : null);
      return true;
    } catch (error) {
      if (!signal.aborted && version === requestVersion.current && currentScope() &&
          error instanceof ApiError && error.status === 403) refuseBookingAccess();
      return false;
    }
  }, [bookingId, currentScope, refuseBookingAccess]);

  useEffect(() => {
    if (!inspectCancelledDetour) return;
    const request = new AbortController();
    setDetourScope(null);
    void refreshCancelledDetour(request.signal);
    return () => request.abort();
  }, [inspectCancelledDetour, refreshCancelledDetour]);
  if (driverPath) return <Navigate to={driverPath} replace />;

  return (
    <>
      <SubHeader
        title={appText("Детали брони", "Бронь тәфсиләте")}
        onBack={() => navigate(-1)}
      />

      {(status === "loading" || (status === "ready" && !currentDetails)) && <LoadingList count={2} />}
      {status === "error" && <ErrorState onRetry={() => load()} />}
      {status === "ready" && d && currentDetails && (
        <div className="trip">
          <div className="trip__routecard">
            <p className="list-row__sub">{appText("Рейс водителя", "Йөрөтөүсенең сәфәре")}</p>
            <div className="ride-card__route trip__driver-route">
              <span>{d.from_city}</span>
              <span className="ride-card__destination">
                <span className="ride-card__arrow">
                  <IconArrow size={20} />
                </span>
                <span>{d.to_city}</span>
              </span>
            </div>
            {d.roadway_pin ? <RoadwayBookingSummary booking={d.roadway_pin} pausedPoints={d.paused_points} />
              : <BookingSegmentNote pickupStop={d.pickup_stop} dropoffStop={d.dropoff_stop} rideHasStops={d.ride_has_stops}
                from={d.from_city} to={d.to_city} pausedMeetingPoints={d.paused_points} />}
            {d.paused_points?.map(kind => <SeasonalDetourNotice key={kind} kind={kind} />)}
            <div className="trip__meta">
              <span>{formatWhen(d.depart_at, ru)}</span>
              <span>
                <b>{d.seats}</b> {appText("мест", "урын")}
              </span>
              <StatusPill status={d.status} declined={d.declined === true} />
            </div>
            {d.role === "passenger" && <BookingCompositionSummary seats={d.seats}
              travelerCount={d.traveler_count} baggageSeats={d.baggage_seats} />}
            {/* Отказ водителя — не «отмена»: как в пуше и в Android (приёмка 18.10, п.6). */}
            {d.status === "cancelled" && d.declined && (
              <p className="taxi-note">
                {appText(
                  "Водитель отклонил бронь — он не сможет взять тебя в эту поездку. Найди подходящую поездку в списке.",
                  "Йөрөтөүсе бронде кире ҡаҡты — һине был сәфәргә ала алмай. Исемлектән уңайлы сәфәр тап."
                )}
              </p>
            )}
          </div>

          {d.role === "passenger" && d.status === "cancelled" && <RideshareReplacement bookingId={bookingId} />}

          {d.from_lat != null && d.to_lat != null && (
            <div className="home-map" style={{ marginTop: 12 }}>
              <YandexMap
                from={{ lat: d.from_lat, lng: d.from_lng ?? 0 }}
                to={{ lat: d.to_lat, lng: d.to_lng ?? 0 }}
                route
                height={200}
              />
            </div>
          )}

          {d.status !== "cancelled" && completedAccess && <BookingTraveler name={d.traveler_name}
            deadline={d.travelerNameDeadline} />}
          {d.role === "passenger" && d.schedule_offer && <PassengerScheduleOffer
            key={`${bookingId}:${d.schedule_offer.version}`} id={bookingId} offer={d.schedule_offer}
            onChanged={() => { load(); refreshOwnBookings(); }} />}
          <div className="info-list">
            <BookingDriverRows driverName={d.driver_name} driverVerified={d.driver_verified} codriver={d.codriver} />
            {(driverCar || driverCarColor) && (
              <div className="info-row">
                <span className="info-row__k">{appText("Машина", "Машина")}</span>
                <span className="info-row__v">
                  {[driverCarColor, driverCar].filter(Boolean).join(" ")}
                </span>
              </div>
            )}
            {/* Госномер отдельной строкой: его сверяют глазами у машины, а не вычитывают
                из описания. Приходит только после подтверждения брони. */}
            {driverPlate && (
              <div className="info-row">
                <span className="info-row__k">{appText("Госномер", "Дәүләт номеры")}</span>
                <span className="info-row__v">{driverPlate}</span>
              </div>
            )}
            {/* Переднее место, если просили: пассажир помнит, водитель видит в той же брони. */}
            {d.front_seat && (
              <div className="info-row">
                <span className="info-row__k">{appText("Место", "Урын")}</span>
                <span className="info-row__v">
                  {d.role === "driver"
                    ? appText("Пассажир просит переднее место", "Юлсы алғы урынды һорай")
                    : appText("Переднее место", "Алғы урын")}
                </span>
              </div>
            )}
            <div className="info-row">
              <span className="info-row__k">{appText("Оплата", "Түләү")}</span>
              <span className="info-row__v">
                {payMethodLabel(d.pay_method, ru)}
                {d.pay_amount != null ? ` · ${priceLabel(d.pay_amount, ru)}` : ` · ${priceLabel(d.price, ru)}`}
              </span>
            </div>
          </div>

          {contactUnlocked ? (
            <div className="unlock-card">
              {d.driver_phone && (
                <a className="btn-primary" href={`tel:${d.driver_phone}`} style={{ display: "flex", width: "100%", gap: 8 }}>
                  <IconPhone size={18} /> {appText("Позвонить водителю", "Йөрөтөүсегә шылтыратыу")}
                </a>
              )}
              {d.pickup && !d.roadway_pin && !d.paused_points?.includes("pickup") && (
                <p className="unlock-card__point" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <IconPin size={18} /> {appText("Место встречи:", "Осрашыу урыны:")} {d.pickup}
                </p>
              )}
            </div>
          ) : d.status !== "done" && (
            <div className="auth__note" style={{ marginTop: 14 }}>
              <IconLock size={15} />{" "}
              {appText(
                "Телефон и точное место встречи откроются, как только водитель подтвердит поездку.",
                "Телефон һәм осрашыу урыны йөрөтөүсе сәфәрҙе раҫлағас асыла."
              )}
            </div>
          )}

          {d.status !== "cancelled" && d.status !== "done" && (
            <>
              <button
                type="button"
                className="btn-primary submit-btn"
                onClick={() => navigate(`/trip/${bookingId}`)}
              >
                {appText("Открыть поездку", "Сәфәрҙе асырға")}
              </button>
            </>
          )}
          {inspectCancelledDetour && detourScope?.bookingId === bookingId && (
            <AgreedDetourReport key={`${generation}:${bookingId}:${detourScope.driverId}`} bookingId={bookingId}
              driverId={detourScope.driverId} generation={generation} options={detourScope.options}
              onRefresh={refreshCancelledDetour} />
          )}
          {d.role === "passenger" && d.status === "cancelled" && Boolean(d.overbooking_report_driver_id) && (
            <BoardingWait bookingId={bookingId} driverId={d.overbooking_report_driver_id ?? undefined}
              driverName={d.driver_name} stage="cancelled" />
          )}

          <BookingChildRestraintSummary mode={d.child_restraint_mode} status={d.status}
            request={d.child_restraint_request} confirmed={d.child_restraint_confirmed} />
          {d.boarding_assistance && (
            <p className="sheet__note">{appText("Нужна помощь при посадке", "Ултырырға ярҙам кәрәк")}</p>
          )}
          {d.role === "passenger" && d.status === "pending" && d.baggage_surcharge_requested === true &&
            <BaggageFareAgreement bookingId={bookingId} owner={getAccountSession()} role="passenger" phase="pending"
              key={JSON.stringify([generation, bookingId, d.meeting_version])} blocked={cancelling} />}
          {d.role === "passenger" && d.status === "pending" && d.manual_request_expires_at && (
            <p role="status" className="sheet__note">
              {appText("Место будет за тобой после подтверждения водителя.",
                "Урын йөрөтөүсе раҫлағандан һуң һиңә ҡала.")}
              {" " + appText("Ждём ответ до", "Яуапты көтөү ваҡыты") + " " + formatWhen(d.manual_request_expires_at, ru)}
            </p>
          )}
          {d.role === "passenger" && d.status === "pending" && <button
            type="button" className="logout-btn" onClick={passengerCancellation?.open} disabled={passengerCancellation?.disabled || cancelling}
          >
            {cancelling ? appText("Отменяем…", "Кире алабыҙ…") : appText("Отменить бронь", "Бронде кире алырға")}
          </button>}
          {d.booking_id === bookingId && d.role === "passenger" && d.status === "pending" && d.traveler_name &&
            <ShareTripCard key={bookingId} bookingId={bookingId} />}
          {passengerCancellation?.content}
          <PartnerAdSlot placement="tripDetails" />
        </div>
      )}
    </>
  );
}
