// ================================================================
//  Безопасность (зеркало backend/app/routers/safety.py).
//  SOS + «перезвоните мне». Обе ручки — auth (current_user). SOS видит дежурный;
//  SMS доверенным уходят, только если на сервере включён SMS-провайдер (на проде — нет),
//  поэтому экран ничего про SMS не обещает и показывает подсказку сервера (hint_ru/hint_ba).
// ================================================================
import { apiDelete, apiGet, apiPost, getSessionGeneration } from "./client";
import { acknowledgeSosIntent, assertSosOwner, normalizeSosBody, prepareSosIntent } from "../utils/sosIntent";

export type SosCategory = "medical" | "breakdown" | "other";

/** Тело POST /sos (SosIn). booking_id/order_id — контекст поездки, опц. */
export interface SosInput {
  category: SosCategory;
  booking_id?: number | null;
  order_id?: number | null;
  note?: string;
  /**
   * Где человек. Без координат близкие получают «нужна срочная помощь» и не знают,
   * куда ехать. Необязательны: GPS мог не схватиться — тогда шлём хотя бы сам сигнал,
   * потому что сигнал без места всё равно лучше, чем ничего.
   */
  lat?: number | null;
  lng?: number | null;
}

/** Ответ POST /sos (SosEvent). */
export interface SosEvent {
  id: number;
  user_id: number;
  category: string;
  note: string;
  status: string; // open | handled
  created_at: string;
  /** Скольким близким SMS РЕАЛЬНО уйдёт (на проде канал выключен — 0). */
  contacts_notified?: number;
  /** Сколько доверенных заведено вообще. */
  contacts_total?: number;
  /** Рассылка близким заглушена потолком «N сигналов в час». */
  sms_suppressed?: boolean;
  /**
   * Честная подсказка сервера, когда близким ничего не уйдёт («Сигнал принят… SMS сейчас
   * не работает — позвони им сама»). Пусто, если сказать нечего. Экран показывает как есть.
   */
  hint_ru?: string;
  hint_ba?: string;
}

/**
 * SOS: событие пишется всегда, дежурный Юлдаша получает сигнал. SMS доверенным уходит только
 * если канал включён (на проде выключен) — что дошло, говорит ответ (`hint_*`). Требует входа.
 */
export async function sendSos(body: SosInput, opts: { _generation?: string; readBody?: () => SosInput } = {}): Promise<SosEvent> {
  const owner = opts._generation ?? getSessionGeneration();
  return sendSafetyIntent<SosEvent>("/sos", normalizeSosBody(body), owner, "sos",
    opts.readBody ? () => normalizeSosBody(opts.readBody!()) : undefined);
}

async function sendSafetyIntent<T>(path: string, body: Record<string, unknown>, owner: string, scope: string,
                                    readBody?: () => Record<string, unknown>): Promise<T> {
  assertSosOwner(owner);
  let outgoing = body;
  const changed = Symbol();
  const checkBody = readBody && (() => {
    const fresh = readBody();
    if (JSON.stringify(fresh) !== JSON.stringify(outgoing)) {
      outgoing = fresh;
      throw changed;
    }
  });
  for (;;) {
    const intent = await prepareSosIntent(outgoing, owner, scope);
    assertSosOwner(owner);
    try {
      checkBody?.(); // Пока считался хеш, координаты могли устареть.
      const event = await apiPost<T>(path, outgoing, {
        idempotencyKey: intent.key,
        _generation: owner,
        beforePost: checkBody,
      });
      acknowledgeSosIntent(intent, scope);
      return event;
    } catch (error) {
      // Пересчитываем ключ только до отправки или после явного 401. Обрыв сети не повторяем.
      if (error !== changed) throw error;
    }
  }
}

/** «Перезвоните мне» (POST /callback): админ получает телефон из профиля и перезванивает.
 *  Требует входа — сервер берёт телефон из аккаунта (гостевого пути на бэке нет). */
