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
import { notifyPushScopeChanged, readWebPushBinding, writeWebPushBinding } from "../utils/sessionRecord";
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

function readPushMarker(generation: string): string | null | undefined {
  if (unsavedStatus?.generation === generation) return unsavedStatus.marker;
  try {
    const marker = localStorage.getItem(ENABLED_KEY);
    if (pendingFallback?.generation === generation && pendingFallback.marker !== marker) {
      pendingFallback = undefined;
    }
    return marker;
  } catch {
    return pendingFallback?.generation === generation ? pendingFallback.marker : undefined;
  }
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

async function localOnlyMarker(generation: string, endpoint: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(endpoint));
  return `pending:${generation}:${btoa(String.fromCharCode(...new Uint8Array(digest)))}`;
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

/**
 * Включить Web Push: разрешение → подписка PushManager → отправка на бэк.
 * Честная мягкая деградация на каждом шаге (см. EnableResult).
 */
export async function enableWebPush(): Promise<EnableResult> {
  const generation = getSessionGeneration();
  const currentSession = () => generation === getSessionGeneration();
  if (!pushSupported()) {
    // iOS в обычном табе Safari: PushManager появляется только в standalone.
    if (isIos() && !isStandalone()) return "need-standalone";
    return "unsupported";
  }
  if (isIos() && !isStandalone()) return "need-standalone";

  const key = vapidKey();
  if (!key) return "no-key";

  try {
    const perm = await Notification.requestPermission();
    if (!currentSession()) return "error";
    if (perm !== "granted") return "denied";

    const reg = await navigator.serviceWorker.ready;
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
    const created = !sub;
    if (!sub) {
      sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(key),
      });
      if (!currentSession()) return "error";
    }

    try {
      if (sessionId) {
        const previous = await readWebPushBinding();
        if (!currentSession()) return "error";
        const expectedBindingId = previous?.endpoint === sub.endpoint ? previous.bindingId : undefined;
        let bindingId: string | undefined;
        try {
          bindingId = await sendWebPushSubscription(sub, { expectedBindingId });
        } catch (error) {
          // A completed logout may already have removed the binding kept by this device.
          if (!(error instanceof ApiError && error.status === 409 && expectedBindingId && currentSession())) throw error;
          bindingId = await sendWebPushSubscription(sub, {});
        }
        if (!currentSession() || !bindingId || !await writeWebPushBinding(generation, {
          generation, endpoint: sub.endpoint, sessionId, bindingId,
        })) return "error";
      } else {
        await sendWebPushSubscription(sub);
      }
      if (!currentSession()) return "error";
      setWebPushEnabled(true);
      return "ok";
    } catch (e) {
      if (!currentSession()) return "error";
      if (e instanceof PushBackendMissing) {
        const marker = await localOnlyMarker(generation, sub.endpoint);
        if (!currentSession() || (!created && readPushMarker(generation) !== marker)) return "error";
        setWebPushEnabled(true, marker);
        return "ok-pending-server";
      }
      throw e;
    }
  } catch {
    // Ошибка включения ничего не подтверждает о прежней подписке.
    return "error";
  }
}

/** Подтвердить отключение подписки этого аккаунта на сервере и в браузере. */
export async function disableWebPush(): Promise<boolean> {
  const generation = getSessionGeneration();
  const currentSession = () => generation === getSessionGeneration();
  if (!pushSupported()) return false;
  try {
    const reg = await navigator.serviceWorker.getRegistration();
    if (!currentSession()) return false;
    const sub = await reg?.pushManager.getSubscription();
    if (!currentSession()) return false;
    const sessionId = authSessionId();
    const binding = await readWebPushBinding();
    if (!currentSession()) return false;
    if (binding && (binding.generation !== generation || binding.sessionId !== sessionId ||
      (sub && binding.endpoint !== sub.endpoint))) return false;
    const marker = readPushMarker(generation);
    const pending = !binding && !!marker?.startsWith(`pending:${generation}:`) &&
      (!sub || marker === await localOnlyMarker(generation, sub.endpoint));
    if (!currentSession()) return false;
    const legacy = !binding && !sessionId && sub && isConfirmedMarker(marker, generation);
    if (!binding && !pending && !legacy) {
      return !sub && isWebPushEnabled() === false;
    }
    const endpoint = binding?.endpoint ?? sub?.endpoint;
    if (!pending && (!endpoint || (await unsubscribeWebPush(endpoint, binding?.bindingId))?.ok !== true)) return false;

    return await sessionMutation(async () => {
      await reconcileSession();
      if (!currentSession()) return false;
      const latestBinding = await readWebPushBinding();
      if (!currentSession() || latestBinding?.bindingId !== binding?.bindingId) return false;
      if ((pending || legacy) && readPushMarker(generation) !== marker) return false;
      if (sub && !await sub.unsubscribe()) return false;
      if (!currentSession()) return false;
      if (binding) {
        if (!await writeWebPushBinding(generation, undefined, binding.bindingId) || !currentSession()) return false;
        notifyPushScopeChanged();
      }
      setWebPushEnabled(false);
      return true;
    });
  } catch {
    return false;
  }
}

/** Drop the browser subscription if it still belongs to the signed-out device. */
export async function disableLocalPushAfterLogout(guestGeneration: string): Promise<void> {
  if (guestGeneration !== getSessionGeneration()) return;
  setWebPushEnabled(false);
  if (!pushSupported()) return;
  try {
    const registration = await navigator.serviceWorker.getRegistration();
    const subscription = await registration?.pushManager.getSubscription();
    if (subscription) await sessionMutation(async () => {
      await reconcileSession();
      if (guestGeneration === getSessionGeneration() && isWebPushEnabled() !== true) {
        await subscription.unsubscribe();
      }
    });
  } catch { /* Local sign-out is already saved. */ }
}
