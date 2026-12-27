import { apiCommand } from "./client";
import { serverDate } from "../utils/serverTime";

export interface ReplacementRide {
  ride_id: number;
  from_city: string;
  to_city: string;
  pickup_at: string;
  pickup_stop: string;
  dropoff_stop: string;
}

export interface ReplacementRideChoice {
  owner: string;
  rideId: number;
  seats: number;
  fromCity: string;
  toCity: string;
  pickupStop: string;
  dropoffStop: string;
}

type ReplacementRides = {
  state: "unavailable" | "unknown_pickup" | "ready";
  seats: number;
  items: ReplacementRide[];
  support_ticket_id?: number | null;
  can_create_support_ticket?: boolean;
};

function isTicketId(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

export async function fetchReplacementRides(
  bookingId: number, owner: { generation: string; userId: number }, signal: AbortSignal,
): Promise<ReplacementRides> {
  const result = await apiCommand<ReplacementRides>(`/bookings/${bookingId}/replacement-rides`, owner, { method: "GET", signal });
  if (result?.support_ticket_id != null && !isTicketId(result.support_ticket_id)) {
    throw new Error("Invalid replacement support ticket ID");
  }
  if (result?.state === "unavailable" || result?.state === "unknown_pickup") return result;
  if (result?.state !== "ready" || !Number.isSafeInteger(result.seats) || result.seats < 1 ||
      !Array.isArray(result.items) || result.items.some(item =>
        !item || !Number.isSafeInteger(item.ride_id) || item.ride_id < 1 ||
        typeof item.from_city !== "string" || !item.from_city.trim() ||
        typeof item.to_city !== "string" || !item.to_city.trim() ||
        typeof item.pickup_at !== "string" || !serverDate(item.pickup_at) ||
        typeof item.pickup_stop !== "string" || typeof item.dropoff_stop !== "string")) {
    throw new Error("Invalid replacement ride response");
  }
  return result;
}

export async function createReplacementSupport(
  bookingId: number, owner: { generation: string; userId: number }, signal: AbortSignal,
): Promise<number> {
  const result = await apiCommand<{ ticket_id: unknown }>(`/bookings/${bookingId}/replacement-support`, owner, { method: "POST", signal });
  if (!isTicketId(result?.ticket_id)) throw new Error("Invalid replacement support ticket ID");
  return result.ticket_id;
}
