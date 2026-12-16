import type { TaxiApplication } from "../api/instant";

export async function confirmSaved<WriteResult, Current>(
  write: () => Promise<WriteResult>,
  read: () => Promise<Current>,
  matches: (value: WriteResult | Current) => boolean,
  isCurrent: () => boolean,
): Promise<WriteResult | Current> {
  if (!isCurrent()) throw new Error("Session changed");
  try {
    const value = await write();
    if (isCurrent() && matches(value)) return value;
    throw new Error("Write could not be confirmed");
  } catch (error) {
    // A response can be lost after the server commits. Read once before offering a retry.
    if (!isCurrent()) throw error;
    const value = await read().catch(() => null);
    if (isCurrent() && value !== null && matches(value)) return value;
    throw error;
  }
}

export function needsNewTaxiPolicy(
  app: Pick<TaxiApplication, "osago_until" | "osago_photo_required"> | null,
  date: string,
): boolean {
  return Boolean(app && (app.osago_photo_required ||
    (app.osago_until && date > app.osago_until)));
}

export function canJoinTaxiLine(
  app: Pick<TaxiApplication, "status" | "docs_expired"> | null,
): boolean {
  return app?.status === "approved" && !app.docs_expired;
}

export function recognizedDriverVerdict(status: { docs_status: string; verified: boolean }): string {
  return status.docs_status === "verified" && !status.verified ? "none" : status.docs_status;
}
