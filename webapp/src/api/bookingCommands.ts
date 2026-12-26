import { ApiError, apiGet, apiCommand } from "./client";
import type { BookingRow, CreateBookingInput } from "./bookings";
import type { RoadwayBookingInput } from "./roadwayPin";
import { MAX_BAGGAGE_SURCHARGE_RUBLES, readBaggageSurchargeCapability } from "./baggageFareAgreement";
import { commandFingerprint } from "../utils/commandFingerprint";
import { BOOKING_TRAVELER_COUNT_UNAVAILABLE, validBaggageSeats, validBookingComposition } from "../utils/bookingComposition";
import { validChildRestraintSelection } from "../utils/childRestraint";
import { readBookingCommand, reserveBookingCommand, resolveBookingCommand, type BookingCommand, type BookingCommandOwner, type PublicBookingSelection } from "../utils/bookingCommandStore";

export { bookingCommandOwner, readBookingCommand } from "../utils/bookingCommandStore";
export type { BookingCommand } from "../utils/bookingCommandStore";
export const BOOKING_COMMAND_SCOPE = "booking.create";
export const BOOKING_RETRY_WINDOW = 24 * 60 * 60 * 1000;

export const CHILD_RESTRAINT_BOOKING_UNAVAILABLE = "child_restraint_booking_unavailable";

const publicBookingFields = new Set([
  "ride_id", "pickup_stop", "dropoff_stop", "seats", "expected_price", "expected_terms_version", "expected_booking_mode",
  "pay_method", "pay_amount", "front_seat", "large_baggage", "route_detour", "boarding_assistance",
  "traveler_count", "baggage_seats", "expected_codriver_version",
  "baggage_surcharge_rubles", "baggage_fare_accepted", "child_restraint_mode", "child_restraint_request",
]);

function optionalUnsignedInteger(value: number | undefined): boolean {
  return value === undefined || (Number.isSafeInteger(value) && value >= 0);
}

function hasBaggageSurcharge(body: CreateBookingInput): boolean {
  return body.baggage_surcharge_rubles !== undefined || body.baggage_fare_accepted !== undefined;
}

function validBaggageSurcharge(body: CreateBookingInput): boolean {
  const amount = body.baggage_surcharge_rubles;
  return amount !== undefined && Number.isSafeInteger(amount) && amount > 0 && amount <= MAX_BAGGAGE_SURCHARGE_RUBLES &&
    body.baggage_fare_accepted === true && body.large_baggage === true && body.baggage_seats === 0 &&
    body.traveler_count === body.seats && body.expected_booking_mode === "manual" &&
    body.expected_price !== undefined && Number.isSafeInteger(body.expected_price) && body.expected_price > 0 &&
    body.expected_terms_version !== undefined && optionalUnsignedInteger(body.expected_terms_version) &&
    body.pay_amount === undefined && body.traveler_name === undefined && body.boarding_assistance === undefined;
}

function validChildRestraintInput(body: CreateBookingInput): boolean {
  return (body.child_restraint_mode === undefined ||
    (body.expected_terms_version !== undefined && optionalUnsignedInteger(body.expected_terms_version) &&
      !hasBaggageSurcharge(body))) &&
    validChildRestraintSelection(body.child_restraint_mode, body.child_restraint_request, body.traveler_count ?? 1);
}

type BookingCapabilities = {
  traveler_name?: boolean;
  boarding_assistance?: boolean;
  traveler_count?: boolean;
  child_restraint?: boolean;
  driver_child_restraint?: boolean;
};

async function bookingCapabilities(signal: AbortSignal, owner?: BookingCommandOwner): Promise<BookingCapabilities | undefined> {
  try {
    return owner
      ? await apiCommand("/bookings/capabilities", owner, { method: "GET", signal })
      : await apiGet<BookingCapabilities>("/bookings/capabilities", { auth: false, cache: "no-store", signal });
  } catch (error) {
    if (!(error instanceof ApiError) || ![404, 405].includes(error.status)) throw error;
  }
}

export async function fetchChildRestraintCapability(signal: AbortSignal) {
  const capabilities = await bookingCapabilities(signal);
  const enabled = capabilities?.child_restraint === true;
  return { enabled, driver: enabled && capabilities?.driver_child_restraint === true };
}

