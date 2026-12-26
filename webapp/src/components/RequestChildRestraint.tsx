import { useEffect, useState } from "react";
import { apiGet, getSessionGeneration } from "../api/client";
import type { ChildRestraintCount } from "../api/bookings";
import type { ResponseItem } from "../api/requests";
import { useLang } from "../i18n/lang";
import { validChildRestraintCount } from "../utils/childRestraint";
import { BookingChildRestraintSummary, ChildRestraintCounters } from "./BookingChildRestraint";

export function useRestraintOfferCapability() {
  const generation = getSessionGeneration();
  const [attempt, retry] = useState(0);
  const [state, setState] = useState<"loading" | "on" | "off" | "error">("loading");
  useEffect(() => {
    const ac = new AbortController();
    setState("loading");
    apiGet<{ child_restraint_offer?: boolean }>("/requests/capabilities", {
      signal: ac.signal, cache: "no-store", _generation: generation,
    }).then(value => {
      if (!ac.signal.aborted) setState(value.child_restraint_offer === true ? "on" : "off");
    }).catch(() => { if (!ac.signal.aborted) setState("error"); });
    return () => ac.abort();
  }, [generation, attempt]);
  return { state, retry: () => retry(value => value + 1) };
}

export function RequestRestraintEditor({ value, onChange, seats, disabled, legacy = false }: {
  value: ChildRestraintCount | null;
  onChange: (value: ChildRestraintCount | null) => void;
  seats: number;
  disabled: boolean;
  legacy?: boolean;
}) {
  const { appText } = useLang();
  return <fieldset disabled={disabled} className="field">
    <legend>{appText("Устройства водителя для детей", "Балалар өсөн йөрөтөүсенең ҡулайламалары")}</legend>
    {legacy && <p role="status">{appText("Раньше отмечено кресло без количества. Уточни тип и число устройств.",
      "Элек ултырғыс һаны күрһәтелмәгән. Ҡулайламаларҙың төрөн һәм һанын аныҡла.")}</p>}
    <ChildRestraintCounters value={value ?? { seats: 0, boosters: 0 }} maxTotal={seats}
      onChange={next => onChange(next.seats + next.boosters > 0 ? next : null)} />
    {value && value.seats + value.boosters > seats && <p role="alert">{appText(
      "Устройств больше, чем пассажиров. Уменьши количество.", "Ҡулайламалар юлсыларҙан күберәк. Һанын кәмет.")}</p>}
    {legacy && <button type="button" className="btn-ghost" onClick={() => onChange(null)}>
      {appText("Убрать запрос устройства", "Ҡулайлама һорауын алып ташлау")}</button>}
  </fieldset>;
}

export function RestraintOfferStatus({ capability }: { capability: ReturnType<typeof useRestraintOfferCapability> }) {
  const { appText } = useLang();
  if (capability.state === "on") return null;
  return <div role="status">
    <p>{capability.state === "loading" ? appText("Проверяем доступность запроса кресла…", "Ултырғыс һорау мөмкинлеген тикшерәбеҙ…")
      : capability.state === "error" ? appText("Не удалось проверить запрос кресла.", "Ултырғыс һорауын тикшереп булманы.")
        : appText("Запрос устройств водителя пока недоступен.", "Йөрөтөүсенең ҡулайламаларын һорау әлегә мөмкин түгел.")}</p>
    {capability.state === "error" && <button type="button" className="btn-ghost" onClick={capability.retry}>
      {appText("Повторить проверку", "Ҡабат тикшерергә")}</button>}
  </div>;
}

export function canAcceptRestraintOffer(response: ResponseItem): boolean {
  return !response.child_seat && response.child_restraint_request == null ||
    validChildRestraintCount(response.child_restraint_request) &&
    response.child_restraint_request.seats + response.child_restraint_request.boosters > 0 && response.child_restraint_confirmed === true;
}

export function ResponseRestraintPromise({ response }: { response: ResponseItem }) {
  const { appText } = useLang();
  if (!response.child_seat && response.child_restraint_request == null) return null;
  if (!validChildRestraintCount(response.child_restraint_request) ||
      response.child_restraint_request.seats + response.child_restraint_request.boosters === 0) return <p role="status">{appText(
    "Тип и количество устройств не указаны. Уточни заявку до принятия отклика.",
    "Ҡулайламаларҙың төрө һәм һаны күрһәтелмәгән. Яуапты ҡабул иткәнсе ғаризаны аныҡла.")}</p>;
  return <>
    <BookingChildRestraintSummary mode="driver" request={response.child_restraint_request}
      status="selected" confirmed={response.child_restraint_confirmed === true} />
    {!response.child_restraint_confirmed && <p role="status">{appText(
      "Водитель ещё не подтвердил эти устройства. Принять отклик пока нельзя.",
      "Йөрөтөүсе был ҡулайламаларҙы әле раҫламаған. Яуапты әлегә ҡабул итеп булмай.")}</p>}
  </>;
}
