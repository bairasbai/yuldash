import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { transform } from "esbuild";

const root = new URL("../..", import.meta.url);
const source = readFileSync(process.env.TAXI_TEST_SCREEN ?? new URL("webapp/src/screens/InstantDriverTripScreen.tsx", root), "utf8");
const section = source.match(/const lookupAssignment = useCallback\(([\s\S]+?), \[setCurrentActive\]\);/)?.[1];
assert.ok(section, "dashboard must run a server lookup, even without a saved trip");
const { code } = await transform("return " + section, { loader: "ts", target: "node22" });
const keys = ["recoveryRead", "evidenceRead", "offerReady", "setRecovery", "setOffer", "setOfferBlocked",
  "getAccountSession", "recoverRecordedDriverAccept", "readDriverCurrentOrder", "isAccountSession", "activeIdRef", "acceptInFlight", "setCurrentActive"];
const callback = new Function(...keys, code);

const driver = { userId: 17, generation: "test" };
function fixture() {
  let current = driver;
  let state, active, displayedOffer;
  const read = { current: null };
  const activeId = { current: null };
  const offers = { current: true };
  const pending = { current: false };
  const requests = [];
  const evidence = [];
  const run = callback(read, { current: null }, offers, x => { state = x; }, x => { displayedOffer = x; }, () => {},
    () => current, (owner, signal) => new Promise(resolve => evidence.push({ owner, signal, resolve })),
    (owner, signal) => new Promise(resolve => requests.push({ owner, signal, resolve })),
    x => x === current, activeId, pending, x => { active = x; activeId.current = x.id; });
  return { run, offers, pending, requests, evidence, activeId, state: () => state, active: () => active,
    setOffer: x => { displayedOffer = x; }, offer: () => displayedOffer, switchAccount: () => { current = { ...driver, generation: "new-login" }; } };
}
async function check(f, result, id) {
  const request = f.run(id);
  const last = f.requests.at(-1);
  assert.ok(last);
  last.resolve(result);
  await request;
}
const order = { id: 81, role: "driver", driver_id: 17, status: "accepted" };
const found = { state: "active", order };
{
  const f = fixture();
  await check(f, found);
  assert.equal(f.active(), undefined);
  assert.equal(f.offers.current, false);
  assert.equal(f.state(), found);
  await check(f, found, 81);
  assert.equal(f.active(), order);
  assert.equal(f.offers.current, true);
  assert.equal(f.requests.length, 2);
  assert.equal(f.evidence.length, 1);
  assert.equal(f.evidence[0].signal.aborted, false);
  f.evidence[0].resolve("retired");
  assert.equal(f.active(), order);
}
console.log("✓ cold dashboard offers explicit resume while old evidence hangs; the click rereads without waiting for it");
{
  const f = fixture();
  await check(f, found);
  await check(f, { state: "active", order: { ...order, id: 82 } }, 81);
  assert.equal(f.active(), undefined);
  assert.equal(f.state().order.id, 82);
  await check(f, { state: "none" }, 82);
  assert.equal(f.active(), undefined);
  assert.equal(f.offers.current, true);
}
console.log("✓ changed or terminal assignment cannot be opened by a stale click");
{
  const f = fixture();
  const first = f.run();
  await check(f, { state: "conflict" });
  assert.equal(f.requests[0].signal.aborted, true);
  f.requests[0].resolve(found);
  await first;
  assert.equal(f.state().state, "conflict");
  assert.equal(f.offers.current, false);
  await check(f, { state: "unavailable" });
  assert.equal(f.offers.current, false);
}
console.log("✓ lookup failure and a delayed older read never start incoming offers");
{
  const f = fixture();
  const first = f.run(81);
  f.switchAccount();
  f.requests[0].resolve(found);
  await first;
  assert.equal(f.active(), undefined);
  assert.equal(f.state(), null);
  assert.equal(f.offers.current, false);
}
console.log("✓ same user signing in again cannot apply a previous-session result");
{
  const f = fixture();
  const first = f.run(81);
  f.activeId.current = 91;
  f.requests[0].resolve(found);
  await first;
  assert.equal(f.activeId.current, 91);
  assert.equal(f.active(), undefined);
}
console.log("✓ a late lookup never overwrites a newer active trip");

