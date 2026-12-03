import { toDateTimeInput } from "./dateInput";
import { serverDate } from "./serverTime";

const MINUTE_MS = 60_000;

/** Compare explicit local date and time values, including the next calendar day. */
export function boardingOffsets(departure: string, stops: string[]): number[] | null {
  if (stops.every(value => !value)) return [];
  const start = Date.parse(departure + "Z");
  const offsets = stops.map(value => (Date.parse(value + "Z") - start) / MINUTE_MS);
  return offsets.every((value, i) => Number.isSafeInteger(value) && value > (offsets[i - 1] ?? 0))
    ? offsets : null;
}

export function boardingDates(departure: string, offsets: number[]): string[] {
  const start = serverDate(departure);
  return start ? offsets.map(offset => toDateTimeInput(new Date(start.getTime() + offset * MINUTE_MS))) : [];
}

export function boardingLabel(departure: string, offset?: number): string {
  const start = serverDate(departure);
  if (!start || !offset || !Number.isSafeInteger(offset) || offset < 0) return "";
  const time = new Date(start.getTime() + offset * MINUTE_MS);
  if (!Number.isFinite(time.getTime())) return "";
  const [date, clock] = toDateTimeInput(time).split("T");
  return date.split("-").reverse().join(".") + ", " + clock;
}
