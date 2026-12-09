export const BOOKING_TRAVELER_COUNT_UNAVAILABLE = "booking_traveler_count_unavailable";

export function validBaggageSeats(value: unknown, seats: number, largeBaggage: boolean): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value < seats &&
    (value === 0 || largeBaggage);
}

export function validBookingComposition(seats: number, travelerCount: unknown, baggageSeats: unknown): boolean {
  return Number.isSafeInteger(seats) && typeof travelerCount === "number" &&
    Number.isSafeInteger(travelerCount) && travelerCount > 0 &&
    validBaggageSeats(baggageSeats, seats, true) && travelerCount + baggageSeats === seats;
}
