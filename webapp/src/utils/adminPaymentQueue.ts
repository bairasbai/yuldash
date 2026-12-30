import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { AdminDebt, AdminQueueWriteOptions, PaymentsSummary, PendingPayment } from "../api/admin";
import { ApiError, getSessionGeneration } from "../api/client";
import { taxiRequest } from "./taxiRequest";

type ReadState<T> = { phase: "loading" | "error" } | { phase: "ready"; data: T };
type IsLive = () => boolean;

export function useAdminQueueLifetime(generation: string) {
  const scope = useRef<AbortController | null>(null);
  const revoked = useRef(false);
  const [denied, setDenied] = useState(false);

  useLayoutEffect(() => {
    const requestScope = new AbortController();
    if (!revoked.current) scope.current = requestScope;
    return () => {
      if (scope.current === requestScope) scope.current = null;
      requestScope.abort();
    };
  }, []);

  const isLive = useCallback(
    () => scope.current !== null && generation === getSessionGeneration(),
    [generation],
  );
  const getSignal = useCallback(() => scope.current?.signal, []);
  const denyIfForbidden = useCallback((error: unknown) => {
    if (!(error instanceof ApiError) || error.status !== 403) return false;
    if (isLive()) {
      const requestScope = scope.current;
      revoked.current = true;
      scope.current = null;
      requestScope?.abort();
      setDenied(true);
    }
    return true;
  }, [isLive]);

  return { denied, isLive, getSignal, denyIfForbidden };
}

type AdminQueueLifetime = ReturnType<typeof useAdminQueueLifetime>;

export function useAdminQueueRead<T>(
  { isLive, getSignal, denyIfForbidden }: AdminQueueLifetime,
  read: (signal: AbortSignal) => Promise<T>,
  valid: (value: T) => boolean,
) {
  const [state, setState] = useState<ReadState<T>>({ phase: "loading" });
  const active = useRef<AbortController | null>(null);
  const currentSnapshot = useRef<ReadState<T> | null>(null);

  const reload = useCallback(async () => {
    const scopeSignal = getSignal();
    if (!isLive() || !scopeSignal) return;

    currentSnapshot.current = null;
    active.current?.abort();
    const request = new AbortController();
    active.current = request;
    const abort = () => request.abort();
    scopeSignal.addEventListener("abort", abort, { once: true });
    const isCurrent = () => isLive() && active.current === request && !request.signal.aborted;
    setState({ phase: "loading" });

    try {
      const data = await taxiRequest(read, request.signal);
      if (!isCurrent()) return;
      const snapshot: ReadState<T> = valid(data) ? { phase: "ready", data } : { phase: "error" };
      if (snapshot.phase === "ready") currentSnapshot.current = snapshot;
      setState(snapshot);
    } catch (error) {
      if (isCurrent() && !denyIfForbidden(error)) setState({ phase: "error" });
    } finally {
      scopeSignal.removeEventListener("abort", abort);
    }
  }, [isLive, getSignal, denyIfForbidden, read, valid]);

  useEffect(() => {
    void reload();
    return () => { active.current?.abort(); };
  }, [reload]);

  return {
    state,
    reload,
    isCurrent: () => isLive() && currentSnapshot.current === state,
  };
}

export function sendAdminQueueAction<T>(
  lifetime: AdminQueueLifetime,
  isCurrent: IsLive,
  send: (options: AdminQueueWriteOptions) => Promise<T>,
): Promise<T> {
  const scopeSignal = lifetime.getSignal();
  if (!scopeSignal || !isCurrent()) return Promise.reject(new Error("Admin queue snapshot changed"));
  return taxiRequest(signal => send({
    signal,
    beforePost: () => {
      if (signal.aborted || !isCurrent()) throw new Error("Admin queue snapshot changed");
    },
  }), scopeSignal);
}

export function shouldRecheckAdminAction(error: unknown) {
  return !(error instanceof ApiError)
    || [0, 401, 404, 408, 409, 429].includes(error.status) || error.status >= 500;
}

export function useAdminDebtActions(lifetime: AdminQueueLifetime) {
  const { isLive } = lifetime;
  const active = useRef(new Set<number>());
  const [pending, setPending] = useState<ReadonlySet<number>>(() => new Set());

  function begin(driverId: number): boolean {
    if (!isLive() || active.current.has(driverId)) return false;
    active.current.add(driverId);
    setPending(new Set(active.current));
    return true;
  }

  function finish(driverId: number) {
    active.current.delete(driverId);
    if (isLive()) setPending(new Set(active.current));
  }

  return { lifetime, pending, begin, finish };
}

export type AdminDebtActions = ReturnType<typeof useAdminDebtActions>;

function isId(value: number) {
  return Number.isSafeInteger(value) && value > 0;
}

function isOptionalText(value: unknown) {
  return value == null || typeof value === "string";
}

export function isAdminDebtList(rows: AdminDebt[]) {
  return Array.isArray(rows) && rows.every(row => row
    && isId(row.debt_id) && isId(row.driver_id) && Number.isSafeInteger(row.amount_kop) && row.amount_kop > 0
    && isOptionalText(row.driver_name) && isOptionalText(row.driver_phone)
    && Array.isArray(row.weeks) && row.weeks.every((week: unknown) => typeof week === "string"));
}

export function isPendingPaymentList(rows: PendingPayment[]) {
  return Array.isArray(rows) && rows.every(row => row
    && isId(row.payment_id) && Number.isFinite(row.amount) && typeof row.purpose === "string"
    && isOptionalText(row.note) && isOptionalText(row.payer_name) && isOptionalText(row.payer_phone)
    && typeof row.created_at === "string");
}

export function isPaymentsSummary(summary: PaymentsSummary) {
  return !!summary && [summary.donate, summary.boost, summary.support].every(group =>
    group && Number.isFinite(group.count) && Number.isFinite(group.sum_rub));
}
