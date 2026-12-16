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
  cap_mode?: unknown;
  joint_cap_enabled?: unknown;
  driver_refusal_enabled?: unknown;
  shortfall_cancel_available?: unknown;
  shortfall_cover_consent_enabled?: unknown;
  shortfall_junction_preview_enabled?: unknown;
  shortfall_junction_sides?: unknown;
  contributions?: unknown;
}

export type FixedDetourShare = { kind: DetourKind | "both"; rubles: number };

function isDetourAmount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= 2_147_483_647;
}

function nonBlank(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

export function validDetourProposalId(value: unknown): value is string {
  return nonBlank(value) && [...value].length <= 40;
}

export function validDetourProposalVersion(value: unknown): value is number {
  return isDetourAmount(value) && value > 0;
}

function currentDetourAgreement(agreement: DetourAgreement | undefined): boolean {
  return validDetourProposalId(agreement?.proposal_id) && validDetourProposalVersion(agreement?.proposal_version) &&
    nonBlank(agreement?.fallback) && nonBlank(agreement?.confirmed_at);
}

/** An explicit contributions array keeps the private read available before a share is fixed. */
export function fixedDetourShares(state: BookingDetourState | null | undefined): FixedDetourShare[] | undefined {
  if (!state || !Array.isArray(state.contributions)) return undefined;
  const currentSides = detourKinds.filter(side => currentDetourAgreement(state.agreements?.[side]));
  const shares: FixedDetourShare[] = [];
  for (const row of state.contributions as unknown[]) {
    if (!row || typeof row !== "object") continue;
    const { sides, minimum_status, split_available, share_rubles, maximum_rubles } = row as Record<string, unknown>;
    if (!Array.isArray(sides) || minimum_status !== "met" || split_available !== true ||
        !isDetourAmount(share_rubles) || !isDetourAmount(maximum_rubles) || share_rubles > maximum_rubles) continue;
    const agreed = currentSides.filter(side => sides.includes(side));
    if (!agreed.length || agreed.length !== sides.length) continue;
    const kind = agreed.length === 2 ? "both" : agreed[0];
    if (shares.some(share => share.kind === kind || share.kind === "both" || kind === "both")) return [];
    shares.push({ kind, rubles: share_rubles });
  }
  return shares;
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

export type DetourCapMode = "off" | "required" | "unavailable";

export function detourCapMode(state: BookingDetourState): DetourCapMode {
  if (state.cap_mode === undefined) return "off";
  return state.cap_mode === "required" ? "required" : "unavailable";
}

export interface DetourCapScope {
  proposal_id: string;
  base_version: number;
}

export interface DetourCapAnswer {
  cap_offer_id: string;
  cap_maximum_rubles: number;
}

export interface DetourCapValue {
  offer_id: string;
  maximum_rubles: number;
}

interface DetourCapAmount extends DetourCapValue {
  proposal_version: number;
}

export interface DetourCapOfferDetails {
  expiresAt: number;
  passenger_confirmed: boolean;
  may_decrease?: true;
}

export interface DetourCapOffer extends DetourCapAmount, DetourCapOfferDetails {}

interface DetourCapReceipt extends DetourCapAmount {
  kind: DetourKind;
}

export function parseDetourCapValue(value: unknown): DetourCapValue {
  const fields = value as Partial<DetourCapValue> | null;
  if (!fields || typeof fields.offer_id !== "string" || !/^[A-Za-z0-9_-]{24}$/.test(fields.offer_id)
      || !isDetourAmount(fields.maximum_rubles)) {
    throw new Error("invalid detour cap");
  }
  const { offer_id, maximum_rubles } = fields;
  return { offer_id, maximum_rubles };
}

export function parseDetourCapOfferDetails(
  value: unknown, requireExplicitUtc = false,
): DetourCapOfferDetails {
  const { expires_at, passenger_confirmed, may_decrease } = value as {
    expires_at?: unknown;
    passenger_confirmed?: unknown;
    may_decrease?: unknown;
  };
  if (typeof expires_at !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?(?:Z|\+00:00)?$/.test(expires_at)
      || typeof passenger_confirmed !== "boolean") throw new Error("invalid detour cap offer");
  const explicitUtc = expires_at.endsWith("Z") || expires_at.endsWith("+00:00");
  if (requireExplicitUtc && !explicitUtc) throw new Error("invalid detour cap expiration");
  const iso = explicitUtc ? expires_at : expires_at + "Z";
  const expiresAt = Date.parse(iso);
  if (!Number.isFinite(expiresAt) || new Date(expiresAt).toISOString().slice(0, 19) !== expires_at.slice(0, 19)) {
    throw new Error("invalid detour cap expiration");
  }
  return { expiresAt, passenger_confirmed, ...(may_decrease === true && { may_decrease }) };
}

function capAmount(value: unknown, version: number): DetourCapAmount {
  const amount = parseDetourCapValue(value);
  if ((value as Partial<DetourCapAmount>).proposal_version !== version) throw new Error("invalid detour cap");
  return { ...amount, proposal_version: version };
}

function capOffer(value: unknown, scope: DetourCapScope): DetourCapOffer {
  const amount = capAmount(value, scope.base_version);
  return { ...amount, ...parseDetourCapOfferDetails(value) };
}

function capPath(id: number): string {
  return `/bookings/${id}/meeting-point/detour-cap`;
}

export async function readDetourCap(id: number, owner: TripPassOwner, signal: AbortSignal, scope: DetourCapScope) {
  const query = new URLSearchParams({ proposal_id: scope.proposal_id, base_version: String(scope.base_version) });
  try {
    return capOffer(await apiCommand<unknown>(`${capPath(id)}?${query}`, owner, { method: "GET", signal }), scope);
  } catch (error) {
    if (error instanceof ApiError && error.status === 409 && error.code === "detour_cap_unavailable") return null;
    throw error;
  }
}

export function sameDetourCap(amount: DetourCapAmount, offer: DetourCapAmount): boolean {
  return amount.offer_id === offer.offer_id && amount.maximum_rubles === offer.maximum_rubles
    && amount.proposal_version === offer.proposal_version;
}

export async function quoteDetourCap(id: number, owner: TripPassOwner, signal: AbortSignal, scope: DetourCapScope) {
  const body = JSON.stringify(scope);
  return capOffer(await apiCommand<unknown>(capPath(id) + "/quote", owner,
    { method: "POST", body, signal, oneShot: true }), scope);
}

export async function acceptDetourCap(
  id: number, owner: TripPassOwner, signal: AbortSignal, scope: DetourCapScope, offer: DetourCapOffer,
) {
  const body = JSON.stringify({ ...scope, offer_id: offer.offer_id, maximum_rubles: offer.maximum_rubles });
  const updated = capOffer(await apiCommand<unknown>(capPath(id) + "/accept", owner,
    { method: "POST", body, signal, oneShot: true }), scope);
  if (!sameDetourCap(updated, offer) || !updated.passenger_confirmed) throw new Error("invalid detour cap consent");
  return updated;
}

function capReceipt(value: unknown, version: number, kind: DetourKind, command: DetourCapAnswer): DetourCapReceipt {
  const amount = capAmount(value, version);
  if (amount.offer_id !== command.cap_offer_id || amount.maximum_rubles !== command.cap_maximum_rubles
      || (value as Partial<DetourCapReceipt>).kind !== kind) throw new Error("invalid detour cap receipt");
  return { ...amount, kind };
}

export async function answerDetourCap(
  id: number, owner: TripPassOwner, signal: AbortSignal, scope: DetourCapScope, kind: DetourKind, command: DetourCapAnswer,
): Promise<DetourCapReceipt> {
  const body = JSON.stringify({ ...scope, accept: true, confirm_detour: true, ...command });
  const result = await apiCommand<{ detour_cap?: unknown }>(`/bookings/${id}/meeting-point/answer`, owner,
    { method: "POST", body, signal, oneShot: true });
  return capReceipt(result.detour_cap, scope.base_version, kind, command);
}

export async function readDetourCapReceipt(
  id: number, owner: TripPassOwner, signal: AbortSignal, version: number, kind: DetourKind, command: DetourCapAnswer,
): Promise<DetourCapReceipt | null> {
  try {
    const value = await apiCommand<unknown>(`${capPath(id)}/receipts/${encodeURIComponent(command.cap_offer_id)}`,
      owner, { method: "GET", signal });
    return capReceipt(value, version, kind, command);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404 && error.code === "detour_cap_unavailable") return null;
    throw error;
  }
}

export function isDetourOutcomeUncertain(error: unknown): boolean {
  return !(error instanceof ApiError) || error.status === 0 || error.status === 408 || error.status >= 500;
}
