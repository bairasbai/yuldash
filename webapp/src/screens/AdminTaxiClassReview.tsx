import { useRef, useState } from "react";
import type { TaxiApplication, TaxiClassDecision } from "../api/admin";
import { useLang } from "../i18n/lang";

const CLASSES = [
  { key: "comfort", ru: "Комфорт", ba: "Комфорт" },
  { key: "business", ru: "Бизнес", ba: "Бизнес" },
  { key: "minivan", ru: "Минивэн", ba: "Минивэн" },
] as const;

const FEATURES = [
  { key: "car_ac", vehicle: "ac", ru: "Кондиционер работает", ba: "Кондиционер эшләй" },
  { key: "car_sedan", vehicle: "sedan", ru: "Кузов — седан", ba: "Кузов — седан" },
  { key: "car_leather", vehicle: "leather", ru: "Кожаный салон", ba: "Күн салон" },
  { key: "car_light_salon", vehicle: "light_salon", ru: "Светлый салон", ba: "Яҡты салон" },
] as const;

type FeatureKey = (typeof FEATURES)[number]["key"];

interface ReviewProps {
  application: TaxiApplication;
  busy: boolean;
  disabled: boolean;
  currentYear: number;
  onSave: (decision: TaxiClassDecision) => void;
}

export function AdminTaxiClassReview(props: ReviewProps) {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  const restoreFocus = useRef(false);

  if (props.application.status === "approved" && !open) {
    return (
      <button
        type="button"
        className="abtn abtn--48 abtn--outline"
        disabled={props.disabled}
        onClick={() => setOpen(true)}
        ref={(button) => {
          if (button && restoreFocus.current) {
            restoreFocus.current = false;
            const target = button.disabled ? button.closest("article") : button;
            target?.focus();
          }
        }}
      >
        {appText("Изменить классы", "Кластарҙы үҙгәртергә")}
      </button>
    );
  }

  return <ClassReviewForm {...props} onCancel={() => {
    restoreFocus.current = true;
    setOpen(false);
  }} />;
}

function ClassReviewForm({ application, busy, disabled, currentYear, onSave, onCancel }: ReviewProps & { onCancel: () => void }) {
  const { appText } = useLang();
  const approved = application.status === "approved";
  const vehicle = application.vehicle;
  const [classes, setClasses] = useState<TaxiClassDecision["confirmed_classes"]>(() =>
    approved ? CLASSES.filter(({ key }) => vehicle?.classes.includes(key)).map(({ key }) => key) : []
  );
  const [inspection, setInspection] = useState(false);
  const [editVehicle, setEditVehicle] = useState(false);
  const originalYear = String(vehicle?.year ?? "");
  const [year, setYear] = useState(originalYear);
  const [features, setFeatures] = useState<Partial<Record<FeatureKey, boolean>>>({});
  const business = classes.includes("business");
  const yearNumber = year === "" ? undefined : Number(year);

  function save() {
    if (disabled || (business && !inspection)) return;
    const decision: TaxiClassDecision = { confirmed_classes: classes };
    if (business) decision.car_premium_verified = true;
    if (editVehicle) {
      if (yearNumber !== undefined && yearNumber !== vehicle?.year) decision.car_year = yearNumber;
      for (const { key, vehicle: field } of FEATURES) {
        const value = features[key];
        if (value !== undefined && value !== Boolean(vehicle?.[field])) decision[key] = value;
      }
    }
    onSave(decision);
  }

  return (
    <form className="acard__reject" onSubmit={(event) => { event.preventDefault(); save(); }}>
      <strong className="acard__label">{appText("Подтверждение классов", "Кластарҙы раҫлау")}</strong>
      <span className="acard__text">{appText("Эконом доступен всегда", "Эконом һәр саҡ асыҡ")}</span>
      <div className="grid-2">
        {CLASSES.map(({ key, ru, ba }) => (
          <label key={key} className="abtn abtn--48 abtn--outline">
            <input
              type="checkbox"
              className="checkbox"
              autoFocus={approved && key === "comfort"}
              checked={classes.includes(key)}
              disabled={disabled}
              onChange={(event) => {
                const checked = event.target.checked;
                setClasses((previous) => checked ? [...previous, key] : previous.filter((value) => value !== key));
                if (key === "business") setInspection(false);
              }}
            />
            <span className="list-row__main">{appText(ru, ba)}</span>
          </label>
        ))}
      </div>
      {business && (
        <label className="abtn abtn--48 abtn--outline">
          <input type="checkbox" className="checkbox" checked={inspection} disabled={disabled} onChange={(event) => setInspection(event.target.checked)} />
          <span className="list-row__main">{appText("Очный осмотр пройден", "Машина урында ҡаралды")}</span>
        </label>
      )}
      {approved && (
        <>
          {!editVehicle && (
            <button type="button" className="abtn abtn--48 abtn--outline" disabled={disabled} onClick={() => setEditVehicle(true)}>
              {appText("Уточнить сведения о машине", "Машина мәғлүмәттәрен аныҡларға")}
            </button>
          )}
          {editVehicle && (
            <>
              <label className="field">
                <span className="field__label">{appText("Год выпуска", "Сығарылған йыл")}</span>
                <input
                  className="field__input"
                  type="number"
                  min={1950}
                  max={currentYear + 1}
                  step={1}
                  required={originalYear !== ""}
                  value={year}
                  disabled={disabled}
                  autoFocus
                  onChange={(event) => setYear(event.target.value)}
                />
              </label>
              <div className="grid-2">
                {FEATURES.map(({ key, vehicle: field, ru, ba }) => (
                  <label key={key} className="abtn abtn--48 abtn--outline">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={features[key] ?? Boolean(vehicle?.[field])}
                      disabled={disabled}
                      onChange={(event) => {
                        const checked = event.target.checked;
                        setFeatures((previous) => ({ ...previous, [key]: checked }));
                      }}
                    />
                    <span className="list-row__main">{appText(ru, ba)}</span>
                  </label>
                ))}
              </div>
            </>
          )}
        </>
      )}
      <button type="submit" className="abtn abtn--48" disabled={disabled || (business && !inspection)}>
        {busy ? appText("…", "…") : approved ? appText("Сохранить классы", "Кластарҙы һаҡларға") : appText("Одобрить", "Раҫлау")}
      </button>
      {approved && (
        <button type="button" className="abtn abtn--48 abtn--outline" disabled={busy} onClick={onCancel}>
          {appText("Отмена", "Баш тартыу")}
        </button>
      )}
    </form>
  );
}
