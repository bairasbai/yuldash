// ================================================================
//  Админка Юлдаша (Волна 8А — ядро модерации).
//  Зеркало admin-эндпоинтов backend:
//    requests.py  · POST /admin/request-for-phone, GET /requests/{id}/responses,
//                   POST /responses/{id}/accept
//    drivers.py   · GET /admin/drivers/pending, POST /admin/drivers/{id}/moderate,
//                   GET /secure/docs/{name} (защищённые фото — только админ/владелец)
//    safety.py    · GET /admin/reports, POST /admin/reports/{id}/resolve|reject,
//                   POST /admin/quality/{id}/pause|unpause
//    payments.py  · GET /admin/payments/pending, POST /admin/payments/{id}/confirm|reject,
//                   GET /admin/payments/summary
//  Все ручки требуют role == "admin" (иначе 403). До мержа release на прод — 404/405 (мягко).
// ================================================================
import { API_BASE, apiCommand, apiGet, apiPost, apiDelete, getSessionGeneration, getToken, isOwnApiUrl } from "./client";
import type { DetourContext } from "./incidents";
import type { DetourDutyQueue, DetourFollowup, DetourFollowupAdmin } from "./detourDuty";
import type { DetourOwnerCaseAnswer } from "./detourOwnerAnswers";
import { isResponseBookingId, type ResponseItem } from "./requests";
import type { Parcel } from "./parcels";

// ----------------------------- 2. Заявка за юзера -----------------------------
export interface AdminRequestIn {
  phone: string;
  name?: string;
  from_city: string;
  to_city: string;
  desired_at?: string | null;
  seats?: number;
  comment?: string;
}

/** POST /admin/request-for-phone — оформить заявку ЗА пользователя по телефону. */
export function adminRequestForPhone(body: AdminRequestIn): Promise<{ id: number }> {
  return apiPost<{ id: number }>("/admin/request-for-phone", body);
}

// ----------------------------- 3. Принять отклик за юзера -----------------------------
export type AdminResponseOwner = { generation: string; userId: number };

/** GET /requests/{id}/responses — отклики на заявку (админ видит любые). */
export async function adminRequestResponses(
  requestId: number, owner: AdminResponseOwner, signal: AbortSignal, checkingStatus: boolean,
): Promise<ResponseItem[]> {
  const list = await apiCommand<ResponseItem[]>(`/requests/${requestId}/responses`, owner, {
    method: "GET", signal, oneShot: checkingStatus,
  });
  if (!Array.isArray(list)) throw new TypeError("Invalid admin response list");
  return list.filter((item) =>
    Number.isSafeInteger(item?.id) && item.id > 0 &&
    (item.request_id === requestId || (!checkingStatus && item.request_id === undefined)),
  );
}

/** POST /responses/{id}/accept — принять отклик ЗА пользователя (создаёт поездку+бронь). */
export async function adminAcceptResponse(
  responseId: number, offerVersion: string, owner: AdminResponseOwner, signal: AbortSignal,
): Promise<{ booking_id: number }> {
  const result = await apiCommand<{ booking_id?: unknown } | null>(`/responses/${responseId}/accept`, owner, {
    method: "POST", body: JSON.stringify({ offer_version: offerVersion }), signal, oneShot: true,
  });
  if (!isResponseBookingId(result?.booking_id)) throw new TypeError("Invalid accepted booking response");
  return { booking_id: result.booking_id };
}

// ----------------------------- 4. Модерация водителей -----------------------------
export interface PendingDriver {
  user_id: number;
  review_version?: string | null;
  name: string;
  phone: string;
  car: string;
  license_url: string;
  car_photo_url: string;
  autocheck_result: string; // pass / needs_human / reject / error / ""
  autocheck_score: number;
  autocheck_data: string; // JSON: распознанные поля + коды причин
  /** Что водитель заявил о себе: "female" | "male" | "" — подтверждает модератор по правам. */
  gender_claimed?: string;
  gender_verified?: boolean;
}

/** GET /admin/drivers/pending — водители на проверке (docs_status=pending). */
export function fetchPendingDrivers(signal?: AbortSignal): Promise<PendingDriver[]> {
  return apiGet<PendingDriver[]>("/admin/drivers/pending", { signal, cache: "no-store" });
}

/**
 * POST /admin/drivers/{id}/moderate — подтвердить (verified) или отклонить.
 *
 * Версия связывает решение с показанными модератору документами.
 * Подтверждение пола по фото прав отдельно от одобрения
 * документов, потому что решает не то же самое: пока пол не подтверждён живым
 * человеком, бейдж «женщина за рулём» не показывается и женские заказы такси
 * такому водителю не приходят. Слова самого водителя тут недостаточно —
 * иначе фильтр, который женщина включает ради безопасности, ничего не значит.
 */
export function moderateDriver(
  userId: number,
  approve: boolean,
  reviewVersion: string,
  genderVerified?: boolean,
  signal?: AbortSignal,
): Promise<{ user_id: number; verified: boolean; docs_status: string; gender_verified: boolean }> {
  const body: { approve: boolean; review_version: string; gender_verified?: boolean } = {
    approve,
    review_version: reviewVersion,
  };
  if (genderVerified !== undefined) body.gender_verified = genderVerified;
  return apiPost(`/admin/drivers/${userId}/moderate`, body, { signal, oneShot: true });
}

/**
 * Загрузить защищённое фото документа с Bearer-токеном и вернуть blob-URL.
 * <img src> не умеет слать заголовок Authorization, поэтому тянем сами → objectURL.
 * URL из бэка абсолютный (secure_docs_url). Вызывающий обязан URL.revokeObjectURL при размонтировании.
 */
export async function fetchSecureDoc(
  url: string,
  signal?: AbortSignal,
  imagePreview = false,
): Promise<string> {
  // Токен подставляем только своему серверу — иначе ссылка из чужой заявки увела бы
  // доступ администратора на чужой домен (см. isOwnApiUrl).
  if (!isOwnApiUrl(url)) throw new Error("doc host not allowed");
  const token = getToken();
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    signal,
    cache: imagePreview ? "no-store" : undefined,
  });
  if (!res.ok) throw new Error(`doc ${res.status}`);
  const blob = await res.blob();
  return URL.createObjectURL(imagePreview ? await rasterPreview(blob) : blob);
}

