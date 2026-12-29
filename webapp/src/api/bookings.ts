// ================================================================
//  Брони и активная поездка (зеркало backend/app/routers/bookings.py
//  + оценка из family.py POST /bookings/{id}/rate).
//  Пассажир: бронирует поездку, видит детали (телефон/точка после
//  подтверждения), следит за live-статусом, показывает код посадки,
//  оценивает завершённую поездку. Квитанция — GET /trips/{id}/receipt.
// ================================================================
import { apiGet, apiPost, getAccountSession, isAccountSession } from "./client";
import { observeTripPass, observeTripPassList, readTripPassRevision, readTripPassRevisions, readTripPassStamp, revokeTripPassAccess, saveTripPassCode, saveTripPassPayment } from "../utils/offlineTripPass";
import type { TripPassOwner } from "../utils/tripPass";
import type { DetourReference } from "./incidents";
import type { CodriverSummary } from "./rides";
import type { FareReceipt } from "./detourFareAgreement";
import type { BaggageFareReceipt } from "./baggageFareAgreement";
import { emitDriverAction } from "../utils/driverActions";
import { contactDeadline, readContactClock, setCompletedContactDeadline, type CompletedContactWindow } from "../utils/completedBookingPrivacy";

export type BookingStatus =
  | "pending"
  | "confirmed"
  | "onboard"
  | "done"
  | "cancelled";
import type { DriverPayMethod } from "./driverPaySettings";

export type PayMethod = "cash" | "sbp" | "negotiate";
export type BookingMode = "instant" | "manual";
export type ChildRestraintMode = "not_needed" | "own" | "driver";
export interface ChildRestraintCount {
  seats: number;
  boosters: number;
}
/** Фаза водителя внутри активной поездки. */
export type DriverPhase = "" | "departed" | "arriving";

export interface CreateBookingInput {
  ride_id: number;
  child_restraint_mode?: ChildRestraintMode;
  child_restraint_request?: ChildRestraintCount;
  traveler_count?: number;
  baggage_seats?: number;
  boarding_assistance?: true;
  large_baggage?: boolean;
  baggage_surcharge_rubles?: number;
  baggage_fare_accepted?: true;
  route_detour?: boolean;
  /** Start by from_city name, or a published stop. Empty/absent on a route with stops means unknown. */
  pickup_stop?: string;
  dropoff_stop?: string;
  seats?: number;
  pay_method?: PayMethod;
  pay_amount?: number;
  /**
   * Едет пассажир младше 18. Тогда взрослый обязателен и назван поимённо — это не
   * бюрократия: без имени и телефона взрослого за ребёнка в дороге не отвечает никто,
   * а водитель узнаёт о подростке, только когда тот сядет в машину.
   *
   * Сервер отклонит бронь без этих полей и не даст забронировать поездку, где водитель
   * подростков без сопровождения не берёт.
   */
  minor_passenger?: boolean;
  minor_guardian_name?: string;
  minor_guardian_phone?: string;
  traveler_name?: string;
  /** «Хочу переднее место». Одно на поездку — гонку двух нажатий разводит сервер (409). */
  front_seat?: boolean;
  /** RS-02 Б: цена ЗА МЕСТО на своём участке, которую видел клиент; несовпадение → 409 price_changed. */
  expected_price?: number;
  /** RS-02 А: версия условий рейса, которую видел клиент; stale → 409 ride_terms_changed. */
  expected_terms_version?: number;
  expected_codriver_version?: number;
  expected_booking_mode?: BookingMode;
  /** RS-03 А: точное место встречи по желанию (точка на карте/курируемый ориентир + пояснение). */
  meeting?: MeetingPointInput;
  /** RS-03 А: точное место высадки по желанию. */
  alighting?: MeetingPointInput;
}

/** RS-03 А: точка встречи/высадки. lat/lng — булавка на карте; landmark_id — курируемый ориентир;
 *  note — пояснение ≤120; clear — снять ранее указанное. Пустой объект сервер читает как «нет». */
export interface MeetingPointInput {
  lat?: number;
  lng?: number;
  note?: string;
  landmark_id?: number;
  clear?: boolean;
}

/** Полная строка брони (ответ POST /bookings). */
interface ManualBookingFields {
  child_restraint_mode?: ChildRestraintMode | null;
  child_restraint_request?: ChildRestraintCount | null;
  child_restraint_confirmed?: boolean | null;
  child_restraint_terms_version?: number | null;
  traveler_count?: number | null;
  baggage_seats?: number | null;
  manual_request_expires_at?: string | null;
  large_baggage?: boolean;
  baggage_surcharge_requested?: boolean;
  route_detour?: boolean;
  boarding_assistance?: boolean;
}

