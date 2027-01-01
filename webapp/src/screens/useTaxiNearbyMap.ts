import { useEffect, useMemo, useState } from "react";
import { fetchNearbyDrivers, type NearbyDriver } from "../api/instant";

export function useTaxiNearbyMap(
  lat?: number, lng?: number, fallback: NearbyDriver[] | null = [],
): NearbyDriver[] | null {
  // A → B → A означает новый запрос, даже когда координаты совпали с прежними.
  const pickup = useMemo(() => lat == null || lng == null ? null : { lat, lng }, [lat, lng]);
  const [snapshot, setSnapshot] = useState<{ pickup: NonNullable<typeof pickup>; drivers: NearbyDriver[] } | null>(null);
  useEffect(() => {
    if (!pickup) return;
    const controller = new AbortController();
    void fetchNearbyDrivers(pickup.lat, pickup.lng, controller.signal)
      .then(({ drivers }) => {
        if (!controller.signal.aborted && Array.isArray(drivers)) setSnapshot({ pickup, drivers });
      })
      .catch(() => {});
    return () => controller.abort();
  }, [pickup]);
  return snapshot?.pickup === pickup ? snapshot.drivers : fallback;
}
