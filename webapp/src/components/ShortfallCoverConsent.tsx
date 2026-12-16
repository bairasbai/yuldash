import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { getSessionGeneration, isAccountSession } from "../api/client";
import {
  canRetryShortfallCover, checkShortfallCover, closeShortfallCover, prepareShortfallCover, previewShortfallCover,
  sameShortfallCover, submitShortfallCover, type CoverConsentReceipt,
} from "../api/shortfallCoverConsent";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import {
  bookingCommandOwner, readShortfallCoverCommand,
  type BookingCommandOwner, type ShortfallCoverTerms, type SavedShortfallCoverCommand,
} from "../utils/bookingCommandStore";
import { rideshareFareLabel } from "../utils/format";
import AlertDialog from "./AlertDialog";

interface Props {
  bookingId: number;
  version: number;
  advertised: boolean;
  disabled: boolean;
  onAccepted?: () => void;
}

interface View {
  preview?: ShortfallCoverTerms | null;
  savedCommand?: SavedShortfallCoverCommand;
  receipt?: CoverConsentReceipt;
  rejected?: boolean;
}

export function ShortfallCoverConsent(props: Props) {
  const { user } = useAuth();
  const owner = bookingCommandOwner(user, getSessionGeneration());
  if (!owner || !isAccountSession(owner)) return null;
  return <CoverControl {...props} owner={owner} key={JSON.stringify([owner.namespace, owner.generation])} />;
}

