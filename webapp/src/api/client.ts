import { getLanguage } from "../i18n/languagePreference";
export { initializeSessionStorage, reconcileSession } from "../utils/sessionCredentials";
import { SESSION_LOGOUT_TOKEN } from "../utils/sessionRecord";
import type { TripPassOwner } from "../utils/tripPass";
import { tokenPayload } from "../utils/tokenPayload";
import {
  cachedSession, initializeSessionStorage, newSessionGeneration, persistSession, reconcileSession,
} from "../utils/sessionCredentials";
import { sessionMutation, assertSessionPermit, storageFenceEnabled, storageFenced, quarantineGeneration,
  storageOperation, reportStorageFailure, type SessionWritePermit } from "../utils/storageHealth";
// ================================================================
//  Базовый HTTP-клиент Юлдаша.
//  Точка правды для API base и токена.
//  База: import.meta.env.VITE_API_BASE, дефолт https://yulbash.ru
// ================================================================

export const API_BASE = (
  import.meta.env.VITE_API_BASE ?? "https://yulbash.ru"
).replace(/\/+$/, "");


// A committed intent survives a lost response/reload. IndexedDB serializes
// creation across tabs even when Web Locks is unavailable.
async function refreshIntentTransaction<T>(work: (store: IDBObjectStore, done: (value: T) => void) => void): Promise<T> {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const request = storageOperation(() => indexedDB.open("yuldash-refresh-intents", 1));
    let blocked = false;
    request.onupgradeneeded = () => request.result.createObjectStore("intents");
    request.onerror = () => { reportStorageFailure(false); reject(request.error); };
    request.onblocked = () => { blocked = true; reject(new Error("Refresh storage blocked")); };
    request.onsuccess = () => {
      if (blocked) request.result.close();
      else resolve(request.result);
    };
  });
  return new Promise<T>((resolve, reject) => {
    const tx = db.transaction("intents", "readwrite", { durability: "strict" });
    let result: T;
    tx.oncomplete = () => { db.close(); resolve(result); };
    tx.onabort = () => { db.close(); reject(tx.error ?? new Error("Refresh storage aborted")); };
    try { work(tx.objectStore("intents"), value => { result = value; }); }
    catch (error) { tx.abort(); reject(error); }
  });
}

export function getRefreshRotationId(generation: string, refresh: string): Promise<string> {
  return refreshIntentTransaction((store, done) => {
    const request = store.get([generation, refresh]);
    request.onsuccess = () => {
      if (generation !== getSessionGeneration() || refresh !== getRefreshToken()) {
        done(""); return;
      }
      if (typeof request.result === "string" && /^[a-f0-9]{64}$/.test(request.result)) {
        done(request.result); return;
      }
      try {
        const nonce = Array.from(crypto.getRandomValues(new Uint8Array(32)), byte => byte.toString(16).padStart(2, "0")).join("");
        store.put(nonce, [generation, refresh]);
        done(nonce);
      } catch { store.transaction.abort(); }
    };
  });
}

export function clearRefreshRotationId(generation: string, refresh: string): Promise<void> {
  return refreshIntentTransaction((store, done) => { store.delete([generation, refresh]); done(undefined); });
}

function discardRefreshIntentsFor(generation: string): void {
  try { void Promise.resolve(sessionMutation(() => refreshIntentTransaction<void>((store, done) => {
    const request = store.openCursor();
    request.onsuccess = () => {
      const cursor = request.result;
      if (!cursor) { done(undefined); return; }
      if (Array.isArray(cursor.key) && cursor.key[0] === generation) cursor.delete();
      cursor.continue();
    };
  }))).catch(() => { /* Expired intent does not authorize a refresh. */ }); } catch { /* Already quarantined. */ }
}

/** Вход/выход меняет поколение, тихое продление токенов — нет. */
export function getSessionGeneration(): string {
  return storageFenced() ? quarantineGeneration() : cachedSession()?.generation ?? "";
}

