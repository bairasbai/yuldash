// ================================================================
//  Водительский слой API (зеркало backend release):
//  drivers.py (online/status/verify/upload/public), rides.py
//  (/driver/rides, /rides), driver_schedule.py, instant.py
//  (/driver/earnings). Точные пути/поля — из этих роутеров.
// ================================================================
import { driverStep, emitDriverRideTerminal } from "../utils/driverActions";
import { finishTripPassRide, observeTripPass } from "../utils/offlineTripPass";
import { apiGet, apiPost, apiDelete, apiUpload } from "./client";
import { readListItems, type ListPayload } from "./listPayload";
import * as client from "./client";
import type { Ride, RideCategory } from "./rides";
import type { TripPassOwner } from "../utils/tripPass";

// ----------------------------- Публикация поездки -----------------------------
/** Тело POST /rides (RideIn). Оставлены поля, нужные вебу; остальное — дефолты бэка. */
export interface RideCreateInput {
  from_city: string;
  to_city: string;
  depart_at: string; // ISO
  seats_total?: number; // 1..8 (клампит бэк)
  price?: number; // ₽, 0..100000 (клампит бэк)
  category?: RideCategory;
  comment?: string;
  pickup?: string;
  /**
   * Ориентир из справочника города («у мечети», «автовокзал»). Сервер сам подставит
   * по нему название и координаты — тогда пассажир увидит точку на карте, а не
   * строку текста, и справочник заодно узнает, что этим ориентиром пользуются.
   */
  pickup_point_id?: number | null;
  pickup_lat?: number | null;
  pickup_lng?: number | null;
  pets_allowed?: boolean;
  child_seat?: boolean;
  women_only?: boolean;
  baggage?: boolean;
  air_conditioner?: boolean;
  non_smoking?: boolean; // маппится клиентом в smoking=false (бэк поле smoking)
  smoking?: boolean;
  quiet?: boolean;
  only_trusted?: boolean;
  /** Не беру пассажиров младше 18 без взрослого рядом. */
  no_minors?: boolean;
  /** «Сзади максимум двое» → мест не больше 3 (2, если переднее занято своим). */
  back_max_two?: boolean;
  /** Переднее место свободно для пассажира. */
  front_seat_available?: boolean;
  recurrence?: string; // none | daily | weekdays | weekly
  /**
   * Поездка «везу посылку»: кому отдать и что за груз.
   *
   * Только для категорий parcel и cargo. Без этих двух строк объявление «еду в Уфу,
   * возьму посылку» бесполезно: отправитель не знает, влезет ли его коробка, а водитель
   * — кому её вручить на том конце.
   */
  receiver_name?: string;
  parcel_size?: string;
  /** Остановки по пути одной строкой через « | »: A → точки → B. */
  waypoints?: string;
  partner_id?: number | null; // клиника-назначение (category=hospital)
  /** RS-02 Б: цена ДО каждой остановки в порядке частей waypoints (целые рубли, D7). */
  stop_prices?: number[];
  stop_boarding_minutes?: number[];
}

// ----------------------------- Онлайн-статус / профиль -----------------------------
/** GET /driver/status — сводка своего водительского профиля (только для себя). */
export interface DriverStatus {
  docs_status: "none" | "pending" | "verified" | "rejected" | string;
  verified: boolean;
  car_make: string;
  car_model: string;
  car_color: string;
  car_plate: string;
  seats: number;
  license_url: string;
  car_photo_url: string;
  online: boolean;
  gender: string;
  autocheck_result: string;
  autocheck_score: number;
  autocheck_data: string;
}

export function fetchDriverStatus(signal?: AbortSignal, generation?: string): Promise<DriverStatus> {
  return apiGet<DriverStatus>("/driver/status", { signal, cache: "no-store", _generation: generation });
}

/** POST /driver/online {online} → DriverProfile (нам важен online). */
export function setDriverOnline(online: boolean, generation?: string): Promise<{ online: boolean }> {
  return apiPost<{ online: boolean }>("/driver/online", { online }, { _generation: generation });
}

