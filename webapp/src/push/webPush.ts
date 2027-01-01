import { beginSubscriptionRemoval, finishSubscriptionRemoval, readSubscriptionRemoval } from "./subscriptionTransaction";
// ================================================================
//  Web Push — КЛИЕНТСКАЯ часть (iOS 16.4+, Android, десктоп).
//  Честная реализация с мягкой деградацией:
//   • поддержка Web Push есть ТОЛЬКО когда есть Notification +
//     Service Worker + PushManager;
//   • на iOS пуши работают ТОЛЬКО после установки на экран «Домой»
//     (standalone) — в обычном табе Safari PushManager недоступен;
//   • без VITE_VAPID_PUBLIC_KEY подписаться нельзя — говорим честно
//     «включится после настройки на сервере».
//  Отправка подписки — в api/push.ts. localStorage хранит подсказку для
//  индикатора, отписка сверяет браузерную подписку и привязку аккаунта.
// ================================================================
import { sendWebPushSubscription, PushBackendMissing, unsubscribeWebPush } from "../api/push";
import {
  ApiError, authSessionId, getAccountSession, getSessionGeneration, getToken, reconcileSession, refreshRejectedToken,
} from "../api/client";
import {
  isOldWebPushEndpoint, notifyPushScopeChanged, readLocalWebPushMarker, readWebPushBinding,
  replaceLocalWebPushMarker, writeWebPushBinding,
} from "../utils/sessionRecord";
import { sessionMutation } from "../utils/storageHealth";

const ENABLED_KEY = "yuldash.push.web.enabled";
let unsavedStatus: { generation: string; marker: string | null } | undefined;
let pendingFallback: { generation: string; marker: string } | undefined;

/** Публичный VAPID-ключ из окружения (base64url). Пусто → подписка невозможна. */
export function vapidKey(): string {
  return (import.meta.env.VITE_VAPID_PUBLIC_KEY ?? "").trim();
}

/** Есть ли в браузере всё нужное для Web Push. */
export function pushSupported(): boolean {
  return (
    "Notification" in window &&
    "serviceWorker" in navigator &&
    "PushManager" in window
  );
}

/** Установлено ли приложение на экран «Домой» (нужно для пушей на iOS). */
export function isStandalone(): boolean {
  return (
    window.matchMedia("(display-mode: standalone)").matches ||
    // iOS Safari
    (window.navigator as unknown as { standalone?: boolean }).standalone === true
  );
}

/** iOS / iPadOS (в т.ч. iPad, маскирующийся под Mac). */
export function isIos(): boolean {
  const ua = window.navigator.userAgent;
  const iOS = /iPad|iPhone|iPod/.test(ua);
  const iPadOS = navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1;
  return iOS || iPadOS;
}

/** Текущее разрешение на уведомления (default / granted / denied). */
export function permission(): NotificationPermission {
  return pushSupported() ? Notification.permission : "denied";
}

function readStoredPushMarker(): string | null | undefined {
  try { return localStorage.getItem(ENABLED_KEY); }
  catch { return undefined; }
}

function readPushMarker(generation: string): string | null | undefined {
  if (unsavedStatus?.generation === generation) return unsavedStatus.marker;
  const marker = readStoredPushMarker();
  if (marker === undefined) return pendingFallback?.generation === generation ? pendingFallback.marker : undefined;
  if (pendingFallback?.generation === generation && pendingFallback.marker !== marker) pendingFallback = undefined;
  return marker;
}

function isConfirmedMarker(marker: string | null | undefined, generation: string): boolean {
  return marker === `enabled:${generation}` ||
    (marker === generation && marker !== "0" && marker !== "1");
}

/** Отмечено ли, что пуши включены на этом устройстве (для индикатора). */
export function isWebPushEnabled(): boolean | null {
  const generation = getSessionGeneration();
  const marker = readPushMarker(generation);
  // У старого флага «1» нет привязки к входу.
  if (marker === undefined || marker === "1") return null;
  return isConfirmedMarker(marker, generation) || !!marker?.startsWith(`pending:${generation}:`);
}

