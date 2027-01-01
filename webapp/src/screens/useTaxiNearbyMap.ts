import { useEffect, useMemo, useState } from "react";
import { fetchNearbyDrivers, type NearbyDriver } from "../api/instant";
import { pickupObservationRemaining, startPickupObservation } from "../utils/taxiPickupTiming";

export function useTaxiNearbyMap(
  lat?: number, lng?: number, refreshOnReturn = false,
): NearbyDriver[] | null {
  // A → B → A означает новый запрос, даже когда координаты совпали с прежними.
  const pickup = useMemo(() => lat == null || lng == null ? null : { lat, lng }, [lat, lng]);
  const [snapshot, setSnapshot] = useState<{ pickup: NonNullable<typeof pickup>; drivers: NearbyDriver[] } | null>(null);
  useEffect(() => {
    if (!pickup) return;
    let controller: AbortController | undefined;
    let expires: ReturnType<typeof setTimeout> | undefined;
    const read = () => {
      controller?.abort();
      clearTimeout(expires);
      const request = new AbortController();
      controller = request;
      const started = refreshOnReturn ? startPickupObservation() : null;
      if (started) setSnapshot(null);
      void fetchNearbyDrivers(pickup.lat, pickup.lng, request.signal)
        .then(({ drivers }) => {
          if (request.signal.aborted || !Array.isArray(drivers)) return;
          const next = { pickup, drivers };
          if (started) {
            const remaining = pickupObservationRemaining(started);
            if (remaining <= 0) return;
            expires = setTimeout(() => setSnapshot(current => current === next ? null : current), remaining);
          }
          setSnapshot(next);
        })
        .catch(() => {});
    };
    const onVisibility = () => { if (!document.hidden) read(); };
    const onPageShow = (event: PageTransitionEvent) => { if (event.persisted) onVisibility(); };
    read();
    if (refreshOnReturn) {
      document.addEventListener("visibilitychange", onVisibility);
      window.addEventListener("pageshow", onPageShow);
    }
    return () => {
      controller?.abort();
      clearTimeout(expires);
      if (refreshOnReturn) {
        document.removeEventListener("visibilitychange", onVisibility);
        window.removeEventListener("pageshow", onPageShow);
      }
    };
  }, [pickup, refreshOnReturn]);
  return snapshot?.pickup === pickup ? snapshot.drivers : (refreshOnReturn ? null : []);
}
