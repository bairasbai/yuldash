import { fetchBookingDetour, fixedDetourShares, type FixedDetourShare } from "../api/bookingDetour";
import {
  jointDetourCapScope, readJointDetourCap, readJointDetourCapReceipt, sameJointDetourCap,
  type JointDetourCapReceipt, type JointDetourCapScope, type JointDetourCapState,
} from "../api/jointDetourCap";
import type { TripPassOwner } from "./tripPass";

export type JointDetourRole = "passenger" | "driver";
export type JointDetourCommand =
  | { kind: "quote"; scope: JointDetourCapScope }
  | { kind: "accept" | "confirm"; scope: JointDetourCapScope; receipt: JointDetourCapReceipt };
export type JointDetourSnapshot = { scope: JointDetourCapScope; state: JointDetourCapState };
export type JointDetourReadback = {
  snapshot?: JointDetourSnapshot;
  shares?: FixedDetourShare[];
  outcome?: "saved" | "repeat" | "closed";
};

export function sameJointScope(first: JointDetourCapScope, second: JointDetourCapScope): boolean {
  return first.pickup_proposal_id === second.pickup_proposal_id && first.dropoff_proposal_id === second.dropoff_proposal_id &&
    first.pickup_proposal_version === second.pickup_proposal_version && first.dropoff_proposal_version === second.dropoff_proposal_version;
}

export function jointDetourAction(
  role: JointDetourRole, scope: JointDetourCapScope, current: JointDetourCapState, now: number,
): JointDetourCommand | undefined {
  if (current.state === "available" && role === "passenger") return { kind: "quote", scope };
  if (current.state !== "offered" || current.offer.branch_paused || current.offer.expiresAt <= now ||
      current.offer.passenger_confirmed !== (role === "driver")) return;
  const { offer_id, maximum_rubles, pickup_proposal_version, dropoff_proposal_version } = current.offer;
  return {
    kind: role === "driver" ? "confirm" : "accept", scope,
    receipt: { offer_id, maximum_rubles, pickup_proposal_version, dropoff_proposal_version },
  };
}

/** Call only after a successful fresh read. A network error says nothing about the earlier write. */
export function jointDetourOutcome(
  command: JointDetourCommand,
  scope: JointDetourCapScope,
  current: JointDetourCapState,
  now: number,
): "saved" | "repeat" | "closed" {
  if (!sameJointScope(command.scope, scope)) return "closed";
  if (command.kind === "quote") {
    if (current.state === "offered" || current.state === "confirmed") return "saved";
    return current.state === "available" ? "repeat" : "closed";
  }
  if (current.state === "confirmed") return sameJointDetourCap(current.receipt, command.receipt) ? "saved" : "closed";
  if (current.state !== "offered" || !sameJointDetourCap(current.offer, command.receipt)) return "closed";
  if (command.kind === "accept" && current.offer.passenger_confirmed) return "saved";
  if (current.offer.branch_paused || current.offer.expiresAt <= now ||
      (command.kind === "confirm" && !current.offer.passenger_confirmed)) return "closed";
  return "repeat";
}

export async function readJointDetourAction(
  id: number, owner: TripPassOwner, canCheckCurrent: boolean, signal: AbortSignal, command?: JointDetourCommand,
): Promise<JointDetourReadback> {
  const readReceipt = () => command && command.kind !== "quote"
    ? readJointDetourCapReceipt(id, owner, signal, command.scope, command.receipt)
    : null;
  if (await readReceipt()) return { outcome: "saved" };
  if (!canCheckCurrent) return {};
  const booking = await fetchBookingDetour(id, owner, signal);
  const scope = booking && jointDetourCapScope(booking);
  const state = scope && await readJointDetourCap(id, owner, signal, scope);
  const snapshot = scope && state ? { scope, state } : undefined;
  const shares = fixedDetourShares(booking);
  const outcome = command && (snapshot
    ? jointDetourOutcome(command, snapshot.scope, snapshot.state, Date.now())
    : "closed");
  // A receipt may have been committed as the current scope changed.
  if (outcome === "closed" && await readReceipt()) return { outcome: "saved" };
  return { snapshot, outcome, ...(shares === undefined ? {} : { shares }) };
}
