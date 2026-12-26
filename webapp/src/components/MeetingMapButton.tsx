import { useEffect, useRef, useState } from "react";
import { fetchBookingDetails, type BookingDetails } from "../api/bookings";
import { getSessionGeneration } from "../api/client";
import { useLang } from "../i18n/lang";
import { navigatorUrl } from "../utils/navigator";

interface Props {
  bookingId: number;
  role: BookingDetails["role"];
  version: number;
  kind: "pickup" | "dropoff";
  lat: number;
  lng: number;
  label: string;
  proposalId?: string;
  onChanged: () => void;
}

export function MeetingMapButton({ bookingId, role, version, kind, lat, lng, label, proposalId, onChanged }: Props) {
  const { appText } = useLang();
  const generation = getSessionGeneration();
  const scope = JSON.stringify([generation, bookingId, role, version, kind, lat, lng, proposalId]);
  const activeScope = useRef(scope);
  activeScope.current = scope;
  const request = useRef<AbortController>();
  const [state, setState] = useState<"checking" | "failed">();
  useEffect(() => {
    setState(undefined);
    return () => {
      request.current?.abort();
      request.current = undefined;
    };
  }, [scope]);

  async function open() {
    if (request.current || generation !== getSessionGeneration()) return;
    const controller = new AbortController();
    request.current = controller;
    setState("checking");
    const current = () => !controller.signal.aborted && activeScope.current === scope && generation === getSessionGeneration();
    try {
      const fresh = await fetchBookingDetails(bookingId, controller.signal);
      if (!current()) return;
      const proposal = fresh.meeting_proposal;
      const pickup = kind === "pickup";
      const samePoint = proposalId
        ? proposal?.proposal_id === proposalId && proposal.kind === kind && !proposal.branch_paused &&
          !proposal.point?.clear && proposal.point?.lat === lat && proposal.point?.lng === lng
        : !fresh.paused_points?.includes(kind) &&
          (pickup ? fresh.meet_lat === lat && fresh.meet_lng === lng : fresh.alight_lat === lat && fresh.alight_lng === lng);
      const visible = role === "driver" ? fresh.status === "confirmed" || fresh.status === "onboard"
        : fresh.status !== "cancelled" && fresh.status !== "done";
      if (fresh.booking_id === bookingId && fresh.role === role && visible && (fresh.meeting_version ?? 0) === version && samePoint) {
        window.location.assign(navigatorUrl(lat, lng));
        setState(undefined);
      } else {
        setState("failed");
        onChanged();
      }
    } catch {
      if (current()) setState("failed");
    } finally {
      if (request.current === controller) request.current = undefined;
    }
  }

  return <>
    <button type="button" className="btn-soft trip-btn" disabled={state === "checking"}
      aria-busy={state === "checking"} onClick={() => void open()}>{label}</button>
    {state === "failed" && <span className="form-error" role="alert">
      {appText("Не получилось проверить место встречи. Повтори попытку.", "Осрашыу урынын тикшереп булманы. Ҡабатлап ҡара.")}
    </span>}
  </>;
}
