// ================================================================
//  Такси-режим «Быстрый заказ» (зеркало backend release:
//  routers/instant.py + routers/taxi.py). Отдельный поток от попутки
//  (Ride/Booking) — тот не трогаем.
//
//  Приватность: телефоны сторон и точная точка подачи раскрываются
//  ТОЛЬКО после accept (unlocked). Координаты не логируем.
//
//  Эндпоинты instant/* и taxi/* появятся на проде после мержа
//  release-2026-07 → до этого 404/405 ловим мягкой деградацией.
// ================================================================
import { apiCommand, apiGet, apiPost, getAccountSession } from "./client";
import { serverMs } from "../utils/serverTime";
import { validTaxiPoints } from "../utils/taxiPoints";

// ------------------------------- Статусы -------------------------------
/** InstantOrderStatus (models.py). scheduled — предзаказ «на время». */
export type InstantStatus =
  | "scheduled"
  | "created"
  | "searching"
  | "offered"
  | "accepted"
  | "arriving"
  | "onboard"
  | "done"
  | "cancelled"
  | "expired";

/** standard = Эконом, comfort = Комфорт. */
export type TaxiCategory = "standard" | "comfort";

export type TaxiEarlyExitAction = "request" | "withdraw" | "decline" | "confirm";
export type TaxiEarlyExit = {
  version: number;
  state: "pending" | "withdrawn" | "declined" | "confirmed" | "route_changed" | null;
};

// ------------------------------- Заказ -------------------------------
/** Витрина заказа (instant_service.order_payload). Приватные поля — только после accept. */
export interface InstantOrder {
  price_consent?: {
    id: string;
    reason: "pickup" | "scheduled";
    previous_kop: number;
    total_kop: number;
  } | null;
  price_consent_waiting?: boolean;
  price_consent_approved_kop?: number | null;
  id: number;
  status: InstantStatus;
  role: "driver" | "passenger";
  from_lat: number | null;
  from_lng: number | null;
  to_lat: number | null;
  to_lng: number | null;
  from_text: string;
  to_text: string;
  category: TaxiCategory | string;
  price_estimate: number;
  price_final: number | null;
  /** Серверная ставка водителя из instant_service.order_payload; старый API может не прислать. */
  driver_fee_percent?: number;
  /**
   * Из чего сложилась сумма: поездка + дорога водителя к пассажиру (2026-08-23).
   * Пассажиру — чтобы видеть, за что платит; водителю — чтобы видеть, что компенсация
   * за подачу дошла до него целиком (комиссию с неё не берём).
   */
  ride_price?: number;
  pickup_fee_kop?: number;
  pickup_km?: number;
  pickup_pending?: boolean;
  /** Водителю было по пути → размер скидки определяет сервер. */
  pickup_enroute?: boolean;
  /** Опции салона деньгами: уходят водителю целиком, без комиссии. */
  options_fee_kop?: number;
  /** Зимняя дорога — тоже его деньги, без комиссии. */
  weather_fee_kop?: number;
  weather_kind?: string;
  /** Сколько пассажир реально платит, копейки (цена минус промокод). Точка правды для истории. */
  passenger_price_kop: number;
  promo_discount_kop: number;
  created_at: string | null;
  surge_k: number;
  distance_km: number;
  eta_min: number;
  scheduled_at: string | null;
  scheduled_pickup_deadline?: string | null;
  driver_id: number | null;
  offer_expires_at: string | null;
  cancel_by: string | null;
  /** Сколько раз заказ возвращался в поиск после того, как назначенный водитель отменил.
   *  Экрану поиска это нужно, чтобы объяснить, куда делась принятая машина: без строки
   *  человек видит просто «ищем машину» и решает, что приложение сбросило заказ. */
  reassigns?: number;
  boarding_revision?: number;
  boarding_dispute_id?: number | null;
  boarding_reviewed?: boolean;
  cancel_reason: string | null;
  contact_then_cancel: boolean;
  /** Первая отметка водителя. Старый сервер сообщал только начало ожидания. */
  arriving_at?: string | null;
  waiting_started_at: string | null;
  waiting_fee_kop: number;
  cancel_fee_kop: number;
  no_show: boolean;
  wait_free_min: number;
  wait_fee_rub_per_min: number;
  no_show_at: string | null;
  cancel_fee_now_kop: number;
  // Пассажир глазами водителя (в оффере и активном заказе).
  passenger_rating: number | null;
  /** Собственная оценка текущего участника; 0 — ещё не оценивал. */
  my_stars?: number;
  /** Сервер проверяет статус, срок оценки и ограничения аккаунта. */
  can_rate?: boolean;
  passenger_trips: number;
  // Раскрывается только после accept:
  driver_name: string;
  driver_car: string;
  driver_verified: boolean;
  driver_rating: number;
  driver_phone: string;
  passenger_name: string;
  passenger_phone: string;
  contact_is_customer?: boolean;
  /**
   * Заказ искали только среди женщин за рулём. Нужно на экране «никого рядом»:
   * человек имеет право знать, что машин нет ИЗ-ЗА фильтра, а не потому,
   * что приложение сломалось.
   */
  women_only?: boolean;
  /** Чем рассчитываются: cash | sbp | negotiate. Видно ОБЕИМ сторонам. */
  payment_method?: string;
  /** Пассажир сменил расчёт после принятия заказа; водитель должен подтвердить «Понял». */
  payment_changed?: boolean;
  /** Подтверждение задержалось — пассажиру нельзя обещать, что водитель уже увидел смену. */
  payment_ack_overdue?: boolean;

  // --- смена адреса уже в поездке (аддитивно: старый сервер полей не шлёт) ---
  /** Сколько раз меняли адрес — объясняет в чеке, почему цена не та, что при заказе. */
  destination_changes?: number;
  /** Водитель подтвердил, что видел новый адрес. */
  destination_ack?: boolean;
  /** Прошла минута, а «Понял» так и не нажал → пассажиру честно говорим «позвони». */
  destination_ack_overdue?: boolean;
  /** Крупная смена (межгород / тройная цена) ждёт слова водителя. null = ничего не ждём. */
  pending_destination?: {
    asked_at: string | null;
    to_text: string;
    price: number;
    reason: string;
  } | null;
  /** Водитель завершил поездку досрочно и почему — пассажир видит причину словами. */
  early_finish_reason?: string;
  early_exit?: TaxiEarlyExit;
  breakdown_stop?: { lat: number; lng: number } | null;

  // --- остановки по пути ---
  /** Точки, куда заезжаем. `done` = уже проехали, трогать нельзя. */
  stops?: TaxiStop[];
  /** Водитель нажал «Стоим»: счётчик ожидания на остановке идёт. */
  standing?: boolean;
  /** Версия состояния остановки. Старые серверы могли не присылать её. */
  stop_revision?: number;

  /** Из чего сложилась бы платная отмена ПРЯМО СЕЙЧАС (показываем ДО тапа). */
  cancel_fee_parts?: Record<string, number>;
  /** С какого момента идёт текущий круг поиска (перезапуск из очереди его сдвигает). */
  searching_at?: string | null;
  /** Очередь «рядом никого»: до какого времени ждём машину. null = не ждём. */
  wait_until?: string | null;

  /** Госномер: у подъезда две белые «Лады», и сверить нечем. Только после accept. */
  driver_plate?: string;
  /** Доверие пассажиру о водителе (только ему и только после accept). */
  driver_avatar?: string;
  driver_trips?: number;
  driver_since?: string;
  driver_from?: string;

