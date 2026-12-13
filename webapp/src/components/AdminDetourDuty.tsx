import { useEffect, useRef, useState } from "react";
import type { AdminIncident } from "../api/admin";
import { ApiError, isAccountSession } from "../api/client";
import {
  fetchDetourDuty,
  fetchDetourReserves,
  updateDetourDuty,
  type DetourDutyAction,
  type DetourDutyReserve,
  type DetourDutySession,
  type DetourDutyUpdate,
} from "../api/detourDuty";
import { useLang } from "../i18n/lang";
import { DetourDutyStatus, detourDutyActive } from "./DetourDutyStatus";

export type DetourDutyDraft =
  | { kind: "schedule"; reason: string; when: string }
  | { kind: "offer"; reserve: string };

interface Props {
  incident: AdminIncident;
  owner: DetourDutySession;
  draft?: DetourDutyDraft;
  onDraftChange: (value?: DetourDutyDraft) => void;
  busy: boolean;
  begin: () => boolean;
  end: () => void;
  onSaved: (update: DetourDutyUpdate, action: DetourDutyAction["action"]) => void;
  onVerified: (update: DetourDutyUpdate, signal: AbortSignal, action?: DetourDutyAction) => Promise<void>;
}

type ReserveList = { phase: "loading" | "error" } | { phase: "ready"; list: DetourDutyReserve[] };

