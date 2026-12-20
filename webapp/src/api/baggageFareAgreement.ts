import { ApiError, apiCommand, isAccountSession } from "./client";
import type { TripPassOwner } from "../utils/tripPass";

interface BaggageFareTerms {
  version: string;
  section_rubles: number;
  baggage_rubles: number;
}

interface KnownFareTotal {
  detour_rubles: number;
  total_rubles: number;
}

export type BaggageFareBreakdown = BaggageFareTerms & (
  KnownFareTotal | { detour_rubles: null; total_rubles: null }
);

export type BaggageFareQuote = BaggageFareBreakdown & {
  passenger_accepted: boolean;
  driver_accepted: boolean;
  can_accept: boolean;
};

export interface BaggageFareReceipt extends BaggageFareTerms, KnownFareTotal {
  agreed_at: string;
  current: boolean;
}

export interface BaggageFareAgreement {
  quote: BaggageFareQuote | null;
  receipt: BaggageFareReceipt | null;
}

export const MAX_BAGGAGE_SURCHARGE_RUBLES = 100_000;

export async function readBaggageSurchargeCapability(owner: TripPassOwner, signal: AbortSignal): Promise<boolean> {
  try {
    const capabilities = await apiCommand<{ baggage_surcharge?: boolean } | null>("/bookings/capabilities", owner, {
      method: "GET", signal,
    });
    return !signal.aborted && isAccountSession(owner) && capabilities?.baggage_surcharge === true;
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405)) return false;
    throw error;
  }
}

function isWhole(value: unknown, minimum = 0): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= minimum;
}

function isVersion(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

function isBreakdown(value: unknown): value is BaggageFareBreakdown {
  if (!value || typeof value !== "object") return false;
  const fare = value as Partial<BaggageFareBreakdown>;
  if (!isVersion(fare.version) || !isWhole(fare.section_rubles, 1) || !isWhole(fare.baggage_rubles, 1)) return false;
  if (fare.detour_rubles === null) return fare.total_rubles === null;
  return isWhole(fare.detour_rubles) && isWhole(fare.total_rubles) &&
    fare.total_rubles === fare.section_rubles + fare.baggage_rubles + fare.detour_rubles;
}

function isQuote(value: unknown): value is BaggageFareQuote {
  if (!isBreakdown(value)) return false;
  const quote = value as Partial<BaggageFareQuote>;
  return typeof quote.passenger_accepted === "boolean" && typeof quote.driver_accepted === "boolean" &&
    typeof quote.can_accept === "boolean";
}

export function isBaggageFareReceipt(value: unknown): value is BaggageFareReceipt {
  if (!isBreakdown(value) || value.total_rubles === null) return false;
  const receipt = value as Partial<BaggageFareReceipt>;
  return typeof receipt.current === "boolean" && typeof receipt.agreed_at === "string" &&
    Number.isFinite(Date.parse(receipt.agreed_at));
}

async function requestAgreement(
  id: number, owner: TripPassOwner, signal: AbortSignal, acceptance?: { version: string },
): Promise<BaggageFareAgreement> {
  if (!isWhole(id, 1) || (acceptance && !isVersion(acceptance.version))) {
    throw new Error("Invalid baggage fare agreement request");
  }
  const requestOwner = { generation: owner.generation, userId: owner.userId };
  if (signal.aborted || !isAccountSession(requestOwner)) throw new DOMException("Baggage fare request expired", "AbortError");
  const response = await apiCommand<Partial<BaggageFareAgreement> | null>(`/bookings/${id}/baggage-fare`, requestOwner, {
    signal,
    method: acceptance ? "POST" : "GET",
    body: acceptance ? JSON.stringify(acceptance) : undefined,
    oneShot: acceptance !== undefined,
  });
  if (signal.aborted || !isAccountSession(requestOwner)) throw new DOMException("Baggage fare request expired", "AbortError");
  if (!response || (response.quote !== null && !isQuote(response.quote)) ||
    (response.receipt !== null && !isBaggageFareReceipt(response.receipt))) {
    throw new Error("Invalid baggage fare agreement response");
  }
  const { quote, receipt } = response;
  if (acceptance && quote?.version !== acceptance.version && receipt?.version !== acceptance.version) {
    throw new Error("Baggage fare acknowledgement does not match the requested version");
  }
  return { quote, receipt };
}

export function readBaggageFareAgreement(id: number, owner: TripPassOwner, signal: AbortSignal) {
  return requestAgreement(id, owner, signal);
}

export function acceptBaggageFareAgreement(id: number, owner: TripPassOwner, signal: AbortSignal, version: string) {
  return requestAgreement(id, owner, signal, { version });
}