/** Recover browser push ownership after a document restart. */
export async function restoreWebPushEnabled(): Promise<boolean | null> {
  const generation = getSessionGeneration();
  const current = () => generation === getSessionGeneration();
  try {
    if (!pushSupported()) return isWebPushEnabled();
    await reconcileSession();
    if (!current()) return null;
    const durable = await readLocalWebPushMarker(generation);
    if (!current()) return null;
    const marker = durable ?? readPushMarker(generation);
    const confirmed = isConfirmedMarker(marker, generation);
    if (!durable && !confirmed && !marker?.startsWith(`pending:${generation}:`)) return isWebPushEnabled();
    const registration = await navigator.serviceWorker.getRegistration();
    const subscription = await registration?.pushManager.getSubscription();
    if (!current()) return null;
    if (!subscription) return false;
    const fingerprint = await endpointFingerprint(subscription.endpoint);
    const removal = await readSubscriptionRemoval(fingerprint);
    if (!current()) return null;
    if (removal?.pending) return false;
    const sessionId = authSessionId();
    const binding = sessionId ? await readWebPushBinding() : undefined;
    if (!current() || authSessionId() !== sessionId) return null;
    if (binding?.endpoint === subscription.endpoint) {
      return binding.generation === generation && binding.sessionId === sessionId ? isWebPushEnabled() : false;
    }
    if (confirmed && !durable) return sessionId ? false : isWebPushEnabled();
    const proof = `pending:${generation}:${fingerprint}`;
    const matches = marker === proof || marker === markerState(proof, "legacy");
    await reconcileSession();
    if (!current()) return null;
    const latest = await readLocalWebPushMarker(generation);
    const verified = sessionId ? durable === proof && latest === proof :
      matches && marker === (latest ?? readPushMarker(generation));
    return current() && authSessionId() === sessionId && verified ? true : null;
  } catch {
    return null;
  }
}

function setWebPushEnabled(enabled: boolean, pendingMarker?: string): void {
  const generation = getSessionGeneration();
  const marker = enabled ? pendingMarker ?? `enabled:${generation}` : null;
  pendingFallback = pendingMarker ? { generation, marker: pendingMarker } : undefined;
  try {
    if (marker !== null) localStorage.setItem(ENABLED_KEY, marker);
    else {
      try { localStorage.removeItem(ENABLED_KEY); }
      catch { localStorage.setItem(ENABLED_KEY, "0"); }
    }
    unsavedStatus = undefined;
  } catch {
    unsavedStatus = { generation, marker };
  }
}

async function endpointFingerprint(endpoint: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(endpoint));
  return btoa(String.fromCharCode(...new Uint8Array(digest)));
}

async function localOnlyMarker(generation: string, endpoint: string): Promise<string> {
  return `pending:${generation}:${await endpointFingerprint(endpoint)}`;
}

async function removeBrowserSubscription(sub: PushSubscription, current: () => boolean): Promise<boolean> {
  const key = await endpointFingerprint(sub.endpoint);
  if (!current()) return false;
  // Commit before invoking the browser. An interrupted page cannot cancel a removal it sent.
  const revision = await beginSubscriptionRemoval(key);
  // Another tab may already be removing this endpoint with the same revision.
  if (!current()) return false;
  const removed = await sub.unsubscribe();
  if (removed) await finishSubscriptionRemoval(key, revision);
  return removed;
}

function markerState(marker: string, state: "legacy" | "checking" | "checking-legacy"): string {
  return state + marker.slice("pending".length);
}

async function currentWebPushBinding(generation: string, endpoint: string | undefined) {
  const binding = await readWebPushBinding();
  if (binding && !isOldWebPushEndpoint(binding, generation, endpoint)) return binding;
}

/** Итог попытки включить пуши — экран решает, что показать. */
export type EnableResult =
  | "ok" // подписались и отправили на сервер
  | "ok-pending-server" // подписались, но бэкенд-эндпоинта ещё нет (мягкий 404)
  | "unsupported" // браузер не умеет Web Push
  | "need-standalone" // iOS без установки на «Домой»
  | "no-key" // нет VITE_VAPID_PUBLIC_KEY
  | "denied" // пользователь запретил уведомления
  | "error"; // прочая ошибка (сеть/SW)

