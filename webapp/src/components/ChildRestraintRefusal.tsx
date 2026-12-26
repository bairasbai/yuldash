import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useAuth } from "../auth/AuthProvider";
import { getSessionGeneration } from "../api/client";
import { useLang } from "../i18n/lang";
import { bookingCommandOwner } from "../utils/bookingCommandStore";
import { useDriverBookingDecisions } from "../utils/useDriverBookingDecisions";
import AlertDialog from "./AlertDialog";

export function ChildRestraintRefusal({ bookingId, available, disabled, onChanged, onBlocked }: {
  bookingId: number;
  available: boolean;
  disabled?: boolean;
  onChanged: () => void;
  onBlocked: (blocked: boolean) => void;
}) {
  const { appText } = useLang();
  const { user } = useAuth();
  const generation = getSessionGeneration();
  const owner = useMemo(() => bookingCommandOwner(user, generation), [user, generation]);
  const changed = useCallback(() => onChanged(), [onChanged]);
  const decisions = useDriverBookingDecisions(owner, changed);
  const pending = decisions.pending.find(row => row.bookingId === bookingId);
  const [asking, setAsking] = useState(false);
  const blocked = decisions.busy || decisions.loadError || Boolean(pending);
  const blockedListener = useRef(onBlocked);
  blockedListener.current = onBlocked;
  useEffect(() => { blockedListener.current(blocked); }, [blocked]);
  useEffect(() => () => blockedListener.current(false), []);
  if (!available && !pending && !decisions.loadError && !decisions.note) return null;
  return <section className="act-card">
    {available && !pending && <button type="button" className="btn-ghost" disabled={disabled || blocked}
      onClick={() => setAsking(true)}>{appText("Нет подходящего детского кресла", "Балаға яраҡлы ултырғыс юҡ")}</button>}
    {asking && <AlertDialog modal title={appText("Отказаться от посадки?", "Ултыртыуҙан баш тартырғамы?")}
      text={appText("Отменим бронь без штрафа водителю. Случай проверит модератор", "Бронь йөрөтөүсе өсөн штрафһыҙ кире алынасаҡ. Осраҡты модератор ҡараясаҡ")}
      onClose={() => setAsking(false)}
      confirm={{ label: appText("Отказаться и открыть разбор", "Баш тартырға һәм тикшереү асырға"), tone: "danger",
        onClick: () => { setAsking(false); if (!disabled && !blocked) void decisions.answer(bookingId, "child_restraint_refusal"); } }}
      dismiss={{ label: appText("Назад", "Артҡа"), onClick: () => setAsking(false) }} />}
    {pending && <div className="act-card__actions">
      <button type="button" className="btn-ghost" disabled={decisions.busy} onClick={() => void decisions.check(pending)}>
        {appText("Проверить", "Тикшереү")}</button>
      {Date.now() >= pending.createdAt && Date.now() - pending.createdAt < 24 * 60 * 60 * 1000 &&
        <button type="button" className="btn-ghost" disabled={decisions.busy} onClick={() => void decisions.repeat(pending)}>
          {appText("Повторить отправку", "Ебәреүҙе ҡабатлау")}</button>}
      <button type="button" className="btn-ghost" disabled={decisions.busy} onClick={() => void decisions.check(pending, true)}>
        {appText("Закрыть запрос", "Һорауҙы ябыу")}</button>
    </div>}
    {decisions.loadError && <button type="button" className="btn-ghost" onClick={decisions.retryLoad}>
      {appText("Повторить проверку", "Тикшереүҙе ҡабатлау")}</button>}
    {decisions.note && <p role="status">{decisions.note}</p>}
  </section>;
}