export function requestCallback(note: string): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>("/callback", { note: note.slice(0, 500) });
}

// ================================================================
//  Чёрный список и жалобы (safety.py: /blocks, /reports, /reportable-users).
// ================================================================

/** Заблокированный пользователь (GET /blocks → BlockOut). */
export interface BlockedUser {
  blocked_user_id: number;
  name: string;
}

/** Чёрный список текущего пользователя (кого он заблокировал, с именами). Требует входа. */
export function fetchBlocks(signal?: AbortSignal): Promise<BlockedUser[]> {
  return apiGet<BlockedUser[]>("/blocks", { signal });
}

type ScopedReportCommand = { generation: string; signal: AbortSignal; beforePost: () => void };

function reportCommandOptions(scope?: ScopedReportCommand) {
  return scope ? {
    _generation: scope.generation,
    signal: scope.signal,
    beforePost: scope.beforePost,
    oneShot: true,
  } : undefined;
}

/** Заблокировать пользователя (POST /blocks). Идемпотентно на сервере. */
export function blockUser(blockedUserId: number, scope?: ScopedReportCommand): Promise<unknown> {
  return apiPost("/blocks", { blocked_user_id: blockedUserId }, reportCommandOptions(scope));
}

/** Убрать пользователя из чёрного списка (DELETE /blocks/{id}). */
export function unblockUser(blockedUserId: number): Promise<{ ok: boolean }> {
  return apiDelete<{ ok: boolean }>(`/blocks/${blockedUserId}`);
}

/** Попутчик, на которого можно пожаловаться/заблокировать (GET /reportable-users). */
export interface ReportableUser {
  id: number;
  name: string;
}

/** С кем была поездка — на них можно пожаловаться или заблокировать. Требует входа. */
export function fetchReportableUsers(signal?: AbortSignal, generation?: string): Promise<ReportableUser[]> {
  return apiGet<ReportableUser[]>("/reportable-users", generation
    ? { signal, _generation: generation, cache: "no-store" }
    : { signal });
}

/** Категории жалоб (§9, закрытый перечень — зеркало ReportCategory на бэке). */
export type ReportCategory =
  | "rude"
  | "kicked_out"
  | "dangerous_driving"
  | "price_fraud"
  | "dirty_car"
  | "late"
  | "safety_threat"
  | "no_show"
  | "damage"
  | "unpaid"
  | "other";

/** Тело POST /reports (ReportIn). Либо target_user_id, либо привязка к поездке/заказу. */
export interface ReportInput {
  target_user_id?: number | null;
  category: ReportCategory;
  reason?: string;
  order_id?: number | null;
  booking_id?: number | null;
}

/** Ответ POST /reports (ReportCreatedOut) — без автора (анонимность). */
export interface ReportCreated {
  id: number;
  category: string;
  status: string;
  created_at: string;
}

/** Пожаловаться на попутчика (POST /reports). Анонимно: цель не видит автора. Требует входа. */
export function sendReport(body: ReportInput, scope?: ScopedReportCommand): Promise<ReportCreated> {
  return apiPost<ReportCreated>("/reports", {
    target_user_id: body.target_user_id ?? null,
    category: body.category,
    reason: (body.reason ?? "").slice(0, 1000),
    order_id: body.order_id ?? null,
    booking_id: body.booking_id ?? null,
  }, reportCommandOptions(scope));
}

// ================================================================
//  Зимняя проверка «доехал?» (safety.py: /bookings/{id}/winter-check).
//  Клиент сам считает ETA (сервер страхует по depart_at) и по её
//  истечении дергает winter-check → сервер шлёт пуш обеим сторонам,
//  а при молчании ≥30 мин и активном шаринге — эскалирует близким.
//  До деплоя release эндпоинты отдают 404 → мягкая деградация.
// ================================================================

