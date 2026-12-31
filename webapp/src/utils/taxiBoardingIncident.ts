import { BOARDING_NO_TRIP_TITLE } from "./taxiCancellation";

export const TAXI_BOARDING_TYPE = "taxi_boarding_dispute";
export const TAXI_BOARDING_RESTORE = "taxi_boarding_restore";
export const TAXI_BOARDING_NO_TRIP = "taxi_boarding_no_trip";
export const TAXI_BOARDING_TITLE = ["Ошибочная отметка посадки", "Ултырыу яңылыш билдәләнгән"] as const;
export const TAXI_BOARDING_RESOLUTIONS = [
  { key: TAXI_BOARDING_RESTORE, ru: "Вернуть заказ на подачу", ba: "Заказды ултыртыу этабына ҡайтарырға" },
  { key: "taxi_boarding_keep", ru: "Оставить поездку в пути", ba: "Сәфәрҙе юлда ҡалдырырға" },
  { key: TAXI_BOARDING_NO_TRIP, ru: "Закрыть как несостоявшуюся", ba: "Сәфәр булманы тип ябырға" },
] as const;

export function taxiBoardingResolutionLabel(resolution: string, appText: (ru: string, ba: string) => string): string {
  if (resolution === TAXI_BOARDING_NO_TRIP) return appText(...BOARDING_NO_TRIP_TITLE);
  const choice = TAXI_BOARDING_RESOLUTIONS.find(row => row.key === resolution);
  return choice ? appText(choice.ru, choice.ba) : appText("Решение принято", "Ҡарар ҡабул ителде");
}