async function rasterPreview(blob: Blob): Promise<Blob> {
  // Объектное хранилище может вернуть общий Content-Type. Открываем только растровые снимки.
  const head = new Uint8Array(await blob.slice(0, 12).arrayBuffer());
  const typeCode = String.fromCharCode(...head);
  let mime: string;
  if (head[0] === 0xff && head[1] === 0xd8 && head[2] === 0xff) mime = "image/jpeg";
  else if (typeCode.startsWith("\x89PNG\r\n\x1a\n")) mime = "image/png";
  else if (typeCode.startsWith("RIFF") && typeCode.slice(8) === "WEBP") mime = "image/webp";
  else if (typeCode.startsWith("GIF87a") || typeCode.startsWith("GIF89a")) mime = "image/gif";
  else if (typeCode.slice(4, 8) === "ftyp" && /^(?:hei[cxms]|hev[cms]|mif1|msf1)$/.test(typeCode.slice(8))) mime = "image/heic";
  else throw new Error("doc is not a supported image");
  return blob.slice(0, blob.size, mime);
}

/** Предпросмотр принадлежит сессии и живёт до закрытия карточки. */
export function loadSecureDocPreview(
  url: string,
  generation: string,
  onReady: (src: string) => void,
  onError: () => void,
): () => void {
  const controller = new AbortController();
  const current = () => !controller.signal.aborted && generation === getSessionGeneration() && Boolean(getToken());
  const target = url.startsWith("/") && !url.startsWith("//") ? `${API_BASE}${url}` : url;
  let preview: string | null = null;
  if (current()) {
    void fetchSecureDoc(target, controller.signal, true)
      .then((src) => {
        if (!current()) {
          URL.revokeObjectURL(src);
          return;
        }
        preview = src;
        onReady(src);
      })
      .catch(() => { if (current()) onError(); });
  }
  return () => {
    controller.abort();
    if (preview) URL.revokeObjectURL(preview);
    preview = null;
  };
}

// ----------------------------- 5. Жалобы -----------------------------
export interface AdminReport {
  id: number;
  reporter_name: string; // виден ТОЛЬКО админу
  target_name: string;
  target_phone: string;
  reason: string;
  created_at: string;
  category: string;
  status: string; // new | reviewing | resolved | rejected
  resolution?: string | null;
  order_id?: number | null;
  booking_id?: number | null;
  parcel_id?: number | null;
  target_user_id: number;
}

/** GET /admin/reports — жалобы для разбора. Фильтры ?status ?category. */
export function fetchAdminReports(
  opts?: { status?: string; category?: string; signal?: AbortSignal }
): Promise<AdminReport[]> {
  const q = new URLSearchParams();
  if (opts?.status) q.set("status", opts.status);
  if (opts?.category) q.set("category", opts.category);
  const qs = q.toString();
  return apiGet<AdminReport[]>(`/admin/reports${qs ? `?${qs}` : ""}`, { signal: opts?.signal });
}

/** POST /admin/reports/{id}/resolve — жалоба подтверждена. keep_pause держит паузу «до разбора». */
export function resolveReport(
  reportId: number,
  body?: { resolution?: string; keep_pause?: boolean }
): Promise<AdminReport> {
  return apiPost<AdminReport>(`/admin/reports/${reportId}/resolve`, body ?? {});
}

/** POST /admin/reports/{id}/reject — жалоба не подтвердилась. */
export function rejectReport(reportId: number, resolution?: string): Promise<AdminReport> {
  return apiPost<AdminReport>(`/admin/reports/${reportId}/reject`, { resolution: resolution ?? "" });
}

/** POST /admin/quality/{id}/pause — вручную поставить/продлить паузу такси (попутка работает). */
export function qualityPause(
  userId: number,
  hours: number
): Promise<{ ok: boolean; taxi_paused_until: string | null; reason: string | null }> {
  return apiPost(`/admin/quality/${userId}/pause`, { hours });
}

/** POST /admin/quality/{id}/unpause — снять ручную паузу и получить остаток ограничений. */
export async function qualityUnpause(userId: number): Promise<{ ok: true; taxi_paused_until: string | null }> {
  const result = await apiPost<{ ok?: unknown; taxi_paused_until?: unknown } | null>(`/admin/quality/${userId}/unpause`);
  const deadline = result?.taxi_paused_until;
  if (result?.ok !== true || (deadline !== null && (typeof deadline !== "string" || !deadline.trim()))) {
    throw new TypeError("Invalid manual taxi pause release");
  }
  return { ok: true, taxi_paused_until: deadline };
}

// ----------------------------- 6. Заявки на оплату (СБП «на доверии») -----------------------------
export interface PendingPayment {
  payment_id: number;
  purpose: string; // boost | donate | support | ad
  tier?: string | null;
  amount: number; // рубли (бэк уже делит копейки на 100)
  ride_id?: number | null;
  note: string;
  payer_name: string;
  payer_phone: string;
  created_at: string;
}

/** GET /admin/payments/pending — платежи на подтверждение (СБП). */
export function fetchPendingPayments(signal?: AbortSignal): Promise<PendingPayment[]> {
  return apiGet<PendingPayment[]>("/admin/payments/pending", { signal });
}

export type AdminQueueWriteOptions = {
  signal: AbortSignal;
  beforePost: () => void;
};

/** POST /admin/payments/{id}/confirm — деньги пришли → активировать. */
export function confirmPayment(paymentId: number, options: AdminQueueWriteOptions): Promise<{ payment_id: number; status: string }> {
  return apiPost(`/admin/payments/${paymentId}/confirm`, undefined, { ...options, oneShot: true });
}

/** POST /admin/payments/{id}/reject — деньги не пришли → отменить. */
export function rejectPayment(paymentId: number, options: AdminQueueWriteOptions): Promise<{ payment_id: number; status: string }> {
  return apiPost(`/admin/payments/${paymentId}/reject`, undefined, { ...options, oneShot: true });
}

