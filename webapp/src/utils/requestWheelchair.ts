import type { RequestFeedItem, RequestWheelchairType } from "../api/requests";

export const requestWheelchairLabels: Record<RequestWheelchairType, [string, string]> = {
  folded: ["Складная коляска", "Бөкләнә торған коляска"],
  seated: ["Еду в коляске", "Коляскала барам"],
};

export const wheelchairUnavailableText: [string, string] = [
  "Подходящая машина пока не подтверждена",
  "Яраҡлы машина әлегә раҫланмаған",
];

type RequestWheelchairFields = Pick<RequestFeedItem, "category" | "wheelchair_type" | "wheelchair_vehicle_unconfirmed"> & {
  wheelchair?: boolean;
  prefs?: string[];
};

export function requestNeedsWheelchairVehicle(item: RequestWheelchairFields): boolean {
  return item.wheelchair_vehicle_unconfirmed === true || (item.category !== "parcel" && item.category !== "cargo" &&
    (item.wheelchair === true || item.wheelchair_type != null || (Array.isArray(item.prefs) && item.prefs.includes("wheelchair"))));
}
