// Real client and IndexedDB transactions, with a controlled transport at the fetch boundary.
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";

const root = fileURLToPath(new URL("../", import.meta.url));
const compiled = await build({
  stdin: {
    contents: "export {initializeSessionStorage,setSession,reconcileSession,rotateSession,getToken} from './src/api/client';export {activateStorageFence,storageFenced} from './src/utils/storageHealth';export * from './src/api/bookingCommands';export * from './src/api/roadwayPin';export * from './src/utils/bookingCommandStore';export * from './src/utils/commandFingerprint';export {deleteAccount} from './src/api/auth';export {answerCodriver} from './src/api/codriver';",
    resolveDir: root, loader: "ts",
  },
  bundle: true, write: false, format: "esm", platform: "node",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: "https://booking.test" }) },
});
let imports = 0;
const freshModule = () => import("data:text/javascript;base64," +
  Buffer.from(compiled.outputFiles[0].text + "\n// " + imports++).toString("base64"));
let api, restarted;
Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
const user = { id: 7, created_at: "2026-01-01T10:00:00Z" };
const other = { id: 9, created_at: "2026-01-01T10:01:00Z" };
const token = id => "header." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".sig";
const signal = () => new AbortController().signal;
const reply = (body, status = 200) => new Response(JSON.stringify(body), { status });
const body = { ride_id: 12, seats: 2, meeting: { note: "Ишек янында", lat: 54, lng: 56 } };
const booking = { id: 21, ride_id: 12, passenger_id: user.id, status: "pending" };
const receipt = (state, current = null) => ({
  state, scope: state === "unseen" ? null : "booking.create", ref_id: current?.id ?? null, current,
});
const restore = async () => {
  globalThis.indexedDB = new IDBFactory();
  const values = new Map([["yuldash.session", "generation-a"], ["yuldash.token", token(user.id)], ["yuldash.refresh", "fixture-refresh"]]);
  globalThis.localStorage = { getItem: key => values.get(key) ?? null };
  api = await freshModule(); await api.initializeSessionStorage();
  restarted = await freshModule(); await restarted.initializeSessionStorage();
};
const ownerA = () => api.bookingCommandOwner(user, "generation-a");
const problem = kind => error => error instanceof api.BookingCommandProblem && error.kind === kind;

await restore();
const childBody = {
  ride_id: 12, seats: 2, traveler_count: 2, baggage_seats: 0, pickup_stop: "Баймак", dropoff_stop: "Сибай",
  expected_price: 400, expected_terms_version: 5, expected_booking_mode: "manual",
  boarding_assistance: true, child_restraint_mode: "driver", child_restraint_request: { seats: 1, boosters: 1 },
};
const childPosts = [];
let driverChildRestraint = false;
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).origin, "https://booking.test");
  const path = new URL(url).pathname;
  if (options.method === "GET") {
    assert.equal(path, "/bookings/capabilities");
    return reply({ child_restraint: true, driver_child_restraint: driverChildRestraint, traveler_count: true, boarding_assistance: true });
  }
  assert.equal(path, "/bookings/with-child-restraint/commands/v1");
  const command = await api.readBookingCommand(ownerA(), childBody.ride_id);
  assert.equal(command.key, options.headers["Idempotency-Key"]);
  assert.deepEqual(JSON.parse(options.body), childBody);
  childPosts.push([command.key, options.body]);
  if (childPosts.length === 1) throw new TypeError("response lost");
  return reply(booking);
};
await assert.rejects(api.createBooking(childBody, signal(), ownerA()), problem("unsupported"));
assert.equal(await api.readBookingCommand(ownerA(), childBody.ride_id), undefined);
driverChildRestraint = true;
await assert.rejects(api.createBooking({ ...childBody, child_restraint_mode: "mixed" }, signal(), ownerA()), problem("changed"));
await assert.rejects(api.createBooking(childBody, signal(), ownerA(), undefined, false, undefined, ["Баймак", "Сибай"]),
  problem("unknown"));
const childPending = await restarted.readBookingCommand(ownerA(), childBody.ride_id);
const childRestored = await restarted.restorePublicBookingInput(childPending);
assert.deepEqual(JSON.parse(JSON.stringify(childRestored)), childBody);
await assert.rejects(restarted.createBooking({ ...childRestored, child_restraint_request: { seats: 2, boosters: 0 } },
  signal(), ownerA(), childPending, true), { kind: "changed" });
