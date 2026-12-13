import { ApiError, apiCommand } from "./client";
import type { DetourKind } from "./bookingDetour";
import type { TripPassOwner } from "../utils/tripPass";

export interface RideDeparturePreparation {
  state: "clear" | "preparation_required" | "passenger_choice_pending" | "ready" | "scheduled";
  preparation_id: number | null;
  pending_bookings: number;
}

export interface BookingDeparturePreparation {
  preparation_id: number | null;
  shortfalls: { sides: DetourKind[]; confirmed_travelers: number; minimum_travelers: number }[];
  choice_pending: boolean;
}

const driverStates = new Set<RideDeparturePreparation["state"]>([
  "clear", "preparation_required", "passenger_choice_pending", "ready", "scheduled",
]);

async function rideDeparturePreparation(id: number, owner: TripPassOwner, signal: AbortSignal, method: "GET" | "POST") {
  const result = await apiCommand<RideDeparturePreparation>(`/rides/${id}/detour/departure-preparation`, owner, {
    method, signal, oneShot: method === "POST",
  });
  if (!result || !driverStates.has(result.state) || !Number.isSafeInteger(result.pending_bookings) || result.pending_bookings < 0) {
    throw new Error("Invalid departure preparation status");
  }
  return result;
}

export async function readRideDeparturePreparation(id: number, owner: TripPassOwner, signal: AbortSignal) {
  try {
    return await rideDeparturePreparation(id, owner, signal, "GET");
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export function prepareRideDeparture(id: number, owner: TripPassOwner, signal: AbortSignal) {
  return rideDeparturePreparation(id, owner, signal, "POST");
}

export async function readBookingDeparturePreparation(id: number, owner: TripPassOwner, signal: AbortSignal) {
  try {
    const result = await apiCommand<BookingDeparturePreparation>(`/bookings/${id}/detour/departure-preparation`, owner, { method: "GET", signal });
    if (!result || typeof result.choice_pending !== "boolean" || !Array.isArray(result.shortfalls) ||
        result.shortfalls.some(shortfall => !Array.isArray(shortfall?.sides))) {
      throw new Error("Invalid booking departure preparation status");
    }
    return result;
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.code === "detour_departure_preparation_unavailable")) return null;
    throw error;
  }
}
