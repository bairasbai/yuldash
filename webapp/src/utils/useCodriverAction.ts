import { useCallback, useEffect, useRef, useState } from "react";
import { isAccountSession } from "../api/client";
import type { TripPassOwner } from "../utils/tripPass";

type InvitationAction = (signal: AbortSignal, current: () => boolean) => Promise<void>;

export function useRefreshCodriverWhenVisible(refresh: () => void) {
  useEffect(() => {
    const whenVisible = () => { if (document.visibilityState === "visible") refresh(); };
    whenVisible();
    document.addEventListener("visibilitychange", whenVisible);
    return () => document.removeEventListener("visibilitychange", whenVisible);
  }, [refresh]);
}

export function useCodriverAction(owner: TripPassOwner) {
  const [busy, setBusy] = useState(false);
  const scopeRef = useRef<AbortController | null>(null);
  const { userId, generation } = owner;

  const run = useCallback(async (action: InvitationAction) => {
    const account = { userId, generation };
    if (scopeRef.current || !isAccountSession(account)) return;
    const scope = new AbortController();
    scopeRef.current = scope;
    setBusy(true);
    const current = () => scopeRef.current === scope && !scope.signal.aborted && isAccountSession(account);
    try {
      await action(scope.signal, current);
    } finally {
      if (scopeRef.current === scope) {
        if (current()) setBusy(false);
        scopeRef.current = null;
      }
    }
  }, [generation, userId]);

  const cancel = useCallback(() => {
    scopeRef.current?.abort();
    scopeRef.current = null;
  }, []);
  useEffect(() => cancel, [cancel, generation, userId]);
  return { busy, run };
}
