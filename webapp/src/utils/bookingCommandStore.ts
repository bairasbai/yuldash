import { API_BASE, isAccountSession } from "../api/client";
import { COMMAND_KEY_PREFIX } from "./commandFingerprint";
import type { DetourKind } from "../api/bookingDetour";
import type { TripStatus } from "../api/family";
import type { BookingMode, ChildRestraintCount, ChildRestraintMode } from "../api/bookings";
import type { RoadwayBookingInput } from "../api/roadwayPin";
import { purgePassengerTripStatusActions } from "./outboxStore";
import type { DetourOwnerOutcome } from "../api/detourOwnerAnswers";
import type { RefusalCommand, RefusalIdentity, RefusalRole } from "../api/driverDetourRefusal";
import type { RideSeriesIntent, RideSeriesResult } from "./rideSeriesIntent";

type State = "unknown" | "applied" | "rejected" | "closed_no_effect";
interface CommandSlot {
  key: string;
  hash: string;
  createdAt: number;
  state: State;
}
export interface PublicBookingSelection {
  version: 1;
  pickup: string;
  dropoff: string;
  seats: number;
  price?: number;
  payMethod?: "cash" | "sbp" | "negotiate";
  payAmount?: number;
  frontSeat?: boolean;
  largeBaggage?: boolean;
  routeDetour?: boolean;
  boardingAssistance?: true;
  travelerCount?: number;
  baggageSeats?: number;
  baggageSurchargeRubles?: number;
}
export interface BookingCommand extends CommandSlot {
  rideId: number;
  expectedMode?: BookingMode;
  expectedCodriverVersion?: number;
  /** Missing on old rows. Null means the original request omitted the version. */
  expectedTermsVersion?: number | null;
  forAnother?: true;
  boardingAssistance?: true;
  withTravelerCount?: true;
  withBaggageSurcharge?: true;
  childRestraintMode?: ChildRestraintMode;
  childRestraintRequest?: ChildRestraintCount;
  publicSelection?: PublicBookingSelection;
  withRoadwayPin?: true;
  roadwaySelection?: RoadwayBookingInput;
}
export interface RidePublication extends CommandSlot {
  draftHash: string;
  stopLanguage: "ru" | "ba";
  utcOffsetMinutes: number;
}
type PublicationRow = RidePublication | RideSeriesIntent | { key: string; state: "released" };
export interface BookingCommandOwner {
  userId: number;
  generation: string;
  namespace: string;
}
const MAX_SLOTS = 64;
const DATABASE = "yuldash-booking-commands-v1";
const STORE = "accounts";

export function bookingCommandOwner(
  user: { id: number; created_at?: string } | null | undefined, generation: string,
): BookingCommandOwner | null {
  if (!user || !Number.isSafeInteger(user.id) || user.id <= 0 || !user.created_at || !generation) return null;
  return { userId: user.id, generation, namespace: JSON.stringify([API_BASE, user.id, user.created_at]) };
}

export function isCurrentBookingOwner(owner: BookingCommandOwner): boolean {
  return isAccountSession(owner);
}

type Edit<T, Row> = { result: T; updated?: Row[] | null };
function transaction<T, Row = BookingCommand>(
  owner: BookingCommandOwner, edit: (rows: Row[], related: unknown) => Edit<T, Row>,
  requireCurrent = true, storageKey = owner.namespace, relatedKey?: string,
): Promise<T> {
  return commandStoreTransaction(storageKey, () => !requireCurrent || isCurrentBookingOwner(owner), edit, relatedKey);
}

async function commandStoreTransaction<T, Row>(
  storageKey: string, active: () => boolean, edit: (rows: Row[], related: unknown) => Edit<T, Row>, relatedKey?: string,
): Promise<T> {
  if (!active()) throw new Error("Booking session changed");
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    let blocked = false;
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onerror = () => reject(request.error);
    request.onblocked = () => { blocked = true; reject(new Error("Booking storage blocked")); };
    request.onsuccess = () => {
      if (blocked) request.result.close();
      else resolve(request.result);
    };
  });
  try {
    if (!active()) throw new Error("Booking session changed");
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite", { durability: "strict" });
      const store = tx.objectStore(STORE);
      let result: T;
      tx.onabort = () => reject(tx.error ?? new Error("Booking storage aborted"));
      tx.oncomplete = () => active() ? resolve(result) : reject(new Error("Booking session changed"));
      const request = store.get(storageKey);
      const apply = (related?: unknown) => {
        try {
          if (!active()) throw new Error("Booking session changed");
          const { updated, result: value } = edit(request.result ?? [], related);
          result = value;
          if (updated === null) store.delete(storageKey);
          else if (updated !== undefined) store.put(updated, storageKey);
        } catch (error) { tx.abort(); reject(error); }
      };
      request.onsuccess = () => {
        if (relatedKey === undefined) apply();
        else {
          const related = store.get(relatedKey);
          related.onsuccess = () => apply(related.result ?? []);
        }
      };
    });
  } finally {
    db.close();
  }
}

