import { API_BASE, ApiError, apiCommand, apiGet, isAccountSession } from "./client";
import type { ControlCallTerms, TripState } from "./bookings";
import type { TripPassOwner } from "../utils/tripPass";
import {
  acceptCallAttempt, claimCallAttempt, closeCallAttempt, continueCallAttempt, controlCallKey, readCallAttempt,
  readUnresolvedCallEpoch, releaseRefusedAttempt, retireCallAttempt,
  type CallAttemptScope,
} from "../utils/controlCallStore";

export type CallResolution = {
  phase: "ready" | "pending" | "review" | "continuing" | "continued" | "closed" | "changed";
  terms?: ControlCallTerms;
  unreachable?: boolean;
  refusal?: string;
};

type CallAction = "restore" | "confirm" | "continue" | "retry";
const CALL_REFUSALS = new Set([
  "control_call_unavailable", "control_call_contact_unavailable", "control_call_too_early", "no_show_needs_arriving",
]);

export async function readControlCallContact(bookingId: number, epoch: number, owner: TripPassOwner, signal: AbortSignal) {
  if (!isAccountSession(owner)) throw new ApiError(409, "");
  const contact = await apiGet<{ number: string; guardian: boolean }>(
    "/bookings/" + bookingId + "/control-call/contact?epoch=" + epoch,
    { signal, cache: "no-store", _generation: owner.generation },
  );
  if (!isAccountSession(owner) || signal.aborted || typeof contact?.guardian !== "boolean" ||
      typeof contact.number !== "string" || !/^[+]?\d{7,15}$/.test(contact.number)) throw new ApiError(409, "");
  return contact;
}

export function controlCallScope(bookingId: number, epoch: number, owner: TripPassOwner): CallAttemptScope {
  return { origin: new URL(API_BASE, document.baseURI).origin, bookingId, epoch, userId: owner.userId };
}

function invalidatesEpoch(terms: TripState, epoch: number): boolean {
  const current = terms.control_call_epoch;
  const terminal = terms.status === "done" || terms.status === "cancelled";
  return terms.role === "driver" && (current == null ? terminal :
    Number.isSafeInteger(current) && (current > epoch || (terminal && current === epoch)));
}

export async function retireInvalidControlCall(bookingId: number, terms: TripState, owner: TripPassOwner, signal?: AbortSignal) {
  if (signal?.aborted || !isAccountSession(owner) || terms.role !== "driver" ||
      (terms.control_call_epoch == null && terms.status !== "done" && terms.status !== "cancelled")) return;
  const scope = controlCallScope(bookingId, 0, owner);
  const epoch = await readUnresolvedCallEpoch(scope);
  if (!signal?.aborted && isAccountSession(owner) && epoch != null && invalidatesEpoch(terms, epoch)) {
    await retireCallAttempt({ ...scope, epoch });
  }
}

