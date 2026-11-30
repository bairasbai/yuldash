import assert from "node:assert/strict";
import { build, transform } from "esbuild";
import { readFileSync } from "node:fs";
import { IDBFactory, IDBObjectStore } from "fake-indexeddb";
import { fileURLToPath } from "node:url";

globalThis.indexedDB = new IDBFactory();
const store = new Map();
globalThis.localStorage = {
  getItem: key => store.get(key) ?? null,
  setItem: (key, value) => store.set(key, String(value)),
  removeItem: key => store.delete(key),
};
const bundle = await build({
  stdin: {
    contents: `export * from './src/api/client'; export * from './src/api/driverRecordedAccept';
               export * from './src/utils/driverAcceptPending'; export * from './src/api/driverCurrentOrder';
               export * from './src/utils/serverTime';`,
    resolveDir: fileURLToPath(new URL("../", import.meta.url)),
    loader: "ts",
  },
  bundle: true, write: false, platform: "node", format: "esm", define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: "http://127.0.0.1:1" }) },
});
const bundleUrl = "data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64");
const api = await import(bundleUrl);
const token = (id, serial = 0) =>
  "header." + Buffer.from(JSON.stringify({ sub: String(id), serial })).toString("base64url") + ".sig";
const firstAccess = token(7);
const secondAccess = token(7, 1);
await api.setSession(firstAccess, "synthetic-refresh");
const owner = api.getAccountSession();
const input = {
  orderId: 42, deadline: "2026-11-29T19:00:21.654321", offerRevision: "c".repeat(64),
  attempt: "a05acd14-fc33-4ecf-a000-000000000042", writeProtocol: "v3", offerProof: "a".repeat(64),
};
const signal = new AbortController().signal;
const calls = [];
let reply;
globalThis.fetch = async (url, init) => {
  const wire = { url: new URL(url), ...init };
  assert.equal(wire.url.origin, "http://127.0.0.1:1");
  calls.push(wire);
  return reply(wire);
};
const json = (data, status = 200) => new Response(JSON.stringify(data), { status });
const submit = (pending = input) => api.acceptRecordedDriverTap(owner, pending, signal);
const release = () => api.releaseDriverAccept(owner.generation, input.attempt);
const read = () => api.readRecordedDriverAccept(owner, input, signal);
const order = { id: 42, driver_id: 7, role: "driver", status: "accepted" };
const expected = { offer_expires_at: input.deadline, offer_revision: input.offerRevision };

assert.deepEqual(await submit({ ...input, offerProof: undefined }), { outcome: "not-sent" });
assert.equal(calls.length, 0);
reply = () => json(order);
assert.deepEqual(await submit(), { outcome: "accepted", order });
assert.deepEqual(await submit({ ...input, offerRevision: "d".repeat(64) }), { outcome: "already-pending" });
assert.equal(calls.length, 1);
assert.equal(calls[0].url.pathname, "/instant/orders/42/accept/v3");
assert.equal(calls[0].redirect, "error");
assert.equal(calls[0].cache, "no-store");
assert.deepEqual(JSON.parse(calls[0].body), expected);
console.log("✓ Only an exact saved v3 binding can send; raw microseconds are preserved");

let refreshes = 0;
api.setRefreshHandler(async () => {
  refreshes++;
  return api.rotateSession(secondAccess, "rotated-refresh", owner.generation);
});
calls.length = 0;
for (const status of [401, 404, 500]) {
  reply = () => json({}, status);
  // Independent synthetic taps: the fixture retires the previous test's record.
  assert.equal(await release(), true);
  assert.deepEqual(await submit(), { outcome: "unknown" });
}
assert.equal(await release(), true);
reply = () => { throw new TypeError("lost response"); };
assert.deepEqual(await submit(), { outcome: "unknown" });
assert.equal(await release(), true);
reply = () => json({ ...order, driver_id: 8 });
assert.deepEqual(await submit(), { outcome: "unknown" });
assert.equal(await release(), true);
reply = () => json({ detail: { code: "taxi_offer_changed" } }, 409);
assert.deepEqual(await submit(), { outcome: "changed" });
assert.equal(refreshes, 0);
assert.equal(calls.length, 6);
assert.ok(calls.every(c => c.method === "POST" && c.url.pathname === "/instant/orders/42/accept/v3"));
assert.deepEqual(await api.readDriverAcceptPending(owner.generation), input);
console.log("✓ Lost response, old server and expired token never replay Accept or forget the saved binding");

