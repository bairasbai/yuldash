import type { JointDetourCapScope } from "../api/jointDetourCap";
import { detourCapReductionCopy } from "../i18n/dict";
import { useLang } from "../i18n/lang";
import { rideshareFareLabel } from "../utils/format";
import { jointDetourAction, sameJointScope, type JointDetourRole } from "../utils/jointDetourCapCommand";
import { useDetourCapExpired } from "../utils/useDetourCapExpired";
import { useJointDetourCap } from "../utils/useJointDetourCap";
import { FixedDetourShares } from "./FixedDetourShares";

export function JointDetourCapActions({ bookingId, role, canCheckCurrent, revision, expectedScope, showFixedShares }: {
  bookingId: number;
  role: JointDetourRole;
  canCheckCurrent: boolean;
  revision: string;
  expectedScope?: JointDetourCapScope | null;
  showFixedShares?: boolean;
}) {
  const { appText } = useLang();
  const sourceRevision = JSON.stringify({ revision, expectedScope });
  const checkFixedShares = role === "driver" && showFixedShares === true && canCheckCurrent;
  const { view, busy, refresh, send } = useJointDetourCap(bookingId, role, canCheckCurrent, sourceRevision, checkFixedShares);
  const snapshot = view?.snapshot && (expectedScope === undefined ||
    (expectedScope !== null && sameJointScope(expectedScope, view.snapshot.scope))) ? view.snapshot : undefined;
  const state = snapshot?.state;
  const offer = state?.state === "offered" ? state.offer : undefined;
  const visibleOffer = offer && (role === "passenger" || offer.passenger_confirmed) ? offer : undefined;
  const expired = useDetourCapExpired(visibleOffer?.expiresAt);
  const failed = view?.failed && ((canCheckCurrent && expectedScope !== null) || Boolean(view.pending));
  const shares = checkFixedShares && !view?.failed ? view?.shares : undefined;
  const fixedShares = shares?.length ? <FixedDetourShares shares={shares} /> : null;
  if (fixedShares && !snapshot && !view?.pending && !view?.saved) {
    return <section className="act-card">{fixedShares}</section>;
  }
  if (!view || (!snapshot && !view.pending && !view.saved && !failed)) return null;

  const confirmed = state?.state === "confirmed";
  const amount = confirmed ? state.receipt.maximum_rubles : visibleOffer?.maximum_rubles;
  const command = snapshot && !view.failed && !expired && canCheckCurrent
    ? jointDetourAction(role, snapshot.scope, snapshot.state, Date.now())
    : undefined;
  const retry = snapshot && canCheckCurrent && view.canRepeat && !offer?.branch_paused && !expired ? view.pending : undefined;
  const action = view.pending ? retry?.command : command;
  let actionLabel: string | undefined;
  if (retry) actionLabel = appText("Повторить", "Ҡабатлау");
  else if (action?.kind === "quote") actionLabel = appText("Узнать максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумманы белеү");
  else if (action?.kind === "accept") actionLabel = appText("Согласиться с максимумом", "Иң ҙур суммаға ризалашыу");
  else if (action?.kind === "confirm") actionLabel = appText("Подтвердить заезд", "Өҫтәмә инеүҙе раҫлау");

  let message: string | undefined;
  if (busy) message = appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…");
  else if (failed) message = appText("Не получилось проверить сумму заезда", "Өҫтәмә инеү суммаһын тикшереп булманы");
  else if (confirmed || view.saved) message = appText("Заезд согласован", "Өҫтәмә инеү килешелде");
  else if (expired) message = appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел");
  else if (state?.state === "waiting_passenger" || (offer && !visibleOffer)) {
    message = appText("Ждём согласия пассажира", "Юлсының ризалығын көтәбеҙ");
  } else if (visibleOffer?.passenger_confirmed) {
    message = appText("Пассажир согласился с максимумом", "Юлсы иң ҙур суммаға ризалашты");
  } else if (view.pending && !retry) {
    message = appText("Проверяем, сохранилось ли действие", "Ғәмәл һаҡланғанмы, тикшерәбеҙ");
  }

  return (
    <section className="act-card">
      <div className="act-card__title">{appText("Посадка", "Ултырыу")} · {appText("Высадка", "Төшөү")}</div>
      {!view.failed && amount !== undefined && <p className="act-card__text">
        {appText("Максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумма")} · {rideshareFareLabel(amount)}
      </p>}
      {canCheckCurrent && !view.failed && !busy && !expired && !visibleOffer?.branch_paused && visibleOffer?.may_decrease === true &&
        visibleOffer.maximum_rubles > 0 && <p className="act-card__text">{appText(...detourCapReductionCopy)}</p>}
      {fixedShares}
      {message && <p className={failed && !busy ? "form-error" : "muted"}
        role={failed && !busy ? "alert" : "status"}>{message}</p>}
      {action && <button type="button" className="btn-primary" style={{ minHeight: 48 }} disabled={busy}
        onClick={() => send(action, retry)}>{actionLabel}</button>}
      <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={busy}
        onClick={() => void refresh()}>{appText("Проверить ещё раз", "Тағы бер тикшерергә")}</button>
    </section>
  );
}
