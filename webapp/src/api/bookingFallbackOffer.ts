import type { DetourKind } from "./bookingDetour";
import { ApiError, apiCommand } from "./client";
import type { TripPassOwner } from "../utils/tripPass";

type Decision = "accept" | "decline" | "withdraw";
type Role = "driver" | "passenger";

interface AgreementRef {
  kind: DetourKind;
  agreement_id: string;
  agreement_version: number;
}

type Target = AgreementRef & { fallback: string };
type OfferRef = AgreementRef & { offer_id: string };
type PendingOffer = OfferRef & { fallback: string; revision: number };

export interface FallbackOfferState {
  revision: number;
  can_propose: boolean;
  targets: Target[];
  pending: PendingOffer | null;
  can_accept: boolean;
}

interface Receipt {
  offer_id: string;
  revision: number;
  decision?: Decision;
}

export type FallbackOfferCommand =
  | { path: ""; body: OfferRef & { expected_revision: number } }
  | { path: "/answer"; body: OfferRef & { revision: number; decision: Decision } };

const offerPath = (bookingId: number) => `/bookings/${bookingId}/detour/fallback-offer`;

export async function readFallbackOffers(bookingId: number, owner: TripPassOwner, signal: AbortSignal) {
  try {
    return await apiCommand<FallbackOfferState>(offerPath(bookingId), owner, { method: "GET", signal });
  } catch (error) {
    if (error instanceof ApiError &&
      (error.status === 404 || (error.status === 409 && error.code === "detour_fallback_stage"))) return null;
    throw error;
  }
}

export async function readFallbackOfferReceipt(bookingId: number, owner: TripPassOwner, signal: AbortSignal, offerId: string) {
  const { receipt } = await apiCommand<{ receipt: Receipt | null }>(
    `${offerPath(bookingId)}?offer_id=${encodeURIComponent(offerId)}`, owner, { method: "GET", signal },
  );
  return receipt;
}

export function sendFallbackOffer(
  bookingId: number, owner: TripPassOwner, signal: AbortSignal, command: FallbackOfferCommand, canSend: () => boolean,
) {
  return apiCommand<Receipt>(offerPath(bookingId) + command.path, owner, {
    method: "POST", signal, oneShot: true, body: JSON.stringify(command.body),
    allowAttempt: async () => canSend() && !signal.aborted,
  });
}

export function proposeFallbackOffer(target: Target, revision: number): FallbackOfferCommand {
  const { kind, agreement_id, agreement_version } = target;
  return { path: "", body: { offer_id: crypto.randomUUID(), kind, agreement_id, agreement_version, expected_revision: revision } };
}

export function answerFallbackOffer(offer: PendingOffer, decision: Decision): FallbackOfferCommand {
  const { kind, agreement_id, agreement_version, offer_id, revision } = offer;
  return { path: "/answer", body: { offer_id, kind, agreement_id, agreement_version, revision, decision } };
}

const sameAgreement = (a: AgreementRef, b: AgreementRef) =>
  a.kind === b.kind && a.agreement_id === b.agreement_id && a.agreement_version === b.agreement_version;

export function matchesFallbackReceipt(command: FallbackOfferCommand, receipt: Receipt | null): receipt is Receipt {
  return receipt !== null && receipt.offer_id === command.body.offer_id &&
    receipt.revision === (command.path === "" ? command.body.expected_revision + 1 : command.body.revision);
}

export function mayRepeatFallbackOffer(
  role: Role, command: FallbackOfferCommand, receipt: Receipt | null, fresh: FallbackOfferState | null,
): boolean {
  if (!fresh) return false;
  const body = command.body;
  if (command.path === "") {
    return receipt === null && role === "driver" && !fresh.pending && fresh.can_propose &&
      fresh.revision === command.body.expected_revision && fresh.targets.some(target => sameAgreement(target, body));
  }
  if (!matchesFallbackReceipt(command, receipt) || receipt.decision) return false;
  const pending = fresh.pending;
  const decision = command.body.decision;
  return pending !== null && pending.offer_id === body.offer_id && pending.revision === command.body.revision &&
    sameAgreement(pending, body) &&
    (role === "driver" ? decision === "withdraw" : decision === "decline" || (decision === "accept" && fresh.can_accept));
}