calls.length = 0;
reply = w => w.headers.Authorization === `Bearer ${firstAccess}` ? json({}, 401) : json({ state: "committed" });
assert.equal(await read(), "committed");
assert.equal(refreshes, 1);
assert.equal(calls.length, 2);
for (const call of calls) {
  assert.equal(call.method, "GET");
  assert.equal(call.url.pathname, "/instant/driver/accept-status/v2");
  assert.deepEqual(Object.fromEntries(call.url.searchParams), { order_id: "42", ...expected });
  assert.equal(call.body, undefined);
}
for (const state of ["retired", "unknown", "assigned", "obsolete"]) {
  reply = () => json({ state });
  assert.equal(await read(), state === "retired" || state === "unknown" ? state : "unavailable");
}
console.log("✓ Only the exact read may refresh; legacy assignment and retirement-only responses are not evidence");

assert.equal(await release(), true);
calls.length = 0;
const secondTab = await import(bundleUrl + "#second-tab");
await secondTab.initializeSessionStorage();
assert.deepEqual(secondTab.getAccountSession(), owner);
const sameOfferNewTap = { ...input, attempt: "a05acd14-fc33-4ecf-a000-000000000043" };
let requestStarted, dropReply;
const started = new Promise(resolve => { requestStarted = resolve; });
reply = wire => {
  if (wire.method === "POST") {
    requestStarted();
    return new Promise((_, reject) => { dropReply = reject; });
  }
  return json({ state: "committed" });
};
const firstTap = submit();
const competingTap = secondTab.acceptRecordedDriverTap(owner, sameOfferNewTap, signal);
const loser = await Promise.race([firstTap, competingTap]);
assert.deepEqual(loser, { outcome: "already-pending" });
await started;
const reopened = await import(bundleUrl + "#reopened");
await reopened.initializeSessionStorage();
const pending = await reopened.readDriverAcceptPending(owner.generation);
assert.ok(pending.attempt === input.attempt || pending.attempt === sameOfferNewTap.attempt);
assert.equal(await reopened.readRecordedDriverAccept(owner, pending, signal), "committed");
assert.deepEqual(await reopened.acceptRecordedDriverTap(owner, pending, signal), { outcome: "already-pending" });
dropReply(new TypeError("response lost"));
const attempts = await Promise.all([firstTap, competingTap]);
assert.deepEqual(attempts.map(x => x.outcome).sort(), ["already-pending", "unknown"]);
assert.deepEqual(calls.map(x => x.method), ["POST", "GET"]);
assert.equal(await reopened.releaseDriverAccept(owner.generation, pending.attempt), true);
console.log("✓ Two independent module contexts plus reload share a single send; recovery is read-only");

assert.equal(await api.reserveDriverAccept(owner.generation, input), true);
calls.length = 0;
reply = wire => wire.url.pathname.endsWith("accept-status/v2") ? json({ state: "committed" }) : json({ order_id: null });
assert.equal(await api.recoverRecordedDriverAccept(owner, signal), "committed");
assert.deepEqual(await api.readDriverCurrentOrder(owner, signal), { state: "none" });
assert.equal(await api.readDriverAcceptPending(owner.generation), null);
assert.deepEqual(calls.map(x => x.url.pathname), ["/instant/driver/accept-status/v2", "/instant/driver/current-order"]);
assert.ok(calls.every(x => x.method === "GET"));
console.log("✓ Finished Accept evidence clears the old intent without opening the ended ride");