function CoverControl({ bookingId, version, advertised, disabled, onAccepted, owner: identity }: Props & { owner: BookingCommandOwner }) {
  const [owner] = useState(identity);
  const { appText } = useLang();
  const descriptionId = useId();
  const lifetime = useRef<AbortController>();
  const operation = useRef<AbortSignal>();
  const available = useRef(false);
  available.current = advertised && !disabled;
  const [view, setView] = useState<View>();
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [dialog, setDialog] = useState<ShortfallCoverTerms>();
  useLayoutEffect(() => () => lifetime.current?.abort(), []);

  const current = useCallback((signal: AbortSignal) => !signal.aborted && isAccountSession(owner), [owner]);
  const refresh = useCallback(async (signal: AbortSignal) => {
    if (!current(signal) || operation.current === signal) return;
    operation.current = signal;
    setBusy(true);
    setFailed(false);
    try {
      const command = await readShortfallCoverCommand(owner, bookingId);
      if (!current(signal)) return;
      if (command) setView({ savedCommand: command });
      const result = command ? await checkShortfallCover(owner, command, signal) : undefined;
      if (!current(signal)) return;
      const receipt = result?.state === "saved" ? result.receipt : undefined;
      if (receipt) {
        setView({ receipt });
        if (command?.state === "unknown") onAccepted?.();
      }
      const preview = advertised ? await previewShortfallCover(owner, bookingId, signal) : null;
      if (current(signal)) setView({ preview, receipt, savedCommand: result?.state === "unseen" ? command : undefined,
        rejected: result?.state === "rejected" });
    } catch {
      if (current(signal)) setFailed(true);
    } finally {
      if (operation.current === signal) operation.current = undefined;
      if (current(signal)) setBusy(false);
    }
  }, [advertised, bookingId, current, onAccepted, owner]);

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    setDialog(undefined);
    void refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  async function confirm(terms: ShortfallCoverTerms) {
    const signal = lifetime.current?.signal;
    if (!signal || !current(signal) || !available.current || operation.current === signal ||
        !canOffer || !sameShortfallCover(terms, preview)) return;
    operation.current = signal;
    setBusy(true);
    setFailed(false);
    try {
      const pending = command ?? await prepareShortfallCover(owner, bookingId, version, terms, signal);
      if (!current(signal)) return;
      setDialog(undefined);
      if (!pending) {
        setFailed(true);
        return;
      }
      setView({ savedCommand: pending, receipt: view?.receipt });
      const result = await submitShortfallCover(owner, pending, version, signal, () => available.current);
      if (!current(signal)) return;
      if (result.state === "saved") {
        setView({ receipt: result.receipt });
        onAccepted?.();
      } else {
        const preview = advertised ? await previewShortfallCover(owner, bookingId, signal) : null;
        if (current(signal)) setView({ preview, receipt: view?.receipt, savedCommand: result.state === "unseen" ? pending : undefined,
          rejected: result.state === "rejected" });
      }
    } catch {
      if (current(signal)) setFailed(true);
    } finally {
      if (operation.current === signal) operation.current = undefined;
      if (current(signal)) setBusy(false);
    }
  }

  const command = view?.savedCommand?.state === "unknown" ? view.savedCommand : undefined;
  const preview = advertised && !failed ? view?.preview : undefined;
  const retry = command && preview && canRetryShortfallCover(command, version) && sameShortfallCover(command.terms, preview);
  const canCloseAttempt = command && !busy && !retry &&
    (!canRetryShortfallCover(command, version) || !advertised || preview !== undefined);
  const canOffer = preview && (!view?.receipt || !sameShortfallCover(view.receipt, preview)) && (!command || retry);

  async function closeAttempt(saved: SavedShortfallCoverCommand) {
    const signal = lifetime.current?.signal;
    if (!signal || !current(signal) || operation.current === signal || !canCloseAttempt) return;
    operation.current = signal;
    setBusy(true);
    setFailed(false);
    try {
      const result = await closeShortfallCover(owner, saved, signal);
      if (!current(signal)) return;
      if (result.state === "saved") {
        setView({ receipt: result.receipt });
        onAccepted?.();
      } else if (result.state === "rejected") {
        operation.current = undefined;
        await refresh(signal);
      }
    } catch {
      if (current(signal)) setFailed(true);
    } finally {
      if (operation.current === signal) operation.current = undefined;
      if (current(signal)) setBusy(false);
    }
  }

  if (!isAccountSession(owner) || (!advertised && !view?.savedCommand && !view?.receipt && !view?.rejected)) return null;
  const title = appText("Полный вклад за заезд", "Өҫтәмә инеү өсөн тулы өлөш");
  const pointLabel = (side: "pickup" | "dropoff") => side === "pickup" ? appText("Посадка", "Ултырыу") : appText("Высадка", "Төшөү");
  const close = () => { if (!busy) setDialog(undefined); };

  return <>
    {busy && <p className="muted" role="status">{appText("Проверяем согласие…", "Ризалыҡты тикшерәбеҙ…")}</p>}
    {view?.receipt && <p className="act-card__text" role="status">
      {appText("Согласие сохранено", "Ризалыҡ һаҡланды")} · {rideshareFareLabel(view.receipt.total_rubles)}
    </p>}
    {failed && <p className="form-error" role="alert">{appText("Не получилось проверить согласие", "Ризалыҡты тикшереп булманы")}</p>}
    {view?.rejected && <p className="muted" role="status">{appText("Условия вклада изменились", "Өлөш шарттары үҙгәрҙе")}</p>}
    {command && !busy && !failed && <p className="muted" role="status">
      {appText("Результат пока неизвестен", "Һөҙөмтә әлегә билдәһеҙ")}
    </p>}
    {!command && !view?.receipt && advertised && preview === null && !busy && <p className="muted" role="status">
      {appText("Согласие на полный вклад сейчас недоступно", "Тулы өлөшкә ризалашыу әле мөмкин түгел")}
    </p>}
    <div className="act-card__actions">
      {canOffer && <button type="button" className="btn-ghost" style={{ minHeight: 48 }}
        disabled={disabled || busy} onClick={() => setDialog(preview)}>
        {command ? appText("Повторить отправку", "Яңынан ебәреү") : title}
      </button>}
      {canCloseAttempt && <button type="button" className="btn-ghost" style={{ minHeight: 48 }}
        onClick={() => void closeAttempt(command)}>{appText("Закрыть попытку", "Маташыуҙы ябыу")}</button>}
      {(failed || command) && <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy}
        onClick={() => { if (lifetime.current) void refresh(lifetime.current.signal); }}>
        {appText("Проверить ещё раз", "Тағы бер тикшерергә")}
      </button>}
    </div>
    {dialog && advertised && <AlertDialog modal title={title} descriptionId={descriptionId}
      text={dialog.sides.map(pointLabel).join(" · ") + " · " + rideshareFareLabel(dialog.total_rubles)}
      confirm={{ label: appText("Согласиться", "Ризалашырға"), disabled: disabled || !canOffer || !sameShortfallCover(dialog, preview),
        busy, onClick: () => void confirm(dialog) }}
      dismiss={{ label: appText("Отмена", "Баш тартыу"), disabled: busy, onClick: close }} onClose={close} />}
  </>;
}
