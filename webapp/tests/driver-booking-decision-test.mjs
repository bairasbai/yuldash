import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";

const compiled = await build({
  stdin: {
    contents: "export {initializeSessionStorage,setSession,reconcileSession,rotateSession} from './src/api/client';export * from './src/api/bookingDecisions';export * from './src/utils/bookingCommandStore';export { readOfflineTrip } from './src/utils/offlineTripPass';",
    resolveDir: fileURLToPath(new URL("../", import.meta.url)), loader: "ts",
  },
  bundle: true, write: false, format: "esm", platform: "node",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: "https://booking.test" }) },
});
let imports = 0;
const fresh = () => import("data:text/javascript;base64," +
  Buffer.from(compiled.outputFiles[0].text + "\n// " + imports++).toString("base64"));
let api;
Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
const user = { id: 7, created_at: "2026-01-01T10:00:00Z" };
const token = id => "header." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".sig";
const signal = () => new AbortController().signal;
const reply = (body, status = 200) => new Response(JSON.stringify(body), { status });
let owner;
const row = { id: 21, ride_id: 4, passenger_id: 8, status: "cancelled", declined: false };
const unseen = { state: "unseen", scope: null, ref_kind: null, ref_id: null, current: null };
const terminal = (scope, state) => ({ scope, state, ref_id: null, ref_kind: null, current: null });
async function reset() {
  globalThis.indexedDB = new IDBFactory();
  const values = new Map([["yuldash.session", "generation-a"], ["yuldash.token", token(7)], ["yuldash.refresh", "fixture-refresh"]]);
  globalThis.localStorage = {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
  api = await fresh(); await api.initializeSessionStorage();
  owner = api.bookingCommandOwner(user, "generation-a");
}

await reset();
let key;
let writes = 0;
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (init.method === "GET") {
    assert.equal(path, "/command-intents/" + key);
    return reply(unseen);
  }
  assert.equal(path, "/bookings/21/commands/v1/confirm");
  assert.equal(init.body, undefined);
  const [saved] = await api.readDriverDecisions(owner);
  assert.equal(init.headers["Idempotency-Key"], saved.key);
  assert.equal(Object.hasOwn(saved, "body"), false);
  writes++;
  if (writes === 1) { key = saved.key; throw new TypeError("response lost"); }
  assert.equal(key, saved.key);
  return reply(row);
};
await assert.rejects(api.decideDriverBooking(owner, 21, "confirm", signal()), { kind: "pending" });
const restarted = await fresh(); await restarted.initializeSessionStorage();
const [decision] = await restarted.readDriverDecisions(owner);
assert.equal((await restarted.decideDriverBooking(owner, 21, "decline", signal())).state, "unseen");
assert.equal(writes, 1);
assert.deepEqual(await restarted.repeatDriverDecision(owner, decision, signal()), { state: "applied", booking: { id: 21, status: "cancelled", declined: false } });
assert.equal(writes, 2);
console.log("PASS saved before POST, confirm without a body, conflicting action only reads, exact repeat after reload");

await reset();
const assistedWrites = [];
globalThis.fetch = async (url, init) => {
  assert.equal(new URL(url).pathname, "/bookings/21/commands/v1/confirm-boarding-assistance");
  assert.equal(init.method, "POST");
  assert.deepEqual(JSON.parse(init.body), { boarding_assistance_seen: true });
  assistedWrites.push({ key: init.headers["Idempotency-Key"], body: init.body });
  if (assistedWrites.length === 1) throw new TypeError("response lost");
  return reply({ ...row, status: "confirmed" });
};
await assert.rejects(api.decideDriverBooking(owner, 21, "confirm_assisted", signal()), { kind: "pending" });
const restartedAssist = await fresh(); await restartedAssist.initializeSessionStorage();
const [assistedDecision] = await restartedAssist.readDriverDecisions(owner);
assert.equal(assistedDecision.action, "confirm_assisted");
assert.equal((await restartedAssist.repeatDriverDecision(owner, assistedDecision, signal())).booking.status, "confirmed");
assert.deepEqual(assistedWrites[0], assistedWrites[1]);
console.log("PASS assisted driver confirmation preserves explicit consent, booking target and key on retry");