assert.equal(await api.reserveDriverAccept(owner.generation, input), true);
for (const response of [json({ state: "unknown" }), json({}, 404)]) {
  reply = wire => wire.url.pathname.endsWith("accept-status/v2") ? response : json({ order_id: null });
  const state = await api.recoverRecordedDriverAccept(owner, signal);
  assert.equal(state, response.ok ? "unknown" : "unavailable");
  assert.deepEqual(await api.readDriverCurrentOrder(owner, signal), { state: "none" });
  assert.deepEqual(await api.readDriverAcceptPending(owner.generation), input);
}
const next = { ...input, orderId: 43, attempt: "a05acd14-fc33-4ecf-a000-000000000099" };
reply = async wire => {
  if (wire.url.pathname.endsWith("accept-status/v2")) {
    assert.equal(await release(), true);
    assert.equal(await api.reserveDriverAccept(owner.generation, next), true);
    return json({ state: "retired" });
  }
  if (wire.url.pathname.endsWith("current-order")) return json({ order_id: 43 });
  assert.equal(wire.url.pathname, "/instant/orders/43");
  return json({ ...order, id: 43, status: "onboard" });
};
assert.equal(await api.recoverRecordedDriverAccept(owner, signal), "retired");
assert.deepEqual(await api.readDriverCurrentOrder(owner, signal), {
  state: "active", order: { ...order, id: 43, status: "onboard" },
});
assert.deepEqual(await api.readDriverAcceptPending(owner.generation), next);
console.log("✓ Unknown stays pending, and late terminal evidence cannot clear the newer attempt or redirect to the old order");

calls.length = 0;
let finishOldStatus, oldStatusStarted;
const oldStatusRequested = new Promise(resolve => { oldStatusStarted = resolve; });
reply = wire => {
  if (wire.url.pathname.endsWith("accept-status/v2")) {
    oldStatusStarted();
    return new Promise(resolve => { finishOldStatus = resolve; });
  }
  if (wire.url.pathname.endsWith("current-order")) return json({ order_id: 44 });
  assert.equal(wire.url.pathname, "/instant/orders/44");
  return json({ ...order, id: 44, status: "arriving" });
};
const blockedRecovery = api.recoverRecordedDriverAccept(owner, signal);
await oldStatusRequested;
assert.deepEqual(await api.readDriverCurrentOrder(owner, signal), {
  state: "active", order: { ...order, id: 44, status: "arriving" },
});
await api.setSession(token(8), "new-account-refresh");
const newOwner = api.getAccountSession();
const newPending = { ...next, orderId: 45, attempt: "a05acd14-fc33-4ecf-a000-000000000098" };
assert.equal(await api.reserveDriverAccept(newOwner.generation, newPending), true);
finishOldStatus(json({ state: "retired" }));
assert.equal(await blockedRecovery, "session-changed");
assert.deepEqual(await api.readDriverAcceptPending(newOwner.generation), newPending);
assert.ok(calls.every(x => x.method === "GET"));
console.log("✓ Active trip reads finish while old evidence hangs; late replies leave the new account intact");

calls.length = 0;
reply = async () => {
  await api.setSession(token(9), "third-account-refresh");
  return json({ state: "committed" });
};
assert.equal(await api.readRecordedDriverAccept(newOwner, newPending, signal), "session-changed");
assert.deepEqual(await api.acceptRecordedDriverTap(newOwner, newPending, signal), { outcome: "session-changed" });
assert.equal(calls.length, 1);
console.log("✓ Late evidence from the previous account is discarded and cannot cause a write");

