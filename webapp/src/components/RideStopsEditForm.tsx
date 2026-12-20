import { useEffect, useRef, useState } from "react";
import { ApiError, getAccountSession, isAccountSession } from "../api/client";
import { fetchDriverRides } from "../api/driver";
import { editRideStops, type Ride, type RideEditInput } from "../api/rides";
import type { TripPassOwner } from "../utils/tripPass";
import { useLang } from "../i18n/lang";
import { toDateTimeInput } from "../utils/dateInput";
import { boardingDates, boardingOffsets } from "../utils/rideTimetable";
import { serverDate } from "../utils/serverTime";
import RideTimetableFields from "./RideTimetableFields";
import StopSuggestField, { MAX_RIDE_STOPS, resolveRideStops, RideStopError, rideStopErrorMessage } from "./StopSuggestField";

type StopDraft = { id: number; name: string; price: string; time: string };
type EditCommand = Required<Pick<RideEditInput, "waypoints" | "stop_prices" | "stop_boarding_minutes" | "expected_terms_version">>;
type Pending = { kind: "confirm"; command: EditCommand; offersVersion: string } |
               { kind: "verify"; command: EditCommand };

function routeStops(ride: Ride) {
  return (ride.waypoints ?? "").split("|").map(stop => stop.trim()).filter(Boolean);
}

function initialRows(ride: Ride): StopDraft[] {
  const times = boardingDates(ride.depart_at, ride.stop_boarding_minutes ?? []);
  const prices = new Map((ride.stop_prices ?? []).map(stop => [stop.stop, stop.price]));
  return routeStops(ride).map((name, id) => ({
    id, name, time: times[id] ?? "", price: prices.has(name) ? String(prices.get(name)) : "",
  }));
}

function matchesCommand(ride: Ride, command: EditCommand) {
  return routeStops(ride).join(" | ") === command.waypoints &&
    (ride.stop_prices ?? []).map(stop => stop.price).join(",") === command.stop_prices.join(",") &&
    (ride.stop_boarding_minutes ?? []).join(",") === command.stop_boarding_minutes.join(",");
}