assert.equal(childPosts.length, 1);
assert.equal((await restarted.createBooking(childRestored, signal(), ownerA(), childPending, true)).id, booking.id);
assert.deepEqual(childPosts[0], childPosts[1]);
console.log("PASS child equipment, price, assistance, consent terms and idempotency key survive a cold booking retry");

await restore();
const keys = [];
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).origin, "https://booking.test");
  assert.equal(options.redirect, "error");
  assert.equal(options.headers.Authorization, `Bearer ${token(user.id)}`);
  if (options.method === "POST") {
    assert.equal(new URL(url).pathname, "/bookings/commands/v1");
    assert.deepEqual(JSON.parse(options.body), body);
    const saved = await api.readBookingCommand(ownerA(), body.ride_id);
    assert.equal(saved.key, options.headers["Idempotency-Key"], "record must already be committed");
    keys.push(saved.key);
    throw new TypeError("network closed after server commit");
  }
  assert.equal(new URL(url).pathname, `/command-intents/${keys[0]}`);
  return reply(receipt("applied", { ...booking, status: "cancelled" }));
};
await assert.rejects(api.createBooking(body, signal(), ownerA()), problem("unknown"));
restarted = await freshModule(); await restarted.initializeSessionStorage();
const saved = await restarted.readBookingCommand(ownerA(), body.ride_id);
assert.equal(saved.state, "unknown");
assert.equal(Object.hasOwn(saved, "body"), false);
assert.doesNotMatch(JSON.stringify(saved), /Ишек янында/);
await assert.rejects(restarted.createBooking(body, signal(), ownerA()), error => error.kind === "unknown");
const applied = await restarted.reconcileBookingCommand(ownerA(), saved, false, signal());
assert.equal(applied.booking.status, "cancelled");
assert.deepEqual(keys, [saved.key]);
assert.equal((await api.readBookingCommand(ownerA(), body.ride_id)).state, "applied");
console.log("PASS saved before fetch, lost reply, restart and current server result");

await restore();
let posts = 0;
let firstKey;
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).pathname, "/bookings/commands/v1");
  posts++;
  firstKey ??= options.headers["Idempotency-Key"];
  assert.equal(options.headers["Idempotency-Key"], firstKey);
  if (posts === 1) return reply({ detail: "Old instance" }, 404);
  return reply(booking);
};
const prepared = [];
const onPrepared = (key, input) => prepared.push({ key, input });
const tabs = await Promise.allSettled([
  api.createBooking(body, signal(), ownerA(), undefined, false, onPrepared),
  restarted.createBooking(body, signal(), ownerA(), undefined, false, onPrepared),
]);
assert.ok(tabs.every(result => result.status === "rejected" && result.reason.kind === "unknown"));
assert.equal(posts, 1, "only the reserving tab sends the first POST");
assert.deepEqual(prepared, [{ key: firstKey, input: body }], "the other tab did not prepare a send for its form");
const after404 = await api.readBookingCommand(ownerA(), body.ride_id);
assert.equal(after404.key, firstKey);
await assert.rejects(api.createBooking({ ...body, seats: 3 }, signal(), ownerA(), after404, true), problem("changed"));
assert.equal(posts, 1);
assert.equal((await api.createBooking(body, signal(), ownerA(), after404, true)).id, booking.id);
assert.equal(posts, 2);
console.log("PASS two tabs, old server 404 and manual retry with the same key");

const forAnother = { ...body, traveler_name: "Ҡунаҡ Һынау" };
await restore();
const travelerRequests = [];
globalThis.fetch = async (url, opts) => {
  const path = new URL(url).pathname;
  travelerRequests.push(path);
  assert.equal(opts.cache, "no-store");
  return reply({ detail: "old server" }, 404);
};
await assert.rejects(api.createBooking(forAnother, signal(), ownerA()), problem("unsupported"));
assert.deepEqual(travelerRequests, ["/bookings/capabilities"]);
assert.equal(await api.readBookingCommand(ownerA(), body.ride_id), undefined);
console.log("PASS old server receives no booking or name");

