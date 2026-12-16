import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";

const root = fileURLToPath(new URL("../", import.meta.url));
const bundle = await build({
  stdin: {
    contents: [
      "export { initializeSessionStorage } from './src/api/client';",
      "export * from './src/api/detourOwnerAnswers';",
      "export { bookingCommandOwner, readDetourOwnerCommand } from './src/utils/bookingCommandStore';",
    ].join("\n"),
    resolveDir: root, loader: "ts",
  },
  bundle: true, write: false, format: "esm", platform: "node",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: "https://booking.test" }) },
});
Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
globalThis.indexedDB = new IDBFactory();
const user = { id: 7, created_at: "2026-01-01T10:00:00Z" };
const token = "header." + Buffer.from(JSON.stringify({ sub: String(user.id) })).toString("base64url") + ".sig";
const local = new Map([["yuldash.session", "owner-session"], ["yuldash.token", token], ["yuldash.refresh", "fixture-refresh"]]);
globalThis.localStorage = { getItem: key => local.get(key) ?? null };
let imports = 0;
async function startPage() {
  const entry = bundle.outputFiles[0].text + "\n// " + imports++;
  const api = await import("data:text/javascript;base64," + Buffer.from(entry).toString("base64"));
  await api.initializeSessionStorage();
  return api;
}
const signal = new AbortController().signal;
const target = {
  booking_id: 42, kind: "dropoff", proposal_id: "synthetic-agreement", proposal_version: 2,
  boarding_at: "2026-12-13T07:10:00", expected_owner_response_version: 1, expected_detour_revision: 3,
};
const first = await startPage();
const owner = first.bookingCommandOwner(user, "owner-session");
await assert.rejects(first.prepareDetourOwnerAnswer(owner, target, "fulfilled", false, signal), /requires contact/);
assert.equal(await first.readDetourOwnerCommand(owner, target.booking_id, target.kind), undefined);
console.log("PASS positive answers require the owner's contact declaration");

const saved = await first.prepareDetourOwnerAnswer(owner, target, "fulfilled", true, signal);
const posts = [];
const calls = [];
const result = { kind: "dropoff", outcome: "fulfilled", effect: "under_review", version: 2,
  responded_at: "2026-12-13T07:12:00", incident_id: 16 };
const json = body => new Response(JSON.stringify(body), { status: 200 });
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).origin, "https://booking.test");
  calls.push(options.method);
  if (options.method === "POST") {
    assert.equal(new URL(url).pathname, "/bookings/42/detour/owner-response/commands/v1");
    posts.push({ key: options.headers["Idempotency-Key"], body: options.body });
    const committed = await first.readDetourOwnerCommand(owner, target.booking_id, target.kind);
    assert.equal(committed.key, saved.key);
    throw new TypeError("synthetic response lost after commit");
  }
  assert.equal(new URL(url).pathname, "/command-intents/" + saved.key);
  return json({ state: "unseen", scope: null, current: null, ref_kind: null, ref_id: null, result_code: null });
};
assert.equal((await first.sendDetourOwnerAnswer(owner, saved, signal)).state, "unseen");
assert.equal(posts.length, 1);
const restarted = await startPage();
const restored = await restarted.readDetourOwnerCommand(owner, target.booking_id, target.kind);
assert.equal(restored.key, saved.key);
assert.equal(restored.wireBody, posts[0].body);
assert.equal(posts[0].key, saved.key);
assert.equal(JSON.parse(posts[0].body).contacted_traveler, true);
console.log("PASS a new page reads the same pending key and exact body");

let endpointResult = { ...result, effect: "fulfilled", incident_id: null };
globalThis.fetch = async (url, options) => {
  calls.push(options.method);
  assert.equal(new URL(url).pathname, "/command-intents/" + restored.key);
  return json({ state: "applied", scope: "booking.detour_owner_response", current: endpointResult,
    ref_kind: "booking", ref_id: target.booking_id, result_code: null });
};
await assert.rejects(restarted.checkDetourOwnerAnswer(owner, restored, signal), /Unknown detour answer receipt/);
assert.equal((await restarted.readDetourOwnerCommand(owner, target.booking_id, target.kind)).key, restored.key);
endpointResult = result;
const receipt = await restarted.retryDetourOwnerAnswer(owner, restored, signal, 16);
assert.deepEqual(receipt, { state: "applied", receipt: result });
assert.equal(await restarted.readDetourOwnerCommand(owner, target.booking_id, target.kind), undefined);
assert.deepEqual(calls, ["POST", "GET", "GET", "GET"]);
console.log("PASS a reply inside a dispute stays under review and is recovered with reads only");

const nextTarget = { ...target, booking_id: 43, expected_owner_response_version: 0 };
const next = await restarted.prepareDetourOwnerAnswer(owner, nextTarget, "not_fulfilled", true, signal);
const recovery = [];
let serverTarget = { ...nextTarget, expected_detour_revision: 4 };
globalThis.fetch = async (url, options) => {
  const path = new URL(url).pathname;
  recovery.push([options.method, path]);
  if (path === `/command-intents/${next.key}`) {
    return json({ state: "unseen", scope: null, current: null, ref_kind: null, ref_id: null, result_code: null });
  }
  if (path === "/incidents/17") return json({ detour_owner_answer_target: serverTarget });
  assert.equal(path, "/bookings/43/detour/owner-response/commands/v1");
  assert.equal(options.headers["Idempotency-Key"], next.key);
  assert.equal(options.body, next.wireBody);
  return json({ ...result, outcome: "not_fulfilled", incident_id: 17, version: 1 });
};
assert.deepEqual(await restarted.retryDetourOwnerAnswer(owner, next, signal, 17), { state: "changed" });
const reads = [["GET", `/command-intents/${next.key}`], ["GET", "/incidents/17"]];
assert.deepEqual(recovery, reads);
serverTarget = nextTarget;
assert.equal((await restarted.retryDetourOwnerAnswer(owner, next, signal, 17)).state, "applied");
assert.deepEqual(recovery, [...reads, ...reads, ["POST", "/bookings/43/detour/owner-response/commands/v1"]]);
console.log("PASS an unseen command uses the original POST only after a fresh matching target");
