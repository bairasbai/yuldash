import type { DetourContext, Incident } from "../api/incidents";

export const DETOUR_TYPE = "rideshare_agreed_detour";
export const DETOUR_CONFIRMED = "detour_violation_confirmed";
export const DETOUR_TITLE = ["Согласованный заезд сорвался", "Килешелгән өҫтәмә инеү өҙөлдө"] as const;

export function detourKindLabel(kind: DetourContext["kind"], appText: (ru: string, ba: string) => string) {
  return kind === "pickup" ? appText("Заезд для посадки", "Ултырыу өсөн өҫтәмә инеү")
    : appText("Заезд для высадки", "Төшөү өсөн өҫтәмә инеү");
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
