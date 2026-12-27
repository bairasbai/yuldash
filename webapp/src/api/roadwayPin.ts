import { ApiError, apiCommand } from "./client";
import type { BookingMode, PayMethod } from "./bookings";

export type RoadwayRole = "pickup" | "dropoff";

export interface RoadwayPoint {
  id: string;
  kind: "anchor" | "roadway_stop";
  name_ru: string;
  name_ba: string;
  scheduled_at: string | null;
}

interface RoadwayStop extends RoadwayPoint {
  kind: "roadway_stop";
  latitude: number;
  longitude: number;
  scheduled_at: string;
}

interface RoadwayVersions {
  catalog_version: string;
  ride_terms_version: number;
}

export interface RoadwayLookup extends RoadwayVersions {
  anchors: RoadwayPoint[];
  stops: RoadwayStop[];
}

interface RoadwayPair extends RoadwayVersions {
  pickup_id: string;
  dropoff_id: string;
}

export interface RoadwayBooking extends RoadwayVersions {
  pickup: RoadwayPoint;
  dropoff: RoadwayPoint;
  price_rub: number;
  surcharge_rub: 0;
  extra_m: string;
}

export interface RoadwayQuote extends RoadwayBooking {
  capacity_from: RoadwayPoint;
  capacity_to: RoadwayPoint;
  available_seats: number;
}

export interface RoadwayBookingInput extends RoadwayPair {
  ride_id: number;
  seats: number;
  expected_price_rub: number;
  expected_booking_mode?: BookingMode;
  expected_codriver_version?: number;
  pay_method?: PayMethod;
  front_seat?: true;
}

type Owner = Parameters<typeof apiCommand>[1];

export async function readRoadwayCapability(owner: Owner, signal: AbortSignal): Promise<boolean> {
  try {
    const result = await apiCommand<{ preview?: boolean }>("/rides/roadway-pin/capabilities", owner, { method: "GET", signal });
    return result.preview === true;
  } catch (error) {
    if (error instanceof ApiError && [404, 405].includes(error.status)) return false;
    throw error;
  }
}

export function lookupRoadwayPin(
  owner: Owner, rideId: number, role: RoadwayRole, point: { lat: number; lng: number }, signal: AbortSignal,
): Promise<RoadwayLookup> {
  return apiCommand(`/rides/${rideId}/roadway-pin/lookup`, owner, {
    method: "POST", signal, body: JSON.stringify({ role, latitude: point.lat, longitude: point.lng }),
  });
}

export async function quoteRoadwayPin(
  owner: Owner, rideId: number, pair: RoadwayPair, signal: AbortSignal,
): Promise<RoadwayQuote> {
  const result = await apiCommand<RoadwayQuote>(`/rides/${rideId}/roadway-pin/quote`, owner, {
    method: "POST", signal, body: JSON.stringify(pair),
  });
  if (result.catalog_version !== pair.catalog_version || result.ride_terms_version !== pair.ride_terms_version ||
      result.pickup?.id !== pair.pickup_id || result.dropoff?.id !== pair.dropoff_id ||
      result.pickup.kind !== "roadway_stop" && result.dropoff.kind !== "roadway_stop" ||
      !Number.isSafeInteger(result.price_rub) || result.price_rub < 0 || result.surcharge_rub !== 0 ||
      typeof result.extra_m !== "string" || result.extra_m.trim() === "" ||
      !Number.isFinite(Number(result.extra_m)) || Number(result.extra_m) < 0 || Number(result.extra_m) > 1000 ||
      !Number.isSafeInteger(result.available_seats) || result.available_seats < 0 ||
      result.capacity_from?.kind !== "anchor" || result.capacity_to?.kind !== "anchor") {
    throw new Error("Unexpected roadway quote");
  }
  return result;
}
