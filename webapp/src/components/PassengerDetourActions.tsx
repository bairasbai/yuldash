import { useCallback, useEffect, useRef, useState } from "react";
import type { BookingDetails, BookingStatus, MeetingPointInput } from "../api/bookings";
import type { ShortfallJunctionTerms } from "../api/bookingDecisions";
import {
  detourKinds, fetchBookingDetour, fixedDetourShares, isDetourOutcomeUncertain, readMeetingSnapshot, sendDetourWrite,
  type BookingDetourState, type DetourFulfillmentInput, type DetourKind, type DetourProposalInput,
} from "../api/bookingDetour";
import { ApiError, getAccountSession, isAccountSession } from "../api/client";
import { readBookingDeparturePreparation } from "../api/detourDeparturePreparation";
import { jointDetourCapScope } from "../api/jointDetourCap";
import { useLang } from "../i18n/lang";
import { shortfallJunctionLabel } from "../utils/bookingCommandLabels";
import { useVisibleInterval } from "../utils/useVisibleInterval";
import { JointDetourCapActions } from "./JointDetourCapActions";
import { MeetingPointPicker } from "./MeetingPointPicker";
import { DetourOwnerAnswer } from "./DetourOwnerAnswer";
import { ShortfallCoverConsent } from "./ShortfallCoverConsent";
import { FixedDetourShares } from "./FixedDetourShares";

type DetourAction =
  | { path: "meeting-point"; body: DetourProposalInput }
  | { path: "detour/fulfilled"; body: DetourFulfillmentInput };

function hasDetourPoint(point: MeetingPointInput | null): point is MeetingPointInput {
  return Boolean(point && !point.clear && (point.landmark_id || (point.lat != null && point.lng != null)));
}