export interface BookingRow extends ManualBookingFields {
  roadway_pin?: import("./roadwayPin").RoadwayBooking | null;
  id: number;
  ride_id: number;
  pickup_stop?: string | null;
  dropoff_stop?: string | null;
  passenger_id: number;
  seats: number;
  price: number;
  status: BookingStatus;
  driver_phase: DriverPhase;
  boarding_code: string;
  paid: boolean;
  pay_method: PayMethod;
  pay_amount?: number | null;
  front_seat?: boolean;
  created_at: string;
  /** Отмена после того, как телефон/чат уже открывались (B8-8) — мягкое напоминание пассажиру. */
  contact_then_cancel?: boolean;
}

/** Детали брони — экран Booking (GET /bookings/{id}/details). */
export interface BookingScheduleOffer {
  version: number;
  agreed_depart_at: string;
  new_depart_at: string;
  new_pickup_at: string;
  reply_until: string;
  holds_seat: boolean;
}

export function answerBookingSchedule(id: number, version: number, accept: boolean, generation: string) {
  return apiPost(`/bookings/${id}/reschedule-answer`, { version, accept }, { _generation: generation });
}

export interface BookingDetails extends BoardingUndoTerms, CompletedContactWindow, ManualBookingFields {
  /** Local access check for this authenticated read. */
  accessRevision?: string;
  roadway_pin?: import("./roadwayPin").RoadwayBooking | null;
  codriver?: CodriverSummary | null;
  codriver_crew_version?: number | null;
  overbooking_report_driver_id?: number | null;
  schedule_offer?: BookingScheduleOffer | null;
  driver_pay_methods?: DriverPayMethod[];
  card_payment?: false;
  /** Сервер разрешил оценку; чужие звёзды не раскрываются. */
  can_rate?: boolean;
  my_stars?: number;
  booking_id: number;
  ride_id: number;
  pickup_stop?: string | null;
  dropoff_stop?: string | null;
  ride_has_stops?: boolean;
  role: "driver" | "passenger";
  status: BookingStatus;
  contact_unlocked: boolean; // телефон/точка открыты (confirmed/onboard/done)
  from_city: string;
  to_city: string;
  depart_at: string; // ISO
  seats: number;
  price: number;
  pay_method: PayMethod;
  pay_amount?: number | null;
  driver_name: string;
  driver_verified: boolean;
  driver_phone: string; // пусто до разблокировки
  /** Телефон пассажира — только водителю и только пока связь открыта (решение 23.10.2026). */
  passenger_phone?: string;
  /** Имя пассажира для шапки чата водителя (как в приложении). Старый сервер — нет. */
  passenger_name?: string;
  traveler_name?: string | null;
  traveler_name_remaining_ms?: number | null;
  travelerNameDeadline?: number;
  /** Водитель отклонил неподтверждённую бронь (сервер решает сам) — «Водитель отклонил бронь». */
  declined?: boolean;
  driver_car: string;
  /** Госномер и цвет — чтобы сверить машину у обочины. Пусто до подтверждения брони (ПДн). */
  driver_plate?: string;
  driver_car_color?: string;
  /**
   * Едет пассажир младше 18 и кто из взрослых за него отвечает.
   *
   * Телефон взрослого приходит ТОЛЬКО водителю этой брони и только пока сделка жива:
   * отменил — номер закрывается. Это телефон человека, который в приложении не
   * зарегистрирован, согласия не давал и удалить свои данные не может.
   */
  minor_passenger?: boolean;
  minor_guardian_name?: string;
  minor_guardian_phone?: string;
  /** Пассажир просил переднее место — видят обе стороны. */
  front_seat?: boolean;
  pickup: string; // пусто до разблокировки
  pickup_lat?: number | null;
  pickup_lng?: number | null;
  from_lat?: number | null;
  from_lng?: number | null;
  to_lat?: number | null;
  to_lng?: number | null;
  /**
   * Отменили, когда пассажир был в машине (решение 23.10.2026): машина и госномер остаются пассажиру
   * (по ним родные и полиция ищут машину), телефона водителя нет. Старый сервер — поля нет.
   */
  cancelled_in_transit?: boolean;
  cancelled_in_transit_at?: string | null;
  cancelled_car_remaining_ms?: number | null;
  cancelledCarDeadline?: ReturnType<typeof contactDeadline>;
  /**
   * RS-03 А: точное место встречи/высадки брони. Пассажир видит своё; водитель — только при
   * confirmed/onboard (и теряет сразу после done/cancelled, даже в окне связи). Иначе null/"".
   * Имена с meet_/alight_: pickup_* здесь — пин сбора РЕЙСА, не пассажира.
   */
  meet_lat?: number | null;
  meet_lng?: number | null;
  meet_note?: string;
  meet_landmark_ru?: string;
  meet_landmark_ba?: string;
  meet_landmark_id?: number | null;
  alight_lat?: number | null;
  alight_lng?: number | null;
  alight_note?: string;
  alight_landmark_ru?: string;
  alight_landmark_ba?: string;
  alight_landmark_id?: number | null;
  /** Версия точек/предложения — команды смены места шлют её как base_version (RS-03 Б). */
  meeting_version?: number;
  /** Активное предложение смены места (публичные поля, без автора). */
  meeting_proposal?: MeetingProposal | null;
  paused_points?: MeetingProposal["kind"][];
}

