import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const t = checker();
const h = globalThis.__pendingBooking = { id: 42, ownerId: 7, generation: "fixture", refusals: new Set(), calls: [], refreshed: 0, timers: new Map(), listeners: new Set(), nextTimer: 0, expiry: new Map() };
globalThis.document = {
  visibilityState: "visible",
  addEventListener: (event, fn) => { if (event === "visibilitychange") h.listeners.add(fn); },
  removeEventListener: (event, fn) => { if (event === "visibilitychange") h.listeners.delete(fn); },
};
globalThis.window = {
  setInterval: fn => { const id = ++h.nextTimer; h.timers.set(id, fn); return id; },
  clearInterval: id => h.timers.delete(id),
  setTimeout: fn => { const id = ++h.nextTimer; h.expiry.set(id, fn); return id; },
  clearTimeout: id => h.expiry.delete(id),
};
const Screen = await bundleComponent("src/screens/BookingScreen.tsx", {
  real: ["/utils/useVisibleInterval", "/utils/completedBookingPrivacy"],
  mocks: {
    "react-router-dom": `export const Navigate="Navigate",useParams=()=>({id:String(globalThis.__pendingBooking.id)}),useNavigate=()=>()=>{};`,
    "/i18n/lang": langMock(),
    "/api/bookings": `export const fetchBookingDetails=(id,signal)=>{const h=globalThis.__pendingBooking;h.calls.push({id,signal});return h.load(id,signal);};export const cancelBooking=()=>globalThis.__pendingBooking.cancel();export const fetchTripState=async()=>({role:"passenger",status:"cancelled"});`,
    "/components/AgreedDetourReport": `export default "AgreedDetourReport";`,
    "/api/client": `const h=globalThis.__pendingBooking;
      export class ApiError extends Error { constructor(status) { super(String(status)); this.status=status; } }
      h.forbidden=()=>new ApiError(403);
      export const getSessionGeneration=()=>h.generation,
        getAccountSession=()=>({userId:h.ownerId,generation:h.generation});`,
    "/utils/tripPassStore": `export function subscribeTripPassChanges(listener) {
      const listeners=globalThis.__pendingBooking.refusals; listeners.add(listener);
      return ()=>{listeners.delete(listener);};
    }`,
    "/analytics": `export const track=()=>{};`,
    "/booking/OwnBookingsProvider": `const refresh=()=>globalThis.__pendingBooking.refreshed++;export const useRefreshOwnBookings=()=>refresh;`,
    "/utils/bookingLink": `export const bookingLinkPath=()=>null;`,
  },
});
const details = status => ({ booking_id: h.id, ride_id: 7, role: "passenger", status, contact_unlocked: status === "confirmed", from_city: "Уфа", to_city: "Баймак", depart_at: "2030-01-01T10:00:00", seats: 1, price: 0, driver_name: "Ринат", driver_car: "Lada", driver_phone: status === "confirmed" ? "synthetic-phone" : "", pickup: status === "confirmed" ? "Акъяр" : "" });
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
function visibility(value) { document.visibilityState = value; [...h.listeners].forEach(fn => fn()); }
async function open(status = "pending") {
  h.id = 42; h.ownerId = 7; h.generation = "fixture"; h.refusals.clear(); h.calls = []; h.refreshed = 0; h.timers.clear(); h.expiry.clear(); h.listeners.clear(); document.visibilityState = "visible";
  h.load = async () => details(status);
  const s = mount(Screen); await s.settle(); return s;
}
const tick = () => [...h.timers.values()].forEach(fn => fn());