await reset();
const terms = "a".repeat(64);
const attempts = [];
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  attempts.push([init.method, path]);
  if (path.endsWith("/role")) return reply({ role: "driver" });
  if (path.endsWith("/cancel-preview")) return reply({ booking_status: "pending", terms_key: terms });
  if (path.endsWith("/cancel")) {
    assert.equal(path, "/bookings/21/commands/v1/cancel");
    assert.deepEqual(JSON.parse(init.body), { reason: "", expected_terms_key: terms });
    const [saved] = await api.readDriverDecisions(owner);
    assert.equal(saved.termsKey, terms);
    return reply({ detail: { code: "cancel_terms_changed", ru: "Условия отмены изменились." } }, 409);
  }
  return reply(terminal("booking.cancel", "rejected"));
};
assert.equal((await api.decideDriverBooking(owner, 21, "decline", signal())).state, "rejected");
assert.equal(attempts.filter(([method]) => method === "POST").length, 1);
assert.equal(attempts.filter(([, path]) => path.endsWith("/cancel-preview")).length, 1);
globalThis.fetch = async (url, init) => {
  assert.equal(init.method, "GET");
  const path = new URL(url).pathname;
  if (path === "/bookings/21/role") return reply({ role: "driver" });
  assert.equal(path, "/bookings/21/cancel-preview");
  return reply({ booking_status: "confirmed", terms_key: "b".repeat(64) });
};
await assert.rejects(api.decideDriverBooking(owner, 21, "decline", signal()), { kind: "changed" });
globalThis.fetch = async (url, init) => {
  assert.equal(init.method, "GET");
  assert.equal(new URL(url).pathname, "/bookings/21/role");
  return reply({ role: "passenger" });
};
await assert.rejects(api.decideDriverBooking(owner, 21, "decline", signal()), { kind: "changed" });
console.log("PASS decline is bound to pending terms, change refuses and never posts with refreshed terms");

await reset();
let declineWire;
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/role")) return reply({ role: "driver" });
  if (path.endsWith("/cancel-preview")) return reply({ booking_status: "pending", terms_key: terms });
  assert.equal(path, "/bookings/21/commands/v1/cancel");
  declineWire = [init.headers["Idempotency-Key"], init.body];
  throw new TypeError("response lost");
};
await assert.rejects(api.decideDriverBooking(owner, 21, "decline", signal()), { kind: "pending" });
const declineRestarted = await fresh(); await declineRestarted.initializeSessionStorage();
const [lostDecline] = await declineRestarted.readDriverDecisions(owner);
globalThis.fetch = async (url, init) => {
  assert.equal(new URL(url).pathname, "/bookings/21/commands/v1/cancel");
  assert.equal(init.method, "POST");
  assert.deepEqual([init.headers["Idempotency-Key"], init.body], declineWire);
  return reply({ ...row, declined: true });
};
assert.equal((await declineRestarted.repeatDriverDecision(owner, lostDecline, signal())).booking?.declined, true);
console.log("PASS decline repeat after reload uses identical key and body without reading new terms");