/** RS-03 Б: предложение смены места, публичный вид. */
export interface MeetingProposal {
  proposal_id: string;
  kind: "pickup" | "dropoff";
  created_at: string;
  detour_fallback?: string;
  branch_paused?: boolean;
  point: { lat?: number | null; lng?: number | null; note?: string; landmark_id?: number | null; clear?: boolean };
}

/** Live-состояние поездки (поллинг на активном экране). */
export interface BoardingUndoTerms {
  boarding_undo_pending?: boolean;
  boarding_undo_request_id?: string | null;
  boarding_undo_wait_sec?: number;
  onboard_at?: string | null;
  boarding_undo_confirmed_id?: string | null;
  boarding_undo_onboard_at?: string | null;
}

export interface TripState extends BoardingUndoTerms, ControlCallTerms {
  child_restraint_refusal_available?: boolean;
  meeting_version?: number;
  detour_report_options?: DetourReference[];
  role: "driver" | "passenger";
  status: BookingStatus;
  driver_phase: DriverPhase;
  /** Сервер сверил «подъезжаю» с живым GPS водителя: машина правда рядом с точкой подачи. */
  arrival_verified?: boolean;
  /**
   * Ехали не одни, а теперь остались в машине вдвоём с водителем.
   *
   * Момент, когда салон пустеет, и есть точка, где человек становится уязвим, — а SOS
   * в этот момент как раз не нажимают: боятся «поднимать шум из-за слов». Поэтому здесь
   * не тревога, а тихое предложение отправить близкому ссылку. Водителю флаг не приходит
   * и обвинением не является.
   */
  alone_with_driver?: boolean;
  /**
   * Вторая сторона брони: пассажиру — водитель, водителю — пассажир. Пассажир, который ждёт
   * отметки «Сел», открывает по ней «Сообщить о проблеме». Старый сервер — нет.
   */
  peer_id?: number;
  /** Сколько секунд водитель ещё может отменить свою отметку «Сел» (пассажиру — 0). */
  boarding_undo_sec?: number;
  /** Сколько ещё пассажиру показывать «Сообщить о проблеме» после поездки и после отмены в пути (6 ч; водителю — 0). */
  problem_report_sec?: number;
  /** Отменили, когда пассажир был в машине (23.10.2026): экран не прячет помощь — SOS, «Застряли», разбор. */
  cancelled_in_transit?: boolean;
  cancelled_in_transit_at?: string | null;
}

/** Квитанция завершённой поездки (GET /trips/{id}/receipt). */
export interface TripReceipt extends CompletedContactWindow {
  detour_fare_agreement?: FareReceipt | null;
  baggage_fare_agreement?: BaggageFareReceipt | null;
  card_payment?: false;
  pickup_stop?: string | null;
  dropoff_stop?: string | null;
  my_stars?: number | null;
  /** Срок оценки ещё открыт — пассажиру квитанция предлагает «Оценить водителя» (приёмка 18.10, п.7). */
  can_rate?: boolean;
  booking_id: number;
  ride_id: number;
  role: string;
  from_city: string;
  to_city: string;
  depart_at: string;
  seats: number;
  amount: number;
  pay_method: PayMethod;
  card_payment_obligation?: boolean;
  paid: boolean;
  driver_name: string;
  driver_verified: boolean;
}