function inputTime(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function AdminDetourDuty({ incident, owner, draft, onDraftChange, busy, begin, end, onSaved, onVerified }: Props) {
  const { appText } = useLang();
  const [verified, setVerified] = useState<DetourDutyUpdate>();
  const [requiresVerification, setRequiresVerification] = useState(false);
  const [error, setError] = useState("");
  const [reserveList, setReserveList] = useState<ReserveList>({ phase: "loading" });
  const [reserveAttempt, setReserveAttempt] = useState(0);
  const activeRequest = useRef<AbortController | null>(null);
  const pending = useRef<DetourDutyAction>();
  const zoneLabelId = `detour-duty-zone-${incident.id}`;
  const editor = useRef<HTMLDivElement>(null);
  const { generation, userId } = owner;

  const current = verified && verified.detour_revision > (incident.detour_revision ?? -1) ? verified : incident;
  const { detour_followup: followup, detour_followup_admin: admin, detour_revision: revision } = current;
  const needsReserves = !!admin?.can_update && draft?.kind === "offer" && !requiresVerification;
  const [reserveCallRevision, setReserveCallRevision] = useState<number>();

  useEffect(() => () => activeRequest.current?.abort(), []);
  useEffect(() => { if (draft?.kind) editor.current?.focus(); }, [draft?.kind]);

  useEffect(() => {
    if (!needsReserves) return;
    const controller = new AbortController();
    setReserveCallRevision(revision);
    setReserveList({ phase: "loading" });
    fetchDetourReserves(incident.id, { generation, userId }, controller.signal).then(
      (list) => { if (!controller.signal.aborted) setReserveList({ phase: "ready", list }); },
      () => { if (!controller.signal.aborted) setReserveList({ phase: "error" }); },
    );
    return () => controller.abort();
  }, [incident.id, generation, userId, needsReserves, reserveAttempt, revision]);

  async function readCurrent(signal: AbortSignal) {
    try {
      const fresh = await fetchDetourDuty(incident.id, owner, signal);
      if (signal.aborted || !isAccountSession(owner)) return;
      setVerified(fresh);
      setRequiresVerification(false);
      setError("");
      await onVerified(fresh, signal, pending.current);
      pending.current = undefined;
    } catch {
      if (!signal.aborted && isAccountSession(owner)) {
        setRequiresVerification(true);
        setError(appText("Не получилось обновить разбор. Проверь сеть и попробуй ещё раз.",
                         "Тикшереүҙе яңыртып булманы. Селтәрҙе тикшер ҙә тағы бер тапҡыр ҡара."));
      }
    }
  }

  async function run(action?: DetourDutyAction) {
    if (activeRequest.current || revision == null || !isAccountSession(owner) ||
        (action && requiresVerification) || !begin()) return;
    const controller = new AbortController();
    activeRequest.current = controller;
    setError("");
    try {
      if (!action) {
        await readCurrent(controller.signal);
        return;
      }
      let update: DetourDutyUpdate;
      try {
        update = await updateDetourDuty(incident.id, revision, action, owner, controller.signal);
      } catch (cause) {
        if (controller.signal.aborted || !isAccountSession(owner)) return;
        if (cause instanceof ApiError && cause.status === 422) {
          setError(cause.message || appText("Проверь введённые данные.", "Индергән мәғлүмәттәрҙе тикшер."));
          return;
        }
        pending.current = action;
        setRequiresVerification(true);
        await readCurrent(controller.signal);
        return;
      }
      if (controller.signal.aborted || !isAccountSession(owner)) return;
      onDraftChange(undefined);
      onSaved(update, action.action);
    } finally {
      activeRequest.current = null;
      end();
    }
  }

  if (!followup || !admin || revision == null) return null;
  const active = detourDutyActive(current.status);
  const disabled = busy || requiresVerification;
  const readyReserves = reserveCallRevision === revision && reserveList.phase === "ready" ? reserveList.list : [];
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  function schedule() {
    if (draft?.kind !== "schedule" || !draft.when || !draft.reason.trim()) return;
    const date = new Date(draft.when);
    if (!Number.isFinite(date.getTime()) || inputTime(date) !== draft.when || date.getTime() <= Date.now()) {
      setError(appText("Выбери будущее время сверки.", "Киләсәктәге тикшереү ваҡытын һайла."));
      return;
    }
    void run({ action: "schedule", delay_reason: draft.reason.trim(), next_review_at: date.toISOString() });
  }

  return (
    <div className="act-card detour-duty" role="group" aria-label={appText("Сопровождение разбора", "Тикшереүҙе алып барыу")}>
      {active ? <DetourDutyStatus followup={followup} /> :
        <p className="act-card__text">{appText("Разбор закрыт.", "Тикшереү ябылған.")}</p>}
      {active && admin.offered_to_id != null && (
        <p className="act-card__text">{appText("Ожидает принятия передачи", "Тапшырыуҙы ҡабул итеүҙе көтә")}</p>
      )}
      {active && (
        <div className="act-card__actions">
          {admin.can_claim && (
            <button type="button" className="btn-soft" disabled={disabled} onClick={() => void run({ action: "claim" })}>
              {appText("Принять разбор", "Тикшереүҙе ҡабул итеү")}
            </button>
          )}
          {admin.can_accept && (
            <button type="button" className="btn-soft" disabled={disabled} onClick={() => void run({ action: "accept_handoff" })}>
              {appText("Принять передачу", "Тапшырыуҙы ҡабул итеү")}
            </button>
          )}
          {admin.can_update && !draft && (
            <>
              <button type="button" className="btn-soft" disabled={disabled} onClick={() => {
                const previous = followup.next_review_at ? new Date(followup.next_review_at) : null;
                onDraftChange({
                  kind: "schedule",
                  reason: followup.delay_reason,
                  when: previous && Number.isFinite(previous.getTime()) ? inputTime(previous) : "",
                });
              }}>
                {appText("Назначить следующую сверку", "Киләһе тикшереүҙе билдәләү")}
              </button>
              <button type="button" className="btn-soft" disabled={disabled} onClick={() => {
                setReserveList({ phase: "loading" });
                onDraftChange({ kind: "offer", reserve: "" });
              }}>
                {appText("Предложить передачу", "Тапшырыуҙы тәҡдим итеү")}
              </button>
            </>
          )}
        </div>
      )}
      {active && admin.can_update && draft?.kind === "schedule" && (
        <div className="form" ref={editor} tabIndex={-1} role="group"
          aria-label={appText("Назначить следующую сверку", "Киләһе тикшереүҙе билдәләү")}>
          <label className="field">
            <span className="field__label">{appText("Причина задержки", "Һуңлау сәбәбе")}</span>
            <textarea className="field__input field__area" maxLength={500} rows={3} value={draft.reason} disabled={busy}
              onChange={(event) => onDraftChange({ ...draft, reason: event.target.value })} />
          </label>
          <label className="field">
            <span className="field__label">{appText("Следующая сверка", "Киләһе тикшереү")}</span>
            <input className="field__input" type="datetime-local" value={draft.when} disabled={busy}
              aria-describedby={zoneLabelId} onChange={(event) => onDraftChange({ ...draft, when: event.target.value })} />
          </label>
          <p className="dl-hint" id={zoneLabelId}>{appText("Часовой пояс устройства", "Ҡоролманың сәғәт бүлкәте")} · {zone}</p>
          <div className="act-card__actions">
            <button type="button" className="btn-soft" disabled={busy} onClick={() => onDraftChange(undefined)}>
              {appText("Отмена", "Кире алыу")}
            </button>
            <button type="button" className="btn-primary" disabled={disabled || !draft.when || !draft.reason.trim()} onClick={schedule}>
              {appText("Сохранить сверку", "Тикшереүҙе һаҡлау")}
            </button>
          </div>
        </div>
      )}
      {active && admin.can_update && draft?.kind === "offer" && (
        <div className="form" ref={editor} tabIndex={-1} role="group"
          aria-label={appText("Предложить передачу", "Тапшырыуҙы тәҡдим итеү")}>
          {needsReserves && (reserveCallRevision !== revision || reserveList.phase === "loading") && (
            <p className="act-card__text" role="status">{appText("Загружаем список дежурных…", "Дежурҙар исемлеген йөкләйбеҙ…")}</p>
          )}
          {needsReserves && reserveCallRevision === revision && reserveList.phase === "error" && (
            <>
              <p className="auth__error" role="alert">{appText("Не получилось загрузить список дежурных.", "Дежурҙар исемлеген йөкләп булманы.")}</p>
              <button type="button" className="btn-soft" disabled={busy} onClick={() => {
                setReserveList({ phase: "loading" });
                setReserveAttempt((attempt) => attempt + 1);
              }}>{appText("Повторить", "Ҡабатлау")}</button>
            </>
          )}
          {needsReserves && reserveCallRevision === revision && reserveList.phase === "ready" && !readyReserves.length && (
            <p className="act-card__text">{appText("Нет доступного резерва.", "Буш резервтағы кеше юҡ.")}</p>
          )}
          {needsReserves && readyReserves.length > 0 && (
            <label className="field">
              <span className="field__label">{appText("Резервный дежурный", "Резервтағы дежур кеше")}</span>
              <select className="field__input" value={draft.reserve} disabled={busy}
                onChange={(event) => onDraftChange({ kind: "offer", reserve: event.target.value })}>
                <option value="">{appText("Выбери дежурного", "Дежур кешене һайла")}</option>
                {readyReserves.map((reserve) => (
                  <option key={reserve.id} value={reserve.id}>
                    {reserve.name || appText("Дежурный", "Дежур кеше")} · #{reserve.id}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="act-card__actions">
            <button type="button" className="btn-soft" disabled={busy} onClick={() => onDraftChange(undefined)}>
              {appText("Отмена", "Кире алыу")}
            </button>
            <button type="button" className="btn-primary"
              disabled={disabled || !readyReserves.some((reserve) => String(reserve.id) === draft.reserve)}
              onClick={() => void run({ action: "offer_handoff", reserve_id: Number(draft.reserve) })}>
              {appText("Предложить передачу", "Тапшырыуҙы тәҡдим итеү")}
            </button>
          </div>
        </div>
      )}
      {error && <p className="auth__error" role="alert">{error}</p>}
      {busy && activeRequest.current && (
        <p className="act-card__text" role="status">{appText("Обновляем разбор…", "Тикшереүҙе яңыртабыҙ…")}</p>
      )}
      {requiresVerification && (
        <button type="button" className="btn-soft" disabled={busy} onClick={() => void run()}>
          {appText("Обновить разбор", "Тикшереүҙе яңыртыу")}
        </button>
      )}
    </div>
  );
}
