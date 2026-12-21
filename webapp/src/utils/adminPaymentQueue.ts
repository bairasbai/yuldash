import { useCallback, useEffect, useRef, useState } from "react";
import type { AdminDebt, PaymentsSummary, PendingPayment } from "../api/admin";
import { getSessionGeneration } from "../api/client";

type ReadState<T> = { phase: "loading" | "error" } | { phase: "ready"; data: T };
type IsLive = () => boolean;

export function useAdminQueueLifetime(generation: string): IsLive {
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  return useCallback(
    () => mounted.current && generation === getSessionGeneration(),
    [generation],
  );
}

export function useAdminQueueRead<T>(
  isLive: IsLive,
  read: (signal: AbortSignal) => Promise<T>,
  valid: (value: T) => boolean,
) {
  const [state, setState] = useState<ReadState<T>>({ phase: "loading" });
  const active = useRef<AbortController | null>(null);

  const reload = useCallback(() => {
    if (!isLive()) return;

    active.current?.abort();
    const request = new AbortController();
    active.current = request;
    const isCurrent = () => isLive() && active.current === request && !request.signal.aborted;
    setState({ phase: "loading" });

    async function run() {
      try {
        const data = await read(request.signal);
        if (isCurrent()) setState(valid(data) ? { phase: "ready", data } : { phase: "error" });
      } catch {
        if (isCurrent()) setState({ phase: "error" });
      }
    }

    void run();
  }, [isLive, read, valid]);

  useEffect(() => {
    reload();
    return () => { active.current?.abort(); };
  }, [reload]);

  return { state, reload };
}

export function useAdminDebtActions(isLive: IsLive) {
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

  return { isLive, pending, begin, finish };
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
    && isId(row.debt_id) && isId(row.driver_id) && Number.isFinite(row.amount_kop)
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
