import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { getSessionGeneration } from "../api/client";
import { fetchMyBookings } from "../api/bookings";
import { isLiveOwnBooking, type OwnSeatBooking } from "../utils/ownBookings";

type OwnBookingsResult =
  | { status: "ready"; bookings: Map<number, OwnSeatBooking> }
  | { status: "error" };

interface OwnBookingsState {
  owner: string;
  pathname: string;
  result: OwnBookingsResult;
}
interface OwnBookingsContext {
  owner: string | null;
  result: OwnBookingsResult | null;
  refresh: () => void;
}
const Context = createContext<OwnBookingsContext | null>(null);
const noop = () => {};
const DIRECT_RIDE_BOOKINGS_TIMEOUT_MS = 10_000;

/** One private read for the feed/sheet, shared by every card on that page. */
export function OwnBookingsProvider({ children }: { children: ReactNode }) {
  const { isAuthed, user } = useAuth();
  const { pathname } = useLocation();
  const generation = getSessionGeneration();
  const userId = isAuthed ? user?.id ?? null : null;
  const owner = userId === null ? null : `${generation}:${userId}`;
  const ownerRef = useRef(owner);
  ownerRef.current = owner;
  const requestVersion = useRef(0);
  const [state, setState] = useState<OwnBookingsState | null>(null);
  const [revision, setRevision] = useState(0);
  const directRide = /^\/rides\/\d+\/?$/.test(pathname);
  const seatPage = directRide || ["/map", "/rides/feed", "/clinics", "/my-requests"].includes(pathname.replace(/\/+$/, "")) ||
    /^\/requests\/\d+\/responses\/?$/.test(pathname);

  const refresh = useCallback(() => {
    // A completed mutation from A must never invalidate or fetch B's bookings.
    if (owner === null || ownerRef.current !== owner || generation !== getSessionGeneration()) return;
    requestVersion.current++;
    setState(null);
    setRevision(value => value + 1);
  }, [owner, generation]);

  useEffect(() => {
    const version = ++requestVersion.current;
    setState(null);
    if (!seatPage || owner === null || userId === null) return;
    const controller = new AbortController();
    const current = () => !controller.signal.aborted && requestVersion.current === version &&
      ownerRef.current === owner && generation === getSessionGeneration();
    const fail = () => {
      if (current()) setState({ owner, pathname, result: { status: "error" } });
    };
    const timeout = directRide ? setTimeout(() => {
      fail();
      controller.abort();
    }, DIRECT_RIDE_BOOKINGS_TIMEOUT_MS) : undefined;
    fetchMyBookings(controller.signal).then(rows => {
      if (!current()) return;
      const bookings = new Map<number, OwnSeatBooking>();
      rows.forEach(row => { if (isLiveOwnBooking(row)) bookings.set(row.ride_id, row); });
      setState({ owner, pathname, result: { status: "ready", bookings } });
    }).catch(fail).finally(() => clearTimeout(timeout));
    return () => {
      clearTimeout(timeout);
      controller.abort();
    };
  }, [seatPage, directRide, pathname, owner, generation, userId, revision]);

  useEffect(() => {
    if (!seatPage || owner === null || typeof window === "undefined") return;
    window.addEventListener("focus", refresh);
    window.addEventListener("online", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      window.removeEventListener("online", refresh);
    };
  }, [seatPage, owner, refresh]);

  const activeOwner = seatPage ? owner : null;
  const result = activeOwner !== null && state?.owner === activeOwner && state.pathname === pathname ? state.result : null;
  return <Context.Provider value={{ owner: activeOwner, result, refresh }}>{children}</Context.Provider>;
}

export function useOwnBookingQuery(rideId: number) {
  const context = useContext(Context);
  const { isAuthed, user } = useAuth();
  const owner = isAuthed && user ? `${getSessionGeneration()}:${user.id}` : null;
  const current = owner !== null && context?.owner === owner ? context : null;
  const result = current?.result;
  return {
    booking: result?.status === "ready" ? result.bookings.get(rideId) ?? null : null,
    status: result?.status ?? (current ? "loading" : "idle"),
    retry: current?.refresh ?? noop,
  } as const;
}

export function useOwnBooking(rideId: number): OwnSeatBooking | null {
  return useOwnBookingQuery(rideId).booking;
}

export function useRefreshOwnBookings(): () => void {
  return useContext(Context)?.refresh ?? noop;
}