export interface PaymentsSummary {
  donate: { count: number; sum_rub: number };
  boost: { count: number; sum_rub: number };
  support: { count: number; sum_rub: number };
}

/** GET /admin/payments/summary — сводка подтверждённых платежей. */
export function fetchPaymentsSummary(signal?: AbortSignal): Promise<PaymentsSummary> {
  return apiGet<PaymentsSummary>("/admin/payments/summary", { signal });
}

// ================================================================
//  Волна 8Б — расширение админки. Зеркало backend-роутеров:
//    reviews.py · GET /admin/reviews/pending, /admin/ratings/pending;
//                 POST /admin/{reviews|ratings}/{id}/publish {published}
//    ads.py     · GET /admin/ads, /ads/stats; POST /admin/ads/{id}/approve|reject|status; DELETE /admin/ads/{id}
//    taxi.py    · GET /admin/taxi-applications, /admin/taxi-cities, /admin/taxi/pulse;
//                 POST /admin/taxi-applications/{id}/approve|reject, /admin/taxi-cities; DELETE …
//    waitlist.py· GET /admin/waitlist; POST /admin/waitlist/invite
//  Все требуют role == "admin" (иначе 403). До мержа release на прод — 404/405 (мягко).
// ================================================================

// ----------------------------- 7. Модерация отзывов -----------------------------
/** Отзыв о приложении (для лендинга) — ждёт модерации. */
export interface PendingAppReview {
  id: number;
  user_id?: number | null;
  name: string;
  city: string;
  stars: number;
  text: string;
  published: boolean;
  created_at: string;
}

/** Текстовый отзыв о поездке (Rating.text) — ждёт модерации. */
export interface PendingRating {
  id: number;
  author: string; // кто оставил (видит только админ)
  ratee_id: number; // кому адресован
  // Имя того, О КОМ отзыв: без него админ модерировал вслепую — видел текст,
  // но не знал, чей это профиль и кому прилетит публикация. Телефонов тут нет.
  ratee: string;
  stars: number;
  text: string;
  created_at: string;
}

/** GET /admin/reviews/pending — отзывы о приложении на модерации. */
export function fetchPendingAppReviews(signal?: AbortSignal): Promise<PendingAppReview[]> {
  return apiGet<PendingAppReview[]>("/admin/reviews/pending", { signal });
}

/** POST /admin/reviews/{id}/publish — одобрить (или снять) отзыв о приложении. */
export function publishAppReview(id: number, published: boolean): Promise<PendingAppReview> {
  return apiPost<PendingAppReview>(`/admin/reviews/${id}/publish`, { published });
}

/** GET /admin/ratings/pending — текстовые отзывы о поездках на модерации. */
export function fetchPendingRatings(signal?: AbortSignal): Promise<PendingRating[]> {
  return apiGet<PendingRating[]>("/admin/ratings/pending", { signal });
}

/** POST /admin/ratings/{id}/publish — одобрить (или снять) текст отзыва о поездке. */
export function publishRating(id: number, published: boolean): Promise<PendingRating> {
  return apiPost<PendingRating>(`/admin/ratings/${id}/publish`, { published });
}

// ----------------------------- 8. Модерация рекламы -----------------------------
export interface AdminAd {
  id: string;
  partner: string;
  partner_contact: string;
  title: string;
  text: string;
  button: string;
  target: string;
  image: string;
  erid: string;
  plan: string; // founder | standard | premium
  package: string; // код тарифа партнёра (city/route/main), '' у админских
  placements: string[];
  cities: string[];
  priority: number;
  status: string; // draft | pending_review | active | rejected | paused | expired | archived
  reject_reason: string;
  owner_id: number | null; // партнёр (self-serve) или null (админское)
  paid: boolean;
  live: boolean;
  expired: boolean;
  founder_lock: boolean;
  starts_at: string | null;
  ends_at: string | null;
  created_at: string | null;
}

export interface AdminAdsResponse {
  founder_used: number;
  founder_limit: number;
  items: AdminAd[];
}

/** Показы/клики по объявлениям: { [ad_id]: {impressions, clicks} }. */
export type AdStats = Record<string, { impressions: number; clicks: number }>;

/** GET /admin/ads — все объявления (кроме архива) + занятые founder-слоты. */
export function fetchAdminAds(signal?: AbortSignal): Promise<AdminAdsResponse> {
  return apiGet<AdminAdsResponse>("/admin/ads", { signal });
}

/** GET /ads/stats — сводка показов/кликов (только админ). */
export function fetchAdStats(signal?: AbortSignal): Promise<AdStats> {
  return apiGet<AdStats>("/ads/stats", { signal });
}

/** POST /admin/ads/{id}/approve — одобрить (pending_review → active). erid — маркировка ОРД. */
export function approveAd(id: string, erid: string): Promise<unknown> {
  return apiPost(`/admin/ads/${id}/approve`, { erid });
}

/** POST /admin/ads/{id}/reject — отклонить с причиной (→ rejected). */
export function rejectAd(id: string, reason: string): Promise<unknown> {
  return apiPost(`/admin/ads/${id}/reject`, { reason });
}

/** POST /admin/ads/{id}/status — опубликовать/пауза/архив. */
export function setAdStatus(id: string, status: string): Promise<unknown> {
  return apiPost(`/admin/ads/${id}/status`, { status });
}

/** DELETE /admin/ads/{id} — мягкое удаление (в архив). */
export function archiveAd(
  id: string,
  owner: { generation: string; userId: number },
  allowAttempt: () => Promise<boolean>,
): Promise<{ ok: boolean }> {
  return apiCommand(`/admin/ads/${id}`, owner, { method: "DELETE", oneShot: true, allowAttempt });
}

// ----------------------------- 9. Заявки таксистов + города -----------------------------
interface TaxiReviewVehicle {
  make: string;
  model: string;
  color: string;
  year: number | null;
  seats: number;
  ac: boolean;
  sedan: boolean;
  leather: boolean;
  light_salon: boolean;
  classes: string[];
}