// A valid refresh outlives the access token in a reopened dashboard.
for (const expiredPath of ["/instant/driver/current-order", "/instant/orders/42"]) {
  const expired = token(17, 1);
  const rotated = token(17, 2);
  await api.setSession(expired, "reopened-refresh");
  const reopenedOwner = api.getAccountSession();
  const refreshedOrder = { ...order, driver_id: 17, status: "onboard" };
  let refreshCount = 0;
  api.setRefreshHandler(async () => {
    refreshCount++;
    return api.rotateSession(rotated, "next-reopened-refresh", reopenedOwner.generation);
  });
  calls.length = 0;
  reply = wire => {
    const p = wire.url.pathname;
    if (p === expiredPath && wire.headers.Authorization === `Bearer ${expired}`) return json({}, 401);
    if (p === "/instant/driver/current-order") return json({ order_id: 42 });
    assert.equal(p, "/instant/orders/42");
    return json(refreshedOrder);
  };
  assert.deepEqual(await api.readDriverCurrentOrder(reopenedOwner, signal),
    { state: "active", order: refreshedOrder }, `recover after 401 on ${expiredPath}`);
  assert.equal(refreshCount, 1);
  assert.equal(calls.length, 3);
  assert.ok(calls.every(x => x.method === "GET" && x.redirect === "error" && x.cache === "no-store"));
  assert.deepEqual(calls.filter(x => x.url.pathname === expiredPath).map(x => x.headers.Authorization),
    [`Bearer ${expired}`, `Bearer ${rotated}`]);
}

await api.setSession(token(17), "old-login-refresh");
const oldLogin = api.getAccountSession();
api.setRefreshHandler(async () => {
  await api.setSession(token(18), "different-login-refresh");
  return true;
});
calls.length = 0;
reply = () => json({}, 401);
assert.deepEqual(await api.readDriverCurrentOrder(oldLogin, signal), { state: "session-changed" });
assert.deepEqual(calls.map(x => [x.method, x.url.pathname, x.headers.Authorization]),
  [["GET", "/instant/driver/current-order", `Bearer ${token(17)}`]]);
console.log("✓ Current trip reads refresh once on 401 without using a different login or repeating Accept");

await api.setSession(token(17), "retire-test-refresh");
const retireOwner = api.getAccountSession();
const expiring = { ...input, deadline: "2026-11-29T10:00:21.654321" };
const freshOffer = { ...expiring, orderId: 46, attempt: "a05acd14-fc33-4ecf-a000-000000000046",
  deadline: "2026-11-29T11:00:21.654321" };