await t.test("pending quietly becomes confirmed and exposes contacts without page reload", async () => {
  const s = await open();
  assert.equal(h.timers.size, 1);
  const response = deferred(); h.load = () => response.promise;
  tick();
  assert.equal(h.calls.length, 2);
  assert.equal(ofType(s.tree, "LoadingList").length, 0, "Тихое обновление не скрывает готовые детали");
  response.resolve(details("confirmed")); await s.settle();
  assert.ok(all(s.tree).some(n => n.type === "a" && n.props.href === "tel:synthetic-phone"));
  assert.equal(h.timers.size, 1, "После ответа продолжаем сверять состояние активной поездки");
  assert.equal(h.refreshed, 1);
  s.unmount();
});
await t.test("hidden tab aborts a pending request and return refreshes once", async () => {
  const s = await open(); const late = deferred(); h.load = () => late.promise;
  tick(); const request = h.calls.at(-1);
  visibility("hidden"); assert.equal(request.signal.aborted, true); assert.equal(h.timers.size, 0);
  late.resolve(details("confirmed")); await s.settle();
  assert.ok(!all(s.tree).some(n => n.type === "a" && n.props.href === "tel:synthetic-phone"));
  h.load = async () => details("confirmed"); visibility("visible"); await s.settle();
  assert.equal(h.calls.length, 3); assert.equal(h.timers.size, 1);
  s.unmount();
});
await t.test("departure from the screen cancels its request and ignores a late answer", async () => {
  const s = await open(); const late = deferred(); h.load = () => late.promise; tick();
  const request = h.calls.at(-1); s.unmount();
  assert.equal(request.signal.aborted, true); assert.equal(h.timers.size, 0); assert.equal(h.listeners.size, 0);
  late.resolve(details("confirmed")); await s.settle(); assert.equal(h.refreshed, 0);
});
await t.test("a failure keeps pending details and the next visible tick can retry", async () => {
  const s = await open(); h.load = async () => { throw Error("offline"); }; tick(); await s.settle();
  assert.equal(ofType(s.tree, "ErrorState").length, 0); assert.equal(h.timers.size, 1);
  h.load = async () => details("cancelled"); tick(); await s.settle();
  assert.equal(h.timers.size, 0); s.unmount();
});
const sensitive = () => ({ ...details("confirmed"), driver_plate: "QA-PRIVATE-PLATE", accessRevision: "old" });
const assertPrivate = (view, visible) => {
  assert.equal(all(view.tree).some(n => n.props.href === "tel:synthetic-phone"), visible);
  assert.equal(text(view.tree).includes("QA-PRIVATE-PLATE"), visible);
};
const refusal = (override = {}) => {
  for (const notify of [...h.refusals]) notify({
    bookingId: h.id, userId: h.ownerId, generation: h.generation, accessRevision: "revoked", ...override,
  });
};
async function openPrivate() {
  const view = await open("confirmed");
  h.load = async () => sensitive();
  tick(); await view.settle();
  assertPrivate(view, true);
  return view;
}

await t.test("quiet 403 clears both private fields and shows retry", async () => {
  const s = await openPrivate();
  try {
    h.load = async () => { throw Error("offline"); };
    tick(); await s.settle();
    assertPrivate(s, true);
    assert.equal(ofType(s.tree, "ErrorState").length, 0);
    h.load = async () => { throw h.forbidden(); };
    tick(); await s.settle();
    assertPrivate(s, false);
    const [error] = ofType(s.tree, "ErrorState");
    assert.equal(typeof error?.props.onRetry, "function");
    assert.equal(h.timers.size, 0);
    h.load = async () => ({ ...details("pending"), driver_car: "" });
    error.props.onRetry(); await s.settle();
    assert.equal(ofType(s.tree, "ErrorState").length, 0);
    assertPrivate(s, false);
  } finally { s.unmount(); }
});

await t.test("only the current booking and owner can revoke access; an earlier 200 cannot restore it", async () => {
  const s = await openPrivate();
  try {
    const response = deferred();
    h.load = () => response.promise;
    tick();
    const request = h.calls.at(-1);
    refusal({ bookingId: 99 });
    refusal({ userId: 8 });
    refusal({ generation: "old-session" });
    await s.settle();
    assertPrivate(s, true);
    assert.equal(request.signal.aborted, false);

    refusal();
    await s.settle();
    assertPrivate(s, false);
    assert.equal(request.signal.aborted, true);
    assert.equal(ofType(s.tree, "ErrorState").length, 1);
    response.resolve(sensitive()); await s.settle();
    assertPrivate(s, false);
    assert.equal(ofType(s.tree, "ErrorState").length, 1);
  } finally { s.unmount(); }
});

