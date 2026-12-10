import { useEffect, useRef, useState } from "react";
import type { BookingMode } from "../api/bookings";
import type { Ride } from "../api/rides";

export function isBookingTimingValid(ride: Ride): boolean {
  if (ride.direct_booking_policy_v52 === false || ride.requires_manual_confirmation === true) return true;
  return ride.requires_manual_confirmation === false && Number.isFinite(Date.parse(ride.booking_server_at ?? "")) &&
    (ride.instant_booking_ends_at == null || Number.isFinite(Date.parse(ride.instant_booking_ends_at)));
}

export function useRideBookingMode(ride: Ride, personalReview: boolean) {
  const manual = ride.requires_manual_confirmation;
  const cutoff = ride.instant_booking_ends_at;
  const serverAt = ride.booking_server_at;
  const clockStart = ride.bookingClockStartMs;
  const cutoffKey = ride.id + ":" + cutoff;
  const earlierDue = useRef<{ key: string; due: number }>();
  const [clock, setClock] = useState<{ cutoff: string; serverAt: string; due: number; passed: boolean }>();

  useEffect(() => {
    if (manual !== false || !cutoff || !serverAt) return;
    const remaining = Date.parse(cutoff) - Date.parse(serverAt);
    if (!Number.isFinite(remaining) || remaining > 2_147_483_647) return;
    const now = performance.now();
    const sampledDue = (clockStart ?? now) + remaining;
    const due = clockStart !== undefined && earlierDue.current?.key === cutoffKey
      ? Math.min(earlierDue.current.due, sampledDue) : sampledDue;
    if (clockStart !== undefined) earlierDue.current = { key: cutoffKey, due };
    const delay = Math.max(0, due - now);
    setClock({ cutoff, serverAt, due, passed: delay === 0 });
    if (delay === 0) return;
    const timer = window.setTimeout(() => setClock({ cutoff, serverAt, due, passed: true }), delay);
    return () => window.clearTimeout(timer);
  }, [manual, cutoff, serverAt, clockStart, cutoffKey]);

  const currentClock = clock?.cutoff === cutoff && clock?.serverAt === serverAt ? clock : undefined;
  const baseMode: BookingMode | undefined = manual === true || currentClock?.passed ? "manual"
    : manual === false ? "instant" : undefined;
  const mode = baseMode && personalReview ? "manual" : baseMode;

  function readMode(): BookingMode | undefined {
    if (mode === "instant" && currentClock && performance.now() >= currentClock.due) {
      setClock({ ...currentClock, passed: true });
      return "manual";
    }
    return mode;
  }
  return { mode, readMode };
}