/**
 * Ссылка ведёт на НАШ сервер?
 *
 * Нужна везде, где к запросу подставляется токен входа. Адреса приватных файлов (селфи курьера,
 * документы водителя и таксиста, фото-доказательства спора) приходят с сервера, а туда их кладёт
 * сам проверяемый человек — это его заявка. Пропусти сервер хоть одно поле без проверки, и в
 * очереди модерации окажется ссылка на чужой сервер; браузер честно отправит туда заголовок
 * `Authorization: Bearer <токен админа>` (CORS этому не мешает — чужой сервер сам разрешает
 * себе такой запрос), и админка окажется в чужих руках. Так и было с селфи курьера
 * (аудит 2026-08-08): серверную проверку починили, но токен не должен уходить на чужой домен
 * даже при дыре на сервере.
 */
export function isOwnApiUrl(url: string): boolean {
  const raw = (url ?? "").trim();
  // Browser URL parsing normalizes backslashes and strips tabs/newlines.
  // A string beginning with "/" is therefore not necessarily a local path.
  if (!raw || /[\\\u0000-\u001f\u007f]/.test(url) || raw.startsWith("//")) return false;
  try {
    // Consumers pass the original URL to fetch/img; resolve against that same
    // document base, not API_BASE (the PWA can live on a different origin).
    const base = typeof document !== "undefined" ? document.baseURI : location.href;
    const target = new URL(raw, base);
    return !target.username && !target.password
      && target.origin === new URL(API_BASE, base).origin;
  } catch {
    return false;
  }
}

export function getToken(): string | null { return cachedSession()?.access ?? null; }
export function getRefreshToken(): string | null { return cachedSession()?.refresh ?? null; }

function permitted(permit: SessionWritePermit): void {
  if (storageFenceEnabled()) assertSessionPermit(permit);
}

/** Only an active lock capability may bypass the publication queue. */
export function setSession(
  access: string | null, refresh?: string | null, permit?: SessionWritePermit, expectedGeneration?: string, logoutToken?: string,
): Promise<string | null> {
  const commit = async (active: SessionWritePermit) => {
    permitted(active);
    const previous = expectedGeneration ?? (await initializeSessionStorage()).generation;
    const generation = newSessionGeneration();
    const ticket = logoutTicketForAccess(access, logoutToken);
    const result = await persistSession(previous, { generation, access, refresh: access ? refresh ?? null : null,
      ...(ticket && { logoutToken: ticket }),
    }, () => permitted(active));
    if (!result.applied) return null;
    if (!storageFenced()) discardRefreshIntentsFor(previous);
    return generation;
  };
  return Promise.resolve(permit ? commit(permit) : sessionMutation(commit));
}

export async function rotateSession(
  access: string, refresh: string, generation: string, previousRefresh = getRefreshToken(), logoutToken?: string,
): Promise<boolean> {
  return sessionMutation(async permit => {
    permitted(permit);
    await reconcileSession();
    const previous = cachedSession();
    if (!previous || previous.generation !== generation || !access || !refresh) return false;
    if (previous.refresh !== previousRefresh) return true;
    const ticket = logoutTicketForAccess(access, logoutToken ?? previous.logoutToken);
    const result = await persistSession(generation, { generation, access, refresh,
      ...(ticket && { logoutToken: ticket }),
    }, () => permitted(permit), previous);
    return result.current.generation === generation &&
      (result.applied || result.current.refresh !== previousRefresh);
  });
}

/** Ошибка API с кодом статуса — экраны решают, как показать. */
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public code = "",
    public affected?: number,
    public openOffersVersion?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** Кого оповестить об истечении сессии (401) — заполнит слой авторизации позже. */
let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(fn: (() => void) | null): void {
  onUnauthorized = fn;
}

