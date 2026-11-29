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
    contents: `export * from './src/api/client'; export * from './src/api/driverRecordedAccept';
               export * from './src/utils/driverAcceptPending';`,
    resolveDir: fileURLToPath(new URL("../", import.meta.url)),
    loader: "ts",
  },
  bundle: true, write: false, platform: "node", format: "esm", define: { "import.meta.env": "{}" },
});
const api = await import("data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64"));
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
  calls.push(wire);
  return reply(wire);
};
const json = (data, status = 200) => new Response(JSON.stringify(data), { status });
const submit = (pending = input) => api.submitRecordedDriverAccept(owner, pending, signal);
const read = () => api.readRecordedDriverAccept(owner, input, signal);
const order = { id: 42, driver_id: 7, role: "driver", status: "accepted" };
const expected = { offer_expires_at: input.deadline, offer_revision: input.offerRevision };

assert.deepEqual(await submit(), { outcome: "not-sent" });
assert.equal(await api.reserveDriverAccept(owner.generation, input), true);
assert.deepEqual(await submit({ ...input, offerRevision: "d".repeat(64) }), { outcome: "not-sent" });
assert.deepEqual(await submit({ ...input, offerProof: undefined }), { outcome: "not-sent" });
assert.equal(calls.length, 0);
reply = () => json(order);
assert.deepEqual(await submit(), { outcome: "accepted", order });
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
  assert.deepEqual(await submit(), { outcome: "unknown" });
}
reply = () => { throw new TypeError("lost response"); };
assert.deepEqual(await submit(), { outcome: "unknown" });
reply = () => json({ ...order, driver_id: 8 });
assert.deepEqual(await submit(), { outcome: "unknown" });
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

calls.length = 0;
reply = async () => {
  await api.setSession(token(8), "new-account-refresh");
  return json({ state: "committed" });
};
assert.equal(await read(), "session-changed");
assert.deepEqual(await submit(), { outcome: "session-changed" });
assert.equal(calls.length, 1);
console.log("✓ Late evidence from the previous account is discarded and cannot cause a write");
