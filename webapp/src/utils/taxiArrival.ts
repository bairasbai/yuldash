import type { InstantOrder } from "../api/instant";
import { serverMs } from "./serverTime";
import { taxiMapPoint } from "./taxiPoints";
import { taxiRequest } from "./taxiRequest";

export function pickupStatus(order: InstantOrder, appText: (ru: string, ba: string) => string) {
  if (order.status !== "arriving") return null;
  return Number.isFinite(serverMs(order.waiting_started_at))
    ? { title: appText("Машина на месте", "Машина урынында"), note: "" }
    : {
        title: appText("Водитель отметил прибытие", "Йөрөтөүсе килеп етеүен билдәләне"),
        note: appText("Ожидание пока бесплатно", "Көтөү әлегә бушлай"),
      };
}

/** Нужен новый замер именно для этого действия. Координаты линии здесь не используются. */
export async function pickupPosition(explicit: boolean, signal: AbortSignal) {
  return taxiRequest(async guard => {
    const geo = navigator.geolocation;
    if (!geo) return null;
    // Первый запрос не задерживает отметку ради диалога о разрешении.
    if (!explicit && (await navigator.permissions?.query({ name: "geolocation" }))?.state !== "granted") return null;
    if (guard.aborted) return null;
    return new Promise<GeolocationPosition | null>(resolve => {
      geo.getCurrentPosition(resolve, () => resolve(null), {
        enableHighAccuracy: true, maximumAge: 0, timeout: explicit ? 10_000 : 2_000,
      });
    });
  }, signal, explicit ? 12_000 : 2_500).catch(() => null);
}

export function arrivalFix(position: GeolocationPosition | null) {
  if (!position) return null;
  const measuredMs = position.timestamp;
  const age = Date.now() - measuredMs;
  const point = taxiMapPoint(position.coords.latitude, position.coords.longitude);
  if (!point || !Number.isFinite(measuredMs) || age < 0 || age > 60_000) return null;
  return { ...point, measured_at: new Date(measuredMs).toISOString() };
}