/** base64url публичного VAPID-ключа → Uint8Array для applicationServerKey. */
function urlBase64ToUint8Array(base64: string): Uint8Array<ArrayBuffer> {
  const padding = "=".repeat((4 - (base64.length % 4)) % 4);
  const normalized = (base64 + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(normalized);
  // Явно на ArrayBuffer (не ArrayBufferLike) — так тип подходит под BufferSource
  // applicationServerKey в strict TS.
  const buffer = new ArrayBuffer(raw.length);
  const out = new Uint8Array(buffer);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

function supportsScopedPush(worker: ServiceWorker | null): Promise<boolean> {
  if (!worker) return Promise.resolve(false);
  const { port1, port2 } = new MessageChannel();
  return new Promise(resolve => {
    const finish = (supported: boolean) => {
      clearTimeout(timeout);
      port1.close();
      resolve(supported);
    };
    const timeout = setTimeout(() => finish(false), 1000);
    port1.onmessage = event => finish(event.data === true);
    try { worker.postMessage({ type: "supports-session-push" }, [port2]); }
    catch { port2.close(); finish(false); }
  });
}

// Ordering is separate from the session lock, which an HTTP refresh may need.
async function withPushLock<T>(work: () => Promise<T>): Promise<T> {
  return navigator.locks ? await navigator.locks.request("yuldash-web-push", work) : work();
}

async function readyForPush(): Promise<ServiceWorkerRegistration | undefined> {
  let timeout: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      navigator.serviceWorker.ready,
      new Promise<undefined>(resolve => { timeout = setTimeout(resolve, 5000); }),
    ]);
  } finally {
    clearTimeout(timeout);
  }
}

