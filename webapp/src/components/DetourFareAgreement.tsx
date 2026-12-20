import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, isAccountSession } from "../api/client";
import {
  acceptFareAgreement, isFareReceipt, readFareAgreement, type FareBreakdown,
} from "../api/detourFareAgreement";
import { useLang } from "../i18n/lang";
import { formatWhen, payMethodLabel, rideshareFareLabel } from "../utils/format";
import { useVisibleInterval } from "../utils/useVisibleInterval";

function FareRow({ label, value }: { label: string; value: ReactNode }) {
  return <div className="info-row detour-fare-row">
    <span className="info-row__k">{label}</span>
    <span className="info-row__v">{value}</span>
  </div>;
}

function FareAmount({ rubles }: { rubles: number }) {
  return <span className="detour-fare-amount">{rideshareFareLabel(rubles)}</span>;
}

function FareTerms({ fare }: { fare: FareBreakdown }) {
  const { appText, lang } = useLang();
  return <>
    <FareRow label={appText("Цена за место", "Бер урын хаҡы")} value={<FareAmount rubles={fare.unit_rubles} />} />
    <FareRow label={appText("Оплачиваемых мест", "Түләүле урындар")} value={fare.paid_seats} />
    {fare.traveler_count !== null &&
      <FareRow label={appText("Пассажиров", "Юлсылар")} value={fare.traveler_count} />}
    {fare.baggage_seats !== null &&
      <FareRow label={appText("Мест для багажа", "Йөк өсөн урындар")} value={fare.baggage_seats} />}
    <FareRow label={appText("Стоимость участка", "Юл өлөшө хаҡы")} value={<FareAmount rubles={fare.section_rubles} />} />
    <FareRow label={appText("Доля заезда", "Өҫтәмә инеү өлөшө")} value={<FareAmount rubles={fare.detour_rubles} />} />
    <FareRow label={appText("Способ расчёта", "Түләү ысулы")} value={fare.pay_method === null
      ? appText("Не указан", "Күрсәтелмәгән") : payMethodLabel(fare.pay_method, lang !== "ba")} />
  </>;
}

export function DetourFareReceipt({ receipt }: { receipt: unknown }) {
  const { appText, lang } = useLang();
  if (!isFareReceipt(receipt)) return null;
  return <section className="act-card" data-detour-fare={receipt.current ? "current" : "history"}>
    <h3 className="act-card__title">{receipt.current
      ? appText("Согласованная стоимость поездки", "Сәфәрҙең килешелгән хаҡы")
      : appText("Предыдущее соглашение о стоимости", "Хаҡ буйынса элекке килешеү")}</h3>
    <FareTerms fare={receipt} />
    <FareRow label={receipt.current
      ? appText("Согласованная сумма", "Килешелгән сумма")
      : appText("Прежняя сумма", "Элекке сумма")} value={<FareAmount rubles={receipt.total_rubles} />} />
    <FareRow label={appText("Дата согласования", "Килешеү көнө")} value={formatWhen(receipt.agreed_at, lang !== "ba")} />
    {receipt.current && <p className="act-card__text">
      {appText("Водитель и пассажир подтвердили стоимость.", "Йөрөтөүсе менән юлсы хаҡты раҫланы.")}
    </p>}
  </section>;
}

type Agreement = Awaited<ReturnType<typeof readFareAgreement>>;
type View = { kind: "loading" | "unavailable" | "stale" | "error" } | { kind: "ready"; data: Agreement };