await reset();
let closeBody;
globalThis.fetch = async (url, init) => {
  if (new URL(url).pathname.endsWith("/close")) {
    closeBody = JSON.parse(init.body);
    return reply(terminal("booking.confirm", "closed_no_effect"));
  }
  return reply({}, 404);
};
await assert.rejects(api.decideDriverBooking(owner, 21, "confirm", signal()), { kind: "pending" });
const [beforeClose] = await api.readDriverDecisions(owner);
assert.equal((await api.checkDriverDecision(owner, beforeClose, true, signal())).state, "closed_no_effect");
assert.deepEqual(closeBody, { scope: "booking.confirm", target_id: 21, payload_hash: beforeClose.hash });
await assert.rejects(api.repeatDriverDecision(owner, beforeClose, signal()), { kind: "stale" });
await api.setSession(token(9), "fixture-refresh-B");
await assert.rejects(api.decideDriverBooking(owner, 21, "confirm", signal()));
await api.purgeBookingCommands(owner);
const signedBack = await api.setSession(token(7), "fixture-refresh-A2");
assert.deepEqual(await api.readDriverDecisions(api.bookingCommandOwner(user, signedBack)), []);
console.log("PASS closed intent cannot replay, session switch blocks old owner, deletion purges decision");

await reset();
const passengerPosts = [];
const passengerRow = { ...row, passenger_id: owner.userId, contact_then_cancel: true };
const receipt = { state: "applied", scope: "booking.cancel", ref_kind: "booking", ref_id: 21, current: passengerRow };
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/role")) return reply({ role: "passenger" });
  if (path.endsWith("/cancel-preview")) return reply({ booking_status: "confirmed", consequence: "late", terms_key: terms });
  assert.equal(path, "/bookings/21/commands/v1/cancel");
  assert.equal(init.method, "POST");
  passengerPosts.push([init.headers["Idempotency-Key"], init.body]);
  assert.deepEqual(JSON.parse(init.body), { reason: "found_other", expected_terms_key: terms });
  const [saved] = await api.readDriverDecisions(owner);
  assert.equal(saved.reason, "found_other");
  if (passengerPosts.length === 1) throw new TypeError("response lost");
  const open = indexedDB.open.bind(indexedDB);
  indexedDB.open = (name, ...args) => {
    const request = open(name, ...args);
    if (name === "yuldash-trip-passes-v1") request.addEventListener("success", () => {
      const db = request.result, transaction = db.transaction.bind(db);
      db.transaction = (stores, ...options) => {
        if (stores === "sessions" && options[0] === "readwrite") throw new Error("trip storage full");
        return transaction(stores, ...options);
      };
    });
    return request;
  };
  return reply(passengerRow);
};
const shown = await api.preparePassengerCancellation(owner, 21, "confirmed", signal());
assert.equal(shown.consequence, "late");
assert.equal(passengerPosts.length, 0);
await assert.rejects(api.cancelPassengerBooking(owner, shown, "found_other", signal()), { kind: "pending" });
const passengerRestarted = await fresh(); await passengerRestarted.initializeSessionStorage();
const [savedPassenger] = await passengerRestarted.readDriverDecisions(owner);
const persist = indexedDB.open.bind(indexedDB);
assert.equal((await passengerRestarted.readOfflineTrip(21)).status, "held");
await assert.rejects(passengerRestarted.repeatDriverDecision(owner, savedPassenger, signal()), { kind: "storage" });
assert.deepEqual(passengerPosts[0], passengerPosts[1]);
assert.equal((await passengerRestarted.readDriverDecisions(owner))[0].state, "unknown");
indexedDB.open = persist;
globalThis.fetch = async (url, init) => {
  assert.equal(new URL(url).pathname, "/command-intents/" + savedPassenger.key);
  assert.equal(init.method, "GET");
  return reply(receipt);
};
const recovered = await passengerRestarted.checkDriverDecision(owner, savedPassenger, false, signal());
assert.equal(recovered.booking?.contact_then_cancel, true);
assert.equal((await passengerRestarted.readOfflineTrip(21)).status, "terminal");
assert.equal((await passengerRestarted.readDriverDecisions(owner))[0].state, "applied");
console.log("PASS passenger consents to preview before POST, repeat preserves reason and terms, terminal passport fence precedes settlement");

