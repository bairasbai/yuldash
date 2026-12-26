import { ApiError, apiCommand } from "./client";
import { parseDetourCapOfferDetails, parseDetourCapValue, validDetourProposalId, validDetourProposalVersion } from "./bookingDetour";
import type { BookingDetourState, DetourCapOfferDetails, DetourCapValue } from "./bookingDetour";
import type { TripPassOwner } from "../utils/tripPass";

export interface JointDetourCapScope {
  pickup_proposal_id: string;
  pickup_proposal_version: number;
  dropoff_proposal_id: string;
  dropoff_proposal_version: number;
}

export interface JointDetourCapReceipt extends DetourCapValue {
  pickup_proposal_version: number;
  dropoff_proposal_version: number;
}

export interface JointDetourCapOffer extends JointDetourCapReceipt, DetourCapOfferDetails {
  branch_paused?: true;
}

export type JointDetourCapState =
  | { state: "available" | "waiting_passenger" }
  | { state: "offered"; offer: JointDetourCapOffer }
  | { state: "confirmed"; receipt: JointDetourCapReceipt };

export function jointDetourCapScope(state: BookingDetourState): JointDetourCapScope | null {
  if (state.joint_cap_enabled !== true) return null;
  const pickup = state.agreements?.pickup;
  const dropoff = state.agreements?.dropoff;
  if (!validDetourProposalId(pickup?.proposal_id) || !validDetourProposalVersion(pickup?.proposal_version)
      || !validDetourProposalId(dropoff?.proposal_id) || !validDetourProposalVersion(dropoff?.proposal_version)
      || pickup.proposal_version === dropoff.proposal_version) return null;
  return {
    pickup_proposal_id: pickup.proposal_id, pickup_proposal_version: pickup.proposal_version,
    dropoff_proposal_id: dropoff.proposal_id, dropoff_proposal_version: dropoff.proposal_version,
  };
}

function checkedScope(scope: JointDetourCapScope): JointDetourCapScope {
  const { pickup_proposal_id, pickup_proposal_version, dropoff_proposal_id, dropoff_proposal_version } = scope;
  if (!validDetourProposalId(pickup_proposal_id) || !validDetourProposalVersion(pickup_proposal_version)
      || !validDetourProposalId(dropoff_proposal_id) || !validDetourProposalVersion(dropoff_proposal_version)
      || pickup_proposal_version === dropoff_proposal_version) {
    throw new Error("invalid joint detour cap scope");
  }
  return { pickup_proposal_id, pickup_proposal_version, dropoff_proposal_id, dropoff_proposal_version };
}

function checkedReceipt(value: unknown, scope: JointDetourCapScope): JointDetourCapReceipt {
  const amount = parseDetourCapValue(value);
  const { pickup_proposal_version, dropoff_proposal_version } = value as Partial<JointDetourCapReceipt>;
  if (pickup_proposal_version !== scope.pickup_proposal_version || dropoff_proposal_version !== scope.dropoff_proposal_version) {
    throw new Error("invalid joint detour cap versions");
  }
  return { ...amount, pickup_proposal_version, dropoff_proposal_version };
}

function checkedOffer(value: unknown, scope: JointDetourCapScope): JointDetourCapOffer {
  const receipt = checkedReceipt(value, scope);
  const paused = (value as { branch_paused?: unknown }).branch_paused === true;
  return { ...receipt, ...parseDetourCapOfferDetails(value, true), ...(paused ? { branch_paused: true } : {}) };
}

function checkedState(value: unknown, scope: JointDetourCapScope): JointDetourCapState {
  const fields = value as { state?: unknown; offer?: unknown; receipt?: unknown } | null;
  if (fields?.state === "available" || fields?.state === "waiting_passenger") return { state: fields.state };
  if (fields?.state === "offered") return { state: "offered", offer: checkedOffer(fields.offer, scope) };
  if (fields?.state === "confirmed") return { state: "confirmed", receipt: checkedReceipt(fields.receipt, scope) };
  throw new Error("invalid joint detour cap state");
}