const deadlineMs = Date.parse(expiring.deadline + "Z");
const clock = Date.now;
const pendingRetirement = () => api.retireExpiredRecordedDriverAccept(retireOwner, expiring, signal);
const readPending = () => api.readDriverAcceptPending(retireOwner.generation);
try {
  let retireRefreshes = 0;
  api.setRefreshHandler(async () => { retireRefreshes++; return false; });
  assert.equal(await api.reserveDriverAccept(retireOwner.generation, expiring), true);
  let serverNow = deadlineMs + 12_000;
  reply = () => json({ state: serverNow > deadlineMs ? "retired" : "unknown" });
  // Phone reports one minute earlier than the service: the legitimate recovery reaches it.
  Date.now = () => serverNow - 60_000;
  calls.length = 0;
  assert.equal(await pendingRetirement(), "retired", "phone clock must not veto an expired server offer");
  assert.equal(calls.length, 1);
  assert.deepEqual(await readPending(), null);

  // Phone reports one minute later: server still considers the offer live.
  assert.equal(await api.reserveDriverAccept(retireOwner.generation, expiring), true);
  serverNow = deadlineMs - 12_000;
  Date.now = () => serverNow + 60_000;
  assert.equal(await pendingRetirement(), "unknown");
  assert.equal(calls.length, 2);
  assert.ok(calls.every(x => x.method === "POST" && x.url.pathname === "/instant/orders/42/accept-retirement/v3"));
  assert.deepEqual(await readPending(), expiring);
  calls.length = 0;
  Date.now = () => deadlineMs + 13 * 3600_000;
  assert.equal(await api.retireExpiredRecordedDriverAccept(retireOwner, freshOffer, signal), "not-sent");
  assert.equal(calls.length, 0);
  for (const response of [json({}, 401), json({}, 404), json({ state: "unknown" }), json({ state: "assigned" })]) {
    reply = () => response.clone();
    assert.equal(await pendingRetirement(), response.ok && (await response.clone().json()).state === "unknown" ? "unknown" : "unavailable");
    assert.deepEqual(await readPending(), expiring);
  }
  reply = () => { throw new TypeError("reply lost"); };
  assert.equal(await pendingRetirement(), "unavailable");
  assert.deepEqual(await readPending(), expiring);
  reply = () => json({ state: "retired" });
  assert.equal(await pendingRetirement(), "retired");
  assert.equal(await readPending(), null);
  assert.equal(retireRefreshes, 0);
  assert.equal(calls.length, 6);
  for (const wire of calls) {
    assert.equal(wire.method, "POST");
    assert.equal(wire.url.pathname, "/instant/orders/42/accept-retirement/v3");
    assert.equal(wire.redirect, "error");
    assert.deepEqual(JSON.parse(wire.body), {
      offer_expires_at: expiring.deadline, offer_revision: expiring.offerRevision, offer_proof: expiring.offerProof,
    });
  }

  Date.now = () => deadlineMs + 25 * 3600_000;
  assert.equal(await api.reserveDriverAccept(retireOwner.generation, expiring), true);
  reply = () => json({ state: "obsolete" });
  assert.equal(await pendingRetirement(), "obsolete");
  assert.equal(await readPending(), null);
  assert.equal(await api.reserveDriverAccept(retireOwner.generation, freshOffer), true);
  assert.deepEqual(await readPending(), freshOffer);
  assert.equal(await api.releaseDriverAccept(retireOwner.generation, freshOffer.attempt), true);

  assert.equal(await api.reserveDriverAccept(retireOwner.generation, expiring), true);
  reply = async () => {
    assert.equal(await api.releaseDriverAccept(retireOwner.generation, expiring.attempt), true);
    assert.equal(await api.reserveDriverAccept(retireOwner.generation, freshOffer), true);
    return json({ state: "committed" });
  };
  assert.equal(await pendingRetirement(), "committed");
  assert.deepEqual(await readPending(), freshOffer);
} finally {
  Date.now = clock;
}
console.log("✓ Explicit expired-offer retirement is exact, rollback-safe, and never resolves a newer pending tap");

const resolve = () => api.resolvePreviousDriverAccept(retireOwner, signal);
const wires = () => calls.map(wire => [wire.method, wire.url.pathname]);
const readPath = ["GET", "/instant/driver/accept-status/v2"];
const retirePath = ["POST", "/instant/orders/42/accept-retirement/v3"];
assert.equal(await api.releaseDriverAccept(retireOwner.generation, freshOffer.attempt), true);
calls.length = 0;
assert.equal(await resolve(), "none");
assert.deepEqual(wires(), []);

assert.equal(await api.reserveDriverAccept(retireOwner.generation, expiring), true);
reply = () => json({ state: "unknown" });
assert.equal(await api.recoverRecordedDriverAccept(retireOwner, signal), "unknown");
assert.deepEqual(wires(), [readPath], "opening the screen must never retire an offer");
assert.deepEqual(await readPending(), expiring);

calls.length = 0;
reply = () => json({}, 503);
assert.equal(await resolve(), "unavailable");
assert.deepEqual(wires(), [readPath], "a failed read does not authorize retirement");
assert.deepEqual(await readPending(), expiring);

calls.length = 0;
reply = () => json({ state: "committed" });
assert.equal(await resolve(), "committed");
assert.deepEqual(wires(), [readPath], "confirmed outcome needs no retirement");
assert.equal(await readPending(), null);

