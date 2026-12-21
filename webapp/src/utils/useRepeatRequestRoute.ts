import { useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useLocation } from "react-router-dom";
import { getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { repeatRequestRoute } from "./repeatRequestRoute";
import { subscribeSessionChanges } from "./sessionCredentials";

type Target = { key: string; marker: string; generation: string; userId: number };
export type RepeatedRequest = { from: string; to: string; isCurrent: () => boolean };

export function useRepeatRequestRoute(): RepeatedRequest | undefined {
  const { key, state } = useLocation();
  const { status, user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const marker = typeof state?.repeatRequestMarker === "string" ? state.repeatRequestMarker : null;
  const userId = status === "authed" ? user?.id : undefined;
  const target = useMemo(() => marker && userId != null ? { key, marker, generation, userId } : null,
    [key, marker, generation, userId]);
  const mounted = useRef<Target | null>(null);
  const [draft, setDraft] = useState<{ target: Target; route: RepeatedRequest }>();

  useLayoutEffect(() => {
    mounted.current = target;
    if (target) {
      const owner = getAccountSession();
      if (owner && owner.userId === target.userId && owner.generation === target.generation && isAccountSession(owner)) {
        const route = repeatRequestRoute.consume(target.marker, owner);
        // StrictMode repeats layout setup. A consumed marker leaves the committed draft intact.
        if (route) setDraft({
          target,
          route: { ...route, isCurrent: () => mounted.current === target && isAccountSession(owner) },
        });
      }
    }
    return () => { mounted.current = null; };
  }, [target]);

  return draft && draft.target === target ? draft.route : undefined;
}