/** Элемент списка моих броней (GET /bookings/mine). */
export interface MyBooking {
  declined?: boolean;
  id: number;
  ride_id: number;
  pickup_stop?: string | null;
  dropoff_stop?: string | null;
  ride_has_stops?: boolean;
  front_seat?: boolean;
  seats: number;
  price: number;
  status: BookingStatus;
  boarding_code: string;
  pay_method: PayMethod;
  pay_amount?: number | null;
  from_city: string;
  to_city: string;
  depart_at: string;
  driver_name: string;
  driver_verified: boolean;
  /** Отменили, когда пассажир был в машине (23.10.2026). Старый сервер — поля нет. */
  cancelled_in_transit?: boolean;
  cancelled_in_transit_at?: string | null;
  onboard_at?: string | null;
  /** Водитель отклонил неподтверждённую бронь — «Отклонена», не «Отменена» (приёмка PR210). Старый сервер — поля нет. */

}

function requireCurrentBookingSession(owner: TripPassOwner | null, signal?: AbortSignal): void {
  if (signal?.aborted || (owner && !isAccountSession(owner))) {
    throw new DOMException("Booking request superseded", "AbortError");
  }
}

async function readParticipantBooking<T>(
  id: number, resource: "details" | "role", owner: TripPassOwner | null, signal?: AbortSignal,
): Promise<T> {
  try {
    return await apiGet<T>(`/bookings/${id}/${resource}`, { signal, cache: "no-store", _generation: owner?.generation });
  } catch (error) {
    // 404 can also mean an unavailable endpoint. Only a confirmed refusal revokes the pass.
    if (error instanceof Error && "status" in error && error.status === 403) {
      await revokeTripPassAccess(owner, id);
    }
    throw error;
  }
}

async function requireCurrentBookingAccess(
  owner: TripPassOwner | null, id: number, accessRevision: string | undefined, signal?: AbortSignal,
): Promise<void> {
  const current = await readTripPassStamp(owner, id);
  requireCurrentBookingSession(owner, signal);
  if (current && current.accessRevision !== accessRevision) {
    throw new DOMException("Booking access changed", "AbortError");
  }
}

function setTravelerNameDeadline(value: {
  traveler_name?: string | null; traveler_name_remaining_ms?: number | null; travelerNameDeadline?: number;
}, started: number): void {
  const remaining = value.traveler_name_remaining_ms;
  if (!value.traveler_name) return;
  if (typeof remaining !== "number" || !Number.isFinite(remaining) || remaining <= 0 || remaining > 30_000) {
    value.traveler_name = null;
    return;
  }
  value.travelerNameDeadline = started + remaining;
  if (value.travelerNameDeadline <= performance.now()) value.traveler_name = null;
}

export async function fetchBookingDetails(
  id: number,
  signal?: AbortSignal,
  saveOffline = false,
): Promise<BookingDetails> {
  const owner = getAccountSession();
  const stamp = await readTripPassStamp(owner, id);
  const started = readContactClock();
  const details = await readParticipantBooking<BookingDetails>(id, "details", owner, signal);
  setCompletedContactDeadline(details, started);
  setTravelerNameDeadline(details, started.monotonic);
  details.cancelledCarDeadline = details.status === "cancelled" && details.role === "passenger"
    ? contactDeadline(details.cancelled_car_remaining_ms, started) : undefined;
  if (details.booking_id === id && (details.role === "driver" || details.role === "passenger")) {
    const customPickup = !details.paused_points?.includes("pickup") && (
      details.meet_lat != null || details.meet_lng != null || details.meet_note ||
      details.meet_landmark_ru || details.meet_landmark_ba
    );
    const snapshot = saveOffline && details.contact_unlocked &&
      (details.status === "confirmed" || details.status === "onboard")
      ? {
          bookingId: id,
          rideId: details.ride_id,
          fromCity: details.from_city,
          toCity: details.to_city,
          departAt: details.depart_at,
          driverName: details.driver_name,
          driverCar: details.driver_car,
          driverPlate: details.driver_plate ?? "",
          driverPhone: details.driver_phone,
          pickup: details.pickup,
          savedMeeting: customPickup ? {
            ru: [details.meet_landmark_ru, details.meet_note].filter(Boolean).join(" · "),
            ba: [details.meet_landmark_ba || details.meet_landmark_ru, details.meet_note].filter(Boolean).join(" · "),
          } : undefined,
          pickupStop: details.pickup_stop,
          dropoffStop: details.dropoff_stop,
          rideHasStops: details.ride_has_stops,
          price: details.pay_amount ?? details.price,
          payMethod: details.pay_method,
          seats: details.seats,
        }
      : undefined;
    await observeTripPass(owner, id, details, stamp ?? { revision: undefined }, snapshot, signal, stamp?.pauseRevision);
  }
  await requireCurrentBookingAccess(owner, id, stamp?.accessRevision, signal);
  details.accessRevision = stamp?.accessRevision;
  return details;
}