export function readBookingCommand(owner: BookingCommandOwner, rideId: number) {
  return transaction(owner, rows => ({ result: rows.find(row => row.rideId === rideId) }));
}

export function readPendingBookingCommands(owner: BookingCommandOwner): Promise<BookingCommand[]> {
  return transaction(owner, rows => ({ result: rows.filter(row => row.state === "unknown") }));
}

type Reservation = { status: "reserved" | "existing"; command: BookingCommand } | { status: "full" };
export function reserveBookingCommand(
  owner: BookingCommandOwner, rideId: number, hash: string, replaceKey?: string, expectedTermsVersion?: number | null,
  forAnother = false, publicSelection?: PublicBookingSelection, boardingAssistance = false, withTravelerCount = false,
  expectedMode?: BookingMode,
  expectedCodriverVersion?: number,
  withBaggageSurcharge = false,
  childRestraintMode?: ChildRestraintMode,
  childRestraintRequest?: ChildRestraintCount,
  roadwaySelection?: RoadwayBookingInput,
): Promise<Reservation> {
  return transaction<Reservation>(owner, rows => {
    const prior = rows.find(row => row.rideId === rideId);
    if (prior && (prior.state === "unknown" || prior.key !== replaceKey)) {
      return { result: { status: "existing", command: prior } };
    }
    const updated = rows.filter(row => row !== prior);
    if (updated.length >= MAX_SLOTS) {
      const evict = updated.findIndex(row => row.state !== "unknown");
      if (evict === -1) return { result: { status: "full" } };
      updated.splice(evict, 1);
    }
    const command: BookingCommand = {
      rideId, key: COMMAND_KEY_PREFIX + crypto.randomUUID(), hash, createdAt: Date.now(), state: "unknown",
      ...(expectedTermsVersion !== undefined ? { expectedTermsVersion } : {}),
      ...(expectedMode !== undefined ? { expectedMode } : {}),
      ...(expectedCodriverVersion !== undefined ? { expectedCodriverVersion } : {}),
      ...(forAnother ? { forAnother: true as const } : {}),
      ...(boardingAssistance ? { boardingAssistance: true as const } : {}),
      ...(withTravelerCount ? { withTravelerCount: true as const } : {}),
      ...(withBaggageSurcharge ? { withBaggageSurcharge: true as const } : {}),
      ...(childRestraintMode === undefined ? {} : { childRestraintMode }),
      ...(childRestraintRequest === undefined ? {} : { childRestraintRequest }),
      ...(publicSelection ? { publicSelection } : {}),
      ...(roadwaySelection ? { withRoadwayPin: true as const, roadwaySelection } : {}),
    };
    updated.push(command);
    return { result: { status: "reserved", command }, updated };
  });
}

export function resolveBookingCommand(
  owner: BookingCommandOwner, command: BookingCommand, state: Exclude<State, "unknown">,
): Promise<boolean> {
  return transaction(owner, rows => {
    const current = rows.find(row => row.rideId === command.rideId);
    if (current?.key !== command.key) return { result: false };
    if (current.state !== "unknown" && current.state !== state) return { result: false };
    if (current.state === state && !current.publicSelection && !current.roadwaySelection) return { result: true };
    const { publicSelection: _selection, roadwaySelection: _roadwaySelection, ...metadata } = current;
    return { result: true, updated: rows.map(row => row === current ? { ...metadata, state } : row) };
  });
}

type TaxiPaymentHold = { orderId: number; key: string };
// A null key records a paid receipt and cannot match an earlier reservation during cleanup.
type TaxiPaymentRow = TaxiPaymentHold | { orderId: number; key: null };

function taxiPaymentKey(owner: BookingCommandOwner): string {
  return JSON.stringify(["taxi.order_payment", owner.namespace]);
}

function taxiPaymentTransaction<T>(
  owner: BookingCommandOwner, edit: (rows: TaxiPaymentRow[]) => Edit<T, TaxiPaymentRow>, requireCurrent = true,
): Promise<T> {
  return transaction<T, TaxiPaymentRow>(owner, rows => {
    if (!Array.isArray(rows) || rows.some(row => !Number.isSafeInteger(row?.orderId) || row.orderId <= 0 ||
      (row.key !== null && (typeof row.key !== "string" || !row.key)))) {
      throw new Error("Invalid taxi payment storage");
    }
    return edit(rows);
  }, requireCurrent, taxiPaymentKey(owner));
}

export function hasTaxiPaymentHold(owner: BookingCommandOwner, orderId: number): Promise<boolean> {
  return taxiPaymentTransaction(owner, rows => ({ result: rows.some(row => row.orderId === orderId) }));
}

