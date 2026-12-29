import { useEffect, useLayoutEffect, useMemo, useRef, useSyncExternalStore } from "react";
import { ApiError, apiCommand, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { setPaymentMethod, type InstantOrder, type PaymentMethod } from "../api/instant";
import { subscribeSessionChanges } from "./sessionCredentials";

type Owner = { generation: string; userId: number };
type Change = {
  owner: Owner;
  method: PaymentMethod;
  confirmed: PaymentMethod | null;
  phase: "sending" | "rejected" | "unknown" | "checking" | "confirmed";
  message?: string;
};

const changes = new Map<number, Change>();
const listeners = new Set<() => void>();

function publish(orderId: number, change: Change | undefined) {
  if (change) changes.set(orderId, change);
  else changes.delete(orderId);
  listeners.forEach(listener => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

subscribeSessionChanges(() => {
  for (const [orderId, change] of changes) {
    if (!isAccountSession(change.owner)) publish(orderId, undefined);
  }
});

function paymentMethod(value: unknown): PaymentMethod | null {
  return value === "cash" || value === "sbp" || value === "negotiate" ? value : null;
}

async function readOwnedOrder(orderId: number, owner: Owner, signal?: AbortSignal): Promise<InstantOrder> {
  const order = await apiCommand<InstantOrder>(`/instant/orders/${orderId}`, owner, { method: "GET", signal });
  if (order?.id !== orderId || order.role !== "passenger" ||
      (order.passenger_id != null && order.passenger_id !== owner.userId)) {
    throw new Error("Invalid passenger order for payment change");
  }
  return order;
}

export function useTaxiPaymentChange(orderId: number, reportedOrder: InstantOrder | null) {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const activeOwner = getAccountSession();
  const owner = useMemo(() => activeOwner, [activeOwner?.generation, activeOwner?.userId]);
  const scope = useMemo(() => ({ orderId, generation, userId: owner?.userId }), [orderId, generation, owner?.userId]);
  const mounted = useRef<typeof scope | null>(null);
  const readChange = () => {
    const change = changes.get(orderId);
    return change?.owner.generation === generation && change.owner.userId === scope.userId ? change : undefined;
  };
  const change = useSyncExternalStore(subscribe, readChange);
  const reported = paymentMethod(reportedOrder?.payment_method);
  const canApply = () => mounted.current === scope && generation === getSessionGeneration() &&
    (owner === null || isAccountSession(owner));

  useLayoutEffect(() => {
    mounted.current = scope;
    return () => { mounted.current = null; };
  }, [scope]);

  const settledPhase = change?.phase === "confirmed" || change?.phase === "rejected" ? change.phase : null;
  useEffect(() => {
    const previous = readChange();
    if (!owner || !settledPhase || !previous || !reported || reported === previous.confirmed || !canApply()) return;
    // A background poll may have started before the last write. Use a new read to reconcile it.
    const controller = new AbortController();
    void readOwnedOrder(orderId, owner, controller.signal).then(order => {
      if (controller.signal.aborted || !canApply() || readChange() !== previous) return;
      const actual = paymentMethod(order.payment_method);
      if (actual && actual !== previous.confirmed) {
        publish(orderId, { ...previous, confirmed: actual });
      }
    }).catch(() => {
      // Keep the last confirmed method when the follow-up read fails.
    });
    return () => controller.abort();
  }, [orderId, owner, reported, reportedOrder, scope, settledPhase]);

  async function choose(method: PaymentMethod): Promise<boolean> {
    if (!orderId || !owner || !canApply()) return false;
    const previous = readChange();
    if (previous && ["sending", "unknown", "checking"].includes(previous.phase)) return false;
    let sending: Change = { owner, method, confirmed: previous?.confirmed ?? reported, phase: "sending" };
    publish(orderId, sending);
    const current = () => readChange() === sending && isAccountSession(owner);
    let sent = false;
    try {
      const order = await readOwnedOrder(orderId, owner);
      if (!current()) return false;
      if (!canApply()) {
        publish(orderId, previous);
        return false;
      }
      const actual = paymentMethod(order.payment_method);
      const confirmed = actual ?? previous?.confirmed ?? reported;
      if (order.status === "done" || order.status === "cancelled" || order.status === "expired") {
        publish(orderId, { ...sending, confirmed, phase: "rejected" });
        return false;
      }
      if (actual !== method) {
        sending = { ...sending, confirmed };
        publish(orderId, sending);
        const result = await setPaymentMethod(orderId, method, owner, () => {
          if (!current() || !canApply()) throw new DOMException("Payment scope changed", "AbortError");
          sent = true;
        });
        if (!current()) return false;
        if (result?.payment_method !== method) {
          publish(orderId, { ...sending, phase: "unknown" });
          return false;
        }
      }
      publish(orderId, { ...sending, confirmed: method, phase: "confirmed" });
      return canApply();
    } catch (error) {
      if (!current()) return false;
      if (!sent && !canApply()) {
        publish(orderId, previous);
        return false;
      }
      const denied = error instanceof ApiError && [400, 401, 403, 404, 409, 422].includes(error.status);
      publish(orderId, { ...sending, phase: !sent || denied ? "rejected" : "unknown",
        message: denied ? error.message : undefined });
      return false;
    }
  }

  async function verify(): Promise<boolean> {
    const previous = readChange();
    if (!orderId || !owner || !canApply() || previous?.phase !== "unknown") return false;
    const checking: Change = { ...previous, phase: "checking" };
    publish(orderId, checking);
    const current = () => readChange() === checking && isAccountSession(owner);
    try {
      const order = await readOwnedOrder(orderId, owner);
      if (!current()) return false;
      if (order.payment_method === checking.method) {
        publish(orderId, { ...checking, confirmed: checking.method, phase: "confirmed" });
        return canApply();
      }
    } catch {
      // A failed read leaves the result of the write unknown.
    }
    if (current()) publish(orderId, previous);
    return false;
  }

  const uncertain = change?.phase === "unknown" || change?.phase === "checking";
  return {
    current: uncertain ? null : change?.confirmed ?? reported,
    sending: change?.phase === "sending" ? change.method : null,
    checking: change?.phase === "checking",
    uncertain,
    rejected: change?.phase === "rejected",
    message: change?.message,
    canApply,
    choose,
    verify,
  };
}