  /** Забыл вещь: пока не истекло — чат заказа снова открыт на запись. */
  lost_item_until?: string | null;
  /** Пассажир уже сказал «рәхмәт» — второй раз не предлагаем. */
  thanked?: boolean;
  /**
   * Заказ сделан ДЛЯ ДРУГОГО человека: сын из Уфы вызвал такси маме в Баймаке.
   * Водителю это надо знать до подачи — у ворот его ждёт не тот, с кем он говорил
   * в приложении, и звонить надо по телефону из карточки, а не заказчику.
   */
  for_other?: boolean;
  /** Кому везём (только водителю после accept): нужен разбору и оценке. */
  passenger_id?: number | null;
  /** Как найти: подъезд и комментарий пассажира — водителю до подачи. */
  entrance?: string;
  comment?: string;
  /** Оффер: дорога до пассажира (км) и минуты подачи — по ним водитель решает «брать?». */
  offer_pickup_km?: number | null;
  offer_pickup_eta_min?: number | null;
  /** Деньги водителя копейками: с пассажира / комиссия / чистыми. Старый сервер не шлёт. */
  driver_gross_kop?: number;
  driver_fee_kop?: number;
  driver_net_kop?: number;
}

/** Остановка по пути (waypoints_json на сервере). Координаты, а не название: по ним считают цену. */
export interface TaxiStop {
  lat: number;
  lng: number;
  text: string;
  /** Проеденную остановку убрать нельзя — спорить о том, что позади, не о чем. */
  done?: boolean;
}

/** Тело оценки/заказа — сервер считает цену сам, клиенту не верит. */
export interface EstimateInput {
  from_lat: number;
  from_lng: number;
  to_lat: number;
  to_lng: number;
  from_text?: string;
  to_text?: string;
  category?: TaxiCategory;
  /**
   * Время подачи ПРЕДЗАКАЗА (ISO-UTC). Пусто = цена «на сейчас».
   *
   * Без него экран считал цену на сейчас, а предзаказ оформлялся по цене на время подачи:
   * заказ на пять утра, сделанный днём, показывал дневную ставку и уезжал по ночной.
   */
  scheduled_at?: string;
  /**
   * Опции салона: детское кресло по группе, бустер, коляска, собака-проводник, животное,
   * большой багаж. Это НЕ класс машины: кресло возить может любая. Фильтр жёсткий —
   * машине без кресла такой заказ не предложат вообще, в этом и смысл галочки.
   */
  options?: string[];
  /** Круговой рейс: отвезти, подождать и привезти обратно. Только межгород. */
  round_trip?: boolean;
  /** Сколько водитель ждёт на месте, минут. 0 = обычная поездка в одну сторону. */
  return_wait_min?: number;
  /** Остановки по пути: A → точки → B. Не больше трёх. */
  waypoints?: { lat: number; lng: number; text?: string }[];
}

/**
 * Что уходит вместе с заказом, сверх маршрута (сервер: OrderIn).
 *
 * Комментарий и подъезд — потому что в селе «Ленина 12» это пять домов без табличек,
 * а чат открывается только ПОСЛЕ принятия заказа: до этого сказать водителю нечего.
 *
 * for_name / for_phone — заказ ДЛЯ ДРУГОГО: сын из Уфы вызывает такси маме в Баймак.
 * Без них водитель звонил заказчику в другой город, а мама стояла у ворот.
 *
 * women_only — жёсткий фильтр: подсунуть мужчину значит обмануть в том, ради чего
 * галочку и ставили. Никого не нашлось — заказ честно истекает.
 */
export interface OrderExtras {
  comment?: string;
  entrance?: string;
  for_name?: string;
  for_phone?: string;
  for_other?: boolean;
  women_only?: boolean;
  /** Чем рассчитаются: cash | sbp | negotiate. Пусто → «договоримся на месте». */
  payment_method?: string;
}

export type OrderInput = EstimateInput & OrderExtras & { max_price_kop: number };

/** Ответ оценки (instant_service.estimate). */
export interface EstimateResult {
  price: number;
  /** Цена без наценок — «база». По ней видно, что именно добавила наценка. */
  base_price: number;
  distance_km: number;
  eta_min: number;
  pickup_eta_min?: number | null;
  zone: string;
  category: TaxiCategory | string;
  tariff_id: number;
  surge_k: number;
  surge_note: { ru: string; ba: string } | null;
  /** Ночь, погода, подача — из чего складывается итоговый коэффициент. */
  night?: boolean;
  night_k?: number;
  night_note?: { ru: string; ba: string } | null;
  pickup_k?: number;
  weather_k?: number;
  weather_code?: string;
  /**
   * Дальняя подача — ОТДЕЛЬНАЯ строка счёта в рублях (2026-08-23), а не коэффициент:
   * `price` = `ride_price` + `pickup_fee`. Эти деньги идут водителю за дорогу к пассажиру,
   * комиссию с них не берём. Старый сервер полей не шлёт → нули, строка не появится.
   */
  ride_price?: number;
  pickup_fee?: number;
  pickup_km?: number;
  /** Рядом машин нет: точной суммы не существует, обещаем потолок и фиксируем при accept. */
  pickup_pending?: boolean;
  pickup_max_rub?: number;
  pickup_note?: { ru: string; ba: string } | null;
  /** Водителю и так по пути → размер скидки определяет сервер. `pickup_full_fee` — цена без скидки. */
  pickup_enroute?: boolean;
  pickup_full_fee?: number;
  /** «Сюда уже едет машина — подождёшь, и подача выйдет дешевле». null = ждать нечего. */
  pickup_wait_hint?: { minutes: number; save_rub: number; ru: string; ba: string } | null;
  /**
   * Опции салона деньгами (детское кресло 150 ₽, животное и большой багаж по 100 ₽).
   * Уходят водителю целиком, комиссия с них не берётся. Доступность (инвалидная коляска,
   * собака-проводник) — всегда 0 ₽.
   *
   * ⚠️ В веб-версии выбора опций пока НЕТ — поле придёт нулём. Оставлено для чека и для
   * будущего экрана: считать цену без него значит показать сумму, которой в заказе не будет.
   */
  options_fee?: number;
  /** На сколько секунд цена закреплена: пока человек думает, она не вырастет. 0 = выключено. */
  price_locked_sec?: number;
  option_catalog?: { code: string; price: number }[];
  /**
   * Круговой рейс: водитель везёт, ждёт на месте и возвращает обратно.
   *
   * Только межгород — в городе порожняка нет, и скидке взяться неоткуда. Обратная дорога
   * дешевле, потому что второй конец достаётся водителю без нового поиска пассажира.
   * `round_trip_price` — маршрут с подачей, без опций и зимней дороги.
   * Не показывать как итог: при выбранном круговом рейсе полный расчёт в `price`.
   */
  round_trip_available?: boolean;
  round_trip_price?: number | null;
  round_trip_discount_percent?: number;
  /** Дольше водитель ждать не может — у него смена. */
  round_trip_max_wait_hours?: number;
  round_trip?: boolean;
  /** Сколько остановок учтено в цене — человек должен видеть, за что платит. */
  waypoints_count?: number;
  /**
   * Из чего сложилась цена: маршрут по дорогам или оценка, пробки, спрос, дальняя
   * подача, зимняя дорога, опции салона. Тексты приходят готовыми на двух языках —
   * пороги и формулы живут на сервере, клиент их не пересказывает.
   */
  price_factors?: import("../components/PriceFactors").PriceFactor[];
  /**
   * Зимняя дорога: компенсация водителю за гололёд, метель, сильный снег или мороз —
   * 1,5 ₽/км, потолок 15% от поездки. Вне наценки и без комиссии: зимой у него реально
   * выше расход и износ. `weather_kind` нужен подписи — «Гололёд» объясняет, «погода» нет.
   */
  weather_fee?: number;
  weather_kind?: string;
  weather_note?: { ru: string; ba: string } | null;
  /** Итоговый множитель (спрос × ночь × погода × подача) — его и показываем человеку. */
  dynamic_k?: number;
  /** Потолок наценки: выше него цена не поднимется ни при каком спросе. */
  pricing_cap_k?: number;
  /** Цены обоих классов одним запросом — пассажир выбирает с открытыми глазами. */
  options: { category: TaxiCategory | string; price: number; base_price?: number; open?: boolean; pickup_eta_min?: number | null }[];
  /**
   * Скидка по промокоду. Сервер применяет её сам — вводить ничего не нужно,
   * поля приходят всегда (ноль = скидки нет, а не «не пришло»).
   * Разницу платит Юлдаш из своей комиссии: водитель получает столько же.
   */
  promo_code?: string;
  promo_discount_kop?: number;
  price_with_discount?: number;
  promo_note?: { ru: string; ba: string } | null;
}