export function reserveTaxiPaymentHold(owner: BookingCommandOwner, orderId: number): Promise<TaxiPaymentHold | null> {
  // Check the owner before saving and return the key even if sign-out occurs immediately after the commit.
  return taxiPaymentTransaction<TaxiPaymentHold | null>(owner, rows => {
    if (!isCurrentBookingOwner(owner) || !Number.isSafeInteger(orderId) || orderId <= 0) {
      throw new Error("Invalid taxi payment request");
    }
    if (rows.some(row => row.orderId === orderId)) return { result: null };
    const hold = { orderId, key: crypto.randomUUID() };
    return { result: hold, updated: [...rows, hold] };
  }, false);
}

export function ownsTaxiPaymentHold(owner: BookingCommandOwner, hold: TaxiPaymentHold): Promise<boolean> {
  return taxiPaymentTransaction(owner, rows => ({
    result: rows.some(row => row.orderId === hold.orderId && row.key === hold.key),
  }));
}

export function releaseTaxiPaymentHold(owner: BookingCommandOwner, hold: TaxiPaymentHold): Promise<void> {
  return taxiPaymentTransaction(owner, rows => {
    const remaining = rows.filter(row => row.orderId !== hold.orderId || row.key !== hold.key);
    return { result: undefined, updated: remaining.length === rows.length ? undefined : remaining };
  }, false);
}

export function recordPaidTaxiReceipt(owner: BookingCommandOwner, orderId: number): Promise<void> {
  return taxiPaymentTransaction(owner, rows => {
    if (rows.some(row => row.orderId === orderId && row.key === null)) return { result: undefined };
    const remaining = rows.filter(row => row.orderId !== orderId);
    return { result: undefined, updated: [...remaining, { orderId, key: null }] };
  });
}

function publicationKey(owner: BookingCommandOwner): string {
  return JSON.stringify(["ride.create", owner.namespace]);
}

function publicationTransaction<T>(
  owner: BookingCommandOwner, edit: (rows: PublicationRow[]) => Edit<T, PublicationRow>,
  requireCurrent = true,
): Promise<T> {
  return transaction(owner, edit, requireCurrent, publicationKey(owner));
}

export function readPublicationSlot(owner: BookingCommandOwner) {
  return publicationTransaction<{
    revision: string | null; command?: RidePublication; series?: RideSeriesIntent;
  }>(owner, ([row]) => {
    if (row && "mode" in row) return { result: { revision: row.key, series: row } };
    return { result: { revision: row?.key ?? null, command: row?.state === "released" ? undefined : row } };
  });
}

type PublicationReservation =
  | { status: "reserved" | "existing"; command: RidePublication }
  | { status: "stale" };

export function reserveRidePublication(
  owner: BookingCommandOwner, revision: string | null, hash: string,
  normalization: Pick<RidePublication, "draftHash" | "stopLanguage" | "utcOffsetMinutes">,
) {
  return publicationTransaction<PublicationReservation>(owner, ([prior]) => {
    if (prior && "mode" in prior) return { result: { status: "stale" } };
    if (prior && prior.state !== "released") return { result: { status: "existing", command: prior } };
    if ((prior?.key ?? null) !== revision) return { result: { status: "stale" } };
    const command: RidePublication = {
      key: COMMAND_KEY_PREFIX + crypto.randomUUID(), hash, ...normalization,
      createdAt: Date.now(), state: "unknown",
    };
    return { result: { status: "reserved", command }, updated: [command] };
  });
}

export function resolveRidePublication(
  owner: BookingCommandOwner, command: RidePublication, state: Exclude<State, "unknown">,
): Promise<boolean> {
  return publicationTransaction(owner, ([current]) => {
    if (current?.key !== command.key || "mode" in current) return { result: false };
    if (current.state !== "unknown") return { result: current.state === state };
    return { result: true, updated: [{ ...current, state }] };
  });
}

export function releaseRidePublication(owner: BookingCommandOwner, command: RidePublication): Promise<boolean> {
  return publicationTransaction(owner, ([current]) => {
    if (current?.key !== command.key || "mode" in current ||
        current.state === "unknown" || current.state === "released") return { result: false };
    return { result: true, updated: [{ key: current.key, state: "released" }] };
  });
}


export function reserveRideSeries(owner: BookingCommandOwner, revision: string | null, series: RideSeriesIntent) {
  return publicationTransaction(owner, ([prior]) => {
    if ((prior?.key ?? null) !== revision || (prior && (!("state" in prior) || prior.state !== "released"))) {
      return { result: false };
    }
    return { result: true, updated: [series] };
  });
}