function publicBookingSelection(body: CreateBookingInput): PublicBookingSelection | undefined {
  if (Object.entries(body).some(([field, value]) => value !== undefined && !publicBookingFields.has(field))) return;
  if ((hasBaggageSurcharge(body) && !validBaggageSurcharge(body)) || !validChildRestraintInput(body)) return;
  const { pickup_stop: pickup, dropoff_stop: dropoff, seats, expected_price: price,
    pay_method: payMethod, pay_amount: payAmount, front_seat: frontSeat,
    large_baggage: largeBaggage, route_detour: routeDetour, boarding_assistance: boardingAssistance,
    traveler_count: travelerCount, baggage_seats: baggageSeats, expected_booking_mode: expectedMode } = body;
  const place = (value: unknown) => {
    if (typeof value !== "string" || value.length > 120 || !/\p{L}/u.test(value)) return false;
    // Numbered settlement names are already checked against the public route before storage.
    const name = boardingAssistance || travelerCount !== undefined ? value.replace(/(^| )\d{1,2}-(?:е|й|я|се|сы)(?= |$)/giu, "$1") : value;
    return /^[\p{L} .()\-]+$/u.test(name);
  };
  if (!pickup || !dropoff || pickup === dropoff || !place(pickup) || !place(dropoff) ||
      seats === undefined || !Number.isSafeInteger(seats) || seats < 1 || seats > 8 ||
      !optionalUnsignedInteger(price) || !optionalUnsignedInteger(payAmount) ||
      !optionalUnsignedInteger(body.expected_terms_version) || !optionalUnsignedInteger(body.expected_codriver_version) ||
      (expectedMode !== undefined && expectedMode !== "instant" && expectedMode !== "manual") ||
      (payMethod !== undefined && !["cash", "sbp", "negotiate"].includes(payMethod)) ||
      (boardingAssistance !== undefined && boardingAssistance !== true) ||
      ((travelerCount !== undefined || baggageSeats !== undefined) &&
        (!validBookingComposition(seats, travelerCount, baggageSeats) || !validBaggageSeats(baggageSeats, seats, largeBaggage === true))) ||
      [frontSeat, largeBaggage, routeDetour].some(value => value !== undefined && typeof value !== "boolean")) return;
  return { version: 1, pickup, dropoff, seats, price, payMethod, payAmount, frontSeat,
    ...(largeBaggage !== undefined && { largeBaggage }), ...(routeDetour !== undefined && { routeDetour }),
    ...(boardingAssistance === true && { boardingAssistance }),
    ...(travelerCount !== undefined && { travelerCount, baggageSeats }),
    ...(body.baggage_surcharge_rubles !== undefined && { baggageSurchargeRubles: body.baggage_surcharge_rubles }) };
}

const publicSelectionFields = new Set([
  "version", "pickup", "dropoff", "seats", "price", "payMethod", "payAmount", "frontSeat", "largeBaggage", "routeDetour", "boardingAssistance",
  "travelerCount", "baggageSeats",
  "baggageSurchargeRubles",
]);

export async function restorePublicBookingInput(command: BookingCommand): Promise<CreateBookingInput | undefined> {
  const selection = command.publicSelection;
  const age = Date.now() - command.createdAt;
  if (selection?.version !== 1 || command.forAnother || command.withRoadwayPin || command.state !== "unknown" ||
      selection.boardingAssistance !== command.boardingAssistance ||
      (selection.travelerCount !== undefined) !== (command.withTravelerCount === true) ||
      (selection.baggageSurchargeRubles !== undefined) !== (command.withBaggageSurcharge === true) ||
      !Number.isSafeInteger(command.rideId) || command.rideId < 1 ||
      Object.keys(selection).some(field => !publicSelectionFields.has(field)) ||
      !Number.isSafeInteger(command.createdAt) || age < 0 || age >= BOOKING_RETRY_WINDOW) return;
  const body: CreateBookingInput = {
    ride_id: command.rideId, seats: selection.seats, pay_method: selection.payMethod, pay_amount: selection.payAmount,
    front_seat: selection.frontSeat, pickup_stop: selection.pickup, dropoff_stop: selection.dropoff,
    expected_price: selection.price, expected_terms_version: command.expectedTermsVersion ?? undefined,
    ...(command.expectedMode !== undefined && { expected_booking_mode: command.expectedMode }),
    ...(command.expectedCodriverVersion !== undefined && { expected_codriver_version: command.expectedCodriverVersion }),
    ...(selection.largeBaggage !== undefined && { large_baggage: selection.largeBaggage }),
    ...(selection.routeDetour !== undefined && { route_detour: selection.routeDetour }),
    ...(selection.boardingAssistance === true && { boarding_assistance: true }),
    ...(command.childRestraintMode !== undefined && { child_restraint_mode: command.childRestraintMode }),
    ...(command.childRestraintRequest !== undefined && { child_restraint_request: command.childRestraintRequest }),
    ...(selection.travelerCount !== undefined && { traveler_count: selection.travelerCount }),
    ...(selection.baggageSeats !== undefined && { baggage_seats: selection.baggageSeats }),
    ...(selection.baggageSurchargeRubles !== undefined && {
      baggage_surcharge_rubles: selection.baggageSurchargeRubles, baggage_fare_accepted: true,
    }),
  };
  if (!publicBookingSelection(body)) return;
  const { payloadHash } = await commandFingerprint(BOOKING_COMMAND_SCOPE, command.rideId, body);
  return payloadHash === command.hash ? body : undefined;
}