export interface TaxiApplication {
  id: number;
  status: string; // pending | approved | rejected
  inn: string;
  permit_number: string;
  permit_photo_url: string | null;
  osago_url: string | null;
  selfie_url: string | null;
  criminal_record_url: string | null;
  birth_date: string;
  license_since_year: number;
  comment: string | null;
  created_at: string;
  reviewed_at: string | null;
  user_id: number;
  name: string;
  phone: string;
  car_class: string; // economy | comfort (заявленный)
  vehicle?: TaxiReviewVehicle | null;
  review_version?: string;
  class_review_supported?: boolean;
  invited_by: string | null; // кто пригласил (доверие «между своими»)
}

export interface TaxiClassDecision {
  confirmed_classes: ("comfort" | "business" | "minivan")[];
  car_premium_verified?: true;
  car_year?: number;
  car_ac?: boolean;
  car_sedan?: boolean;
  car_leather?: boolean;
  car_light_salon?: boolean;
}

export interface TaxiCity {
  id: number;
  city: string;
  enabled: boolean;
  created_at: string;
}

/** GET /admin/taxi-applications?status= — очередь заявок таксистов (580-ФЗ). */
export function fetchTaxiApplications(status: string, signal?: AbortSignal): Promise<TaxiApplication[]> {
  return apiGet<TaxiApplication[]>(`/admin/taxi-applications?status=${encodeURIComponent(status)}`, { signal });
}

/** POST /admin/taxi-applications/{id}/approve — одобрить (опц. финальный класс машины). */
export function approveTaxiApp(id: number, carClass?: "economy" | "comfort", reviewVersion?: string): Promise<{ id: number; status: string }> {
  return apiPost(`/admin/taxi-applications/${id}/approve`, { car_class: carClass, review_version: reviewVersion });
}

/** Явное решение модератора для просмотренной версии заявки. */
export function confirmTaxiClasses(id: number, reviewVersion: string, decision: TaxiClassDecision): Promise<{ id: number; status: string }> {
  return apiPost(`/admin/taxi-applications/${id}/approve`, { ...decision, review_version: reviewVersion });
}

/** POST /admin/taxi-applications/{id}/reject — отклонить с комментарием. */
export function rejectTaxiApp(id: number, comment: string, reviewVersion?: string): Promise<{ id: number; status: string }> {
  return apiPost(`/admin/taxi-applications/${id}/reject`, { comment, review_version: reviewVersion });
}

/** GET /admin/taxi-cities — города, где включено такси. */
export function fetchTaxiCities(signal?: AbortSignal): Promise<TaxiCity[]> {
  return apiGet<TaxiCity[]>("/admin/taxi-cities", { signal });
}

/** POST /admin/taxi-cities — добавить город или обновить его флаг (без дублей по имени). */
export function upsertTaxiCity(city: string, enabled: boolean): Promise<TaxiCity> {
  return apiPost<TaxiCity>("/admin/taxi-cities", { city, enabled });
}

/** DELETE /admin/taxi-cities/{id} — убрать город из списка такси. */
export function deleteTaxiCity(id: number): Promise<{ ok: boolean }> {
  return apiDelete<{ ok: boolean }>(`/admin/taxi-cities/${id}`);
}

// ----------------------------- 10. Пульс такси -----------------------------
export interface TaxiPulseCity {
  city: string;
  online: number;
  active: number;
}

/** Один день воронки: сколько раз смотрели цену и сколько из этого стало заказом. */
export interface TaxiFunnelDay {
  day: string; // YYYY-MM-DD, местная дата
  views: number;
  orders: number;
}

/**
 * Воронка «посмотрел цену → заказал» (backend/app/funnel.py).
 * Проценты — number | null: null значит «никто не смотрел», и это НЕ 0%.
 */
export interface TaxiFunnel {
  window_days: number;
  views_today: number;
  orders_today: number;
  percent_today: number | null;
  views_period: number;
  orders_period: number;
  percent_period: number | null;
  by_day: TaxiFunnelDay[];
}

export interface TaxiPulse {
  drivers_online: number;
  orders_active: number;
  orders_today: number;
  done_today: number;
  cancelled_today: number;
  no_show_today: number;
  gps_suspects_today: number;
  contact_then_cancel_today: number;
  avg_search_sec_today: number | null;
  funnel?: TaxiFunnel;
  by_city: TaxiPulseCity[];
}

/** GET /admin/taxi/pulse — живая сводка такси (на линии / активные заказы / по городам). */
export function fetchTaxiPulse(signal?: AbortSignal): Promise<TaxiPulse> {
  return apiGet<TaxiPulse>("/admin/taxi/pulse", { signal, cache: "no-store" });
}

// ----------------------------- 11. Лист ожидания -----------------------------
export interface WaitlistEntry {
  id: number;
  phone: string;
  city: string | null;
  role: string; // passenger | driver
  created_at: string;
  invited_at: string | null;
}

export interface WaitlistResponse {
  total: number;
  invited: number;
  by_city: { city: string; count: number }[];
  by_role: { passenger: number; driver: number };
  items: WaitlistEntry[];
}

/** GET /admin/waitlist — счётчики набора (по всей базе) + список по фильтрам. */
export function fetchWaitlist(
  opts?: { city?: string; role?: string; invited?: boolean; limit?: number; signal?: AbortSignal }
): Promise<WaitlistResponse> {
  const q = new URLSearchParams();
  if (opts?.city) q.set("city", opts.city);
  if (opts?.role) q.set("role", opts.role);
  if (opts?.invited !== undefined) q.set("invited", String(opts.invited));
  if (opts?.limit) q.set("limit", String(opts.limit));
  const qs = q.toString();
  return apiGet<WaitlistResponse>(`/admin/waitlist${qs ? `?${qs}` : ""}`, { signal: opts?.signal });
}

/** POST /admin/waitlist/invite — пометить волну: проставить invited_at выбранным. */
export function inviteWaitlist(ids: number[]): Promise<{ ok: boolean; invited: number }> {
  return apiPost<{ ok: boolean; invited: number }>("/admin/waitlist/invite", { ids });
}