async function enableCurrentPush(
  generation: string, key: string, reg: ServiceWorkerRegistration,
): Promise<EnableResult> {
  const currentSession = () => generation === getSessionGeneration();
  await reconcileSession();
  if (!currentSession()) return "error";
  let sessionId = authSessionId();
  const access = getToken();
  if (!sessionId && access && getAccountSession()) {
    await refreshRejectedToken(access);
    if (!currentSession()) return "error";
    sessionId = authSessionId();
  }
  if (sessionId && !await supportsScopedPush(reg.active)) return "error";
  if (!currentSession()) return "error";
  // Переиспользуем существующую подписку, если она уже есть.
  let sub = await reg.pushManager.getSubscription();
  if (!currentSession()) return "error";
  if (sub) {
    const oldEndpoint = sub.endpoint;
    const oldKey = await endpointFingerprint(oldEndpoint);
    const removal = await readSubscriptionRemoval(oldKey);
    if (!currentSession()) return "error";
    if (removal?.pending) {
      // Resume an interrupted removal for this exact endpoint before trying a new subscription.
      await sub.unsubscribe();
      sub = await reg.pushManager.getSubscription();
      if (!currentSession() || sub?.endpoint === oldEndpoint) return "error";
      await finishSubscriptionRemoval(oldKey, removal.revision);
      if (!currentSession()) return "error";
    }
  }
  const created = !sub;
  if (!sub) {
    sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(key),
    });
    if (!currentSession()) return "error";
  }

  const fingerprint = await endpointFingerprint(sub.endpoint);
  const removal = await readSubscriptionRemoval(fingerprint);
  if (removal?.pending || !currentSession()) return "error";
  if (removal && (await reg.pushManager.getSubscription())?.endpoint !== sub.endpoint) return "error";
  const subscriptionIsCurrent = async () =>
    (await readSubscriptionRemoval(fingerprint))?.revision === removal?.revision && currentSession();

  let local = await readLocalWebPushMarker(generation);
  const pending = `pending:${generation}:${fingerprint}`;
  if (!currentSession()) return "error";
  const legacy = markerState(pending, "legacy");
  const scopedCheck = markerState(pending, "checking");
  const legacyCheck = markerState(pending, "checking-legacy");
  const checking = sessionId ? scopedCheck : legacyCheck;
  const wasChecking = local === scopedCheck || local === legacyCheck;
  const wasPending = local === pending || wasChecking || (!local && readPushMarker(generation) === pending);
  const cachedConfirmation = () => isConfirmedMarker(readStoredPushMarker(), generation);
  if (wasPending && !wasChecking) {
    // A lost response or failed binding write must not leave proof that no server subscription exists.
    const next = !sessionId && cachedConfirmation() ? legacy : checking;
    if (!await replaceLocalWebPushMarker(generation, sub.endpoint, local, next)) return "error";
    local = next;
  }

  try {
    if (sessionId) {
      const previous = await readWebPushBinding();
      if (!await subscriptionIsCurrent()) return "error";
      const expectedBindingId = previous?.endpoint === sub.endpoint ? previous.bindingId : undefined;
      let bindingId: string | undefined;
      try {
        bindingId = await sendWebPushSubscription(sub, { expectedBindingId });
      } catch (error) {
        // A completed logout may already have removed the binding kept by this device.
        if (!(error instanceof ApiError && error.status === 409 && expectedBindingId) ||
          !await subscriptionIsCurrent()) throw error;
        bindingId = await sendWebPushSubscription(sub, {});
      }
      if (!bindingId || !await subscriptionIsCurrent() || !await writeWebPushBinding(generation, {
        generation, endpoint: sub.endpoint, sessionId, bindingId,
      })) return "error";
    } else {
      if (!await subscriptionIsCurrent()) return "error";
      await sendWebPushSubscription(sub);
      if (!await subscriptionIsCurrent()) return "error";
      if ((local === scopedCheck || local === legacyCheck) &&
        !await replaceLocalWebPushMarker(generation, sub.endpoint, local, legacy)) return "error";
    }
    if (!await subscriptionIsCurrent()) return "error";
    setWebPushEnabled(true);
    return "ok";
  } catch (error) {
    if (!(error instanceof PushBackendMissing) || !await subscriptionIsCurrent()) throw error;
    if (cachedConfirmation()) {
      if (!sessionId && local === checking) await replaceLocalWebPushMarker(generation, sub.endpoint, local, legacy);
      return "error";
    }
    if (wasChecking || local === legacy || (!created && (!wasPending || !sessionId))) {
      return "error";
    }
    if (!await replaceLocalWebPushMarker(generation, sub.endpoint, local, pending) || !currentSession()) return "error";
    if (cachedConfirmation()) {
      // A cached client may have confirmed the same endpoint during the storage write.
      await replaceLocalWebPushMarker(generation, sub.endpoint, pending, sessionId ? checking : legacy);
      return "error";
    }
    if (!await subscriptionIsCurrent()) return "error";
    setWebPushEnabled(true, pending);
    return "ok-pending-server";
  }
}

/** Включить Web Push от имени сеанса, открывшего настройки. */
export async function enableWebPush(): Promise<EnableResult> {
  const generation = getSessionGeneration();
  if (!pushSupported()) {
    // iOS в обычном табе Safari: PushManager появляется только в standalone.
    return isIos() && !isStandalone() ? "need-standalone" : "unsupported";
  }
  if (isIos() && !isStandalone()) return "need-standalone";

  const key = vapidKey();
  if (!key) return "no-key";

  try {
    const perm = await Notification.requestPermission();
    if (generation !== getSessionGeneration()) return "error";
    if (perm !== "granted") return "denied";
    const reg = await readyForPush();
    if (!reg || generation !== getSessionGeneration()) return "error";
    return await withPushLock(() => enableCurrentPush(generation, key, reg));
  } catch {
    // Ошибка включения ничего не подтверждает о прежней подписке.
    return "error";
  }
}