type Outcome =
  | { state: "unseen" | "closed_no_effect"; booking: null }
  | { state: "rejected"; booking: null; code: string | null; conflictBookingId?: number }
  | { state: "applied"; booking: BookingRow | null };

export class BookingCommandProblem extends Error {
  constructor(
    readonly kind: "storage" | "full" | "unknown" | "changed" | "expired" | "gone" | "closed" | "rejected" | "unsupported",
    readonly command?: BookingCommand,
    readonly original?: unknown,
    readonly code?: string | null,
    readonly conflictBookingId?: number,
  ) { super(kind); }
}

const roadwayFields = new Set([
  "ride_id", "seats", "catalog_version", "ride_terms_version", "pickup_id", "dropoff_id",
  "expected_price_rub", "expected_booking_mode", "expected_codriver_version", "pay_method", "front_seat",
]);

function validRoadwayInput(body: RoadwayBookingInput): boolean {
  const serverId = (value: unknown) => typeof value === "string" && value.length > 0 &&
    value.length <= 120 && value === value.trim();
  return Object.keys(body).every(field => roadwayFields.has(field)) &&
    Number.isSafeInteger(body.ride_id) && body.ride_id > 0 &&
    Number.isSafeInteger(body.seats) && body.seats >= 1 && body.seats <= 8 &&
    serverId(body.catalog_version) && serverId(body.pickup_id) && serverId(body.dropoff_id) &&
    body.pickup_id !== body.dropoff_id &&
    Number.isSafeInteger(body.ride_terms_version) && body.ride_terms_version >= 0 &&
    Number.isSafeInteger(body.expected_price_rub) && body.expected_price_rub >= 0 &&
    optionalUnsignedInteger(body.expected_codriver_version) &&
    (body.expected_booking_mode === undefined || ["instant", "manual"].includes(body.expected_booking_mode)) &&
    (body.pay_method === undefined || ["cash", "sbp", "negotiate"].includes(body.pay_method)) &&
    (body.front_seat === undefined || body.front_seat === true);
}

export async function restoreRoadwayBookingInput(command: BookingCommand): Promise<RoadwayBookingInput | undefined> {
  const body = command.roadwaySelection;
  const age = Date.now() - command.createdAt;
  if (command.withRoadwayPin !== true || command.state !== "unknown" || !body ||
      command.rideId !== body.ride_id || !validRoadwayInput(body) || !Number.isSafeInteger(command.createdAt) ||
      age < 0 || age >= BOOKING_RETRY_WINDOW) return;
  const { payloadHash } = await commandFingerprint(BOOKING_COMMAND_SCOPE, command.rideId, body, true);
  return payloadHash === command.hash ? body : undefined;
}