// ================================================================
//  Волна 8В — завершение админки. Зеркало backend-роутеров:
//    coupons.py · GET /admin/partners; POST /admin/partners/{id}/approve|reject
//    promo.py   · GET/POST /admin/promo; POST /admin/promo/{id}/status
//    parcels.py · GET /admin/parcels (+ statement дохода)
//    courier.py · GET /admin/courier-applications; POST …/{id}/approve|reject
//  Все требуют role == "admin" (иначе 403). До мержа release на прод — 404/405 (мягко).
// ================================================================

// ----------------------------- 12. Модерация бизнесов -----------------------------
export interface AdminPartner {
  id: number;
  owner_id: number;
  name: string;
  category: string;
  city: string;
  address: string;
  phone: string; // публичный контакт БИЗНЕСА (не пользователя)
  description: string;
  status: string; // pending | active | rejected | paused | archived
  reject_reason: string;
  subscription_plan: string;
  subscription_until: string | null;
  subscription_active: boolean;
  created_at: string | null;
  reviewed_at: string | null;
}

/** GET /admin/partners — все бизнесы (очередь модерации), pending сверху. */
export function fetchAdminPartners(
  opts?: { limit?: number; offset?: number; signal?: AbortSignal }
): Promise<AdminPartner[]> {
  const q = new URLSearchParams();
  if (opts?.limit) q.set("limit", String(opts.limit));
  if (opts?.offset) q.set("offset", String(opts.offset));
  const qs = q.toString();
  return apiGet<AdminPartner[]>(`/admin/partners${qs ? `?${qs}` : ""}`, { signal: opts?.signal });
}

/** POST /admin/partners/{id}/approve — одобрить бизнес (→ active). */
export function approvePartner(id: number): Promise<AdminPartner> {
  return apiPost<AdminPartner>(`/admin/partners/${id}/approve`);
}

/** POST /admin/partners/{id}/reject — отклонить бизнес (→ rejected) с причиной. */
export function rejectPartner(id: number, reason: string): Promise<AdminPartner> {
  return apiPost<AdminPartner>(`/admin/partners/${id}/reject`, { reason });
}

// ----------------------------- 13. Промокоды и кампании -----------------------------
export interface AdminPromo {
  id: number;
  code: string;
  title: string;
  description: string;
  owner_id: number | null; // блогер/партнёр (по owner_phone) или null (акция Юлдаша)
  campaign: string;
  kind: string; // welcome | boost
  perk_value: number; // boost → число бесплатных поднятий
  limit_total: number;
  limit_per_user: number;
  redeemed_count: number;
  applied: number; // всего применили код
  active: number; // из них РЕАЛЬНО активны («живая поездка») — по ним платят блогеру
  valid_from: string | null;
  valid_until: string | null;
  active_flag: boolean; // включена ли кампания
  created_at: string | null;
}

export interface AdminPromoIn {
  code: string;
  title?: string;
  description?: string;
  owner_phone?: string | null; // привязать код к блогеру по телефону
  campaign?: string;
  kind?: "welcome" | "boost";
  perk_value?: number;
  limit_total?: number;
  limit_per_user?: number;
  valid_from?: string | null;
  valid_until?: string | null;
}

/** GET /admin/promo — все промокоды со счётчиками applied/active, новые сверху. */
export function fetchAdminPromos(signal?: AbortSignal): Promise<AdminPromo[]> {
  return apiGet<AdminPromo[]>("/admin/promo", { signal });
}

/** POST /admin/promo — создать промокод/кампанию (code → upper, уникальность). */
export function createAdminPromo(body: AdminPromoIn): Promise<AdminPromo> {
  return apiPost<AdminPromo>("/admin/promo", body);
}

/** POST /admin/promo/{id}/status — вкл/выкл кампанию. */
export function setPromoStatus(id: number, active: boolean): Promise<AdminPromo> {
  return apiPost<AdminPromo>(`/admin/promo/${id}/status`, { active });
}

// ----------------------------- 14. Доставки посылок -----------------------------
/** Доход платформы по доставленным посылкам (сумма fee + число доставленных). */
export interface ParcelsStatement {
  delivered_count: number;
  /** Деньги дошли: курьеры оплатили комиссию. */
  collected_fee_kop: number;
  /**
   * Начислено, но ещё не оплачено. Одно «собрано» без этой цифры показывает доход
   * лучше, чем он есть: часть его существует только в виде обещаний.
   */
  owed_commission_kop?: number;
  /**
   * Сбор с попутных посылок, который выставить некому: там нет курьера-плательщика.
   * Это не долг и не потеря — это цена того, что доставка «по пути» бесплатна для людей.
   */
  unbilled_fee_kop?: number;
}

export interface AdminParcelsResponse {
  parcels: Parcel[]; // с приватным (телефон получателя + код вручения) — для поддержки/споров
  statement: ParcelsStatement;
}

/** GET /admin/parcels — все заявки (контроль/поддержка) + statement дохода платформы. */
export function fetchAdminParcels(
  opts?: { limit?: number; offset?: number; signal?: AbortSignal }
): Promise<AdminParcelsResponse> {
  const q = new URLSearchParams();
  if (opts?.limit) q.set("limit", String(opts.limit));
  if (opts?.offset) q.set("offset", String(opts.offset));
  const qs = q.toString();
  return apiGet<AdminParcelsResponse>(`/admin/parcels${qs ? `?${qs}` : ""}`, { signal: opts?.signal });
}

// ----------------------------- 15. Заявки курьеров -----------------------------
export interface AdminCourierApplication {
  id: number;
  transport: string; // car | cargo
  status: string; // pending | approved | rejected
  selfie_url: string | null; // защищённое фото (fetchSecureDoc)
  invited_by: number | null;
  reject_reason: string;
  created_at: string | null;
  reviewed_at: string | null;
  user_id: number;
  name: string;
  phone: string;
  invited_by_name: string | null; // кто пригласил (доверие «между своими»)
}

/** GET /admin/courier-applications?status= — очередь заявок курьеров. status=pending|approved|rejected|all. */
export function fetchCourierApplications(
  status: string,
  signal?: AbortSignal
): Promise<AdminCourierApplication[]> {
  return apiGet<AdminCourierApplication[]>(
    `/admin/courier-applications?status=${encodeURIComponent(status)}`,
    { signal }
  );
}