// ---- Тихое обновление access-токена по refresh (access живёт минуты) ----
// Слой авторизации регистрирует функцию: она дергает /auth/refresh, кладёт новую
// подтверждённую пару и возвращает true при успехе. Здесь мы её только вызываем.
let refreshHandler: (() => Promise<boolean>) | null = null;
export function setRefreshHandler(fn: (() => Promise<boolean>) | null): void {
  refreshHandler = fn;
}
// Один общий полёт обновления: параллельные 401 не запускают N рефрешей.
let refreshInFlight: { generation: string; promise: Promise<boolean> } | null = null;
function runRefresh(generation: string, staleToken: string | null): Promise<boolean> {
  if (!refreshHandler) return Promise.resolve(false);
  if (!refreshInFlight || refreshInFlight.generation !== generation) {
    const flight = { generation, promise: Promise.resolve(false) };
    const refresh = async () => {
      await reconcileSession();
      if (generation !== getSessionGeneration()) return false;
      if (getToken() !== staleToken) return true;
      return refreshHandler ? refreshHandler() : false;
    };
    // Web Locks разделяет очередь между вкладками одного сайта.
    const pending = typeof navigator !== "undefined" && navigator.locks
      ? navigator.locks.request(`yuldash-auth-refresh:${generation}`, refresh)
      : refresh();
    flight.promise = Promise.resolve(pending).catch(error => {
      // Недоступность refresh не означает, что вход отозван.
      // Ошибка этого запроса не является отказом исходному действию очереди.
      throw new ApiError(0, error instanceof ApiError ? error.message : genericByStatus(0, isBashkir()));
    }).finally(() => {
      if (refreshInFlight === flight) refreshInFlight = null;
    });
    refreshInFlight = flight;
  }
  return refreshInFlight.promise;
}

/**
 * Живой канал (точка водителя) получил отказ в ключе — 1008 «Invalid token» / «Token revoked».
 * Обновляем ключ тем же общим полётом, что запросы после 401: одна очередь на все вкладки, своё
 * поколение сессии. true — ключ уже другой (обновили здесь или раньше), false — обновление отказано.
 * Выход из аккаунта здесь не делаем: это решает ближайший запрос к серверу, как и раньше.
 */
export function refreshRejectedToken(rejected: string): Promise<boolean> {
  return runRefresh(getSessionGeneration(), rejected);
}

function tokenSubject(token: string | null): string | undefined {
  const subject = tokenPayload(token)?.sub;
  return typeof subject === "string" ? subject : undefined;
}

export function authSessionId(token = getToken()): string | undefined {
  const sid = tokenPayload(token)?.sid;
  return typeof sid === "string" && /^[0-9a-f]{64}$/.test(sid) ? sid : undefined;
}

function logoutTicketForAccess(access: string | null, ticket?: string): string | undefined {
  return ticket && SESSION_LOGOUT_TOKEN.test(ticket) && ticket.slice(0, 64) === authSessionId(access) ? ticket : undefined;
}

function tokenMatchesUser(token: string | null, userId: number): boolean {
  return tokenSubject(token) === String(userId);
}

export function getAccountSession(): TripPassOwner | null {
  try {
    const generation = getSessionGeneration();
    const subject = tokenSubject(getToken());
    const userId = Number(subject);
    if (generation && Number.isSafeInteger(userId) && userId > 0 && String(userId) === subject) {
      return { generation, userId };
    }
  } catch { /* Offline access requires readable credentials. */ }
  return null;
}

export function isAccountSession(owner: { generation: string; userId: number }): boolean {
  return owner.generation === getSessionGeneration() && tokenMatchesUser(getToken(), owner.userId);
}

/** Язык интерфейса для текстов ошибок. */
function isBashkir(): boolean {
  return getLanguage() === "ba";
}

/** Общая фраза, когда сервер не прислал понятного текста. */
function genericByStatus(status: number, ba: boolean): string {
  if (status === 0)
    return ba
      ? "Бәйләнеш юҡ. Интернетты тикшереп ҡабатла."
      : "Нет связи. Проверь интернет и попробуй ещё раз.";
  if (status === 403)
    return ba ? "Был эшкә рөхсәт юҡ." : "Нет доступа к этому действию.";
  if (status === 404)
    return ba ? "Табылманы." : "Не найдено.";
  if (status === 409)
    return ba ? "Хәл үҙгәргән — экранды яңырт." : "Состояние изменилось — обнови экран.";
  if (status === 422)
    return ba ? "Мәғлүмәт дөрөҫ түгел. Тикшереп ҡара." : "Данные заполнены неверно. Проверь поля.";
  if (status === 429)
    return ba ? "Артыҡ йыш. Бер аҙ көт." : "Слишком часто. Подожди немного.";
  if (status >= 500)
    return ba ? "Серверҙа хата. Аҙыраҡтан ҡабатла." : "Ошибка на сервере. Попробуй чуть позже.";
  return ba ? "Булманы. Ҡабатлап ҡара." : "Не получилось. Попробуй ещё раз.";
}