/**
 * POST /driver/gender — водитель по желанию указывает пол.
 *
 * Это ЗАЯВКА, а не подтверждение: бейдж «женщина за рулём» и женские заказы
 * такси включает модератор, сверив с фото прав. Иначе любой мог бы назваться
 * женщиной и попасть в выдачу — а этот фильтр женщины включают ради безопасности.
 *
 * Наружу раскрывается только полезный сигнал «female»; «male» и пустое
 * значение никому не показываются.
 */
export function setDriverGender(gender: "female" | "male" | ""): Promise<DriverStatus> {
  return apiPost<DriverStatus>("/driver/gender", { gender });
}

// ----------------------------- Мои поездки / архив -----------------------------
export type DriverRidesStatus = "active" | "all" | "done" | "cancelled";

export interface ReturnRideTemplate {
  from_city: string;
  to_city: string;
  waypoints: string;
  seats_total: number;
  price: number;
  stop_prices: number[];
  category: "regular" | "urgent";
  pets_allowed: boolean;
  child_seat: boolean;
  women_only: boolean;
  smoking: boolean;
  baggage: boolean;
  air_conditioner: boolean;
  only_trusted: boolean;
  quiet: boolean;
  no_minors: boolean;
  back_max_two: boolean;
  front_seat_available: boolean;
  dropped: string[];
  suggested_date: string | null;
}

export function fetchReturnTemplate(rideId: number, signal?: AbortSignal) {
  return apiGet<ReturnRideTemplate>(`/rides/${rideId}/return-template`, { signal });
}

/** GET /driver/rides?status= — поездки водителя (RideOut[]). */
export function fetchDriverRides(
  status: DriverRidesStatus = "active",
  signal?: AbortSignal,
  owner?: TripPassOwner,
): Promise<Ride[]> {
  const q = status && status !== "active" ? `?status=${status}` : "";
  const path = `/driver/rides${q}`;
  const delivery = owner
    ? client.apiCommand<ListPayload<Ride>>(path, owner, { method: "GET", signal })
    : apiGet<ListPayload<Ride>>(path, { signal });
  return delivery.then(readListItems);
}

export function closeRideDetourRequests(
  id: number,
  owner: TripPassOwner,
  signal: AbortSignal,
  allowAttempt: () => Promise<boolean>,
): Promise<{ id: number; detour_requests_closed_at: string }> {
  return client.apiCommand(`/rides/${id}/close-detour-requests`, owner, {
    method: "POST", signal, oneShot: true, allowAttempt,
  });
}

/**
 * Водитель двигает статус брони: «выехал» → «подъезжаю» → «завершил».
 *
 * Закрывает тревогу ожидания: пассажир видит, что за ним уже едут, а не гадает.
 * «done» водитель тоже может нажать сам — раньше закрыть бронь мог ТОЛЬКО пассажир,
 * и забытая им кнопка держала места поездки занятыми.
 *
 * 409 = поездка ещё не началась (завершить можно после времени выезда).
 */
export type DriverPhase = "departed" | "arriving" | "done";

export function setDriverStatus(
  bookingId: number,
  status: DriverPhase,
  arrival?: { version: number; key: string },
): Promise<{ ok?: boolean; status?: string }> {
  const owner = client.getAccountSession();
  return driverStep(bookingId, status === "done", async () => {
    const body = arrival ? { status, meeting_version: arrival.version } : { status };
    const result = await apiPost<{ ok?: boolean; status?: string }>(
      `/bookings/${bookingId}/driver-status`, body, { _generation: owner?.generation, idempotencyKey: arrival?.key });
    if (result.status === "done") await observeTripPass(owner, bookingId, { status: "done" }, undefined);
    return result;
  });
}

/** Завершить весь рейс (все брони разом) — POST /rides/{id}/complete. */
export function completeRide(rideId: number): Promise<Ride> {
  return terminalRide(rideId, () => apiPost<Ride>(`/rides/${rideId}/complete`));
}

