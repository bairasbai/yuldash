// Модель поездки — зеркало backend RideOut (app/schemas.py).
// Оставлены поля, нужные первому экрану-ленте; остальные добавим по мере надобности.
import { apiCommand, apiGet, apiPost } from "./client";
import type { TripPassOwner } from "../utils/tripPass";
import { cancelRide as cancelDriverRide } from "./driver";

import type { ChildRestraintCount } from "./bookings";
import type { DriverPayMethod } from "./driverPaySettings";

export type RideCategory =
  | "regular"
  | "hospital"
  | "parcel"
  | "cargo"
  | "urgent";

export interface RideSeatReview {
  seats: number;
  terms_version: number;
  confirmed: boolean;
}

export interface CodriverSummary {
  name: string;
  verified: boolean;
}

export interface Ride {
  driver_pay_methods?: DriverPayMethod[];
  card_payment?: false;
  id: number;
  driver_id: number;
  from_city: string;
  to_city: string;
  waypoints?: string;
  /** Authoritative match from the feed; absent for a direct, unfiltered lookup. */
  matched_stop?: string | null;
  matched_from_start?: boolean;
  matched_dropoff_stop?: string | null;
  matched_to_end?: boolean;
  depart_at: string; // ISO
  seats_total: number;
  seats_left: number;
  price: number; // ₽
  category: RideCategory;
  comment: string;
  pickup?: string;
  women_only?: boolean;
  baggage?: boolean;
  child_seat?: boolean;
  child_restraint_stock?: ChildRestraintCount | null;
  pets_allowed?: boolean;
  quiet?: boolean; // тихая поездка: без лишних разговоров и громкой музыки
  air_conditioner?: boolean; // кондиционер в салоне
  smoking?: boolean; // в поездке можно курить (нет поля = нельзя: так же читает приложение)
  /**
   * Водитель не берёт пассажиров младше 18 без сопровождения взрослого.
   *
   * Клиент по этому флагу прячет отметку «еду младше 18» и объясняет почему —
   * иначе подросток бронирует, а на месте выясняется, что везти его не будут.
   */
  no_minors?: boolean;
  /** «Сзади максимум двое» — мест не больше 3 (сервер режет). */
  back_max_two?: boolean;
  /** Водитель предлагает переднее место (false — спереди едет свой человек). */
  front_seat_available?: boolean;
  /** Переднее уже обещано другому пассажиру (живая бронь с front_seat). */
  front_seat_taken?: boolean;
  boosted?: boolean;
  status?: "active" | "done" | "cancelled" | string; // есть в /driver/rides (RideOut)
  driver_name: string;
  codriver?: CodriverSummary | null;
  codriver_crew_version?: number | null;
  driver_rating: number;
  driver_rating_count?: number;
  driver_verified: boolean;
  driver_car: string;
  driver_avatar?: string;
  driver_online?: boolean;
  /**
   * За рулём женщина. Деликатный сигнал для пассажирок и строго по её желанию:
   * true только когда водитель сама указала пол. Мужской пол не выпячиваем —
   * «не женщина» и «не указано» для нас одно и то же.
   */
  driver_is_woman?: boolean;
  // Появляются только после подтверждённой брони (иначе пусто/0).
  pickup_lat?: number | null;
  pickup_lng?: number | null;
  driver_trips?: number;
  driver_since?: string; // "YYYY-MM"
  // RS-02 А/Б: версия условий рейса (шлём обратно при брони/правке), свободные места по
  // участкам и на участке своего запроса, цены до остановок и цена участка в целых рублях
  // (исключение D7). seats_booked — только в выдаче водителю о своём рейсе.
  terms_version?: number;
  seats_by_leg?: number[];
  seats_on_segment?: number | null;
  seats_booked?: number | null;
  series_managed?: boolean;
  has_bookings?: boolean;
  can_edit_stop_timetable?: boolean | null;
  can_edit_stops?: boolean | null;
  can_price_new_bookings_only?: boolean | null;
  can_reschedule?: boolean | null;
  can_close_detour_requests?: boolean;
  detour_requests_closed_at?: string | null;
  stop_prices?: StopPrice[];
  stop_boarding_minutes?: number[];
  has_departed?: boolean;
  boarding_closed?: boolean;
  seat_review?: RideSeatReview | null;
  direct_booking_policy_v52?: boolean;
  requires_manual_confirmation?: boolean | null;
  instant_booking_ends_at?: string | null;
  booking_server_at?: string | null;
  /** Monotonic timestamp captured before the fresh detail request. */
  bookingClockStartMs?: number;
  boarding_assistance_available?: boolean;
  traveler_count_available?: boolean;
  segment_price?: number | null;
}

/** Цена до одной остановки в целых рублях (RS-02 Б, D7) — единственная форма выдачи. */
export interface StopPrice {
  stop: string;
  price: number;
}

/**
 * Публичная лента активных поездок. Токен не обязателен: если он есть, он уходит с запросом —
 * сервер прячет заблокированных водителей и показывает «только для своих» своим (как в Android);
 * гость без токена видит публичную ленту.
 *
 * Фильтры считает СЕРВЕР, а не клиент: на 11 тысячах поездок тянуть всё и резать
 * в браузере — это лишний мегабайт трафика на телефоне в селе. Без фильтров
 * ответ отдаётся из кеша, с фильтрами — запросом в базу.
 */