export function updateRideSeries(owner: BookingCommandOwner, series: RideSeriesIntent, updates: RideSeriesResult[]) {
  return publicationTransaction<RideSeriesIntent | undefined>(owner, ([current]) => {
    if (current?.key !== series.key || !("mode" in current)) return { result: undefined };
    const byDate = new Map(updates.map(item => [item.depart_at, item]));
    const items = current.items.map(item => {
      const update = byDate.get(item.depart_at);
      return item.outcome === "unknown" && update ? { ...item, ...update } : item;
    });
    const updated = { ...current, items };
    return { result: updated, updated: [updated] };
  });
}

export function replaceRejectedSeriesDates(
  owner: BookingCommandOwner, series: RideSeriesIntent, retry: RideSeriesIntent, replacedDates: string[],
) {
  return publicationTransaction<RideSeriesIntent | undefined>(owner, ([current]) => {
    if (current?.key !== series.key || !("mode" in current) || current.items.some(item => item.outcome === "unknown")) {
      return { result: undefined };
    }
    const rejected = current.items.filter(item => item.outcome === "rejected");
    const replaced = new Set(replacedDates);
    if (!replaced.size || replaced.size !== replacedDates.length || replaced.size !== retry.items.length ||
        replacedDates.some(date => !rejected.some(item => item.depart_at === date))) {
      return { result: undefined };
    }
    const retained = current.items.filter(item => !replaced.has(item.depart_at));
    if (retry.items.some(item => retained.some(ride => ride.depart_at === item.depart_at))) {
      return { result: undefined };
    }
    const updated = { ...retry, items: [...retained, ...retry.items].sort((a, b) => a.depart_at.localeCompare(b.depart_at)) };
    return { result: updated, updated: [updated] };
  });
}

export function releaseRideSeries(owner: BookingCommandOwner, series: RideSeriesIntent) {
  return publicationTransaction(owner, ([current]) => {
    if (current?.key !== series.key || !("mode" in current) || current.items.some(item => item.outcome === "unknown")) {
      return { result: false };
    }
    return { result: true, updated: [{ key: current.key, state: "released" }] };
  });
}


export type PassengerBookingDecisionAction = "passenger_cancel" | "passenger_cancel_shortfall" | "passenger_shortfall_junction";
export type DriverBookingDecisionAction = "confirm" | "confirm_assisted" | "confirm_baggage_surcharge" |
  "confirm_child_restraint" | "child_restraint_refusal" | "decline";
export type BookingDecisionAction = DriverBookingDecisionAction | PassengerBookingDecisionAction;

export function isPassengerBookingDecision(action: BookingDecisionAction): action is PassengerBookingDecisionAction {
  return action === "passenger_cancel" || action === "passenger_cancel_shortfall" || action === "passenger_shortfall_junction";
}
export interface ChildRestraintAcknowledgement {
  termsVersion: number;
  boardingAssistance: boolean;
}
interface ChildRestraintDecisionTerms {
  meetingVersion?: number;
  childRestraintAcknowledgement?: ChildRestraintAcknowledgement;
}
export interface BookingDecision extends CommandSlot, ChildRestraintDecisionTerms {
  bookingId: number;
  action: BookingDecisionAction;
  termsKey?: string;
  reason?: string;
  side?: DetourKind;
}

const DRIVER_DECISION_SCOPE = "booking.driver_decision";
const DRIVER_STAGE_SCOPE = "booking.driver_status";
const bookingDecisionActions: BookingDecisionAction[] = [
  "confirm", "confirm_assisted", "confirm_baggage_surcharge", "confirm_child_restraint", "child_restraint_refusal",
  "decline", "passenger_cancel", "passenger_cancel_shortfall", "passenger_shortfall_junction",
];
const driverStageNames: DriverStage[] = ["boarded", "done", "no_show"];

/** Read adjacent commands in the same IndexedDB transaction when reserving a conflicting action. */
export function relatedCommandBlocks(rows: unknown, bookingId: number, related: "decisions" | "stages"): boolean {
  if (!Array.isArray(rows)) return true;
  return Array.from(rows).some(row => {
    if (!row || !Number.isSafeInteger(row.bookingId) || row.bookingId <= 0 ||
        !["unknown", "applied", "rejected", "closed_no_effect"].includes(row.state) ||
        typeof row.key !== "string" || typeof row.hash !== "string") return true;
    if (related === "decisions" ? !bookingDecisionActions.includes(row.action) : !driverStageNames.includes(row.stage)) return true;
    return row.bookingId === bookingId && row.state === "unknown" &&
      (related === "stages" || row.action === "child_restraint_refusal");
  });
}

function driverDecisionTransaction<T>(
  owner: BookingCommandOwner, edit: (rows: BookingDecision[], related: unknown) => Edit<T, BookingDecision>,
  requireCurrent = true, relatedKey?: string,
): Promise<T> {
  return transaction(owner, edit, requireCurrent, JSON.stringify([DRIVER_DECISION_SCOPE, owner.namespace]), relatedKey);
}