calls.length = 0;
assert.equal(await api.reserveDriverAccept(retireOwner.generation, expiring), true);
reply = wire => json({ state: wire.method === "GET" ? "unknown" : "obsolete" });
assert.equal(await resolve(), "obsolete");
assert.deepEqual(wires(), [readPath, retirePath]);
assert.equal(await readPending(), null);
assert.equal(await api.reserveDriverAccept(retireOwner.generation, freshOffer), true);
assert.equal(await api.releaseDriverAccept(retireOwner.generation, freshOffer.attempt), true);

calls.length = 0;
assert.equal(await api.reserveDriverAccept(retireOwner.generation, expiring), true);
reply = async () => {
  assert.equal(await api.releaseDriverAccept(retireOwner.generation, expiring.attempt), true);
  assert.equal(await api.reserveDriverAccept(retireOwner.generation, freshOffer), true);
  return json({ state: "unknown" });
};
assert.equal(await resolve(), "not-sent");
assert.deepEqual(wires(), [readPath], "a different saved tap cannot be retired by an old status read");
assert.deepEqual(await readPending(), freshOffer);
console.log("✓ Explicit recovery checks the original attempt before any retirement and never replays Accept");

assert.equal(await api.releaseDriverAccept(retireOwner.generation, freshOffer.attempt), true);
const get = IDBObjectStore.prototype.get;
const pendingKey = "taxi-driver-accept-pending";
const failPendingReadsFrom = async (first, last, action) => {
  let reads = 0;
  IDBObjectStore.prototype.get = function (key) {
    if (key === pendingKey && ++reads >= first && reads <= last) throw new Error("synthetic IndexedDB read failure");
    return get.call(this, key);
  };
  try {
    return await action();
  } finally {
    IDBObjectStore.prototype.get = get;
  }
};
const tap = binding => api.acceptRecordedDriverTap(retireOwner, binding, signal);
calls.length = 0;
reply = () => { throw new Error("unexpected wire"); };
assert.deepEqual(await failPendingReadsFrom(2, 2, () => tap(expiring)), { outcome: "not-sent" });
assert.deepEqual(wires(), [], "failed preflight must not contact the server");
assert.equal(await readPending(), null, "a known-unsent tap must not block a later offer");
reply = () => json({ ...order, id: freshOffer.orderId, driver_id: retireOwner.userId });
assert.equal((await tap(freshOffer)).outcome, "accepted");
assert.deepEqual(wires(), [["POST", "/instant/orders/46/accept/v3"]]);
assert.equal(await api.releaseDriverAccept(retireOwner.generation, freshOffer.attempt), true);

calls.length = 0;
assert.deepEqual(await failPendingReadsFrom(2, Infinity, () => tap(expiring)), { outcome: "not-sent" });
assert.deepEqual(wires(), []);
assert.deepEqual(await readPending(), expiring, "failed cleanup leaves the exact record available for recovery");
assert.equal(await api.releaseDriverAccept(retireOwner.generation, expiring.attempt), true);

reply = () => { throw new TypeError("response lost after request"); };
assert.deepEqual(await tap(expiring), { outcome: "unknown" });
assert.deepEqual(wires(), [["POST", "/instant/orders/42/accept/v3"]]);
assert.deepEqual(await readPending(), expiring, "an ambiguous send still needs server evidence");
assert.deepEqual(await tap(freshOffer), { outcome: "already-pending" });
assert.equal(calls.length, 1);
console.log("✓ Known-unsent cleanup is distinct from a lost Accept reply and persistent storage failure");

const displayed = { id: input.orderId, offer_expires_at: input.deadline,
  accept_offer_revision: input.offerRevision, accept_offer_proof: input.offerProof };
const productionBinding = api.bindShownDriverAccept(displayed);
assert.ok(api.validDriverAcceptPending(productionBinding));
assert.deepEqual({ ...productionBinding, attempt: input.attempt }, input);
assert.notEqual(api.bindShownDriverAccept(displayed).attempt, productionBinding.attempt);
assert.equal(api.bindShownDriverAccept({ ...displayed, accept_offer_proof: undefined }), null);
console.log("✓ The driver screen adapter binds the server proof and raw displayed deadline before a tap");

