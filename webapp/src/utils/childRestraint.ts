import type { ChildRestraintCount, ChildRestraintMode } from "../api/bookings";

export const CHILD_RESTRAINT_MAX = 8;
export const PROMISED_CHILD_RESTRAINT_MISSING = "child_restraint_missing";

export function validChildRestraintVersion(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export function validChildRestraintCount(value: unknown): value is ChildRestraintCount {
  if (typeof value !== "object" || value === null || Array.isArray(value) || Object.keys(value).length !== 2) return false;
  const { seats, boosters } = value as Partial<ChildRestraintCount>;
  return typeof seats === "number" && Number.isSafeInteger(seats) && seats >= 0 && seats <= CHILD_RESTRAINT_MAX &&
    typeof boosters === "number" && Number.isSafeInteger(boosters) && boosters >= 0 && boosters <= CHILD_RESTRAINT_MAX;
}

export function validChildRestraintSelection(
  mode: ChildRestraintMode | undefined, request: unknown, maxTravelers: number,
): boolean {
  if (mode === "driver") {
    return validChildRestraintCount(request) && request.seats + request.boosters > 0 &&
      request.seats + request.boosters <= maxTravelers;
  }
  return request === undefined && (mode === undefined || mode === "own" || mode === "not_needed");
}

export const CHILD_RESTRAINT_TYPE = "rideshare_child_restraint_missing";
export const CHILD_RESTRAINT_TITLE = ["Отказ в посадке без детского кресла", "Балалар ултырғыһыҙ ултыртыуҙан баш тартыу"] as const;
export const CHILD_RESTRAINT_EXPLANATION = [
  "Водитель сообщил, что для ребёнка нет подходящего кресла. В разборе можешь описать, что случилось",
  "Йөрөтөүсе балаға яраҡлы ултырғыс юҡ тип хәбәр итте. Тикшереүҙә ни булғанын һөйләй алаһың",
] as const;
export const PROMISED_CHILD_RESTRAINT_EXPLANATION = [
  "Пассажир сообщил, что при посадке не оказалось обещанного кресла или бустера. В разборе можешь описать, что случилось",
  "Юлсы ултырғанда вәғәҙә ителгән ултырғыс йәки бустер булманы тип хәбәр итте. Тикшереүҙә ни булғанын һөйләй алаһың",
] as const;
