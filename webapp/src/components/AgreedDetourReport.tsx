import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, getSessionGeneration } from "../api/client";
import { createIncident, type DetourReference } from "../api/incidents";
import { useLang } from "../i18n/lang";
import { DETOUR_TYPE, detourKindLabel } from "../utils/detourIncident";
import { IconFlag } from "./Icons";

interface ReportAttempt {
  detour: DetourReference;
  description: string;
}

function optionKey(option: DetourReference): string {
  return JSON.stringify([option.kind, option.proposal_id, option.proposal_version]);
}

export default function AgreedDetourReport({
  bookingId, driverId, generation, options, onRefresh,
}: {
  bookingId: number;
  driverId: number;
  generation: string;
  options?: DetourReference[];
  onRefresh: (signal: AbortSignal) => Promise<boolean>;
}) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState("");
  const [text, setText] = useState("");
  const [uncertain, setUncertain] = useState<ReportAttempt | null>(null);
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const activeRequest = useRef<AbortController | null>(null);
  const eligible = Array.isArray(options) ? options : [];
  const selected = eligible.find(option => optionKey(option) === choice);
  const mustRefresh = needsRefresh || (!!choice && !selected);

  useEffect(() => () => activeRequest.current?.abort(), []);

  function beginRequest() {
    if (activeRequest.current || getSessionGeneration() !== generation) return null;
    const controller = new AbortController();
    activeRequest.current = controller;
    setBusy(true);
    setError("");
    return controller;
  }

  function current(controller: AbortController) {
    return !controller.signal.aborted && getSessionGeneration() === generation;
  }

  function endRequest(controller: AbortController) {
    if (activeRequest.current === controller) activeRequest.current = null;
    if (current(controller)) setBusy(false);
  }

  async function refresh() {
    const controller = beginRequest();
    if (!controller) return;
    try {
      const refreshed = await onRefresh(controller.signal);
      if (!current(controller)) return;
      if (refreshed) {
        setChoice("");
        setNeedsRefresh(false);
      } else {
        setError(appText("Не получилось обновить бронь. Попробуй ещё раз.",
          "Бронде яңыртып булманы. Тағы бер тапҡыр ҡара."));
      }
    } finally {
      endRequest(controller);
    }
  }

  async function send() {
    if (!uncertain && (!selected || !text.trim() || mustRefresh)) return;
    const attempt = uncertain ?? (selected && {
      detour: { kind: selected.kind, proposal_id: selected.proposal_id, proposal_version: selected.proposal_version },
      description: text.trim(),
    });
    if (!attempt) return;
    const controller = beginRequest();
    if (!controller) return;
    try {
      const incident = await createIncident({
        respondent_id: driverId, booking_id: bookingId, type: DETOUR_TYPE, ...attempt,
      }, { signal: controller.signal, _generation: generation });
      if (!current(controller)) return;
      if (!Number.isSafeInteger(incident.id) || incident.id < 1) throw new Error("Missing incident identifier");
      navigate(`/incidents/${incident.id}`);
    } catch (refusal) {
      if (!current(controller)) return;
      if (refusal instanceof ApiError && refusal.status >= 400 && refusal.status < 500 &&
          refusal.status !== 408 && refusal.status !== 429) {
        setUncertain(null);
        if (refusal.status === 409) {
          setChoice("");
          setNeedsRefresh(true);
        }
        setError(refusal.message || appText("Не получилось открыть разбор.", "Ҡарауҙы асып булманы."));
      } else {
        setUncertain(attempt);
        setError(appText("Подтверждение не пришло. Можно повторить ту же отправку.",
          "Раҫлау килмәне. Шул уҡ мөрәжәғәтте ҡабат ебәрергә була."));
      }
    } finally {
      endRequest(controller);
    }
  }

  if (!open && eligible.length === 0) return null;
  return (
    <section className="act-card" aria-label={appText("Согласованный заезд", "Килешелгән өҫтәмә инеү")}>
      <div className="act-card__title">
        <IconFlag size={18} /> {appText("Согласованный заезд", "Килешелгән өҫтәмә инеү")}
      </div>
      {open ? (
        <>
          {!uncertain && eligible.length > 0 && (
            <div className="inc-resolve__choices" role="radiogroup"
              aria-label={appText("Какой заезд сорвался?", "Ҡайһы өҫтәмә инеү өҙөлдө?")}>
              {eligible.map(option => (
                <button key={optionKey(option)} type="button" role="radio"
                  className={"choice-row choice-row--sm" + (choice === optionKey(option) ? " is-on" : "")}
                  aria-checked={choice === optionKey(option)} disabled={busy || mustRefresh}
                  onClick={() => { setChoice(optionKey(option)); setError(""); }}>
                  {detourKindLabel(option.kind, appText)}
                </button>
              ))}
            </div>
          )}
          <label className="field">
            <span className="field__label">{appText("Как было", "Нисек булды")}</span>
            <textarea className="field__input field__area" rows={3} maxLength={2000}
              value={text} onChange={event => setText(event.target.value)} disabled={busy || !!uncertain} />
          </label>
          {!uncertain && eligible.length === 0 && !mustRefresh && (
            <p className="act-card__text" role="status">
              {appText("По этой брони сейчас нет заезда, по которому можно открыть разбор.",
                "Был бронь буйынса әлегә ҡарауға алырлыҡ өҫтәмә инеү юҡ.")}
            </p>
          )}
          {error && <p className="auth__error" role="alert">{error}</p>}
          <div className="settings-confirm__row">
            <button type="button" className="btn-ghost" disabled={busy} onClick={() => {
              setOpen(false);
              setChoice("");
              setText("");
              setUncertain(null);
              setError("");
            }}>
              {appText("Закрыть форму", "Форманы ябыу")}
            </button>
            {mustRefresh && !uncertain ? (
              <button type="button" className="btn-primary" disabled={busy} onClick={() => void refresh()}>
                {appText("Обновить бронь", "Бронде яңыртыу")}
              </button>
            ) : (
              <button type="button" className="btn-primary" onClick={() => void send()}
                disabled={busy || (!uncertain && (!selected || !text.trim()))}>
                {busy ? appText("Отправляем…", "Ебәрәбеҙ…")
                  : uncertain ? appText("Повторить отправку", "Ҡабат ебәреү")
                  : appText("Открыть разбор", "Ҡарауҙы асыу")}
              </button>
            )}
          </div>
        </>
      ) : (
        <button type="button" className="btn-soft btn-soft--sm" onClick={() => setOpen(true)}>
          {appText("Сообщить о сорванном заезде", "Өҙөлгән өҫтәмә инеү тураһында хәбәр итеү")}
        </button>
      )}
    </section>
  );
}
