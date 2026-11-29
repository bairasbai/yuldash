import assert from "node:assert/strict";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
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
    contents: "export * from './src/api/client'; export * from './src/api/driverSkipOffer'; export * from './src/utils/driverAcceptPending';",
    resolveDir: fileURLToPath(new URL("../", import.meta.url)),
    loader: "ts",
  },
  bundle: true, write: false, platform: "node", format: "esm", define: { "import.meta.env": "{}" },
});
const api = await import("data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64"));
const token = id => "header." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".sig";
await api.setSession(token(7), "synthetic-refresh");
const owner = api.getAccountSession();
assert.equal(owner.userId, 7);
const signal = new AbortController().signal;
const deadline = "2026-11-29T19:00:21.654321";
const revision = "c".repeat(64);
const a = { id: 42, offer_expires_at: deadline, accept_offer_revision: revision };
const b = { ...a, accept_offer_revision: "d".repeat(64) };
assert.notDeepEqual(api.shownDriverOfferIdentity(a), api.shownDriverOfferIdentity(b));
const receipt = ["1795979421", "a".repeat(64), "b".repeat(64)].join(".");
const confirmation = { order_id: 42, released: true, feedback_receipt: receipt };
const response = (data, status = 200) => new Response(JSON.stringify(data), { status });
const calls = [];
let reply;
let refreshes = 0;
api.setRefreshHandler(async () => { refreshes++; return true; });
globalThis.fetch = async (url, init) => {
  const wire = { pathname: new URL(url).pathname, ...init };
  calls.push(wire);
  return reply(wire);
};

reply = () => response(confirmation);
const skip = await api.skipShownDriverOffer(owner, a, signal);
assert.deepEqual(skip, { outcome: "released", feedback: { receipt, orderId: 42 } });
assert.equal(calls[0].pathname, "/instant/orders/42/decline/v3");
assert.equal(calls[0].method, "POST");
assert.equal(calls[0].redirect, "error");
assert.deepEqual(JSON.parse(calls[0].body), { offer_expires_at: deadline, offer_revision: revision });
reply = () => new Response(null, { status: 204 });
assert.equal(await api.sendDriverSkipFeedback(owner, skip.feedback, "cheap", signal), "submitted");
assert.equal(calls[1].pathname, "/instant/orders/42/decline-feedback/v1");
assert.deepEqual(JSON.parse(calls[1].body), { receipt, reason: "cheap" });
console.log("✓ Skip is bound to exact displayed terms; optional feedback uses its own endpoint");

calls.length = 0;
for (const status of [401, 404, 500]) {
  reply = () => response({}, status);
  assert.deepEqual(await api.skipShownDriverOffer(owner, a, signal), { outcome: "unknown" });
}
reply = () => { throw new TypeError("synthetic unavailable"); };
assert.deepEqual(await api.skipShownDriverOffer(owner, a, signal), { outcome: "unknown" });
assert.equal(calls.length, 4);
assert.ok(calls.every(call => call.pathname === "/instant/orders/42/decline/v3"));
assert.equal(refreshes, 0);
console.log("✓ No replay, automatic refresh or legacy fallback even when a response is lost");

calls.length = 0;
for (const payload of [{ ...confirmation, order_id: 43 }, { ...confirmation, feedback_receipt: undefined }, { ...confirmation, released: false }]) {
  reply = () => response(payload);
  assert.deepEqual(await api.skipShownDriverOffer(owner, a, signal), { outcome: "unknown" });
}
reply = () => response({ detail: { code: "taxi_offer_changed", ru: "Изменился", ba: "Үҙгәрҙе" } }, 409);
assert.deepEqual(await api.skipShownDriverOffer(owner, a, signal), { outcome: "changed" });
assert.equal(calls.length, 4);
console.log("✓ Only the matching server acknowledgement opens the optional feedback path");

calls.length = 0;
assert.deepEqual(await api.skipShownDriverOffer(owner, { ...a, accept_offer_revision: undefined }, signal), { outcome: "not-sent" });
assert.equal(await api.sendDriverSkipFeedback(owner, { orderId: 42, receipt: "short" }, "far", signal), "not-sent");
const aborted = new AbortController();
aborted.abort();
assert.deepEqual(await api.skipShownDriverOffer(owner, a, aborted.signal), { outcome: "session-changed" });
assert.equal(calls.length, 0);
reply = async () => {
  await api.setSession(token(8), "different-refresh");
  return response(confirmation);
};
assert.deepEqual(await api.skipShownDriverOffer(owner, a, signal), { outcome: "session-changed" });
assert.equal(await api.sendDriverSkipFeedback(owner, skip.feedback, "far", signal), "session-changed");
assert.equal(calls.length, 1);
console.log("✓ Missing identity and logout send nothing; late previous-account confirmation is discarded");

