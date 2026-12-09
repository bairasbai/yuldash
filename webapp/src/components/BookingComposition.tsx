import { useLang } from "../i18n/lang";
import { validBookingComposition } from "../utils/bookingComposition";

export function BookingCompositionSummary({ seats, travelerCount, baggageSeats }: {
  seats: number;
  travelerCount?: number | null;
  baggageSeats?: number | null;
}) {
  const { appText } = useLang();
  if (!validBookingComposition(seats, travelerCount, baggageSeats)) return null;
  return <p className="sheet__note">
    {appText("Пассажиры", "Пассажирҙар")} {travelerCount}
    {" · "}
    {appText("Места для багажа", "Багаж өсөн урындар")} {baggageSeats}
  </p>;
}

export function BookingCompositionChoice({ seats, baggageSeats, largeBaggage, enabled, available, onChange }: {
  seats: number;
  baggageSeats: number;
  largeBaggage: boolean;
  enabled: boolean;
  available: boolean;
  onChange: (value: number) => void;
}) {
  const { appText } = useLang();
  const maxBaggageSeats = available ? seats - 1 : baggageSeats;
  return <>
    <p className="sheet__note" aria-live="polite">{appText("Пассажиры", "Пассажирҙар")} {seats - baggageSeats}</p>
    {largeBaggage && <label className="field">
      <span className="field__label">{appText("Места для багажа", "Багаж өсөн урындар")}</span>
      <select className="field__input" value={baggageSeats} disabled={!enabled}
        onChange={event => onChange(Number(event.currentTarget.value))}>
        {Array.from({ length: maxBaggageSeats + 1 }, (_, count) => (
          <option key={count} value={count}>{count}</option>
        ))}
      </select>
    </label>}
  </>;
}
