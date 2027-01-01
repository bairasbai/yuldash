import { apiPost } from "./client";
import type { InstantStatus } from "./instant";

export interface GuestAccess {
  revision: number;
  active: boolean;
  issue_allowed: boolean;
  revoke_allowed: boolean;
  confirm_allowed: boolean;
  confirmed: boolean;
}

export interface GuestView {
  status: InstantStatus | "waiting";
  confirmed: boolean;
  price_consent_waiting: boolean;
  reference: number;
  from_text: string;
  to_text: string;
  vehicle: string;
  plate: string;
  driver_phone: string;
  rating: "available" | "unverified" | "unavailable" | "submitted";
  stars: number;
  can_claim: boolean;
}

function hex(bytes: Uint8Array) {
  return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
}

export function newGuestSecret() {
  return hex(crypto.getRandomValues(new Uint8Array(32)));
}

export function guestKey(fragment: string) {
  return /^#[a-f0-9]{64}$/.test(fragment) ? fragment.slice(1) : "";
}

export function checkGuestUrl(value: string, origin: string) {
  const url = new URL(value);
  const local = /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/.test(origin);
  if (url.origin !== (local ? origin : "https://app.yulbash.ru") ||
      value !== url.origin + "/taxi-guest" + url.hash || !guestKey(url.hash)) throw new Error();
  return value;
}

// Независимая сессия на каждую ссылку. В базе нет самой ссылки и данных поездки.
// Чтение и создание в одной транзакции, включая одновременное открытие двух вкладок.
export async function guestSession(key: string): Promise<string> {
  const digest = hex(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key))));
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("yuldash-taxi-guest-v1", 1);
    open.onerror = open.onblocked = () => reject(new Error());
    open.onupgradeneeded = () => open.result.createObjectStore("sessions");
    open.onsuccess = () => {
      const db = open.result;
      const tx = db.transaction("sessions", "readwrite");
      db.close();
      const sessions = tx.objectStore("sessions");
      const read = sessions.get(digest);
      let secret: string;
      read.onsuccess = () => {
        secret = read.result ?? newGuestSecret();
        if (!/^[a-f0-9]{64}$/.test(secret)) return tx.abort();
        if (read.result == null) sessions.add(secret, digest);
      };
      tx.oncomplete = () => resolve(secret);
      tx.onabort = () => reject(new Error());
    };
  });
}

export function guestPost<T>(action: "view" | "claim" | "rate", key: string, session_key: string | undefined,
                             signal: AbortSignal, stars?: number) {
  return apiPost<T>("/instant/guest/" + action, { key, session_key, stars }, { auth: false, oneShot: true, signal });
}
