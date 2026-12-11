/** Машины, которые рядом сейчас, не предсказывают подачу позже или для другого класса. */
export function classPickupMinutes(
  option: { open?: boolean; pickup_eta_min?: number | null } | undefined,
  hasCurrentImmediateEstimate: boolean,
): number | null {
  if (!hasCurrentImmediateEstimate || option?.open === false) return null;
  const value = option?.pickup_eta_min;
  return typeof value === "number" && Number.isInteger(value) && value > 0 ? value : null;
}
