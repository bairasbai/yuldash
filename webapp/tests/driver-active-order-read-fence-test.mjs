import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { transform } from "esbuild";

const source = readFileSync(process.env.TAXI_TEST_SCREEN ?? new URL("../src/screens/InstantDriverTripScreen.tsx", import.meta.url), "utf8");
const runPart = (s, marker, stop) => s.slice(s.indexOf(marker), s.indexOf(stop, s.indexOf(marker)));
const set = runPart(source, "  const setCurrentActive", "  // ---------------- Загрузка:");
const poll = runPart(source, "  // ---------------- Поллинг активной поездки", "  async function toggleOnline");
const refresh = runPart(source, "  function refreshActive()", "  async function advance");
const { code } = await transform(set + poll + refresh + "\nreturn { setCurrentActive, refreshActive };", { loader: "ts" });
const create = new Function("useCallback", "useEffect", "active", "activeIdRef", "activeRead",
  "setActive", "window", "OFFER_POLL_MS", "fetchInstantOrder", "getAccountSession", "isAccountSession",
  "isCurrentDriverOrderPoll", "isReleasedDriverOrderStatus", "clearStoredDriverOrder", "localStorage",
  "ACTIVE_KEY", "setTripNote", "setEndedNote", "appText", code);
const id = 8;
const base = { id, driver_id: 9, role: "driver", status: "onboard", payment_change_revision: "a".repeat(64) };
function fixture() {
  const pending = [];
  let shown = base, tick, owner = { userId: 9, generation: "live-one" };
  const api = create(fn => fn, fn => fn(), base, { current: id }, { current: { issued: 0, applied: 0 } },
    value => { shown = value; }, { setInterval: fn => { tick = fn; return 1; }, clearInterval() {} }, 4000,
    (orderId, signal, generation) => new Promise((resolve, reject) => pending.push({ orderId, generation, resolve, reject })),
    () => owner, x => x === owner, (current, key) => current === key,
    x => x === "cancelled", () => {}, {}, "active", () => {}, () => {}, x => x);
  return { ...api, tick, pending, shown: () => shown, changeOwner: (userId = 9) => { owner = { userId, generation: "live-two" }; } };
}
async function resolve(r, value) { r.resolve(value); await Promise.resolve(); }

{
  const f = fixture();
  f.tick();
  f.refreshActive();
  const newer = { ...base, payment_change_revision: "b".repeat(64) };
  await resolve(f.pending[1], newer);
  await resolve(f.pending[0], base);
  assert.equal(f.shown(), newer, "older poll must not erase a newer payment revision");
  assert.deepEqual(f.pending.map(x => x.generation), ["live-one", "live-one"]);
}
console.log("✓ A delayed poll cannot replace a newer payment revision from the same trip");

{
  const f = fixture();
  f.refreshActive();
  f.tick();
  f.pending[1].reject(new TypeError("network response unavailable"));
  await Promise.resolve();
  const useful = { ...base, payment_change_revision: "b".repeat(64) };
  await resolve(f.pending[0], useful);
  assert.equal(f.shown(), useful, "a failed newer read should not discard an earlier usable response");
}
console.log("✓ Failure of a newer read does not erase an earlier usable result");

{
  const f = fixture();
  f.tick();
  const done = { ...base, status: "done" };
  f.setCurrentActive(done);
  await resolve(f.pending[0], base);
  assert.equal(f.shown(), done, "a pre-completion read cannot reopen the trip");
  f.refreshActive();
  f.changeOwner();
  await resolve(f.pending[1], base);
  assert.equal(f.shown(), done, "a result from the previous login cannot change the trip");
}
console.log("✓ Completion and a same-account re-login discard stale active-trip results");

{
  const f = fixture();
  f.tick();
  await resolve(f.pending[0], { ...base, role: "passenger", driver_id: 10, payment_change_revision: "irrelevant" });
  assert.equal(f.shown(), base, "an inconsistent role response is not a driver snapshot");
  f.changeOwner(10);
  f.refreshActive();
  assert.equal(f.pending.length, 1, "the old trip must not start a read with the new driver's login");
}
console.log("✓ Old trip cannot read under the new driver or render another role's snapshot");
