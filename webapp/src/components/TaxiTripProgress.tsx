import { useLang } from "../i18n/lang";
import { IconCheck } from "./Icons";

/** Индексы этапов поездки соответствуют Android MobilityUi.kt. */
export function taxiProgressIndex(status: string): number | null {
  switch (status) {
    case "accepted":
      return 0;
    case "arriving":
      return 1;
    case "onboard":
      return 2;
    case "done":
      return 3;
    default:
      return null;
  }
}

/** Индекс шага доставки — courierProgressIndex в Android MobilityUi.kt. */
export function courierProgressIndex(status: string): number | null {
  switch (status) {
    case "created":
    case "accepted":
      return 0;
    case "in_transit":
    case "returning":
      return 1;
    case "delivered":
    case "returned":
      return 2;
    default:
      return null;
  }
}

/**
 * Рельса прогресса — зеркало Android MobilityProgressRail: точки по числу шагов, линии 2dp,
 * точка текущего шага 18, пройденные 14 с галочкой; акцент — жёлтый такси или зелёный курьера.
 */
export function ProgressRail({
  label,
  labels,
  current,
  accent = "taxi",
}: {
  label: string;
  labels: string[];
  current: number;
  accent?: "taxi" | "courier";
}) {
  return (
    <div
      className={"progress-rail progress-rail--" + accent}
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={labels.length - 1}
      aria-valuenow={current}
      aria-valuetext={labels[current]}
    >
      {labels.map((label, index) => {
        const done = index < current;
        const active = index === current;
        return (
          <div key={label} className="progress-rail__step">
            <div className="progress-rail__line-row">
              <span className={"progress-rail__line" + (index === 0 ? " is-hidden" : index <= current ? " is-on" : "")} />
              <span className={"progress-rail__dot" + (active ? " is-active" : done ? " is-done" : "")} aria-hidden>
                {done ? <IconCheck size={12} /> : active ? <span className="progress-rail__core" /> : null}
              </span>
              <span className={"progress-rail__line" + (index === labels.length - 1 ? " is-hidden" : index < current ? " is-on" : "")} />
            </div>
            <span className={"progress-rail__label" + (active ? " is-active" : "")}>{label}</span>
          </div>
        );
      })}
    </div>
  );
}

/** Рельса поездки такси: «Едет · На месте · В пути · Готово» (Android TaxiTripProgress). */
export default function TaxiTripProgress({ status, accent = "taxi" }: { status: string; accent?: "taxi" | "courier" }) {
  const { appText } = useLang();
  const current = taxiProgressIndex(status);
  if (current === null) {
    return <p className="progress-rail__label">{appText("Статус неизвестен", "Статус билдәһеҙ")}</p>;
  }
  const labels = [
    appText("Едет", "Килә"),
    appText("На месте", "Урында"),
    appText("В пути", "Юлда"),
    appText("Готово", "Әҙер"),
  ];
  return (
    <ProgressRail label={appText("Этап поездки", "Сәфәр этабы")}
      labels={labels} current={current} accent={accent} />
  );
}

/** Рельса доставки: «Забрать · В пути · Вручить»; при возврате подписи меняются (Android CourierDeliveryProgress). */
export function CourierDeliveryProgress({ status }: { status: string }) {
  const { appText } = useLang();
  const current = courierProgressIndex(status);
  if (current === null) return null;
  const labels = [
    appText("Забрать", "Алыу"),
    status === "returning" ? appText("Возврат", "Кире илтеү") : appText("В пути", "Юлда"),
    status === "returned" ? appText("Возвращено", "Кире бирелде")
      : status === "delivered" ? appText("Вручено", "Тапшырылды") : appText("Вручить", "Тапшырыу"),
  ];
  return (
    <ProgressRail label={appText("Этап доставки", "Илтеү этабы")}
      labels={labels} current={current} accent="courier" />
  );
}