// Exercise the callbacks rendered by the driver screen with the real transport and
// shared pending-attempt store. Fetch is synthetic: no browser/server is opened.
const screen = readFileSync(new URL("../src/screens/InstantDriverTripScreen.tsx", import.meta.url), "utf8");
const screenActions = screen.match(/  (async function accept\(\):[\s\S]*?)\n  \/\*\*/)?.[1];
const exactKey = screen.match(/^function driverOfferCardKey[\s\S]+?^}/m)?.[0];
const dismiss = screen.match(/^  function dismissExpiredOffer[\s\S]+?^  }/m)?.[0];
assert.ok(screenActions && exactKey && dismiss, "driver screen must bind actions to the displayed offer");
const { code: callbacks } = await transform(
  [exactKey, dismiss, screenActions, "return { accept, checkPreviousAccept };"].join("\n"),
  { loader: "ts", target: "node22" },
);

await api.setSession(token(7), "screen-revision-synthetic-refresh");
const screenOwner = api.getAccountSession();
const sameDeadline = new Date(Date.now() + 120_000).toISOString().replace(/Z$/, "");
const offerA = { ...displayed, offer_expires_at: sameDeadline, payment_method: "cash" };
const offerB = { ...offerA, accept_offer_revision: "d".repeat(64),
  accept_offer_proof: "b".repeat(64), payment_method: "sbp" };
const lifecycle = { current: new AbortController() };
const ready = { current: true };
const inflight = { current: false };
let currentOffer = offerA;
let checkRequired = false;
let currentTrip = null;
const lookupCalls = [];
const renderActions = () => {
  const inputs = {
    ...api, offer: currentOffer, offerReady: ready, acceptInFlight: inflight, needsAcceptCheck: checkRequired,
    lastSkipped: { current: null }, skipInFlight: { current: new Set() },
    skipLifecycle: lifecycle, appText: ru => ru, evidenceRead: { current: null },
    setAcceptNote: () => {}, setAccepting: () => {}, setEndedNote: () => {},
    setCurrentActive: found => { currentTrip = found; },
    setOffer: update => { currentOffer = update(currentOffer); },
    setNeedsAcceptCheck: value => { checkRequired = value; },
    lookupAssignment: (id, quiet, options) => {
      // The screen owns the visual transition; use the actual separate current-order transport.
      const completion = api.readDriverCurrentOrder(screenOwner, lifecycle.current.signal);
      lookupCalls.push({ id, quiet, options, completion });
      void completion.then(found => { if (!quiet) ready.current = found.state === "none"; });
      return completion;
    },
  };
  return new Function(...Object.keys(inputs), callbacks)(...Object.values(inputs));
};
const acceptPath = ["POST", "/instant/orders/42/accept/v3"];
const currentPath = ["GET", "/instant/driver/current-order"];
calls.length = 0;
reply = () => json({ detail: { code: "taxi_offer_changed" } }, 409);
assert.equal(await renderActions().accept(), "closed");
const storedA = await api.readDriverAcceptPending(screenOwner.generation);
assert.equal(storedA.offerRevision, offerA.accept_offer_revision);
assert.equal(storedA.deadline, sameDeadline);
assert.ok(checkRequired);
assert.deepEqual(wires(), [acceptPath]);
assert.equal(currentOffer, null, "only the stale displayed offer closes after the typed conflict");

