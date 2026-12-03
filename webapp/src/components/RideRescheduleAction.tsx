import { useState } from "react";
import type { Ride } from "../api/rides";
import { rescheduleRide } from "../api/rides";
import { ApiError } from "../api/client";
import { useLang } from "../i18n/lang";
import { boardingOffsets } from "../utils/rideTimetable";
import { serverDate } from "../utils/serverTime";
import RideTimetableFields from "./RideTimetableFields";

const ufaInput = new Intl.DateTimeFormat("sv-SE", {
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  hourCycle: "h23", timeZone: "Asia/Yekaterinburg",
});

export default function RideRescheduleAction({ ride, onChanged }: { ride: Ride; onChanged: (ride: Ride) => void }) {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  const [departure, setDeparture] = useState("");
  const [boarding, setBoarding] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!ride.can_reschedule || ride.terms_version == null) return null;
  const version = ride.terms_version;
  const stops = (ride.waypoints ?? "").split("|").map(s => s.trim()).filter(Boolean);
  const needsTimetable = stops.length > 0 && ride.stop_boarding_minutes?.length !== stops.length;

  function show() {
    const original = serverDate(ride.depart_at);
    setDeparture(original ? ufaInput.format(original).replace(" ", "T") : "");
    setBoarding([]);
    setError("");
    setOpen(true);
  }

  async function submit() {
    if (busy || !departure) return;
    const offsets = needsTimetable ? boardingOffsets(departure, stops.map((_, index) => boarding[index] ?? "")) : undefined;
    if (offsets === null) {
      setError(appText("Проверь время каждой остановки.", "Һәр туҡталыштың ваҡытын тикшер."));
      return;
    }
    setBusy(true);
    setError("");
    try {
      const updated = await rescheduleRide(ride.id, {
        depart_at: departure, expected_terms_version: version,
        ...(offsets?.length ? { stop_boarding_minutes: offsets } : {}),
      });
      onChanged(updated);
      setOpen(false);
    } catch (cause) {
      setError(cause instanceof ApiError && cause.message ? cause.message :
        appText("Не получилось перенести выезд. Попробуй ещё раз.", "Сығыу ваҡытын үҙгәртеп булманы. Ҡабатлап ҡара."));
    } finally {
      setBusy(false);
    }
  }

  if (!open) return (
    <button type="button" className="driver-ride__outlined driver-ride__outlined--wide" onClick={show}>
      {appText("Перенести выезд", "Сығыу ваҡытын үҙгәртеү")}
    </button>
  );
  return (
    <div className="act-card">
      <label className="field">
        <span className="field__label">{appText("Новый выезд по Уфе", "Өфө буйынса яңы сығыу ваҡыты")}</span>
        <input className="field__input" type="datetime-local" value={departure}
          disabled={busy} onChange={event => setDeparture(event.target.value)} />
      </label>
      {needsTimetable && <RideTimetableFields stops={stops.map((name, index) => ({ name, index }))} departure={departure}
        values={boarding} onChange={(index, value) => setBoarding(old => {
          const updated = [...old]; updated[index] = value; return updated;
        })} />}
      <p className="sheet__note">
        {appText("При сдвиге больше чем на 30 минут пассажиры смогут согласиться или отменить бронь без штрафа.",
                 "Сығыу 30 минуттан күберәк үҙгәрһә, юлсылар ризалаша йәки бронде штрафһыҙ кире ала ала.")}
      </p>
      {error && <p className="notice" role="alert">{error}</p>}
      <div className="act-card__actions">
        <button type="button" className="btn-soft" disabled={busy} onClick={() => setOpen(false)}>
          {appText("Назад", "Артҡа")}
        </button>
        <button type="button" className="btn-primary" disabled={busy || !departure} onClick={() => void submit()}>
          {busy ? appText("Сохраняем…", "Һаҡлайбыҙ…") : appText("Сохранить новое время", "Яңы ваҡытты һаҡлау")}
        </button>
      </div>
    </div>
  );
}
