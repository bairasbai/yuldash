import { editDriverAcceptPending, type DriverAcceptPending } from "./sessionRecord";

export type { DriverAcceptPending };

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const OFFER_DIGEST = /^[0-9a-f]{64}$/;

export function validDriverAcceptPending(item: unknown): item is DriverAcceptPending {
  if (!item || typeof item !== "object") return false;
  const { attempt, orderId, deadline, offerRevision, writeProtocol, offerProof } = item as Partial<DriverAcceptPending>;
  const hasProtocol = Object.prototype.hasOwnProperty.call(item, "writeProtocol");
  const hasProof = Object.prototype.hasOwnProperty.call(item, "offerProof");
  const legacy = !hasProtocol && !hasProof && writeProtocol === undefined && offerProof === undefined;
  const protectedV3 = hasProtocol && hasProof &&
    writeProtocol === "v3" && typeof offerProof === "string" && OFFER_DIGEST.test(offerProof);
  return typeof attempt === "string" && UUID_V4.test(attempt) &&
    typeof orderId === "number" && Number.isInteger(orderId) && orderId > 0 && orderId <= 2_147_483_647 &&
    typeof deadline === "string" && deadline.length > 0 && deadline.length <= 40 &&
    typeof offerRevision === "string" && OFFER_DIGEST.test(offerRevision) && (legacy || protectedV3);
}

// No timer-based release. A missing reply is not evidence that the write failed.
export function readDriverAcceptPending(generation: string): Promise<DriverAcceptPending | null> {
  return editDriverAcceptPending(generation, validDriverAcceptPending, current => ({ result: current }));
}

export function reserveDriverAccept(generation: string, item: DriverAcceptPending): Promise<boolean> {
  if (!validDriverAcceptPending(item)) return Promise.reject(new Error("Invalid pending taxi Accept"));
  const { attempt, orderId, deadline, offerRevision } = item;
  // Preserve only the original version and proof, never a token or details from another offer.
  const binding = { attempt, orderId, deadline, offerRevision };
  const minimal: DriverAcceptPending = item.writeProtocol === "v3"
    ? { ...binding, writeProtocol: item.writeProtocol, offerProof: item.offerProof }
    : binding;
  return editDriverAcceptPending(generation, validDriverAcceptPending, current => current
    ? { result: false } : { result: true, next: minimal });
}

/** The caller has a decisive result for this exact attempt. */
export function releaseDriverAccept(generation: string, attempt: string): Promise<boolean> {
  return editDriverAcceptPending(generation, validDriverAcceptPending, current => current?.attempt === attempt
    ? { result: true, next: null } : { result: false });
}