/** Владелец запроса неизменен во время сети; token refresh той же session его не меняет. */
async function terminalRide(rideId: number, request: () => Promise<Ride>): Promise<Ride> {
  const account = client.getAccountSession();
  const session = client.getSessionGeneration();
  const base = String(client.API_BASE ?? "");
  let origin = base;
  try { origin = new URL(base, typeof location !== "undefined" ? location.href : undefined).origin; } catch { /* как у driverRideShare */ }
  const owner = JSON.stringify([origin, session]);
  const result = await request();
  if (result.id === rideId && (result.status === "done" || result.status === "cancelled")) {
    await finishTripPassRide(account, rideId);
  }
  // До resolve API и обновления кабинета: held GET и старый holder не сохраняют разрешение.
  emitDriverRideTerminal(rideId, owner);
  return result;
}

/**
 * Снять рейс целиком — POST /rides/{id}/cancel. Все брони отменяются, пассажирам уходит
 * уведомление, места возвращаются.
 *
 * Ручка на сервере была с самого начала, а в вебе её не вызывал никто (аудит сценариев
 * 30.08, P0): у водителя ломалась машина, и снять рейс с сайта он не мог вообще —
 * пассажиры выходили к дороге к машине, которая не приедет.
 */
export function cancelRide(rideId: number): Promise<Ride> {
  return terminalRide(rideId, () => apiPost<Ride>(`/rides/${rideId}/cancel`));
}

// ----------------------------- Подсказка цены -----------------------------
/**
 * GET /rides/price_hint?from_city=&to_city= — ориентир, а не правило.
 * `avg` — средняя цена прошлых поездок по маршруту, `fuel_estimate_kop` — честная
 * оценка бензина на весь путь. `distance_km`/`fuel_estimate_kop` = null, если координаты
 * городов неизвестны (без краша — просто не показываем).
 */
export interface PriceHint {
  avg: number; // ₽
  count: number; // сколько прошлых поездок в основе
  distance_km: number | null;
  fuel_estimate_kop: number | null;
  stops?: StopHint[]; // RS-02 Б: расстояние от предыдущей точки и цены прошлых поездок до остановки
}

/** Подсказка по одной остановке маршрута (RS-02 Б). */
export interface StopHint {
  stop: string;
  distance_km: number | null;
  avg: number;
  count: number;
}

export function fetchPriceHint(
  fromCity: string,
  toCity: string,
  signal?: AbortSignal,
  stops?: string[],
): Promise<PriceHint> {
  const p = new URLSearchParams();
  if (fromCity.trim()) p.set("from_city", fromCity.trim());
  if (toCity.trim()) p.set("to_city", toCity.trim());
  if (stops && stops.length) p.set("stops", stops.join(","));
  return apiGet<PriceHint>(`/rides/price_hint?${p.toString()}`, { signal });
}

// ----------------------------- Публичный профиль -----------------------------
export interface PublicReview {
  author: string;
  stars: number;
  text: string;
  created_at: string;
}

/** GET /drivers/{id}/public — публичная витрина водителя (без ПДн). */
export interface DriverPublic {
  id: number;
  name: string;
  avatar_url: string;
  verified: boolean;
  joined_at: string;
  days_in_service: number;
  trips_count: number;
  car: string;
  rating?: number | null;
  rating_count: number;
  reviews: PublicReview[];
}

export function fetchDriverPublic(
  id: number,
  signal?: AbortSignal
): Promise<DriverPublic> {
  return apiGet<DriverPublic>(`/drivers/${id}/public`, { auth: false, signal });
}

// ----------------------------- Регулярные маршруты (расписание) -----------------------------
/** DriverSchedule (мой). weekdays — CSV ISO 1=Пн..7=Вс, time — "HH:MM". */
export interface DriverSchedule {
  id: number;
  driver_id: number;
  from_city: string;
  to_city: string;
  weekdays: string;
  time: string;
  comment: string;
  active: boolean;
  created_at?: string;
}

export interface ScheduleInput {
  from_city: string;
  to_city: string;
  weekdays: string; // "1,3,5"
  time: string; // "08:00"
  comment?: string;
}

export function fetchMySchedules(signal?: AbortSignal): Promise<DriverSchedule[]> {
  return apiGet<DriverSchedule[]>("/driver/schedule", { signal });
}

export function createSchedule(body: ScheduleInput): Promise<DriverSchedule> {
  return apiPost<DriverSchedule>("/driver/schedule", body);
}

