import { useEffect, useRef, useState } from "react";
import type { ChildRestraintCount } from "../api/bookings";
import { ApiError, isAccountSession } from "../api/client";
import { fetchOwnedChildRestraintRide, updateChildRestraintStock, type Ride } from "../api/rides";
import { useLang } from "../i18n/lang";
import { validChildRestraintCount } from "../utils/childRestraint";
import type { TripPassOwner } from "../utils/tripPass";
import { ChildRestraintCounters, EMPTY_CHILD_RESTRAINT_COUNT } from "./BookingChildRestraint";

type Draft = { stock: ChildRestraintCount; version: number };
type Notice = "saved" | "refresh" | "current" | "unavailable" | "failed" | null;

function sameStock(left: ChildRestraintCount | null | undefined, right: ChildRestraintCount): boolean {
  return left?.seats === right.seats && left.boosters === right.boosters;
}

export function DriverChildRestraintStock({ ride, owner, onChanged }: {
  ride: Ride;
  owner: TripPassOwner;
  onChanged: (stock: ChildRestraintCount | null, termsVersion: number) => void;
}) {
  const { appText, lang } = useLang();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [notice, setNotice] = useState<Notice>(null);
  const [serverMessage, setServerMessage] = useState<{ text: string; lang: string }>();
  const [busy, setBusy] = useState(false);
  const operation = useRef<AbortController | null>(null);
  useEffect(() => () => operation.current?.abort(), []);
  const version = ride.terms_version;
  const editable = ride.driver_id === owner.userId && !ride.has_departed && !ride.boarding_closed &&
    version !== undefined && Number.isSafeInteger(version) && version >= 0;
  if (!editable) return null;

  const begin = () => {
    setDraft({ stock: ride.child_restraint_stock ?? EMPTY_CHILD_RESTRAINT_COUNT, version });
    setNotice(null);
    setServerMessage(undefined);
  };

  async function act(action: "save" | "check") {
    if (!draft || operation.current || !isAccountSession(owner)) return;
    const { stock, version: expectedVersion } = draft;
    const controller = new AbortController();
    operation.current = controller;
    const { signal } = controller;
    const active = () => !signal.aborted && isAccountSession(owner);
    setBusy(true);
    setServerMessage(undefined);
    try {
      if (action === "check") {
        const current = await fetchOwnedChildRestraintRide(ride.id, owner, signal);
        if (!active()) return;
        if (current.id !== ride.id || current.driver_id !== owner.userId || current.terms_version === undefined ||
            !Number.isSafeInteger(current.terms_version) || current.terms_version < expectedVersion ||
            (current.child_restraint_stock != null && !validChildRestraintCount(current.child_restraint_stock))) {
          throw new Error("Unexpected ride stock");
        }
        onChanged(current.child_restraint_stock ?? null, current.terms_version);
        setNotice(sameStock(current.child_restraint_stock, stock) ? "saved" : "current");
      } else {
        const result = await updateChildRestraintStock(ride.id, owner, stock, expectedVersion, signal);
        if (!active()) return;
        if (!validChildRestraintCount(result.stock) || !sameStock(result.stock, stock) ||
            !Number.isSafeInteger(result.terms_version) || result.terms_version < expectedVersion) {
          throw new Error("Unexpected stock update");
        }
        onChanged(result.stock, result.terms_version);
        setNotice("saved");
      }
      setDraft(null);
    } catch (error) {
      if (!active()) return;
      if (action === "save" && error instanceof ApiError && [404, 405].includes(error.status)) {
        setNotice("unavailable");
      } else if (action === "save" && error instanceof ApiError && error.status >= 400 && error.status < 500 &&
          ![408, 429].includes(error.status) && error.code !== "ride_terms_changed") {
        setNotice("failed");
        setServerMessage({ text: error.message, lang });
      } else {
        setNotice("refresh");
      }
    } finally {
      if (operation.current === controller) operation.current = null;
      if (active()) setBusy(false);
    }
  }

  const note = notice === "saved" ? appText("Запас сохранён.", "Запас һаҡланды.")
    : notice === "refresh" ? appText("Нужно проверить текущий запас перед новой попыткой.", "Яңынан тырышыр алдынан ағымдағы запасты тикшерергә кәрәк.")
    : notice === "current" ? appText("Показан текущий запас рейса.", "Рейстың ағымдағы запасы күрһәтелде.")
    : notice === "unavailable" ? appText("Настройка кресел пока недоступна.", "Ултырғыстарҙы көйләү әлегә мөмкин түгел.")
    : notice === "failed" ? (serverMessage?.lang === lang && serverMessage.text
      ? serverMessage.text : appText("Не удалось сохранить запас. Проверь условия рейса.", "Запасты һаҡлап булманы. Рейс шарттарын тикшер."))
    : "";
  const checkRequired = notice === "refresh" || (draft !== null && draft.version !== version);
  return <div className="act-card">
    {draft ? <>
      <fieldset disabled={busy || checkRequired || notice === "unavailable"} style={{ border: 0, padding: 0 }}>
        <legend className="field__label">{appText("Запас кресел для рейса", "Рейс өсөн ултырғыстар запасы")}</legend>
        <ChildRestraintCounters value={draft.stock} onChange={stock => {
          setDraft({ ...draft, stock });
          setNotice(null);
        }} />
      </fieldset>
      <div className="act-card__actions">
        {checkRequired ? <button type="button" className="btn-primary" disabled={busy} onClick={() => void act("check")}>
          {appText("Проверить запас", "Запасты тикшерергә")}
        </button> : <button type="button" className="btn-primary"
          disabled={busy || notice === "unavailable" || sameStock(ride.child_restraint_stock, draft.stock)}
          onClick={() => void act("save")}>{appText("Сохранить запас", "Запасты һаҡларға")}</button>}
        <button type="button" className="btn-ghost" disabled={busy || checkRequired} onClick={() => {
          setDraft(null);
          setNotice(null);
          setServerMessage(undefined);
        }}>{appText("Закрыть", "Ябырға")}</button>
      </div>
    </> : <>
      {ride.child_restraint_stock && <p className="act-card__text">
        {appText(`Кресла в рейсе: ${ride.child_restraint_stock.seats} · Бустеры: ${ride.child_restraint_stock.boosters}`,
          `Рейстағы ултырғыстар: ${ride.child_restraint_stock.seats} · Бустерҙар: ${ride.child_restraint_stock.boosters}`)}
      </p>}
      <button type="button" className="btn-ghost" onClick={begin}>
        {appText("Указать кресла и бустеры", "Ултырғыстарҙы һәм бустерҙарҙы күрһәтергә")}
      </button>
    </>}
    {busy && <p role="status" className="act-card__text">{appText("Проверяем запас…", "Запасты тикшерәбеҙ…")}</p>}
    {note && <p role="status" className="act-card__text">{note}</p>}
  </div>;
}