await restore();
const oldOtherTravelerDetour = { ...forAnother, route_detour: true };
let travelerKey;
let originalTravelerBody;
let oldInstance = true;
globalThis.fetch = async (url, opts) => {
  const path = new URL(url).pathname;
  if (path === "/bookings/capabilities") return reply({ traveler_name: true });
  if (path === "/bookings/for-another/commands/v1") {
    travelerKey ??= opts.headers["Idempotency-Key"];
    originalTravelerBody ??= opts.body;
    assert.equal(opts.headers["Idempotency-Key"], travelerKey);
    assert.equal(opts.body, originalTravelerBody);
    assert.deepEqual(JSON.parse(opts.body), oldOtherTravelerDetour);
    return oldInstance ? reply({ detail: "old instance" }, 404) : reply(booking);
  }
  assert.fail("unexpected path for another passenger: " + path);
};
await assert.rejects(api.createBooking(oldOtherTravelerDetour, signal(), ownerA()), problem("unsupported"));
const travelerSaved = await restarted.readBookingCommand(ownerA(), body.ride_id);
assert.equal(travelerSaved.key, travelerKey);
assert.equal(travelerSaved.forAnother, true);
assert.doesNotMatch(JSON.stringify(travelerSaved), /Ҡунаҡ Һынау|traveler_name/);
await assert.rejects(restarted.createBooking(body, signal(), ownerA(), travelerSaved, true), error => error.kind === "changed");
oldInstance = false;
await assert.rejects(restarted.createBooking(forAnother, signal(), ownerA(), travelerSaved, true), error => error.kind === "changed");
assert.equal((await api.createBooking(oldOtherTravelerDetour, signal(), ownerA(), travelerSaved, true)).id, booking.id);
console.log("PASS mixed deployment keeps the same key and exact original detour request on the dedicated address");

await restore();
let conflictKey;
globalThis.fetch = async (url, opts) => {
  const path = new URL(url).pathname;
  if (path === "/bookings/capabilities") return reply({ traveler_name: true });
  if (path === "/bookings/for-another/commands/v1") {
    conflictKey = opts.headers["Idempotency-Key"];
    throw new TypeError("response lost");
  }
  assert.equal(path, `/command-intents/${conflictKey}`);
  assert.equal(opts.method, "GET");
  return reply({ ...receipt("rejected"), result_code: "booking_traveler_conflict", booking_id: booking.id });
};
await assert.rejects(api.createBooking(forAnother, signal(), ownerA()), problem("unknown"));
const lostConflict = await restarted.readBookingCommand(ownerA(), body.ride_id);
assert.equal((await restarted.reconcileBookingCommand(ownerA(), lostConflict, false, signal())).conflictBookingId, booking.id);
console.log("PASS lost conflict response recovers the existing booking without resending the name");

await restore();
const assistanceIntent = {
  ride_id: body.ride_id, seats: 1, expected_price: 520, boarding_assistance: true,
  pickup_stop: "1-е Туркменево (Баймакский р-н)", dropoff_stop: "Мукасово 1-е (Баймакский р-н)",
};
const assistanceRoute = ["Кусеево", assistanceIntent.pickup_stop, assistanceIntent.dropoff_stop, "Сибай"];
const assistanceCalls = [];
let assistanceSupported = false;
globalThis.fetch = async (url, options) => {
  const path = new URL(url).pathname;
  assistanceCalls.push({ path, key: options.headers["Idempotency-Key"], body: options.body });
  if (path === "/bookings/capabilities") return reply({ traveler_name: true, ...(assistanceSupported && { boarding_assistance: true }) });
  assert.equal(path, "/bookings/with-boarding-assistance/commands/v1");
  assert.deepEqual(JSON.parse(options.body), assistanceIntent);
  if (assistanceCalls.length === 3) return reply({ detail: "old server after routing" }, 404);
  return reply({ ...booking, boarding_assistance: true });
};
await assert.rejects(api.createBooking(assistanceIntent, signal(), ownerA()), problem("unsupported"));
assert.equal(assistanceCalls.length, 1);
assert.equal(await api.readBookingCommand(ownerA(), body.ride_id), undefined);
assistanceSupported = true;
await assert.rejects(api.createBooking(assistanceIntent, signal(), ownerA(), undefined, false, undefined, assistanceRoute), problem("unsupported"));
const savedAssistance = await restarted.readBookingCommand(ownerA(), body.ride_id);
assert.equal(savedAssistance.boardingAssistance, true);
const restoredAssistance = await restarted.restorePublicBookingInput(savedAssistance);
assert.deepEqual(JSON.parse(JSON.stringify(restoredAssistance)), assistanceIntent);
assert.equal((await restarted.createBooking(restoredAssistance, signal(), ownerA(), savedAssistance, true)).id, booking.id);
assert.equal(assistanceCalls[3].key, assistanceCalls[2].key);
assert.equal(assistanceCalls[3].path, assistanceCalls[2].path);
assert.deepEqual(JSON.parse(assistanceCalls[3].body), JSON.parse(assistanceCalls[2].body));
assert.equal((await restarted.commandFingerprint("booking.create", body.ride_id, restoredAssistance)).payloadHash, savedAssistance.hash);
console.log("PASS assisted booking keeps the route, original key and payload after restart without falling back to ordinary booking");