/** POST /admin/courier-applications/{id}/approve — одобрить заявку курьера. */
export function approveCourierApp(id: number): Promise<{ id: number; status: string }> {
  return apiPost(`/admin/courier-applications/${id}/approve`);
}

/** POST /admin/courier-applications/{id}/reject — отклонить заявку с причиной. */
export function rejectCourierApp(id: number, reason: string): Promise<{ id: number; status: string }> {
  return apiPost(`/admin/courier-applications/${id}/reject`, { reason });
}

// ----------------------------- 17. Помеченные тексты (модерация видима) -----------------------------
/** GET /admin/text-flags — что и у кого система пометила: фишинг, увод контакта, мат. */
export interface AdminTextFlag {
  id: number;
  user_id: number;
  user_name: string;
  user_phone: string; // админу нужен контакт, чтобы связаться
  kind: string; // warn (фишинг) | contact (увод) | abuse (мат)
  place: string; // машинный код места
  place_label: string; // то же по-человечески
  ref_id: number | null; // id записи — по нему открывается сам объект
  created_at: string;
  user_flags_total: number; // разовое ≠ система: сколько всего пометок у человека
}

export function fetchTextFlags(
  kind?: string,
  signal?: AbortSignal
): Promise<AdminTextFlag[]> {
  const q = kind ? `?kind=${encodeURIComponent(kind)}` : "";
  return apiGet<AdminTextFlag[]>(`/admin/text-flags${q}`, { signal });
}

// ----------------------------- 18. Одна очередь модерации (бизнесы + купоны) -----------------------------
/** Купон в очереди: текст целиком + чем помечен + сколько жалоб. */
export interface AdminCoupon {
  id: number;
  partner_id: number;
  partner_name: string;
  city: string;
  title: string;
  description: string;
  discount_text: string;
  route_hint: string[];
  status: string;
  review: string; // held (задержан автопроверкой) | pending | approved | blocked
  review_flag: string;
  review_note: string;
  reports_count: number;
  visible: boolean;
  created_at: string | null;
}

export interface ModerationQueue {
  partners: AdminPartner[];
  coupons: AdminCoupon[];
  total: number;
}

/** GET /admin/moderation — «что я ещё не смотрел»: held → с жалобами → просто новые. */
export function fetchModerationQueue(
  limit = 100,
  signal?: AbortSignal
): Promise<ModerationQueue> {
  return apiGet<ModerationQueue>(`/admin/moderation?limit=${limit}`, { signal, cache: "no-store" });
}

/** «Посмотрел, всё в порядке» — купон уходит из очереди и виден людям. */
export function approveCoupon(id: number): Promise<AdminCoupon> {
  return apiPost<AdminCoupon>(`/admin/coupons/${id}/approve`);
}

/** Заблокировать купон с причиной (её увидит владелец бизнеса). */
export function blockCoupon(id: number, reason: string): Promise<AdminCoupon> {
  return apiPost<AdminCoupon>(`/admin/coupons/${id}/block`, { reason });
}

// ----------------------------- 19. Лента SOS -----------------------------
/** Сигнал SOS. Телефон здесь есть намеренно: админ должен позвонить человеку. */
export interface AdminSosEvent {
  id: number;
  status: string; // open | handled
  category: string;
  note: string;
  created_at: string;
  handled_at: string | null;
  handled_note: string;
  user_id: number;
  user_name: string;
  user_phone: string;
  booking_id: number | null;
  order_id: number | null;
  route: string;
}

export function fetchSosEvents(
  status: "open" | "handled" | "all" = "open",
  signal?: AbortSignal
): Promise<AdminSosEvent[]> {
  return apiGet<AdminSosEvent[]>(`/admin/sos?status=${status}`, { signal, cache: "no-store" });
}

/** «Принял» — сигнал взят в работу: кто, когда, что сделал. */
export function handleSos(id: number, note = ""): Promise<{
  ok: boolean;
  status: string;
  already?: boolean;
  handled_at?: string;
  closed_with?: number[];
}> {
  return apiPost(`/admin/sos/${id}/handle`, { note });
}

// ----------------------------- 20. Разбор споров -----------------------------
/** Спор глазами админа: обе версии, телефоны сторон (чтобы позвонить), фото. */
export interface AdminIncident {
  id: number;
  booking_id: number | null;
  type: string;
  severe: boolean;
  status: string;
  reporter_role: string;
  reporter_id: number | null; // null у системного дела или после обезличивания
  reporter_name: string;
  reporter_phone: string;
  respondent_id: number | null;
  respondent_name: string;
  respondent_phone: string;
  description: string;
  respondent_statement: string;
  responded_at: string | null;
  resolution: string;
  fault: string;
  resolution_note: string;
  compensation_kop: number;
  appeal_text: string;
  appeal_status: string;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
  evidence_urls: string[];
  respondent_evidence_urls: string[];
  booking_route: string | null;
  disruption_revision?: number | null;
  control_call_review_revision?: number | null;
  child_restraint_revision?: number | null;
  disruption_at?: string | null;
  disruption_pickup_at?: string | null;
  detour_context?: DetourContext;
  detour_revision?: number;
  detour_owner_answer?: DetourOwnerCaseAnswer;
  detour_followup?: DetourFollowup;
  detour_followup_admin?: DetourFollowupAdmin;
}

export function fetchAdminIncidents(
  status = "under_review",
  signal?: AbortSignal,
  dutyQueue?: DetourDutyQueue,
): Promise<AdminIncident[]> {
  if (dutyQueue) return apiGet<AdminIncident[]>(`/admin/incidents?detour_queue=${dutyQueue}`, { signal });
  // "all" — без фильтра: сервер отдаёт всё, когда параметр пуст.
  const q = status && status !== "all" ? `?status=${encodeURIComponent(status)}` : "";
  return apiGet<AdminIncident[]>(`/admin/incidents${q}`, { signal });
}