await reset();
let forbiddenWrites = 0;
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/role")) return reply({ role: "passenger" });
  if (path.endsWith("/cancel-preview")) return reply({ booking_status: "confirmed", consequence: "early", terms_key: terms });
  forbiddenWrites++;
  throw new Error("unexpected write");
};
await assert.rejects(api.preparePassengerCancellation(owner, 21, "pending", signal()), { kind: "changed" });
const approved = await api.preparePassengerCancellation(owner, 21, "confirmed", signal());
const switched = await api.setSession(token(7), "fixture-refresh-A2");
const laterOwner = api.bookingCommandOwner(user, switched);
await assert.rejects(api.cancelPassengerBooking(laterOwner, approved, "", signal()), { kind: "stale" });
assert.equal(forbiddenWrites, 0);
console.log("PASS changed booking stage and session invalidate the passenger consent without a write");

await reset();
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/role")) return reply({ role: "passenger" });
  if (path.endsWith("/cancel-preview")) return reply({ booking_status: "pending", consequence: "early", terms_key: terms });
  if (init.method === "POST") throw new TypeError("response lost");
  return reply({ ...receipt, current: null, result_code: "idempotency_result_gone" });
};
const beforeDeletion = await api.preparePassengerCancellation(owner, 21, "pending", signal());
await assert.rejects(api.cancelPassengerBooking(owner, beforeDeletion, "", signal()), { kind: "pending" });
const [lost] = await api.readDriverDecisions(owner);
assert.deepEqual(await api.checkDriverDecision(owner, lost, false, signal()), { state: "applied", booking: null });
assert.equal((await api.readOfflineTrip(21)).status, "terminal");
assert.equal((await api.readDriverDecisions(owner))[0].state, "applied");
console.log("PASS disappeared passenger booking closes the offline passport without inventing a booking status");

await reset();
const shortfallPosts = [];
const shortfallRow = { ...passengerRow, status: "cancelled", cancel_reason: "detour_shortfall", contact_then_cancel: true };
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/role")) return reply({ role: "passenger" });
  if (path === "/bookings/21/detour/shortfall/cancel-preview") {
    assert.equal(init.method, "GET"); assert.equal(init.cache, "no-store");
    return reply({ consequence: "no_penalty", terms_key: terms });
  }
  assert.equal(path, "/bookings/21/commands/v1/cancel-detour-shortfall");
  assert.equal(init.method, "POST"); assert.equal(init.redirect, "error");
  assert.deepEqual(JSON.parse(init.body), { terms_key: terms });
  shortfallPosts.push([init.headers["Idempotency-Key"], init.body]);
  const [saved] = await api.readDriverDecisions(owner);
  assert.equal(saved.action, "passenger_cancel_shortfall");
  throw new TypeError("shortfall response lost");
};
const shortfallTerms = await api.preparePassengerCancellation(owner, 21, "confirmed", signal(), true);
assert.equal(shortfallTerms.consequence, "no_penalty");
assert.equal(shortfallPosts.length, 0);
await assert.rejects(api.cancelPassengerBooking(owner, shortfallTerms, "", signal()), { kind: "pending" });
assert.equal(shortfallPosts.length, 1);
assert.equal((await api.readOfflineTrip(21)).status, "held");
const shortfallRestarted = await fresh(); await shortfallRestarted.initializeSessionStorage();
const [savedShortfall] = await shortfallRestarted.readDriverDecisions(owner);
assert.equal(savedShortfall.action, "passenger_cancel_shortfall");
globalThis.fetch = async (url, init) => {
  assert.equal(new URL(url).pathname, "/command-intents/" + savedShortfall.key);
  assert.equal(init.method, "GET");
  return reply(unseen);
};
assert.equal((await shortfallRestarted.checkDriverDecision(owner, savedShortfall, false, signal())).state, "unseen");
assert.equal((await shortfallRestarted.readOfflineTrip(21)).status, "held");
await assert.rejects(shortfallRestarted.decideDriverBooking(owner, 21, "confirm", signal()), { kind: "changed" });
globalThis.fetch = async (url, init) => {
  assert.equal(new URL(url).pathname, "/bookings/21/commands/v1/cancel-detour-shortfall");
  shortfallPosts.push([init.headers["Idempotency-Key"], init.body]);
  return reply(shortfallRow);
};
const shortfallOutcome = await shortfallRestarted.repeatDriverDecision(owner, savedShortfall, signal());
assert.deepEqual(shortfallPosts[0], shortfallPosts[1]);
assert.equal(shortfallOutcome.state, "applied");
assert.equal(shortfallOutcome.booking.contact_then_cancel, false);
assert.equal((await shortfallRestarted.readOfflineTrip(21)).status, "terminal");
console.log("PASS shortfall preview, saved scope/action, one lost POST, hold and exact repeat after cold import");

