import { serverMs } from "./serverTime";

export function taxiChatDeadline(status: string | undefined, until?: string | null): number | null {
  if (status !== "done" || !until || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$/.test(until)) return null;
  const deadline = serverMs(until);
  return Number.isFinite(deadline) ? deadline : null;
}

export function taxiChatCanWrite(status: string | undefined, deadline: number | null, now: number): boolean {
  if (status === "accepted" || status === "arriving" || status === "onboard") return true;
  return status === "done" && deadline !== null && now < deadline;
}