/**
 * Имена полей, как их называет человек. Сервер присылает служебные («from_city»),
 * и «проверь поля» на форме из десяти строк никому не помогает.
 * Чего нет в списке — не называем: лучше общая фраза, чем английское слово.
 */
const FIELD_RU: Record<string, [string, string]> = {
  phone: ["телефон", "телефон"],
  name: ["имя", "исем"],
  from_city: ["город отправления", "сығыу ҡалаһы"],
  to_city: ["город назначения", "барыр ҡала"],
  depart_at: ["время выезда", "сығыу ваҡыты"],
  desired_at: ["время", "ваҡыт"],
  scheduled_at: ["время подачи", "килеү ваҡыты"],
  seats: ["число мест", "урын һаны"],
  seats_total: ["число мест", "урын һаны"],
  price: ["цена", "хаҡ"],
  code: ["код", "код"],
  text: ["текст", "текст"],
  reason: ["причина", "сәбәп"],
  comment: ["комментарий", "иҫкәрмә"],
  receiver_name: ["имя получателя", "алыусы исеме"],
  receiver_phone: ["телефон получателя", "алыусы телефоны"],
  weight_kg: ["вес", "ауырлыҡ"],
  inn: ["ИНН", "ИНН"],
  permit_number: ["номер разрешения", "рөхсәт номеры"],
  birth_date: ["дата рождения", "тыуған көн"],
  amount: ["сумма", "сумма"],
  amount_kop: ["сумма", "сумма"],
  stars: ["оценка", "баһа"],
  city: ["город", "ҡала"],
  title: ["название", "атама"],
};

/** Ошибка валидации FastAPI → «Проверь: телефон, цена». */
function validationMessage(detail: unknown[], ba: boolean): string | null {
  const names: string[] = [];
  for (const item of detail) {
    const loc = (item as { loc?: unknown[] })?.loc;
    if (!Array.isArray(loc)) continue;
    // loc = ["body", "phone"] — берём последний осмысленный кусок.
    const key = loc[loc.length - 1];
    if (typeof key !== "string" || !Object.prototype.hasOwnProperty.call(FIELD_RU, key)) continue;
    const name = FIELD_RU[key][ba ? 1 : 0];
    if (!names.includes(name)) names.push(name);
  }
  if (names.length === 0) return null;
  return ba
    ? `Тикшер: ${names.join(", ")}.`
    : `Проверь: ${names.join(", ")}.`;
}

/**
 * Тело ошибки → фраза для человека.
 *
 * Сервер отвечает тремя разными формами, и раньше все три превращались в
 * `String(detail)`:
 *   • {ru, ba} — двуязычная ошибка (280 мест в бэкенде) давала «[object Object]»;
 *   • массив — ошибка валидации FastAPI, тоже «[object Object]»;
 *   • строка — единственная форма, которая работала.
 *
 * То есть почти все объяснения сервера до человека не доходили. Теперь берём
 * нужный язык, а для форм без готового текста — общую фразу по коду.
 */
function errorMessage(status: number, detail: unknown): string {
  const ba = isBashkir();
  if (Array.isArray(detail)) {
    return validationMessage(detail, ba) ?? genericByStatus(status, ba);
  }
  if (detail && typeof detail === "object") {
    const d = detail as { ru?: unknown; ba?: unknown };
    const ru = typeof d.ru === "string" ? d.ru.trim() : "";
    const bashkir = typeof d.ba === "string" ? d.ba.trim() : "";
    if (ba && bashkir) return bashkir;
    if (ru) return ru;
    if (bashkir) return bashkir;
  }
  // Строка от сервера всегда по-русски: башкиру отдаём общую фразу, а не чужой язык.
  if (typeof detail === "string" && detail.trim()) {
    return ba ? genericByStatus(status, true) : detail;
  }
  return genericByStatus(status, ba);
}

