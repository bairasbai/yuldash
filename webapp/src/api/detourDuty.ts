import { apiCommand } from "./client";

export interface DetourDutySession {
  generation: string;
  userId: number;
}

export type DetourDutyQueue = "unassigned" | "due" | "handoff_to_me";

export interface DetourFollowup {
  assigned: boolean;
  responsible_name: string;
  delay_reason: string;
  next_review_at: string | null;
}

export interface DetourFollowupAdmin {
  responsible_id: number | null;
  offered_to_id: number | null;
  can_claim: boolean;
  can_update: boolean;
  can_accept: boolean;
}

export interface DetourDutyUpdate {
  id: number;
  status: string;
  detour_revision: number;
  detour_followup: DetourFollowup;
  detour_followup_admin: DetourFollowupAdmin;
}

export interface DetourDutyReserve {
  id: number;
  name: string;
}

export type DetourDutyAction =
  | { action: "claim" }
  | { action: "schedule"; delay_reason: string; next_review_at: string }
  | { action: "offer_handoff"; reserve_id: number }
  | { action: "accept_handoff" };

export function fetchDetourDuty(id: number, owner: DetourDutySession, signal?: AbortSignal): Promise<DetourDutyUpdate> {
  return apiCommand(`/admin/incidents/${id}/detour-followup`, owner, { method: "GET", signal });
}

export function fetchDetourReserves(
  id: number, owner: DetourDutySession, signal?: AbortSignal,
): Promise<DetourDutyReserve[]> {
  return apiCommand(`/admin/incidents/${id}/detour-reserves`, owner, { method: "GET", signal });
}

export function updateDetourDuty(
  id: number, revision: number, action: DetourDutyAction, owner: DetourDutySession, signal?: AbortSignal,
): Promise<DetourDutyUpdate> {
  return apiCommand(`/admin/incidents/${id}/detour-followup`, owner, {
    method: "POST", body: JSON.stringify({ ...action, expected_detour_revision: revision }), oneShot: true, signal,
  });
}