await reset();
let shortfallKey;
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/role")) return reply({ role: "passenger" });
  if (path.endsWith("/cancel-preview")) return reply({ consequence: "no_penalty", terms_key: terms });
  shortfallKey = init.headers["Idempotency-Key"];
  throw new TypeError("lost");
};
const releaseTerms = await api.preparePassengerCancellation(owner, 21, "confirmed", signal(), true);
await assert.rejects(api.cancelPassengerBooking(owner, releaseTerms, "", signal()), { kind: "pending" });
const [releaseDecision] = await api.readDriverDecisions(owner);
globalThis.fetch = async (url, init) => {
  assert.equal(new URL(url).pathname, "/command-intents/" + shortfallKey);
  assert.equal(init.method, "GET");
  return reply({ ...terminal("booking.detour_shortfall_cancel", "rejected"), result_code: "detour_shortfall_cancel_changed" });
};
assert.equal((await api.checkDriverDecision(owner, releaseDecision, false, signal())).state, "rejected");
assert.notEqual((await api.readOfflineTrip(21)).status, "held");
assert.equal((await api.readDriverDecisions(owner))[0].state, "rejected");
console.log("PASS shortfall rejected receipt uses its own scope and releases the offline hold");

await reset();
let wrongReceiptReads = 0;
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/role")) return reply({ role: "passenger" });
  if (path.endsWith("/cancel-preview")) return reply({ consequence: "no_penalty", terms_key: terms });
  if (path.startsWith("/command-intents/")) {
    wrongReceiptReads++;
    return reply({ ...terminal("booking.cancel", "rejected"), result_code: "detour_shortfall_cancel_changed" });
  }
  return reply({ ...shortfallRow, cancel_reason: "found_other" });
};
const mismatchTerms = await api.preparePassengerCancellation(owner, 21, "confirmed", signal(), true);
await assert.rejects(api.cancelPassengerBooking(owner, mismatchTerms, "", signal()), { kind: "pending" });
const [mismatch] = await api.readDriverDecisions(owner);
await assert.rejects(api.checkDriverDecision(owner, mismatch, false, signal()), /Unexpected driver decision scope/);
assert.equal(wrongReceiptReads, 1);
assert.equal((await api.readOfflineTrip(21)).status, "held");
console.log("PASS ordinary cancellation result or receipt cannot settle a saved shortfall command");

await reset();
let unauthorizedShortfallPosts = 0;
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/role")) return reply({ role: "passenger" });
  if (path.endsWith("/cancel-preview")) return reply({ consequence: "no_penalty", terms_key: terms });
  assert.equal(path, "/bookings/21/commands/v1/cancel-detour-shortfall");
  unauthorizedShortfallPosts++;
  return reply({}, 401);
};
const unauthorizedTerms = await api.preparePassengerCancellation(owner, 21, "confirmed", signal(), true);
await assert.rejects(api.cancelPassengerBooking(owner, unauthorizedTerms, "", signal()), { kind: "pending" });
assert.equal(unauthorizedShortfallPosts, 1);
assert.equal((await api.readDriverDecisions(owner))[0].state, "unknown");
assert.equal((await api.readOfflineTrip(21)).status, "held");
console.log("PASS shortfall 401 does not refresh or replay the write and keeps the unknown command fenced");

