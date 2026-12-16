import { useCallback, useEffect, useRef, useState } from "react";
import { getAccountSession } from "../api/client";
import { isDetourOutcomeUncertain, type FixedDetourShare } from "../api/bookingDetour";
import { acceptJointDetourCap, confirmJointDetourCap, quoteJointDetourCap } from "../api/jointDetourCap";
import {
  readJointDetourAction, type JointDetourCommand, type JointDetourRole, type JointDetourReadback, type JointDetourSnapshot,
} from "./jointDetourCapCommand";
import {
  claimJointPending, clearJointPending, jointPendingOwner, jointPendingOwnerActive,
  JOINT_DETOUR_REQUEST_MS, readJointPending, releaseJointPending,
  type JointDetourPending, type JointPendingOwner,
} from "./jointDetourCapPending";
import { useVisibleInterval } from "./useVisibleInterval";

type View = {
  snapshot?: JointDetourSnapshot;
  shares?: FixedDetourShare[];
  saved?: boolean;
  pending?: JointDetourPending;
  canRepeat?: boolean;
  failed?: boolean;
};

function failedRead(previous: View | undefined, error: unknown): View {
  return {
    ...previous,
    shares: previous?.shares !== undefined && isDetourOutcomeUncertain(error) ? [] : undefined,
    canRepeat: false,
    failed: true,
  };
}

async function showResult(
  owner: JointPendingOwner, result: JointDetourReadback, pending?: JointDetourPending, ownAttempt = false,
): Promise<View> {
  const { outcome, snapshot, shares } = result;
  if (!pending) return { snapshot, shares };
  const free = ownAttempt || pending.lockedUntil <= Date.now();
  if (outcome === "saved" || (outcome === "closed" && free)) {
    await clearJointPending(owner, pending);
    return { snapshot, shares, saved: !snapshot && outcome === "saved" };
  }
  return { snapshot, shares, pending, canRepeat: free && outcome === "repeat" };
}

async function submit(owner: JointPendingOwner, command: JointDetourCommand, signal: AbortSignal): Promise<JointDetourSnapshot> {
  const { bookingId } = owner;
  const scope = command.scope;
  if (command.kind === "quote") {
    const offer = await quoteJointDetourCap(bookingId, owner, signal, scope);
    return { scope, state: { state: "offered", offer } };
  }
  if (command.kind === "accept") {
    const offer = await acceptJointDetourCap(bookingId, owner, signal, scope, command.receipt);
    return { scope, state: { state: "offered", offer } };
  }
  const receipt = await confirmJointDetourCap(bookingId, owner, signal, scope, command.receipt);
  return { scope, state: { state: "confirmed", receipt } };
}

