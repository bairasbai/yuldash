/** Машины, которые рядом сейчас, не предсказывают подачу позже или для другого класса. */
export function classPickupMinutes(
  option: { open?: boolean; pickup_eta_min?: number | null } | undefined,
  hasCurrentImmediateEstimate: boolean,
): number | null {
  if (!hasCurrentImmediateEstimate || option?.open === false) return null;
  const value = option?.pickup_eta_min;
  return typeof value === "number" && Number.isInteger(value) && value > 0 ? value : null;
}

// A UI age cap, not a promise about driver location or the lifetime of a fare.
const PICKUP_HINT_MAX_AGE_MS = 30_000;

export function startPickupObservation() {
  return { wall: Date.now(), monotonic: performance.now() };
}

export function pickupObservationRemaining(start: ReturnType<typeof startPickupObservation>): number {
  const wallAge = Date.now() - start.wall;
  const monoAge = performance.now() - start.monotonic;
  if (wallAge < 0 || monoAge < 0) return 0;
  return Math.max(0, PICKUP_HINT_MAX_AGE_MS - Math.max(wallAge, monoAge));
}