await t.test("a 403 from the previous booking and owner cannot clear current details", async () => {
  const s = await openPrivate();
  try {
    const previous = deferred();
    h.load = () => previous.promise;
    tick();
    const oldRequest = h.calls.at(-1);
    h.id = 43; h.ownerId = 8; h.generation = "next-session";
    h.load = async () => sensitive();
    s.render(); await s.settle();
    assert.equal(oldRequest.signal.aborted, true);
    assert.equal(h.calls.at(-1).id, 43);
    assertPrivate(s, true);
    previous.reject(h.forbidden()); await s.settle();
    assertPrivate(s, true);
    assert.equal(ofType(s.tree, "ErrorState").length, 0);
  } finally { s.unmount(); }
});
await t.test("confirmed booking without a traveler name refreshes to done and hides the phone and plate at expiry", async () => {
  const s = await open("confirmed");
  try {
    assert.equal(h.timers.size, 1);
    const deadline = { monotonic: performance.now() + 60_000, wall: Date.now() + 60_000 };
    h.load = async () => ({ ...details("done"), contact_unlocked: true, driver_phone: "synthetic-phone",
      driver_plate: "QA-PLATE", driver_car_color: "QA-COLOR", completedContactDeadline: deadline });
    tick(); await s.settle();
    assert.equal(h.refreshed, 1);
    assert.equal(h.timers.size, 0);
    assert.ok(all(s.tree).some(n => n.props.href === "tel:synthetic-phone"));
    assert.match(text(s.tree), /QA-PLATE/);
    const now = Date.now;
    try {
      Date.now = () => deadline.wall;
      for (const expire of [...h.expiry.values()]) expire();
      await s.settle();
    } finally { Date.now = now; }
    assert.ok(!all(s.tree).some(n => n.props.href === "tel:synthetic-phone"));
    assert.doesNotMatch(text(s.tree), /QA-PLATE|QA-COLOR/);
    assert.match(text(s.tree), /Lada/);
  } finally { s.unmount(); }
});
for (const side of ["pickup", "dropoff"]) {
  await t.test(`details show the paused ${side} without another instruction`, async () => {
    const s = await open("confirmed");
    try {
      h.load = async () => ({ ...details("confirmed"), pickup_stop: "Акъяр", dropoff_stop: "Баймак", paused_points: [side] });
      tick(); await s.settle();
      const [segment] = ofType(s.tree, "BookingSegmentNote");
      assert.equal(segment.props.pickupStop, "Акъяр");
      assert.equal(segment.props.dropoffStop, "Баймак");
      assert.deepEqual(segment.props.pausedMeetingPoints, [side]);
      assert.equal(ofType(s.tree, "SeasonalDetourNotice")[0]?.props.kind, side);
      assert.equal(text(s.tree).includes("Место встречи:"), side === "dropoff");
    } finally { s.unmount(); }
  });
}
for (const status of ["done", "cancelled"]) {
  await t.test(status + " never starts pending refresh", async () => {
    const s = await open(status); assert.equal(h.timers.size, 0); assert.equal(h.calls.length, 1); s.unmount();
  });
}
await t.test("a malformed booking link shows retry instead of leaving a loading skeleton", async () => {
  const s = await open("confirmed");
  try {
    const calls = h.calls.length;
    h.id = "bad-id";
    s.render();
    await s.settle();
    assert.equal(h.calls.length, calls, "An invalid booking ID must not reach the API");
    assert.equal(ofType(s.tree, "ErrorState").length, 1);
    assert.equal(ofType(s.tree, "LoadingList").length, 0);
    assert(!all(s.tree).some(n => n.props.href === "tel:synthetic-phone"));
  } finally { s.unmount(); }
});
t.done();