export async function fetchTripState(id: number, signal?: AbortSignal): Promise<TripState> {
  const owner = getAccountSession();
  const stamp = await readTripPassStamp(owner, id);
  const revision = stamp ?? { revision: undefined };
  const state = await readParticipantBooking<TripState>(id, "role", owner, signal);
  if (state.role === "driver" || state.role === "passenger") await observeTripPass(owner, id, state, revision, undefined, signal);
  await requireCurrentBookingAccess(owner, id, stamp?.accessRevision, signal);
  return state;
}

export async function fetchBoardingCode(id: number, signal?: AbortSignal): Promise<{ code: string }> {
  const owner = getAccountSession();
  const revision = await readTripPassRevision(owner, id);
  const result = await apiGet<{ code: string }>(`/bookings/${id}/boarding-code`, { signal, _generation: owner?.generation });
  await saveTripPassCode(owner, id, revision, result.code, signal);
  requireCurrentBookingSession(owner, signal);
  return result;
}

export async function fetchMyBookings(signal?: AbortSignal): Promise<MyBooking[]> {
  const owner = getAccountSession();
  const revisions = await readTripPassRevisions(owner);
  const rows = await apiGet<MyBooking[]>("/bookings/mine", { signal, _generation: owner?.generation });
  await observeTripPassList(owner, rows.map(row => ({ ...row, role: "passenger" })), signal, revisions);
  requireCurrentBookingSession(owner, signal);
  return rows;
}

/**
 * Причины отмены поездки пассажиром — те же три кода и подписи, что в Android
 * (BookingActiveTripScreen.kt, диалог «Отменить поездку?»). Коды — из белого списка сервера
 * `safety_logic.CANCEL_REASONS`: незнакомый код сервер свёл бы к «other», и водитель не узнал бы,
 * почему место освободилось. Причина по желанию: пустая строка = «не указана».
 */
export const CANCEL_REASONS = [
  { code: "plans_changed", ru: "Планы поменялись", ba: "Пландар үҙгәрҙе" },
  { code: "found_other", ru: "Нашёл другой вариант", ba: "Башҡа юл таптым" },
  { code: "driver_no_response", ru: "Водитель не отвечает", ba: "Йөрөтөүсе яуап бирмәй" },
] as const;

export type CancelReason = (typeof CANCEL_REASONS)[number]["code"] | "";

/** Зафиксировать договорённость об оплате (способ/сумма). */
export async function setPayAgreement(
  id: number,
  pay_method?: PayMethod | null,
  pay_amount?: number | null
): Promise<{ ok: boolean; pay_method: PayMethod; pay_amount?: number | null }> {
  const owner = getAccountSession();
  const revision = await readTripPassRevision(owner, id);
  const result = await apiPost<{ ok: boolean; pay_method: PayMethod; pay_amount?: number | null }>(
    `/bookings/${id}/pay-agreement`, { pay_method, pay_amount }, { _generation: owner?.generation });
  await saveTripPassPayment(owner, id, revision, result.pay_method, result.pay_amount);
  return result;
}

/** Оценить вторую сторону (только завершённую поездку). 409 — ещё не done. */
export function rateBooking(
  id: number,
  stars: number,
  text = "",
  tags: string[] = []
): Promise<unknown> {
  return apiPost(`/bookings/${id}/rate`, { stars, text, tags: tags.join(",") });
}

/**
 * Быстрые метки к оценке. Список закрытый — сервер отбрасывает всё, чего тут нет
 * (`safety_logic.RATING_TAGS`), максимум пять.
 *
 * Смысл в том, что развёрнутый отзыв пишут единицы, а метку ставят все: из меток
 * складывается понятный портрет, который виден сразу, без чтения чужих сочинений.
 * И метки публикуются без модерации — оскорбить закрытым списком нельзя.
 *
 * Набор зависит и от оценки, и от того, кого оцениваем: «Чисто в машине»
 * пассажиру не адресуешь — машина не его.
 */