export function DetourFareAgreement({ bookingId, userId, generation, role, expected, beforeBoarding }: {
  bookingId: number;
  userId: number;
  generation: string;
  role: "passenger" | "driver";
  expected: boolean;
  beforeBoarding: boolean;
}) {
  const { appText } = useLang();
  const [view, setView] = useState<View>({ kind: "loading" });
  const [saving, setSaving] = useState(false);
  const active = useRef(false);
  const pending = useRef<{ ac: AbortController; saving: boolean } | null>(null);
  const actionableVersion = useRef<string>();
  const seenTerms = useRef(false);
  const load = useCallback(async (version?: string, showLoading = false) => {
    const owner = { userId, generation };
    const posting = version !== undefined;
    if (!active.current || !isAccountSession(owner) ||
      (posting && version !== actionableVersion.current)) return;
    if (pending.current && (!posting || pending.current.saving)) return;
    pending.current?.ac.abort();
    const request = { ac: new AbortController(), saving: posting };
    pending.current = request;
    const { signal } = request.ac;
    const current = () => pending.current === request && !signal.aborted && isAccountSession(owner);
    if (posting) {
      actionableVersion.current = undefined;
      setSaving(true);
    }
    if (showLoading) setView({ kind: "loading" });
    try {
      const data = version === undefined
        ? await readFareAgreement(bookingId, owner, signal)
        : await acceptFareAgreement(bookingId, owner, signal, version);
      if (!current()) return;
      seenTerms.current = data.quote !== null || data.receipt !== null;
      setView({ kind: "ready", data });
    } catch (error) {
      if (!current()) return;
      actionableVersion.current = undefined;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) setView({ kind: "unavailable" });
      else setView({ kind: error instanceof ApiError && error.status === 409 ? "stale" : "error" });
    } finally {
      if (current()) setSaving(false);
      if (pending.current === request) pending.current = null;
    }
  }, [bookingId, userId, generation]);

  useEffect(() => {
    active.current = true;
    void load();
    return () => {
      active.current = false;
      pending.current?.ac.abort();
      pending.current = null;
    };
  }, [load]);
  useVisibleInterval(10000, () => void load(), view.kind === "ready" && (expected || seenTerms.current));

  actionableVersion.current = undefined;
  if (!isAccountSession({ userId, generation }) || view.kind === "unavailable") return null;
  const title = appText("Стоимость поездки с заездом", "Өҫтәмә инеүле сәфәр хаҡы");
  if (view.kind !== "ready") {
    if (!expected && !seenTerms.current) return null;
    if (view.kind === "loading") {
      return <section className="act-card" aria-busy="true">
        <h3 className="act-card__title">{title}</h3>
        <p role="status">{appText("Проверяем стоимость…", "Хаҡты тикшерәбеҙ…")}</p>
      </section>;
    }
    return <section className="act-card">
      <h3 className="act-card__title">{title}</h3>
      <p className="form-error" role="alert">{view.kind === "stale"
        ? appText("Условия изменились. Проверь свежую стоимость.", "Шарттар үҙгәрҙе. Яңы хаҡты тикшер.")
        : appText("Не получилось проверить стоимость.", "Хаҡты тикшереп булманы.")}</p>
      <button type="button" className="btn-soft" style={{ minHeight: 48 }} onClick={() => void load(undefined, true)}>
        {appText("Проверить ещё раз", "Тағы бер тикшерергә")}
      </button>
    </section>;
  }

  const { quote, receipt } = view.data;
  const showQuote = quote && !(receipt?.current && quote.version === receipt.version);
  const accepted = quote && (role === "driver" ? quote.driver_accepted : quote.passenger_accepted);
  const mayAccept = showQuote && beforeBoarding && quote.can_accept && !accepted;
  if (mayAccept && !saving) actionableVersion.current = quote.version;
  return <>
    {showQuote && <section className="act-card" data-detour-fare="quote" aria-busy={saving}>
      <h3 className="act-card__title">{title}</h3>
      <FareTerms fare={quote} />
      <FareRow label={appText("Итого к согласованию", "Килешеү өсөн бөтәһе")}
        value={<FareAmount rubles={quote.total_rubles} />} />
      {accepted && beforeBoarding && <p className="act-card__text" role="status">{role === "driver"
        ? appText("Ждём согласия пассажира.", "Юлсының ризалығын көтәбеҙ.")
        : appText("Ждём согласия водителя.", "Йөрөтөүсенең ризалығын көтәбеҙ.")}</p>}
      {mayAccept &&
        <button type="button" className="btn-primary" style={{ minHeight: 48 }} disabled={saving}
          onClick={() => void load(quote.version)}>{saving
          ? appText("Проверяем согласие…", "Ризалыҡты тикшерәбеҙ…")
          : appText("Согласиться с суммой", "Суммаға ризалашыу")}</button>}
    </section>}
    <DetourFareReceipt receipt={receipt} />
  </>;
}
