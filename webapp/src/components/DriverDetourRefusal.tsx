import { useId, useLayoutEffect, useRef, useState } from "react";
import { getSessionGeneration, isAccountSession } from "../api/client";
import type { DetourKind } from "../api/bookingDetour";
import {
  answerRefusal, refusalCommandAvailable, sameRefusalCommand, startRefusal, type RefusalCommand, type RefusalDecision, type RefusalRole,
} from "../api/driverDetourRefusal";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { bookingCommandOwner, type BookingCommandOwner } from "../utils/bookingCommandStore";
import { rideshareFareLabel } from "../utils/format";
import { useDriverDetourRefusal } from "../utils/useDriverDetourRefusal";
import AlertDialog from "./AlertDialog";

interface Props {
  bookingId: number;
  role: RefusalRole;
  canCheckCurrent: boolean;
  scope: string;
  onChanged: (acceptedKind: DetourKind | undefined, decision: RefusalDecision) => void;
}

export function DriverDetourRefusal(props: Props) {
  const { user } = useAuth();
  const owner = bookingCommandOwner(user, getSessionGeneration());
  if (!owner || !isAccountSession(owner)) return null;
  return <RefusalCard key={JSON.stringify([owner.namespace, owner.generation, props.bookingId, props.role])}
    {...props} owner={owner} />;
}

