import type { DetourFollowup } from "../api/detourDuty";
import { useLang } from "../i18n/lang";
import { formatWhen } from "../utils/format";

export function detourDutyActive(status: string): boolean {
  return status === "under_review" || status === "appealed";
}

export function DetourDutyStatus({ followup }: { followup: DetourFollowup }) {
  const { appText, lang } = useLang();
  return (
    <>
      <div className="info-row">
        <span className="info-row__k">{appText("Ответственный", "Яуаплы кеше")}</span>
        <span className="info-row__v">
          {followup.assigned
            ? followup.responsible_name || appText("Дежурный", "Дежур кеше")
            : appText("Без ответственного", "Яуаплы кеше юҡ")}
        </span>
      </div>
      {followup.next_review_at && (
        <div className="info-row">
          <span className="info-row__k">{appText("Следующая сверка", "Киләһе тикшереү")}</span>
          <time className="info-row__v" dateTime={followup.next_review_at}>
            {formatWhen(followup.next_review_at, lang !== "ba")}
          </time>
        </div>
      )}
      {followup.delay_reason && (
        <>
          <p className="act-card__title">{appText("Причина задержки", "Һуңлау сәбәбе")}</p>
          <p className="act-card__text">{followup.delay_reason}</p>
        </>
      )}
    </>
  );
}
