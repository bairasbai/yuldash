import { apiPost } from "./client";
import type { NearbyCondition } from "../nearbyFeed";
import { serverDate } from "../utils/serverTime";

export interface ReturnTripPlanInput {
  from_city: string;
  to_city: string;
  date: string;
  earliest_time: string;
  deadline: string;
  pickup_stops: string[];
  dropoff_stops: string[];
  seats: number;
  verified_only: boolean;
  conditions: readonly NearbyCondition[];
}

interface ReturnTrip {
  ride_id: number;
  booking_id: number | null;
  pickup_stop: string;
  dropoff_stop: string;
  pickup_from_start: boolean;
  dropoff_at_end: boolean;
  pickup_at: string | null;
  scheduled_dropoff_at: string | null;
  timing: "fits" | "late" | "outside_window" | "unknown";
}

export interface ReturnTripPlanResult {
  status: "confirmed" | "pending" | "available" | "no_offer" | "incomplete";
  partial: boolean;
  trip: ReturnTrip | null;
}

const validId = (id: unknown) => typeof id === "number" && Number.isSafeInteger(id) && id > 0;
const validPlace = (place: unknown) => typeof place === "string" && !!place.trim();
const validTime = (value: unknown) => value === null || (typeof value === "string" && serverDate(value) !== null);

function readPlan(payload: unknown, authenticated: boolean): ReturnTripPlanResult {
  if (!payload || typeof payload !== "object") throw new TypeError("Invalid return trip plan");
  const { status, partial, trip } = payload as ReturnTripPlanResult;
  if (typeof partial !== "boolean" || !["confirmed", "pending", "available", "no_offer", "incomplete"].includes(status)) {
    throw new TypeError("Invalid return trip status");
  }
  if (trip === null) {
    if (status === "no_offer" || status === "incomplete") return { status, partial, trip };
    throw new TypeError("Missing return trip");
  }
  if (!trip || status === "no_offer" || !validId(trip.ride_id) || !validPlace(trip.pickup_stop) ||
      !validPlace(trip.dropoff_stop) || typeof trip.pickup_from_start !== "boolean" ||
      typeof trip.dropoff_at_end !== "boolean" || !validTime(trip.pickup_at) || !validTime(trip.scheduled_dropoff_at) ||
      !["fits", "late", "outside_window", "unknown"].includes(trip.timing)) {
    throw new TypeError("Invalid return trip");
  }
  const booked = status === "confirmed" || status === "pending";
  if (booked ? !authenticated || !validId(trip.booking_id) : trip.booking_id !== null) {
    throw new TypeError("Invalid return booking");
  }
  if (!booked && (trip.timing === "late" || trip.timing === "outside_window")) {
    throw new TypeError("Return option falls outside the search window");
  }
  if (trip.timing === "fits" && (!trip.pickup_at || !trip.scheduled_dropoff_at)) {
    throw new TypeError("Missing return timetable");
  }
  return { status, partial, trip };
}

export async function checkReturnTripPlan(
  input: ReturnTripPlanInput, generation: string, authenticated: boolean, signal: AbortSignal,
): Promise<ReturnTripPlanResult> {
  const payload = await apiPost<unknown>("/rides/return-plan", input, { auth: authenticated, _generation: generation, signal });
  return readPlan(payload, authenticated);
}
