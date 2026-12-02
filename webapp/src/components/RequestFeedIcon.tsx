import sprite from "./requestFeedIcons.svg";

export type RequestFeedIconName = "Schedule" | "CheckCircle" | "AltRoute" | "EventSeat" | "Payments" | "Route" | "Badge" | "Verified" | "SmokeFree";

export function RequestFeedIcon({ name, size }: { name: RequestFeedIconName; size: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
    <use href={`${sprite}#${name}`} />
  </svg>;
}
