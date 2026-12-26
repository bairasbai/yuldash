// ================================================================
//  Пассажиры водителя: «Едут с тобой» и «Пассажиры — оцените после поездки».
//  Зеркало Android (ProfileScreen.kt, блок driverBookings: ridingBookings / ratableBookings)
//  + bookings.py: /driver/bookings, /no-show, /rate.
//
//  Паритет 16.10.2026: раньше здесь был один список «Мои пассажиры», где звёзды висели и у тех,
//  кто ещё едет (сервер такую оценку отклоняет — человек жал звезду и читал «Оценка не ушла»),
//  а дойти из кабинета до экрана поездки было нечем. Теперь как в приложении: едущим —
//  «Открыть поездку», звёзды — только после завершения.
//
//  Чего в вебе не было. Водитель не мог ни подтвердить бронь
//  (а до подтверждения пассажиру не открываются телефон и точка
//  сбора), ни отметить, что человек не вышел, ни поставить оценку.
//  То есть половина того, что делает попутку «между своими»,
//  работала только в приложении (сверка с Android, 2026-08-30).
//
//  Телефонов в этом списке нет: он про решения, а не про контакты.
//
//  Посадку отмечает ВОДИТЕЛЬ (решение 17.10.2026): у подтверждённого пассажира «Сел» рядом
//  с «Не вышел», «в пути» — «Отменить» в первые 5 минут, позже — разбор (DriverBoarding.tsx).
//
//  «Не вышел» — через 15 минут после выезда и с вопросом «Точно?» (решение 18.10.2026, образец
//  BlaBlaCar): срок приходит от сервера (`no_show_at`), экран — DriverNoShow.tsx. На поездке с
//  остановками — только после «Подъезжаю» по этой брони: она тут же, на месте «Не вышел».
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  fetchDriverBookings,
  markArriving,
  rateBooking,
  type DriverBookingRow,
} from "../api/bookings";
import { DriverProposalAnswer } from "./DriverProposalAnswer";
import { DetourFallbackOffer } from "./DetourFallbackOffer";
import { DriverDetourRefusal } from "./DriverDetourRefusal";
import type { DetourKind } from "../api/bookingDetour";
import { LoadingList } from "./States";
import { IconProfile, IconStar } from "./Icons";
import FileIncidentCard from "./FileIncidentCard";
import DriverBoarding from "./DriverBoarding";
import { BookingChildRestraintSummary } from "./BookingChildRestraint";
import { ChildRestraintRefusal } from "./ChildRestraintRefusal";
import DriverNoShow from "./DriverNoShow";
import { SectionHeader } from "./cabinetUi";
import { pluralRu } from "../utils/format";
import { BookingCompositionSummary } from "./BookingComposition";
import { BookingSegmentNote } from "./PickupStopChoice";
import { RoadwayBookingSummary } from "./RoadwayPinChoice";
import { beginDriverClick, finishDriverClick } from "../utils/driverActions";
import { rideShareKeep, subscribeRideShare, takeRidingFocus } from "../utils/rideShareStore";
import RideShareNote from "./RideShareNote";
import { BookingTraveler } from "./BookingTraveler";
import { useVisibleInterval } from "../utils/useVisibleInterval";
import { JointDetourCapActions } from "./JointDetourCapActions";
import { DriverStageRecovery } from "./DriverStageRecovery";
import { useDriverStages } from "../utils/useDriverStages";
import { completedContactsVisible, useCompletedContactExpiry } from "../utils/completedBookingPrivacy";
import { SeasonalDetourNotice } from "./SeasonalDetourNotice";
import { MeetingMapButton } from "./MeetingMapButton";
import { createOutboxId, enqueue } from "../utils/outbox";

/** RS-03 А: точное место встречи/высадки пассажира для водителя.
 *  До подтверждения — только факт «место указано»; при confirmed/onboard — ориентир/пояснение
 *  и «Маршрут» (Яндекс.Карты); после поездки — «место было указано». */
