import { ApiError, apiCommand, isAccountSession } from "./client";
import type { DetourKind } from "./bookingDetour";
import {
  SHORTFALL_COVER_CONSENT_SCOPE, readShortfallCoverCommand, releaseShortfallCoverCommand,
  reserveShortfallCoverCommand, resolveShortfallCoverCommand,
  type BookingCommandOwner, type ShortfallCoverTerms, type SavedShortfallCoverCommand,
} from "../utils/bookingCommandStore";
import { commandFingerprint } from "../utils/commandFingerprint";
import { serverDate } from "../utils/serverTime";
import { BOOKING_RETRY_WINDOW } from "./bookingCommands";

export type CoverConsentReceipt = ShortfallCoverTerms & { accepted_at: string };
type CoverConsentOutcome =
  | { state: "saved"; receipt: CoverConsentReceipt }
  | { state: "rejected" }
  | { state: "unseen" };

function amount(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= 2_147_483_647;
}

function coverTerms(value: unknown): ShortfallCoverTerms {
  if (!value || typeof value !== "object") throw new Error("Invalid full detour contribution");
  const { terms_key, sides, total_rubles, maximum_rubles } = value as Partial<ShortfallCoverTerms>;
  const validSides = Array.isArray(sides) && (sides.length === 1 && (sides[0] === "pickup" || sides[0] === "dropoff") ||
    sides.length === 2 && sides[0] === "pickup" && sides[1] === "dropoff");
  if (typeof terms_key !== "string" || !/^[0-9a-f]{64}$/.test(terms_key) || !validSides ||
      !amount(total_rubles) || !amount(maximum_rubles) || total_rubles > maximum_rubles) {
    throw new Error("Invalid full detour contribution");
  }
  return { terms_key, sides: sides as DetourKind[], total_rubles, maximum_rubles };
}

export function sameShortfallCover(a: ShortfallCoverTerms, b: ShortfallCoverTerms | null | undefined): boolean {
  return b != null && a.terms_key === b.terms_key && a.total_rubles === b.total_rubles && a.maximum_rubles === b.maximum_rubles &&
    a.sides.length === b.sides.length && a.sides.every((side, index) => side === b.sides[index]);
}

function active(owner: BookingCommandOwner, signal: AbortSignal) {
  if (signal.aborted || !isAccountSession(owner)) throw new Error("Booking session changed");
}

function body(terms: ShortfallCoverTerms): string {
  return JSON.stringify({ terms_key: terms.terms_key, total_rubles: terms.total_rubles });
}

export async function previewShortfallCover(owner: BookingCommandOwner, bookingId: number, signal: AbortSignal) {
  try {
    const value = await apiCommand<unknown>("/bookings/" + bookingId + "/detour/shortfall/cover-preview", owner, { method: "GET", signal });
    if (value && typeof value === "object" && !("terms_key" in value)) return null;
    return coverTerms(value);
  } catch (failure) {
    if (failure instanceof ApiError && (failure.status === 404 ||
        failure.status === 409 && failure.code === "detour_shortfall_cover_unavailable")) return null;
    throw failure;
  }
}

export async function prepareShortfallCover(owner: BookingCommandOwner, bookingId: number, version: number,
    terms: ShortfallCoverTerms, signal: AbortSignal) {
  const checked = coverTerms(terms);
  const { payloadHash } = await commandFingerprint(SHORTFALL_COVER_CONSENT_SCOPE, bookingId, JSON.parse(body(checked)));
  active(owner, signal);
  return reserveShortfallCoverCommand(owner, { bookingId, version, terms: checked, hash: payloadHash });
}

function coverReceipt(value: unknown, command: SavedShortfallCoverCommand): CoverConsentReceipt {
  const terms = coverTerms(value);
  const { accepted_at } = value as Partial<CoverConsentReceipt>;
  const acceptedAt = typeof accepted_at === "string" ? serverDate(accepted_at) : null;
  if (!sameShortfallCover(command.terms, terms) || typeof accepted_at !== "string" ||
      !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$/.test(accepted_at) ||
      !acceptedAt || acceptedAt.toISOString().slice(0, 19) !== accepted_at.slice(0, 19)) {
    throw new Error("Unexpected detour contribution receipt");
  }
  return { ...terms, accepted_at };
}

async function readReceipt(owner: BookingCommandOwner, command: SavedShortfallCoverCommand, signal: AbortSignal) {
  try {
    const route = "/bookings/" + command.bookingId + "/detour/shortfall/cover-receipt?terms_key=" + encodeURIComponent(command.terms.terms_key);
    return coverReceipt(await apiCommand<unknown>(route, owner, { method: "GET", signal }), command);
  } catch (failure) {
    if (failure instanceof ApiError && failure.status === 404 && failure.code === "detour_shortfall_cover_receipt_missing") return null;
    throw failure;
  }
}