await restore();
const publicSegment = {
  ride_id: body.ride_id, pickup_stop: "Баймак", dropoff_stop: "Ургаза", seats: 2,
  expected_price: 300, expected_terms_version: 0, pay_method: "cash", pay_amount: 600, front_seat: false,
};
const publicRoute = ["Сибай", "Баймак", "Ургаза", "Акъяр"];
const publicPosts = [];
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).pathname, "/bookings/commands/v1");
  publicPosts.push({ parsed: JSON.parse(options.body), key: options.headers["Idempotency-Key"] });
  if (publicPosts.length === 1) throw new TypeError("cut before forward");
  return reply(booking);
};
await assert.rejects(api.createBooking(publicSegment, signal(), ownerA(), undefined, false, undefined, publicRoute), problem("unknown"));
const savedPublic = await restarted.readBookingCommand(ownerA(), body.ride_id);
assert.deepEqual(savedPublic.publicSelection, {
  version: 1, pickup: "Баймак", dropoff: "Ургаза", seats: 2, price: 300,
  payMethod: "cash", payAmount: 600, frontSeat: false,
});
assert.equal(await restarted.restorePublicBookingInput({ ...savedPublic, hash: "changed" }), undefined);
assert.equal(await restarted.restorePublicBookingInput({ ...savedPublic, createdAt: Date.now() - 86_400_000 }), undefined);
assert.equal(await restarted.restorePublicBookingInput({ ...savedPublic, publicSelection: { ...savedPublic.publicSelection, price: 301 } }), undefined);
assert.equal(await restarted.restorePublicBookingInput({ ...savedPublic, publicSelection: undefined }), undefined);
assert.equal(await restarted.restorePublicBookingInput({ ...savedPublic, publicSelection: { ...savedPublic.publicSelection, future: true } }), undefined);
const restoredPublic = await restarted.restorePublicBookingInput(savedPublic);
assert.deepEqual(restoredPublic, publicSegment);
assert.equal((await restarted.createBooking(restoredPublic, signal(), ownerA(), savedPublic, true)).id, booking.id);
assert.deepEqual(publicPosts[0], publicPosts[1]);
assert.equal((await restarted.readBookingCommand(ownerA(), body.ride_id)).publicSelection, undefined);
console.log("PASS public booking replays its saved segment and never replaces the confirmed terms");

const numberedRoute = ["Сибай", "Мукасово 1-е (Баймакский р-н)", "1-е Туркменево (Баймакский р-н)", "Кусеево"];
const numberedSegment = { ...publicSegment, pickup_stop: numberedRoute[1], dropoff_stop: numberedRoute[2] };
for (const [privateInput, route] of [
  [{ meeting: { lat: 52.3, lng: 58.6, note: "test point" } }, numberedRoute],
  [{ alighting: { note: "test dropoff" } }, numberedRoute],
  [{ minor_passenger: true, minor_guardian_name: "Test adult", minor_guardian_phone: "+79990300000" }, numberedRoute],
  [{ future_field: null }, numberedRoute],
  [{ pickup_stop: "3-е Иткулово" }, numberedRoute],
  [{ pickup_stop: "Мукасово 1-е" }, numberedRoute],
  [{ pickup_stop: "Сибай 17" }, ["Сибай 17", numberedRoute[2]]],
  [{}, [...numberedRoute].reverse()],
  [{}, undefined],
]) {
  await restore();
  globalThis.fetch = async () => { throw new TypeError("cut before forward"); };
  await assert.rejects(api.createBooking({ ...numberedSegment, ...privateInput }, signal(), ownerA(),
    undefined, false, undefined, route), problem("unknown"));
  const saved = await restarted.readBookingCommand(ownerA(), body.ride_id);
  assert.equal(saved.publicSelection, undefined);
  assert.equal(await restarted.restorePublicBookingInput(saved), undefined);
  assert.doesNotMatch(JSON.stringify(saved), /meeting|alighting|future_field|Test adult|79990300000/);
}
console.log("PASS private fields, unknown fields and unverified route selections are kept out of recovery storage");