// ------------------------------- Доступность (гейт города) -------------------------------
export interface TaxiAvailability {
  enabled: boolean;
  reason: "global_off" | "city_off" | "ok" | string;
  message: { ru: string; ba: string };
  city: string | null;
}

/** GET /instant/availability — доступно ли такси в точке (глобальный флаг + города). */
export function fetchTaxiAvailability(
  lat?: number,
  lng?: number,
  signal?: AbortSignal
): Promise<TaxiAvailability> {
  const q = new URLSearchParams();
  if (lat != null) q.set("lat", String(lat));
  if (lng != null) q.set("lng", String(lng));
  const s = q.toString();
  return apiGet<TaxiAvailability>(`/instant/availability${s ? `?${s}` : ""}`, { signal });
}

// ------------------------------- Пассажир -------------------------------
/** POST /instant/estimate — оценка цены ДО заказа. */
export function instantEstimate(body: EstimateInput): Promise<EstimateResult> {
  return apiPost<EstimateResult>("/instant/estimate", body);
}

export { acknowledgeTaxiAttempt, createInstantOrder, pendingTaxiAttempt, TaxiAttemptUnknown } from "./taxiAttempt";

/** Предзаказ с предельной ценой, которую видел пассажир. */
export function createScheduledOrder(
  body: OrderInput & { scheduled_at: string }, beforePost?: () => void,
): Promise<InstantOrder> {
  return apiPost<InstantOrder>("/instant/scheduled/v2", body, { oneShot: true, beforePost });
}

export interface ScheduledResponse {
  scheduled: InstantOrder[];
  activated: InstantOrder[];
  closed?: InstantOrder[];
}

/** GET /instant/scheduled — мои предзаказы (+ленивая авто-активация наступивших). */
export function fetchScheduled(signal?: AbortSignal): Promise<ScheduledResponse> {
  return apiGet<ScheduledResponse>("/instant/scheduled", { signal });
}

/** POST /instant/scheduled/{id}/activate — «Начать поиск сейчас». */
export function activateScheduled(id: number): Promise<InstantOrder> {
  return apiPost<InstantOrder>(`/instant/scheduled/${id}/activate`, undefined, { oneShot: true });
}

/** POST /instant/scheduled/{id}/cancel — отменить предзаказ (до поиска, без штрафа). */
export function cancelScheduled(id: number, generation: string): Promise<InstantOrder> {
  return apiPost<InstantOrder>(`/instant/scheduled/${id}/cancel`, undefined, { _generation: generation, oneShot: true });
}

/** GET /instant/orders/mine — заказы пассажира (свежие сверху). */
export async function fetchMyOrders(limit = 20, signal?: AbortSignal, activeFirst = false): Promise<InstantOrder[]> {
  const owner = activeFirst ? getAccountSession() : null;
  const rows = await apiGet<InstantOrder[]>(`/instant/orders/mine?limit=${limit}${activeFirst ? "&active_first=true" : ""}`,
    activeFirst ? { signal, cache: "no-store", _generation: owner?.generation } : { signal });
  // Неизвестная запись может быть текущей поездкой. Пропускать её и открывать форму нельзя.
  if (activeFirst && (!Array.isArray(rows) || rows.some(row => !isPassengerOrderSnapshot(row, owner?.userId)))) {
    throw new TypeError("Invalid passenger recovery response");
  }
  return rows;
}

/** GET /instant/orders/{id} — детали заказа (обе стороны + кандидат-оффер). */
export function fetchInstantOrder(id: number, signal?: AbortSignal, generation?: string): Promise<InstantOrder> {
  return apiGet<InstantOrder>(`/instant/orders/${id}`, { signal, _generation: generation, cache: "no-store" });
}

export function changeTaxiEarlyExit(
  id: number, body: { action: TaxiEarlyExitAction; version: number; boarding_revision: number; reassigns: number },
  generation: string, signal: AbortSignal, beforePost: () => void,
): Promise<InstantOrder> {
  return apiPost<InstantOrder>(`/instant/orders/${id}/early-exit`, body,
    { _generation: generation, signal, oneShot: true, beforePost });
}

function boardingCommand(id: number, action: string, revision = 0): string {
  const query = revision > 0 ? `?boarding_revision=${revision}` : "";
  return `/instant/orders/${id}/${action}${query}`;
}

export function openBoardingDispute(id: number, revision: number, generation: string, signal: AbortSignal): Promise<InstantOrder> {
  return apiPost<InstantOrder>(boardingCommand(id, "boarding-dispute"), { expected_boarding_revision: revision },
    { _generation: generation, signal, oneShot: true });
}

/** Нулевой предел защищает и бесплатную отмену, если водитель уже назначен. */
export function cancelPassengerOrder(
  id: number, reason: string, maxCancelFeeKop: number, generation: string, signal?: AbortSignal, boardingRevision = 0,
): Promise<InstantOrder> {
  if (!Number.isSafeInteger(maxCancelFeeKop) || maxCancelFeeKop < 0) throw new RangeError("max_cancel_fee_kop");
  return apiPost<InstantOrder>(boardingCommand(id, "cancel", boardingRevision),
    { reason, max_cancel_fee_kop: maxCancelFeeKop }, { _generation: generation, signal, oneShot: true });
}

/** POST /instant/orders/{id}/cancel — отмена водителем. */
type DriverCancellation = InstantOrder | {
  id: number; role: "driver"; status: "cancelled"; driver_released: true; from_text: ""; to_text: "";
};
export function cancelInstantOrder(
  id: number, reason: "driver_cancel" | "no_show", generation: string, signal: AbortSignal, boardingRevision = 0,
) {
  return apiPost<DriverCancellation>(boardingCommand(id, "cancel", boardingRevision), { reason },
    { _generation: generation, signal, oneShot: true });
}

/** POST /instant/orders/{id}/rate — оценить вторую сторону завершённого заказа (1..5). */
export function rateInstantOrder(
  id: number,
  stars: number,
  tags = ""
): Promise<{ ratee_id: number; rating: number; count: number }> {
  return apiPost(`/instant/orders/${id}/rate`, { stars, tags });
}