export default function RideStopsEditForm({ ride, onClose, onSaved }: {
  ride: Ride;
  onClose: () => void;
  onSaved: (ride: Ride) => void;
}) {
  const { appText, lang } = useLang();
  const [owner] = useState(getAccountSession);
  const [base, setBase] = useState(ride);
  const [rows, setRows] = useState(() => initialRows(ride));
  const nextId = useRef(rows.length);
  const [separatePrices, setSeparatePrices] = useState(Boolean(ride.stop_prices?.length));
  const [busy, setBusy] = useState(false);
  const operation = useRef<AbortController | null>(null);
  useEffect(() => () => operation.current?.abort(), []);
  const [pending, setPending] = useState<Pending | null>(null);
  const [note, setNote] = useState("");
  const activeRows = rows.filter(row => row.name.trim());
  const departureDate = serverDate(base.depart_at);
  const departure = departureDate ? toDateTimeInput(departureDate) : "";

  function changeRow(id: number, change: Partial<Omit<StopDraft, "id">>) {
    setRows(current => current.map(row => row.id === id ? { ...row, ...change } : row));
  }

  function move(index: number, step: number) {
    setRows(current => {
      const copy = [...current];
      const [row] = copy.splice(index, 1);
      copy.splice(index + step, 0, row);
      return copy;
    });
  }

  function addStop() {
    const id = nextId.current++;
    setRows(current => [...current, { id, name: "", time: "", price: "" }]);
  }

  async function buildCommand(signal: AbortSignal): Promise<EditCommand> {
    if (base.terms_version == null) {
      throw new Error(appText("Обнови поездку перед правкой.", "Үҙгәртер алдынан сәфәрҙе яңырт."));
    }
    const stops = await resolveRideStops(activeRows.map(row => row.name), base.from_city, base.to_city, lang === "ba", signal);
    const prices = separatePrices ? activeRows.map(row => {
      const value = row.price.trim();
      return /^\d+$/.test(value) ? Number(value) : Number.NaN;
    }) : [];
    if (!prices.every((value, index) => Number.isSafeInteger(value) && value > (prices[index - 1] ?? 0) && value < base.price)) {
      throw new Error(appText("Цены остановок должны расти по порядку и быть меньше цены всего рейса.",
                              "Туҡталыш хаҡы тәртип буйынса артырға һәм бөтә рейс хаҡынан кәм булырға тейеш."));
    }
    const times = boardingOffsets(departure, activeRows.map(row => row.time));
    if (times == null) {
      throw new Error(appText("Укажи время каждой остановки по порядку или оставь все поля пустыми.",
                              "Һәр туҡталыштың ваҡытын тәртип буйынса күрһәт йәки бөтә яланды буш ҡалдыр."));
    }
    return { waypoints: stops.join(" | "), stop_prices: prices, stop_boarding_minutes: times,
      expected_terms_version: base.terms_version };
  }

  async function verify(command: EditCommand, session: TripPassOwner, signal: AbortSignal) {
    setPending({ kind: "verify", command });
    let current: Ride;
    try {
      const owned = (await fetchDriverRides("all", signal, session)).find(item => item.id === ride.id);
      if (signal.aborted) return;
      if (!isAccountSession(session)) { onClose(); return; }
      if (!owned) throw new Error("The driver ride was not returned");
      current = owned;
    } catch {
      if (signal.aborted) return;
      if (!isAccountSession(session)) { onClose(); return; }
      setNote(appText("Пока не удалось подтвердить сохранение. Проверь итог, когда появится связь.",
                      "Әлегә һаҡлауҙы раҫлап булманы. Бәйләнеш булғас, һөҙөмтәне тикшер."));
      return;
    }
    setPending(null);
    if (matchesCommand(current, command)) {
      onSaved(current);
      return;
    }
    setBase(current);
    const stops = routeStops(current).join(" → ") || appText("без остановок", "туҡталышһыҙ");
    setNote(appText(`Сейчас маршрут ${stops}. Проверь свои изменения перед повторным сохранением.`,
                    `Әлеге маршрут ${stops}. Ҡабат һаҡлар алдынан үҙгәртеүҙәреңде тикшер.`));
  }

  async function run(action: "save" | "confirm" | "verify") {
    if (busy || operation.current) return;
    if (!owner || !isAccountSession(owner)) { onClose(); return; }
    const request = new AbortController();
    const { signal } = request;
    operation.current = request;
    let command = pending?.command;
    setBusy(true);
    setNote("");
    try {
      if (action === "save") command = await buildCommand(signal);
      if (signal.aborted || !command) return;
      if (!isAccountSession(owner)) { onClose(); return; }
      if (action === "verify") {
        await verify(command, owner, signal);
        return;
      }
      const saved = await editRideStops(ride.id, action === "confirm" && pending?.kind === "confirm" ? {
        ...command, drop_offers: true, open_offers_version: pending.offersVersion,
      } : command, owner);
      if (signal.aborted) return;
      if (!isAccountSession(owner)) { onClose(); return; }
      if (saved?.id === ride.id && matchesCommand(saved, command)) onSaved(saved);
      else await verify(command, owner, signal);
    } catch (error) {
      if (signal.aborted) return;
      if (!isAccountSession(owner)) { onClose(); return; }
      if (command && error instanceof ApiError && error.code === "ride_stops_offers_open" && error.openOffersVersion) {
        setPending({ kind: "confirm", command, offersVersion: error.openOffersVersion });
        const count = error.affected;
        setNote(count ? appText(`Открытых откликов — ${count}. Закрыть их и сохранить остановки?`,
                                `Асыҡ яуаптар һаны — ${count}. Уларҙы ябырға һәм туҡталыштарҙы һаҡларғамы?`) : error.message);
      } else if (error instanceof ApiError && error.code === "ride_stops_offers_open") {
        setPending(null);
        setNote(appText("Не получилось сверить отклики. Повтори сохранение.",
                        "Яуаптарҙы тикшереп булманы. Һаҡлауҙы ҡабатла."));
      } else if (command && (
        !(error instanceof ApiError) || error.status === 0 || error.status === 401 || error.status >= 500 ||
        error.code === "ride_terms_changed" || error.code === "ride_stops_offers_changed"
      )) {
        await verify(command, owner, signal);
      } else {
        setPending(null);
        setNote(error instanceof RideStopError ? rideStopErrorMessage(error.problem, appText)
          : error instanceof Error && error.message ? error.message
          : appText("Не получилось сохранить остановки. Повтори.", "Туҡталыштарҙы һаҡлап булманы. Ҡабатла."));
      }
    } finally {
      if (operation.current === request) {
        operation.current = null;
        if (!signal.aborted) setBusy(false);
      }
    }
  }

  return (
    <form className="act-card" aria-busy={busy} onSubmit={(event) => { event.preventDefault(); if (!pending) void run("save"); }}>
      <div className="act-card__title">{appText("Изменить остановки", "Туҡталыштарҙы үҙгәртеү")}</div>
      <fieldset disabled={busy || pending != null} style={{ border: 0, margin: 0, padding: 0, minWidth: 0 }}>
        {rows.length === 0 && <p className="sheet__note">{appText("Добавь остановку по пути.", "Юл ыңғайындағы туҡталышты өҫтә.")}</p>}
        {rows.map((row, index) => (
          <div key={row.id} style={{ marginBlock: "var(--space-md)" }}>
            <StopSuggestField value={row.name} onChange={name => changeRow(row.id, { name })}
              endpoints={[base.from_city, base.to_city]} />
            {separatePrices && <label className="field">
              <span className="field__label">{appText("Цена до остановки, ₽", "Туҡталышҡа тиклем хаҡ, ₽")}</span>
              <input className="field__input" inputMode="numeric" maxLength={6} value={row.price}
                onChange={event => changeRow(row.id, { price: event.target.value })} />
            </label>}
            <div className="act-card__actions" style={{ flexWrap: "wrap" }}>
              {index > 0 && <button type="button" className="btn-soft" onClick={() => move(index, -1)}>
                {appText("Выше", "Өҫкә")}</button>}
              {index < rows.length - 1 && <button type="button" className="btn-soft" onClick={() => move(index, 1)}>
                {appText("Ниже", "Аҫҡа")}</button>}
              <button type="button" className="btn-ghost"
                onClick={() => setRows(current => current.filter(item => item.id !== row.id))}>
                {appText("Убрать остановку", "Туҡталышты алып ташлау")}</button>
            </div>
          </div>
        ))}
        {rows.length < MAX_RIDE_STOPS && <button type="button" className="btn-soft" onClick={addStop}>
          {appText("Добавить остановку", "Туҡталыш өҫтәү")}
        </button>}
        {rows.length > 0 && <label className="field" style={{ marginBlockStart: "var(--space-md)" }}>
          <span className="field__label">
            <input type="checkbox" className="checkbox" checked={separatePrices} onChange={event => setSeparatePrices(event.target.checked)} />{" "}
            {appText("Назначить цены остановок", "Туҡталыш хаҡтарын билдәләү")}
          </span>
        </label>}
        <RideTimetableFields stops={activeRows.map((row, index) => ({ name: row.name, index }))}
          departure={departure} values={activeRows.map(row => row.time)}
          onChange={(index, time) => changeRow(activeRows[index].id, { time })} />
      </fieldset>
      {note && <p className="notice" role="status">{note}</p>}
      <div className="act-card__actions" style={{ flexWrap: "wrap" }}>
        {pending?.kind === "confirm" && <>
          <button type="button" className="btn-primary" onClick={() => void run("confirm")} disabled={busy}>
            {appText("Закрыть отклики и сохранить", "Яуаптарҙы ябырға һәм һаҡларға")}
          </button>
          <button type="button" className="btn-ghost" disabled={busy} onClick={() => { setPending(null); setNote(""); }}>
            {appText("Вернуться к правке", "Үҙгәртеүгә ҡайтыу")}
          </button>
        </>}
        {pending?.kind === "verify" && <button type="button" className="btn-primary" onClick={() => void run("verify")} disabled={busy}>
          {appText("Проверить сохранение", "Һаҡлауҙы тикшереү")}
        </button>}
        {!pending && <button type="submit" className="btn-primary" disabled={busy}>{busy
          ? appText("Сохраняем…", "Һаҡлайбыҙ…") : appText("Сохранить", "Һаҡлау")}</button>}
        <button type="button" className="btn-ghost" disabled={busy} onClick={onClose}>
          {appText("Отмена", "Кире алыу")}
        </button>
      </div>
    </form>
  );
}
