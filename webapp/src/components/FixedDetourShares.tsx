import type { FixedDetourShare } from "../api/bookingDetour";
import { useLang } from "../i18n/lang";
import { rideshareFareLabel } from "../utils/format";

export function FixedDetourShares({ shares }: { shares: readonly FixedDetourShare[] }) {
  const { appText } = useLang();
  const labels = {
    pickup: appText("Доля заезда · Посадка", "Өҫтәмә инеү өлөшө · Ултырыу"),
    dropoff: appText("Доля заезда · Высадка", "Өҫтәмә инеү өлөшө · Төшөү"),
    both: appText("Доля заезда · Обе точки", "Өҫтәмә инеү өлөшө · Ике урын"),
  };
  return shares.map(({ kind, rubles }) => (
    <p className="act-card__text" key={kind}>{labels[kind]} · {rideshareFareLabel(rubles)}</p>
  ));
}