await reset();
const junctionWrites = [];
const junctionRow = { id: 21, ride_id: 4, passenger_id: 7, status: "confirmed", meeting_version: 3 };
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  if (path === "/bookings/21/detour/shortfall/junction-preview") {
    assert.equal(init.method, "GET");
    return reply({ stop: "Alpha", side: "pickup", meeting_version: 2, terms_key: terms });
  }
  assert.equal(path, "/bookings/21/commands/v1/choose-detour-shortfall-junction");
  assert.equal(init.method, "POST");
  junctionWrites.push([init.headers["Idempotency-Key"], init.body]);
  assert.equal((await api.readOfflineTrip(21)).status, "held");
  throw new TypeError("junction response lost");
};
const junction = await api.previewShortfallJunction(owner, 21, signal());
assert.equal(junction.meetingVersion, 2);
assert.equal(junctionWrites.length, 0);
await assert.rejects(api.chooseShortfallJunction(owner, junction, signal()), { kind: "pending" });
assert.equal(junctionWrites.length, 1);
assert.deepEqual(JSON.parse(junctionWrites[0][1]), { terms_key: terms });
const junctionRestarted = await fresh();
await junctionRestarted.initializeSessionStorage();
const [junctionSaved] = await junctionRestarted.readDriverDecisions(owner);
assert.equal(junctionSaved.action, "passenger_shortfall_junction");
assert.equal(junctionSaved.key, junctionWrites[0][0]);
assert.equal(Object.hasOwn(junctionSaved, "side"), false);
assert.equal((await junctionRestarted.readOfflineTrip(21)).status, "held");
await assert.rejects(junctionRestarted.preparePassengerCancellation(owner, 21, "confirmed", signal()), { kind: "pending" });

const junctionResult = {
  state: "applied", scope: "booking.detour_shortfall_junction", target_id: 21, ref_kind: "booking", ref_id: 21,
  payload_hash: junctionSaved.hash, result_code: null, current: junctionRow,
};
let meetingVersion = 2;
let wrongJunctionFingerprint = true;
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  assert.equal(init.method, "GET");
  if (path === "/command-intents/" + junctionSaved.key) {
    return reply(wrongJunctionFingerprint ? { ...junctionResult, payload_hash: "0".repeat(64) } : junctionResult);
  }
  assert.equal(path, "/bookings/21/details");
  return reply({ booking_id: 21, status: "confirmed", role: "passenger", meeting_version: meetingVersion });
};
await assert.rejects(junctionRestarted.checkDriverDecision(owner, junctionSaved, false, signal()), { kind: "stale" });
assert.equal((await junctionRestarted.readOfflineTrip(21)).status, "held");
wrongJunctionFingerprint = false;
await assert.rejects(junctionRestarted.checkDriverDecision(owner, junctionSaved, false, signal()), { kind: "pending" });
assert.equal((await junctionRestarted.readOfflineTrip(21)).status, "held");
meetingVersion = 3;
const recoveredJunction = await junctionRestarted.checkDriverDecision(owner, junctionSaved, false, signal());
assert.equal(recoveredJunction.state, "applied");
assert.equal(recoveredJunction.junctionDetails.meeting_version, 3);
assert.equal((await junctionRestarted.readDriverDecisions(owner))[0].state, "applied");
assert.notEqual((await junctionRestarted.readOfflineTrip(21)).status, "held");
assert.notEqual((await junctionRestarted.readOfflineTrip(21)).status, "terminal");
assert.equal(junctionWrites.length, 1);
console.log("PASS junction receipt and fresh meeting details release the held passport without another POST");