export async function createRoadwayBooking(
  body: RoadwayBookingInput, signal: AbortSignal,
  owner: BookingCommandOwner | null, prior?: BookingCommand, retry = false,
): Promise<BookingRow> {
  if (!owner) throw new BookingCommandProblem("storage");
  if (!validRoadwayInput(body)) throw new BookingCommandProblem("changed", prior);
  let command: BookingCommand;
  let wireBody: string;
  try {
    const snapshot = await commandFingerprint(BOOKING_COMMAND_SCOPE, body.ride_id, body, true);
    if (snapshot.wireBody === undefined) throw new Error("Missing roadway booking body");
    wireBody = snapshot.wireBody;
    if (retry) {
      const current = await readBookingCommand(owner, body.ride_id);
      if (!current || current.key !== prior?.key || current.state !== "unknown") {
        throw new BookingCommandProblem("unknown", current);
      }
      if (!current.withRoadwayPin || current.hash !== snapshot.payloadHash) {
        throw new BookingCommandProblem("changed", current);
      }
      const age = Date.now() - current.createdAt;
      if (age < 0 || age >= BOOKING_RETRY_WINDOW) throw new BookingCommandProblem("expired", current);
      command = current;
    } else {
      const reservation = await reserveBookingCommand(owner, body.ride_id, snapshot.payloadHash, prior?.key,
        undefined, false, undefined, false, false, undefined, undefined, false, undefined, undefined, body);
      if (reservation.status === "full") throw new BookingCommandProblem("full");
      if (reservation.status === "existing") throw new BookingCommandProblem("unknown", reservation.command);
      command = reservation.command;
    }
  } catch (error) {
    if (error instanceof BookingCommandProblem) throw error;
    throw new BookingCommandProblem("storage");
  }
  return sendReservedBooking(owner, command, wireBody, signal);
}

function checkedBooking(value: BookingRow | null, rideId: number, userId: number): BookingRow | null {
  if (value === null) return null;
  if (value.ride_id !== rideId || value.passenger_id !== userId || !Number.isSafeInteger(value.id) || value.id <= 0 ||
      !["pending", "confirmed", "onboard", "done", "cancelled"].includes(value.status)) {
    throw new Error("Unexpected booking result");
  }
  return value;
}

async function sendBookingCommand(
  owner: BookingCommandOwner, command: BookingCommand, body: string, signal: AbortSignal,
): Promise<BookingRow> {
  const path = command.withRoadwayPin ? "/bookings/with-roadway-pin/commands/v1"
    : command.childRestraintMode !== undefined ? "/bookings/with-child-restraint/commands/v1"
    : command.withBaggageSurcharge ? "/bookings/with-baggage-surcharge/commands/v1" : command.withTravelerCount
    ? command.boardingAssistance ? "/bookings/with-boarding-assistance-and-traveler-count/commands/v1"
      : "/bookings/with-traveler-count/commands/v1"
    : command.boardingAssistance ? "/bookings/with-boarding-assistance/commands/v1"
      : command.forAnother ? "/bookings/for-another/commands/v1" : "/bookings/commands/v1";
  const response = await apiCommand<BookingRow>(path, owner, {
    method: "POST", key: command.key, body, signal, oneShot: command.withBaggageSurcharge || command.withRoadwayPin,
  });
  const booking = checkedBooking(response, command.rideId, owner.userId);
  if (!booking || (command.withBaggageSurcharge && booking.baggage_surcharge_requested !== true)) {
    throw new Error("Missing booking result");
  }
  const accepted = command.roadwaySelection;
  const roadway = booking.roadway_pin;
  if (accepted && ["pending", "confirmed", "onboard"].includes(booking.status) &&
      (!roadway || roadway.catalog_version !== accepted.catalog_version ||
        roadway.ride_terms_version !== accepted.ride_terms_version ||
        roadway.pickup.id !== accepted.pickup_id || roadway.dropoff.id !== accepted.dropoff_id ||
        roadway.price_rub !== accepted.expected_price_rub || roadway.surcharge_rub !== 0)) {
    throw new Error("Unexpected roadway booking result");
  }
  if (!await resolveBookingCommand(owner, command, "applied")) throw new Error("Booking command superseded");
  return booking;
}