/** Решение по спору. Причину пишем всегда: «наказали и не объяснили» — так нельзя. */
export function resolveIncident(
  id: number,
  body: {
    resolution: string; // dismissed | warning | strike | suspend | ban | mutual_resolved | late_disruption_confirmed
    fault?: string; // none | reporter | respondent | both | unclear
    note?: string;
    compensation_kop?: number;
    strike?: boolean;
    suspend_days?: number | null;
    exclude_rating?: boolean;
    shield?: boolean;
    expected_disruption_revision?: number;
    expected_control_call_review_revision?: number;
    expected_child_restraint_revision?: number;
    expected_detour_revision?: number;
  }
): Promise<AdminIncident> {
  return apiPost<AdminIncident>(`/admin/incidents/${id}/resolve`, body);
}

// ----------------------------- 21. «Щит рейтинга» -----------------------------
/** Одна месть-оценка не должна рушить рейтинг честного человека. */
export function excludeRating(
  id: number,
  excluded: boolean
): Promise<{ ok?: boolean; rating?: number; count?: number }> {
  return apiPost(`/admin/ratings/${id}/exclude`, { excluded });
}

// ----------------------------- 22. Долги по комиссии -----------------------------
/**
 * Долг водителя, сгруппированный по человеку: он заявил, что оплатил, — админ подтверждает.
 * `debt_id` — представитель батча: подтверждение/отказ применяется ко всей группе.
 */
export interface AdminDebt {
  debt_id: number;
  driver_id: number;
  driver_name: string;
  driver_phone: string; // админу нужен контакт, чтобы уточнить платёж
  amount_kop: number;
  amount: number; // ₽
  weeks: string[];
  declared_at: string | null;
}

export function fetchAdminDebts(signal?: AbortSignal): Promise<AdminDebt[]> {
  return apiGet<AdminDebt[]>("/admin/debts", { signal });
}

/**
 * Ответ на подтвердить / отклонить / списать. `already: true` — долг закрыли другим путём
 * (карта, кошелёк, разбор жалобы), пока админ смотрел на строку: ничего не изменилось.
 */
export interface DebtActionResult {
  ok: boolean;
  status: string;
  already?: boolean;
  paid_kop?: number;
  unpaid_kop?: number;
  forgiven_kop?: number;
}

/** Деньги пришли — долг закрыт. */
export function confirmDebt(debtId: number, amountKop: number, options: AdminQueueWriteOptions): Promise<DebtActionResult> {
  return apiPost(`/admin/debts/${debtId}/confirm`, { amount_kop: amountKop }, { ...options, oneShot: true });
}

/** Денег нет — возвращаем долг в «не оплачен». */
export function rejectDebt(debtId: number, amountKop: number, options: AdminQueueWriteOptions): Promise<DebtActionResult> {
  return apiPost(`/admin/debts/${debtId}/reject`, { amount_kop: amountKop }, { ...options, oneShot: true });
}

/**
 * Списать долг по-человечески: пассажир не заплатил, поездка сорвалась, спорная ситуация.
 * Раньше выбора не было — водитель оставался должен комиссию за поездку, где ему не заплатили.
 */
export function forgiveDebt(debtId: number, reason: string, options: AdminQueueWriteOptions): Promise<DebtActionResult> {
  return apiPost(`/admin/debts/${debtId}/forgive`, { reason }, { ...options, oneShot: true });
}

// ----------------------------- 23. Снять курьера с доставки -----------------------------
/** Курьер пропал или не может довезти → посылка возвращается в общий список. */
export function releaseParcelCourier(
  parcelId: number,
  reason: string
): Promise<{ ok?: boolean; status?: string }> {
  return apiPost(`/admin/parcels/${parcelId}/release-courier`, { reason });
}

/**
 * Принудительно отменить доставку. Причину получают обе стороны — молчаливая
 * отмена читается как «сервис забрал посылку», а это худшее, что можно сделать
 * с доверием. Комиссию за неоказанную услугу не берём.
 */
export function adminCancelParcel(
  parcelId: number,
  reason: string
): Promise<{ ok: boolean; status: string }> {
  return apiPost(`/admin/parcels/${parcelId}/cancel`, { reason });
}

/**
 * Закрыть доставку по итогам разбора, когда стороны договорились вне приложения.
 * При «вернулась» и «отменена» комиссия обнуляется: услуга не оказана.
 */
export function adminCloseParcel(
  parcelId: number,
  status: "delivered" | "returned" | "canceled",
  reason: string
): Promise<{ ok: boolean; status: string; reason: string }> {
  return apiPost(`/admin/parcels/${parcelId}/close`, { status, reason });
}

// ----------------------------- 24. Журнал предрейсовых подтверждений -----------------------------
/**
 * Кто заявил готовность к работе в этот день (580-ФЗ). При разборе ДТП или проверки видно,
 * что человек подтвердил. Координат пассажиров тут нет — только факт и заметка.
 */
export interface PretripJournalItem {
  driver_id: number;
  name: string;
  phone: string;
  confirmed_at: string;
  note: string;
}

export function fetchPretripJournal(
  day?: string,
  signal?: AbortSignal
): Promise<{ day: string; items: PretripJournalItem[] }> {
  const q = day ? `?day=${encodeURIComponent(day)}` : "";
  return apiGet<{ day: string; items: PretripJournalItem[] }>(`/admin/taxi/pretrip${q}`, {
    signal,
  });
}

// ================================================================
//  Жалобы на цену (instant.py: GET /admin/price-complaints).
//  Нужны, чтобы менять тариф по фактам, а не по ощущениям, и видеть,
//  на какой сумме люди отваливаются. В вебе этой очереди не было —
//  жалоба уходила в никуда (сверка с Android, 2026-08-30).
// ================================================================

export interface PriceComplaint {
  id: number;
  order_id: number | null;
  price: number;
  reason: string;
  /** На чью цену пожаловались: taxi | courier. Без этого две очереди слиплись бы в кучу. */
  kind: "taxi" | "courier" | string;
  comment: string;
  /** Строки счёта, как их видел человек. Координат тут нет. */
  breakdown: string | Record<string, unknown> | null;
  created_at: string;
  handled: boolean;
}

export function fetchPriceComplaints(
  limit = 50,
  signal?: AbortSignal
): Promise<{ items: PriceComplaint[] }> {
  return apiGet<{ items: PriceComplaint[] }>(`/admin/price-complaints?limit=${limit}`, { signal, cache: "no-store" });
}

