import type { RequestFeedItem, RequestWheelchairType } from "../api/requests";

export const requestWheelchairLabels: Record<RequestWheelchairType, [string, string]> = {
  folded: ["Складная коляска", "Бөкләнә торған коляска"],
  seated: ["Еду в коляске", "Коляскала барам"],
};

export const wheelchairUnavailableText: [string, string] = [
  "Подходящая машина пока не подтверждена",
  "Яраҡлы машина әлегә раҫланмаған",
];

export function requestNeedsWheelchairVehicle(item: RequestFeedItem): boolean {
  return item.wheelchair_vehicle_unconfirmed === true || (item.category !== "parcel" && item.category !== "cargo" &&
    (item.wheelchair_type != null || (Array.isArray(item.prefs) && item.prefs.includes("wheelchair"))));
}
