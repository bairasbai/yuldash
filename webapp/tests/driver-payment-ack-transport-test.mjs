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
    contents: `export * from './src/api/client'; export * from './src/api/driverPaymentAcknowledgement';`,
    resolveDir: fileURLToPath(new URL("../", import.meta.url)),
    loader: "ts",
  },
  bundle: true, write: false, platform: "node", format: "esm",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: "http://127.0.0.1:1" }) },
});
const api = await import("data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64"));
const token = id => "header." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".sig";
await api.setSession(token(7), "synthetic-refresh");
const owner = api.getAccountSession();
const displayed = { orderId: 42, revision: "a".repeat(64), method: "cash" };
const calls = [];
let reply;
globalThis.fetch = async (url, init) => {
  assert.equal(new URL(url).origin, "http://127.0.0.1:1");
  calls.push({ url: new URL(url), ...init });
  return reply();
};
const respond = (body, status = 200) => new Response(JSON.stringify(body), { status });
const acknowledge = (shown = displayed, signal) => api.acknowledgeDisplayedPayment(owner, shown, signal);

for (const revision of [undefined, "", "A".repeat(64), "a".repeat(64) + "\n"]) {
  assert.equal(await acknowledge({ ...displayed, revision }), "not-sent");
}
assert.equal(await acknowledge({ ...displayed, orderId: 0 }), "not-sent");
assert.equal(await acknowledge({ ...displayed, method: null }), "not-sent");
assert.equal(await acknowledge(displayed, AbortSignal.abort()), "not-sent");
assert.equal(calls.length, 0);
console.log("✓ Missing/invalid display identity never sends a payment acknowledgement");

reply = () => respond({ acked: true, payment_method: "cash" });
assert.equal(await acknowledge(), "acknowledged");
assert.deepEqual(JSON.parse(calls[0].body), { revision: displayed.revision });

reply = () => respond({ detail: { code: "taxi_payment_changed" } }, 409);
assert.equal(await acknowledge(), "changed");
let refreshes = 0;
api.setRefreshHandler(async () => { refreshes++; return true; });
for (const [body, status] of [[{}, 401], [{}, 404], [{}, 409], [{}, 503],
  [{ acked: true, payment_method: "sbp" }, 200], [{ acked: "true", payment_method: "cash" }, 200]]) {
  reply = () => respond(body, status);
  assert.equal(await acknowledge(), "unconfirmed");
}
reply = () => { throw new TypeError("synthetic lost response"); };
assert.equal(await acknowledge(), "unconfirmed");
assert.equal(refreshes, 0);
assert.equal(calls.length, 9);
assert.ok(calls.every(c => c.url.pathname === "/instant/orders/42/payment/ack/v2" &&
  c.method === "POST" && c.redirect === "error" && c.cache === "no-store"));
console.log("✓ Stale, malformed, lost, unauthorized and old-server responses never authorize a replay or fallback");

let started, finish;
const wireStarted = new Promise(resolve => { started = resolve; });
reply = () => {
  started();
  return new Promise(resolve => { finish = resolve; });
};
const pending = acknowledge();
await wireStarted;
await api.setSession(token(8), "new-synthetic-refresh");
finish(respond({ acked: true, payment_method: "cash" }));
assert.equal(await pending, "unconfirmed");
assert.equal(await acknowledge(), "unconfirmed");
assert.equal(calls.length, 10);
console.log("✓ A late success cannot travel across account changes; old credentials cannot send again");