export function ratingTags(
  stars: number,
  rateeIsDriver: boolean
): { key: string; ru: string; ba: string }[] {
  if (stars >= 4) {
    return rateeIsDriver
      ? [
          { key: "polite", ru: "Вежливый", ba: "Итәғәтле" },
          { key: "ontime", ru: "Приехал вовремя", ba: "Ваҡытында килде" },
          { key: "clean", ru: "Чисто в машине", ba: "Машинала таҙа" },
          { key: "safe", ru: "Везёт аккуратно", ba: "Һаҡ йөрөтә" },
          { key: "comfortable", ru: "Ехать удобно", ba: "Барыуы уңайлы" },
        ]
      : [
          { key: "polite", ru: "Вежливый", ba: "Итәғәтле" },
          { key: "ontime", ru: "Вовремя вышел", ba: "Ваҡытында сыҡты" },
          { key: "helpful", ru: "Помог в дороге", ba: "Юлда ярҙам итте" },
        ];
  }
  return rateeIsDriver
    ? [
        { key: "late", ru: "Опоздал", ba: "Һуңланы" },
        { key: "rude", ru: "Грубый", ba: "Тупаҫ" },
        { key: "unsafe", ru: "Опасная езда", ba: "Хәүефле йөрөтөү" },
        { key: "dirty", ru: "Грязно в машине", ba: "Машинала бысраҡ" },
        { key: "detour", ru: "Вёз кругами", ba: "Урап йөрөттө" },
      ]
    : [
        { key: "late", ru: "Опоздал", ba: "Һуңланы" },
        { key: "rude", ru: "Грубый", ba: "Тупаҫ" },
      ];
}

/** Квитанция. 404 (нет эндпоинта на проде) / 409 (не завершена) → мягкая деградация. */
export async function fetchReceipt(id: number, signal?: AbortSignal): Promise<TripReceipt> {
  const started = readContactClock();
  const receipt = await apiGet<TripReceipt>(`/trips/${id}/receipt`, { signal, cache: "no-store" });
  setCompletedContactDeadline(receipt, started);
  return receipt;
}

// ================================================================
//  Что делает ВОДИТЕЛЬ со своими бронями (bookings.py: /confirm,
//  /no-show, /driver/bookings) и что делает любая сторона, когда
//  вещь осталась в машине (/lost-item).
//
//  В вебе этого не было совсем: водитель не мог ни подтвердить
//  бронь, ни отметить неявку, ни оценить пассажира после поездки
//  (сверка с Android, 2026-08-30).
// ================================================================

/**
 * Строка списка «мои пассажиры» (GET /driver/bookings). Телефонов тут нет.
 *
 * Сервер отдаёт МАССИВ таких строк, а не объект с полем `items` — проверено по
 * `bookings.driver_bookings`. При слиянии веток эта разница чуть не уехала в прод:
 * версия, ждавшая `{ items }`, всегда получала undefined, и блок «Ждут твоего ответа»
 * молчал бы при живых бронях.
 */