for (const originalVersion of [0, undefined]) {
  await restore();
  const requests = [];
  globalThis.fetch = async (url, options) => {
    assert.equal(new URL(url).pathname, "/bookings/commands/v1");
    requests.push({ body: options.body, key: options.headers["Idempotency-Key"] });
    if (requests.length === 1) throw new TypeError("network closed after server commit");
    return reply({ ...booking, status: "cancelled" });
  };
  await assert.rejects(api.createBooking({ ...body, expected_terms_version: originalVersion }, signal(), ownerA()), problem("unknown"));
  const savedTerms = await restarted.readBookingCommand(ownerA(), body.ride_id);
  assert.equal(savedTerms.expectedTermsVersion, originalVersion ?? null);
  const refreshed = { ...body, expected_terms_version: 2 };
  const snapshots = [];
  const capture = (key, input) => snapshots.push({ key, input });
  await assert.rejects(restarted.createBooking({ ...refreshed, seats: 3 }, signal(), ownerA(), savedTerms, true, capture),
    error => error.kind === "changed");
  assert.equal(requests.length, 1);
  assert.deepEqual(snapshots, []);
  assert.equal((await restarted.createBooking(refreshed, signal(), ownerA(), savedTerms, true, capture)).status, "cancelled");
  assert.deepEqual(requests[0], requests[1]);
  assert.deepEqual(snapshots, [{ key: savedTerms.key, input: { ...body, expected_terms_version: originalVersion } }]);
  assert.equal(refreshed.expected_terms_version, 2);
}
await restore();
const legacyBody = { ...body, expected_terms_version: 0 };
const legacyHash = await api.commandFingerprint("booking.create", body.ride_id, legacyBody);
const legacy = (await api.reserveBookingCommand(ownerA(), body.ride_id, legacyHash.payloadHash)).command;
assert.equal(legacy.expectedTermsVersion, undefined);
globalThis.fetch = async () => { assert.fail("a legacy record cannot guess an older version"); };
await assert.rejects(api.createBooking({ ...legacyBody, expected_terms_version: 2 }, signal(), ownerA(), legacy, true),
  problem("changed"));
console.log("PASS replay keeps the exact original terms after seat changes and rejects edited bookings");

for (const [originalMode, options] of [
  ["instant", {}], ["manual", { large_baggage: true }],
  ["manual", { route_detour: true }], [undefined, { large_baggage: true, route_detour: true }],
  ["manual", { seats: 2, large_baggage: true, route_detour: true, expected_price: 250, expected_terms_version: 3, pay_method: "cash", pay_amount: 500 }],
]) {
  await restore();
  const requests = [];
  const intent = { ride_id: body.ride_id, seats: 1, pickup_stop: numberedRoute[1], dropoff_stop: numberedRoute[2],
    ...options, ...(originalMode && { expected_booking_mode: originalMode }) };
  globalThis.fetch = async (url, init) => {
    assert.equal(init.method, "POST");
    assert.equal(new URL(url).pathname, "/bookings/commands/v1");
    requests.push({ path: new URL(url).pathname, body: JSON.parse(init.body), key: init.headers["Idempotency-Key"] });
    if (requests.length === 1) throw new TypeError("connection closed before forwarding");
    return reply(booking);
  };
  await assert.rejects(api.createBooking(intent, signal(), ownerA(), undefined, false, undefined, numberedRoute), problem("unknown"));
  const persisted = await restarted.readBookingCommand(ownerA(), body.ride_id);
  assert.equal(persisted.expectedMode, originalMode);
  const restored = await restarted.restorePublicBookingInput(persisted);
  assert.ok(restored, "a published numbered segment can be recovered after reload");
  assert.deepEqual(JSON.parse(JSON.stringify(restored)), intent);
  await restarted.createBooking({ ...restored, expected_booking_mode: "manual", ...(intent.expected_terms_version !== undefined && { expected_terms_version: 999 }) }, signal(), ownerA(), persisted, true);
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[1], requests[0]);
  assert.equal((await restarted.readBookingCommand(ownerA(), body.ride_id)).publicSelection, undefined);
}
console.log("PASS cold replay for numbered stops keeps the original booking mode, options, payload and key");