// ================================================================
//  Реклама руками админа (ads.py: POST /admin/ads, /admin/ads/{id}).
//
//  Партнёр из райцентра приходит не через кабинет, а по телефону:
//  «поставьте моё объявление, вот текст». В вебе завести такое было
//  нельзя — только одобрять то, что партнёр оформил сам
//  (сверка с Android, 2026-08-30).
//
//  Правка чужого объявления оставляет след в журнале действий
//  админа: эта ручка переписывает ВСЁ содержимое оплаченной рекламы.
// ================================================================

/** Тело POST /admin/ads и /admin/ads/{id} (AdIn). Пустые поля сервер считает пустыми. */
export interface AdminAdInput {
  partner_name?: string;
  partner_contact?: string;
  title?: string;
  text?: string;
  button?: string;
  target?: string;
  image_url?: string;
  /** Маркировка ОРД: без неё реклама вне закона. */
  erid?: string;
  plan?: "founder" | "standard" | "premium";
  /** CSV мест показа и городов — как в кабинете партнёра. */
  placements?: string;
  cities?: string;
  priority?: number;
  starts_at?: string | null;
  ends_at?: string | null;
  /** > 0 → создастся заявка на оплату, реклама пойдёт в показ после подтверждения. */
  price?: number;
}

export function adminCreateAd(body: AdminAdInput): Promise<{ id: number; [k: string]: unknown }> {
  return apiPost("/admin/ads", body);
}

export function adminUpdateAd(
  id: number | string,
  body: AdminAdInput
): Promise<{ id: number; [k: string]: unknown }> {
  return apiPost(`/admin/ads/${id}`, body);
}

// ================================================================
//  Модерация фотоконтроля машин (carphoto.py: GET /admin/carphoto,
//  POST /admin/carphoto/{id}/decide).
//
//  Фотоконтроль по 580-ФЗ водители проходят с 30.08: раз в две недели
//  они показывают, на чём возят людей. Снимки уходили на сервер и
//  ложились в очередь, которую НЕ БЫЛО ГДЕ ОТКРЫТЬ — ни в приложении,
//  ни в вебе. То есть человек снимал машину, ждал ответа, а ответить
//  ему было некому (сверка «ручки без клиента», 2026-08-31).
// ================================================================

/** Один кадр в очереди: что снимали и что автопроверка о нём думает. */
export interface CarPhotoAdminSlot {
  code: string; // front | back | left | right | salon | trunk
  ru: string;
  ba: string;
  hint_ru: string;
  hint_ba: string;
  url: string | null;
  /** "ok" либо код причины: too_small | screenshot | stale | duplicate. */
  verdict: string;
}

/** Строка очереди фотоконтроля. Старые сверху — их ждут дольше. */
export interface CarPhotoCheckRow {
  id: number;
  user_id: number;
  /** taxi | courier — у курьера свои кадры. */
  mode: string;
  /** Какой это контроль по счёту у человека. Первый у такси строже: смотрят и «шашечки». */
  seq: number;
  status: string;
  /** Зима: чистоту кузова не спрашиваем — это было бы требование к погоде, а не к человеку. */
  winter: boolean;
  manual_reason: string;
  due_at: string;
  submitted_at: string | null;
  photos: CarPhotoAdminSlot[];
  /** Что смотреть глазами — считает сервер, клиент не решает сам. */
  check_clean_body: boolean;
  check_signs: boolean;
  /** periodic — плановый; по жалобе вопрос один: грязно или нет. */
  kind: string;
  report_id: number | null;
  /** Три пункта осмотра салона, все видны на фото. Приходят готовыми на двух языках. */
  clean_rules: { ru: string; ba: string }[];
}

type CarPhotoQueueRow = Omit<CarPhotoCheckRow, "photos"> & {
  photos: CarPhotoAdminSlot[] | Record<string, string | null> | null;
};

const CAR_PHOTO_LABELS = new Map([
  ["front", { ru: "Спереди", ba: "Алдан" }],
  ["back", { ru: "Сзади", ba: "Арттан" }],
  ["left", { ru: "Левый бок", ba: "Һул яҡ" }],
  ["right", { ru: "Правый бок", ba: "Уң яҡ" }],
  ["trunk", { ru: "Багажник", ba: "Багажник" }],
  ["salon", { ru: "Салон", ba: "Салон" }],
]);

function normalizeCarPhotoRow(row: CarPhotoQueueRow): CarPhotoCheckRow {
  if (Array.isArray(row.photos)) return { ...row, photos: row.photos };
  // Серверная очередь отдаёт ссылки по коду слота. Полные карточки оставляем совместимыми.
  const uploaded = new Map(Object.entries(row.photos ?? {}));
  const expected = row.mode === "taxi"
    ? (row.kind === "complaint" ? ["salon"] : [...CAR_PHOTO_LABELS.keys()])
    : row.mode === "courier"
      ? (row.kind === "complaint" ? ["trunk"] : ["front", "back", "trunk"])
      : [];
  const codes = new Set([...expected, ...uploaded.keys()]);
  return {
    ...row,
    photos: [...codes].map((code) => ({
      code,
      ...(CAR_PHOTO_LABELS.get(code) ?? { ru: "Фото", ba: "Фото" }),
      hint_ru: "",
      hint_ba: "",
      url: uploaded.get(code) || null,
      verdict: "",
    })),
  };
}

export async function fetchCarPhotoQueue(signal?: AbortSignal): Promise<CarPhotoCheckRow[]> {
  const rows = await apiGet<CarPhotoQueueRow[]>("/admin/carphoto", { signal, cache: "no-store" });
  return rows.map(normalizeCarPhotoRow);
}

/**
 * Решение по фотоконтролю.
 *
 * Отказ без объяснения сервер не примет — и правильно: «не принято» без слов это тупик,
 * человек не знает, что переснимать. Причина уходит водителю как есть.
 */
export function decideCarPhoto(
  id: number,
  ok: boolean,
  reason = ""
): Promise<{ ok: boolean; status: string }> {
  return apiPost(`/admin/carphoto/${id}/decide`, { ok, reason: reason.slice(0, 200) });
}
