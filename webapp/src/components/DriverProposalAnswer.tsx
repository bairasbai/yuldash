import { useEffect, useRef, useState } from "react";
import { answerMeetingPoint, type DriverBookingRow } from "../api/bookings";
import { fetchBookingDetour, isDetourOutcomeUncertain, readMeetingSnapshot, sendDetourWrite } from "../api/bookingDetour";
import { ApiError, getAccountSession, isAccountSession } from "../api/client";
import { useLang } from "../i18n/lang";

type AnswerBooking = Pick<DriverBookingRow, "booking_id" | "status" | "meeting_proposal" | "meeting_version">;
interface Answer {
  proposal_id: string;
  base_version: number;
  accept: boolean;
  confirm_detour?: true;
  detour: boolean;
}

export function DriverProposalAnswer({ b, onDone }: { b: AnswerBooking; onDone: () => void }) {
  const { appText } = useLang();
  const [owner] = useState(getAccountSession);
  const lifetime = useRef<AbortController | null>(null);
  const sending = useRef(false);
  const proposal = b.meeting_proposal;
  const version = b.meeting_version ?? 0;
  const snapshot = JSON.stringify([proposal?.proposal_id, version, b.status]);
  const currentSnapshot = useRef(snapshot);
  currentSnapshot.current = snapshot;
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ snapshot: string; error?: string; retry?: Answer; saved?: boolean }>();
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => controller.abort();
  }, []);
  if (!owner || !isAccountSession(owner) || !proposal || (b.status !== "confirmed" && b.status !== "onboard")) return null;
  const { error, retry, saved } = result?.snapshot === snapshot ? result : {};
  if (saved) return null;
  const fallback = proposal.detour_fallback;

  function answer(accept: boolean) {
    if (!proposal) return;
    void send({ proposal_id: proposal.proposal_id, base_version: version, accept,
      detour: Boolean(fallback), ...(fallback && accept ? { confirm_detour: true } : {}) });
  }

  async function send(command: Answer) {
    const signal = lifetime.current?.signal;
    if (!owner || !signal || signal.aborted || !isAccountSession(owner) || sending.current) return;
    const current = () => !signal.aborted && isAccountSession(owner) && currentSnapshot.current === snapshot;
    sending.current = true;
    setBusy(true);
    setResult(undefined);
    const { detour, ...body } = command;
    try {
      if (detour) await sendDetourWrite(b.booking_id, owner, signal, { path: "meeting-point/answer", body });
      else await answerMeetingPoint(b.booking_id, body.proposal_id, body.base_version, body.accept, { signal, _generation: owner.generation });
      if (!current()) return;
      setResult({ snapshot, saved: true });
      onDone();
    } catch (error) {
      if (!current()) return;
      const message = error instanceof ApiError ? error.message : appText("Не получилось отправить ответ. Повтори попытку.", "Яуапты ебәреп булманы. Ҡабатлап ҡара.");
      if (!detour) {
        setResult({ snapshot, error: message, retry: command });
        if (error instanceof ApiError && error.code === "meeting_point_stale") onDone();
        return;
      }
      const uncertain = isDetourOutcomeUncertain(error);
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
      {!proposal.point?.clear && proposal.point?.lat != null && proposal.point?.lng != null && (
        <a
          href={`https://yandex.ru/maps/?rtext=~${proposal.point.lat},${proposal.point.lng}&rtt=auto`}
          target="_blank" rel="noopener noreferrer"
          style={{ minHeight: 48, display: "inline-flex", alignItems: "center" }}
        >
          {appText("На карте →", "Картала →")}
        </a>
      )}
      {busy && <p role="status">{appText("Отправляем…", "Ебәрәбеҙ…")}</p>}
      {error && <div role="alert">
        <p>{error}</p>
        {retry && <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => retry && void send(retry)}>
          {appText("Повторить", "Ҡабатлау")}
        </button>}
      </div>}
      <div style={{ display: "flex", gap: 8 }}>
        <button type="button" className="btn-primary" style={{ minHeight: 48, flex: 1 }} disabled={busy || Boolean(retry)}
          onClick={() => void answer(true)}>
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