// ------------------------------- Водитель -------------------------------
/** POST /instant/presence — heartbeat координат «на линии» → Redis GEO. */
export interface PresenceResult {
  ok: boolean;
  ttl_sec: number;
  shift_seconds_online: number;
  shift_remaining_sec: number;
}
export function sendPresence(lat: number, lng: number): Promise<PresenceResult> {
  return apiPost<PresenceResult>("/instant/presence", { lat, lng });
}

/** GET /instant/driver/offer — активный оффер для водителя (поллинг-фолбэк к пушу). */
export async function fetchTaxiDriverAssignment(signal?: AbortSignal, generation?: string): Promise<number | null> {
  const result = await apiGet<{ order_id?: number | null } | null>("/instant/driver/assignment", {
    signal, cache: "no-store", _generation: generation,
  });
  if (result?.order_id === null) return null;
  if (typeof result?.order_id === "number" && Number.isSafeInteger(result.order_id) && result.order_id > 0) {
    return result.order_id;
  }
  throw new TypeError("Invalid taxi driver assignment response");
}

export function fetchDriverOffer(signal?: AbortSignal): Promise<{ offer: InstantOrder | null; blocked?: string | null }> {
  return apiGet<{ offer: InstantOrder | null; blocked?: string | null }>("/instant/driver/offer", { signal });
}

export function acceptOrder(id: number, signal?: AbortSignal, generation?: string): Promise<InstantOrder> {
  return apiPost<InstantOrder>(`/instant/orders/${id}/accept`, undefined, { oneShot: true, signal, _generation: generation });
}
/**
 * Водитель не взял заказ. Причина необязательна, но её стоит спросить ПОСЛЕ отказа:
 * без причины платформа видит только «не берут» и продолжает слать те же заказы тем же
 * людям. С причиной видно, что чинить — далеко подавать, мало денег, не по пути.
 * Это диагностика подбора, а не наказание: за отказ ничего не бывает.
 */
export type DeclineReason = "far" | "cheap" | "direction" | "busy" | "break" | "other";

export function declineOrder(id: number, expiresAt: string, trackReason: boolean, generation: string, signal: AbortSignal) {
  return apiPost<{ id: number; decline_event_id?: number }>(`/instant/orders/${id}/decline`,
    { offer_expires_at: expiresAt, track_reason: trackReason }, { oneShot: true, _generation: generation, signal });
}

export function recordDeclineReason(id: number, declineId: number, reason: DeclineReason, generation: string, signal: AbortSignal) {
  return apiPost<unknown>(`/instant/orders/${id}/decline-reason`,
    { decline_id: declineId, reason }, { oneShot: true, _generation: generation, signal });
}

/** Подписи причин. Порядок неслучаен: сверху то, что называют чаще всего. */
export const DECLINE_REASONS: { key: DeclineReason; ru: string; ba: string }[] = [
  { key: "far", ru: "Далеко подавать", ba: "Килергә алыҫ" },
  { key: "cheap", ru: "Мало денег", ba: "Аҡса аҙ" },
  { key: "direction", ru: "Не по пути", ba: "Юл ыңғайы түгел" },
  { key: "busy", ru: "Уже занят", ba: "Мәшғүлмен" },
  { key: "break", ru: "Перерыв", ba: "Тәнәфес" },
  { key: "other", ru: "Другое", ba: "Башҡаһы" },
];
export function arrivedOrder(
  id: number, reassigns: number, fix: { lat: number; lng: number; measured_at: string } | null,
  generation: string, signal: AbortSignal, boardingRevision = 0,
): Promise<InstantOrder> {
  return apiPost<InstantOrder>(boardingCommand(id, "arrived", boardingRevision), { reassigns, ...fix },
    { oneShot: true, _generation: generation, signal });
}
export function onboardOrder(id: number, boardingRevision = 0, generation?: string): Promise<InstantOrder> {
  return apiPost<InstantOrder>(boardingCommand(id, "onboard", boardingRevision), undefined,
    { _generation: generation, oneShot: boardingRevision > 0 });
}
export function doneOrder(id: number, boardingRevision = 0, generation?: string): Promise<InstantOrder> {
  return apiPost<InstantOrder>(boardingCommand(id, "done", boardingRevision), undefined,
    { _generation: generation, oneShot: boardingRevision > 0 });
}

export type BreakdownStop = { lat: number; lng: number; measured_at: string; shared: true };

export function finishBreakdownOrder(
  id: number, boardingRevision: number, reassigns: number, stop: BreakdownStop | null,
  generation: string, signal: AbortSignal,
): Promise<InstantOrder> {
  return apiPost<InstantOrder>(`/instant/orders/${id}/breakdown`, {
    boarding_revision: boardingRevision,
    reassigns,
    ...(stop ? { stop } : {}),
  }, { _generation: generation, signal, oneShot: true });
}

/** GET /instant/nearby-drivers — анонимные свободные машины рядом (для карты пассажира). */
export interface NearbyDriver {
  lat: number;
  lng: number;
  eta_min: number;
}
export function fetchNearbyDrivers(
  lat: number,
  lng: number,
  signal?: AbortSignal
): Promise<{ drivers: NearbyDriver[] }> {
  return apiGet<{ drivers: NearbyDriver[] }>(
    `/instant/nearby-drivers?lat=${lat}&lng=${lng}`,
    { signal }
  );
}

// ------------------------------- Онбординг таксиста (580-ФЗ) -------------------------------
export type TaxiAppStatus = "pending" | "approved" | "rejected";

/** GET /taxi/application (заявка таксиста). Не подавал → 404. */
export interface TaxiApplication {
  id: number;
  status: TaxiAppStatus;
  inn: string;
  permit_number: string;
  permit_photo_url: string | null;
  osago_url: string | null;
  selfie_url: string | null;
  criminal_record_url: string | null;
  birth_date: string; // YYYY-MM-DD
  license_since_year: number;
  license_since_date?: string | null;
  comment: string | null; // причина отказа
  created_at: string;
  reviewed_at: string | null;
  // --- сроки документов (_doc_dates на сервере; клиент даты сам не считает) ---
  osago_until: string | null;
  permit_until: string | null;
  inspection_until: string | null;
  /** ОСГОП — страховка пассажиров, обязательна для такси с 2024 года. Старый сервер поле не шлёт. */
  osgop_until?: string | null;
  osago_photo_required?: boolean;
  docs_expired: boolean; // хоть один срок вышел → допуск снят
  docs_missing: string[]; // какие сроки ещё не заполнены
  docs_days_left: number | null; // до ближайшего истечения; отрицательное = просрочен
  /** Что ответил государственный реестр такси (580-ФЗ). Три состояния, различать обязательно:
   *  не спрашивали / реестр молчал (`checked=false`) — не показываем ничего, человек не виноват
   *  в нашем таймауте; подтверждено; разрешения нет — тогда показываем путь получить. */
  permit_registry_checked?: boolean;
  permit_registry_ok?: boolean;
  permit_registry_until?: string | null;
}

/** Тело POST /taxi/apply (TaxiApplyIn). */
export interface TaxiApplyInput {
  inn: string;
  permit_number: string;
  birth_date: string; // YYYY-MM-DD
  license_since_year: number;
  license_since_date?: string | null;
  permit_photo_url?: string;
  osago_url?: string;
  selfie_url?: string;
  criminal_record_url?: string;
  osago_until?: string;
  permit_until?: string;
  inspection_until?: string;
  osgop_until?: string;
  /**
   * ⚠️ Устарело: класс машина больше НЕ заявляет, его считает классификатор по
   * характеристикам ниже. Поле оставлено ради старых клиентов, сервер его игнорирует.
   */
  car_class?: "economy" | "comfort";