export function readDriverDecisions(owner: BookingCommandOwner) {
  return driverDecisionTransaction(owner, rows => ({ result: rows }));
}

export function reserveDriverDecision(
  owner: BookingCommandOwner, bookingId: number, action: BookingDecisionAction, hash: string,
  previousKey: string | undefined, termsKey?: string, reason?: string, side?: DetourKind,
  restraint?: ChildRestraintDecisionTerms,
): Promise<BookingDecision | undefined> {
  const refusal = action === "child_restraint_refusal";
  return driverDecisionTransaction(owner, (rows, stages) => {
    if (refusal && relatedCommandBlocks(stages, bookingId, "stages")) return { result: undefined };
    const prior = rows.find(row => row.bookingId === bookingId);
    if (prior?.state === "unknown" || prior?.key !== previousKey) return { result: undefined };
    const updated = rows.filter(row => row !== prior);
    if (updated.length >= MAX_SLOTS) {
      const evict = updated.findIndex(row => row.state !== "unknown");
      if (evict < 0) return { result: undefined };
      updated.splice(evict, 1);
    }
    const decision: BookingDecision = {
      key: COMMAND_KEY_PREFIX + crypto.randomUUID(), hash, createdAt: Date.now(), state: "unknown",
      bookingId, action, ...(termsKey === undefined ? {} : { termsKey }), ...(reason === undefined ? {} : { reason }),
      ...(side === undefined ? {} : { side }),
      ...restraint,
    };
    return { result: decision, updated: [...updated, decision] };
  }, true, refusal ? JSON.stringify([DRIVER_STAGE_SCOPE, owner.namespace]) : undefined);
}

export function resolveDriverDecision(owner: BookingCommandOwner, decision: BookingDecision, state: State) {
  return driverDecisionTransaction(owner, rows => {
    const current = rows.find(row => row.bookingId === decision.bookingId);
    if (current?.key !== decision.key) return { result: false };
    if (current.state !== "unknown" || state === "unknown") return { result: current.state === state };
    return { result: true, updated: rows.map(row => row === current ? { ...row, state } : row) };
  });
}

export type DriverStage = "boarded" | "done" | "no_show";

interface BookingStageCommand<Stage extends string> extends CommandSlot {
  bookingId: number;
  stage: Stage;
}

export type DriverStageCommand = BookingStageCommand<DriverStage>;
export type PassengerTripStatusCommand = BookingStageCommand<TripStatus>;
export const PASSENGER_TRIP_STATUS_SCOPE = "booking.trip_status";

function bookingStageStore<Stage extends string>(scope: string) {
  type Row = BookingStageCommand<Stage>;
  function stageTransaction<T>(
    owner: BookingCommandOwner, edit: (rows: Row[], related: unknown) => Edit<T, Row>, requireCurrent = true,
    relatedKey?: string,
  ): Promise<T> {
    return transaction(owner, edit, requireCurrent, JSON.stringify([scope, owner.namespace]), relatedKey);
  }
  return {
    read: (owner: BookingCommandOwner) => stageTransaction(owner, rows => ({ result: rows })),
    reserve(owner: BookingCommandOwner, bookingId: number, stage: Stage, hash: string, previousKey: string | undefined) {
      const driverStage = scope === DRIVER_STAGE_SCOPE;
      return stageTransaction<Row | undefined>(owner, (rows, decisions) => {
        if (driverStage && relatedCommandBlocks(decisions, bookingId, "decisions")) return { result: undefined };
        const prior = rows.find(row => row.bookingId === bookingId);
        if (prior?.state === "unknown" || prior?.key !== previousKey) return { result: undefined };
        const updated = rows.filter(row => row !== prior);
        if (updated.length >= MAX_SLOTS) {
          const evict = updated.findIndex(row => row.state !== "unknown");
          if (evict < 0) return { result: undefined };
          updated.splice(evict, 1);
        }
        const command: Row = {
          bookingId, stage, hash, key: COMMAND_KEY_PREFIX + crypto.randomUUID(), createdAt: Date.now(), state: "unknown",
        };
        return { result: command, updated: [...updated, command] };
      }, true, driverStage ? JSON.stringify([DRIVER_DECISION_SCOPE, owner.namespace]) : undefined);
    },
    resolve(owner: BookingCommandOwner, command: Row, state: State) {
      return stageTransaction(owner, rows => {
        const current = rows.find(row => row.bookingId === command.bookingId);
        if (current?.key !== command.key) return { result: false };
        if (current.state !== "unknown" || state === "unknown") return { result: current.state === state };
        return { result: true, updated: rows.map(row => row === current ? { ...row, state } : row) };
      });
    },
    purge: (owner: BookingCommandOwner) => stageTransaction(owner, () => ({ result: undefined, updated: null }), false),
  };
}

