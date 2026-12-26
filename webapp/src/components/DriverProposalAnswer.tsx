import { useCallback, useEffect, useRef, useState } from "react";
import { answerMeetingPoint, type DriverBookingRow } from "../api/bookings";
import {
  answerDetourCap, detourCapMode, fetchBookingDetour, isDetourOutcomeUncertain, readDetourCap,
  readDetourCapReceipt, readMeetingSnapshot, sendDetourWrite,
  type DetourCapAnswer, type DetourCapOffer, type DetourKind,
} from "../api/bookingDetour";
import { ApiError, getAccountSession, isAccountSession } from "../api/client";
import { detourCapReductionCopy } from "../i18n/dict";
import { useLang } from "../i18n/lang";
import { rideshareFareLabel } from "../utils/format";
import { useDetourCapExpired } from "../utils/useDetourCapExpired";
import { SeasonalDetourNotice } from "./SeasonalDetourNotice";
import { MeetingMapButton } from "./MeetingMapButton";

type AnswerBooking = Pick<DriverBookingRow, "booking_id" | "status" | "meeting_proposal" | "meeting_version" | "paused_points">;
interface Answer {
  proposal_id: string;
  base_version: number;
  accept: boolean;
  confirm_detour?: true;
  detour: boolean;
  cap?: DetourCapAnswer & { kind: DetourKind };
}

type CapCheck =
  | { stage: "loading" | "off" | "waiting" | "unavailable" }
  | { stage: "ready"; offer: DetourCapOffer };

