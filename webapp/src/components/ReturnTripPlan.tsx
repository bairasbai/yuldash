import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { ApiError, getSessionGeneration } from "../api/client";
import { checkReturnTripPlan, type ReturnTripPlanInput, type ReturnTripPlanResult } from "../api/returnTripPlan";
import { useLang } from "../i18n/lang";
import type { NearbyCondition } from "../nearbyFeed";
import { serverDate } from "../utils/serverTime";
import CityField from "./CityField";

interface Draft {
  day: string;
  earliest: string;
  deadline: string;
  pickup: string;
  dropoff: string;
}

type PlanState =
  | { kind: "idle" | "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; plan: ReturnTripPlanResult };

const ufaCalendar = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Yekaterinburg", year: "numeric", month: "2-digit", day: "2-digit",
});
const ufaTime = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Asia/Yekaterinburg", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const minute = /^([01]\d|2[0-3]):[0-5]\d$/;

export default function ReturnTripPlan({
  from, to, day, seats, verifiedOnly, conditions, generation, authenticated,
}: {
  from: string;
  to: string;
  day: string | null;
  seats: number;
  verifiedOnly: boolean;
  conditions: readonly NearbyCondition[];
  generation: string;
  authenticated: boolean;
}) {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<Draft>({ day: day ?? "", earliest: "", deadline: "", pickup: "", dropoff: "" });
  const [state, setState] = useState<PlanState>({ kind: "idle" });
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), []);

  function clearResult() {
    current.current?.abort();
    current.current = null;
    setState({ kind: "idle" });
  }

  function edit(field: keyof Draft, value: string) {
    clearResult();
    setDraft(previous => ({ ...previous, [field]: value }));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (generation !== getSessionGeneration() || current.current) return;
    if (!minute.test(draft.earliest) || !minute.test(draft.deadline) || draft.earliest >= draft.deadline) {
      setState({ kind: "error", message: appText("Укажи крайнее время возвращения позже времени посадки.",
        "Ҡайтыуҙың һуңғы ваҡытын ултырыу ваҡытынан һуңыраҡ ҡуй.") });
      return;
    }
    const controller = new AbortController();
    current.current = controller;
    setState({ kind: "loading" });
    const input: ReturnTripPlanInput = {
      // The user selected the outward search; this request runs in the opposite direction.
      from_city: to,
      to_city: from,
      date: draft.day,
      earliest_time: draft.earliest,
      deadline: draft.deadline,
      pickup_stops: draft.pickup.trim() ? [draft.pickup.trim()] : [],
      dropoff_stops: draft.dropoff.trim() ? [draft.dropoff.trim()] : [],
      seats,
      verified_only: verifiedOnly,
      conditions,
    };
    const stillCurrent = () => current.current === controller && !controller.signal.aborted &&
      generation === getSessionGeneration();
    try {
      const plan = await checkReturnTripPlan(input, generation, authenticated, controller.signal);
      if (stillCurrent()) setState({ kind: "ready", plan });
    } catch (error) {
      if (stillCurrent()) setState({
        kind: "error",
        message: error instanceof ApiError && error.status === 400 ? error.message :
          appText("Не удалось проверить обратный рейс. Попробуй ещё раз.",
            "Кире рейсты тикшереп булманы. Тағы бер тапҡыр ҡара."),
      });
    } finally {
      if (current.current === controller) current.current = null;
    }
  }

  if (generation !== getSessionGeneration()) return null;
  return (
    <div className="act-card">
      <button type="button" className="btn-soft" aria-expanded={open} onClick={() => {
        if (open) clearResult();
        setOpen(!open);
      }}>
        {appText("Нужна поездка обратно", "Кире яҡҡа сәфәр кәрәк")}
      </button>
      {open && <form onSubmit={submit}>
        <h3 className="act-card__title">{appText("Возвращение в тот же день", "Шул уҡ көндә ҡайтыу")}</h3>
        <p className="act-card__text">{to} → {from}</p>
        <p className="act-card__text">{appText("Время по Уфе", "Өфө ваҡыты")}</p>
        <label className="field">
          <span className="field__label">{appText("Дата по Уфе", "Өфө буйынса көн")}</span>
          <input className="field__input" type="date" required min={ufaCalendar.format(new Date())}
            value={draft.day} onChange={event => edit("day", event.target.value)} />
        </label>
        <label className="field">
          <span className="field__label">{appText("Посадка не раньше", "Ултырыу ваҡыты, иртәрәк түгел")}</span>
          <input className="field__input" type="time" required value={draft.earliest}
            onChange={event => edit("earliest", event.target.value)} />
        </label>
        <label className="field">
          <span className="field__label">{appText("Вернуться до", "Ошо ваҡытҡа тиклем ҡайтырға")}</span>
          <input className="field__input" type="time" required value={draft.deadline}
            onChange={event => edit("deadline", event.target.value)} />
        </label>
        <details>
          <summary className="btn-soft">{appText("Допускаю другие остановки", "Башҡа туҡталыштар ҙа ярай")}</summary>
          <CityField label={appText("Другая остановка посадки", "Ултырыу өсөн башҡа туҡталыш")}
            value={draft.pickup} onChange={value => edit("pickup", value)} keepVillageDistrict />
          <CityField label={appText("Другая остановка высадки", "Төшөү өсөн башҡа туҡталыш")}
            value={draft.dropoff} onChange={value => edit("dropoff", value)} keepVillageDistrict />
        </details>
        <div className="act-card__actions">
          <button type="submit" className="btn-primary" disabled={state.kind === "loading"}>
            {state.kind === "error" ? appText("Повторить", "Ҡабатлау") :
              appText("Проверить обратный рейс", "Кире рейсты тикшерергә")}
          </button>
        </div>
        {state.kind === "loading" && <p role="status" className="act-card__text">
          {appText("Ищем обратный рейс…", "Кире рейсты эҙләйбеҙ…")}
        </p>}
        {state.kind === "error" && <p role="alert" className="notice">{state.message}</p>}
        {state.kind === "ready" && <ReturnTripResult plan={state.plan} generation={generation} />}
      </form>}
    </div>
  );
}

