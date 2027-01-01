// ================================================================
//  Заявки пассажира (зеркало backend/app/routers/requests.py).
//  Пассажир создаёт заявку «ищу попутку», водители откликаются,
//  пассажир принимает отклик → создаётся бронь (booking_id).
// ================================================================
import { apiCommand, apiDelete, apiGet, apiPost } from "./client";
import { readListItems, type ListPayload } from "./listPayload";
import type { Ride, RideCategory } from "./rides";
import type { ChildRestraintCount } from "./bookings";

export type RequestWheelchairType = "folded" | "seated";

/** Тело создания заявки. Совпадает 1:1 с RequestIn (только нужные поля). */
export interface RequestInput {
  child_restraint_request?: ChildRestraintCount;
  from_city: string;
  to_city: string;
  desired_at?: string | null; // ISO
  seats?: number; // 1..8
  max_price?: number | null; // ₽, 0 = не важно
  category?: RideCategory;
  with_kids?: boolean;
  baggage?: boolean;
  women_only?: boolean;
  child_seat?: boolean;
  pets?: boolean;
  wheelchair?: boolean;
  wheelchair_type?: RequestWheelchairType | null;
  non_smoking?: boolean;
  air_conditioner?: boolean;
  only_trusted?: boolean;
  comment?: string;
  for_relative_name?: string | null; // заявка «за близкого» — имя того, для кого едем
  voice_url?: string | null; // ссылка на голосовое (из POST /voice)
  transcript?: string | null; // расшифровка/текст голосовой заявки
  assisted?: boolean; // режим «помощь» (пожилой/голос/за близкого) — сервер сразу зовёт админа
}

/** Полная строка заявки (ответ POST /requests, GET /requests/mine). */
export interface RideRequestRow {
  child_restraint_request?: ChildRestraintCount | null;
  can_request_child_restraint?: boolean;
  id: number;
  passenger_id: number;
  from_city: string;
  to_city: string;
  from_lat?: number | null;
  from_lng?: number | null;
  to_lat?: number | null;
  to_lng?: number | null;
  desired_at?: string | null;
  seats: number;
  max_price?: number | null;
  category: RideCategory;
  women_only: boolean;
  baggage: boolean;
  child_seat: boolean;
  pets: boolean;
  wheelchair?: boolean;
  wheelchair_type?: RequestWheelchairType | null;
  only_trusted: boolean;
  comment: string;
  status: string; // active | matched | cancelled
  created_at: string;
}

/** Элемент ленты заявок для водителя (GET /requests/feed). */
export interface RequestFeedItem {
  wheelchair_type?: RequestWheelchairType | null;
  wheelchair_vehicle_unconfirmed?: boolean;
  child_seat?: boolean;
  child_restraint_request?: ChildRestraintCount | null;
  id: number;
  passenger_name: string;
  passenger_avatar: string;
  from_city: string;
  to_city: string;
  desired_at?: string | null;
  seats: number;
  comment: string;
  responded: boolean;
  my_response_id?: number | null;
  prefs: string[]; // women|child|pets|wheelchair|baggage|nosmoke|ac
  max_price?: number | null; // целые рубли
  distance_km?: number | null;
  category?: string;
  passenger_rating?: number | null;
  passenger_rating_count?: number;
  passenger_verified?: boolean;
  /**
   * Насколько заявка уводит водителя с его маршрута, км. 0 — фактически по пути.
   * null — считать не из чего: нет активных поездок или координат. Тогда молчим,
   * а не пишем «0 км»: выдуманная цифра хуже её отсутствия.
   */
  detour_km?: number | null;
  matched_ride_id?: number | null;
  matched_ride_from_city?: string | null;
  matched_ride_to_city?: string | null;
  matched_ride_depart_at?: string | null;
  matched_pickup_stop?: string | null;
  matched_dropoff_stop?: string | null;
  /** RS-02 Б: цена участка заявки на своём рейсе в целых рублях (D7), если рейс подобран. */
  matched_segment_price?: number | null;
}

/** Отклик водителя на мою заявку (GET /requests/{id}/responses).
 *  Поля торга аддитивны: сервер считает, чей сейчас ход, — клиент только рисует. */
