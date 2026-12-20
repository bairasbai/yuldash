import { apiCommand, isAccountSession } from "./client";
import type { PayMethod } from "./bookings";
import type { TripPassOwner } from "../utils/tripPass";

export interface FareBreakdown {
  version: string;
  unit_rubles: number;
  paid_seats: number;
  traveler_count: number | null;
  baggage_seats: number | null;
  section_rubles: number;
  detour_rubles: number;
  total_rubles: number;
  pay_method: PayMethod | null;
}

export interface FareQuote extends FareBreakdown {
  passenger_accepted: boolean;
  driver_accepted: boolean;
  can_accept: boolean;
}

export interface FareReceipt extends FareBreakdown {
  agreed_at: string;
  current: boolean;
}

interface FareAgreement {
  quote: FareQuote | null;
  receipt: FareReceipt | null;
}

function isWhole(value: unknown, minimum = 0): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= minimum;
}

function isVersion(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= 64 && value.trim() === value;
}

function isFareBreakdown(value: unknown): value is FareBreakdown {
  if (!value || typeof value !== "object") return false;
  const fare = value as Partial<FareBreakdown>;
  return isVersion(fare.version) && isWhole(fare.unit_rubles) && isWhole(fare.paid_seats, 1) &&
    (fare.traveler_count === null || isWhole(fare.traveler_count, 1)) &&
    (fare.baggage_seats === null || isWhole(fare.baggage_seats)) &&
    isWhole(fare.section_rubles) && isWhole(fare.detour_rubles) && isWhole(fare.total_rubles) &&
    fare.section_rubles === fare.unit_rubles * fare.paid_seats &&
    fare.total_rubles === fare.section_rubles + fare.detour_rubles &&
    (fare.pay_method === null || fare.pay_method === "cash" || fare.pay_method === "sbp" || fare.pay_method === "negotiate");
}

export function isFareReceipt(value: unknown): value is FareReceipt {
  if (!isFareBreakdown(value)) return false;
  const receipt = value as Partial<FareReceipt>;
  return typeof receipt.current === "boolean" && typeof receipt.agreed_at === "string" &&
    Number.isFinite(Date.parse(receipt.agreed_at));
}

function isQuote(value: unknown): value is FareQuote {
  if (!isFareBreakdown(value)) return false;
  const quote = value as Partial<FareQuote>;
  return typeof quote.passenger_accepted === "boolean" && typeof quote.driver_accepted === "boolean" &&
    typeof quote.can_accept === "boolean";
}

async function requestAgreement(
  id: number, owner: TripPassOwner, signal: AbortSignal, version?: string,
): Promise<FareAgreement> {
  if (!Number.isSafeInteger(id) || id <= 0 || (version !== undefined && !isVersion(version))) {
    throw new Error("Invalid fare agreement request");
  }
  const response = await apiCommand<Partial<FareAgreement> | null>(`/bookings/${id}/detour-fare`, owner, {
    signal, method: version === undefined ? "GET" : "POST",
    body: version === undefined ? undefined : JSON.stringify({ version }),
  });
  if (signal.aborted || !isAccountSession(owner)) throw new DOMException("Fare agreement request expired", "AbortError");
  if (!response || (response.quote !== null && !isQuote(response.quote)) ||
    (response.receipt !== null && !isFareReceipt(response.receipt))) {
    throw new Error("Invalid fare agreement response");
  }
  const { quote, receipt } = response;
  if (version !== undefined && quote?.version !== version && receipt?.version !== version) {
    throw new Error("Fare agreement acknowledgement does not match the requested version");
  }
  return { quote, receipt };
}

export function readFareAgreement(id: number, owner: TripPassOwner, signal: AbortSignal) {
  return requestAgreement(id, owner, signal);
}

export function acceptFareAgreement(id: number, owner: TripPassOwner, signal: AbortSignal, version: string) {
  return requestAgreement(id, owner, signal, version);
}