/** Состояние проверки (ответ POST /bookings/{id}/winter-check). */
export type WinterCheckState =
  | "closed" // поездка done/cancelled — проверять нечего
  | "ok" // участник уже ответил «всё в порядке»
  | "too_early" // поездка ещё не началась (по depart_at)
  | "check_sent" // пуш «всё в порядке?» отправлен обеим сторонам
  | "waiting" // пуш был, ждём ответа
  | "no_share" // эскалировать некому (нет шаринга близким)
  | "escalated"; // близкие уведомлены

export interface WinterCheckResult {
  state: WinterCheckState | string;
  waited_min?: number;
  sos_event_id?: number;
  contacts_notified?: number;
}

/** Запустить/продвинуть проверку «доехал?» (идемпотентна, можно дергать повторно). */
export function winterCheck(bookingId: number): Promise<WinterCheckResult> {
  return apiPost<WinterCheckResult>(`/bookings/${bookingId}/winter-check`);
}

/** «Я доехал(а), всё в порядке» — гасит эскалацию доверенным. */
export function winterCheckOk(bookingId: number): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/bookings/${bookingId}/winter-check/ok`);
}

// ------------------------------- Мои ограничения (право объяснения) -------------------------------
/**
 * GET /me/restrictions — что именно ограничено, почему и до когда. Автора жалобы НЕ
 * раскрываем. Смысл: человек не должен догадываться, почему у него «вдруг не работает».
 * Пустой список = ограничений нет.
 */
export interface Restriction {
  kind: string; // taxi_pause | ...
  reason: string;
  category: string | null;
  category_ru?: string;
  category_ba?: string;
  until: string | null; // null = до решения человека
  title_ru: string;
  title_ba: string;
  note_ru: string;
  note_ba: string;
}

export function fetchMyRestrictions(signal?: AbortSignal): Promise<{
  items?: Restriction[];
  restrictions?: Restriction[];
  /**
   * Куда идти, если не согласен. Приходит с сервера готовым на двух языках и стоит
   * ПОД списком ограничений: человеку, которому что-то запретили, нужен не только
   * список запретов, но и дверь, в которую можно постучаться.
   */
  support_ru?: string;
  support_ba?: string;
}> {
  return apiGet("/me/restrictions", { signal });
}

/** GET /safety/policy — пороги «Справедливости» приходят с сервера, клиент их не хардкодит. */
export interface SafetyPolicy {
  strikes_to_limit: number;
  strikes_to_suspend: number;
  strike_decay_days: number;
  late_cancel_before_min?: number;
  no_show_wait_min?: number;
  control_call_wait_min?: number | null;
  boarding_undo_min?: number;
  problem_report_hours?: number;
}

export function fetchSafetyPolicy(signal?: AbortSignal): Promise<SafetyPolicy> {
  return apiGet<SafetyPolicy>("/safety/policy", { auth: false, signal });
}

/**
 * Зимняя проверка по ТАКСИ-заказу. Дорога та же: Сибай–Уфа зимой — четыре часа,
 * и пассажир такси в машине один с незнакомым водителем.
 */
export function winterCheckOrder(orderId: number): Promise<WinterCheckResult> {
  return apiPost<WinterCheckResult>(`/instant/orders/${orderId}/winter-check`);
}

/** «Доехал» по такси-заказу — отметить может только пассажир (правило сервера). */
export function winterCheckOrderOk(orderId: number): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/instant/orders/${orderId}/winter-check/ok`);
}

/** Зимняя проверка по ДОСТАВКЕ: курьер едет по той же трассе и вдобавок один. */
export function winterCheckParcel(parcelId: number): Promise<WinterCheckResult> {
  return apiPost<WinterCheckResult>(`/parcels/${parcelId}/winter-check`);
}