for (const crewVersion of [0, undefined]) {
  for (const route of [publicRoute, undefined]) {
    await restore();
    const sent = [];
    const input = { ...publicSegment, ...(crewVersion !== undefined && { expected_codriver_version: crewVersion }) };
    globalThis.fetch = async (url, options) => {
      assert.equal(new URL(url).pathname, "/bookings/commands/v1");
      sent.push({ body: options.body, key: options.headers["Idempotency-Key"] });
      if (sent.length === 1) throw new TypeError("response interrupted");
      return reply(booking);
    };
    await assert.rejects(api.createBooking(input, signal(), ownerA(), undefined, false, undefined, route), problem("unknown"));
    const saved = await restarted.readBookingCommand(ownerA(), body.ride_id);
    assert.equal(saved.expectedCodriverVersion, crewVersion);
    const recovered = await restarted.restorePublicBookingInput(saved);
    assert.deepEqual(recovered, route ? input : undefined);
    if (route) assert.equal(await restarted.restorePublicBookingInput({ ...saved, expectedCodriverVersion: 3 }), undefined);
    await restarted.createBooking({ ...(recovered ?? input), expected_codriver_version: 4 }, signal(), ownerA(), saved, true);
    assert.equal(sent[1].key, sent[0].key);
    assert.deepEqual(JSON.parse(sent[1].body), JSON.parse(sent[0].body));
    if (crewVersion !== undefined) assert.equal(sent[1].body, sent[0].body);
  }
}
console.log("PASS public and uncached booking retries keep the original co-driver version or its absence");

await restore();
const invitationId = crypto.randomUUID();
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).pathname, `/rideshare/codriver/invitations/${invitationId}/answer`);
  assert.equal(options.method, "POST");
  assert.deepEqual(JSON.parse(options.body), { accept: true, expected_terms_version: 0 });
  return reply({ invitation_id: invitationId.replace(/-/g, ""), status: "accepted" });
};
await api.answerCodriver(invitationId, true, 0, ownerA(), signal());
console.log("PASS invitation answer sends the terms version shown to the co-driver");

await restore();
let releasePost;
let began;
const postStarted = new Promise(resolve => { began = resolve; });
const delayed = new Promise(resolve => { releasePost = resolve; });
let closed = false;
globalThis.fetch = async (url, options) => {
  if (new URL(url).pathname.endsWith("/close")) {
    const current = await api.readBookingCommand(ownerA(), body.ride_id);
    assert.deepEqual(JSON.parse(options.body), { scope: "booking.create", target_id: 12, payload_hash: current.hash });
    closed = true;
    return reply(receipt("closed_no_effect"));
  }
  if (options.method === "GET") return reply(receipt(closed ? "closed_no_effect" : "unseen"));
  began();
  await delayed;
  return reply({ detail: { code: "idempotency_closed_no_effect" } }, 409);
};
const late = api.createBooking(body, signal(), ownerA());
const capturedLate = assert.rejects(late, problem("closed"));
await postStarted;
const pending = await api.readBookingCommand(ownerA(), body.ride_id);
assert.equal((await api.reconcileBookingCommand(ownerA(), pending, true, signal())).state, "closed_no_effect");
releasePost();
await capturedLate;
const generationB = await api.setSession(token(other.id), "fixture-refresh-B");
globalThis.fetch = () => assert.fail("must not send an old action with new account credentials");
await assert.rejects(api.createBooking(body, signal(), ownerA(), { ...pending, state: "closed_no_effect" }), problem("storage"));
assert.equal(await api.readBookingCommand(api.bookingCommandOwner(other, generationB), body.ride_id), undefined);
await api.purgeBookingCommands(ownerA());
const generationA2 = await api.setSession(token(user.id), "fixture-refresh-A2");
const nextOwner = api.bookingCommandOwner(user, generationA2);
assert.equal(await api.readBookingCommand(nextOwner, body.ride_id), undefined);
assert.equal(await api.resolveBookingCommand(nextOwner, pending, "applied"), false);
console.log("PASS close wins race, captured account token, purge and stale response");

await restore();
const originalNow = Date.now;
try {
  Date.now = () => 1000;
  for (let rideId = 1; rideId <= 64; rideId++) {
    const { payloadHash } = await api.commandFingerprint("booking.create", rideId, { ride_id: rideId });
    assert.equal((await api.reserveBookingCommand(ownerA(), rideId, payloadHash)).status, "reserved");
  }
  assert.equal((await api.reserveBookingCommand(ownerA(), 65, "test-hash")).status, "full");
  assert.equal((await api.readPendingBookingCommands(ownerA())).length, 64);
  const oldest = await api.readBookingCommand(ownerA(), 1);
  Date.now = () => 1000 + api.BOOKING_RETRY_WINDOW;
  await assert.rejects(api.createBooking({ ride_id: 1 }, signal(), ownerA(), oldest, true), problem("expired"));
  assert.equal((await api.readBookingCommand(ownerA(), 1)).key, oldest.key);
  globalThis.indexedDB = { open: () => { throw new Error("No storage"); } };
  await assert.rejects(api.createBooking(body, signal(), ownerA()), problem("storage"));
} finally {
  Date.now = originalNow;
}
console.log("PASS capacity keeps unknown commands and storage failure prevents fetch");

