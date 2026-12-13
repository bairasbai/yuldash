import type { DetourContext, Incident } from "../api/incidents";
import type { DetourOwnerOutcome } from "../api/detourOwnerAnswers";

export const DETOUR_TYPE = "rideshare_agreed_detour";
export const DETOUR_CONFIRMED = "detour_violation_confirmed";
export const DETOUR_TITLE = ["Проверка согласованного заезда", "Килешелгән өҫтәмә инеүҙе тикшереү"] as const;

export function detourKindLabel(kind: DetourContext["kind"], appText: (ru: string, ba: string) => string) {
  return kind === "pickup" ? appText("Заезд для посадки", "Ултырыу өсөн өҫтәмә инеү")
    : appText("Заезд для высадки", "Төшөү өсөн өҫтәмә инеү");
}

export function detourOwnerOutcomeLabel(outcome: DetourOwnerOutcome, appText: (ru: string, ba: string) => string) {
  switch (outcome) {
    case "fulfilled": return appText("Заезд выполнен", "Өҫтәмә инеү үтәлде");
    case "not_fulfilled": return appText("Заезд не выполнен", "Өҫтәмә инеү үтәлмәне");
    case "cannot_verify": return appText("Пока не могу проверить", "Әлегә тикшерә алмайым");
  }
}

export function canRespondToDetour(incident: Incident): boolean {
  return incident.my_role === "respondent" && incident.status === "under_review";
}

export function canAppealDetour(incident: Incident): boolean {
  return (incident.my_role === "reporter" || incident.my_role === "respondent") &&
    incident.status === "resolved" && !incident.appeal_status;
}

export function detourResolutionLabel(resolution: string, appText: (ru: string, ba: string) => string) {
  return resolution === DETOUR_CONFIRMED
    ? appText("Нарушение подтверждено", "Ҡағиҙә боҙолоуы раҫланды")
    : appText("Нарушение не подтвердилось", "Ҡағиҙә боҙолоуы раҫланманы");
}
