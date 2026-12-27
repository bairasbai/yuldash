import type { EstimateResult } from "../api/instant";

export function classPickupMinutes(option: EstimateResult["options"][number] | undefined) {
  if (option?.open !== true) return null;
  const value = option.pickup_eta_min;
  return typeof value === "number" && Number.isInteger(value) && value > 0 ? value : null;
}

// A UI age cap, not a promise about driver location or the lifetime of a fare.
const PICKUP_HINT_MAX_AGE_MS = 30_000;

export function startPickupObservation() {
  return { wall: Date.now(), monotonic: performance.now() };
}

export function pickupObservationRemaining(start: ReturnType<typeof startPickupObservation>): number {
  return observationRemaining(start, PICKUP_HINT_MAX_AGE_MS);
}

export function priceLockRemaining(start: ReturnType<typeof startPickupObservation>, seconds?: number): number {
  // Scheduled and older estimates can arrive without a server lock.
  if (seconds == null || seconds === 0) return Infinity;
  const duration = seconds * 1000;
  return Number.isSafeInteger(duration) ? observationRemaining(start, duration) : 0;
}

function observationRemaining(start: ReturnType<typeof startPickupObservation>, duration: number): number {
  const wallAge = Date.now() - start.wall;
  const monoAge = performance.now() - start.monotonic;
  if (wallAge < 0 || monoAge < 0) return 0;
  return Math.max(0, duration - Math.max(wallAge, monoAge));
}

export function watchObservationExpiry(remainingTime: () => number, onExpired: () => void) {
  let timer: number;
  const recheck = () => {
    window.clearTimeout(timer);
    const remaining = remainingTime();
    if (remaining > 0) timer = window.setTimeout(recheck, Math.min(remaining, 2_147_483_647));
    else onExpired();
  };
  recheck();
  document.addEventListener("visibilitychange", recheck);
  window.addEventListener("pageshow", recheck);
  window.addEventListener("focus", recheck);
  return () => {
    window.clearTimeout(timer);
    document.removeEventListener("visibilitychange", recheck);
    window.removeEventListener("pageshow", recheck);
    window.removeEventListener("focus", recheck);
  };
}
