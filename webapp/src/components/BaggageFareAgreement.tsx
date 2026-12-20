import { useEffect, useRef, useState } from "react";
import { acceptBaggageFareAgreement, readBaggageFareAgreement, type BaggageFareAgreement as Agreement,
  type BaggageFareBreakdown, type BaggageFareQuote, type BaggageFareReceipt } from "../api/baggageFareAgreement";
import { isAccountSession } from "../api/client";
import { useLang } from "../i18n/lang";
import { formatWhen, rideshareFareLabel } from "../utils/format";
import type { TripPassOwner } from "../utils/tripPass";

type FareAmounts = Pick<BaggageFareBreakdown, "section_rubles" | "baggage_rubles" | "detour_rubles" | "total_rubles">;

export function BaggageFareRows({ fare }: { fare: FareAmounts }) {
  const { appText } = useLang();
  const pending = appText("Пока неизвестно", "Әлегә билдәһеҙ");
  const rows = [
    [appText("Цена участка", "Юл өлөшө хаҡы"), fare.section_rubles],
    [appText("Доплата за багаж", "Багаж өсөн өҫтәмә хаҡ"), fare.baggage_rubles],
    [appText("Доля заезда", "Өҫтәмә инеү өлөшө"), fare.detour_rubles],
    [appText("Итого", "Бөтәһе"), fare.total_rubles],
  ] as const;
  return <div className="info-list" data-baggage-fare="amounts">
    {rows.map(([label, amount]) => <div className="info-row detour-fare-row" key={label}>
      <span className="info-row__k">{label}</span>
      <span className={amount === null ? "info-row__v" : "info-row__v detour-fare-amount"}>
        {amount === null ? pending : rideshareFareLabel(amount)}
      </span>
    </div>)}
  </div>;
}

export function BaggageFareReceiptCard({ receipt, onRefresh }: { receipt: BaggageFareReceipt; onRefresh?: () => void }) {
  const { appText, lang } = useLang();
  return <section className="act-card" data-baggage-fare={receipt.current ? "current" : "history"}>
    <h3 className="act-card__title">{receipt.current
      ? appText("Согласованная сумма с багажом", "Йөк менән килешелгән сумма")
      : appText("Прежняя согласованная сумма с багажом", "Йөк менән элекке килешелгән сумма")}</h3>
    <BaggageFareRows fare={receipt} />
    <p className="sheet__note">{formatWhen(receipt.agreed_at, lang !== "ba")}</p>
    {onRefresh && <button type="button" className="btn-ghost" onClick={onRefresh}>
      {appText("Обновить стоимость", "Хаҡты яңыртыу")}
    </button>}
  </section>;
}

type FareState = { kind: "loading" | "error" } | { kind: "ready"; agreement: Agreement };