// Use the actual callbacks from the waiting screen rather than a second implementation.
const { readFileSync } = await import("node:fs");
const { transform } = await import("esbuild");
const screen = readFileSync(new URL("../src/screens/InstantDriverTripScreen.tsx", import.meta.url), "utf8");
const screenHandlers = screen.match(/  (async function skip\(\) \{[\s\S]*?\n  \})\n\n  (async function sendWhy[^\n]+\n[\s\S]*?\n  \})/)?.slice(1);
assert.ok(screenHandlers);
const { code: handlers } = await transform(screenHandlers.join("\n") + "\nreturn { skip, sendWhy };", {
  loader: "ts", target: "node22",
});
const screenOffer = { id: 42, offer_expires_at: "2099-11-29T10:11:02.123456", accept_offer_revision: "a".repeat(64) };
const screenReceipt = { orderId: 42, receipt: "fixture-opaque-token" };
function screenFixture(useRealTransport = false, needsAcceptCheck = false) {
  const login = { generation: "alpha", userId: 7 };
  let current = login, askWhy = null, note = null, checkAccept = false;
  const calls = [], waiters = [];
  const runRef = { current: null };
  const inFlight = { current: new Set() };
  const latest = { current: null };
  const skips = { current: new AbortController() };
  let shown = screenOffer;
  const dismiss = bound => { if (JSON.stringify(shown) === bound) shown = null; };
  const factory = new Function("offer", "offerReady", "acceptInFlight", "needsAcceptCheck", "serverMs", "getAccountSession", "isAccountSession",
    "skipLifecycle", "lastSkipped", "skipInFlight", "latestSkip", "driverOfferCardKey", "dismissExpiredOffer", "setAcceptNote", "setAskWhy",
    "skipShownDriverOffer", "askWhy", "sendDriverSkipFeedback", "declineOrder", "setOffer", "shownDriverOfferIdentity", "appText", "setSkipIssue", "setNeedsAcceptCheck", handlers);
  const bind = (offer = screenOffer) => factory(offer, { current: true }, { current: false }, needsAcceptCheck, () => Date.now() + 60000,
    () => current, owner => current === owner, skips, runRef, inFlight, latest, JSON.stringify, dismiss,
    v => { note = v; }, v => { askWhy = v; },
    (session, input) => {
      calls.push(["skip", session, input]);
      return useRealTransport ? api.skipShownDriverOffer(api.getAccountSession(), input, signal)
        : new Promise(resolve => waiters.push(resolve));
    },
    askWhy, (owner, result, reason) => { calls.push(["feedback", owner, result, reason]); },
    (...args) => { calls.push(["legacy", ...args]); }, v => { shown = v; }, api.shownDriverOfferIdentity, (...langs) => langs, v => { note = v; }, value => { checkAccept = value; });
  return { bind, calls, waiters, checkAccept: () => checkAccept, panel: () => askWhy, offer: () => shown, note: () => note, suppressed: () => runRef.current, show: v => { shown = v; },
    switchLogin: () => { current = { ...login, generation: "beta" }; }, dispose: () => skips.current.abort() };
}
{
  const f = screenFixture();
  const first = f.bind().skip();
  assert.equal(f.calls[0]?.[0], "skip", "screen sends the signed snapshot instead of an ID-only decline");
  await f.bind().skip();
  assert.equal(f.calls.length, 1);
  assert.equal(f.panel(), null);
  const second = { ...screenOffer, accept_offer_revision: "b".repeat(64) };
  f.show(second);
  const later = f.bind(second).skip();
  f.waiters[0]({ outcome: "released", feedback: screenReceipt });
  await first;
  assert.equal(f.panel(), null, "an older response cannot open feedback for a newer choice");
  f.waiters[1]({ outcome: "released", feedback: screenReceipt });
  await later;
  assert.equal(f.panel()?.feedback, screenReceipt);
  await f.bind(second).sendWhy("busy");
  assert.deepEqual(f.calls.map(c => c[0]), ["skip", "skip", "feedback"]);
  assert.equal(f.calls.at(-1)[2], screenReceipt);
}
for (const outcome of ["changed", "unknown", "not-sent"]) {
  const f = screenFixture();
  const pending = f.bind().skip();
  const newer = { ...screenOffer, accept_offer_revision: "b".repeat(64) };
  f.show(newer);
  f.waiters[0]({ outcome });
  await pending;
  assert.equal(f.offer(), newer);
  assert.equal(f.panel(), null);
  assert.equal(f.calls.length, 1);
}
for (const end of ["switchLogin", "dispose"]) {
  const f = screenFixture();
  const pending = f.bind().skip();
  f[end]();
  f.waiters[0]({ outcome: "released", feedback: screenReceipt });
  await pending;
  assert.equal(f.panel(), null);
}
console.log("✓ Waiting-screen Skip binds the shown offer, drops late feedback and never sends a second decline");