function MeetingPointNote({ b, onChanged }: { b: DriverBookingRow; onChanged: () => void }) {
  const { appText, lang } = useLang();
  const open = b.status === CONFIRMED || b.status === ONBOARD;
  if (!open) {
    if (b.paused_points?.length) return <>{b.paused_points.map(kind => <SeasonalDetourNotice key={kind} kind={kind} />)}</>;
    if (!b.meeting_point_set) return null;
    return (
      <div className="list-row__sub muted">
        {b.status === DONE || String(b.status) === "cancelled"
          ? appText("Место было указано", "Урын күрһәтелгәйне")
          : appText("Место указано — откроется после подтверждения", "Урын күрһәтелгән — раҫлағандан һуң асыла")}
      </div>
    );
  }
  const isBa = lang === "ba";
  const meetParts = [
    isBa ? (b.meet_landmark_ba || b.meet_landmark_ru || "") : (b.meet_landmark_ru || ""),
    b.meet_note || "",
  ].filter(Boolean);
  const alightParts = [
    isBa ? (b.alight_landmark_ba || b.alight_landmark_ru || "") : (b.alight_landmark_ru || ""),
    b.alight_note || "",
  ].filter(Boolean);
  return (
    <div className="list-row__sub">
      {b.paused_points?.map(kind => <SeasonalDetourNotice key={kind} kind={kind} />)}
      {meetParts.length > 0 && <div>{meetParts.join(" · ")}</div>}
      {b.meet_lat != null && b.meet_lng != null && (
        <MeetingMapButton bookingId={b.booking_id} role="driver" version={b.meeting_version ?? 0}
          kind="pickup" lat={b.meet_lat} lng={b.meet_lng}
          label={appText("Маршрут к точке →", "Нөктәгә маршрут →")} onChanged={onChanged} />
      )}
      {alightParts.length > 0 && <div>{appText("Высадить: ", "Төшөрөргә: ")}{alightParts.join(" · ")}</div>}
      {b.alight_lat != null && b.alight_lng != null && (
        <MeetingMapButton bookingId={b.booking_id} role="driver" version={b.meeting_version ?? 0}
          kind="dropoff" lat={b.alight_lat} lng={b.alight_lng}
          label={appText("Маршрут к месту высадки →", "Төшөү урынына маршрут →")} onChanged={onChanged} />
      )}
    </div>
  );
}

/** Подтверждённая бронь — по ней можно отметить посадку («Сел») или неявку. */
const CONFIRMED = "confirmed";
/** Посадка отмечена («Сел», с 17.10.2026 — водителем). Неявку сервер не примет (409, решение
 *  14.10.2026): промах — «Отменить» в первые минуты, позже спор решает разбор, а не кнопка. */
const ONBOARD = "onboard";
/** Поездка завершена — только её и можно оценить (иначе рейтинг накручивается без поездки). */
const DONE = "done";
const NO_ROWS: DriverBookingRow[] = [];