export function BaggageFareAgreement({ bookingId, owner, role, phase, blocked = false, onConfirmCapacity }: {
  bookingId: number;
  owner: TripPassOwner | null;
  role: "passenger" | "driver";
  phase: "pending" | "confirmed" | "history";
  blocked?: boolean;
  onConfirmCapacity?: (version: string) => Promise<void>;
}) {
  const { appText } = useLang();
  const generation = owner?.generation;
  const userId = owner?.userId;
  const binding = JSON.stringify([bookingId, generation, userId, role, phase]);
  const [snapshot, setSnapshot] = useState<{ binding: string; state: FareState }>();
  const [reload, setReload] = useState(0);
  const [sending, setSending] = useState(false);
  const request = useRef<AbortController | null>(null);
  const inFlight = useRef(false);
  const visibleQuote = useRef<BaggageFareQuote | null>(null);
  const current = useRef({ binding, blocked });
  current.current = { binding, blocked };
  const state = snapshot?.binding === binding ? snapshot.state : undefined;

  useEffect(() => {
    if (generation === undefined || userId === undefined) return;
    const session = { generation, userId };
    if (!isAccountSession(session)) return;
    const controller = new AbortController();
    request.current = controller;
    inFlight.current = false;
    visibleQuote.current = null;
    setSending(false);
    setSnapshot({ binding, state: { kind: "loading" } });
    const active = () => !controller.signal.aborted && current.current.binding === binding && isAccountSession(session);
    void readBaggageFareAgreement(bookingId, session, controller.signal).then(agreement => {
      if (active()) {
        visibleQuote.current = agreement.quote;
        setSnapshot({ binding, state: { kind: "ready", agreement } });
      }
    }).catch(() => {
      if (active()) setSnapshot({ binding, state: { kind: "error" } });
    });
    return () => controller.abort();
  }, [binding, bookingId, generation, reload, userId]);

  if (!owner || !isAccountSession(owner)) return null;
  const agreement = state?.kind === "ready" ? state.agreement : undefined;
  const quote = agreement?.quote;
  const ownConsent = role === "passenger" ? quote?.passenger_accepted : quote?.driver_accepted;
  const pendingDriver = role === "driver" && phase === "pending";
  const canAccept = !!quote && quote.can_accept && !ownConsent && phase !== "history" && !pendingDriver;
  const canConfirmCapacity = pendingDriver && quote?.passenger_accepted === true && !quote.driver_accepted && !!onConfirmCapacity;

  function refresh() {
    if (inFlight.current) return;
    visibleQuote.current = null;
    setSnapshot({ binding, state: { kind: "loading" } });
    setReload(value => value + 1);
  }

  async function submit(shown: BaggageFareQuote) {
    const controller = request.current;
    const session = owner;
    const active = () => !!session && !!controller && request.current === controller && !controller.signal.aborted &&
      current.current.binding === binding && isAccountSession(session);
    if (!session || !controller || !active() || current.current.blocked || inFlight.current ||
        visibleQuote.current !== shown || (!canAccept && !canConfirmCapacity)) return;
    inFlight.current = true;
    visibleQuote.current = null;
    setSending(true);
    try {
      if (canConfirmCapacity && onConfirmCapacity) {
        await onConfirmCapacity(shown.version);
        if (active()) {
          setSnapshot({ binding, state: { kind: "loading" } });
          setReload(value => value + 1);
        }
      } else {
        const result = await acceptBaggageFareAgreement(bookingId, session, controller.signal, shown.version);
        if (active()) {
          visibleQuote.current = result.quote;
          setSnapshot({ binding, state: { kind: "ready", agreement: result } });
        }
      }
    } catch {
      if (active()) setSnapshot({ binding, state: { kind: "error" } });
    } finally {
      if (active()) { inFlight.current = false; setSending(false); }
    }
  }

  return <>
    {agreement?.receipt && <BaggageFareReceiptCard receipt={agreement.receipt}
      onRefresh={agreement.receipt.current && !quote && phase === "confirmed" ? refresh : undefined} />}
    {(!agreement?.receipt || quote || (!agreement.receipt.current && phase !== "history")) &&
      <section className="act-card" data-baggage-fare={quote ? "quote" : state?.kind ?? "loading"}>
      <h3 className="act-card__title">{appText("Стоимость поездки с багажом", "Багажлы сәфәр хаҡы")}</h3>
      {quote ? <>
        <BaggageFareRows fare={quote} />
        {pendingDriver && <p className="sheet__note" role="status">{quote.passenger_accepted
          ? appText("Пассажир согласился. Проверь, поместится ли багаж.", "Юлсы ризалашты. Йөк һыйырмы, тикшер.")
          : appText("Ждём согласия пассажира.", "Юлсының ризалығын көтәбеҙ.")}</p>}
        {!pendingDriver && ownConsent && <p className="sheet__note" role="status">{quote.passenger_accepted && quote.driver_accepted
          ? appText("Согласие обеих сторон получено.", "Ике яҡ та ризалашты.")
          : role === "driver" ? appText("Ждём согласия пассажира.", "Юлсының ризалығын көтәбеҙ.")
            : appText("Ждём согласия водителя.", "Йөрөтөүсенең ризалығын көтәбеҙ.")}</p>}
        {(pendingDriver || canAccept) && <button type="button" className="btn-primary" disabled={blocked || sending ||
          (pendingDriver && !canConfirmCapacity)} onClick={() => void submit(quote)}>
          {pendingDriver ? appText("Багаж поместится. Подтвердить заявку", "Багаж һыя. Заявканы раҫлау")
            : quote.total_rubles === null ? appText("Подтвердить известные суммы", "Билдәле суммаларҙы раҫлау")
              : appText("Согласиться с итогом", "Бөтә суммаға ризалашыу")}
        </button>}
        <button type="button" className="btn-ghost" disabled={sending} onClick={refresh}>
          {appText("Обновить стоимость", "Хаҡты яңыртыу")}
        </button>
      </> : state?.kind === "ready" || state?.kind === "error" ? <>
        <p className="sheet__note" role="status">{state.kind === "error"
          ? appText("Не удалось проверить условия. Обнови их перед согласием.",
            "Шарттарҙы тикшереп булманы. Ризалашыр алдынан яңырт.")
          : appText("Текущий итог недоступен.", "Әлеге йомғаҡ асыҡ түгел.")}</p>
        <button type="button" className="btn-ghost" onClick={refresh}>{appText("Повторить", "Ҡабатларға")}</button>
      </> : <p className="sheet__note" role="status">{appText("Проверяем условия…", "Шарттарҙы тикшерәбеҙ…")}</p>}
    </section>}
  </>;
}