async function disableCurrentPush(generation: string): Promise<boolean> {
  const currentSession = () => generation === getSessionGeneration();
  if (!currentSession()) return false;
  const reg = await navigator.serviceWorker.getRegistration();
  if (!currentSession()) return false;
  const sub = await reg?.pushManager.getSubscription();
  if (!currentSession()) return false;
  const sessionId = authSessionId();
  const binding = await currentWebPushBinding(generation, sub?.endpoint);
  if (!currentSession()) return false;
  if (binding && (binding.generation !== generation || binding.sessionId !== sessionId ||
    (sub && binding.endpoint !== sub.endpoint))) return false;

  const durable = binding ? undefined : await readLocalWebPushMarker(generation);
  const marker = readPushMarker(generation);
  const stored = readStoredPushMarker();
  const local = durable ?? marker;
  const proof = sub && await localOnlyMarker(generation, sub.endpoint);
  if (!currentSession()) return false;
  const confirmed = isConfirmedMarker(stored, generation) || isConfirmedMarker(marker, generation);
  const cachedLegacy = !sessionId && confirmed;
  // A cached legacy client may register on the server without persisting its confirmation.
  const needsLegacyUnsubscribe = !sessionId && !!proof &&
    (local === proof || local === markerState(proof, "checking-legacy"));
  const legacy = !binding && !!proof &&
    (needsLegacyUnsubscribe || durable === markerState(proof, "legacy") ||
      (cachedLegacy && (!durable || durable === proof)));
  const pending = !!sessionId && !binding && !confirmed && !!local?.startsWith(`pending:${generation}:`) &&
    (!sub || local === proof);
  if (!binding && !pending && !legacy) {
    return !!sessionId && !sub && !durable && isWebPushEnabled() === false;
  }
  const endpoint = binding?.endpoint ?? sub?.endpoint;
  if (!pending && (!endpoint || (await unsubscribeWebPush(endpoint, binding?.bindingId))?.ok !== true)) return false;

  return await sessionMutation(async () => {
    await reconcileSession();
    if (!currentSession()) return false;
    const latestSub = await reg?.pushManager.getSubscription();
    if (!currentSession() || latestSub?.endpoint !== sub?.endpoint) return false;
    const latestBinding = await currentWebPushBinding(generation, latestSub?.endpoint);
    if (!currentSession() || latestBinding?.bindingId !== binding?.bindingId) return false;
    const latestLocal = binding ? undefined : await readLocalWebPushMarker(generation);
    if (!currentSession() || latestLocal !== durable) return false;
    if ((pending || legacy) &&
      (readPushMarker(generation) !== marker || readStoredPushMarker() !== stored)) return false;
    if (latestSub && !await removeBrowserSubscription(latestSub, currentSession)) return false;
    if (!currentSession()) return false;
    if (binding) {
      if (!await writeWebPushBinding(generation, undefined, binding.bindingId) || !currentSession()) return false;
      notifyPushScopeChanged();
    } else if (latestLocal) {
      if (!await replaceLocalWebPushMarker(generation, latestSub?.endpoint, latestLocal, undefined) || !currentSession()) {
        return false;
      }
    }
    setWebPushEnabled(false);
    return true;
  });
}

/** Подтвердить отключение подписки этого аккаунта на сервере и в браузере. */
export async function disableWebPush(): Promise<boolean> {
  const generation = getSessionGeneration();
  if (!pushSupported()) return false;
  try {
    return await withPushLock(() => disableCurrentPush(generation));
  } catch {
    return false;
  }
}

/** Drop the browser subscription if it still belongs to the signed-out device. */
export async function disableLocalPushAfterLogout(guestGeneration: string): Promise<void> {
  try {
    await withPushLock(async () => {
      if (guestGeneration !== getSessionGeneration()) return;
      setWebPushEnabled(false);
      if (!pushSupported()) return;
      const registration = await navigator.serviceWorker.getRegistration();
      const subscription = await registration?.pushManager.getSubscription();
      if (subscription) await sessionMutation(async () => {
        await reconcileSession();
        const stillSignedOut = () => guestGeneration === getSessionGeneration() && isWebPushEnabled() !== true;
        if (stillSignedOut()) await removeBrowserSubscription(subscription, stillSignedOut);
      });
    });
  } catch { /* Local sign-out is already saved. */ }
}