export interface ResponseItem {
  wheelchair_vehicle_unconfirmed?: boolean;
  child_seat?: boolean;
  child_restraint_request?: ChildRestraintCount | null;
  child_restraint_confirmed?: boolean;
  offer_version?: string | null;
  id: number;
  request_id?: number; // Older servers omit this field.
  driver_id: number;
  driver_name: string;
  driver_avatar: string;
  driver_rating?: number | null;
  price: number; // первая цена водителя (историческая)
  comment: string;
  status: string; // offered | accepted | declined | withdrawn | expired
  accepted_booking_id?: number | null;
  // --- торг ---
  current_price: number; // что сейчас на столе — по ней и создастся поездка
  last_offer_by: string; // driver | passenger — чей ход был последним
  bargain_rounds: number;
  can_counter: boolean; // смотрящий может предложить свою цену
  can_accept: boolean; // смотрящий может принять цену на столе
  can_confirm_traveler?: boolean;
  traveler_waiting_for_owner?: boolean;
  bargain_history: string; // «d:500,p:400,d:450»
  ride_id?: number | null;
  ride_from_city?: string | null;
  ride_to_city?: string | null;
  ride_depart_at?: string | null;
  pickup_stop?: string | null;
  dropoff_stop?: string | null;
}

/** Один ход торга, разобранный из bargain_history. */
export interface BargainStep {
  by: "driver" | "passenger";
  price: number;
}

/** «d:500,p:400» → [{by:'driver',price:500},{by:'passenger',price:400}]. Мусор пропускаем. */
export function parseBargainHistory(raw: string): BargainStep[] {
  if (!raw) return [];
  return raw
    .split(",")
    .map((part) => {
      const [who, value] = part.split(":");
      const price = Number(value);
      if (!Number.isFinite(price)) return null;
      return { by: who === "p" ? "passenger" : "driver", price } as BargainStep;
    })
    .filter((s): s is BargainStep => s !== null);
}

export function createRequest(body: RequestInput): Promise<RideRequestRow> {
  return apiPost<RideRequestRow>("/requests", body);
}

export async function createRequestForAnother(body: RequestInput, generation: string): Promise<RideRequestRow> {
  const capabilities = await apiGet<{ for_another?: boolean }>("/requests/capabilities", { _generation: generation, cache: "no-store" });
  if (capabilities.for_another !== true) throw new Error("request_traveler_unsupported");
  return apiPost<RideRequestRow>("/requests/for-another", body, { _generation: generation });
}

export function fetchMyRequests(signal?: AbortSignal): Promise<RideRequestRow[]> {
  return apiGet<RideRequestRow[]>("/requests/mine", { signal });
}

export function cancelRequest(id: number): Promise<RideRequestRow> {
  return apiPost<RideRequestRow>(`/requests/${id}/cancel`);
}

export interface PartialFeed<T> {
  items: T[];
  partial: boolean;
}

async function fetchPartialFeed<T>(path: string, signal?: AbortSignal): Promise<PartialFeed<T>> {
  let partial = false;
  const payload = await apiGet<ListPayload<T>>(path, {
    signal,
    onResponse: (response) => { partial = response.headers.get("X-Yuldash-Partial") === "1"; },
  });
  const items = readListItems(payload);
  return { items, partial: partial || (!Array.isArray(payload) && payload._partial === true) };
}

export function fetchRequestsFeed(signal?: AbortSignal, onRoute = false): Promise<PartialFeed<RequestFeedItem>> {
  return fetchPartialFeed<RequestFeedItem>(`/requests/feed${onRoute ? "?on_route=true" : ""}`, signal);
}

export interface ChildRestraintOfferPreview {
  version: string;
  ride_id: number;
  child_restraint_request: ChildRestraintCount;
  pickup_stop: string;
  dropoff_stop: string;
  vehicle: string;
  price: number;
}

export function fetchChildRestraintOffer(requestId: number, rideId: number, price: number, signal: AbortSignal) {
  return apiGet<ChildRestraintOfferPreview>(
    `/requests/${requestId}/child-restraint-offer?ride_id=${rideId}&price=${price}`, { signal, cache: "no-store" });
}

export function respondToRequest(
  requestId: number,
  price: number,
  comment: string,
  rideId?: number,
  signal?: AbortSignal,
  restraint?: { child_restraint_confirmed: true; child_restraint_offer_version: string },
): Promise<{ ok: boolean; id: number }> {
  return apiPost<{ ok: boolean; id: number }>(`/requests/${requestId}/respond`, {
    price,
    comment,
    ...(rideId !== undefined ? { ride_id: rideId } : {}),
    ...restraint,
  }, { signal });
}

export function fetchRequestResponses(
  requestId: number,
  signal?: AbortSignal
): Promise<ResponseItem[]> {
  return apiGet<ResponseItem[]>(`/requests/${requestId}/responses`, { signal });
}

/** Booking links use the same positive integer range on Android and the web. */
export function isResponseBookingId(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value > 0 && value <= 2_147_483_647;
}