export interface RidesQuery {
  from_city?: string;
  to_city?: string;
  category?: RideCategory;
  date?: string; // YYYY-MM-DD — только поездки этого дня
  seats?: number;
  women_only?: boolean;
  pets_allowed?: boolean;
  child_seat?: boolean;
  baggage?: boolean;
}

export function fetchRides(signal?: AbortSignal, q?: RidesQuery): Promise<Ride[]> {
  const p = new URLSearchParams();
  Object.entries(q ?? {}).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "" && v !== false) p.set(k, String(v));
  });
  const qs = p.toString();
  return apiGet<Ride[]>(`/rides${qs ? `?${qs}` : ""}`, { signal });
}

/**
 * Карточка поездки (GET /rides/{id}) — публичная. Токен (если есть) уходит с запросом:
 * по нему сервер решает, показывать ли «только для своих» и заблокированного водителя.
 */
export function fetchRide(id: number, signal?: AbortSignal): Promise<Ride> {
  const bookingClockStartMs = performance.now();
  return apiGet<Ride>(`/rides/${id}`, { signal, cache: "no-store" }).then(ride =>
    typeof ride.requires_manual_confirmation === "boolean" ? { ...ride, bookingClockStartMs } : ride);
}

export function updateChildRestraintStock(
  rideId: number, owner: TripPassOwner, stock: ChildRestraintCount, expectedTermsVersion: number, signal: AbortSignal,
) {
  return apiCommand<{ terms_version: number; stock: ChildRestraintCount }>(`/rides/${rideId}/child-restraint-stock`, owner, {
    method: "POST", body: JSON.stringify({ stock, expected_terms_version: expectedTermsVersion }), signal,
  });
}

export function fetchOwnedChildRestraintRide(rideId: number, owner: TripPassOwner, signal: AbortSignal) {
  return apiCommand<Ride>(`/rides/${rideId}`, owner, { method: "GET", signal });
}

// ================================================================
//  Своя поездка: править и снимать (rides.py: /rides/{id}/edit,
//  /rides/{id}/cancel). До этой волны опубликованную поездку в вебе
//  нельзя было ни исправить, ни отменить — опечатка в цене или
//  времени оставалась навсегда (сверка с Android, 2026-08-30).
// ================================================================

/**
 * Что можно поправить. Все поля необязательные — меняется только присланное.
 *
 * Правила честности перед пассажирами держит сервер: пока живых броней нет — можно всё;
 * когда есть — только комментарий и цену ВНИЗ. Время и места при бронях менять нельзя:
 * условия «купленного» не ухудшают, для этого есть отмена рейса.
 */
export interface RideEditInput {
  price?: number;
  price_new_bookings_only?: boolean;
  waypoints?: string;
  drop_offers?: boolean;
  open_offers_version?: string;
  comment?: string;
  depart_at?: string; // ISO
  seats_total?: number;
  /** Опции мест. Обещанное пассажирам с бронью сервер забрать не даст (409). */
  back_max_two?: boolean;
  front_seat_available?: boolean;
  /** RS-02 Б: цены до остановок в порядке маршрута (целые рубли); [] — одна цена; не слать — не менять. */
  stop_prices?: number[];
  stop_boarding_minutes?: number[];
  /** RS-02 А/Б: версия условий, которую видел клиент; stale → 409 ride_terms_changed. */
  expected_terms_version?: number;
}

/** POST /rides/{id}/edit — правка своей поездки. Пассажирам с бронью уйдёт уведомление. */
export function editRide(id: number, body: RideEditInput): Promise<Ride> {
  return apiPost<Ride>(`/rides/${id}/edit`, body);
}

export function editRideStops(id: number, body: RideEditInput, owner: TripPassOwner): Promise<Ride> {
  return apiCommand<Ride>(`/rides/${id}/edit`, owner, {
    method: "POST", oneShot: true, body: JSON.stringify(body),
  });
}

export function rescheduleRide(id: number, body: {
  depart_at: string; expected_terms_version: number; stop_boarding_minutes?: number[];
}): Promise<Ride> {
  return apiPost<Ride>(`/rides/${id}/reschedule`, body);
}

export function confirmRideSeatReview(id: number, version: number): Promise<RideSeatReview> {
  return apiPost<RideSeatReview>(`/rides/${id}/seat-review`, { terms_version: version });
}

export function closeRideBoarding(id: number): Promise<Ride> {
  return apiPost<Ride>(`/rides/${id}/close-boarding`);
}

export function recordRideDeparture(id: number, owner: TripPassOwner, signal: AbortSignal) {
  return apiCommand<{ id: number; actual_departed_at: string }>(`/rides/${id}/depart`, owner, { method: "POST", signal, oneShot: true });
}

/**
 * Снять свою поездку (сломался, передумал).
 *
 * Каскад держит сервер: все живые брони → отменены, каждому пассажиру уходит
 * уведомление. Идемпотентно: повторная отмена ничего не ломает.
 */
export function cancelRide(id: number): Promise<Ride> {
  return cancelDriverRide(id);
}
