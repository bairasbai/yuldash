import assert from "node:assert/strict";
import { build } from "esbuild";
import { readFileSync } from "node:fs";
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
    contents: "export * from './src/api/client'; export * from './src/api/driverAcceptOffer'; export * from './src/api/driverAcceptStatus';",
    resolveDir: fileURLToPath(new URL("../", import.meta.url)), loader: "ts",
  },
  bundle: true, write: false, platform: "node", format: "esm", define: { "import.meta.env": "{}" },
});
const api = await import("data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64"));
const token = id => "header." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".sig";
await api.setSession(token(7), "test-refresh");
const owner = api.getAccountSession();
assert.equal(owner.userId, 7);
const signal = new AbortController().signal;
const deadline = "2026-11-28T13:00:21.654321+03:00";
const revision = "a".repeat(64);
const offer = { id: 42, offer_expires_at: deadline, accept_offer_revision: revision };
const accepted = { id: 42, driver_id: 7, role: "driver", status: "accepted" };
const response = (data, status = 200) => new Response(JSON.stringify(data), { status });
const calls = [];
let reply;
let refreshes = 0;
api.setRefreshHandler(async () => { refreshes++; return true; });
globalThis.fetch = async (url, init) => {
  const candidate = { url: new URL(url), ...init };
  calls.push(candidate);
  return reply(candidate);
};

reply = () => response({}, 401);
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "unknown" });
assert.equal(calls.length, 1);
assert.equal(refreshes, 0);
assert.equal(calls[0].method, "POST");
assert.equal(calls[0].url.pathname, "/instant/orders/42/accept/v1");
assert.equal(calls[0].redirect, "error");
assert.deepEqual(JSON.parse(calls[0].body), { offer_expires_at: deadline, offer_revision: revision });
console.log("✓ 401 sends one bound POST and never refreshes or replays it");

calls.length = 0;
reply = () => response({}, 404); // Old server does not implement the versioned write.
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "unknown" });
assert.deepEqual(calls.map(x => [x.method, x.url.pathname]), [["POST", "/instant/orders/42/accept/v1"]]);
console.log("✓ older server does not trigger a legacy request");

calls.length = 0;
const oldToken = token(7);
const renewed = oldToken.replace(/\.sig$/, ".renewed");
api.setRefreshHandler(async () => {
  refreshes++;
  return api.rotateSession(renewed, "renewed-test-refresh", owner.generation);
});
reply = ({ method, url, headers }) => {
  if (method === "POST" || headers.Authorization === `Bearer ${oldToken}`) return response({}, 401);
  return url.pathname === "/instant/driver/accept-status/v1" ? response({ state: "pending" }) : response({});
};
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "unknown" });
assert.equal(await api.readDriverAcceptStatus(owner, offer.id, deadline, signal), "unavailable");
assert.equal(refreshes, 0);
await api.apiGet("/fixture-session-recovery");
assert.equal(refreshes, 1);
assert.equal(await api.readDriverAcceptStatus(owner, offer.id, deadline, signal), "pending");
assert.deepEqual(calls.map(x => x.method), ["POST", "GET", "GET", "GET", "GET"]);
console.log("✓ same-account auth recovery leaves exactly one Accept and resumes read-only status");

calls.length = 0;
let serverAccepted = false;
reply = ({ method }) => {
  if (method === "POST") {
    assert.equal(serverAccepted, false);
    serverAccepted = true;
    throw new TypeError("lost fixture response");
  }
  return response({ state: serverAccepted ? "assigned" : "unknown" });
};
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "unknown" });
assert.equal(await api.readDriverAcceptStatus(owner, offer.id, deadline, signal), "assigned");
assert.deepEqual(calls.map(x => x.method), ["POST", "GET"]);
assert.equal(calls[1].url.searchParams.get("offer_expires_at"), deadline);
console.log("✓ lost response recovers via the status GET, without another POST");

calls.length = 0;
reply = () => response({ detail: { code: "taxi_offer_changed", ru: "Изменился", ba: "Үҙгәрҙе" } }, 409);
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "changed" });
reply = () => response({ detail: { code: "other" } }, 409);
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "unknown" });
reply = () => response(accepted);
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "accepted", order: accepted });
reply = () => response({ ...accepted, driver_id: 8 });
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "unknown" });
assert.equal(calls.length, 4);
console.log("✓ typed stale terms and owned success are not confused with a generic conflict");

calls.length = 0;
assert.deepEqual(await api.acceptShownDriverOffer(owner, { ...offer, accept_offer_revision: undefined }, signal), { outcome: "not-sent" });
assert.equal(calls.length, 0);
reply = async () => {
  await api.setSession(token(8), "second-test-refresh");
  return response(accepted);
};
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "session-changed" });
assert.deepEqual(await api.acceptShownDriverOffer(owner, offer, signal), { outcome: "session-changed" });
assert.equal(calls.length, 1);
console.log("✓ no fallback on missing revision and no stale account results or submissions");


const android = readFileSync(new URL("../../android/app/src/main/java/com/yuldash/app/data/ApiClient.kt", import.meta.url), "utf8");
const bound = android.slice(android.indexOf("internal suspend fun acceptShownDriverOffer("), android.indexOf("suspend fun instantAccept("));
assert.match(bound, /offerExpiresAt = offer\.offerExpiresAt,[\s\S]*revision = offer\.acceptOfferRevision/);
assert.match(bound, /isCurrentSession\(generation\)[^\n]*myUserId\(\) == driverId/);
assert.match(bound, /JSONObject\(\)\.put\("offer_expires_at", deadline\)\.put\("offer_revision", revision\)/);
assert.match(bound, /call\("POST", "\/instant\/orders\/\$id\/accept\/v1", body, auth = true, expectedGeneration = generation,/);
assert.match(bound, /retryOnNetwork = false, singleAttemptMutation = true, withoutAuthReplay = true/);
console.log("✓ Android source uses both shown values and the owner-bound one-shot write");