export function deleteSchedule(id: number): Promise<{ ok: boolean; id: number }> {
  return apiDelete<{ ok: boolean; id: number }>(`/driver/schedule/${id}`);
}

// ----------------------------- Заработок -----------------------------
export interface EarningsDay {
  date: string; // YYYY-MM-DD
  sum: number; // ₽ (НЕ копейки)
  trips: number;
}

/** GET /driver/earnings?period= — суммы в РУБЛЯХ (debt.py::driver_earnings). */
export interface DriverEarnings {
  period: string;
  total: number; // ₽
  trips: number;
  by_day: EarningsDay[];
}

export type EarningsPeriod = "week" | "month" | "all";

export function fetchDriverEarnings(
  period: EarningsPeriod = "week",
  signal?: AbortSignal
): Promise<DriverEarnings> {
  return apiGet<DriverEarnings>(`/driver/earnings?period=${period}`, { signal });
}

// ----------------------------- Мои поездки такси (расшифровка денег) -----------------------------
/** Одна завершённая такси-поездка: цена → комиссия → чистыми (debt.py::driver_rides).
 *  Закрывает вопрос «Юлдаш говорит 4200, я насчитал 4600 — где мои 400?». */
export interface DriverTaxiRide {
  order_id: number;
  done_at: string | null;
  early_finish_reason?: string;
  from: string;
  to: string;
  price: number; // ₽ — как видел пассажир
  promo_discount_kop: number; // скидку пассажиру оплатила платформа
  promo_comp_kop: number; // её доплата в кошелёк водителя
  fee_kop: number; // комиссия платформы
  net_kop: number; // «чистыми» водителю
  paid: boolean;
  /**
   * Разбор признал: пассажир не заплатил. Показывать такую поездку как обычную нельзя —
   * комиссию с неё сняли, и «чистыми» выходит БОЛЬШЕ, чем за честную. Водитель видел
   * поездку, где его обманули, как самую выгодную в списке.
   */
  unpaid_confirmed?: boolean;
  payment_method: string;
  fee_status: string; // unpaid | pending | paid | none
}

/** GET /driver/taxi-rides — только СВОИ поездки (по токену). */
export interface DriverTaxiRides {
  rides: DriverTaxiRide[];
  total_price: number; // ₽
  total_fee_kop: number;
  total_net_kop: number;
}

export function fetchDriverTaxiRides(
  limit = 100,
  signal?: AbortSignal
): Promise<DriverTaxiRides> {
  return apiGet<DriverTaxiRides>(`/driver/taxi-rides?limit=${limit}`, { signal });
}

// ----------------------------- Проверка водителя (документы) -----------------------------
/** POST /upload/photo (multipart `file`) → {url} защищённого документа. */
export async function uploadDoc(
  file: File,
  signal?: AbortSignal,
  generation?: string,
): Promise<{ url: string }> {
  const form = new FormData();
  form.append("file", file);
  const photo = await apiUpload<{ url?: unknown } | null>("/upload/photo", form, {
    signal, _generation: generation,
  });
  if (typeof photo?.url !== "string" || !photo.url.trim()) {
    throw new TypeError("Invalid document upload response");
  }
  return { url: photo.url };
}

/** POST /driver/profile — реальные данные авто (перед отправкой на проверку). */
export interface DriverProfileInput {
  car_make?: string;
  car_model?: string;
  car_color?: string;
  car_plate?: string;
  seats?: number; // 1..8
}

export function setDriverProfile(
  body: DriverProfileInput,
  generation?: string,
): Promise<{ car_make: string; car_model: string; car_plate: string; car_color: string; seats: number }> {
  return apiPost<{ car_make: string; car_model: string; car_plate: string; car_color: string; seats: number }>(
    "/driver/profile",
    body,
    { _generation: generation },
  );
}