async function request<T>(
  path: string,
  init: RequestInit & {
    auth?: boolean; _retried?: boolean; _generation?: string; _userId?: number; _deletionConfirmation?: boolean;
    _beforePost?: () => void;
    _allowAttempt?: () => Promise<boolean>;
    _withoutAuthReplay?: boolean;
    onResponse?: (response: Response) => void;
  } = {}
): Promise<T> {
  const { auth = true, headers, _retried = false, _generation = getSessionGeneration(), _userId,
    _deletionConfirmation, _allowAttempt, _withoutAuthReplay, _beforePost, onResponse, ...rest } = init;
  const checkSession = () => {
    if (auth && (_generation !== getSessionGeneration() || (_userId !== undefined && !tokenMatchesUser(getToken(), _userId)))) {
      throw new ApiError(409, genericByStatus(409, isBashkir()));
    }
  };
  const networkFailure = async (): Promise<never> => {
    if (auth) await reconcileSession();
    checkSession();
    throw new ApiError(0, genericByStatus(0, isBashkir()));
  };
  if (auth) await reconcileSession();
  if (_allowAttempt && !await _allowAttempt()) {
    throw new ApiError(409, genericByStatus(409, isBashkir()), "command_scope_changed");
  }
  checkSession();
  const sent = cachedSession();
  const sentToken = sent?.access ?? null;
  if (_userId !== undefined && !tokenMatchesUser(sentToken, _userId)) {
    throw new ApiError(409, genericByStatus(409, isBashkir()));
  }
  // При обоих повторах после 401 проверяем разрешение перед fetch, вне обработки ошибок сети.
  _beforePost?.();
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...rest,
      headers: {
        Accept: "application/json",
        ...(auth && sentToken ? { Authorization: `Bearer ${sentToken}` } : {}),
        ...(headers as Record<string, string> | undefined),
      },
    });
  } catch {
    return networkFailure();
  }

  if (auth && (!res.ok || res.status === 204)) await reconcileSession();
  if (!_deletionConfirmation || !res.ok) checkSession();

  if (res.status === 401) {
    if (_withoutAuthReplay) throw new ApiError(401, genericByStatus(401, isBashkir()));
    // Access протух → один раз пробуем обновить по refresh и повторить запрос.
    if (auth && !_retried && getRefreshToken()) {
      const refreshed = getToken() !== sentToken || await runRefresh(_generation, sentToken);
      checkSession();
      if (refreshed) return request<T>(path, { ...init, _retried: true, _generation });
    }
    if (auth && sent) {
      const current = await sessionMutation(async permit => {
        checkSession();
        const cleared = await persistSession(
          _generation, { generation: newSessionGeneration(), access: null, refresh: null },
          () => permitted(permit), sent,
        );
        if (cleared.applied) {
          discardRefreshIntentsFor(_generation);
          onUnauthorized?.();
        }
        return cleared.current;
      });
      if (!_retried && current.generation === _generation && current.access && current.access !== sentToken) {
        return request<T>(path, { ...init, _retried: true, _generation });
      }
    }
    throw new ApiError(
      401,
      isBashkir() ? "Яңынан инергә кәрәк." : "Нужно войти заново."
    );
  }

  if (!res.ok) {
    // statusText — это «Bad Gateway» и «Internal Server Error»: английский текст
    // от nginx, который экраны показали бы человеку как объяснение. Берём общую
    // фразу по коду и меняем её только если сервер прислал понятное тело.
    let detail = genericByStatus(res.status, isBashkir());
    let code = "";
    let affected: number | undefined;
    let openOffersVersion: string | undefined;
    try {
      const body = await res.json();
      detail = errorMessage(res.status, body?.detail);
      if (typeof body?.detail?.code === "string") code = body.detail.code;
      const count = code === "ride_stops_offers_open" ? body?.detail?.offers_count : body?.detail?.affected;
      if (res.status === 409 && (code === "switch_needs_confirm" || code === "ride_stops_offers_open") &&
          typeof count === "number" && Number.isSafeInteger(count) && count > 0) affected = count;
      const version = body?.detail?.open_offers_version;
      if (res.status === 409 && code === "ride_stops_offers_open" &&
          typeof version === "string" && /^[0-9a-f]{64}$/.test(version)) openOffersVersion = version;
    } catch {
      /* тело не JSON (упал прокси, отдал HTML) — остаётся человеческая фраза */
    }
    checkSession();
    throw new ApiError(res.status, detail, code, affected, openOffersVersion);
  }

  if (res.status === 204) return undefined as T;
  const body = await res.json().catch((error: unknown) => {
    // Обрыв после заголовков не подтверждает результат команды. Очередь повторяет её с тем же ключом.
    if (!new Headers(headers).has("Idempotency-Key")) throw error;
    return networkFailure();
  });
  if (auth) {
    try {
      await reconcileSession();
    } catch (error) {
      // Сбой локального чтения уже ограничил сессию. Подтверждение нужно для очистки исходного владельца.
      if (!_deletionConfirmation || body?.ok !== true) throw error;
    }
  }
  if (!_deletionConfirmation) checkSession();
  onResponse?.(res);
  return body as T;
}

