import { useEffect, useRef, useState } from "react";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, isAccountSession } from "../api/client";
import {
  proposeMeetingPoint, withdrawMeetingPoint,
  type BookingDetails, type MeetingPointInput,
} from "../api/bookings";
import { isDetourOutcomeUncertain, readMeetingSnapshot, sendDetourWrite } from "../api/bookingDetour";
import { MeetingPointPicker } from "./MeetingPointPicker";
import { PassengerDetourCap } from "./PassengerDetourCap";
import { SeasonalDetourNotice } from "./SeasonalDetourNotice";

/** RS-03 Б: блок «место» на экране поездки пассажира (сайт).
 *  Есть предложение — «ждём ответа» + «Отозвать»; pending — сразу меняется;
 *  confirmed/onboard — предложение водителю (прежняя действует, пока тот не ответит). */
export function MeetingActions({ details, onChanged }: { details: BookingDetails; onChanged: () => void }) {
  const { appText } = useLang();
  const [owner] = useState(getAccountSession);
  const lifetime = useRef<AbortController | null>(null);
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<"pickup" | "dropoff" | null>(null);
  const [editValue, setEditValue] = useState<MeetingPointInput | null>(null);

  const [retryWithdrawal, setRetryWithdrawal] = useState<{ proposal_id: string; base_version: number }>();
  const proposal = details.meeting_proposal;
  const version = details.meeting_version ?? 0;
  const snapshot = JSON.stringify([details.status, proposal?.proposal_id, version]);
  const currentSnapshot = useRef(snapshot);
  currentSnapshot.current = snapshot;
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => controller.abort();
  }, []);
  if (!owner || !isAccountSession(owner) || details.role !== "passenger") return null;
  const st = details.status;
  if (st !== "pending" && st !== "confirmed" && st !== "onboard") return null;
  const run = async (fn: (signal: AbortSignal, generation: string) => Promise<unknown>, onSaved?: () => void) => {
    const signal = lifetime.current?.signal;
    if (!signal || signal.aborted || !isAccountSession(owner) || sending.current) return;
    const current = () => !signal.aborted && isAccountSession(owner) && currentSnapshot.current === snapshot;
    sending.current = true;
    setBusy(true); setError(null);
    try {
      await fn(signal, owner.generation);
      if (!current()) return;
      onSaved?.();
      onChanged();
    } catch (e) {
      if (!current()) return;
      setError(e instanceof ApiError ? e.message : appText("Не получилось изменить место. Повторить?", "Урынды үҙгәртеп булманы. Ҡабатлайынмы?"));
      if (e instanceof ApiError && (e.code === "meeting_point_stale" || e.code === "detour_branch_paused")) onChanged();
    } finally {
      sending.current = false;
      if (!signal.aborted && isAccountSession(owner)) setBusy(false);
    }
  };

  const saveEdit = () => {
    if (!editing) return;
    const kind = editing;
    const point = editValue ?? { clear: true };
    void run((signal, _generation) => proposeMeetingPoint(details.booking_id, kind, point, version, undefined,
      { signal, _generation }), () => setEditing(null));
  };

  const withdraw = (body: { proposal_id: string; base_version: number }) => void run(async (signal, _generation) => {
    if (!proposal?.detour_fallback) return withdrawMeetingPoint(details.booking_id, body.proposal_id, body.base_version, { signal, _generation });
    try {
      await sendDetourWrite(details.booking_id, owner, signal, { path: "meeting-point/withdraw", body });
      if (!signal.aborted && isAccountSession(owner)) setRetryWithdrawal(undefined);
    } catch (failure) {
      let fresh: BookingDetails | undefined;
      try { fresh = await readMeetingSnapshot(details.booking_id, owner, signal); } catch { /* A manual retry can reconcile the same command. */ }
      if (signal.aborted || !isAccountSession(owner) || currentSnapshot.current !== snapshot) return;
      if (fresh && (fresh.role !== "passenger" || fresh.meeting_proposal?.proposal_id !== body.proposal_id || fresh.meeting_version !== body.base_version)) {
        setRetryWithdrawal(undefined);
        onChanged();
        return;
      }
      setRetryWithdrawal(isDetourOutcomeUncertain(failure) ? body : undefined);
      throw failure;
    }
  });

  return (
    <div className="act-card">
      <div className="act-card__title">{appText("Точное место", "Теүәл урын")}</div>
      {details.paused_points?.map(kind => <SeasonalDetourNotice key={kind} kind={kind} />)}
      {proposal ? (
        <>
          {proposal.branch_paused && !details.paused_points?.includes(proposal.kind) &&
            <SeasonalDetourNotice kind={proposal.kind} />}
          {!proposal.branch_paused && !details.paused_points?.length && <p className="act-card__text">
            {appText("Ждём ответа водителя — пока действует прежнее место.", "Йөрөтөүсөнөң яуабын көтәбеҙ — әлегә иҫке урын ҡала.")}
          </p>}
          {proposal.detour_fallback && <p className="act-card__text">{appText("Запасная остановка", "Запас туҡталыш")} · {proposal.detour_fallback}</p>}
          {proposal.detour_fallback && st === "confirmed" && version > 0 && (
            <PassengerDetourCap key={snapshot} bookingId={details.booking_id} proposalId={proposal.proposal_id}
              version={version} kind={proposal.kind} owner={owner} paused={proposal.branch_paused === true} onChanged={onChanged} />
          )}
          <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy}
            onClick={() => withdraw({ proposal_id: proposal.proposal_id, base_version: version })}>
            {retryWithdrawal?.proposal_id === proposal.proposal_id && retryWithdrawal.base_version === version
              ? appText("Повторить", "Ҡабатлау") : appText("Отозвать предложение", "Тәҡдимде кире алыу")}
          </button>
        </>
      ) : editing ? (
        <>
          <MeetingPointPicker
            city={editing === "pickup" ? (details.pickup_stop || details.from_city) : (details.dropoff_stop || details.to_city)}
            title={editing === "pickup" ? appText("Где тебя забрать?", "Һине ҡайҙан алырға?") : appText("Где тебя высадить?", "Һине ҡайҙа төшөрөргә?")}
            value={editValue} disabled={busy} onChange={setEditValue} />
          <div style={{ display: "flex", gap: 8 }}>
            <button type="button" className="btn-primary" style={{ minHeight: 48, flex: 1 }} disabled={busy} aria-busy={busy} onClick={saveEdit}>
              {st === "pending" ? appText("Сохранить место", "Урынды һаҡлау") : appText("Предложить водителю", "Йөрөтөүсегә тәҡдим итеү")}
            </button>
            <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => setEditing(null)}>
              {appText("Отмена", "Кире алыу")}
            </button>
          </div>
        </>
      ) : (
        <>
          {(st === "onboard" ? ["dropoff"] as const : ["pickup", "dropoff"] as const).map((kind) => (
            <button key={kind} type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy}
              onClick={() => {
                setEditValue({
                  lat: (kind === "pickup" ? details.meet_lat : details.alight_lat) ?? undefined,
                  lng: (kind === "pickup" ? details.meet_lng : details.alight_lng) ?? undefined,
                  note: (kind === "pickup" ? details.meet_note : details.alight_note) || undefined,
                  landmark_id: (kind === "pickup" ? details.meet_landmark_id : details.alight_landmark_id) ?? undefined,
                });
                setEditing(kind);
              }}>
              {kind === "pickup" ? appText("Изменить место посадки", "Ултырыу урынын үҙгәртеү") : appText("Изменить место высадки", "Төшөү урынын үҙгәртеү")}
            </button>
          ))}
          {(st === "confirmed" || st === "onboard") && !details.paused_points?.length && (
            <p className="act-card__text">
              {appText("Пока водитель не ответил — действует прежнее место.", "Йөрөтөүсе яуап биргәнсе — иҫке урын ҡала.")}
            </p>
          )}
        </>
      )}
      {busy && <p className="muted" role="status">{appText("Отправляем…", "Ебәрәбеҙ…")}</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
    </div>
  );
}