export function PassengerDetourActions({
  details, status, phase, onChanged, onCancelShortfall, cancellationDisabled, onShortfallJunction, readJunctionPreview,
}: {
  details: BookingDetails; status: BookingStatus; phase?: string; onChanged: () => void;
  onCancelShortfall?: () => void; cancellationDisabled?: boolean;
  onShortfallJunction?: (preview: ShortfallJunctionTerms) => void;
  readJunctionPreview?: (bookingId: number, signal: AbortSignal, side?: DetourKind) => Promise<ShortfallJunctionTerms | null>;
}) {
  const { appText } = useLang();
  const [owner] = useState(getAccountSession);
  const id = details.booking_id;
  const version = details.meeting_version ?? 0;
  const proposalId = details.meeting_proposal?.proposal_id;
  const beforeDeparture = details.role === "passenger" && details.status === "confirmed" && status === "confirmed" &&
    !details.onboard_at && phase !== "departed" && phase !== "arriving";
  const scope = JSON.stringify([status, phase, version, proposalId, details.onboard_at, details.boarding_undo_confirmed_id, beforeDeparture]);
  const currentScope = useRef(scope);
  currentScope.current = scope;
  const watch = useRef<AbortController | null>(null);
  const writing = useRef(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [view, setView] = useState<{
    scope: string; data: BookingDetourState | null; junctions?: ShortfallJunctionTerms[];
    junctionOffered?: boolean; junctionIssue?: boolean; earlyChoice?: boolean; earlyReadFailed?: boolean;
  }>();
  const [readError, setReadError] = useState<string>();
  const [writeError, setWriteError] = useState<string>();
  const [edit, setEdit] = useState<{ kind: DetourKind; fallback: string; point: MeetingPointInput | null; version: number }>();
  const [retryAction, setRetryAction] = useState<DetourAction>();
  const [sentProposal, setSentProposal] = useState<number>();
  const lifetime = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => {
      controller.abort();
      watch.current?.abort();
    };
  }, []);

  const refresh = useCallback(async (showLoading = true) => {
    if (!owner || !isAccountSession(owner) || writing.current || (!showLoading && watch.current)) return;
    watch.current?.abort();
    const controller = new AbortController();
    watch.current = controller;
    if (showLoading) setLoading(true);
    const current = () => !controller.signal.aborted && isAccountSession(owner) && currentScope.current === scope;
    try {
      const [detour, early] = await Promise.allSettled([
        fetchBookingDetour(id, owner, controller.signal),
        beforeDeparture ? readBookingDeparturePreparation(id, owner, controller.signal) : Promise.resolve(null),
      ]);
      if (!current()) return;
      if (detour.status === "rejected") throw detour.reason;
      const data = detour.value;
      const earlyChoice = early.status === "fulfilled" && early.value?.choice_pending === true;
      const advertisedSides = data?.shortfall_junction_sides;
      const sides = Array.isArray(advertisedSides) ? detourKinds.filter(side => advertisedSides.includes(side))
        : advertisedSides === undefined && data?.shortfall_junction_preview_enabled === true ? [undefined] : [];
      const junctions: ShortfallJunctionTerms[] = [];
      let junctionIssue = false;
      if (readJunctionPreview && sides.length) {
        const previews = await Promise.allSettled(sides.map(side => readJunctionPreview(id, controller.signal, side)));
        if (!current()) return;
        for (const preview of previews) {
          if (preview.status === "rejected") junctionIssue = true;
          else if (preview.value) junctions.push(preview.value);
        }
      }
      setView(previous => ({
        scope, data, junctions, junctionOffered: !!readJunctionPreview && sides.length > 0, junctionIssue,
        earlyChoice: earlyChoice || (early.status === "rejected" && previous?.scope === scope && previous.earlyChoice),
        earlyReadFailed: early.status === "rejected",
      }));
      setReadError(undefined);
      setRetryAction(previous => previous?.path === "detour/fulfilled" &&
        (data?.requires_owner_contact || data?.boarding_at !== previous.body.boarding_at ||
          data?.agreements[previous.body.kind]?.proposal_id !== previous.body.proposal_id ||
          Boolean(data?.agreements[previous.body.kind]?.fulfilled_at)) ? undefined : previous);
    } catch {
      if (current()) setReadError("");
    } finally {
      if (watch.current === controller) {
        watch.current = null;
        if (!controller.signal.aborted && isAccountSession(owner)) setLoading(false);
      }
    }
  }, [owner, id, scope, beforeDeparture, readJunctionPreview]);
  const refreshAfterCover = useCallback(() => { void refresh(); }, [refresh]);

  const refreshLatest = useRef(refresh);
  refreshLatest.current = refresh;
  useEffect(() => {
    void refresh();
    return () => watch.current?.abort();
  }, [refresh]);
  const refreshInBackground = useCallback(() => refresh(false), [refresh]);
  useVisibleInterval(10000, refreshInBackground);

  if (!owner || !isAccountSession(owner)) return null;
  const data = view?.scope === scope ? view.data : undefined;
  const activeEdit = edit?.version === version && !proposalId && sentProposal !== version &&
    edit.fallback === data?.request_fallbacks?.[edit.kind] ? edit : undefined;
  const kindLabel = (kind: DetourKind) => kind === "pickup" ? appText("Посадка", "Ултырыу") : appText("Высадка", "Төшөү");
  const fallbackLabel = appText("Запасная остановка", "Запас туҡталыш");
  const proposeLabel = appText("Предложить заезд", "Өҫтәмә инеү тәҡдим итеү");
  const retryLabel = appText("Повторить", "Ҡабатлау");
  const writeMessage = appText("Не получилось отправить. Повтори попытку.", "Ебәреп булманы. Ҡабатлап ҡара.");

  async function send(action: DetourAction) {
    const signal = lifetime.current?.signal;
    if (!owner || !signal || signal.aborted || !isAccountSession(owner) || writing.current) return;
    const current = () => !signal.aborted && isAccountSession(owner) && currentScope.current === scope;
    writing.current = true;
    watch.current?.abort();
    setLoading(false);
    setBusy(true);
    setWriteError(undefined);
    try {
      try {
        if (action.path === "detour/fulfilled") {
          const receipt = await sendDetourWrite<{ kind: DetourKind; fulfilled_at: string }>(id, owner, signal, action);
          if (!current()) return;
          setRetryAction(undefined);
          setView(previous => {
            const data = previous?.data;
            const term = data?.agreements[action.body.kind];
            if (previous?.scope !== scope || !data || data.boarding_at !== action.body.boarding_at ||
                term?.proposal_id !== action.body.proposal_id || term.proposal_version !== action.body.proposal_version) return previous;
            return { ...previous, data: { ...data, fulfillable: data.fulfillable?.filter(kind => kind !== action.body.kind),
              agreements: { ...data.agreements, [action.body.kind]: { ...term, fulfilled_at: receipt.fulfilled_at } } } };
          });
        } else {
          await sendDetourWrite(id, owner, signal, action);
          if (!current()) return;
          setRetryAction(undefined);
          setSentProposal(action.body.base_version);
          setEdit(undefined);
        }
      } catch (error) {
        if (!current()) return;
        setRetryAction(isDetourOutcomeUncertain(error) ? action : undefined);
        setWriteError(error instanceof ApiError ? error.message : writeMessage);
      }

      const reads = [fetchBookingDetour(id, owner, signal),
        action.path === "meeting-point" ? readMeetingSnapshot(id, owner, signal) : Promise.resolve(null)] as const;
      const [detour, booking] = await Promise.allSettled(reads);
      if (!current()) return;
      if (detour.status === "fulfilled") {
        setView(previous => ({ ...(previous?.scope === scope ? previous : undefined), scope, data: detour.value }));
        setReadError(undefined);
      } else {
        setReadError("");
      }
      if (action.path === "meeting-point") {
        const accepted = detour.status === "fulfilled" &&
          detour.value?.agreements[action.body.kind]?.proposal_id === action.body.proposal_id;
        const fresh = booking.status === "fulfilled" ? booking.value : null;
        const recorded = fresh?.role === "passenger" && fresh.meeting_proposal?.proposal_id === action.body.proposal_id;
        if (recorded || accepted || (fresh && (fresh.role !== "passenger" || fresh.meeting_version !== action.body.base_version))) {
          setRetryAction(undefined);
          setEdit(undefined);
        }
        if (recorded || accepted) {
          setSentProposal(action.body.base_version);
          setWriteError(undefined);
        }
      } else if (detour.status === "fulfilled") {
        const term = detour.value?.agreements[action.body.kind];
        if (detour.value?.boarding_at !== action.body.boarding_at || term?.proposal_id !== action.body.proposal_id ||
            term?.proposal_version !== action.body.proposal_version || term?.fulfilled_at) setRetryAction(undefined);
        if (term?.proposal_id === action.body.proposal_id && term.fulfilled_at &&
            detour.value?.boarding_at === action.body.boarding_at) setWriteError(undefined);
      }
      onChanged();
    } finally {
      writing.current = false;
      if (!signal.aborted && isAccountSession(owner)) {
        setBusy(false);
        if (!current()) void refreshLatest.current();
      }
    }
  }

  const retry = retryAction?.path === "meeting-point"
    ? !proposalId && retryAction.body.base_version === version && (status === "confirmed" || retryAction.body.kind === "dropoff") ? retryAction : undefined
    : retryAction && status === "onboard" && data?.boarding_at === retryAction.body.boarding_at &&
      data.fulfillable?.includes(retryAction.body.kind) ? retryAction : undefined;
  const choices = !activeEdit && !proposalId && sentProposal !== version ? data?.request_fallbacks : undefined;
  const hasActions = detourKinds.some(kind => data?.request_fallbacks?.[kind] || data?.agreements[kind]);
  const locked = busy || loading;
  const junctionView = view?.scope === scope ? view : undefined;
  const junctions = junctionView?.junctions?.filter(junction => junction.meetingVersion === version) ?? [];
  const junctionOffered = Boolean(onShortfallJunction && junctionView?.junctionOffered);
  const cancelShortfall = data?.shortfall_cancel_available === true && onCancelShortfall;
  const shares = status === "confirmed" && !phase && !details.onboard_at && readError === undefined ? fixedDetourShares(data) : undefined;
  const capScope = data ? jointDetourCapScope(data) : data;
  const jointCap = <JointDetourCapActions bookingId={id} role="passenger" revision={scope} expectedScope={capScope}
    canCheckCurrent={details.route_detour === true && readError === undefined} />;
  const coverAdvertised = beforeDeparture && readError === undefined &&
    data?.shortfall_cover_consent_enabled === true;
  const earlyReadFailed = junctionView?.earlyReadFailed;
  const earlyChoice = junctionView?.earlyChoice;
  const choiceLocked = locked || (earlyChoice && earlyReadFailed) || Boolean(cancellationDisabled);
  const coverAction = <ShortfallCoverConsent key={scope} bookingId={id} version={version} advertised={coverAdvertised}
    disabled={choiceLocked} onAccepted={refreshAfterCover} />;
  if (data === null && !earlyChoice && !earlyReadFailed && !activeEdit && !retry && !busy && !writeError && readError === undefined) {
    return <>{coverAction}{jointCap}</>;
  }
  return (
    <>
    <section className="act-card">
      <div className="act-card__title">{appText("Заезд с маршрута", "Маршруттан ситкә инеү")}</div>
      {shares?.length ? <FixedDetourShares shares={shares} /> : null}
      {status === "confirmed" && (earlyChoice || cancelShortfall || junctionOffered || coverAdvertised) && readError === undefined && <>
        <p>{earlyChoice ? appText("Водитель готовит ранний выезд. Выбери, как поехать.",
          "Йөрөтөүсе иртә юлға сығырға әҙерләнә. Нисек барыуҙы һайла.")
          : appText("Для заезда не набралось нужное число пассажиров", "Өҫтәмә инеү өсөн кәрәкле һанда юлсы йыйылманы")}</p>
        <div className="act-card__actions">
          {onShortfallJunction && junctions.map(junction => <button key={junction.side} type="button" className="btn-ghost"
            data-shortfall-junction-side={junction.side} disabled={choiceLocked}
            onClick={() => { if (currentScope.current === scope && isAccountSession(owner)) onShortfallJunction(junction); }}>
            {junction.sideExplicit ? shortfallJunctionLabel(appText, junction.side)
              : appText("Перейти на запасную остановку", "Запас туҡталышҡа күсергә")}
          </button>)}
          {cancelShortfall && <button type="button" className="btn-ghost" disabled={choiceLocked} onClick={onCancelShortfall}>
            {appText("Отменить бронь без штрафа", "Бронде штрафһыҙ кире алырға")}
          </button>}
        </div>
        {junctionOffered && junctionView?.junctionIssue && <p className="form-error" role="alert">
          {appText("Не получилось загрузить запасные остановки", "Запас туҡталыштарҙы тейәп булманы")}
        </p>}
        {junctionOffered && !junctionView?.junctionIssue && !junctions.length && !locked && <p className="muted" role="status">
          {appText("Запасные остановки сейчас недоступны", "Запас туҡталыштар әле мөмкин түгел")}
        </p>}
      </>}
      {coverAction}
      {(locked || (data === undefined && readError === undefined)) && <p className="muted" role="status">{appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…")}</p>}
      {readError !== undefined && <div role="alert">
        <p className="form-error">{appText("Не получилось загрузить заезд", "Өҫтәмә инеүҙе тейәп булманы")}</p>
        {!retry && <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={locked} onClick={() => void refresh()}>{retryLabel}</button>}
      </div>}
      {earlyReadFailed && <p className="form-error" role="alert">
        {appText("Не получилось обновить выбор. Обнови заезд.", "Һайлауҙы яңыртып булманы. Өҫтәмә инеүҙе яңырт.")}
      </p>}
      {(data || earlyChoice || earlyReadFailed) && !retry && readError === undefined &&
        <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={locked} onClick={() => void refresh()}>
          {earlyReadFailed ? retryLabel : appText("Обновить заезд", "Өҫтәмә инеүҙе яңыртыу")}
        </button>}
      {data && !hasActions && !earlyChoice && !proposalId && !locked && readError === undefined && <p className="muted">{appText("Сейчас заезд недоступен", "Әле өҫтәмә инеү мөмкин түгел")}</p>}
      {detourKinds.map(kind => {
        const term = data?.agreements[kind];
        const boarding = data?.boarding_at;
        if (!term) return null;
        return <div key={kind} className="act-card__text">
          <b>{kindLabel(kind)} · {appText("Заезд согласован", "Өҫтәмә инеү килешелде")}</b>
          <p>{fallbackLabel} · {term.fallback}</p>
          {term.fulfilled_at ? <p role="status">{appText("Выполнение подтверждено", "Үтәлеүе раҫланды")}</p> :
            !data?.requires_owner_contact && boarding && data?.fulfillable?.includes(kind) && <button type="button" className="btn-primary" style={{ minHeight: 48 }}
              disabled={locked || !!retry || readError !== undefined} onClick={() => void send({ path: "detour/fulfilled", body: {
                kind, boarding_at: boarding, proposal_id: term.proposal_id, proposal_version: term.proposal_version,
              } })}>{appText("Подтвердить выполнение", "Үтәлеүен раҫлау")}</button>}
          {data?.requires_owner_contact && <DetourOwnerAnswer bookingId={id} kind={kind} target={data.owner_answers?.[kind]}
            fulfilled={!!term.fulfilled_at} disabled={locked || readError !== undefined}
            onRefresh={() => { void refresh(false); onChanged(); }} />}
        </div>;
      })}
      {detourKinds.map(kind => {
        const fallback = choices?.[kind];
        if (!fallback) return null;
        return <button key={kind} type="button" className="btn-ghost" style={{ minHeight: 48 }}
          disabled={locked || !!retry || readError !== undefined} onClick={() => {
            setWriteError(undefined);
            setEdit({ kind, fallback, point: null, version });
          }}>{proposeLabel} · {kindLabel(kind)}</button>;
      })}
      {activeEdit && !retry && <>
        <MeetingPointPicker city={activeEdit.kind === "pickup" ? details.pickup_stop || details.from_city : details.dropoff_stop || details.to_city}
          title={activeEdit.kind === "pickup" ? appText("Где тебя забрать?", "Һине ҡайҙан алырға?") : appText("Где тебя высадить?", "Һине ҡайҙа төшөрөргә?")}
          value={activeEdit.point} detourMode disabled={locked} onChange={point => setEdit(current => current && { ...current, point })} />
        <p className="act-card__text">{fallbackLabel} · {activeEdit.fallback}</p>
        <button type="button" className="btn-primary" style={{ minHeight: 48 }} disabled={locked || readError !== undefined ||
          !activeEdit.fallback || activeEdit.fallback !== data?.request_fallbacks?.[activeEdit.kind] ||
          !hasDetourPoint(activeEdit.point)} onClick={() => {
          if (!hasDetourPoint(activeEdit.point) || !activeEdit.fallback) return;
          void send({ path: "meeting-point", body: { kind: activeEdit.kind, point: activeEdit.point,
            proposal_id: crypto.randomUUID(), base_version: activeEdit.version, detour_fallback: activeEdit.fallback } });
        }}>{proposeLabel}</button>
        <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={locked} onClick={() => setEdit(undefined)}>
          {appText("Отмена", "Кире алыу")}
        </button>
      </>}
      {writeError && <p className="form-error" role="alert">{writeError}</p>}
      {retry && <>
        <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={locked}
          onClick={() => void send(retry)}>{retryLabel}</button>
        <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={locked} onClick={() => {
          if (!isAccountSession(owner) || writing.current) return;
          setRetryAction(undefined);
          setEdit(undefined);
          setWriteError(undefined);
          setView(undefined);
          void refresh();
          onChanged();
        }}>{appText("Закрыть", "Ябыу")}</button>
      </>}
    </section>
    {jointCap}
    </>
  );
}