/** «Доехал» по доставке — отмечает только курьер. */
export function winterCheckParcelOk(parcelId: number): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/parcels/${parcelId}/winter-check/ok`);
}

// ================================================================
//  «Застрял на трассе» (safety.py: /bookings|/instant/orders|/parcels
//  → /stuck). Уровень мягче красной кнопки SOS: координаты уходят
//  доверенным контактам и в ленту админа, паники нет.
//
//  Координаты необязательны: GPS мог не схватиться — сигнал без места
//  всё равно лучше, чем ничего.
// ================================================================

/**
 * Сколько близких РЕАЛЬНО предупреждено и сколько их вообще заведено.
 *
 * Два числа, а не одно: «звать некого» (никого не добавил) и «есть кого, но SMS не ушло»
 * — для человека на трассе это разные новости и разные действия. Экран, который писал
 * «близкие получили твои координаты» всегда, врал тому, кто контактов не заводил.
 */
export interface RoadsideResult {
  contacts_notified?: number;
  contacts_total?: number;
  id?: number;
  note?: string;
  delivery_unconfirmed?: boolean;
  hint_ru?: string;
  hint_ba?: string;
}

interface StuckWhere {
  lat?: number | null;
  lng?: number | null;
  note?: string;
}

function stuckBody(w: StuckWhere) {
  const body: Record<string, unknown> = { note: (w.note ?? "").slice(0, 500) };
  if (w.lat != null && w.lng != null) {
    body.lat = w.lat;
    body.lng = w.lng;
  }
  return body;
}

/** Застрял в поездке-попутке. */
export function roadsideHelpBooking(bookingId: number, where: StuckWhere,
  opts: { _generation?: string; readWhere?: () => StuckWhere } = {}): Promise<RoadsideResult> {
  const normalize = (w: StuckWhere) => ({
    lat: w.lat != null && w.lng != null ? w.lat : null,
    lng: w.lat != null && w.lng != null ? w.lng : null,
    note: (w.note ?? "").slice(0, 500),
  });
  return sendSafetyIntent<RoadsideResult>(`/bookings/${bookingId}/stuck`, normalize(where),
    opts._generation ?? getSessionGeneration(), `roadside-booking-${bookingId}`,
    opts.readWhere ? () => normalize(opts.readWhere!()) : undefined);
}

type RoadsideOptions = { _generation?: string; readWhere?: () => StuckWhere };

/** Застрял в такси-заказе. Доступно обеим сторонам заказа. */
export function roadsideHelpOrder(orderId: number, where: StuckWhere,
  opts: Required<RoadsideOptions>): Promise<RoadsideResult> {
  return postRoadsideHelp(`/instant/orders/${orderId}/stuck`, where, opts);
}

/** Застрял с посылкой. Отправителю уходит уведомление: его вещь не движется. */
export function roadsideHelpParcel(parcelId: number, where: StuckWhere, opts: RoadsideOptions = {}): Promise<RoadsideResult> {
  return postRoadsideHelp(`/parcels/${parcelId}/stuck`, where, opts);
}

async function postRoadsideHelp(path: string, where: StuckWhere, opts: RoadsideOptions): Promise<RoadsideResult> {
  const generation = opts._generation ?? getSessionGeneration();
  const readWhere = opts.readWhere;
  if (!readWhere) {
    return apiPost<RoadsideResult>(path, stuckBody(where), { _generation: generation });
  }
  const { lat, lng, note } = where;
  const postWithoutPoint = () => apiPost<RoadsideResult>(path, stuckBody({ note }), {
    _generation: generation,
    beforePost: () => { readWhere(); },
  });
  if (lat == null || lng == null) return postWithoutPoint();

  const pointChanged = Symbol();
  try {
    return await apiPost<RoadsideResult>(path, stuckBody(where), {
      _generation: generation,
      beforePost: () => {
        const fresh = readWhere();
        if (fresh.lat !== lat || fresh.lng !== lng) throw pointChanged;
      },
    });
  } catch (error) {
    if (error !== pointChanged) throw error;
    return postWithoutPoint();
  }
}