const driverStages = bookingStageStore<DriverStage>(DRIVER_STAGE_SCOPE);
export const readDriverStageCommands = driverStages.read;
export const reserveDriverStageCommand = driverStages.reserve;
export const resolveDriverStageCommand = driverStages.resolve;
export const passengerTripStatuses = bookingStageStore<TripStatus>(PASSENGER_TRIP_STATUS_SCOPE);

export interface SavedCardConfirmation {
  bookingId: number;
  key: string;
  hash: string;
  wireBody: string;
  createdAt: number;
}

function cardConfirmationTransaction<T>(
  owner: BookingCommandOwner, edit: (rows: SavedCardConfirmation[]) => Edit<T, SavedCardConfirmation>,
  requireCurrent = true,
) {
  return transaction(owner, edit, requireCurrent, JSON.stringify(["booking.card_confirm", owner.namespace]));
}

export function readCardConfirmation(owner: BookingCommandOwner, bookingId: number) {
  return cardConfirmationTransaction(owner, rows => ({ result: rows.find(row => row.bookingId === bookingId) }));
}

export function reserveCardConfirmation(owner: BookingCommandOwner, bookingId: number, hash: string, wireBody: string) {
  return cardConfirmationTransaction<SavedCardConfirmation | undefined>(owner, rows => {
    if (rows.length >= MAX_SLOTS || rows.some(row => row.bookingId === bookingId)) return { result: undefined };
    const command = { bookingId, key: COMMAND_KEY_PREFIX + crypto.randomUUID(), hash, wireBody, createdAt: Date.now() };
    return { result: command, updated: [...rows, command] };
  });
}

export function releaseCardConfirmation(owner: BookingCommandOwner, command: SavedCardConfirmation) {
  return cardConfirmationTransaction(owner, rows => {
    const current = rows.find(row => row.bookingId === command.bookingId);
    if (current?.key !== command.key) return { result: false };
    return { result: true, updated: rows.filter(row => row !== current) };
  });
}

export const DETOUR_OWNER_ANSWER_SCOPE = "booking.detour_owner_response";

export interface SavedDetourOwnerCommand {
  bookingId: number;
  kind: DetourKind;
  outcome: DetourOwnerOutcome;
  version: number;
  key: string;
  hash: string;
  wireBody: string;
  createdAt: number;
}

function detourOwnerTransaction<T>(
  owner: BookingCommandOwner, edit: (rows: SavedDetourOwnerCommand[]) => Edit<T, SavedDetourOwnerCommand>,
  requireCurrent = true,
) {
  return transaction(owner, edit, requireCurrent, JSON.stringify([DETOUR_OWNER_ANSWER_SCOPE, owner.namespace]));
}

export function readDetourOwnerCommand(owner: BookingCommandOwner, bookingId: number, kind: DetourKind) {
  return detourOwnerTransaction(owner, rows => ({ result: rows.find(row => row.bookingId === bookingId && row.kind === kind) }));
}

export function reserveDetourOwnerCommand(owner: BookingCommandOwner, draft: Omit<SavedDetourOwnerCommand, "key" | "createdAt">) {
  return detourOwnerTransaction<SavedDetourOwnerCommand | undefined>(owner, rows => {
    if (rows.length >= MAX_SLOTS || rows.some(row => row.bookingId === draft.bookingId && row.kind === draft.kind)) {
      return { result: undefined };
    }
    const command = { ...draft, key: COMMAND_KEY_PREFIX + crypto.randomUUID(), createdAt: Date.now() };
    return { result: command, updated: [...rows, command] };
  });
}

export function releaseDetourOwnerCommand(owner: BookingCommandOwner, command: SavedDetourOwnerCommand) {
  return detourOwnerTransaction(owner, rows => {
    if (!rows.some(row => row.key === command.key)) return { result: false };
    return { result: true, updated: rows.filter(row => row.key !== command.key) };
  });
}

export const SHORTFALL_COVER_CONSENT_SCOPE = "booking.detour_shortfall_cover";

export interface ShortfallCoverTerms {
  terms_key: string;
  sides: DetourKind[];
  total_rubles: number;
  maximum_rubles: number;
}

export interface SavedShortfallCoverCommand extends CommandSlot {
  bookingId: number;
  version: number;
  terms: ShortfallCoverTerms;
}

function shortfallCoverTransaction<T>(owner: BookingCommandOwner,
    edit: (rows: SavedShortfallCoverCommand[]) => Edit<T, SavedShortfallCoverCommand>, requireCurrent = true) {
  return transaction(owner, edit, requireCurrent, JSON.stringify([SHORTFALL_COVER_CONSENT_SCOPE, owner.namespace]));
}