assert.match(source, /useEffect\(\(\) => \{\s*void lookupAssignment\(\);/);
assert.match(source, /if \(!alive \|\| !offerReady.current \|\| acceptInFlight.current \|\| activeIdRef.current !== null\) return;/);
const android = readFileSync(new URL("android/app/src/main/java/com/yuldash/app/ProfileScreen.kt", root), "utf8");
assert.match(android, /LaunchedEffect\(meetingSession, taxiRecoveryAttempt\)[\s\S]*?ApiClient.getDriverCurrentOrder/);
assert.match(android, /online = online && taxiAllowed,\s*offersAllowed = taxiRecovery == DriverCurrentOrder.None/);
assert.match(android, /taxiResumeId == found.order.id\) \{\s*openTaxiTrip\(found.order.id\)/);
console.log("✓ dashboard entry works without the line gate and cannot show a late incoming offer");

// Bind the actual screen effect to synthetic document/window lifecycle events.
const lifecycle = source.match(/useEffect\(\(\) => \{(\s*void lookupAssignment\(\);[\s\S]*?)\n  \}, \[lookupAssignment\]\);/)?.[1];
assert.ok(lifecycle);
const calls = [];
const doc = Object.assign(new EventTarget(), { visibilityState: "visible" });
const win = new EventTarget();
const { code: lifecycleCode } = await transform("return () => {" + lifecycle + "}", { loader: "ts", target: "node22" });
const cleanup = new Function("lookupAssignment", "recoveryRead", "evidenceRead", "document", "window", lifecycleCode)(
  (...args) => { calls.push(args); }, { current: null }, { current: null }, doc, win)();
assert.deepEqual(calls, [[]]);
doc.visibilityState = "hidden";
doc.dispatchEvent(new Event("visibilitychange"));
assert.deepEqual(calls, [[]]);
doc.visibilityState = "visible";
win.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: false }));
assert.deepEqual(calls, [[]]);
doc.dispatchEvent(new Event("visibilitychange"));
win.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
assert.deepEqual(calls, [[], [undefined, true], [undefined, true]], "return without remount must check current order");
cleanup();
doc.dispatchEvent(new Event("visibilitychange"));
win.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
assert.equal(calls.length, 3);
console.log("✓ the mounted screen probes on visible return and restored page, not on hidden or regular pageshow");

{
  const f = fixture();
  await check(f, { state: "none" });
  const shown = { id: 92 };
  f.setOffer(shown);
  const previous = f.requests.length;
  const first = f.run(undefined, true);
  await f.run(undefined, true);
  assert.equal(f.requests.length, previous + 1, "visibility and pageshow must share the pending probe");
  assert.equal(f.offer(), shown);
  f.requests.at(-1).resolve({ state: "unavailable" });
  await first;
  assert.equal(f.offer(), shown);
  assert.equal(f.state().state, "none");
  const duringDecision = f.run(undefined, true);
  f.pending.current = true;
  f.requests.at(-1).resolve(found);
  await duringDecision;
  await f.run(undefined, true);
  assert.equal(f.requests.length, previous + 2);
  assert.equal(f.offer(), shown);
  f.pending.current = false;
  const restored = f.run(undefined, true);
  f.requests.at(-1).resolve(found);
  await restored;
  assert.equal(f.state(), found);
  assert.equal(f.offer(), null);
  assert.equal(f.active(), undefined);
  await check(f, found, 81);
  assert.equal(f.active(), order);
  assert.equal(f.evidence.length, 1);
}
console.log("✓ foreground checks preserve a live offer, dedupe, respect decisions, and expose explicit resume");
{
  const f = fixture();
  await check(f, found);
  const ended = f.run(undefined, true);
  f.requests.at(-1).resolve({ state: "none" });
  await ended;
  assert.equal(f.state().state, "none");
  assert.equal(f.offers.current, true);
  const shown = { id: 92 };
  f.setOffer(shown);
  const conflict = f.run(undefined, true);
  f.requests.at(-1).resolve({ state: "conflict" });
  await conflict;
  assert.equal(f.state().state, "conflict");
  assert.equal(f.offer(), null);
  assert.equal(f.offers.current, false);
}
console.log("✓ a fresh none removes a stale resume card; ambiguous assignments never enable offers");

for (const result of [{ state: "none" }, found, { state: "unavailable" }, { state: "conflict" }]) {
  const f = fixture();
  const shown = { id: 92, revision: "replacement" };
  f.setOffer(shown);
  const checking = f.run(undefined, false, { preserveOffer: true });
  assert.equal(f.offers.current, false, "a preserved card cannot accept while assignment is being read");
  assert.equal(f.offer(), shown, "do not replace the exact card during the read");
  assert.equal(f.evidence.length, 0, "exact retirement was already established");
  f.requests[0].resolve(result);
  await checking;
  assert.equal(f.state(), result);
  assert.equal(f.offers.current, result.state === "none");
  assert.equal(f.offer(), result.state === "none" ? shown : null);
}
console.log("✓ only a fresh no-order result unlocks the preserved replacement after retirement");