  /**
   * Характеристики машины для классификатора.
   *
   * Без года выпуска доступен ТОЛЬКО Эконом — каким бы новым ни был автомобиль:
   * классификатор не угадывает, он считает. Поэтому спрашиваем прямо при подаче,
   * а не оставляем человека навсегда в базовом классе.
   *
   * Модератор потом сверит это с фото и документами: заявленное «есть кондиционер»
   * само по себе класс не открывает.
   */
  car_year?: number | null;
  seats?: number | null;
  car_color?: string;
  car_ac?: boolean;
  car_sedan?: boolean;
  car_leather?: boolean;
  car_light_salon?: boolean;
  /** Опции салона (детское кресло, коляска, животные) — коды из car_class.py. */
  car_options?: string[];
  /** Какие классы водитель готов брать. Пусто = все доступные ему. */
  car_classes_enabled?: string[];
}

function readTaxiApplication(value: unknown, requirePhotoFlag = false): TaxiApplication {
  const app = value as Partial<TaxiApplication> | null;
  if (!app || !Number.isSafeInteger(app.id) || Number(app.id) < 1 ||
      (app.status !== "pending" && app.status !== "approved" && app.status !== "rejected") ||
      typeof app.docs_expired !== "boolean" ||
      (typeof app.osago_photo_required !== "boolean" &&
       (requirePhotoFlag || app.osago_photo_required !== undefined)) ||
      (app.osago_url !== null && typeof app.osago_url !== "string") ||
      typeof app.created_at !== "string" || typeof app.inn !== "string" ||
      typeof app.permit_number !== "string" || typeof app.birth_date !== "string" ||
      !Number.isSafeInteger(app.license_since_year) ||
      ![app.osago_until, app.permit_until, app.inspection_until].every(isNullableDate) ||
      (app.osgop_until !== undefined && !isNullableDate(app.osgop_until))) {
    throw new TypeError("Invalid taxi application response");
  }
  return app as TaxiApplication;
}

function isNullableDate(value: unknown): boolean {
  return value === null || (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value));
}

export async function fetchTaxiApplication(signal?: AbortSignal, generation?: string): Promise<TaxiApplication> {
  return readTaxiApplication(await apiGet<unknown>("/taxi/application", {
    signal, cache: "no-store", _generation: generation,
  }));
}

export async function applyTaxi(body: TaxiApplyInput, generation?: string): Promise<TaxiApplication> {
  return readTaxiApplication(await apiPost<unknown>("/taxi/apply", body, {
    _generation: generation,
  }), true);
}

// ------------------------------- Хелперы UI -------------------------------
/** Активный заказ пассажира — тот, что ещё «живой» (для восстановления экрана). */
export const ACTIVE_PASSENGER_STATUSES: InstantStatus[] = [
  "created",
  "searching",
  "offered",
  "accepted",
  "arriving",
  "onboard",
];

const PASSENGER_ORDER_STATUSES = new Set<InstantStatus>([
  ...ACTIVE_PASSENGER_STATUSES, "scheduled", "done", "cancelled", "expired",
]);

export function isPassengerOrderSnapshot(order: InstantOrder, userId?: number): boolean {
  return Number.isSafeInteger(order?.id) && order.id > 0 && order.role === "passenger" &&
    (order.passenger_id == null || order.passenger_id === userId) && PASSENGER_ORDER_STATUSES.has(order.status) &&
    validTaxiPoints(order) &&
    (order.status !== "expired" || order.wait_until === null ||
      (typeof order.wait_until === "string" && Number.isFinite(serverMs(order.wait_until))));
}

/** Раскрыты ли контакты (телефоны/точная точка) — после accept и до завершения. */
export function isUnlocked(s: InstantStatus): boolean {
  return s === "accepted" || s === "arriving" || s === "onboard";
}

// ------------------------------- Карта спроса (водителю) -------------------------------
/** Анонимная тепловая зона «где сейчас ищут такси» (~1 км сетка, без личностей). */
export interface DemandZone {
  lat: number;
  lng: number;
  weight: number; // 0..1 относительно самой горячей зоны
  requests: number; // активных поисков в зоне
  /**
   * Сколько километров до зоны от текущего места водителя. Поля может не быть:
   * позиции ещё нет — и тогда «зона рядом» честнее выдуманных километров.
   */
  dist_km?: number;
}

export interface DemandMap {
  zones: DemandZone[];
  updated_at: string;
}

/** GET /instant/demand?city= — только одобренный таксист (403 → скрыть блок).
 *  До деплоя release отдаёт 404 → мягкая деградация. */
export function fetchDemand(city?: string, signal?: AbortSignal): Promise<DemandMap> {
  const q = city ? `?city=${encodeURIComponent(city)}` : "";
  return apiGet<DemandMap>(`/instant/demand${q}`, { signal });
}

// --------------------- «В твоём классе никого нет» — альтернативы ---------------------
/**
 * Что предложить, если в выбранном классе машин нет. Молчаливой подмены класса у нас нет:
 * решение всегда за пассажиром, он видит цену ДО согласия и заплатит ровно её.
 * Пустой список = предлагать нечего, честно ждём дальше.
 */
export interface FallbackOption {
  category: string; // standard | comfort | business | minivan
  price: number; // ₽ — цена в этом классе
  price_diff: number; // на сколько дороже/дешевле текущего
}

export interface AlternativesOut {
  after_sec: number; // через сколько секунд поиска показывать предложение
  options: FallbackOption[];
}

export function fetchAlternatives(
  orderId: number,
  signal?: AbortSignal
): Promise<AlternativesOut> {
  return apiGet<AlternativesOut>(`/instant/orders/${orderId}/alternatives`, { signal });
}

/** Пассажир согласился искать и в соседнем классе — цена пересчитывается вниз и фиксируется. */
export function addAlternative(orderId: number, category: string): Promise<InstantOrder> {
  return apiPost<InstantOrder>(`/instant/orders/${orderId}/alternatives`, { category });
}

// --------------------- Смена водителя (лимит часов + дашборд) ---------------------
/**
 * GET /instant/workday — сколько водитель уже на линии, сколько осталось до перерыва,
 * плюс дашборд за сегодня. Лимит смены — не бюрократия: уставший водитель за рулём
 * опаснее пустого заказа.
 */
export interface Workday {
  day: string; // YYYY-MM-DD (местный)
  seconds_online: number;
  limit_sec: number;
  remaining_sec: number;
  limit_hours: number;
  blocked: boolean; // лимит исчерпан → нужен отдых
  unlock_at: string | null;
  return_ride_used: boolean; // «один попутчик домой» уже использован
  /** Недельный потолок (скользящее окно): сколько за неделю и когда он закрыл линию. */
  week_seconds?: number;
  week_limit_hours?: number;
  week_blocked?: boolean;
  // --- дашборд за сегодня (debt.driver_dashboard) ---
  earnings_today: number; // ₽
  gross_today_kop: number;
  fee_today_kop: number;
  net_today_kop: number;
  orders_today: number;
  fee_percent: number;
  tenure_days: number; // справка «сколько с нами», лесенку НЕ двигает
  trips_done: number; // завершённых поездок — позиция на лесенке комиссии
  fee_tiers: number[]; // ступени [3, 8, 15]
  fee_tier_trips: number[]; // границы ступеней в поездках [30, 100]
  fee_next_percent: number | null; // следующая ставка (null = верхняя ступень ИЛИ идёт промо)
  fee_trips_to_next: number | null; // сколько поездок до неё
  /** Промо запуска «первым водителям — 0%». Оно идёт по КАЛЕНДАРЮ, а лесенка выше — по
   *  поездкам: две разные шкалы. Пока `promo_active`, ставку двигает срок, и лесенка молчит
   *  (оба поля выше null); после промо водитель попадёт на `fee_after_promo_percent` —
   *  СВОЮ ступень по числу поездок, а не на следующую. */
  promo_active?: boolean;
  promo_days_left?: number | null;
  fee_after_promo_percent?: number | null;
}