/** Принять отклик → создаётся бронь. Возвращает booking_id. */
export async function acceptResponse(
  responseId: number, offerVersion: string | null | undefined, signal?: AbortSignal,
): Promise<{ booking_id: number }> {
  if (typeof offerVersion !== "string" || !/^[0-9a-f]{32}$/.test(offerVersion)) {
    throw new TypeError("Missing displayed offer version");
  }
  const result = await apiPost<{ booking_id?: unknown } | null>(
    `/responses/${responseId}/accept`, { offer_version: offerVersion }, { signal },
  );
  if (!isResponseBookingId(result?.booking_id)) throw new TypeError("Invalid accepted booking response");
  return { booking_id: result.booking_id };
}

export interface RequestTravelerOffer {
  state: "offered" | "waiting_for_owner" | "accepted";
  version?: string;
  booking_id?: number;
  for_another?: boolean;
  last_offer_by?: string;
  driver_consented?: boolean;
  price?: number;
  seats?: number;
  from_city?: string;
  to_city?: string;
  depart_at?: string;
  no_minors?: boolean;
}

export interface RequestTravelerSelection {
  version: string;
  for_another: boolean;
  traveler_name?: string;
  minor_passenger: boolean;
  minor_accompanied?: true;
  minor_guardian_name?: string;
  minor_guardian_phone?: string;
}

export function getRequestTravelerOffer(responseId: number, generation: string, signal?: AbortSignal) {
  return apiGet<RequestTravelerOffer>(`/responses/${responseId}/traveler-confirmation`, {
    _generation: generation, signal, cache: "no-store",
  });
}

export function confirmRequestTraveler(responseId: number, body: RequestTravelerSelection, key: string, generation: string, signal?: AbortSignal) {
  return apiPost<{ booking_id: number }>(`/responses/${responseId}/traveler-confirmation`, body, {
    idempotencyKey: key, _generation: generation, signal,
  });
}

export function consentToRequestTraveler(responseId: number, version: string, generation: string, signal?: AbortSignal) {
  return apiPost<{ state: "waiting_for_owner" }>(`/responses/${responseId}/traveler-driver-consent`, { version }, {
    _generation: generation, signal,
  });
}

type WithdrawalOwner = { generation: string; userId: number; isCurrent: () => boolean };

/** Мои отклики (водитель): GET /responses/mine — где я предложил цену и где ждут мой ход. */
export function fetchMyResponses(signal?: AbortSignal, owner?: WithdrawalOwner): Promise<ResponseItem[]> {
  if (owner) return apiCommand<ResponseItem[]>("/responses/mine", owner, {
    method: "GET", signal, oneShot: true, allowAttempt: async () => owner.isCurrent(),
  });
  return apiGet<ResponseItem[]>("/responses/mine", { signal });
}

/** Встречная цена. Ходят по очереди; 409 = не твой ход / торг закрыт / лимит ходов. */
export function counterOffer(
  responseId: number,
  price: number,
  comment = "",
  signal?: AbortSignal
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/responses/${responseId}/counter`, { price, comment }, { signal });
}

/** Отказаться от торга (обе стороны). */
export function declineResponse(responseId: number, signal?: AbortSignal): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/responses/${responseId}/decline`, undefined, { signal });
}

/** Водитель убирает свой отклик совсем. */
export function withdrawResponse(responseId: number, signal?: AbortSignal, owner?: WithdrawalOwner): Promise<{ ok: boolean }> {
  const path = `/responses/${responseId}`;
  if (owner) return apiCommand<{ ok: boolean }>(path, owner, {
    method: "DELETE", signal, oneShot: true, allowAttempt: async () => owner.isCurrent(),
  });
  return apiDelete<{ ok: boolean }>(path, { signal });
}

/** Подходящие поездки под мою заявку (GET /match/rides?request_id=).
 *  Публичный payload RideOut (без точной точки сбора до брони).
 *  До деплоя release эндпоинт отдаёт 404 → вызывающий скрывает блок. */
export function fetchMatchRides(
  requestId: number,
  signal?: AbortSignal
): Promise<PartialFeed<Ride>> {
  return fetchPartialFeed<Ride>(`/match/rides?request_id=${requestId}`, signal);
}

/** Тело правки заявки (RequestEditIn) — все поля опциональны, меняется только присланное. */
export interface RequestEditInput {
  child_restraint_request?: ChildRestraintCount | null;
  from_city?: string;
  to_city?: string;
  desired_at?: string | null; // ISO
  seats?: number; // 1..8
  max_price?: number | null;
  comment?: string;
}

/** Править свою АКТИВНУЮ заявку (POST /requests/{id}/edit — алиас PATCH).
 *  400 = уже не активная; 404 до деплоя release → мягкая деградация. */
export function editRequest(
  requestId: number,
  body: RequestEditInput
): Promise<RideRequestRow> {
  return apiPost<RideRequestRow>(`/requests/${requestId}/edit`, body);
}
