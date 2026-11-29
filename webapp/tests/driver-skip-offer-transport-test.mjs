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
    contents: "export * from './src/api/client'; export * from './src/api/driverSkipOffer';",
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