// Poll has now rendered B with the same server deadline and different payment.
currentOffer = offerB;
assert.equal(await renderActions().accept(), "retry");
assert.deepEqual(wires(), [acceptPath], "wait for exact server evidence, not a new Accept");
for (const retirement of ["unknown", "retired"]) {
  calls.length = 0;
  let answerCurrent;
  const delayedCurrent = new Promise(resolve => { answerCurrent = resolve; });
  reply = wire => {
    if (wire.url.pathname === retirePath[1]) return json({ state: retirement });
    if (wire.url.pathname === currentPath[1]) return delayedCurrent;
    if (wire.url.pathname === acceptPath[1]) return json(order);
    assert.equal(wire.url.pathname, readPath[1]);
    return json({ state: "unknown" });
  };
  assert.ok(api.serverMs(sameDeadline) > Date.now(), "B must still be within the original decision window");
  await renderActions().checkPreviousAccept();
  const lookup = lookupCalls.at(-1);
  if (retirement === "retired") {
    assert.equal(await renderActions().accept(), "retry", "must wait for a fresh no-assignment result even after retirement");
    assert.equal(ready.current, false);
    assert.equal(lookup.quiet, false);
    assert.deepEqual(lookup.options, { preserveOffer: true });
  } else {
    assert.equal(lookup.quiet, true);
  }
  answerCurrent(json({ order_id: null }));
  assert.deepEqual(await lookup.completion, { state: "none" });
  assert.deepEqual(wires(), [readPath, retirePath, currentPath]);
  assert.deepEqual(JSON.parse(calls[1].body), {
    offer_expires_at: sameDeadline, offer_revision: offerA.accept_offer_revision, offer_proof: offerA.accept_offer_proof,
  });
  assert.equal(currentOffer, offerB, "recovery is not a decision on the replacement offer");
  assert.equal(currentTrip, null);
  assert.deepEqual(await api.readDriverAcceptPending(screenOwner.generation), retirement === "retired" ? null : storedA);
  assert.equal(Boolean(checkRequired), retirement !== "retired");
  if (retirement === "unknown") {
    assert.ok(checkRequired, "older server may leave the original attempt unresolved");
    assert.equal(await renderActions().accept(), "retry");
    assert.deepEqual(wires(), [readPath, retirePath, currentPath]);
  }
}

calls.length = 0;
reply = () => json(order);
assert.equal(await renderActions().accept(), "accepted");
assert.deepEqual(wires(), [acceptPath], "only the driver's fresh explicit tap may send Accept B");
assert.deepEqual(JSON.parse(calls[0].body), {
  offer_expires_at: sameDeadline, offer_revision: offerB.accept_offer_revision,
});
assert.deepEqual(currentTrip, order);
assert.equal(await api.readDriverAcceptPending(screenOwner.generation), null);
console.log("✓ Driver screen: typed conflict plus exact retirement enables explicit Accept on revised payment terms before the shared deadline");

// Paired control on a separate offer: success reached the service but its reply
// was lost. Consult committed evidence and read the assignment, not retire it.
currentTrip = null;
currentOffer = { ...offerB, id: 47, accept_offer_revision: "e".repeat(64) };
const committedOrder = { ...order, id: 47 };
const committedPath = ["POST", "/instant/orders/47/accept/v3"];
calls.length = 0;
reply = () => { throw new TypeError("synthetic lost Accept response"); };
assert.equal(await renderActions().accept(), "retry");
assert.ok(checkRequired);
assert.deepEqual(wires(), [committedPath]);
reply = wire => {
  if (wire.url.pathname === readPath[1]) return json({ state: "committed" });
  if (wire.url.pathname === currentPath[1]) return json({ order_id: committedOrder.id });
  assert.equal(wire.url.pathname, "/instant/orders/47");
  return json(committedOrder);
};
await renderActions().checkPreviousAccept();
const recovered = lookupCalls.at(-1);
assert.equal(recovered.quiet, false);
assert.equal(ready.current, false, "require current assignment before unlocking new offers");
assert.deepEqual(await recovered.completion, { state: "active", order: committedOrder });
assert.deepEqual(wires(), [committedPath, readPath, currentPath, ["GET", "/instant/orders/47"]]);
assert.equal(await api.readDriverAcceptPending(screenOwner.generation), null);
console.log("✓ Driver screen: lost Accept records recover the current assignment with reads only");