export function fetchWorkday(signal?: AbortSignal): Promise<Workday> {
  return apiGet<Workday>("/instant/workday", { signal });
}

// ------------------------------- Чек за такси -------------------------------
/** GET /instant/orders/{id}/receipt. Телефонов в чеке нет — только факт поездки. */
export interface TaxiReceipt {
  early_finish_reason?: string;
  for_other?: boolean;
  can_rate?: boolean;
  order_id: number;
  role: "driver" | "passenger";
  from_text: string;
  to_text: string;
  done_at: string;
  distance_km: number | null;
  amount: number; // ₽, реально заплаченное (цена минус промокод)
  amount_kop: number;
  price_kop: number; // цена до скидки
  promo_discount_kop: number;
  waiting_fee_kop: number;
  payment_method: string;
  paid: boolean;
  driver_name: string;
  driver_verified: boolean;
  /** Вторая сторона (для разбора спора) — id и имя, без телефона. */
  counterparty_id?: number;
  counterparty_name?: string;
  /** Своя оценка, если уже ставил: чек открывают через неделю, пустые звёзды выглядели как потеря. */
  my_stars?: number;
  my_rating_tags?: string;
  /**
   * Из чего сложилась сумма (2026-08-23). Раньше в чеке была одна цифра, и на вопрос
   * «куда делись деньги» ответить было нечем. Старый сервер полей не шлёт → нули.
   */
  ride_price?: number;
  ride_base_price?: number;
  surge_rub?: number;
  pickup_fee_kop?: number;
  pickup_km?: number;
  pickup_enroute?: boolean;
  options_fee_kop?: number;
  weather_fee_kop?: number;
  weather_kind?: string;
  /**
   * Только для водителя: он реально платит комиссию, поэтому видит её целиком.
   * Пассажиру эти поля НЕ приходят — в Модели А он платит водителю напрямую, наши 15%
   * через него не проходят, и строка «комиссия платформы» была бы неправдой о его деньгах.
   */
  driver_fee_percent?: number;
  driver_fee_kop?: number;
  driver_gross_kop?: number;
  driver_net_kop?: number;
  commission_free_kop?: number;
}

/** 409 = поездка ещё не завершена, 403 = чужой заказ, 404 = нет заказа/эндпоинта. */
export function fetchTaxiReceipt(orderId: number, signal?: AbortSignal): Promise<TaxiReceipt> {
  return apiGet<TaxiReceipt>(`/instant/orders/${orderId}/receipt`, { signal, cache: "no-store" });
}

/** Водитель подтверждает, что получил наличные (пассажир мог уйти, не отметив оплату). */
export function markCashReceived(
  orderId: number
): Promise<{ status: string; method?: string; amount_kop?: number }> {
  return apiPost(`/instant/orders/${orderId}/cash-received`);
}

/** «Забыл вещь в машине» — открывает чат заказа на запись ещё на 48 часов (обе стороны). */
export function reportLostItem(
  orderId: number,
  scope?: { owner: Parameters<typeof apiCommand>[1]; signal: AbortSignal; beforePost: () => void },
): Promise<{ ok?: boolean; until?: string; chat_open_until?: string }> {
  const path = `/instant/orders/${orderId}/lost-item`;
  return scope
    ? apiPost(path, undefined, {
      _generation: scope.owner.generation, signal: scope.signal, beforePost: scope.beforePost, oneShot: true,
    })
    : apiPost(path);
}

// ------------------------- Предрейсовая готовность (580-ФЗ) -------------------------
/** GET /taxi/pretrip — подтвердил ли водитель готовность на сегодня. */
export interface PretripState {
  required: boolean; // выключено на сервере → экран честно говорит «не обязательно»
  confirmed: boolean;
  day: string; // YYYY-MM-DD (локальный день)
  confirmed_at: string | null;
  note: string;
}

type PretripOwner = Parameters<typeof apiCommand>[1];

export function fetchPretrip(
  signal?: AbortSignal,
  scope?: { owner: PretripOwner; allowAttempt: () => Promise<boolean> },
): Promise<PretripState> {
  return scope
    ? apiCommand<PretripState>("/taxi/pretrip", scope.owner, { method: "GET", signal, allowAttempt: scope.allowAttempt })
    : apiGet<PretripState>("/taxi/pretrip", { signal });
}

/** Все три пункта обязательны — «частично готов» это не готов (правило сервера). */
export function confirmPretrip(body: {
  health_ok: boolean;
  car_ok: boolean;
  no_alcohol: boolean;
  note?: string;
}, scope: { owner: PretripOwner; signal: AbortSignal; beforePost: () => void }): Promise<PretripState> {
  return apiPost<PretripState>("/taxi/pretrip", body, {
    _generation: scope.owner.generation,
    signal: scope.signal,
    beforePost: scope.beforePost,
    oneShot: true,
  });
}

// ------------------------- Сроки документов (без пере-подачи) -------------------------
/** Тело POST /taxi/documents (TaxiDocsIn) — частичное обновление, пустые поля не трогаем. */
export interface TaxiDocsInput {
  osago_until?: string | null; // YYYY-MM-DD
  permit_until?: string | null;
  inspection_until?: string | null;
  osgop_until?: string | null;
  osago_url?: string;
  permit_photo_url?: string;
}

/** Продлил ОСАГО — сказал системе, не сбрасывая статус заявки в «на проверке». */
export async function updateTaxiDocuments(body: TaxiDocsInput, generation?: string): Promise<TaxiApplication> {
  return readTaxiApplication(await apiPost<unknown>("/taxi/documents", body, {
    _generation: generation,
  }), true);
}

// ------------------------------- Зона работы таксиста -------------------------------
/**
 * Где водитель готов брать заказы (зеркало GET/POST /instant/zone).
 *
 * Как «Мой район» у Яндекс Про, но бесплатно: в базовом режиме ОБЕ точки заказа
 * внутри зоны, выход за неё — только по тумблеру. Без этого выбора заказы сыплются
 * отовсюду, и водитель читает каждый вручную — именно это и выжигает людей.
 *
 * Влияет только на такси. Попутка (плановые поездки) зоной не ограничивается.
 */
export interface WorkZone {
  work_zone: "city" | "district" | null; // база: мой город/село или весь район
  work_city: string | null;
  work_district: string | null;
  work_intercity: boolean; // готов на выезд загород
  work_regions: boolean; // и в соседние регионы (только вместе с загородом)
  work_direction_id: number | null; // «только в сторону …», необязательно
  work_direction?: { id: number; name_ru: string; name_ba: string } | null;
}

export interface WorkZoneInput {
  zone: "city" | "district";
  work_city?: string | null;
  work_district?: string | null;
  work_intercity?: boolean;
  work_regions?: boolean;
  work_direction_id?: number | null;
}

export function fetchWorkZone(signal?: AbortSignal): Promise<WorkZone> {
  return apiGet<WorkZone>("/instant/zone", { signal });
}