await restore();
await api.setSession(token(other.id), "fixture-refresh-B");
globalThis.fetch = () => assert.fail("cannot delete under a new account token");
await assert.rejects(api.deleteAccount(ownerA()), error => error.status === 409);
await restore();
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).pathname, "/me/delete");
  assert.equal(options.headers.Authorization, `Bearer ${token(user.id)}`);
  await api.setSession(token(other.id), "fixture-refresh-B");
  return reply({ ok: true });
};
assert.deepEqual(await api.deleteAccount(ownerA()), { ok: true });
console.log("PASS deletion uses original credentials and returns only its own confirmation after a session switch");

async function deleteWithFailedSessionRead(confirmed) {
  await restore();
  api.activateStorageFence();
  const database = globalThis.indexedDB;
  const storageError = new Error("synthetic session storage read failure");
  globalThis.fetch = async (url, options) => {
    assert.equal(new URL(url).pathname, "/me/delete");
    assert.equal(options.headers.Authorization, `Bearer ${token(user.id)}`);
    globalThis.indexedDB = { open() { throw storageError; } };
    return reply({ ok: confirmed });
  };
  try {
    if (confirmed) {
      assert.deepEqual(await api.deleteAccount(ownerA()), { ok: true });
    } else {
      await assert.rejects(api.deleteAccount(ownerA()), error => error === storageError);
    }
    assert.equal(api.storageFenced(), true);
    assert.equal(api.getToken(), null);
  } finally {
    globalThis.indexedDB = database;
  }
}

await deleteWithFailedSessionRead(true);
console.log("PASS confirmed deletion survives a local session read failure");
await deleteWithFailedSessionRead(false);
console.log("PASS unconfirmed deletion does not suppress a local session read failure");

const roadwayInput = {
  ride_id: 12, seats: 2, expected_booking_mode: "manual", pay_method: "cash",
  catalog_version: "catalog-synthetic", ride_terms_version: 8,
  pickup_id: "pocket-west", dropoff_id: "named-east", expected_price_rub: 0,
};
const pickup = {
  id: roadwayInput.pickup_id, kind: "roadway_stop", name_ru: "Синтетический карман", name_ba: "Һынау кеҫәһе",
  scheduled_at: "2027-01-01T07:00:00Z", latitude: 54.1, longitude: 55.9,
};
const dropoff = {
  id: roadwayInput.dropoff_id, kind: "anchor", name_ru: "Конец", name_ba: "Аҙаҡ", scheduled_at: null,
};
const roadwayBooking = {
  ...booking, roadway_pin: {
    catalog_version: roadwayInput.catalog_version, ride_terms_version: roadwayInput.ride_terms_version,
    pickup, dropoff, price_rub: 0, surcharge_rub: 0, extra_m: "1000",
  },
};

await restore();
const draft = { lat: 54.127654, lng: 55.987654 };
const capacityFrom = { id: "named-west", kind: "anchor", name_ru: "Начало", name_ba: "Башы", scheduled_at: null };
const quoteBody = { catalog_version: roadwayInput.catalog_version, ride_terms_version: roadwayInput.ride_terms_version,
  pickup_id: roadwayInput.pickup_id, dropoff_id: roadwayInput.dropoff_id };