export function DriverProposalAnswer({ b, onDone }: { b: AnswerBooking; onDone: () => void }) {
  const { appText } = useLang();
  const [owner] = useState(getAccountSession);
  const lifetime = useRef<AbortController | null>(null);
  const sending = useRef(false);
  const proposal = b.meeting_proposal;
  const version = b.meeting_version ?? 0;
  const proposalId = proposal?.proposal_id;
  const fallback = proposal?.detour_fallback;
  const paused = proposal?.branch_paused === true;
  const showCap = Boolean(fallback && proposalId && version > 0 && (b.status === "confirmed" || b.status === "onboard"));
  const snapshot = JSON.stringify([b.booking_id, proposalId, version, b.status]);
  const currentSnapshot = useRef(snapshot);
  currentSnapshot.current = snapshot;
  const capReadScope = JSON.stringify([snapshot, paused]);
  const currentCapRead = useRef(capReadScope);
  currentCapRead.current = capReadScope;
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ snapshot: string; error?: string; retry?: Answer; saved?: boolean }>();
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => controller.abort();
  }, []);
  const checkingCap = useRef<{ snapshot: string; signal: AbortSignal }>();
  const [capResult, setCapResult] = useState<{ snapshot: string; check: CapCheck }>();
  const loadCap = useCallback(async () => {
    const signal = lifetime.current?.signal;
    if (!showCap || !proposalId || !signal || signal.aborted || !owner || !isAccountSession(owner)
        || (checkingCap.current?.snapshot === capReadScope && checkingCap.current.signal === signal)) return;
    const current = () => !signal.aborted && isAccountSession(owner) && currentCapRead.current === capReadScope;
    const attempt = { snapshot: capReadScope, signal };
    checkingCap.current = attempt;
    setCapResult({ snapshot: capReadScope, check: { stage: "loading" } });
    try {
      const state = await fetchBookingDetour(b.booking_id, owner, signal);
      if (!current()) return;
      const mode = state ? detourCapMode(state) : "unavailable";
      if (mode !== "required") {
        setCapResult({ snapshot: capReadScope, check: { stage: mode } });
        return;
      }
      const offer = await readDetourCap(b.booking_id, owner, signal, { proposal_id: proposalId, base_version: version });
      if (!current()) return;
      setCapResult({ snapshot: capReadScope, check: offer?.passenger_confirmed ? { stage: "ready", offer } : { stage: "waiting" } });
    } catch (error) {
      if (current()) setCapResult({
        snapshot: capReadScope, check: { stage: paused && error instanceof ApiError && error.code === "detour_branch_paused" ? "off" : "unavailable" },
      });
    } finally {
      if (checkingCap.current === attempt) checkingCap.current = undefined;
    }
  }, [b.booking_id, capReadScope, owner, paused, proposalId, showCap, version]);
  useEffect(() => { void loadCap(); }, [loadCap]);

  const capCheck = capResult?.snapshot === capReadScope ? capResult.check : undefined;
  const expired = useDetourCapExpired(capCheck?.stage === "ready" ? capCheck.offer.expiresAt : undefined);
  if (!owner || !isAccountSession(owner) || !proposal || (b.status !== "confirmed" && b.status !== "onboard")) return null;
  const { error, retry: pendingRetry, saved } = result?.snapshot === snapshot ? result : {};
  const retry = paused && pendingRetry?.accept ? undefined : pendingRetry;
  if (saved) return null;
  const canAccept = !paused && (!fallback || capCheck?.stage === "off" || (capCheck?.stage === "ready" && !expired));

  function answer(accept: boolean) {
    if (!proposal || (accept && !canAccept)) return;
    const offer = accept && capCheck?.stage === "ready" ? capCheck.offer : null;
    if (offer && offer.expiresAt <= Date.now()) return;
    void send({ proposal_id: proposal.proposal_id, base_version: version, accept,
      detour: Boolean(fallback), ...(fallback && accept ? { confirm_detour: true } : {}),
      cap: offer ? { cap_offer_id: offer.offer_id, cap_maximum_rubles: offer.maximum_rubles, kind: proposal.kind } : undefined });
  }

  async function send(command: Answer) {
    const signal = lifetime.current?.signal;
    if (!owner || !signal || signal.aborted || !isAccountSession(owner) || sending.current) return;
    const current = () => !signal.aborted && isAccountSession(owner) && currentSnapshot.current === snapshot;
    sending.current = true;
    setBusy(true);
    setResult(undefined);
    const { detour, cap, ...body } = command;
    try {
      if (cap) {
        const { kind, ...exact } = cap;
        await answerDetourCap(b.booking_id, owner, signal,
          { proposal_id: body.proposal_id, base_version: body.base_version }, kind, exact);
      } else if (detour) await sendDetourWrite(b.booking_id, owner, signal, { path: "meeting-point/answer", body });
      else await answerMeetingPoint(b.booking_id, body.proposal_id, body.base_version, body.accept, { signal, _generation: owner.generation });
      if (!current()) return;
      setResult({ snapshot, saved: true });
      onDone();
    } catch (error) {
      if (!current()) return;
      const message = error instanceof ApiError ? error.message : appText("Не получилось отправить ответ. Повтори попытку.", "Яуапты ебәреп булманы. Ҡабатлап ҡара.");
      if (error instanceof ApiError && error.code === "detour_branch_paused") {
        setResult({ snapshot, error: message });
        onDone();
        return;
      }
      if (!detour) {
        setResult({ snapshot, error: message, retry: command });
        if (error instanceof ApiError && error.code === "meeting_point_stale") onDone();
        return;
      }
      const uncertain = isDetourOutcomeUncertain(error);
      if (cap) {
        const [booking, receipt] = await Promise.allSettled([
          readMeetingSnapshot(b.booking_id, owner, signal),
          readDetourCapReceipt(b.booking_id, owner, signal, body.base_version, cap.kind, cap),
        ]);
        if (!current()) return;
        const latest = booking.status === "fulfilled" ? booking.value : null;
        const same = !latest || (latest.role === "driver" && latest.meeting_proposal?.proposal_id === body.proposal_id
          && latest.meeting_version === body.base_version);
        if (receipt.status === "fulfilled" && receipt.value) {
          setResult({ snapshot, saved: true });
          onDone();
        } else {
          const retryExact = uncertain && same;
          setResult({ snapshot, error: message, retry: retryExact ? command : undefined });
          if (!retryExact) {
            if (same) void loadCap();
            else onDone();
          }
        }
        return;
      }
      const [booking, state] = await Promise.allSettled([
        readMeetingSnapshot(b.booking_id, owner, signal),
        body.confirm_detour ? fetchBookingDetour(b.booking_id, owner, signal) : Promise.resolve(null),
      ]);
      if (!current()) return;
      const agreement = state.status === "fulfilled" && proposal && state.value?.agreements[proposal.kind];
      const accepted = agreement && agreement.proposal_id === body.proposal_id && agreement.proposal_version === body.base_version;
      const latest = booking.status === "fulfilled" ? booking.value : null;
      const same = !latest || (latest.role === "driver" && latest.meeting_proposal?.proposal_id === body.proposal_id && latest.meeting_version === body.base_version);
      if (accepted || (!body.accept && !same)) setResult({ snapshot, saved: true });
      else setResult({ snapshot, error: message, retry: same && uncertain ? command : undefined });
      onDone();
    } finally {
      sending.current = false;
      if (!signal.aborted && isAccountSession(owner)) setBusy(false);
    }
  }
  return (
    <div className="list-row__sub" style={{ display: "grid", gap: 8 }}>
      <b>
        {fallback
          ? proposal.kind === "dropoff" ? appText("Заезд для высадки", "Төшөү өсөн өҫтәмә инеү")
            : appText("Заезд для посадки", "Ултырыу өсөн өҫтәмә инеү")
          : proposal.point?.clear
          ? proposal.kind === "dropoff" ? appText("Пассажир просит убрать точное место высадки", "Пассажир төшөүҙең теүәл урынын алып ташлауҙы һорай") : appText("Пассажир просит убрать точное место посадки", "Пассажир ултырыуҙың теүәл урынын алып ташлауҙы һорай")
          : proposal.kind === "dropoff"
          ? appText("Пассажир просит высадить в другом месте", "Пассажир башҡа урында төшөрөүҙе һорай")
          : appText("Пассажир просит встретиться в другом месте", "Пассажир башҡа урында осрашыуҙы һорай")}
      </b>
      {fallback && <p className="muted">{appText("Запасная остановка", "Запас туҡталыш")} · {fallback}</p>}
      {proposal.point?.clear && <p className="muted">{proposal.kind === "dropoff"
        ? appText("Точную точку и пояснение уберём. Место высадки по маршруту останется прежним; детали можно уточнить в чате.", "Теүәл нөктәне һәм аңлатманы алып ташлаясаҡбыҙ. Маршрут буйынса төшөү урыны үҙгәрмәй; ентеклектәрҙе чатта асыҡларға мөмкин.")
        : appText("Точную точку и пояснение уберём. Место посадки по маршруту останется прежним; детали можно уточнить в чате.", "Теүәл нөктәне һәм аңлатманы алып ташлаясаҡбыҙ. Маршрут буйынса ултырыу урыны үҙгәрмәй; ентеклектәрҙе чатта асыҡларға мөмкин.")}</p>}
      {!proposal.point?.clear && proposal.point?.note ? <div className="muted">{proposal.point.note}</div> : null}
      {!paused && !proposal.point?.clear && proposal.point?.lat != null && proposal.point?.lng != null && (
        <MeetingMapButton bookingId={b.booking_id} role="driver" version={version} kind={proposal.kind}
          lat={proposal.point.lat} lng={proposal.point.lng} proposalId={proposal.proposal_id}
          label={appText("На карте →", "Картала →")} onChanged={onDone} />
      )}
      {paused && !b.paused_points?.includes(proposal.kind) && <SeasonalDetourNotice kind={proposal.kind} />}
      {showCap && capCheck?.stage === "ready" && (
        <>
          <p className="act-card__text">
            {appText("Максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумма")} · {rideshareFareLabel(capCheck.offer.maximum_rubles)}
          </p>
          {!paused && capCheck.offer.may_decrease === true && capCheck.offer.maximum_rubles > 0 && !expired && !busy && (
            <p className="act-card__text">{appText(...detourCapReductionCopy)}</p>
          )}
        </>
      )}
      {showCap && (capCheck?.stage === "loading" || !capCheck) && (
        <p className="muted" role="status">{appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…")}</p>
      )}
      {showCap && (expired || (!paused && capCheck?.stage === "waiting") || capCheck?.stage === "unavailable") && (
        <>
          {expired
            ? <p className="muted" role="status">{appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел")}</p>
            : capCheck?.stage === "waiting"
            ? <p className="muted" role="status">{appText("Ждём согласия пассажира", "Юлсының ризалығын көтәбеҙ")}</p>
            : <p className="form-error" role="alert">
                {appText("Не получилось проверить сумму заезда", "Өҫтәмә инеү суммаһын тикшереп булманы")}
              </p>}
          <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy || Boolean(retry)}
            onClick={() => void loadCap()}>
            {appText("Проверить ещё раз", "Тағы бер тикшерергә")}
          </button>
        </>
      )}
      {busy && <p role="status">{appText("Отправляем…", "Ебәрәбеҙ…")}</p>}
      {error && <div role="alert">
        <p>{error}</p>
        {retry && <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => retry && void send(retry)}>
          {appText("Повторить", "Ҡабатлау")}
        </button>}
      </div>}
      <div style={{ display: "flex", gap: 8 }}>
        <button type="button" className="btn-primary" style={{ minHeight: 48, flex: 1 }} disabled={busy || Boolean(retry) || !canAccept}
          onClick={() => answer(true)}>
          {fallback ? appText("Подтвердить заезд", "Өҫтәмә инеүҙе раҫлау") : appText("Согласиться", "Ризалашыу")}
        </button>
        <button type="button" className="btn-ghost" style={{ minHeight: 48, flex: 1 }} disabled={busy || Boolean(retry)}
          onClick={() => void answer(false)}>
          {appText("Оставить прежнее", "Иҫкене ҡалдырыу")}
        </button>
      </div>
    </div>
  );
}
