import { apiCommand } from "./client";
import type { TripPassOwner } from "../utils/tripPass";

export interface CodriverOwnerState {
  can_invite: boolean;
  invitation_id?: string | null;
  status?: "requested" | "accepted" | null;
  expires_at?: string | null;
}

export interface CodriverInvitation {
  invitation_id: string;
  status: "pending" | "accepted";
  ride_id: number;
  driver_name: string;
  from_city: string;
  to_city: string;
  depart_at: string;
  expires_at: string;
  terms_version: number;
}

const invitationId = /^(?:[\da-f]{32}|[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12})$/i;

export function sameInvitation(a: unknown, b: string): boolean {
  return typeof a === "string" && invitationId.test(a)
    && a.replace(/-/g, "").toLowerCase() === b.replace(/-/g, "").toLowerCase();
}

function invitationPath(base: string, id: string): string {
  if (!invitationId.test(id)) throw new TypeError("Invalid co-driver invitation ID");
  return `${base}/${id}`;
}

const incoming = "/rideshare/codriver/invitations";
const ownerState = (rideId: number) => `/rides/${rideId}/codriver`;

async function request<T>(
  owner: TripPassOwner, scope: AbortSignal, path: string, method: "GET" | "POST" | "DELETE", body?: unknown,
): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (scope.aborted) abort();
  else scope.addEventListener("abort", abort, { once: true });
  const timeout = setTimeout(abort, 10_000);
  try {
    return await apiCommand<T>(path, owner, {
      method, signal: controller.signal, body: body === undefined ? undefined : JSON.stringify(body),
    });
  } finally {
    clearTimeout(timeout);
    scope.removeEventListener("abort", abort);
  }
}

export function readCodriverOwner(rideId: number, owner: TripPassOwner, signal: AbortSignal) {
  return request<CodriverOwnerState>(owner, signal, ownerState(rideId), "GET");
}

export async function inviteCodriver(
  rideId: number, id: string, phone: string, owner: TripPassOwner, signal: AbortSignal,
) {
  if (!invitationId.test(id)) throw new TypeError("Invalid co-driver invitation ID");
  const result = await request<{ invitation_id: string }>(owner, signal, `${ownerState(rideId)}/invitations`, "POST", {
    invitation_id: id, phone,
  });
  if (!sameInvitation(result?.invitation_id, id)) throw new TypeError("Unexpected co-driver invitation receipt");
}

export function revokeCodriver(rideId: number, id: string, owner: TripPassOwner, signal: AbortSignal) {
  return request<void>(owner, signal, invitationPath(`${ownerState(rideId)}/invitations`, id), "DELETE");
}

export function readCodriverInvitations(owner: TripPassOwner, signal: AbortSignal) {
  return request<CodriverInvitation[]>(owner, signal, incoming, "GET");
}

export async function answerCodriver(
  id: string, accept: boolean, termsVersion: number, owner: TripPassOwner, signal: AbortSignal,
) {
  const status = accept ? "accepted" : "declined";
  const result = await request<{ invitation_id: string; status: typeof status }>(
    owner, signal, `${invitationPath(incoming, id)}/answer`, "POST", { accept, expected_terms_version: termsVersion },
  );
  if (!sameInvitation(result?.invitation_id, id) || result.status !== status) {
    throw new TypeError("Unexpected co-driver answer receipt");
  }
}