/** @param onOpenTrip «Открыть поездку» — экран поездки водителя по этой брони (Android onOpenTrip). */
export default function DriverPassengers({ onOpenTrip, reloadKey = 0 }: { onOpenTrip: (bookingId: number) => void; reloadKey?: number }) {
  const { appText } = useLang();
  const [boot, setBoot] = useState<"loading" | "ready" | "hidden">("loading");
  const session = getSessionGeneration();
  const [loaded, setLoaded] = useState<{ session: string; rows: DriverBookingRow[] }>({ session, rows: NO_ROWS });
  const rows = loaded.session === session ? loaded.rows : NO_ROWS;
  useCompletedContactExpiry(rows.map(row => row.status === "done" ? row.completedContactDeadline : undefined));
  const [busyId, setBusyId] = useState<number | null>(null);
  const [restraintBlocked, setRestraintBlocked] = useState<Record<number, boolean>>({});
  const [note, setNote] = useState("");
  /** Оценка в ДВА шага, как в Android (ProfileScreen.kt): выбрал звёзды → «Отправить оценку».
   *  Раньше первое касание сразу уходило на сервер: промахнулся по первой звезде — человеку
   *  упала единица, и вернуть было нечем. Здесь — выбранные, но ещё не отправленные звёзды
   *  по брони (0 — ничего не выбрано). Бронь без оценки редактируется сразу, с оценкой —
   *  после «Изменить». */
  const [picked, setPicked] = useState<Record<number, number>>({});
  /** Оценки, которые уходят прямо сейчас: блокировка у каждой карточки своя, как в Android. */
  const [sendingIds, setSendingIds] = useState<number[]>([]);
  /** «Спасибо» или причина отказа — у самой карточки, а не внизу блока (там её не видно). */
  const [rateNote, setRateNote] = useState<{ id: number; text: string } | null>(null);
  /** Куда вернуть фокус клавиатуры, когда нажатая кнопка исчезла. */
  const [focusAfter, setFocusAfter] = useState<{ id: number; to: "stars" | "edit" } | null>(null);
  /** По какой брони открыт «Сообщить о проблеме» и по каким разбор уже открыт. */
  const [disputeId, setDisputeId] = useState<number | null>(null);
  const [filedIds, setFiledIds] = useState<number[]>([]);

  const rowsRequest = useRef(0);
  const load = useCallback((signal?: AbortSignal) => {
    const request = ++rowsRequest.current;
    fetchDriverBookings(signal)
      .then((r) => {
        if (signal?.aborted || request !== rowsRequest.current || session !== getSessionGeneration()) return;
        setLoaded({ session, rows: r });
        setBoot("ready");
      })
      .catch((e) => {
        if (signal?.aborted || request !== rowsRequest.current || session !== getSessionGeneration() || e?.name === "AbortError") return;
        // Нет ручки или нет поездок — блок просто не появляется. Пустая карточка
        // «пассажиров нет» в кабинете, где и поездок ещё нет, только мешает.
        setBoot("hidden");
      });
  }, [session]);

  useEffect(() => {
    if (!focusAfter || typeof document === "undefined") return;
    const card = document.querySelector(`[data-rate-card="${focusAfter.id}"]`);
    // Только если фокус был в этой карточке или потерян: человек уже в соседней — не уводим его
    // и не прокручиваем страницу (ответ по первой оценке пришёл, пока он выбирал звёзды во второй).
    const active = document.activeElement;
    if (active && active !== document.body && !card?.contains(active)) {
      setFocusAfter(null);
      return;
    }
    // На выбранную звезду (её стрелками можно сразу поменять), иначе на первую; после правки — на «Изменить».
    const el =
      focusAfter.to === "stars"
        ? (card?.querySelector<HTMLElement>('.rate-star[aria-pressed="true"]') ?? card?.querySelector<HTMLElement>(".rate-star:not(:disabled)"))
        : card?.querySelector<HTMLElement>(".rate-edit");
    el?.focus({ preventScroll: true });
    setFocusAfter(null);
  }, [focusAfter]);

  useEffect(() => {
    const ac = new AbortController();
    load(ac.signal);
    return () => ac.abort();
  }, [load, reloadKey]);

  /** После «Сел» / «Отменить» — перечитать список (без аргументов: ответ действия не сигнал отмены). */
  const reload = useCallback(() => load(), [load]);
  function onFallbackChanged(bookingId: number, acceptedKind?: DetourKind) {
    if (session !== getSessionGeneration()) return;
    if (acceptedKind) {
      setLoaded(current => current.session === session ? {
        session,
        rows: current.rows.map(row => row.booking_id !== bookingId ? row : acceptedKind === "pickup"
          ? { ...row, meet_lat: null, meet_lng: null, meet_note: "", meet_landmark_ru: "", meet_landmark_ba: "" }
          : { ...row, alight_lat: null, alight_lng: null, alight_note: "", alight_landmark_ru: "", alight_landmark_ba: "" }),
      } : current);
    }
    reload();
  }
  const stages = useDriverStages();
  useVisibleInterval(10000, reload, rows.some(row => row.status === "pending" || row.status === CONFIRMED || row.status === ONBOARD || Boolean(row.traveler_name)));

  const pendingAction = useRef<{ ticket: ReturnType<typeof beginDriverClick> } | null>(null);
  useEffect(() => {
    setBusyId(null);
    setNote("");
    return () => {
      const action = pendingAction.current;
      pendingAction.current = null;
      finishDriverClick(action?.ticket, false);
    };
  }, [session]);
  const [rideOn, setRideOn] = useState<string | null>(null);
  useEffect(() => subscribeRideShare((s) => setRideOn(s.ride && s.bookingId !== null ? s.grantId ?? String(s.bookingId) : null)), []);
  useEffect(() => {
    const release = rideShareKeep(rows);
    return () => release?.();
  }, [rows, rideOn]);
  useEffect(() => {
    if (boot !== "ready" || takeRidingFocus() !== true || typeof document === "undefined") return;
    const anchor = document.querySelector<HTMLElement>("[data-riding-anchor]");
    const still = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    anchor?.scrollIntoView?.({ behavior: still ? "auto" : "smooth", block: "start" });
  }, [boot]);

  /** `done` — что сказать после успеха (как тост в приложении: «Пассажир уведомлён»). */
  async function act<T>(
    id: number, fn: () => Promise<T>, fail: { ru: string; ba: string },
    done?: { ru: string; ba: string }, gps?: { rideId: number; closing: boolean },
    accepted: (result: T) => boolean = () => true,
    saveOffline?: () => Promise<void>,
  ) {
    if (pendingAction.current || busyId || session !== getSessionGeneration()) return;
    const action = { ticket: gps ? beginDriverClick(id, gps.rideId, gps.closing) : null };
    pendingAction.current = action;
    const isCurrent = () => pendingAction.current === action && session === getSessionGeneration();
    const finish = (succeeded: boolean) => {
      const ticket = action.ticket;
      action.ticket = null;
      finishDriverClick(ticket, succeeded);
    };
    setBusyId(id);
    setNote("");
    try {
      const result = await fn();
      if (!isCurrent()) return;
      const succeeded = accepted(result);
      finish(succeeded);
      if (succeeded && done) setNote(appText(done.ru, done.ba));
      load();
    } catch (e) {
      if (saveOffline && e instanceof ApiError && e.status === 0 && session === getSessionGeneration()) {
        try {
          await saveOffline();
          if (isCurrent()) setNote(appText("Нет сети — отправим позже", "Селтәр юҡ — һуңыраҡ ебәрербеҙ"));
        } catch {
          if (isCurrent()) setNote(appText(fail.ru, fail.ba));
        }
        return;
      }
      if (!isCurrent()) return;
      finish(false);
      setNote(e instanceof ApiError && e.message ? e.message : appText(fail.ru, fail.ba));
      // 409 — состояние брони ушло вперёд (посадку отметили с другого телефона, пока список
      // висел): перечитываем, и вместо «Не вышел» появляется «Пассажир в машине».
      if (e instanceof ApiError && e.status === 409) load();
    } finally {
      if (pendingAction.current === action) {
        finish(false);
        pendingAction.current = null;
        setBusyId(null);
      }
    }
  }

  function arrive(b: DriverBookingRow) {
    const version = b.meeting_version ?? 0;
    const key = createOutboxId();
    void act(
      b.booking_id, () => markArriving(b.booking_id, version, key),
      { ru: "Не удалось сохранить статус. Проверь сеть.", ba: "Хәлде һаҡлап булманы. Селтәрҙе тикшер." },
      { ru: "Пассажир уведомлён", ba: "Пассажир хәбәрҙар ителде" },
      { rideId: b.ride_id ?? 0, closing: false }, undefined,
      () => enqueue(b.booking_id, "driver_status", "arriving", key, version),
    );
  }

  async function sendRating(b: DriverBookingRow, n: number) {
    const id = b.booking_id;
    if (sendingIds.includes(id)) return;
    setSendingIds((ids) => [...ids, id]);
    setRateNote(null);
    try {
      await rateBooking(id, n);
      if (session !== getSessionGeneration()) return;
      // Сразу показываем поставленную (сервер вернёт её же как my_stars при перечитывании).
      setLoaded(current => current.session === session ? {
        session, rows: current.rows.map(row => row.booking_id === id ? { ...row, my_stars: n } : row),
      } : current);
      setPicked(({ [id]: _sent, ...rest }) => rest);
      setRateNote({ id, text: appText("Спасибо за оценку", "Баһа өсөн рәхмәт") });
      setFocusAfter({ id, to: "edit" });
      load();
    } catch (e) {
      if (session !== getSessionGeneration()) return;
      // Не ушло — возвращаем как было: на экране не должна остаться «поставленная» оценка,
      // которой нет на сервере.
      setPicked((p) => ({ ...p, [id]: b.my_stars }));
      setFocusAfter({ id, to: "stars" });   // нажатая «Отправить» исчезла — фокус не улетает в начало страницы
      setRateNote({
        id,
        text: e instanceof ApiError && e.message ? e.message : appText("Не получилось оценить", "Баһалап булманы"),
      });
      if (e instanceof ApiError && e.status === 409) load();
    } finally {
      setSendingIds((ids) => ids.filter((x) => x !== id));
    }
  }

  /** «4 звезды» / «4 йондоҙ» — как `starsText` в Android. */
  const starsText = (n: number) => appText(`${n} ${pluralRu(n, "звезда", "звезды", "звёзд")}`, `${n} йондоҙ`);

  if (boot === "hidden" && !stages.pending.length && !stages.notice && !stages.loadFailed) return null;
  if (boot === "loading") return <LoadingList count={1} />;
  // Брони, ждущие ответа, показывает блок «Ждут твоего ответа» ВЫШЕ — он про срочное:
  // пока водитель молчит, человек не знает, поедет он или нет. Здесь остальные.
  // Показывать их в двух местах значило бы две кнопки «Подтвердить» на одном экране.
  // Едут прямо сейчас: подтверждённые и уже в пути. Оценивать их нельзя (поездка не
  // состоялась — сервер вернёт 409), а вот «Сел» и «пассажир не вышел» нужны именно тут.
  const riding = rows.filter((b) => String(b.status) === CONFIRMED || String(b.status) === ONBOARD);
  // Оценивать можно ТОЛЬКО завершённые поездки. Отменённые не показываем вовсе: ни открыть,
  // ни оценить их нельзя.
  const ratable = rows.filter((b) => String(b.status) === DONE);
  if (riding.length === 0 && ratable.length === 0 && !stages.pending.length && !stages.notice && !stages.loadFailed) return null;

  /** Имя, рейтинг и маршрут — одинаково в обоих разделах (Android PassengerRow). */
  const passengerMain = (b: DriverBookingRow) => (
    <div className="list-row__main">
      <div className="repeat-route">
        <IconProfile size={18} />
        {!b.traveler_name && <span>{b.passenger_name}</span>}
        {b.passenger_rating != null && (
          <span className="taxi-driver__rating">
            <IconStar size={14} /> {b.passenger_rating.toFixed(1)}
          </span>
        )}
      </div>
      <BookingTraveler
        name={b.traveler_name}
        bookedBy={b.passenger_name}
        deadline={b.travelerNameDeadline}
        fallback={b.traveler_name && b.passenger_name ? <p className="list-row__sub">{b.passenger_name}</p> : null}
      />
      <div className="list-row__sub">{b.route}</div>
      {/* RS-02 А: сколько мест и за сколько — водитель видит до подтверждения («1 место · 300 ₽»). */}
      {(b.seats ?? 0) > 0 && (
        <div className="list-row__sub">
          {appText(`${b.seats} ${pluralRu(b.seats!, "место", "места", "мест")} · ${b.price} ₽`, `${b.seats} урын · ${b.price} ₽`)}
        </div>
      )}
      {(b.status !== "done" || completedContactsVisible(b.completedContactDeadline)) &&
        (b.roadway_pin && (b.status === "confirmed" || b.status === "onboard")
          ? <RoadwayBookingSummary booking={b.roadway_pin} pausedPoints={b.paused_points} />
          : <BookingSegmentNote pickupStop={b.pickup_stop} dropoffStop={b.dropoff_stop} rideHasStops={b.ride_has_stops}
            from={b.from_city} to={b.to_city} pausedMeetingPoints={b.paused_points} />)}
      <MeetingPointNote b={b} onChanged={reload} />
      <BookingCompositionSummary seats={b.seats ?? 0} travelerCount={b.traveler_count} baggageSeats={b.baggage_seats} />
      <BookingChildRestraintSummary mode={b.child_restraint_mode} status={b.status}
        request={b.child_restraint_request} confirmed={b.child_restraint_confirmed} />
      <DriverProposalAnswer key={`${session}:${b.booking_id}`} b={b} onDone={reload} />
    </div>
  );

  return (
    <>
      <DriverStageRecovery stages={stages} onChanged={reload} />
      {riding.length > 0 && (
        <>
          <div data-riding-anchor=""><SectionHeader
            title={appText("Едут с тобой", "Һинең менән баралар")}
            subtitle={appText(
              "Поездка ещё не закончилась. Оценить сможешь, когда завершишь рейс.",
              "Сәфәр әле тамамланманы. Рейсты тамамлағас баһалай алаһың."
            )}
          /><RideShareNote /></div>
          <div className="list">
            {riding.map((b) => {
              const st = String(b.status);
              const pickupPaused = b.paused_points?.includes("pickup") === true;
              const stageBlocked = !stages.ready || stages.busy || stages.pending.some(row => row.bookingId === b.booking_id) ||
                restraintBlocked[b.booking_id] === true;
              return (
                <div key={b.booking_id} className="list-row list-row--stack">
                  {passengerMain(b)}
                  {st === CONFIRMED && b.route_detour &&
                    <DetourFallbackOffer bookingId={b.booking_id} role="driver" meetingVersion={b.meeting_version}
                      onChanged={kind => onFallbackChanged(b.booking_id, kind)} />}
                  <DriverDetourRefusal bookingId={b.booking_id} role="driver"
                    canCheckCurrent={st === CONFIRMED && b.route_detour === true}
                    scope={JSON.stringify([st, b.meeting_version])}
                    onChanged={kind => onFallbackChanged(b.booking_id, kind)} />
                  <JointDetourCapActions key={`${session}:${b.booking_id}:joint-cap`} bookingId={b.booking_id} role="driver"
                    revision={JSON.stringify([st, b.meeting_version])} canCheckCurrent={b.route_detour === true} />

                  {/* Экран поездки водителя: статусы «Выехал / Подъезжаю», чат, точка для пассажира. */}
                  <button type="button" className="btn-primary trip-btn" onClick={() => onOpenTrip(b.booking_id)}>
                    {appText("Открыть поездку", "Сәфәрҙе асыу")}
                  </button>

                  <ChildRestraintRefusal bookingId={b.booking_id} available={st === CONFIRMED && b.child_restraint_refusal_available === true}
                    disabled={busyId === b.booking_id || !stages.ready || stages.busy || stages.pending.some(row => row.bookingId === b.booking_id)}
                    onChanged={reload} onBlocked={blocked => setRestraintBlocked(previous => previous[b.booking_id] === blocked
                      ? previous : { ...previous, [b.booking_id]: blocked })} />
                  {/* Посадку отмечает водитель: «Сел» рядом с «Не вышел» (решение 17.10.2026). */}
                  {st === CONFIRMED && !pickupPaused && (
                    <DriverBoarding bookingId={b.booking_id} rideId={b.ride_id} status={st} onChanged={reload} onError={setNote}
                      boardingBlocked={stageBlocked}
                      onBoard={async () => {
                        const result = await stages.advance(b.booking_id, "boarded");
                        if (result?.state !== "applied") return undefined;
                        const fresh = result.trip;
                        if (!fresh || fresh.status !== "onboard") {
                          reload();
                          return undefined;
                        }
                        return { ...fresh, ok: true, boarding_undo_sec: fresh.boarding_undo_sec ?? 0 };
                      }} />
                  )}

                  {/* Не вышел. Отдельно от обычной отмены: это сигнал доверия, и водитель
                      не должен выбирать между «соврать, что отменил сам» и «промолчать».
                      Не раньше срока от сервера (`no_show_at`: выезд или «Подъезжаю» + 15 минут, решения
                      18.10.2026): до него — неактивная кнопка и подпись «можно отметить с …», после —
                      кнопка и вопрос «Точно?»; на поездке с остановками сначала «Подъезжаю». */}
                  {st === CONFIRMED && !pickupPaused && (
                    <DriverNoShow
                      bookingId={b.booking_id} control={b} onRefresh={reload}
                      noShowAt={b.no_show_at}
                      noShowWaitSec={b.no_show_wait_sec}
                      needsArriving={b.no_show_needs_arriving === true}
                      arrivingOpensAt={b.arriving_opens_at}
                      arrivingWaitSec={b.arriving_wait_sec}
                      busy={busyId === b.booking_id || stageBlocked}
                      onConfirm={() => {
                        if (stageBlocked) return;
                        void act(
                          b.booking_id, () => stages.advance(b.booking_id, "no_show"),
                          { ru: "Не получилось отметить. Проверь сеть.", ba: "Билдәләп булманы. Селтәрҙе тикшер." },
                          undefined, { rideId: b.ride_id ?? 0, closing: true },
                          outcome => outcome?.state === "applied" && outcome.trip?.status === "cancelled",
                        );
                      }}
                      onArriving={() => { if (!stageBlocked) arrive(b); }}
                    />
                  )}

                  {/* В пути: «Пассажир в машине» и «Отменить» в первые 5 минут — промахнулся
                      карточкой. Дальше неявку не ставим: если посадки не было, водитель открывает
                      двусторонний разбор, решает админ. */}
                  {st === ONBOARD && (
                    <DriverBoarding
                      bookingId={b.booking_id}
                      rideId={b.ride_id}
                      status={st}
                      undoSec={b.boarding_undo_sec ?? 0} undoTerms={b}
                      onChanged={reload}
                      onError={setNote}
                    >
                      <div className="list-row__sub" role="note">
                        {appText(
                          "Если пассажир на самом деле не садился — сообщи о проблеме, разберёмся.",
                          "Пассажир ысынлап ултырмаған булһа — проблема тураһында хәбәр ит, тикшерербеҙ."
                        )}
                      </div>
                      {filedIds.includes(b.booking_id) && (
                        <div className="notice" role="status">
                          {appText(
                            "Разбор открыт. Позовём пассажира объясниться, а решение объясним обеим сторонам.",
                            "Ҡарау асылды. Юлсыны аңлатырға саҡырабыҙ, ә ҡарарҙы ике яҡҡа ла аңлатабыҙ."
                          )}
                        </div>
                      )}
                      {!filedIds.includes(b.booking_id) && b.passenger_id != null && (
                        disputeId === b.booking_id ? (
                          <FileIncidentCard
                            respondentId={b.passenger_id}
                            respondentName={b.passenger_name}
                            bookingId={b.booking_id}
                            initialType="passenger_no_show"
                            onCancel={() => setDisputeId(null)}
                            onFiled={() => {
                              setDisputeId(null);
                              setFiledIds((ids) => [...ids, b.booking_id]);
                            }}
                            onError={setNote}
                          />
                        ) : (
                          <button
                            type="button"
                            className="btn-soft btn-soft--sm"
                            onClick={() => {
                              setNote("");
                              setDisputeId(b.booking_id);
                            }}
                          >
                            {appText("Сообщить о проблеме", "Проблема тураһында хәбәр итергә")}
                          </button>
                        )
                      )}
                    </DriverBoarding>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}

      {ratable.length > 0 && (
        <>
          <SectionHeader
            title={appText("Пассажиры — оцените после поездки", "Пассажирҙар — сәфәрҙән һуң баһалағыҙ")}
            subtitle={appText(
              "Честные оценки берегут круг «своих» — их видят другие водители.",
              "Ғәҙел баһалар «үҙебеҙҙекеләр» түңәрәген һаҡлай — башҡа йөрөтөүселәр ҙә күрә."
            )}
          />
          <div className="list">
            {ratable.map((b) => {
              const id = b.booking_id;
              const editing = b.my_stars === 0 || id in picked;
              const stars = editing ? (picked[id] ?? 0) : b.my_stars;
              const sending = sendingIds.includes(id);
              return (
                <div key={id} className="list-row list-row--stack" data-rate-card={id}>
                  {passengerMain(b)}
                  <button type="button" className="btn-primary trip-btn" onClick={() => onOpenTrip(id)}>
                    {appText("Открыть поездку", "Сәфәрҙе асыу")}
                  </button>
                  {/* Сервер разрешает оценку изменить — значит, и здесь это не тупик. */}
                  <div className="rate-row">
                    <div className="rate-stars rate-stars--sm" role="group" aria-label={appText("Оценка пассажира", "Пассажир баһаһы")}>
                      {[1, 2, 3, 4, 5].map((n) => (
                        <button
                          key={n}
                          type="button"
                          className={"rate-star" + (n <= stars ? " is-on" : "")}
                          aria-label={starsText(n)}
                          aria-pressed={editing ? n === stars : undefined}
                          disabled={!editing || sending}
                          onClick={() => setPicked((p) => ({ ...p, [id]: n }))}
                        >
                          <IconStar size={20} />
                        </button>
                      ))}
                    </div>
                    {!editing && (
                      <button
                        type="button"
                        className="btn-soft btn-soft--sm rate-edit"
                        onClick={() => {
                          setPicked((p) => ({ ...p, [id]: b.my_stars }));
                          setRateNote(null);
                          setFocusAfter({ id, to: "stars" });
                        }}
                      >
                        {appText("Изменить", "Үҙгәртеү")}
                      </button>
                    )}
                  </div>
                  {/* Подпись под звёздами — состояние словами; читалке экрана она же читает оценку. */}
                  <div className="list-row__sub" aria-live="polite">
                    {!editing
                      ? appText(`Твоя оценка: ${starsText(stars)}`, `Һинең баһаң: ${starsText(stars)}`)
                      : stars === 0
                        ? appText("Выбери оценку", "Баһа һайла")
                        : appText(`Выбрано ${starsText(stars)} — подтверди`, `${starsText(stars)} һайланды — раҫла`)}
                  </div>
                  {editing && stars > 0 && (
                    <div className="rate-confirm">
                      <button type="button" className="btn-primary" disabled={sending} onClick={() => void sendRating(b, stars)}>
                        {sending ? appText("Отправляем…", "Ебәрәбеҙ…") : appText("Отправить оценку", "Баһаны ебәреү")}
                      </button>
                      {/* «Отмена» — только когда есть что вернуть: уже поставленную раньше оценку. */}
                      {b.my_stars > 0 && (
                        <button
                          type="button"
                          className="btn-soft"
                          disabled={sending}
                          onClick={() => {
                            setPicked(({ [id]: _dropped, ...rest }) => rest);
                            setFocusAfter({ id, to: "edit" });
                          }}
                        >
                          {appText("Отмена", "Кире алыу")}
                        </button>
                      )}
                    </div>
                  )}
                  {rateNote?.id === id && (
                    <div className="notice" role="status">
                      {rateNote.text}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}

      {note && (
        <div className="notice" role="status">
          {note}
        </div>
      )}
    </>
  );
}