export function apiGet<T>(
  path: string,
  opts?: { auth?: boolean; signal?: AbortSignal; cache?: RequestCache; onResponse?: (response: Response) => void; _generation?: string }
): Promise<T> {
  return request<T>(path, { method: "GET", ...opts });
}

export function apiPost<T>(
  path: string,
  body?: unknown,
  opts?: { auth?: boolean; signal?: AbortSignal; idempotencyKey?: string; _generation?: string; beforePost?: () => void; oneShot?: boolean }
): Promise<T> {
  return request<T>(path, {
    method: "POST",
    auth: opts?.auth,
    signal: opts?.signal,
    _generation: opts?._generation,
    _beforePost: opts?.beforePost,
    ...(opts?.oneShot ? { _withoutAuthReplay: true, redirect: "error" as const } : {}),
    headers: {
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(opts?.idempotencyKey ? { "Idempotency-Key": opts.idempotencyKey } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
}

/** A saved command may only use the credentials of its original account. */
export function apiCommand<T>(
  path: string,
  owner: { generation: string; userId: number },
  opts: { signal?: AbortSignal; method: "GET" | "POST" | "PUT" | "DELETE"; body?: string; key?: string;
    allowAttempt?: () => Promise<boolean>; beforePost?: () => void; oneShot?: boolean; bankTestScope?: string },
): Promise<T> {
  return request<T>(path, {
    method: opts.method, signal: opts.signal, body: opts.body, redirect: "error", cache: "no-store",
    _generation: owner.generation, _userId: owner.userId, _allowAttempt: opts.allowAttempt,
    _beforePost: opts.beforePost, _withoutAuthReplay: opts.oneShot,
    headers: {
      ...(opts.body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(opts.key ? { "Idempotency-Key": opts.key } : {}),
      ...(opts.bankTestScope ? { "X-Yuldash-Bank-Scope": opts.bankTestScope } : {}),
    },
  });
}

export function apiAccountDeletion(owner: { generation: string; userId: number }): Promise<{ ok: boolean }> {
  // The confirmation only triggers cleanup of the original owner even if another account has signed in.
  return request("/me/delete", {
    method: "POST", redirect: "error", cache: "no-store",
    _generation: owner.generation, _userId: owner.userId, _deletionConfirmation: true,
  });
}

export function apiDelete<T>(
  path: string,
  opts?: { auth?: boolean; signal?: AbortSignal }
): Promise<T> {
  return request<T>(path, { method: "DELETE", auth: opts?.auth, signal: opts?.signal });
}

/** Загрузка файла (multipart). Content-Type НЕ ставим — браузер сам добавит boundary. */
export function apiUpload<T>(
  path: string,
  form: FormData,
  opts?: { signal?: AbortSignal; _generation?: string; idempotencyKey?: string }
): Promise<T> {
  return request<T>(path, {
    method: "POST", body: form, signal: opts?.signal, _generation: opts?._generation,
    headers: opts?.idempotencyKey ? { "Idempotency-Key": opts.idempotencyKey } : undefined,
  });
}
