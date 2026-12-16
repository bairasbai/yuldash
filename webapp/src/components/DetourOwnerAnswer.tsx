import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import {
  canRepeatDetourOwnerAnswer, checkDetourOwnerAnswer, detourOwnerOutcomes, prepareDetourOwnerAnswer,
  retryDetourOwnerAnswer, sameDetourAnswerTarget, sendDetourOwnerAnswer, type DetourOwnerAnswerReceipt,
  type DetourOwnerAnswerResult, type DetourOwnerAnswerTarget, type DetourOwnerOutcome,
} from "../api/detourOwnerAnswers";
import type { DetourKind } from "../api/bookingDetour";
import { useLang } from "../i18n/lang";
import {
  bookingCommandOwner, readDetourOwnerCommand, type BookingCommandOwner, type SavedDetourOwnerCommand,
} from "../utils/bookingCommandStore";
import { detourKindLabel, detourOwnerOutcomeLabel } from "../utils/detourIncident";
import AlertDialog from "./AlertDialog";

interface Props {
  bookingId: number;
  kind: DetourKind;
  target?: DetourOwnerAnswerTarget;
  disabled?: boolean;
  caseId?: number;
  fulfilled?: boolean;
  onRefresh?: () => void | Promise<void>;
}

export function DetourOwnerAnswer(props: Props) {
  const { user } = useAuth();
  const generation = getSessionGeneration();
  const owner = bookingCommandOwner(user, generation);
  return owner && <OwnerAnswerControl key={JSON.stringify([owner.namespace, generation, props.bookingId, props.kind])}
    {...props} owner={owner} />;
}