export function readShortfallCoverCommand(owner: BookingCommandOwner, bookingId: number) {
  return shortfallCoverTransaction(owner, rows => {
    const commands = rows.filter(row => row.bookingId === bookingId);
    return { result: commands.find(row => row.state === "unknown") ?? commands[commands.length - 1] };
  });
}

export function reserveShortfallCoverCommand(owner: BookingCommandOwner,
    draft: Omit<SavedShortfallCoverCommand, "key" | "createdAt" | "state">) {
  return shortfallCoverTransaction<SavedShortfallCoverCommand | undefined>(owner, rows => {
    if (rows.some(row => row.bookingId === draft.bookingId &&
        (row.state === "unknown" || row.terms.terms_key === draft.terms.terms_key))) return { result: undefined };
    const updated = [...rows];
    if (updated.length >= MAX_SLOTS) {
      const resolved = updated.findIndex(row => row.state === "applied");
      if (resolved < 0) return { result: undefined };
      updated.splice(resolved, 1);
    }
    const command = { ...draft, key: COMMAND_KEY_PREFIX + crypto.randomUUID(), createdAt: Date.now(), state: "unknown" } as const;
    return { result: command, updated: [...updated, command] };
  });
}

export function resolveShortfallCoverCommand(owner: BookingCommandOwner, command: SavedShortfallCoverCommand) {
  return shortfallCoverTransaction(owner, rows => {
    const current = rows.find(row => row.key === command.key);
    if (!current) return { result: false };
    if (current.state === "applied") return { result: true };
    return { result: true, updated: rows.map(row => row === current ? { ...row, state: "applied" } : row) };
  });
}

export function releaseShortfallCoverCommand(owner: BookingCommandOwner, command: SavedShortfallCoverCommand) {
  return shortfallCoverTransaction(owner, rows => ({
    result: undefined,
    updated: rows.filter(row => row.key !== command.key || row.state !== "unknown"),
  }));
}

export interface SavedDriverRefusal {
  bookingId: number;
  role: RefusalRole;
  identity: RefusalIdentity;
  attempt?: RefusalCommand;
}

function driverRefusalTransaction<T>(
  owner: BookingCommandOwner, edit: (rows: SavedDriverRefusal[]) => Edit<T, SavedDriverRefusal>, requireCurrent = true,
) {
  return transaction(owner, edit, requireCurrent, JSON.stringify(["booking.detour_driver_refusal", owner.namespace]));
}

export function readDriverRefusal(owner: BookingCommandOwner, bookingId: number, role: RefusalRole) {
  return driverRefusalTransaction(owner, rows => ({ result: rows.find(row => row.bookingId === bookingId && row.role === role) }));
}

export function rememberDriverRefusal(
  owner: BookingCommandOwner, bookingId: number, role: RefusalRole, identity: RefusalIdentity, attempt?: RefusalCommand,
) {
  return driverRefusalTransaction<SavedDriverRefusal | undefined>(owner, rows => {
    const existing = rows.find(row => row.bookingId === bookingId && row.role === role);
    if (existing?.attempt || (existing && existing.identity.revision > identity.revision)) return { result: undefined };
    if (!attempt && existing?.identity.refusal_id === identity.refusal_id &&
        existing.identity.revision === identity.revision && existing.identity.kind === identity.kind) return { result: existing };
    const updated = rows.filter(row => row !== existing);
    if (updated.length >= MAX_SLOTS) {
      const oldest = updated.findIndex(row => !row.attempt);
      if (oldest < 0) return { result: undefined };
      updated.splice(oldest, 1);
    }
    // Store no stop, price or account-wide action. Recovery can only read this booking's exact receipt.
    const saved = { bookingId, role, identity: { refusal_id: identity.refusal_id, revision: identity.revision, kind: identity.kind }, attempt };
    return { result: saved, updated: [...updated, saved] };
  });
}

export function settleDriverRefusal(owner: BookingCommandOwner, saved: SavedDriverRefusal) {
  return driverRefusalTransaction(owner, rows => {
    const current = rows.find(row => row.bookingId === saved.bookingId && row.role === saved.role);
    if (!current?.attempt || !saved.attempt || JSON.stringify(current.attempt) !== JSON.stringify(saved.attempt)) {
      return { result: false };
    }
    return { result: true, updated: rows.map(row => row === current ? { ...row, attempt: undefined } : row) };
  });
}

function legacyPassengerGenerationTransaction<T>(
  owner: BookingCommandOwner, edit: (rows: string[]) => Edit<T, string>, requireCurrent = true,
) {
  return transaction(owner, edit, requireCurrent, JSON.stringify(["legacy-passenger-generations", owner.namespace]));
}

export function readLegacyPassengerGenerations(owner: BookingCommandOwner) {
  return legacyPassengerGenerationTransaction(owner, rows => ({ result: rows }));
}

