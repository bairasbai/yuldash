import { useCallback, useLayoutEffect, useRef, useState } from "react";
import {
  matchesRefusal, readRefusalReceipt, readRefusalState, refusalCommandAvailable, refusalIdentity, sameRefusalCommand, sendRefusalCommand,
  type RefusalCommand, type RefusalDecision, type RefusalIdentity, type RefusalReceipt, type RefusalRole, type RefusalState,
} from "../api/driverDetourRefusal";
import { isAccountSession } from "../api/client";
import type { DetourKind } from "../api/bookingDetour";
import {
  readDriverRefusal, rememberDriverRefusal, settleDriverRefusal, type BookingCommandOwner, type SavedDriverRefusal,
} from "./bookingCommandStore";
import { useVisibleInterval } from "./useVisibleInterval";

interface View {
  fresh: RefusalState | null;
  saved?: SavedDriverRefusal;
  receipt?: RefusalReceipt | null;
  outdated?: boolean;
}

function canRetry(command: RefusalCommand, receipt: RefusalReceipt | null | undefined) {
  return command.path === "/answer" ? receipt?.decision === null : receipt === null;
}

function finished(command: RefusalCommand, receipt: RefusalReceipt | null | undefined) {
  return Boolean(receipt && (command.path === "" || receipt.decision !== null));
}