function ReturnTripResult({ plan, generation }: { plan: ReturnTripPlanResult; generation: string }) {
  const { appText } = useLang();
  const { status, partial, trip } = plan;
  const incomplete = status === "incomplete" || (status === "no_offer" && partial) ||
    (status === "available" && trip?.timing === "unknown");
  const heading = {
    confirmed: appText("Обратная бронь подтверждена", "Кире юлға бронь раҫланған"),
    pending: appText("Бронь ждёт ответа", "Бронь яуап көтә"),
    available: partial ? appText("Найден рейс по расписанию", "Расписание буйынса рейс табылды") :
      appText("Последний известный подходящий рейс", "Билдәле булған һуңғы яраҡлы рейс"),
    no_offer: appText("Подходящих рейсов пока нет", "Әлегә яраҡлы рейстар юҡ"),
    incomplete: appText("В выдаче есть неопределённость", "Эҙләү һөҙөмтәһе тулы түгел"),
  }[incomplete ? "incomplete" : status];
  const pickup = serverDate(trip?.pickup_at);
  const dropoff = serverDate(trip?.scheduled_dropoff_at);
  const timingNote = trip?.timing === "late" ? appText("По расписанию позже твоего срока.", "Расписание буйынса һинең срогыңдан һуңыраҡ.") :
    trip?.timing === "outside_window" ? appText("Посадка вне твоего интервала.", "Ултырыу ваҡыты һин һайлаған аралыҡтан ситтә.") :
    trip?.timing === "unknown" || incomplete ? appText("Не можем подтвердить, что получится вернуться вовремя.",
      "Ваҡытында ҡайтып етеүҙе раҫлай алмайбыҙ.") :
    partial ? appText("Выдача неполная. Могут быть и другие рейсы.", "Эҙләү һөҙөмтәһе тулы түгел. Башҡа рейстар ҙа булыуы мөмкин.") : null;
  return (
    <div className="notice">
      <div role="status">
        <strong>{heading}</strong>
        {trip && <p>{trip.pickup_stop} → {trip.dropoff_stop}</p>}
        {pickup && <p>{appText("Посадка по расписанию", "Расписание буйынса ултырыу")} {ufaTime.format(pickup)}</p>}
        {dropoff && <p>{appText("Высадка по расписанию", "Расписание буйынса төшөү")} {ufaTime.format(dropoff)}</p>}
        {timingNote && <p>{timingNote}</p>}
      </div>
      <div className="act-card__actions">
        {trip?.booking_id ? <Link className="btn-soft"
          to={status === "confirmed" ? `/trip/${trip.booking_id}` : `/booking/${trip.booking_id}`}>
          {appText("Открыть бронь", "Бронде асырға")}
        </Link> : trip && <Link className="btn-soft" to={`/rides/${trip.ride_id}`} state={{ rideMatch: {
          owner: generation, rideId: trip.ride_id, exactSegment: true,
          matched_stop: trip.pickup_stop, matched_from_start: trip.pickup_from_start,
          matched_dropoff_stop: trip.dropoff_stop, matched_to_end: trip.dropoff_at_end,
        } }}>
          {appText("Открыть поездку", "Сәфәрҙе асырға")}
        </Link>}
        {(status === "no_offer" || incomplete || trip?.timing === "late" || trip?.timing === "outside_window") &&
          <Link className="btn-ghost" to="/support">
          {appText("Написать в поддержку", "Ярҙәм хеҙмәтенә яҙырға")}
        </Link>}
      </div>
    </div>
  );
}