export function saveWorkZone(body: WorkZoneInput): Promise<WorkZone> {
  return apiPost<WorkZone>("/instant/zone", {
    work_zone: body.zone,
    work_city: body.work_city ?? null,
    work_district: body.work_district ?? null,
    work_intercity: body.work_intercity ?? false,
    work_regions: body.work_regions ?? false,
    work_direction_id: body.work_direction_id ?? null,
  });
}

// ================================================================
//  Поездка в пути: то, что происходит ПОСЛЕ «машина найдена».
//  Зеркало instant.py (wait / im-coming / destination / waypoints /
//  stop / payment) и safety.py (stuck / winter-check по заказу).
//
//  До этой волны веб умел только создать заказ и отменить его:
//  всё, что случается между посадкой и высадкой, было доступно
//  лишь в приложении (сверка с Android, 2026-08-30).
// ================================================================

/** Ответ «подожду машину» (POST /instant/orders/{id}/wait). */
export interface WaitResult {
  ok: boolean;
  wait_until: string;
  wait_minutes: number;
  order?: InstantOrder;
}

/**
 * «Подожду машину» после «рядом никого».
 *
 * В райцентре ночью на линии две-три машины, и обе заняты — это норма, а не сбой.
 * Заказ встаёт в очередь, фоновый воркер продолжает искать и пушит, когда найдётся.
 */
export function waitForDriver(orderId: number, generation: string, signal: AbortSignal): Promise<WaitResult> {
  return apiPost<WaitResult>(`/instant/orders/${orderId}/wait`, undefined, { _generation: generation, signal, oneShot: true });
}

/**
 * «Уже выхожу» — пассажир спускается, водитель это видит.
 *
 * Денег не меняет: таймер ожидания идёт как шёл. Это сообщение, а не сделка, —
 * иначе кнопкой начали бы отматывать платное ожидание.
 */
