import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { bundleComponent } from "./shallow-harness.mjs";

const owner = { userId: 17, generation: "current" };
const fixture = globalThis.__driverAcceptStatusFixture = { owner, calls: [], read: () => ({ state: "unknown" }) };
const lookup = await bundleComponent("src/api/driverAcceptStatus.ts", {
  exportName: "readDriverAcceptStatus",
  mocks: { "./client": `const f=globalThis.__driverAcceptStatusFixture;
    export const isAccountSession = owner => f.owner === owner;
    export async function apiCommand(path, owner, opts) {
      f.calls.push({path, owner, opts}); return f.read();
    }` },
});
const deadline = "2026-11-28T13:00:21.654321+03:00";
const signal = new AbortController().signal;
for (const state of ["pending", "assigned", "finished", "unknown"]) {
  fixture.read = () => ({ state });
  assert.equal(await lookup(owner, 123, deadline, signal), state);
  const call = fixture.calls.at(-1);
  const url = new URL(call.path, "https://fixture.invalid");
  assert.equal(url.pathname, "/instant/driver/accept-status/v1");
  assert.equal(url.searchParams.get("order_id"), "123");
  assert.equal(url.searchParams.get("offer_expires_at"), deadline);
  assert.equal(call.owner, owner);
  assert.deepEqual(call.opts, { method: "GET", oneShot: true, signal });
}
console.log("✓ one fresh status GET preserves all four states and the exact server deadline");
for (const bad of [5, "declined", false, null, undefined]) {
  fixture.read = () => ({ state: bad });
  assert.equal(await lookup(owner, 123, deadline, signal), "unavailable");
}
fixture.read = () => { throw new Error("network"); };
assert.equal(await lookup(owner, 123, deadline, signal), "unavailable");
console.log("✓ malformed or missing responses do not become a rejection");

fixture.calls = [];
for (const id of [0, -1, 1.2, 2_147_483_648]) {
  assert.equal(await lookup(owner, id, deadline, signal), "unavailable");
}
for (const bad of ["", "1".repeat(41)]) {
  assert.equal(await lookup(owner, 123, bad, signal), "unavailable");
}
assert.equal(fixture.calls.length, 0);
console.log("✓ invalid transport inputs cause no request");

fixture.read = () => { fixture.owner = { ...owner }; return { state: "assigned" }; };
assert.equal(await lookup(owner, 123, deadline, signal), "session-changed");
fixture.owner = owner;
const aborted = new AbortController();
fixture.read = () => { aborted.abort(); return { state: "assigned" }; };
assert.equal(await lookup(owner, 123, deadline, aborted.signal), "session-changed");
fixture.calls = [];
assert.equal(await lookup(owner, 123, deadline, aborted.signal), "session-changed");
assert.equal(fixture.calls.length, 0);
console.log("✓ account rotation and abort discard late successful responses");

const apk = readFileSync(new URL("../../android/app/src/main/java/com/yuldash/app/data/ApiClient.kt", import.meta.url), "utf8");
const android = apk.slice(apk.indexOf("internal suspend fun getDriverAcceptStatus"), apk.indexOf("/** Активный оффер"));
assert.match(android, /isCurrentSession\(generation\).*myUserId\(\) == driverId/);
assert.match(android, /accept-status\/v1\?order_id=\$id&offer_expires_at=\$\{enc\(exactDeadline\)\}/);
assert.match(android, /call\("GET", path, null, auth = true, expectedGeneration = generation, retryOnNetwork = false,/);
assert.match(android, /freshRead = true, withoutAuthReplay = true/);
console.log("✓ native transport source uses the same scoped status read, not order details");
delete globalThis.__driverAcceptStatusFixture;
