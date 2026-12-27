import type { ChildRestraintCount, ChildRestraintMode } from "../api/bookings";
import { useLang } from "../i18n/lang";
import { CHILD_RESTRAINT_MAX, validChildRestraintCount } from "../utils/childRestraint";

type AppText = (ru: string, ba: string) => string;

export type ChildRestraintChoice = ChildRestraintMode | "mixed";

const choices = {
  not_needed: ["Кресло не требуется", "Ултырғыс кәрәкмәй"],
  own: ["Беру своё кресло/бустер", "Үҙемдең ултырғысымды йәки бустерымды алам"],
  driver: ["Нужно кресло водителя", "Йөрөтөүсенең ултырғысы кәрәк"],
  mixed: ["Часть своих, часть у водителя", "Бер өлөшө үҙебеҙҙеке, бер өлөшө йөрөтөүселә"],
} as const;

const countLabels = {
  seats: ["Детские кресла", "Балалар ултырғыстары"],
  boosters: ["Бустеры", "Бустерҙар"],
} as const;

const countTypes = ["seats", "boosters"] as const;
export const EMPTY_CHILD_RESTRAINT_COUNT: ChildRestraintCount = { seats: 0, boosters: 0 };
const passengerModes: ChildRestraintMode[] = ["not_needed", "own"];
const driverModes: ChildRestraintMode[] = [...passengerModes, "driver"];

export function childRestraintUnavailable(appText: AppText): string {
  return appText("Выбор детского кресла пока недоступен.", "Балалар ултырғысын һайлау әлегә мөмкин түгел.");
}

export function ChildRestraintCounters({
  value, onChange, maximum, maxTotal,
}: {
  value: ChildRestraintCount;
  onChange: (value: ChildRestraintCount) => void;
  maximum?: ChildRestraintCount;
  maxTotal?: number;
}) {
  const { appText } = useLang();
  return countTypes.map(kind => {
    const [ru, ba] = countLabels[kind];
    const label = appText(ru, ba);
    const count = value[kind];
    const full = maxTotal !== undefined && value.seats + value.boosters >= maxTotal;
    return <div key={kind} className="list-row list-row--restraint-count">
      <span className="list-row__title">{label}</span>
      <div className="stepper" role="group" aria-label={label}>
        <button type="button" disabled={count === 0}
          aria-label={appText(`Уменьшить количество: ${label}`, `Һанын кәметеү: ${label}`)}
          onClick={() => onChange({ ...value, [kind]: count - 1 })}>−</button>
        <span aria-live="polite">{count}</span>
        <button type="button" disabled={full || count >= (maximum?.[kind] ?? CHILD_RESTRAINT_MAX)}
          aria-label={appText(`Увеличить количество: ${label}`, `Һанын арттырыу: ${label}`)}
          onClick={() => onChange({ ...value, [kind]: count + 1 })}>+</button>
      </div>
    </div>;
  });
}

export function BookingChildRestraintChoice({
  rideId, mode, disabled, onChange, stock, request, maxTravelers, isGroup, onRequestChange,
}: {
  rideId: number;
  mode?: ChildRestraintChoice;
  disabled: boolean;
  onChange: (mode: ChildRestraintChoice) => void;
  stock?: ChildRestraintCount;
  request: ChildRestraintCount;
  maxTravelers: number;
  isGroup: boolean;
  onRequestChange: (value: ChildRestraintCount) => void;
}) {
  const { appText } = useLang();
  const available = stock ? driverModes : passengerModes;
  const modes: ChildRestraintChoice[] = isGroup || mode === "mixed" ? [...available, "mixed"] : available;
  return <fieldset disabled={disabled} style={{ border: 0, padding: 0, margin: "var(--space-md) 0" }}>
    <legend className="field__label">{appText("Детское кресло", "Балалар ултырғысы")}</legend>
    {modes.map(value => {
      const [ru, ba] = choices[value];
      return <label key={value} className="list-row list-row--check">
        <span className="list-row__title">{appText(ru, ba)}</span>
        <input type="radio" className="checkbox" name={`child-restraint-${rideId}`} value={value}
          checked={mode === value} onChange={() => onChange(value)} />
      </label>;
    })}
    {mode === "mixed" && <p role="status" className="sheet__note">
      {appText("В одной заявке пока нельзя совместить свои кресла с креслами водителя. Выбери, кто предоставит все нужные кресла и бустеры.",
        "Бер заявкала үҙ ултырғыстарыңды йөрөтөүсенеке менән берләштереп булмай. Кәрәкле ултырғыстарҙы һәм бустерҙарҙы кем биререн һайла.")}
    </p>}
    {mode === "driver" && <p className="sheet__note">
      {appText("Место и кресло закрепятся после подтверждения водителя.", "Йөрөтөүсе раҫлағас, урын һәм ултырғыс һиңә ҡала.")}
    </p>}
    {mode === "driver" && (stock
      ? <ChildRestraintCounters value={request} maximum={stock} maxTotal={maxTravelers} onChange={onRequestChange} />
      : <BookingChildRestraintSummary mode={mode} request={request} status="selected" />)}
  </fieldset>;
}

export function BookingChildRestraintSummary({ mode, status, request, confirmed }: {
  mode?: ChildRestraintMode | null;
  status: string;
  request?: ChildRestraintCount | null;
  confirmed?: boolean | null;
}) {
  const { appText } = useLang();
  if (status !== "selected" && status !== "pending" && status !== "confirmed" && status !== "onboard") return null;
  if (mode === "driver") {
    if (!validChildRestraintCount(request) || request.seats + request.boosters === 0) return null;
    const details = countTypes.filter(kind => request[kind] > 0).map(kind => {
      const [ru, ba] = countLabels[kind];
      return `${appText(ru, ba)}: ${request[kind]}`;
    }).join(" · ");
    return <p className="sheet__note">{confirmed === true
      ? appText("Водитель подтвердил кресло/бустер", "Йөрөтөүсе ултырғыс йәки бустер биреүен раҫланы")
      : status === "selected" ? appText("Выбрано кресло водителя", "Йөрөтөүсенең ултырғысы һайланған")
        : appText("Кресло водителя ждёт подтверждения", "Йөрөтөүсенең ултырғысы раҫлау көтә")}
      {" · "}{details}</p>;
  }
  if (mode !== "own" && mode !== "not_needed") return null;
  return <p className="sheet__note">{mode === "own"
    ? appText("Пассажир берёт своё кресло/бустер", "Юлсы үҙенең ултырғысын йәки бустерын ала")
    : appText(...choices.not_needed)}</p>;
}