export function useDriverDetourRefusal(
  owner: BookingCommandOwner, bookingId: number, role: RefusalRole, scope: string, canCheckCurrent: boolean,
  onChanged: (acceptedKind: DetourKind | undefined, decision: RefusalDecision) => void,
) {
  const lifetime = useRef<AbortController>();
  const inFlight = useRef<AbortSignal>();
  const visibleRefusal = useRef<RefusalIdentity | null>(null);
  const changed = useRef(onChanged);
  changed.current = onChanged;
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [advertised, setAdvertised] = useState(false);
  const [view, setView] = useState<View>({ fresh: null });

  const current = useCallback((signal: AbortSignal) => !signal.aborted && isAccountSession(owner), [owner]);
  const liveState = useCallback((signal: AbortSignal) => canCheckCurrent
    ? readRefusalState(bookingId, owner, signal, enabled => { if (current(signal)) setAdvertised(enabled); })
    : Promise.resolve(null), [bookingId, canCheckCurrent, current, owner]);

  const publishOutcome = useCallback((receipt: RefusalReceipt, fromOpenScreen: boolean) => {
    const wasVisible = visibleRefusal.current && matchesRefusal(visibleRefusal.current, receipt);
    visibleRefusal.current = null;
    if ((wasVisible || fromOpenScreen) && receipt.decision) {
      changed.current(receipt.decision === "junction" ? receipt.kind : undefined, receipt.decision);
    }
  }, []);

  const refresh = useCallback(async (signal: AbortSignal) => {
    let saved = await readDriverRefusal(owner, bookingId, role);
    if (!current(signal)) return;
    // Keep the recovery entry visible if the following read fails.
    if (saved) setView(previous => ({ ...previous, saved }));
    const fresh = await liveState(signal);
    if (!current(signal)) return;
    const pending = fresh?.pending;
    const samePending = saved && pending && matchesRefusal(saved.identity, pending);
    let receipt = saved && (!samePending || saved.attempt)
      ? await readRefusalReceipt(bookingId, owner, signal, saved.identity) : undefined;
    if (!current(signal)) return;
    let outdated = false;
    if (saved?.attempt) {
      const command = saved.attempt;
      const changedTerms = fresh !== null && !refusalCommandAvailable(role, command, fresh);
      if (changedTerms && !finished(command, receipt)) {
        // The first request may commit between our state and receipt reads.
        receipt = await readRefusalReceipt(bookingId, owner, signal, saved.identity);
      }
      if (!current(signal)) return;
      if (finished(command, receipt) || changedTerms) {
        outdated = command.path === "/answer" && receipt?.decision !== command.body.decision ||
          !finished(command, receipt);
        await settleDriverRefusal(owner, saved);
        if (!current(signal)) return;
        saved = await readDriverRefusal(owner, bookingId, role);
      }
    }
    if (!current(signal)) return;
    if (receipt?.decision) publishOutcome(receipt, false);
    if (pending && !saved?.attempt && !samePending) {
      saved = await rememberDriverRefusal(owner, bookingId, role, pending);
      if (!current(signal)) return;
      if (!saved) saved = await readDriverRefusal(owner, bookingId, role);
    }
    if (!current(signal)) return;
    const resolvedPending = receipt?.decision && pending && matchesRefusal(pending, receipt);
    if (pending && !resolvedPending) visibleRefusal.current = pending;
    const currentReceipt = pending && receipt && !matchesRefusal(pending, receipt) ? undefined : receipt;
    setView({ fresh: resolvedPending ? null : fresh, saved, receipt: currentReceipt, outdated });
  }, [bookingId, current, liveState, owner, publishOutcome, role]);

  const run = useCallback(async (task: (signal: AbortSignal) => Promise<void>) => {
    const signal = lifetime.current?.signal;
    if (!signal || !current(signal) || inFlight.current === signal) return;
    inFlight.current = signal;
    setBusy(true);
    setFailed(false);
    try {
      await task(signal);
    } catch {
      if (current(signal)) {
        setView(previous => ({ fresh: null, saved: previous.saved }));
        setFailed(true);
      }
    } finally {
      if (inFlight.current === signal) inFlight.current = undefined;
      if (current(signal)) setBusy(false);
    }
  }, [current]);

  const check = useCallback(() => run(refresh), [refresh, run]);
  useLayoutEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    setView(previous => ({ fresh: null, saved: previous.saved, receipt: previous.receipt }));
    void check();
    return () => controller.abort();
  }, [check, scope]);

  useVisibleInterval(10000, check, canCheckCurrent || Boolean(view.saved?.attempt));

  function confirm(command: RefusalCommand) {
    if (!canCheckCurrent || failed || !refusalCommandAvailable(role, command, view.fresh)) return;
    const recovery = view.saved?.attempt;
    if (recovery && (!sameRefusalCommand(recovery, command) || !canRetry(command, view.receipt))) return;
    void run(async signal => {
      const fresh = await liveState(signal);
      if (!current(signal)) return;
      if (!refusalCommandAvailable(role, command, fresh)) {
        await refresh(signal);
        if (current(signal)) setView(previous => ({ ...previous, outdated: true }));
        return;
      }
      const identity = refusalIdentity(command);
      const saved = recovery ? await readDriverRefusal(owner, bookingId, role)
        : await rememberDriverRefusal(owner, bookingId, role, identity, command);
      if (!current(signal)) return;
      if (!saved?.attempt || !sameRefusalCommand(saved.attempt, command)) {
        await refresh(signal);
        return;
      }
      setView({ fresh, saved });
      if (recovery) {
        const receipt = await readRefusalReceipt(bookingId, owner, signal, identity);
        if (!current(signal)) return;
        if (!canRetry(command, receipt)) {
          await refresh(signal);
          return;
        }
      }
      const online = () => typeof navigator === "undefined" || navigator.onLine !== false;
      let receipt;
      try {
        receipt = await sendRefusalCommand(bookingId, owner, signal, command, () => current(signal) && online());
      } catch {
        if (current(signal)) await refresh(signal);
        return;
      }
      if (!current(signal)) return;
      await settleDriverRefusal(owner, saved);
      if (!current(signal)) return;
      if (receipt.decision) publishOutcome(receipt, true);
      else visibleRefusal.current = receipt;
      const known = { ...saved, attempt: undefined };
      setView({ fresh: null, saved: known, receipt });
      if (!receipt.decision) {
        try {
          await refresh(signal);
        } catch {
          if (current(signal)) setFailed(true);
        }
      }
    });
  }

  const retry = view.saved?.attempt;
  return {
    view, busy, failed, advertised: canCheckCurrent && advertised, check, confirm,
    retry: retry && canCheckCurrent && canRetry(retry, view.receipt) &&
      refusalCommandAvailable(role, retry, view.fresh) ? retry : undefined,
  };
}
