import { ApiError, apiCommand } from "./client";
import type { BookingDetails, MeetingPointInput } from "./bookings";
import type { TripPassOwner } from "../utils/tripPass";
import type { DetourOwnerAnswerTarget } from "./detourOwnerAnswers";

export const detourKinds = ["pickup", "dropoff"] as const;
export type DetourKind = typeof detourKinds[number];

interface DetourAgreement {
  proposal_id: string;
  proposal_version: number;
  fallback: string;
  confirmed_at: string;
  fulfilled_at?: string;
}

export interface BookingDetourState {
  fallbacks: Partial<Record<DetourKind, string>>;
  agreements: Partial<Record<DetourKind, DetourAgreement>>;
  request_fallbacks?: Partial<Record<DetourKind, string>>;
  fulfillable?: DetourKind[];
  boarding_at?: string;
  requires_owner_contact?: boolean;
  owner_answers?: Partial<Record<DetourKind, DetourOwnerAnswerTarget>>;
}

export interface DetourProposalInput {
  kind: DetourKind;
  point: MeetingPointInput;
  proposal_id: string;
  base_version: number;
  detour_fallback: string;
}

export interface DetourFulfillmentInput {
  kind: DetourKind;
  proposal_id: string;
  proposal_version: number;
  boarding_at: string;
}

type DetourWrite =
  | { path: "meeting-point"; body: DetourProposalInput }
  | { path: "meeting-point/answer"; body: { proposal_id: string; base_version: number; accept: boolean; confirm_detour?: true } }
  | { path: "meeting-point/withdraw"; body: { proposal_id: string; base_version: number } }
  | { path: "detour/fulfilled"; body: DetourFulfillmentInput };

export async function fetchBookingDetour(id: number, owner: TripPassOwner, signal: AbortSignal) {
  try {
    return await apiCommand<BookingDetourState>(`/bookings/${id}/detour`, owner, { method: "GET", signal });
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

/** Live-only reconciliation. This read never builds an offline trip snapshot. */
export function readMeetingSnapshot(id: number, owner: TripPassOwner, signal: AbortSignal) {
  return apiCommand<BookingDetails>(`/bookings/${id}/details`, owner, { method: "GET", signal });
}

export function sendDetourWrite<T = unknown>(id: number, owner: TripPassOwner, signal: AbortSignal, write: DetourWrite) {
  return apiCommand<T>(`/bookings/${id}/${write.path}`, owner, {
    method: "POST", signal, oneShot: true, body: JSON.stringify(write.body),
  });
}

export function isDetourOutcomeUncertain(error: unknown): boolean {
  return !(error instanceof ApiError) || error.status === 0 || error.status === 408 || error.status >= 500;
}
