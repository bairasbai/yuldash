import type { CodriverSummary } from "../api/rides";
import { useLang } from "../i18n/lang";
import CodriverName from "./CodriverName";
import { IconCheck } from "./Icons";

interface BookingDriverRowsProps {
  driverName: string;
  driverVerified?: boolean;
  codriver?: CodriverSummary | null;
}

export default function BookingDriverRows({ driverName, driverVerified, codriver }: BookingDriverRowsProps) {
  const { appText } = useLang();

  return (
    <>
      <div className="info-row booking-driver-row">
        <span className="info-row__k">{appText("Водитель", "Йөрөтөүсе")}</span>
        <span className="info-row__v booking-driver-row__value">
          <span className="booking-driver-row__name" data-testid="booking-driver-name">{driverName}</span>
          {driverVerified && (
            <span className="badge badge--mint booking-driver-row__badge">
              <IconCheck size={14} /> {appText("Проверен", "Тикшерелгән")}
            </span>
          )}
        </span>
      </div>
      {codriver?.name?.trim() && (
        <div className="info-row booking-codriver-row">
          <CodriverName codriver={codriver} />
        </div>
      )}
    </>
  );
}