/** POST /driver/verify возвращает актуальный вердикт в DriverProfile. */
export async function submitDriverVerify(body: {
  license_url: string;
  car_photo_url: string;
}, generation?: string): Promise<Pick<DriverStatus, "docs_status" | "license_url" | "car_photo_url">> {
  const result = await apiPost<Pick<DriverStatus, "docs_status" | "license_url" | "car_photo_url">>(
    "/driver/verify", body, { _generation: generation },
  );
  if (!result || !["pending", "verified", "rejected"].includes(result.docs_status) ||
      result.license_url !== body.license_url || result.car_photo_url !== body.car_photo_url) {
    throw new TypeError("Invalid driver verification response");
  }
  return result;
}

// ----------------------------- Долг по комиссии за такси -----------------------------
/**
 * Сколько водитель должен сервису за такси (зеркало backend/app/routers/debt.py).
 *
 * Комиссию мы не списываем автоматически: раз в неделю водитель переводит её по СБП
 * и нажимает «Я оплатил», админ подтверждает. Пока долг висит — такси блокируется,
 * но попутка работает как обычно: плановые поездки к комиссии отношения не имеют.
 */
export interface DebtWeek {
  week: string; // ISO-неделя
  amount_kop: number;
  status: string; // unpaid | pending
}

export interface DriverDebt {
  unpaid_kop: number;
  pending_kop: number; // заявлено к оплате, ждёт подтверждения админом
  due_at: string | null;
  overdue: boolean;
  blocked: boolean;
  block_reason: string | null; // overdue | threshold | null
  threshold_kop: number;
  sbp: { phone: string; name: string };
  weeks: DebtWeek[];
  /**
   * Сколько из долга нужно заплатить СРАЗУ после поездки, не дожидаясь недельного счёта.
   *
   * Так работает дальний межгород: комиссия с одной такой поездки сравнима с недельной,
   * и копить её до воскресенья — значит подвести водителя под блокировку разом. Клиент
   * по этой сумме поднимает оплату сам, а не ждёт, пока человек зайдёт в кабинет.
   */
  pay_now_kop?: number;
  pay_now_due_at?: string | null;
}

export function fetchDriverDebt(signal?: AbortSignal): Promise<DriverDebt> {
  return apiGet<DriverDebt>("/driver/debt", { signal });
}

/** Ответ POST /driver/debt/paid: карта (ЮKassa) или «я перевёл по СБП» (на доверии). */
export interface DebtPaidResult {
  ok?: boolean;
  method?: string; // yookassa | sbp_manual
  status?: string;
  amount_kop?: number;
  confirmation_url?: string;
  /** Номер платежа — по нему проверяем оплату после возврата из банка. */
  payment_id?: number;
}

/** «Я оплатил» — долг уходит на подтверждение админу (или открывается оплата картой). */
export function declareDebtPaid(): Promise<DebtPaidResult> {
  return apiPost<DebtPaidResult>("/driver/debt/paid");
}

// ----------------------------- Денежные чаевые (opt-in) -----------------------------
/**
 * POST /me/tips-sbp — водитель включает или выключает денежные чаевые,
 * указав свой номер СБП. Пустая строка = выключить.
 *
 * Номер показывается пассажиру ТОЛЬКО после завершённой поездки и только
 * если водитель сам его оставил: телефон — личное, отдаём по согласию
 * и минимально. Без этого «дать чаевые» у пассажира просто не появится.
 */
export function setTipsSbp(sbp: string): Promise<{ tips_sbp: string; accepting: boolean }> {
  return apiPost<{ tips_sbp: string; accepting: boolean }>("/me/tips-sbp", { sbp });
}

// ----------------------------- «Как получить больше заявок» -----------------------------
/**
 * GET /rides/{id}/tips — добрые советы по конкретной поездке: нет фото профиля,
 * не пройдена проверка, цена выше средней по маршруту, нет описания.
 *
 * Это не упрёк и не рейтинг: пусто (`all_good`) значит «всё выглядит хорошо».
 * Только своя поездка — чужие сервер не раскрывает.
 */
export interface RideTip {
  code: string;
  ru: string;
  ba: string;
}

export interface RideTips {
  ride_id: number;
  tips: RideTip[];
  all_good: boolean;
  route_avg_price: number | null;
  route_sample: number;
}

export function fetchRideTips(rideId: number, signal?: AbortSignal): Promise<RideTips> {
  return apiGet<RideTips>(`/rides/${rideId}/tips`, { signal });
}