export function imComing(orderId: number): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/instant/orders/${orderId}/im-coming`);
}

/** Пересчёт при смене адреса или остановок (общий ответ destination/waypoints). */
export interface DestinationQuote {
  /** После скидок и компенсаций, без ожидания. У старого сервера отсутствует. */
  total_kop?: number;
  ok?: boolean;
  /** Новая цена целиком: проеденное + остаток до новой точки. */
  price: number;
  /** Сколько было до смены — чтобы показать «станет 480 ₽ вместо 320 ₽». */
  old_price: number;
  driven_km: number;
  rest_km: number;
  distance_km: number;
  /** Межгород или цена выросла втрое → сначала спрашиваем водителя. */
  needs_driver_ok: boolean;
  /** Почему спрашиваем: intercity | price_jump. */
  ask_reason?: string;
  /** Адрес уже поменялся (false у превью и когда ждём водителя). */
  applied: boolean;
  /** Предложение ушло водителю, ждём его слова. */
  waiting_driver?: boolean;
  order?: InstantOrder;
}

/** Посчитать смену адреса, ничего не меняя: человек видит цену ДО согласия. */
export function previewDestination(
  orderId: number,
  to: { lat: number; lng: number; text?: string }
): Promise<DestinationQuote> {
  return apiPost<DestinationQuote>(`/instant/orders/${orderId}/destination`, {
    to_lat: to.lat,
    to_lng: to.lng,
    to_text: (to.text ?? "").slice(0, 200),
    preview: true,
  });
}

/**
 * Сменить адрес назначения. Цену считает сервер — из клиента она не принимается.
 *
 * Сеть отвалилась → ошибка наружу, экран честно говорит «не получилось». Откладывать
 * «на потом» нельзя: человек будет уверен, что адрес сменился, а машина поедет по старому.
 */
function applyRoute(orderId: number, action: "destination" | "waypoints", body: object,
  maxPriceKop: number, generation: string, boardingRevision: number): Promise<DestinationQuote> {
  const owner = getAccountSession();
  if (!owner || owner.generation !== generation || !Number.isSafeInteger(maxPriceKop) || maxPriceKop < 0) {
    return Promise.reject(new Error("Invalid route consent"));
  }
  return apiCommand<DestinationQuote>(boardingCommand(orderId, action, boardingRevision), owner, {
    method: "POST", oneShot: true, body: JSON.stringify({ ...body, max_price_kop: maxPriceKop }),
  });
}

export function changeDestination(
  orderId: number,
  to: { lat: number; lng: number; text?: string },
  maxPriceKop: number,
  generation: string,
  boardingRevision = 0,
): Promise<DestinationQuote> {
  return applyRoute(orderId, "destination", {
    to_lat: to.lat,
    to_lng: to.lng,
    to_text: (to.text ?? "").slice(0, 200),
    preview: false,
  }, maxPriceKop, generation, boardingRevision);
}

/** Водитель: «Понял, вижу новый адрес». Снимает с пассажира тревогу «а он вообще знает?». */
export function ackDestination(orderId: number, destinationChanges: number, boardingRevision = 0): Promise<{ ok: boolean; order?: InstantOrder }> {
  return apiPost(boardingCommand(orderId, "destination/ack", boardingRevision), { destination_changes: destinationChanges });
}

/** Водитель согласился на крупную смену (межгород / тройная цена). */
export function acceptDestination(orderId: number, askedAt: string, boardingRevision = 0): Promise<{ ok: boolean; order?: InstantOrder }> {
  if (!askedAt?.trim()) throw new RangeError("Missing destination proposal version");
  return apiPost(boardingCommand(orderId, "destination/accept", boardingRevision), { asked_at: askedAt }, { oneShot: true });
}

/** Почему водитель не может ехать по новому адресу. */
export type DeclineDestinationReason = "shift_end" | "out_of_zone" | "no_fuel" | "other";

/**
 * Водитель не может ехать дальше.
 *
 * Ждали согласия на крупную смену → поездка продолжается по СТАРОМУ адресу.
 * Иначе поездка ЗАВЕРШАЕТСЯ там, где стоит машина: километры проеханы, деньги за них
 * причитаются. Это не отмена — работа сделана.
 */
export function declineDestination(
  orderId: number,
  reason: DeclineDestinationReason,
  askedAt: string,
  boardingRevision = 0,
): Promise<{ ok: boolean; kept_old_destination?: boolean; finished_early?: boolean; order?: InstantOrder }> {
  return apiPost(boardingCommand(orderId, "destination/decline", boardingRevision),
    { reason, asked_at: askedAt }, { oneShot: true });
}

/**
 * Заменить набор остановок уже в поездке.
 *
 * Проеденные сервер сохранит сам — их не передаём и убрать нельзя. Порядок задаётся
 * порядком точек; переставлять на ходу нельзя (водитель уже едет к первой).
 */
type RouteStop = { lat: number; lng: number; text?: string };
function routeStops(stops: RouteStop[]) {
  return {
    waypoints: stops.slice(0, 3).map((s) => ({
      lat: s.lat,
      lng: s.lng,
      text: (s.text ?? "").slice(0, 200),
    })),
  };
}

// Старый /waypoints сразу меняет маршрут даже с preview:true.
export function previewWaypoints(orderId: number, stops: RouteStop[]) {
  return apiPost<DestinationQuote>(`/instant/orders/${orderId}/waypoints/preview`,
    { ...routeStops(stops), preview: true });
}

export function setWaypoints(orderId: number, stops: RouteStop[], maxPriceKop: number, generation: string, boardingRevision = 0) {
  return applyRoute(orderId, "waypoints", routeStops(stops), maxPriceKop, generation, boardingRevision);
}

/**
 * Водитель отмечает «Стоим» на остановке и «Поехали», когда тронулся.
 *
 * Кнопкой, а не автоматом по координатам: машина в пробке у светофора рядом с остановкой
 * начала бы «зарабатывать» сама, а разбираться пришлось бы пассажиру.
 */
export function setStop(
  orderId: number,
  standing: boolean,
  expectedRevision: number,
  owner: Parameters<typeof apiCommand>[1],
  signal: AbortSignal,
  boardingRevision = 0,
): Promise<{ ok: boolean; standing: boolean; order: InstantOrder }> {
  return apiCommand(boardingCommand(orderId, "stop", boardingRevision), owner, {
    method: "PUT",
    signal,
    oneShot: true,
    body: JSON.stringify({ standing, expected_stop_revision: expectedRevision }),
  });
}

/** Способы расчёта, которые сервер принимает. Карты и счёт заведены, но выключены. */
export type PaymentMethod = "cash" | "sbp" | "negotiate";

/**
 * Пассажир меняет способ расчёта — до самого конца поездки.
 *
 * Про наличные человек вспоминает ровно тогда, когда лезет в карман, то есть уже сидя
 * в машине. Водителю уходит уведомление: тихая подмена договорённости хуже, чем её смена.
 */
export function setPaymentMethod(
  orderId: number,
  method: PaymentMethod
): Promise<{ payment_method: string; changed?: boolean }> {
  return apiPost(`/instant/orders/${orderId}/payment`, { method });
}

/** Водитель подтверждает, что увидел изменившийся способ расчёта. */
export function ackPaymentMethod(orderId: number): Promise<{ ok: boolean }> {
  return apiPost(`/instant/orders/${orderId}/payment/ack`);
}

// ------------------------------- «Что-то не так с ценой» -------------------------------
/**
 * Жалоба на цену (POST /instant/price-complaint). Заказ необязателен: жалуются чаще
 * на ОЦЕНКУ до поездки, чем на завершённую. Координат в теле нет и быть не должно —
 * уходят только строки счёта, как их видел человек.
 */
export interface PriceComplaintInput {
  order_id?: number | null;
  kind?: "taxi" | "courier";
  price?: number;
  reason?: string;
  comment?: string;
  breakdown?: Record<string, number | string>;
}

export function sendPriceComplaint(
  body: PriceComplaintInput
): Promise<{ ok?: boolean; id?: number }> {
  return apiPost(`/instant/price-complaint`, {
    order_id: body.order_id ?? null,
    kind: body.kind ?? "taxi",
    price: body.price ?? 0,
    reason: (body.reason ?? "other").slice(0, 32),
    comment: (body.comment ?? "").slice(0, 500),
    breakdown: body.breakdown ?? {},
  });
}

// ================================================================
//  Классы машин водителя (taxi.py: GET/POST /taxi/classes).
//
//  Класс машина ЗАСЛУЖИВАЕТ, а не заявляет: характеристики ставит
//  модератор, а водитель только включает то, что ему уже доступно.
//  В вебе экрана не было совсем — таксист с сайта не мог ни узнать,
//  чего не хватает до Комфорта, ни включить Минивэн
//  (сверка с Android, 2026-08-30).
// ================================================================

/** Класс машины. Категория заказа та же, кроме исторического economy → standard. */
export type CarClass = "economy" | "comfort" | "business" | "minivan";

/**
 * Чего машине не хватает до класса — КОДАМИ. Подписи живут в клиенте на двух языках:
 * сервер не должен решать, как это звучит по-башкирски.
 */
export type CarClassMissing =
  | "clean_salon"
  | "year_unknown"
  | "too_old"
  | "no_ac"
  | "body"
  | "few_seats"
  | "not_sedan"
  | "color_business"
  | "no_leather"
  | "not_verified_premium"
  | "too_many_seats"
  | "unknown_class";

/** Опции салона. Это НЕ класс: кресло возит машина любого класса. */
export type CarOption =
  | "seat_0_1"
  | "seat_1_4"
  | "seat_4_7"
  | "booster"
  | "wheelchair"
  | "guide_dog"
  | "stroller"
  | "pets"
  | "big_luggage"
  | "charger";

/** Один класс в витрине водителя. */
export interface CarClassRow {
  car_class: CarClass | string;
  category: string;
  /** Машина проходит по требованиям. */
  available: boolean;
  /** Водитель сам включил этот класс. */
  enabled: boolean;
  missing: (CarClassMissing | string)[];
  /**
   * Сколько водителей класса уже набралось в районе и сколько нужно, чтобы он открылся.
   * Не статистика ради статистики: видя «не хватает одного», человек зовёт знакомого —
   * и класс открывается им обоим.
   */
  drivers_have: number;
  drivers_need: number;
  open: boolean;
  /** Он будет первым в районе — это стоит сказать вслух. */
  first: boolean;
}

export interface DriverClasses {
  /** Район, по которому считается набор водителей. */
  place: string;
  classes: CarClassRow[];
  options: (CarOption | string)[];
  all_options: (CarOption | string)[];
  /** Что модератор знает о машине. Водитель это не правит — иначе классы обходятся полем. */
  car: {
    year: number | null;
    seats: number | null;
    color: string | null;
    ac: boolean;
    sedan: boolean;
    leather: boolean;
    light_salon: boolean;
    premium: boolean;
    clean: boolean;
    body_ok: boolean;
    color_ok: boolean;
  };
}

export function fetchDriverClasses(signal?: AbortSignal): Promise<DriverClasses> {
  return apiGet<DriverClasses>("/taxi/classes", { signal });
}

/**
 * Включить классы и отметить опции салона. Без пере-подачи заявки: возить кресло
 * человек начинает в среду, а не в день модерации. Включить можно только доступное —
 * лишнее сервер отфильтрует молча.
 */
export function saveDriverClasses(body: {
  car_classes_enabled?: (CarClass | string)[] | null;
  car_options?: (CarOption | string)[] | null;
}): Promise<DriverClasses> {
  return apiPost<DriverClasses>("/taxi/classes", {
    car_classes_enabled: body.car_classes_enabled ?? null,
    car_options: body.car_options ?? null,
  });
}

// ================================================================
//  Лист ожидания раннего доступа (waitlist.py: POST /waitlist).
//
//  Такси включается по городам: пока в районе нет машин, запускать
//  сервис честнее не «наполовину», а никак. Но человеку, который
//  открыл экран и увидел «пока не работает», надо оставить дверь:
//  один номер — и мы позовём, когда включим.
//
//  Ручка ПУБЛИЧНАЯ: сюда шлют и лендинг, и приложение до входа.
//  В вебе кнопки не было — экран «такси скоро» заканчивался ничем
//  (сверка с Android, 2026-08-30).
// ================================================================

/** Кем человек хочет быть, когда такси включат. Водителям — свой ответ и своя очередь. */
export type WaitlistRole = "passenger" | "driver";

export function joinWaitlist(body: {
  phone: string;
  city?: string;
  role?: WaitlistRole;
}): Promise<{ ok?: boolean }> {
  return apiPost(
    "/waitlist",
    {
      phone: body.phone.replace(/[\s\-()]/g, "").slice(0, 32),
      city: (body.city ?? "").trim().slice(0, 80) || null,
      role: body.role ?? "passenger",
    },
    // Публичная ручка: человек ещё не вошёл, и требовать вход ради записи в очередь —
    // ровно тот барьер, из-за которого он и уйдёт.
    { auth: false }
  );
}