export async function settleControlCall(
  scope: CallAttemptScope,
  owner: TripPassOwner,
  signal: AbortSignal,
  action: CallAction,
  serverReview: boolean,
): Promise<CallResolution> {
  const base = `/bookings/${scope.bookingId}`;
  function checkOwner() {
    if (signal.aborted || scope.userId !== owner.userId || !isAccountSession(owner)) {
      throw new DOMException("Control call session changed", "AbortError");
    }
  }

  async function request<T>(path: string, body?: object): Promise<T> {
    const request = new AbortController();
    const abort = () => request.abort();
    // A stalled network must return control to the driver so they can choose to continue.
    const timer = setTimeout(abort, 10_000);
    signal.addEventListener("abort", abort, { once: true });
    try {
      checkOwner();
      return await apiCommand<T>(`${base}/${path}`, owner, body === undefined
        ? { method: "GET", signal: request.signal }
        : { method: "POST", oneShot: true, signal: request.signal, body: JSON.stringify(body) });
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
    }
  }

  async function accepted(terms: ControlCallTerms): Promise<CallResolution | null> {
    checkOwner();
    // An adjacent tab may have committed explicit continuation during this request.
    if (await acceptCallAttempt(scope) === "continued") return null;
    return { phase: "closed", terms };
  }

  async function run(canAutoReview: boolean): Promise<CallResolution> {
    checkOwner();
    let ordinarySent = false;
    if (action === "confirm" && await claimCallAttempt(scope)) {
      checkOwner();
      ordinarySent = true;
      try {
        const terms = await request<ControlCallTerms>("control-call", { epoch: scope.epoch });
        if (terms.control_call_started && !terms.control_call_review_pending &&
            (terms.control_call_epoch == null || terms.control_call_epoch === scope.epoch)) {
          const result = await accepted(terms);
          if (result) return result;
        }
      } catch (cause) {
        checkOwner();
        if (cause instanceof ApiError && cause.code === "control_call_stale") {
          await retireCallAttempt(scope);
          return { phase: "changed" };
        }
        if (cause instanceof ApiError && (cause.status === 422 || CALL_REFUSALS.has(cause.code))) {
          const previous = await releaseRefusedAttempt(scope);
          if (previous === "attempted") return { phase: "ready", refusal: cause.message };
        }
      }
    }

    if (action === "continue") await continueCallAttempt(scope);
    let saved = await readCallAttempt(scope);
    checkOwner();
    if (!saved && !serverReview) return { phase: "ready" };

    const waiting: CallResolution = {
      phase: saved === "closed" ? "closed" : saved === "continued" ? "continuing" : serverReview ? "review" : "pending",
    };
    try {
      const terms = await request<TripState>("role");
      checkOwner();
      const boardedReview = terms.status === "onboard" && terms.control_call_review_pending;
      if (terms.role !== "driver" || (terms.status !== "confirmed" && !boardedReview) || terms.control_call_epoch !== scope.epoch) {
        if (invalidatesEpoch(terms, scope.epoch)) await retireCallAttempt(scope);
        return { phase: "changed" };
      }
      if (!boardedReview && terms.control_call_started && !terms.control_call_review_pending && saved !== "continued") {
        const result = await accepted(terms);
        if (result) return result;
        saved = "continued";
        waiting.phase = "continuing";
      }
      if (terms.control_call_review_pending && terms.control_call_review_continued) return { phase: "continued" };
      if (terms.control_call_review_pending && saved !== "continued") return { phase: "review" };
      if (saved === "closed") return waiting;
      if (!terms.control_call_required && !terms.control_call_review_pending && !terms.control_call_started) return { phase: "changed" };
      // Without Web Locks an observing tab may be reading while the original POST is in flight.
      // Its automatic restore only reads. The initiating tab and explicit actions can file a review.
      if (saved !== "continued" && !canAutoReview && !ordinarySent && action !== "retry") return waiting;

      const review = await request<{ state: "pending" | "resolved"; continued: boolean }>("control-call/reconciliation", {
        epoch: scope.epoch, continued: saved === "continued",
      });
      checkOwner();
      if (!review || typeof review.continued !== "boolean" || (review.state !== "pending" && review.state !== "resolved")) {
        return { ...waiting, unreachable: true };
      }
      if (review.state === "pending") return { phase: review.continued ? "continued" : "review" };

      // A review can resolve through a concurrent accepted call or without any accepted call.
      const current = await request<TripState>("role");
      checkOwner();
      if (current.role !== "driver") return { phase: "changed" };
      if (current.role === "driver" && current.status === "confirmed" &&
          current.control_call_epoch === scope.epoch && current.control_call_started &&
          !current.control_call_review_pending) {
        await closeCallAttempt(scope);
        return { phase: "closed", terms: current };
      }
      await retireCallAttempt(scope);
      return { phase: "closed" };
    } catch {
      checkOwner();
      return { ...waiting, unreachable: true };
    }
  }

  const locks = navigator.locks;
  return locks ? await locks.request(`yuldash-control-call:${controlCallKey(scope)}`, { signal }, () => run(true)) : run(false);
}