function OwnerAnswerControl({ owner, bookingId, kind, target, disabled, caseId, fulfilled, onRefresh }: Props & { owner: BookingCommandOwner }) {
  const { appText } = useLang();
  const radioName = useId();
  const descriptionId = useId();
  const lifetime = useRef<AbortController>();
  const running = useRef(false);
  const [saved, setSaved] = useState<SavedDetourOwnerCommand | null>();
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [readFailure, setReadFailure] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [receipt, setReceipt] = useState<DetourOwnerAnswerReceipt>();
  const [draft, setDraft] = useState<{ target: DetourOwnerAnswerTarget; outcome?: DetourOwnerOutcome; contacted: boolean }>();

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    setReadFailure(false);
    setSaved(undefined);
    readDetourOwnerCommand(owner, bookingId, kind)
      .then(async command => {
        const signal = controller.signal;
        if (!current(signal)) return;
        if (!command) { setSaved(null); return; }
        try {
          const result = await checkDetourOwnerAnswer(owner, command, signal);
          if (!current(signal)) return;
          if (result.state === "unseen") setSaved(command);
          else await showResult(result);
        } catch (failure) {
          if (!current(signal)) return;
          setSaved(command);
          showFailure(failure);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted && isAccountSession(owner)) setReadFailure(true);
      });
    return () => controller.abort();
  }, [owner.namespace, owner.generation, bookingId, kind, loadAttempt]);

  const current = (signal: AbortSignal) => !signal.aborted && isAccountSession(owner);
  const changed = appText("Сведения о заезде изменились. Открой ответ заново.",
    "Өҫтәмә инеү мәғлүмәттәре үҙгәрҙе. Яуапты яңынан ас.");

  function showFailure(failure: unknown) {
    setError(failure instanceof ApiError && failure.message ? failure.message
      : appText("Не получилось проверить ответ. Проверь сеть и повтори.", "Яуапты тикшереп булманы. Селтәрҙе тикшереп ҡабатла."));
  }

  async function showResult(result: DetourOwnerAnswerResult) {
    if (result.state === "unseen") {
      setNote(appText("Результат пока неизвестен.", "Һөҙөмтә әлегә билдәһеҙ."));
      return;
    }
    if (result.state === "changed") {
      setError(changed);
      await onRefresh?.();
      return;
    }
    setSaved(null);
    if (result.state === "applied") setReceipt(result.receipt);
    if (result.state === "closed") setNote(appText("Запрос закрыт без выполнения.", "Һорау башҡарылмайынса ябылды."));
    if (result.state === "gone") setNote(appText("Результат больше недоступен.", "Һөҙөмтә бүтән асыҡ түгел."));
    if (result.state === "rejected") setError(result.reason?.message || changed);
    await onRefresh?.();
  }

  async function send(mode: "new" | "check" | "retry" | "close") {
    const signal = lifetime.current?.signal;
    if (!signal || !current(signal) || running.current || saved === undefined) return;
    running.current = true;
    setBusy(true);
    setError("");
    setNote("");
    try {
      let command = saved;
      if (mode === "new") {
        if (disabled || !draft?.outcome || !sameDetourAnswerTarget(draft.target, target)) return;
        const reserved = await prepareDetourOwnerAnswer(owner, draft.target, draft.outcome, draft.contacted, signal);
        if (!current(signal)) return;
        if (!reserved) {
          const present = await readDetourOwnerCommand(owner, bookingId, kind);
          if (!current(signal)) return;
          setSaved(present ?? null);
          if (present) setDraft(undefined);
          else setError(appText("Не получилось сохранить запрос. Повтори попытку.",
            "Һорауҙы һаҡлап булманы. Ҡабатлап ҡара."));
          return;
        }
        command = reserved;
        setSaved(command);
        setDraft(undefined);
      }
      if (!command) return;
      let result = mode === "new" ? await sendDetourOwnerAnswer(owner, command, signal)
        : mode === "retry" ? await retryDetourOwnerAnswer(owner, command, signal, caseId)
          : await checkDetourOwnerAnswer(owner, command, signal);
      if (mode === "close" && result.state === "unseen" && current(signal)) {
        result = await checkDetourOwnerAnswer(owner, command, signal, true);
      }
      if (!current(signal)) return;
      await showResult(result);
    } catch (failure) {
      if (!current(signal)) return;
      showFailure(failure);
    } finally {
      running.current = false;
      if (current(signal)) setBusy(false);
    }
  }

  if (!isAccountSession(owner) || (!target && !saved && !receipt && !note && !error)) return null;
  const title = appText("Как прошёл заезд?", "Өҫтәмә инеү нисек үтте?");
  const point = detourKindLabel(kind, appText);
  const entry = appText("Ответить за пассажира", "Юлсы өсөн яуап биреү");
  const validityChanged = !!draft && !sameDetourAnswerTarget(draft.target, target);
  const requiresContact = draft?.outcome !== undefined && draft.outcome !== "cannot_verify";
  const closeDialog = () => { if (!running.current) { setDraft(undefined); setError(""); } };
  return <>
    {busy && <p className="muted" role="status">{appText("Проверяем ответ…", "Яуапты тикшерәбеҙ…")}</p>}
    {note && <p className="act-card__text" role="status">{note}</p>}
    {error && <p className="form-error" role="alert">{error}</p>}
    {receipt && !(fulfilled && receipt.effect === "fulfilled") && <>
      <p className="act-card__text" role="status">{receipt.effect === "under_review"
        ? appText("Ответ добавлен в разбор.", "Яуап тикшереүгә өҫтәлде.")
        : receipt.effect === "recorded" ? appText("Ответ сохранён.", "Яуап һаҡланды.")
          : appText("Выполнение заезда подтверждено.", "Өҫтәмә инеүҙең үтәлеүе раҫланды.")}</p>
      {receipt.incident_id != null && caseId === undefined && <Link to={`/incidents/${receipt.incident_id}`} className="btn-ghost" style={{ minHeight: 48 }}>
        {appText("Открыть разбор", "Тикшереүҙе асыу")}
      </Link>}
    </>}
    {readFailure ? <>
      <p className="form-error" role="alert">{appText("Не получилось открыть сохранённый запрос.", "Һаҡланған һорауҙы асып булманы.")}</p>
      <button type="button" className="btn-ghost" style={{ minHeight: 48 }} onClick={() => setLoadAttempt(value => value + 1)}>
        {appText("Повторить", "Ҡабатлау")}
      </button>
    </> : saved === undefined && <p className="muted" role="status">{appText("Загружаем ответ…", "Яуапты тейәйбеҙ…")}</p>}
    {saved && <div className="act-card__actions">
      <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => void send("check")}>
        {appText("Проверить результат", "Һөҙөмтәне тикшереү")}
      </button>
      {canRepeatDetourOwnerAnswer(saved) && <button type="button" className="btn-ghost" style={{ minHeight: 48 }}
        disabled={busy} onClick={() => void send("retry")}>{appText("Повторить отправку", "Яңынан ебәреү")}</button>}
      <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy} onClick={() => void send("close")}>
        {appText("Закрыть запрос", "Һорауҙы ябыу")}
      </button>
    </div>}
    {!saved && saved !== undefined && target && <button type="button" className="btn-primary" style={{ minHeight: 48 }}
      disabled={disabled || busy || readFailure} aria-label={`${entry}. ${point}`} onClick={() => {
        setError("");
        setNote("");
        setDraft({ target, contacted: false });
      }}>{entry}</button>}
    {draft && <AlertDialog modal title={title} panelClassName="detour-owner-answer-dialog" text={draft.target.expected_detour_revision === null
      ? point
      : appText(`${point}. Ответ добавится в разбор.`, `${point}. Яуап тикшереүгә өҫтәлер.`)}
      descriptionId={descriptionId} onClose={closeDialog}
      confirm={{ label: appText("Отправить ответ", "Яуапты ебәреү"), disabled: disabled || validityChanged ||
        !draft.outcome || (requiresContact && !draft.contacted), busy, onClick: () => void send("new") }}
      dismiss={{ label: appText("Отмена", "Баш тартыу"), disabled: busy, onClick: closeDialog }}>
      <div role="group" aria-label={title} style={{ display: "grid", gap: "var(--space-sm)" }}>
        {detourOwnerOutcomes.map(outcome => <label className="choice-row" key={outcome}>
          <input type="radio" className="checkbox" name={radioName} checked={draft.outcome === outcome}
            disabled={busy || (outcome === "cannot_verify" && draft.target.expected_owner_response_version > 0)}
            onChange={() => setDraft({ ...draft, outcome, contacted: false })} />
          <span>{detourOwnerOutcomeLabel(outcome, appText)}</span>
        </label>)}
      </div>
      {requiresContact && <label className="choice-row">
        <input type="checkbox" className="checkbox" checked={draft.contacted} disabled={busy}
          onChange={event => setDraft({ ...draft, contacted: event.currentTarget.checked })} />
        <span>{appText("Я связался с пассажиром", "Юлсы менән бәйләнешкә индем")}</span>
      </label>}
      {validityChanged && <p className="form-error" role="alert">{changed}</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
    </AlertDialog>}
  </>;
}
