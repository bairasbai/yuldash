import { useLang } from "../i18n/lang";

export default function RideTimetableFields({ stops, departure, values, onChange }: {
  stops: { name: string; index: number }[];
  departure: string;
  values: string[];
  onChange: (index: number, value: string) => void;
}) {
  const { appText } = useLang();
  if (!stops.length) return null;
  return (
    <fieldset style={{ border: 0, padding: 0, margin: "var(--space-md) 0", minWidth: 0 }}>
      <legend className="field__label">{appText("Время посадки на остановках", "Туҡталыштарҙа ултырыу ваҡыты")}</legend>
      <p className="sheet__note">{departure
        ? appText("Укажи дату и время для всех остановок или оставь все поля пустыми.",
                  "Бөтә туҡталыштарҙың көнөн һәм ваҡытын күрһәт, йәки бөтә яланды буш ҡалдыр.")
        : appText("Сначала укажи время выезда.", "Тәүҙә юлға сығыу ваҡытын күрһәт.")}</p>
      {departure && stops.map(({ name, index }) => (
        <label className="field" key={index}>
          <span className="field__label">{name}</span>
          <input
            type="datetime-local"
            className="field__input"
            min={departure}
            value={values[index] ?? ""}
            onChange={(e) => onChange(index, e.target.value)}
          />
        </label>
      ))}
    </fieldset>
  );
}