export function sameJointDetourCap(current: JointDetourCapReceipt, expected: JointDetourCapReceipt): boolean {
  return current.offer_id === expected.offer_id && current.maximum_rubles === expected.maximum_rubles
    && current.pickup_proposal_version === expected.pickup_proposal_version
    && current.dropoff_proposal_version === expected.dropoff_proposal_version;
}

function exactReceipt(value: unknown, scope: JointDetourCapScope, expected: JointDetourCapReceipt): JointDetourCapReceipt {
  const receipt = checkedReceipt(value, scope);
  if (!sameJointDetourCap(receipt, expected)) throw new Error("invalid joint detour cap receipt");
  return receipt;
}

function capPath(id: number): string {
  return `/bookings/${id}/detour/joint-cap`;
}

function send(path: string, owner: TripPassOwner, signal: AbortSignal, body: JointDetourCapScope & Partial<DetourCapValue>) {
  return apiCommand<unknown>(path, owner, { method: "POST", signal, body: JSON.stringify(body), oneShot: true });
}

function unavailable(error: unknown, status: number): boolean {
  return error instanceof ApiError && error.status === status && error.code === "detour_cap_unavailable";
}

export async function readJointDetourCap(id: number, owner: TripPassOwner, signal: AbortSignal, scope: JointDetourCapScope) {
  const checked = checkedScope(scope);
  const query = new URLSearchParams({
    pickup_proposal_id: checked.pickup_proposal_id, pickup_proposal_version: String(checked.pickup_proposal_version),
    dropoff_proposal_id: checked.dropoff_proposal_id, dropoff_proposal_version: String(checked.dropoff_proposal_version),
  });
  try {
    return checkedState(await apiCommand<unknown>(`${capPath(id)}?${query}`, owner, { method: "GET", signal }), checked);
  } catch (error) {
    if (unavailable(error, 404) || unavailable(error, 409) ||
        (error instanceof ApiError && error.status === 409 && error.code === "detour_branch_paused")) return null;
    throw error;
  }
}

export async function quoteJointDetourCap(id: number, owner: TripPassOwner, signal: AbortSignal, scope: JointDetourCapScope) {
  const checked = checkedScope(scope);
  return checkedOffer(await send(capPath(id) + "/quote", owner, signal, checked), checked);
}

export async function acceptJointDetourCap(
  id: number, owner: TripPassOwner, signal: AbortSignal, scope: JointDetourCapScope, expected: JointDetourCapReceipt,
) {
  const checked = checkedScope(scope);
  const command = checkedReceipt(expected, checked);
  const { offer_id, maximum_rubles } = command;
  const updated = checkedOffer(await send(capPath(id) + "/accept", owner, signal, { ...checked, offer_id, maximum_rubles }), checked);
  if (!sameJointDetourCap(updated, command) || !updated.passenger_confirmed) throw new Error("invalid joint detour cap consent");
  return updated;
}

export async function confirmJointDetourCap(
  id: number, owner: TripPassOwner, signal: AbortSignal, scope: JointDetourCapScope, expected: JointDetourCapReceipt,
) {
  const checked = checkedScope(scope);
  const command = checkedReceipt(expected, checked);
  const { offer_id, maximum_rubles } = command;
  const reply = await send(capPath(id) + "/confirm", owner, signal, { ...checked, offer_id, maximum_rubles });
  return exactReceipt(reply, checked, command);
}

export async function readJointDetourCapReceipt(
  id: number, owner: TripPassOwner, signal: AbortSignal, scope: JointDetourCapScope, expected: JointDetourCapReceipt,
) {
  const checked = checkedScope(scope);
  const command = checkedReceipt(expected, checked);
  try {
    const reply = await apiCommand<unknown>(`${capPath(id)}/receipts/${encodeURIComponent(command.offer_id)}`, owner,
      { method: "GET", signal });
    return exactReceipt(reply, checked, command);
  } catch (error) {
    if (unavailable(error, 404)) return null;
    throw error;
  }
}
