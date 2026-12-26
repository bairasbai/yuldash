import { useLang } from "../i18n/lang";
import type { MeetingProposal } from "../api/bookings";

export function SeasonalDetourNotice({ kind }: { kind: MeetingProposal["kind"] }) {
  const { appText } = useLang();
  const side = kind === "dropoff" ? appText("Высадка", "Төшөү") : appText("Посадка", "Ултырыу");
  return (
    <p className="act-card__text" role="status" style={{ color: "var(--warn)" }}>
      {side} · {appText("Заезд приостановлен. Уточни место в чате.", "Өҫтәмә инеү туҡтатылды. Урынды чатта асыҡла.")}
    </p>
  );
}