async function saved(owner: BookingCommandOwner, command: SavedShortfallCoverCommand, receipt: CoverConsentReceipt,
    signal: AbortSignal): Promise<CoverConsentOutcome> {
  active(owner, signal);
  if (!await resolveShortfallCoverCommand(owner, command)) throw new Error("Booking command superseded");
  active(owner, signal);
  return { state: "saved", receipt };
}

export async function checkShortfallCover(owner: BookingCommandOwner, command: SavedShortfallCoverCommand,
    signal: AbortSignal): Promise<CoverConsentOutcome> {
  const receipt = await readReceipt(owner, command, signal);
  if (receipt) return saved(owner, command, receipt, signal);
  const intent = await apiCommand<IntentResult>(intentPath(command), owner, { method: "GET", signal });
  return coverIntent(owner, command, intent, signal);
}

interface IntentResult {
  state: string;
  scope: string | null;
  ref_kind: string | null;
  ref_id: number | null;
  current: unknown;
  result_code: string | null;
}

function intentPath(command: SavedShortfallCoverCommand) {
  return "/command-intents/" + encodeURIComponent(command.key);
}

async function coverIntent(owner: BookingCommandOwner, command: SavedShortfallCoverCommand,
    intent: IntentResult, signal: AbortSignal): Promise<CoverConsentOutcome> {
  active(owner, signal);
  if (intent.ref_kind === null && intent.ref_id === null && intent.current === null) {
    if (intent.state === "unseen" && intent.scope === null && intent.result_code === null) return { state: "unseen" };
    if (intent.scope === SHORTFALL_COVER_CONSENT_SCOPE && (intent.state === "rejected" || intent.state === "closed_no_effect")) {
      await releaseShortfallCoverCommand(owner, command);
      return { state: "rejected" };
    }
  }
  if (intent.state === "applied" && intent.scope === SHORTFALL_COVER_CONSENT_SCOPE &&
      intent.ref_kind === "booking" && intent.ref_id === command.bookingId) {
    const committed = await readReceipt(owner, command, signal);
    if (committed) return saved(owner, command, committed, signal);
  }
  throw new Error("Unexpected detour contribution command");
}

export async function closeShortfallCover(owner: BookingCommandOwner, command: SavedShortfallCoverCommand,
    signal: AbortSignal): Promise<CoverConsentOutcome> {
  const current = await checkShortfallCover(owner, command, signal);
  if (current.state !== "unseen") return current;
  const intent = await apiCommand<IntentResult>(intentPath(command) + "/close", owner, {
    method: "POST", signal, oneShot: true,
    body: JSON.stringify({ scope: SHORTFALL_COVER_CONSENT_SCOPE, target_id: command.bookingId, payload_hash: command.hash }),
    allowAttempt: async () => {
      const stored = await readShortfallCoverCommand(owner, command.bookingId);
      return stored?.key === command.key && stored.state === "unknown";
    },
  });
  return coverIntent(owner, command, intent, signal);
}

export function canRetryShortfallCover(command: SavedShortfallCoverCommand, version: number): boolean {
  const age = Date.now() - command.createdAt;
  return command.state === "unknown" && command.version === version && age >= 0 && age < BOOKING_RETRY_WINDOW;
}

export async function submitShortfallCover(owner: BookingCommandOwner, command: SavedShortfallCoverCommand,
    version: number, signal: AbortSignal, isAvailable: () => boolean): Promise<CoverConsentOutcome> {
  const current = await checkShortfallCover(owner, command, signal);
  if (current.state !== "unseen" || !canRetryShortfallCover(command, version) || !isAvailable()) return current;
  const preview = await previewShortfallCover(owner, command.bookingId, signal);
  if (!sameShortfallCover(command.terms, preview)) return current;
  const wire = body(command.terms);
  const { payloadHash } = await commandFingerprint(SHORTFALL_COVER_CONSENT_SCOPE, command.bookingId, JSON.parse(wire));
  if (payloadHash !== command.hash) throw new Error("Detour contribution fingerprint changed");
  active(owner, signal);
  const allowAttempt = async () => {
    const previous = await readShortfallCoverCommand(owner, command.bookingId);
    return previous?.key === command.key && previous.state === "unknown" && isAvailable();
  };
  try {
    const route = "/bookings/" + command.bookingId + "/commands/v1/accept-detour-shortfall-cover";
    const result = await apiCommand<unknown>(route, owner, { method: "POST", body: wire, key: command.key,
      signal, oneShot: true, allowAttempt });
    return await saved(owner, command, coverReceipt(result, command), signal);
  } catch {
    active(owner, signal);
    return checkShortfallCover(owner, command, signal);
  }
}