export interface DriverBookingRow extends BoardingUndoTerms, CompletedContactWindow, ManualBookingFields, ControlCallTerms {
  child_restraint_refusal_available?: boolean;
  roadway_pin?: import("./roadwayPin").RoadwayBooking | null;
  from_city?: string;
  to_city?: string;
  pickup_stop?: string | null;
  dropoff_stop?: string | null;
  ride_has_stops?: boolean;
  booking_id: number;
  /** Своя поездка брони: «Снять поездку» считает, кто из её пассажиров уже в машине. Старый сервер — нет. */
  ride_id?: number;
  /** Вторая сторона для «Сообщить о проблеме» (разбор по брони «в пути»). Старый сервер — нет. */
  passenger_id?: number;
  passenger_name: string;
  traveler_name?: string | null;
  traveler_name_remaining_ms?: number | null;
  travelerNameDeadline?: number;
  passenger_rating: number | null;
  route: string;
  status: BookingStatus | string;
  /** 0 = ещё не оценивал. Иначе — сколько звёзд поставил (оценку можно изменить). */
  my_stars: number;
  /** Пассажир просит переднее место — водитель видит это в заявке до решения. */
  front_seat?: boolean;
  /** RS-02 А: сколько мест занято и за сколько — водитель видит до подтверждения («1 место · 300 ₽»). */
  seats?: number;
  price?: number;
  /** Сколько секунд ещё можно отменить свою отметку «Сел» (0 — уже нельзя). Старый сервер — нет. */
  boarding_undo_sec?: number;
  /**
   * С какого момента водителю доступна «Не пришёл» (ISO UTC без «Z», как `depart_at`): выезд +
   * ожидание, которое считает сервер (решение 18.10.2026). Сайт срок не хардкодит. null/нет —
   * старый сервер или у поездки нет выезда: кнопку не прячем, последнее слово за сервером.
   * С 18.10.2026 — поздний из «выезд» и первого «Подъезжаю» по этой брони + ожидание.
   */
  no_show_at?: string | null;
  /** Сколько секунд до `no_show_at` от этого ответа (0 — срок вышел или его нечем считать). */
  no_show_wait_sec?: number;
  /**
   * Поездка с остановками, а «Подъезжаю» по этой брони ещё не было (решение 18.10.2026): неявки
   * нет, пока пассажир на остановке не получил «Водитель подъезжает». Вместо «Не вышел» —
   * «Подъезжаю» и подпись «Сначала нажми «Подъезжаю»». Старый сервер — нет поля.
   */
  no_show_needs_arriving?: boolean;
  /**
   * С какого момента можно нажать «Подъезжаю» (ISO UTC без «Z»): за 30 минут до выезда, как «Сел»
   * (приёмка PR184). Раньше сервер ответит 409 `arriving_too_early`. Старый сервер — нет поля.
   */
  arriving_opens_at?: string | null;
  /** Сколько секунд до `arriving_opens_at` от этого ответа (0 — уже можно). */
  arriving_wait_sec?: number;
  /**
   * RS-03 А: точное место встречи/высадки пассажира. Открыто водителю при confirmed/onboard
   * (для «Маршрута»); при pending — только meeting_point_set; после закрытия — ничего.
   */
  meet_lat?: number | null;
  meet_lng?: number | null;
  meet_note?: string;
  meet_landmark_ru?: string;
  meet_landmark_ba?: string;
  alight_lat?: number | null;
  alight_lng?: number | null;
  alight_note?: string;
  alight_landmark_ru?: string;
  alight_landmark_ba?: string;
  /** Пассажир указал точное место (до подтверждения виден только этот факт). */
  meeting_point_set?: boolean;
  /** Есть активное предложение смены места (RS-03 Б). */
  meeting_proposal_pending?: boolean;
  /** Активное предложение места (водителю при confirmed/onboard) + версия для CAS. */
  meeting_proposal?: MeetingProposal | null;
  meeting_version?: number;
  paused_points?: MeetingProposal["kind"][];
}

/** Брони на поездки текущего водителя — чтобы оценить пассажиров после поездки. */
/** Старое имя типа из ветки main — чтобы не переписывать импорты кабинета. */
export type DriverBooking = DriverBookingRow;

export async function fetchDriverBookings(signal?: AbortSignal): Promise<DriverBookingRow[]> {
  const owner = getAccountSession();
  const revisions = await readTripPassRevisions(owner);
  const started = readContactClock();
  const rows = await apiGet<DriverBookingRow[]>("/driver/bookings", { signal, cache: "no-store", _generation: owner?.generation });
  for (const row of rows) {
    setCompletedContactDeadline(row, started);
    setTravelerNameDeadline(row, started.monotonic);
  }
  const relevant = rows.flatMap(row => row.status === "done" || row.status === "cancelled" || row.status === "onboard"
    ? [{ id: row.booking_id, status: row.status as "done" | "cancelled" | "onboard", onboard_at: row.onboard_at }] : []);
  await observeTripPassList(owner, relevant, signal, revisions);
  requireCurrentBookingSession(owner, signal);
  return rows;
}

// ---------- RS-03 Б: смена точного места (CAS по версии; 409 meeting_point_stale — перечитать) ----------

/** Пассажир: изменить/предложить место. pending — сразу; confirmed/onboard — предложение водителю. */
export function proposeMeetingPoint(
  bookingId: number, kind: "pickup" | "dropoff", point: MeetingPointInput | null,
  baseVersion: number, proposalId?: string,
  opts?: { signal: AbortSignal; _generation: string },
): Promise<BookingRow & { already?: boolean }> {
  return apiPost(`/bookings/${bookingId}/meeting-point`, {
    kind, point: point ?? { clear: true }, base_version: baseVersion,
    ...(proposalId ? { proposal_id: proposalId } : {}),
  }, opts);
}

/** Водитель: ответ на предложение места (true — применить, false — прежнее остаётся). */
export function answerMeetingPoint(
  bookingId: number, proposalId: string, baseVersion: number, accept: boolean,
  opts?: { signal: AbortSignal; _generation: string },
): Promise<BookingRow & { already?: boolean }> {
  return apiPost(`/bookings/${bookingId}/meeting-point/answer`, {
    proposal_id: proposalId, base_version: baseVersion, accept,
  }, opts);
}