await reset();
const pickupTerms = "b".repeat(64);
const dropoffTerms = "c".repeat(64);
const explicitWrites = [];
globalThis.fetch = async (url, init) => {
  const { pathname, search } = new URL(url);
  if (pathname.endsWith("/junction-preview")) {
    assert.equal(init.method, "GET");
    assert.ok(["?side=pickup", "?side=dropoff"].includes(search));
    return search === "?side=pickup"
      ? reply({ stop: "Alpha", side: "pickup", meeting_version: 2, terms_key: pickupTerms })
      : reply({ stop: "Beta", side: "dropoff", meeting_version: 2, terms_key: dropoffTerms });
  }
  assert.equal(pathname, "/bookings/21/commands/v1/choose-detour-shortfall-junction");
  assert.equal(init.method, "POST");
  explicitWrites.push({ key: init.headers["Idempotency-Key"], body: init.body });
  throw new TypeError("junction response lost");
};
const pickup = await api.previewShortfallJunction(owner, 21, signal(), "pickup");
const dropoff = await api.previewShortfallJunction(owner, 21, signal(), "dropoff");
await assert.rejects(api.chooseShortfallJunction(owner, dropoff, signal()), { kind: "pending" });
await assert.rejects(api.chooseShortfallJunction(owner, pickup, signal()), { kind: "pending" });
assert.equal(explicitWrites.length, 1);
assert.deepEqual(JSON.parse(explicitWrites[0].body), { terms_key: dropoffTerms, side: "dropoff" });
const explicitRestarted = await fresh();
await explicitRestarted.initializeSessionStorage();
const [explicitSaved] = await explicitRestarted.readDriverDecisions(owner);
assert.equal(explicitSaved.side, "dropoff");
await assert.rejects(explicitRestarted.repeatDriverDecision(owner, explicitSaved, signal()), { kind: "pending" });
assert.deepEqual(explicitWrites, [explicitWrites[0], explicitWrites[0]]);
globalThis.fetch = async (url, init) => {
  const { pathname } = new URL(url);
  if (pathname.endsWith("/close")) {
    assert.equal(pathname, `/command-intents/${explicitWrites[0].key}/close`);
    assert.equal(init.method, "POST");
    assert.deepEqual(JSON.parse(init.body), {
      scope: "booking.detour_shortfall_junction", target_id: 21, payload_hash: explicitSaved.hash,
    });
    return reply({ ...terminal("booking.detour_shortfall_junction", "closed_no_effect"), target_id: 21, payload_hash: explicitSaved.hash });
  }
  assert.equal(pathname, "/bookings/21/details");
  return reply({ booking_id: 21, status: "confirmed", role: "passenger", meeting_version: 2 });
};
assert.equal((await explicitRestarted.checkDriverDecision(owner, explicitSaved, true, signal())).state, "closed_no_effect");
assert.equal((await explicitRestarted.readDriverDecisions(owner))[0].state, "closed_no_effect");
assert.notEqual((await explicitRestarted.readOfflineTrip(21)).status, "held");
console.log("PASS explicit junction side survives restart, blocks another side while unknown and closes by exact receipt fingerprint");

await reset();
const equipmentApprovalAttempts = [];
const equipmentApproval = { termsVersion: 13, boardingAssistance: true };
globalThis.fetch = async (url, init) => {
  assert.equal(new URL(url).origin, "https://booking.test");
  assert.equal(new URL(url).pathname, "/bookings/21/commands/v1/confirm-child-restraint");
  assert.equal(init.method, "POST");
  assert.deepEqual(JSON.parse(init.body), {
    child_restraint_confirmed: true, expected_terms_version: 13, boarding_assistance_seen: true,
  });
  equipmentApprovalAttempts.push([init.headers["Idempotency-Key"], init.body]);
  if (equipmentApprovalAttempts.length === 1) throw new TypeError("response lost");
  return reply({ ...row, status: "confirmed", child_restraint_mode: "driver", child_restraint_confirmed: true });
};
await assert.rejects(api.decideDriverBooking(owner, 21, "confirm_child_restraint", signal()), { kind: "changed" });
await assert.rejects(api.decideDriverBooking(owner, 21, "confirm_child_restraint", signal(), equipmentApproval), { kind: "pending" });
const equipmentRecovery = await fresh();
await equipmentRecovery.initializeSessionStorage();
const [equipmentPending] = await equipmentRecovery.readDriverDecisions(owner);
assert.deepEqual(equipmentPending.childRestraintAcknowledgement, equipmentApproval);
assert.equal((await equipmentRecovery.repeatDriverDecision(owner, equipmentPending, signal())).booking.status, "confirmed");
assert.deepEqual(equipmentApprovalAttempts, [equipmentApprovalAttempts[0], equipmentApprovalAttempts[0]]);
console.log("PASS explicit equipment and boarding consent survives driver confirmation restart");