export function useJointDetourCap(
  bookingId: number, role: JointDetourRole, canCheckCurrent: boolean, revision: string, checkFixedShares: boolean,
) {
  const [owner] = useState(() => {
    const account = getAccountSession();
    return account && jointPendingOwner(account, bookingId, role);
  });
  const [loaded, setLoaded] = useState<{ revision: string; view: View }>();
  const [busy, setBusy] = useState(false);
  const operation = useRef<{ controller: AbortController; write: boolean }>();
  const stamp = JSON.stringify([revision, canCheckCurrent, checkFixedShares]);
  const currentStamp = useRef(stamp);
  currentStamp.current = stamp;

  const run = useCallback(async (
    write: boolean, quiet: boolean,
    work: (owner: JointPendingOwner, signal: AbortSignal, current: () => boolean) => Promise<void>,
  ) => {
    if (!owner || !jointPendingOwnerActive(owner) || (operation.current && (operation.current.write || !write))) return;
    operation.current?.controller.abort();
    const controller = new AbortController();
    const running = { controller, write };
    operation.current = running;
    if (!quiet) setBusy(true);
    const current = () => currentStamp.current === stamp && operation.current === running && jointPendingOwnerActive(owner);
    // A tab that loses the response must release its lease before another tab can claim a retry.
    const timeout = window.setTimeout(() => controller.abort(), JOINT_DETOUR_REQUEST_MS);
    try {
      await work(owner, controller.signal, current);
    } catch (error) {
      if (current()) setLoaded(previous => ({
        revision: stamp, view: failedRead(previous?.revision === stamp ? previous.view : undefined, error),
      }));
    } finally {
      window.clearTimeout(timeout);
      if (operation.current === running) {
        if (current()) setBusy(false);
        operation.current = undefined;
      }
    }
  }, [owner, stamp]);

  const refresh = useCallback((quiet = false) => run(false, quiet, async (actor, signal, current) => {
    const pending = await readJointPending(actor);
    if (!current()) return;
    try {
      const result = await readJointDetourAction(bookingId, actor, canCheckCurrent, signal, pending?.command);
      if (!current()) return;
      const view = await showResult(actor, result, pending);
      if (current()) setLoaded({ revision: stamp, view });
    } catch (error) {
      if (current()) setLoaded(previous => ({ revision: stamp, view: {
        ...failedRead(previous?.revision === stamp ? previous.view : undefined, error), pending,
      } }));
    }
  }), [bookingId, canCheckCurrent, run, stamp]);

  useEffect(() => {
    setBusy(false);
    void refresh();
    return () => {
      operation.current?.controller.abort();
      operation.current = undefined;
    };
  }, [refresh]);

  const view = owner && jointPendingOwnerActive(owner) && loaded?.revision === stamp ? loaded.view : undefined;
  useVisibleInterval(10_000, () => void refresh(true), Boolean(view?.snapshot || view?.pending || (checkFixedShares && view?.shares !== undefined)));

  function send(command: JointDetourCommand, retry?: JointDetourPending) {
    if (!canCheckCurrent) return;
    void run(true, false, async (actor, signal, current) => {
      async function occupied() {
        const pending = await readJointPending(actor);
        if (current()) setLoaded({ revision: stamp, view: { pending } });
      }
      async function attempt() {
        if (!current() || signal.aborted) return;
        const claimed = await claimJointPending(actor, command, retry);
        if (!claimed) {
          await occupied();
          return;
        }
        if (current()) setLoaded({ revision: stamp, view: { snapshot: view?.snapshot, pending: claimed } });
        let needsRelease = true;
        let submitted = false;
        try {
          if (!current()) return;
          const verified = await readJointDetourAction(bookingId, actor, canCheckCurrent, signal, claimed.command);
          if (!current()) return;
          if (verified.outcome !== "repeat") {
            const checked = await showResult(actor, verified, claimed, true);
            if (current()) setLoaded({ revision: stamp, view: checked });
            return;
          }
          if (signal.aborted) return;
          submitted = true;
          const snapshot = await submit(actor, claimed.command, signal);
          if (!current()) return;
          await clearJointPending(actor, claimed);
          needsRelease = false;
          if (current()) setLoaded({ revision: stamp, view: { snapshot } });
        } catch {
          if (!current()) return;
          await releaseJointPending(actor, claimed);
          needsRelease = false;
          const pending = { ...claimed, lockedUntil: 0 };
          // The POST may have committed. Reconciliation uses GET only.
          if (!submitted || signal.aborted) {
            if (current()) setLoaded({ revision: stamp, view: { pending, failed: true } });
            return;
          }
          try {
            const result = await readJointDetourAction(bookingId, actor, canCheckCurrent, signal, claimed.command);
            if (!current()) return;
            const checked = await showResult(actor, result, pending);
            if (current()) setLoaded({ revision: stamp, view: checked });
          } catch {
            if (current()) setLoaded({ revision: stamp, view: { pending, failed: true } });
          }
        } finally {
          if (needsRelease && jointPendingOwnerActive(actor)) {
            // Clearing or reclaiming the row makes release a no-op for this attempt.
            await releaseJointPending(actor, claimed);
          }
        }
      }
      if (navigator.locks) {
        const name = JSON.stringify(["joint-detour-cap", actor.generation, actor.role, actor.bookingId]);
        await navigator.locks.request(name, { ifAvailable: true }, lock => lock ? attempt() : occupied());
      } else {
        await attempt();
      }
    });
  }

  return { view, busy, refresh, send };
}