export function rememberLegacyPassengerGeneration(owner: BookingCommandOwner) {
  return legacyPassengerGenerationTransaction(owner, rows => ({
    result: undefined, updated: rows.includes(owner.generation) ? undefined : [...rows, owner.generation],
  }));
}

export function forgetLegacyPassengerGeneration(owner: BookingCommandOwner, generation: string) {
  return legacyPassengerGenerationTransaction(owner, rows => {
    const remaining = rows.filter(row => row !== generation);
    return { result: undefined, updated: remaining.length > 0 ? remaining : null };
  });
}

async function purgeLegacyPassengerStatuses(owner: BookingCommandOwner) {
  const generations = await legacyPassengerGenerationTransaction(owner, rows => ({ result: rows }), false);
  await purgePassengerTripStatusActions([...generations, owner.generation], owner.namespace);
  await legacyPassengerGenerationTransaction(owner, () => ({ result: undefined, updated: null }), false);
}


/** Repeat after publishing sign-out if a previous attempt ran while sign-out was failing. */
export async function purgeBookingCommands(owner: BookingCommandOwner): Promise<void> {
  await Promise.all([
    transaction(owner, () => ({ result: undefined, updated: null }), false),
    publicationTransaction(owner, () => ({ result: undefined, updated: null }), false),
    driverDecisionTransaction(owner, () => ({ result: undefined, updated: null }), false),
    driverStages.purge(owner),
    passengerTripStatuses.purge(owner),
    purgeLegacyPassengerStatuses(owner),
    cardConfirmationTransaction(owner, () => ({ result: undefined, updated: null }), false),
    transaction(owner, () => ({ result: undefined, updated: null }), false, taxiPaymentKey(owner)),
    detourOwnerTransaction(owner, () => ({ result: undefined, updated: null }), false),
    shortfallCoverTransaction(owner, () => ({ result: undefined, updated: null }), false),
    driverRefusalTransaction(owner, () => ({ result: undefined, updated: null }), false),
  ]);
}

const DELETE_CLEANUP_KEY = JSON.stringify(["deleted-account-cleanup", API_BASE]);
const deletedAccounts = new Map<string, BookingCommandOwner>();
const unpersistedCleanup = new Set<string>();
const runningCleanup = new Map<string, Promise<void>>();
let retryingCleanup: Promise<void> | undefined;

// Keep only the command-store owner. Access credentials and command contents are never copied.
export async function rememberDeletedAccountCleanup(owner: BookingCommandOwner): Promise<void> {
  deletedAccounts.set(owner.generation, owner);
  unpersistedCleanup.add(owner.generation);
  try {
    await commandStoreTransaction(DELETE_CLEANUP_KEY, () => true, (rows: BookingCommandOwner[]) => ({
      result: undefined, updated: [...rows.filter(row => row.generation !== owner.generation), owner],
    }));
    unpersistedCleanup.delete(owner.generation);
  } catch { /* Keep the task in memory while the command store is unavailable. */ }
}

export async function pendingDeletedAccountCleanup(): Promise<BookingCommandOwner[]> {
  try {
    const saved = await commandStoreTransaction(DELETE_CLEANUP_KEY, () => true,
      (rows: BookingCommandOwner[]) => ({ result: rows }));
    for (const owner of saved) {
      if (typeof owner?.generation === "string" && typeof owner.namespace === "string" && Number.isSafeInteger(owner.userId)) {
        deletedAccounts.set(owner.generation, owner);
      }
    }
  } catch { /* A failing read does not discard a task already in memory. */ }
  return [...deletedAccounts.values()];
}

export function finishDeletedAccountCleanup(owner: BookingCommandOwner): Promise<void> {
  const current = runningCleanup.get(owner.generation);
  if (current) return current;
  const cleanup = (async () => {
    if (unpersistedCleanup.has(owner.generation)) await rememberDeletedAccountCleanup(owner);
    await purgeBookingCommands(owner);
    await commandStoreTransaction(DELETE_CLEANUP_KEY, () => true, (rows: BookingCommandOwner[]) => {
      const remaining = rows.filter(row => row.generation !== owner.generation);
      return { result: undefined, updated: remaining.length ? remaining : null };
    });
    deletedAccounts.delete(owner.generation);
    unpersistedCleanup.delete(owner.generation);
  })().finally(() => { runningCleanup.delete(owner.generation); });
  runningCleanup.set(owner.generation, cleanup);
  return cleanup;
}

export function retryDeletedAccountCleanup(): Promise<void> {
  if (retryingCleanup) return retryingCleanup;
  retryingCleanup = pendingDeletedAccountCleanup().then(async owners => {
    for (const owner of owners) {
      if (isCurrentBookingOwner(owner)) continue;
      await finishDeletedAccountCleanup(owner).catch(() => { /* A later retry still owns this task. */ });
    }
  }).finally(() => { retryingCleanup = undefined; });
  return retryingCleanup;
}