export async function createBooking(
  body: CreateBookingInput, signal: AbortSignal,
  owner: BookingCommandOwner | null, prior?: BookingCommand, retry = false,
  onPrepared?: (key: string, input: CreateBookingInput) => void,
  publishedRoute?: readonly string[],
): Promise<BookingRow> {
  if (!owner) throw new BookingCommandProblem("storage");
  const forAnother = body.traveler_name !== undefined;
  const boardingAssistance = body.boarding_assistance === true;
  const withTravelerCount = body.traveler_count !== undefined || body.baggage_seats !== undefined;
  const withBaggageSurcharge = hasBaggageSurcharge(body);
  const childRestraintMode = body.child_restraint_mode;
  if ((withBaggageSurcharge && !validBaggageSurcharge(body)) || !validChildRestraintInput(body)) {
    throw new BookingCommandProblem("changed");
  }
  if (withTravelerCount && (forAnother || body.seats === undefined ||
      !validBookingComposition(body.seats, body.traveler_count, body.baggage_seats) ||
      !validBaggageSeats(body.baggage_seats, body.seats, body.large_baggage === true))) {
    throw new BookingCommandProblem("changed");
  }
  if (withBaggageSurcharge && !retry) {
    if (!await readBaggageSurchargeCapability(owner, signal)) throw new BookingCommandProblem("unsupported");
  } else if ((forAnother || boardingAssistance || withTravelerCount || childRestraintMode !== undefined) && !retry) {
    const capability = await bookingCapabilities(signal, owner);
    if (childRestraintMode !== undefined && (capability?.child_restraint !== true ||
        (childRestraintMode === "driver" && capability?.driver_child_restraint !== true))) {
      throw new BookingCommandProblem("unsupported", undefined, undefined, CHILD_RESTRAINT_BOOKING_UNAVAILABLE);
    }
    if (withTravelerCount && capability?.traveler_count !== true) {
      throw new BookingCommandProblem("unsupported", undefined, undefined, BOOKING_TRAVELER_COUNT_UNAVAILABLE);
    }
    if ((forAnother && capability?.traveler_name !== true) ||
        (boardingAssistance && capability?.boarding_assistance !== true)) throw new BookingCommandProblem("unsupported");
  }
  let command: BookingCommand;
  let wireBody: string;
  let preparedInput: CreateBookingInput;
  try {
    const current = retry ? await readBookingCommand(owner, body.ride_id) : undefined;
    if (retry && (!current || current.key !== prior?.key || current.state !== "unknown")) {
      throw new BookingCommandProblem("unknown", current);
    }
    // Keep the version and mode that belonged to the original user action.
    preparedInput = current ? {
      ...body,
      expected_terms_version: current.expectedTermsVersion === undefined
        ? body.expected_terms_version : current.expectedTermsVersion ?? undefined,
    } : body;
    if (current) {
      if (current.expectedMode === undefined) delete preparedInput.expected_booking_mode;
      else preparedInput.expected_booking_mode = current.expectedMode;
      if (current.expectedCodriverVersion === undefined) delete preparedInput.expected_codriver_version;
      else preparedInput.expected_codriver_version = current.expectedCodriverVersion;
    }
    // Cold recovery rebuilds public fields independently. Use stable bytes for this new protocol.
    const snapshot = await commandFingerprint(BOOKING_COMMAND_SCOPE, body.ride_id, preparedInput,
      withTravelerCount || preparedInput.expected_codriver_version !== undefined || childRestraintMode !== undefined);
    if (snapshot.wireBody === undefined) throw new Error("Missing booking body");
    wireBody = snapshot.wireBody;
    if (current) {
      if (current.withRoadwayPin || Boolean(current.forAnother) !== forAnother || Boolean(current.boardingAssistance) !== boardingAssistance ||
          Boolean(current.withTravelerCount) !== withTravelerCount || Boolean(current.withBaggageSurcharge) !== withBaggageSurcharge ||
          current.childRestraintMode !== childRestraintMode || current.hash !== snapshot.payloadHash) {
        throw new BookingCommandProblem("changed", current);
      }
      const age = Date.now() - current.createdAt;
      if (age < 0 || age >= BOOKING_RETRY_WINDOW) throw new BookingCommandProblem("expired", current);
      command = current;
    } else {
      const selection = publishedRoute && publicBookingSelection(preparedInput);
      const start = selection ? publishedRoute?.indexOf(selection.pickup) ?? -1 : -1;
      const publicSelection = selection && start >= 0 && (publishedRoute?.indexOf(selection.dropoff) ?? -1) > start
        ? selection : undefined;
      const reservation = await reserveBookingCommand(owner, body.ride_id, snapshot.payloadHash,
        prior && prior.state !== "unknown" ? prior.key : undefined, body.expected_terms_version ?? null,
        forAnother, publicSelection, boardingAssistance, withTravelerCount, preparedInput.expected_booking_mode,
        preparedInput.expected_codriver_version, withBaggageSurcharge, childRestraintMode, preparedInput.child_restraint_request);
      if (reservation.status === "full") throw new BookingCommandProblem("full");
      if (reservation.status === "existing") throw new BookingCommandProblem("unknown", reservation.command);
      command = reservation.command;
    }
  } catch (error) {
    if (error instanceof BookingCommandProblem) throw error;
    throw new BookingCommandProblem("storage");
  }
  return sendReservedBooking(owner, command, wireBody, signal, () => onPrepared?.(command.key, preparedInput));
}