function RefusalCard({ owner: identity, bookingId, role, scope, canCheckCurrent, onChanged }: Props & { owner: BookingCommandOwner }) {
  const [owner] = useState(identity);
  const { appText } = useLang();
  const descriptionId = useId();
  const status = useRef<HTMLParagraphElement>(null);
  const focusWhenSaved = useRef(false);
  const [selection, setSelection] = useState<{ scope: string; command: RefusalCommand }>();
  const { view, busy, failed, advertised, check, confirm, retry } = useDriverDetourRefusal(owner, bookingId, role, scope, canCheckCurrent, onChanged);
  const fresh = canCheckCurrent ? view.fresh : null;
  const pending = fresh?.pending;
  const targets = role === "driver" && !pending ? fresh?.targets ?? [] : [];
  const receipt = view.receipt;
  const selected = selection?.scope === scope && canCheckCurrent ? selection.command : undefined;
  const recordedPoint = pending ?? receipt;
  useLayoutEffect(() => setSelection(undefined), [scope]);

  useLayoutEffect(() => {
    if (!busy && !view.saved?.attempt && focusWhenSaved.current && status.current) {
      status.current.focus({ preventScroll: true });
      focusWhenSaved.current = false;
    }
  }, [busy, pending, receipt, view.saved?.attempt]);

  if (!isAccountSession(owner) || (!recordedPoint && !targets.length && !view.saved?.attempt &&
      !view.outdated && !selected && !(failed && (canCheckCurrent || view.saved)) && !(advertised && busy))) return null;

  const refusalLabel = appText("Не смогу выполнить согласованный заезд", "Килешелгән өҫтәмә инеүҙе үтәй алмаясаҡмын");
  const noSurcharge = appText("Без доплаты за заезд", "Өҫтәмә инеү өсөн өҫтәп түләүһеҙ");
  const junctionLabel = appText("Поехать от развилки", "Юл айырсағынан барыу");
  const cancelLabel = appText("Отменить бронь без штрафа", "Бронде штрафһыҙ кире алырға");
  const decisionLabel = (decision: RefusalDecision) => decision === "junction" ? junctionLabel : cancelLabel;
  const kindLabel = (kind: DetourKind) => kind === "pickup" ? appText("Посадка", "Ултырыу") : appText("Высадка", "Төшөү");
  const disabled = busy || failed || Boolean(view.saved?.attempt);
  const open = (command: RefusalCommand) => setSelection({ scope, command });
  const close = () => setSelection(undefined);
  const selectedDecision = selected?.path === "/answer" ? selected.body.decision : undefined;
  const price = recordedPoint ? rideshareFareLabel(recordedPoint.base_price_rubles) : "";
  const tripPrice = appText(`Основная цена поездки — ${price}`, `Сәфәрҙең төп хаҡы — ${price}`);
  const receiptLabel = receipt?.decision === "junction" ? appText("Развилка подтверждена", "Юл айырсағы раҫланды")
    : receipt?.decision === "cancel_without_penalty" ? appText("Бронь отменена без штрафа", "Бронь штрафһыҙ кире алынды")
      : appText("Отказ водителя сохранён", "Йөрөтөүсе баш тартыуы тураһында яҙма һаҡланды");

  return <section className="act-card" data-detour-driver-refusal={bookingId}>
    {recordedPoint && <>
      <p className="act-card__title" role="status" tabIndex={-1} ref={status}
        data-refusal-receipt={receipt || role === "driver" ? "" : undefined}>
        {pending && role === "passenger"
          ? appText("Водитель отказался от согласованного заезда", "Йөрөтөүсе килешелгән өҫтәмә инеүҙән баш тартты")
          : receiptLabel}
      </p>
      <p className="act-card__text">
        {kindLabel(recordedPoint.kind)}
        {(pending?.junction_stop ?? (receipt?.decision === "junction" ? receipt.junction_stop : null)) &&
          ` · ${pending?.junction_stop ?? receipt?.junction_stop}`}
      </p>
      {pending && role === "driver" && pending.choices.length > 0 && <p className="act-card__text">
        {appText("Ждём ответа пассажира", "Юлсының яуабын көтәбеҙ")}
      </p>}
      {role === "passenger" && (pending?.choices.includes("junction") || receipt?.decision === "junction") && <p className="act-card__text">
        {noSurcharge} · {tripPrice}
      </p>}
      {!receipt?.decision && (pending?.choices.length === 0 || !pending && !busy && !failed) && <p className="act-card__text">
        {appText("Выбор сейчас недоступен", "Һайлау әле мөмкин түгел")}
      </p>}
    </>}
    <div className="act-card__actions">
      {fresh && targets.map(target => <button key={target.kind} type="button" className="btn-ghost" disabled={disabled}
        onClick={() => open(startRefusal(target, fresh.revision))}>{refusalLabel} · {kindLabel(target.kind)}</button>)}
      {role === "passenger" && pending && fresh?.can_choose && pending.choices.map(decision =>
        <button key={decision} type="button" className={decision === "junction" ? "btn-primary" : "btn-ghost"} disabled={disabled}
          onClick={() => open(answerRefusal(pending, decision))}>{decisionLabel(decision)}</button>)}
      {retry && <button type="button" className="btn-ghost" disabled={busy || failed} onClick={() => open(retry)}>
        {appText("Повторить отправку", "Яңынан ебәреү")}
      </button>}
      {(failed || view.saved?.attempt) && <button type="button" className="btn-ghost" disabled={busy} onClick={check}>
        {appText("Проверить ещё раз", "Тағы бер тикшерергә")}
      </button>}
    </div>
    {busy && view.saved?.attempt && <p className="muted" role="status">
      {appText("Проверяем, сохранилось ли действие…", "Ғәмәл һаҡланғанмы, тикшерәбеҙ…")}
    </p>}
    {busy && advertised && !recordedPoint && !targets.length && !view.saved?.attempt && <p className="muted" role="status">
      {appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…")}
    </p>}
    {failed && <p className="form-error" role="alert">
      {appText("Не получилось проверить условия заезда. Проверь связь.", "Өҫтәмә инеү шарттарын тикшереп булманы. Бәйләнеште тикшер.")}
    </p>}
    {view.saved?.attempt && !busy && !failed && <p className="muted" role="status">
      {appText("Результат пока неизвестен", "Һөҙөмтә әлегә билдәһеҙ")}
    </p>}
    {view.outdated && <p className="muted" role="status">
      {appText("Условия изменились. Проверь бронь.", "Шарттар үҙгәрҙе. Бронде тикшер.")}
    </p>}
    {selected && <AlertDialog modal descriptionId={descriptionId}
      title={selectedDecision ? decisionLabel(selectedDecision) : refusalLabel}
      text={selectedDecision === "junction" && pending
        ? [kindLabel(pending.kind), pending.junction_stop, noSurcharge, tripPrice].join(" · ")
        : kindLabel(selected.path === "" ? selected.body.kind : selected.kind)}
      confirm={{
        label: selectedDecision === "junction" ? appText("Подтвердить", "Раҫларға")
          : selectedDecision === "cancel_without_penalty" ? appText("Подтвердить отмену", "Кире алыуҙы раҫларға")
            : appText("Подтвердить отказ", "Баш тартыуҙы раҫларға"),
        tone: selectedDecision === "junction" ? "green" : "danger",
        disabled: busy || failed || (Boolean(view.saved?.attempt) && (!retry || !sameRefusalCommand(retry, selected))) ||
          !refusalCommandAvailable(role, selected, fresh),
        onClick: () => {
          focusWhenSaved.current = true;
          close();
          confirm(selected);
        },
      }}
      dismiss={{ label: appText("Назад", "Артҡа"), onClick: close }} onClose={close} />}
  </section>;
}
