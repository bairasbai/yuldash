import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, isAccountSession } from "../api/client";
import {
  acceptDetourCap, detourCapMode, fetchBookingDetour, isDetourOutcomeUncertain, quoteDetourCap,
  readDetourCap, readDetourCapReceipt, sameDetourCap,
  type DetourCapOffer, type DetourCapScope, type DetourKind,
} from "../api/bookingDetour";
import { detourCapReductionCopy } from "../i18n/dict";
import { useLang } from "../i18n/lang";
import { rideshareFareLabel } from "../utils/format";
import { useDetourCapExpired } from "../utils/useDetourCapExpired";
import type { TripPassOwner } from "../utils/tripPass";

type CapView =
  | { stage: "off" | "unavailable" | "completed" }
  | { stage: "required"; offer: DetourCapOffer | null };

interface Props {
  bookingId: number;
  proposalId: string;
  version: number;
  kind: DetourKind;
  owner: TripPassOwner;
  paused?: boolean;
  onChanged: () => void;
}

export function PassengerDetourCap({ bookingId, proposalId, version, kind, owner, paused = false, onChanged }: Props) {
  const { appText } = useLang();
  const controller = useRef<AbortController>();
  const busyFor = useRef<AbortSignal>();
  const notify = useRef(onChanged);
  notify.current = onChanged;
  const [view, setView] = useState<CapView>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const lastPaused = useRef(paused);
  const run = useCallback(async (operation: (signal: AbortSignal, scope: DetourCapScope) => Promise<CapView>) => {
    const signal = controller.current?.signal;
    if (!signal || signal.aborted || busyFor.current === signal || !isAccountSession(owner)) return;
    const current = () => !signal.aborted && isAccountSession(owner);
    busyFor.current = signal;
    setBusy(true);
    setFailed(false);
    try {
      const next = await operation(signal, { proposal_id: proposalId, base_version: version });
      if (!current()) return;
      setView(next);
      if (next.stage === "completed") notify.current();
    } catch {
      if (current()) setFailed(true);
    } finally {
      if (busyFor.current === signal) busyFor.current = undefined;
      if (current()) setBusy(false);
    }
  }, [owner, proposalId, version]);

  const recoverReceipt = useCallback((signal: AbortSignal, offer: DetourCapOffer) =>
    readDetourCapReceipt(bookingId, owner, signal, version, kind, {
      cap_offer_id: offer.offer_id, cap_maximum_rubles: offer.maximum_rubles,
    }), [bookingId, kind, owner, version]);

  const refresh = useCallback((known?: DetourCapOffer) => run(async (signal, scope) => {
    const verify = async (): Promise<CapView> => {
      const state = await fetchBookingDetour(bookingId, owner, signal);
      const mode = state ? detourCapMode(state) : "unavailable";
      if (mode !== "required") return { stage: mode };
      try {
        return { stage: "required", offer: await readDetourCap(bookingId, owner, signal, scope) };
      } catch (error) {
        if (error instanceof ApiError && error.code === "detour_branch_paused") return { stage: "off" };
        throw error;
      }
    };
    if (!known) return verify();
    const [fresh, receipt] = await Promise.allSettled([verify(), recoverReceipt(signal, known)]);
    if (receipt.status === "fulfilled" && receipt.value) return { stage: "completed" };
    if (fresh.status === "fulfilled") return fresh.value;
    throw fresh.reason;
  }), [run, bookingId, owner, recoverReceipt]);

  useEffect(() => {
    const lifetime = new AbortController();
    controller.current = lifetime;
    void refresh();
    return () => lifetime.abort();
  }, [refresh]);

  useEffect(() => {
    if (lastPaused.current === paused || busyFor.current) return;
    lastPaused.current = paused;
    void refresh(view?.stage === "required" ? view.offer ?? undefined : undefined);
  }, [busy, paused, refresh, view]);

  function quote() {
    if (paused) return;
    void run(async (signal, scope) => {
      try {
        return { stage: "required", offer: await quoteDetourCap(bookingId, owner, signal, scope) };
      } catch (error) {
        if (!isDetourOutcomeUncertain(error)) throw error;
        const offer = await readDetourCap(bookingId, owner, signal, scope);
        if (offer) return { stage: "required", offer };
        throw error;
      }
    });
  }

  function accept(offer: DetourCapOffer) {
    if (paused || offer.expiresAt <= Date.now()) return;
    void run(async (signal, scope) => {
      try {
        return { stage: "required", offer: await acceptDetourCap(bookingId, owner, signal, scope, offer) };
      } catch (error) {
        if (!isDetourOutcomeUncertain(error)) throw error;
        const [pending, receipt] = await Promise.allSettled([
          readDetourCap(bookingId, owner, signal, scope), recoverReceipt(signal, offer),
        ]);
        if (receipt.status === "fulfilled" && receipt.value) return { stage: "completed" };
        if (pending.status === "fulfilled" && pending.value?.passenger_confirmed && sameDetourCap(pending.value, offer)) {
          return { stage: "required", offer: pending.value };
        }
        throw error;
      }
    });
  }

  const offer = view?.stage === "required" ? view.offer : null;
  const expired = useDetourCapExpired(offer?.expiresAt);
  if (!isAccountSession(owner) || view?.stage === "off" || view?.stage === "completed") return null;
  if (paused && !offer?.passenger_confirmed && !busy && !failed) return null;
  return (
    <div className="list-row__sub" style={{ display: "grid", gap: 8 }}>
      {busy && <p className="muted" role="status">{appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…")}</p>}
      {failed || view?.stage === "unavailable" ? (
        <>
          <p className="form-error" role="alert">
            {appText("Не получилось проверить сумму заезда", "Өҫтәмә инеү суммаһын тикшереп булманы")}
          </p>
          <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => void refresh(offer ?? undefined)}>
            {appText("Проверить ещё раз", "Тағы бер тикшерергә")}
          </button>
        </>
      ) : offer ? (
        <>
          <p className="act-card__text">
            {appText("Максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумма")} · {rideshareFareLabel(offer.maximum_rubles)}
          </p>
          {!paused && offer.may_decrease === true && offer.maximum_rubles > 0 && !expired && !busy && (
            <p className="act-card__text">{appText(...detourCapReductionCopy)}</p>
          )}
          {expired
            ? <p className="muted" role="status">{appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел")}</p>
            : offer.passenger_confirmed
            ? <p className="muted" role="status">{appText("Пассажир согласился с максимумом", "Юлсы иң ҙур суммаға ризалашты")}</p>
            : !paused && <button type="button" className="btn-primary" style={{ minHeight: 48 }} disabled={busy} onClick={() => accept(offer)}>
                {appText("Согласиться с максимумом", "Иң ҙур суммаға ризалашыу")}
              </button>}
          <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => void refresh(offer ?? undefined)}>
            {appText("Проверить ещё раз", "Тағы бер тикшерергә")}
          </button>
        </>
      ) : !paused && view?.stage === "required" && (
        <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={quote}>
          {appText("Узнать максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумманы белеү")}
        </button>
      )}
    </div>
  );
}