for (const role of ["driver", "passenger"]) {
  await reset();
  const refusalAttempts = [];
  let arrivalVerified = false;
  const equipmentRefusal = async () => role === "driver"
    ? api.decideDriverBooking(owner, 21, "child_restraint_refusal", signal())
    : api.cancelPassengerBooking(owner, await api.preparePassengerCancellation(owner, 21, "confirmed", signal()),
      "child_restraint_missing", signal());
  globalThis.fetch = async (url, init) => {
    const address = new URL(url);
    assert.equal(address.origin, "https://booking.test");
    if (address.pathname.endsWith("/role")) return reply({ role });
    if (address.pathname.endsWith("/cancel-preview")) return reply({
      booking_status: "confirmed", consequence: "driver_departed", terms_key: terms, meeting_version: 4,
      child_restraint_refusal_available: role === "driver" && arrivalVerified,
      promised_child_restraint_refusal_available: role === "passenger" && arrivalVerified,
    });
    assert.equal(address.pathname, "/bookings/21/commands/v1/cancel");
    assert.equal(init.method, "POST");
    assert.deepEqual(JSON.parse(init.body), {
      reason: "child_restraint_missing", expected_meet_version: 4,
      ...(role === "passenger" && { expected_terms_key: terms }),
    });
    refusalAttempts.push([init.headers["Idempotency-Key"], init.body]);
    if (refusalAttempts.length === 1) throw new TypeError("response lost");
    return reply(role === "driver" ? row : { ...row, passenger_id: user.id });
  };
  await assert.rejects(equipmentRefusal(), { kind: "changed" });
  assert.equal(refusalAttempts.length, 0);
  arrivalVerified = true;
  await assert.rejects(equipmentRefusal(), { kind: "pending" });
  const repeatEquipmentRefusal = await fresh();
  await repeatEquipmentRefusal.initializeSessionStorage();
  const [savedEquipmentRefusal] = await repeatEquipmentRefusal.readDriverDecisions(owner);
  if (role === "driver") {
    assert.equal(await api.reserveDriverStageCommand(owner, 21, "boarded", "other-stage-hash", undefined), undefined);
  }
  const result = await repeatEquipmentRefusal.repeatDriverDecision(owner, savedEquipmentRefusal, signal());
  assert.equal(result.booking.status, "cancelled");
  assert.equal(result.promisedChildRestraintRefusal, role === "passenger" ? true : undefined);
  assert.deepEqual(refusalAttempts, [refusalAttempts[0], refusalAttempts[0]]);
  console.log("PASS " + role + " equipment refusal requires arrival and repeats the original meeting version");
}

await reset();
const conflictingEquipmentCommands = await Promise.all([
  api.reserveDriverDecision(owner, 21, "child_restraint_refusal", "decision-hash", undefined),
  api.reserveDriverStageCommand(owner, 21, "boarded", "stage-hash", undefined),
]);
assert.equal(conflictingEquipmentCommands.filter(Boolean).length, 1);
console.log("PASS concurrent tabs reserve only one of seat refusal and boarding");