{
  const f = screenFixture(true);
  const noRevision = { ...screenOffer, accept_offer_revision: undefined };
  f.show(noRevision);
  calls.length = 0;
  await f.bind(noRevision).skip();
  assert.equal(f.offer(), noRevision, "a definite no-send must keep the displayed offer");
  assert.equal(f.suppressed(), null);
  assert.equal(f.panel(), null);
  assert.equal(f.calls.length, 0);
  assert.equal(calls.length, 0);
  assert.equal(f.note()?.key, JSON.stringify(noRevision));
  assert.equal(f.note()?.text.length, 2);
  assert.ok(f.note().text.every(x => typeof x === "string" && x.length > 10));
}
for (const [outcome, suppressed] of [["not-sent", false], ["unknown", true]]) {
  const f = screenFixture();
  const pending = f.bind().skip();
  f.waiters[0]({ outcome });
  await pending;
  assert.equal(f.suppressed() === JSON.stringify(screenOffer), suppressed);
  assert.equal(f.panel(), null);
  assert.equal(f.calls.length, 1);
}
console.log("✓ Malformed offer remains visible with a bilingual explanation; ambiguous Skip is never replayed");
assert.match(screen, /skipIssue\?\.key === driverOfferCardKey\(offer\) \? skipIssue\.text/);

const waitingForAccept = screenFixture(false, JSON.stringify(screenOffer));
await waitingForAccept.bind().skip();
assert.deepEqual(waitingForAccept.calls, [], "unresolved Accept blocks the same screen from skipping");

// A reopened tab can be ready for offers while its Accept-status GET is hung.
const otherTab = await import("data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64") + "#reopened");
const current = api.getAccountSession();
await otherTab.initializeSessionStorage();
const reopened = otherTab.getAccountSession();
assert.deepEqual(reopened, current);
const pending = {
  attempt: "a05acd14-fc33-4ecf-a000-000000000042", orderId: a.id, deadline,
  offerRevision: revision, offerProof: "e".repeat(64), writeProtocol: "v3",
};
assert.equal(await api.reserveDriverAccept(current.generation, pending), true);
calls.length = 0;
reply = () => response(confirmation);
assert.deepEqual(await otherTab.skipShownDriverOffer(reopened, a, signal), { outcome: "accept-pending" });
assert.equal(calls.length, 0, "already-saved Accept must block Skip for the same exact offer");
assert.deepEqual(await otherTab.readDriverAcceptPending(reopened.generation), pending);
assert.equal((await otherTab.skipShownDriverOffer(reopened, b, signal)).outcome, "released");
assert.equal(calls.length, 1);
assert.equal(JSON.parse(calls[0].body).offer_revision, b.accept_offer_revision);
console.log("✓ A reopened tab blocks Skip for the saved Accept only, not a revised offer with the same ID");

const pendingScreen = screenFixture();
const blockedSkip = pendingScreen.bind().skip();
pendingScreen.waiters[0]({ outcome: "accept-pending" });
await blockedSkip;
assert.equal(pendingScreen.offer(), screenOffer);
assert.equal(pendingScreen.suppressed(), null);
assert.equal(pendingScreen.checkAccept(), JSON.stringify(screenOffer));
assert.equal(pendingScreen.panel(), null);
console.log("✓ A blocked Skip keeps the card and switches its action to checking the previous Accept");

// Retaining the check for A must not block Skip on a same-ID fresh revision B.
const savedAKey = JSON.stringify(screenOffer);
const revisedB = { ...screenOffer, accept_offer_revision: "b".repeat(64) };
const revisedScreen = screenFixture(false, savedAKey);
await revisedScreen.bind().skip();
assert.deepEqual(revisedScreen.calls, []);
revisedScreen.show(revisedB);
const skipB = revisedScreen.bind(revisedB).skip();
assert.equal(revisedScreen.calls.length, 1, "a new screen card may be skipped while A still needs verification");
assert.deepEqual(revisedScreen.calls[0].at(-1), revisedB);
revisedScreen.waiters[0]({ outcome: "released", feedback: screenReceipt });
await skipB;
assert.equal(revisedScreen.offer(), null);
assert.equal(revisedScreen.panel()?.feedback, screenReceipt);
console.log("✓ Screen keeps the old Accept check but sends exactly one Skip for the fresh revision");
assert.match(screen, /blockSkip=\{needsAcceptCheck === driverOfferCardKey\(offer\)\}/);
assert.match(screen, /onClick=\{skipOnce\} disabled=\{accepting \|\| blockSkip \|\| !canAccept\}/);
