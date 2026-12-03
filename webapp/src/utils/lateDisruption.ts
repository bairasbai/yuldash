export const LATE_DISRUPTION_TYPE = "rideshare_driver_disruption";
export const LATE_DISRUPTION_CONFIRMED = "late_disruption_confirmed";

export const LATE_DISRUPTION_TITLE = ["Водитель поздно отменил бронь", "Йөрөтөүсе бронде һуңлап ғәмәлдән сығарҙы"] as const;

export const LATE_DISRUPTION_DESCRIPTION = [
  "Водитель отменил подтверждённую бронь в последние три часа до посадки.",
  "Йөрөтөүсе ултырыр алдынан һуңғы өс сәғәт эсендә раҫланған бронде ғәмәлдән сығарҙы.",
] as const;

export const LATE_DISRUPTION_RESOLUTIONS = [
  { key: LATE_DISRUPTION_CONFIRMED, fault: "respondent", ru: "Подтвердить срыв без уважительной причины", ba: "Сәфәрҙең етди сәбәпһеҙ өҙөлөүен раҫларға" },
  { key: "dismissed", fault: "none", ru: "Не подтвердить срыв без уважительной причины", ba: "Сәфәрҙең етди сәбәпһеҙ өҙөлөүен раҫламаҫҡа" },
] as const;

export function lateDisruptionResolutionLabel(key: string, appText: (ru: string, ba: string) => string) {
  if (key === LATE_DISRUPTION_CONFIRMED) {
    return appText("Срыв без уважительной причины подтверждён", "Сәфәрҙең етди сәбәпһеҙ өҙөлөүе раҫланды");
  }
  if (key === "dismissed") {
    return appText("Срыв без уважительной причины не подтверждён", "Сәфәрҙең етди сәбәпһеҙ өҙөлөүе раҫланманы");
  }
  return appText("Решение принято", "Ҡарар ҡабул ителде");
}

export function lateDisruptionAppealSuffix(status: string, appText: (ru: string, ba: string) => string): string {
  if (status === "upheld") {
    return appText(" · решение оставлено в силе", " · ҡарар үҙ көсөндә ҡалды");
  }
  if (status === "overturned") {
    return appText(" · прежнее решение отменено", " · элекке ҡарар ғәмәлдән сығарылды");
  }
  return "";
}