let returnedExtra = "1000";
const previewPaths = [];
globalThis.fetch = async (url, options) => {
  const path = new URL(url).pathname;
  previewPaths.push(path);
  assert.equal(options.cache, "no-store");
  assert.equal(options.headers["Idempotency-Key"], undefined);
  if (path === "/rides/roadway-pin/capabilities") return reply({ preview: false });
  if (path === "/rides/12/roadway-pin/lookup") {
    assert.deepEqual(JSON.parse(options.body), { role: "pickup", latitude: draft.lat, longitude: draft.lng });
    return reply({ catalog_version: quoteBody.catalog_version, ride_terms_version: quoteBody.ride_terms_version,
      anchors: [capacityFrom, dropoff], stops: [pickup] });
  }
  assert.equal(path, "/rides/12/roadway-pin/quote");
  assert.deepEqual(JSON.parse(options.body), quoteBody);
  return reply({ ...roadwayBooking.roadway_pin, capacity_from: capacityFrom, capacity_to: dropoff,
    available_seats: 1, extra_m: returnedExtra });
};
assert.equal(await api.readRoadwayCapability(ownerA(), signal()), false);
const lookup = await api.lookupRoadwayPin(ownerA(), 12, "pickup", draft, signal());
assert.deepEqual(lookup.stops, [pickup]);
const quoted = await api.quoteRoadwayPin(ownerA(), 12, quoteBody, signal());
assert.equal(quoted.price_rub, 0);
assert.equal(quoted.extra_m, "1000");
assert.equal(quoted.available_seats, 1);
returnedExtra = "1000.001";
await assert.rejects(api.quoteRoadwayPin(ownerA(), 12, quoteBody, signal()), /Unexpected roadway quote/);
assert.deepEqual(previewPaths, ["/rides/roadway-pin/capabilities", "/rides/12/roadway-pin/lookup",
  "/rides/12/roadway-pin/quote", "/rides/12/roadway-pin/quote"]);
assert.equal(await api.readBookingCommand(ownerA(), 12), undefined);
console.log("PASS roadway draft stays in no-store lookup, quote keeps server IDs and accepts only the distance limit");

await restore();
const roadwayPosts = [];
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).pathname, "/bookings/with-roadway-pin/commands/v1");
  assert.deepEqual(JSON.parse(options.body), roadwayInput);
  const pending = await api.readBookingCommand(ownerA(), 12);
  assert.equal(pending.withRoadwayPin, true);
  assert.equal(pending.key, options.headers["Idempotency-Key"]);
  assert.doesNotMatch(JSON.stringify(pending), /54\.127654|55\.987654|latitude|longitude|meeting|alighting/);
  roadwayPosts.push([pending.key, options.body]);
  if (roadwayPosts.length === 1) throw new TypeError("lost after server commit");
  return reply(roadwayBooking);
};
await assert.rejects(api.createRoadwayBooking(roadwayInput, signal(), ownerA()), problem("unknown"));
const roadwayPending = await restarted.readBookingCommand(ownerA(), 12);
const roadwayRestored = await restarted.restoreRoadwayBookingInput(roadwayPending);
assert.deepEqual(roadwayRestored, roadwayInput);
assert.equal(await restarted.restorePublicBookingInput(roadwayPending), undefined);
await assert.rejects(restarted.createBooking({ ride_id: 12, seats: 2 }, signal(), ownerA()), error => error.kind === "unknown");
await assert.rejects(restarted.createRoadwayBooking({ ...roadwayInput, expected_price_rub: 1 }, signal(), ownerA(), roadwayPending, true),
  error => error.kind === "changed");
assert.equal((await restarted.createRoadwayBooking(roadwayRestored, signal(), ownerA(), roadwayPending, true)).id, 21);
assert.deepEqual(roadwayPosts, [roadwayPosts[0], roadwayPosts[0]]);
const roadwayResolved = await api.readBookingCommand(ownerA(), 12);
assert.equal(roadwayResolved.state, "applied");
assert.equal(roadwayResolved.roadwaySelection, undefined);
console.log("PASS roadway response loss, cold exact retry and no ordinary endpoint fallback");

await restore();
const stalePaths = [];
globalThis.fetch = async (url, options) => {
  const path = new URL(url).pathname;
  stalePaths.push(path);
  if (options.method === "POST") {
    assert.equal(path, "/bookings/with-roadway-pin/commands/v1");
    return reply({ detail: { code: "roadway_pin_terms_changed" } }, 409);
  }
  const record = await api.readBookingCommand(ownerA(), 12);
  assert.equal(path, `/command-intents/${record.key}`);
  return reply({ ...receipt("rejected"), result_code: "roadway_pin_terms_changed" });
};
await assert.rejects(api.createRoadwayBooking({ ...roadwayInput, latitude: draft.lat }, signal(), ownerA()), problem("changed"));
await assert.rejects(api.createRoadwayBooking(roadwayInput, signal(), ownerA()),
  error => error.kind === "rejected" && error.code === "roadway_pin_terms_changed");
assert.equal(stalePaths.length, 2);
assert.equal((await api.readBookingCommand(ownerA(), 12)).roadwaySelection, undefined);
console.log("PASS roadway rejects a draft coordinate and retires the saved command when terms change");
