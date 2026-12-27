// Existing screen checks exercise form and navigation, with the command adapter replaced at its boundary.
export function bookingCommandStub(createBooking, options = {}) {
  const {
    owner = "() => null",
    roadway = 'async () => { throw new Error("Unexpected roadway booking"); }',
    readChildRestraint = "async () => ({ enabled: false, driver: false })",
  } = typeof options === "string" ? { readChildRestraint: options } : options;
  return createBooking + `
    export class BookingCommandProblem extends Error {
      constructor(kind, command) { super(kind); this.kind=kind; this.command=command; }
    }
    export const bookingCommandOwner = ${owner};
    export const readBookingCommand = async () => undefined;
    export const restorePublicBookingInput = async () => undefined;
    export const CHILD_RESTRAINT_BOOKING_UNAVAILABLE = "child_restraint_booking_unavailable";
    export const fetchChildRestraintCapability = ${readChildRestraint};
    export const restoreRoadwayBookingInput = async () => undefined;
    export const createRoadwayBooking = ${roadway};
    export const reconcileBookingCommand = async () => { throw new Error("Unexpected command reconciliation"); };
  `;
}

export const passengerDecisionStoreStub = `
  export const bookingCommandOwner = (user, generation) => user ? {userId:user.id,generation,namespace:String(user.id)} : null;
  export const isCurrentBookingOwner = () => true;
  export const readDriverDecisions = async () => [];
  export const isPassengerBookingDecision = action => ["passenger_cancel", "passenger_cancel_shortfall", "passenger_shortfall_junction"].includes(action);
`;

export function passengerDecisionStub(submit) {
  return `
    export class BookingDecisionProblem extends Error { constructor(kind) { super(kind); this.kind=kind; } }
    export const preparePassengerCancellation = async (owner,bookingId,status) =>
      ({owner,bookingId,status,consequence:"early",termsKey:"a".repeat(64)});
    export const checkDriverDecision = async () => { throw new Error("Unexpected cancellation reconciliation"); };
    export const repeatDriverDecision = checkDriverDecision;
    export const decideDriverBooking = async () => { throw new Error("Unexpected driver decision"); };
    export const chooseShortfallJunction=async()=>{throw new Error("Unexpected junction choice");};
    export const previewShortfallJunction=async()=>null;
    const submit = ${submit};
    export const cancelPassengerBooking = async (owner,terms,reason) => {
      try { return {state:"applied",booking:await submit(terms.bookingId,reason,terms.termsKey)}; }
      catch { throw new BookingDecisionProblem("pending"); }
    };
  `;
}