/** Пассажир: отозвать своё предложение места. */
export function withdrawMeetingPoint(
  bookingId: number, proposalId: string, baseVersion: number,
  opts?: { signal: AbortSignal; _generation: string },
): Promise<BookingRow & { already?: boolean }> {
  return apiPost(`/bookings/${bookingId}/meeting-point/withdraw`, {
    proposal_id: proposalId, base_version: baseVersion,
  }, opts);
}

/** Ответ на «Подъезжаю»: фаза и новый срок «Не вышел» (те же поля, что в строке `/driver/bookings`). */
export interface ControlCallTerms {
  control_call_required?: boolean;
  control_call_started?: boolean;
  control_call_review_pending?: boolean;
  control_call_review_continued?: boolean;
  control_call_epoch?: number | null;
  control_call_opens_at?: string | null;
  control_call_wait_sec?: number | null;
  no_show_at?: string | null;
  no_show_wait_sec?: number;
  no_show_needs_arriving?: boolean;
  arriving_opens_at?: string | null;
  arriving_wait_sec?: number;
}

export interface ArrivingResult {
  ok: boolean;
  driver_phase: string;
  no_show_at?: string | null;
  no_show_wait_sec?: number;
  no_show_needs_arriving?: boolean;
  arriving_opens_at?: string | null;
  arriving_wait_sec?: number;
}

/**
 * «Подъезжаю» с карточки «Едут с тобой» (поездка с остановками, решение 18.10.2026): пассажиру
 * уходит «Водитель подъезжает», а срок «Не вышел» считается от этого нажатия + 15 минут. Та же
 * ручка, что «Выехал/Подъезжаю» на экране поездки; повтор срок не сдвигает (сервер). Раньше чем за
 * 30 минут до выезда — 409 `arriving_too_early` (приёмка PR184): пассажиру ничего не уходит.
 */
export function markArriving(id: number, version: number, key: string): Promise<ArrivingResult> {
  const owner = getAccountSession();
  return apiPost<ArrivingResult>(
    `/bookings/${id}/driver-status`, { status: "arriving", meeting_version: version },
    { _generation: owner?.generation, idempotencyKey: key },
  )
    .then((result) => { emitDriverAction(id, false); return result; });
}

/** Ответ на «Сел» и «Отменить»: итоговый статус брони и сколько секунд ещё можно отменить. */
export interface BoardingResult extends BoardingUndoTerms {
  ok: boolean;
  status: BookingStatus;
  boarding_undo_sec: number;
}

/**
 * «Сел» — посадку отмечает ВОДИТЕЛЬ (решение 17.10.2026), не пассажир: пассажирский «Я сел»
 * можно было нажать из дома, чтобы уйти от «Не пришёл». Только подтверждённая бронь и не
 * раньше чем за 30 минут до выезда; повтор — тот же ответ. Та же ручка, что «Выехал/Подъезжаю».
 */
export function markBoarded(id: number): Promise<BoardingResult> {
  const owner = getAccountSession();
  return apiPost<BoardingResult>(`/bookings/${id}/driver-status`, { status: "boarded" }, { _generation: owner?.generation })
    .then(async result => {
      await observeTripPass(owner, id, result, undefined);
      emitDriverAction(id, false);
      return result;
    });
}

/** «Отменить» свою отметку «Сел» — промахнулся карточкой. Только в первые 5 минут (409 позже). */
export function undoBoarded(id: number): Promise<BoardingResult> {
  return apiPost<BoardingResult>(`/bookings/${id}/boarded/undo`);
}

/** Пассажир отвечает на текущий запрос исправления посадки в той же сессии. */
export async function respondBoardingUndo(id: number, requestId: string, confirm: boolean, generation: string): Promise<BoardingResult> {
  const owner = getAccountSession();
  const revision = await readTripPassRevision(owner, id);
  const result = await apiPost<BoardingResult>(`/bookings/${id}/boarded/undo/respond`, { request_id: requestId, confirm }, { _generation: generation });
  if (owner?.generation === generation) await observeTripPass(owner, id, result, revision);
  return result;
}

/**
 * «Забыл вещь в машине» — открывает чат брони на запись ещё на 48 часов.
 *
 * У такси такой выход был давно, у попутки — нет: после того как чат стали закрывать
 * через сутки, забытая сумка означала «связи с водителем больше нет».
 */
export function reportBookingLostItem(id: number): Promise<{ ok: boolean; chat_open_until: string }> {
  return apiPost(`/bookings/${id}/lost-item`);
}
