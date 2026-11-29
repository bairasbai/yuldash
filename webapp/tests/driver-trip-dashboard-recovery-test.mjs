import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { transform } from "esbuild";

const root = new URL("../..", import.meta.url);
const source = readFileSync(process.env.TAXI_TEST_SCREEN ?? new URL("webapp/src/screens/InstantDriverTripScreen.tsx", root), "utf8");
const section = source.match(/const lookupAssignment = useCallback\(([\s\S]+?), \[setCurrentActive\]\);/)?.[1];
assert.ok(section, "dashboard must run a server lookup, even without a saved trip");
const { code } = await transform("return " + section, { loader: "ts", target: "node22" });
const keys = ["recoveryRead", "offerReady", "setRecovery", "setOffer", "setOfferBlocked",
  "getAccountSession", "recoverRecordedDriverAccept", "readDriverCurrentOrder", "isAccountSession", "activeIdRef", "acceptInFlight", "setCurrentActive"];
const callback = new Function(...keys, code);

const driver = { userId: 17, generation: "test" };
function fixture() {
  let current = driver;
  let state, active;
  const read = { current: null };
  const activeId = { current: null };
  const offers = { current: true };
  const pending = { current: false };
  const requests = [];
  const evidence = [];
  const run = callback(read, offers, x => { state = x; }, () => {}, () => {},
    () => current, (owner, signal) => new Promise(resolve => evidence.push({ owner, signal, resolve })),
    (owner, signal) => new Promise(resolve => requests.push({ owner, signal, resolve })),
    x => x === current, activeId, pending, x => { active = x; activeId.current = x.id; });
  return { run, offers, pending, requests, evidence, activeId, state: () => state, active: () => active,
    switchAccount: () => { current = { ...driver, generation: "new-login" }; } };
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
  assert.equal(f.evidence[0].signal.aborted, true);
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