async function sendReservedBooking(
  owner: BookingCommandOwner, command: BookingCommand, wireBody: string, signal: AbortSignal,
  onPrepared?: () => void,
): Promise<BookingRow> {
  try {
    if (signal.aborted) throw new Error("Booking request interrupted");
    onPrepared?.();
    return await sendBookingCommand(owner, command, wireBody, signal);
  } catch (error) {
    if (command.childRestraintMode !== undefined && error instanceof ApiError && [404, 405].includes(error.status)) {
      throw new BookingCommandProblem("unsupported", command, undefined, CHILD_RESTRAINT_BOOKING_UNAVAILABLE);
    }
    if (!command.withTravelerCount && (command.forAnother || command.boardingAssistance) &&
        error instanceof ApiError && [404, 405].includes(error.status)) {
      throw new BookingCommandProblem("unsupported", command);
    }
    let result: Outcome | undefined;
    if (!signal.aborted && error instanceof ApiError && error.status >= 400 && error.status < 500 &&
        ![401, 404, 405, 408, 429].includes(error.status)) {
      try { result = await reconcileBookingCommand(owner, command, false, signal); } catch { /* Keep the key. */ }
    }
    if (result?.state === "applied") {
      if (result.booking) return result.booking;
      throw new BookingCommandProblem("gone", { ...command, state: "applied" });
    }
    if (result?.state === "rejected") {
      const original = error instanceof ApiError && error.code === result.code ? error : undefined;
      throw new BookingCommandProblem("rejected", { ...command, state: "rejected" }, original, result.code, result.conflictBookingId);
    }
    if (result?.state === "closed_no_effect") throw new BookingCommandProblem("closed", { ...command, state: "closed_no_effect" });
    throw new BookingCommandProblem("unknown", command);
  }
}

export async function reconcileBookingCommand(
  owner: BookingCommandOwner, command: BookingCommand, close: boolean, signal: AbortSignal,
): Promise<Outcome> {
  const path = `/command-intents/${encodeURIComponent(command.key)}`;
  const view = await apiCommand<{
    state: string; scope: string | null; ref_id: number | null; current: BookingRow | null; result_code: string | null;
    booking_id?: number;
  }>(path + (close ? "/close" : ""), owner, close ? {
    method: "POST", signal,
    body: JSON.stringify({ scope: BOOKING_COMMAND_SCOPE, target_id: command.rideId, payload_hash: command.hash }),
  } : { method: "GET", signal });
  if (view.state === "unseen" && !close && view.scope === null) {
    const current = await readBookingCommand(owner, command.rideId);
    if (current?.key !== command.key || current.state !== "unknown") throw new Error("Booking command superseded");
    return { state: "unseen", booking: null };
  }
  if (view.scope !== BOOKING_COMMAND_SCOPE) throw new Error("Unexpected booking command scope");
  if (view.state === "applied") {
    const booking = checkedBooking(view.current, command.rideId, owner.userId);
    if (booking && (view.ref_id !== booking.id || (command.withBaggageSurcharge && booking.baggage_surcharge_requested !== true))) {
      throw new Error("Booking receipt does not match result");
    }
    if (!await resolveBookingCommand(owner, command, "applied")) throw new Error("Booking command superseded");
    return { state: "applied", booking };
  }
  if (view.state === "rejected" || view.state === "closed_no_effect") {
    if (!await resolveBookingCommand(owner, command, view.state)) throw new Error("Booking command superseded");
    return view.state === "rejected"
      ? { state: "rejected", booking: null, code: view.result_code,
          conflictBookingId: (view.result_code === "booking_traveler_conflict" || view.result_code === "roadway_pin_booking_conflict") &&
            typeof view.booking_id === "number" && Number.isSafeInteger(view.booking_id) && view.booking_id > 0
            ? view.booking_id : undefined }
      : { state: "closed_no_effect", booking: null };
  }
  throw new Error("Unexpected booking command state");
}
