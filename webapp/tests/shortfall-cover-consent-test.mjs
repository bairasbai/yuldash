import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";

const bundled = await build({
  stdin: {
    contents: [
      "export { initializeSessionStorage, setSession } from './src/api/client';",
      "export * from './src/api/shortfallCoverConsent';",
      "export { bookingCommandOwner, purgeBookingCommands, readShortfallCoverCommand } from './src/utils/bookingCommandStore';",
    ].join("\n"),
    resolveDir: fileURLToPath(new URL("../", import.meta.url)), loader: "ts",
  },
  bundle: true, write: false, format: "esm", platform: "node",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: "https://cover.test" }) },
});
Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
globalThis.indexedDB = new IDBFactory();
const user = { id: 7, created_at: "2026-01-01T10:00:00Z" };
const token = "header." + Buffer.from(JSON.stringify({ sub: String(user.id) })).toString("base64url") + ".sig";
const local = new Map([["yuldash.session", "cover-session"], ["yuldash.token", token], ["yuldash.refresh", "fixture-refresh"]]);
globalThis.localStorage = {
  getItem: key => local.get(key) ?? null,
  setItem: (key, value) => local.set(key, String(value)),
  removeItem: key => local.delete(key),
};
let imports = 0;
async function startPage() {
  const code = bundled.outputFiles[0].text + "\n// " + imports++;
  const api = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));
  await api.initializeSessionStorage();
  return api;
}

const api = await startPage();
const owner = api.bookingCommandOwner(user, "cover-session");
const signal = new AbortController().signal;
const terms = { terms_key: "a".repeat(64), sides: ["pickup", "dropoff"], total_rubles: 120, maximum_rubles: 300 };
const newTerms = { ...terms, terms_key: "b".repeat(64), total_rubles: 100 };
const receipt = { ...terms, accepted_at: "2026-12-13T07:12:00.123456Z" };
const json = (value, status = 200) => new Response(JSON.stringify(value), { status });
const missing = () => json({ detail: { code: "detour_shortfall_cover_receipt_missing" } }, 404);
const state = (state, scope = null, result_code = null) => ({ state, scope, result_code, ref_id: null, ref_kind: null, current: null });

let preview = terms;
globalThis.fetch = async (url, options) => {
  assert.equal(new URL(url).origin, "https://cover.test");
  assert.equal(new URL(url).pathname, "/bookings/42/detour/shortfall/cover-preview");
  assert.equal(options.method, "GET");
  return json(preview);
};
assert.deepEqual(await api.previewShortfallCover(owner, 42, signal), terms);
for (const invalid of [
  { ...terms, total_rubles: "120" }, { ...terms, total_rubles: 301 }, { ...terms, total_rubles: -1 },
  { ...terms, sides: ["pickup", "pickup"] }, { ...terms, sides: ["dropoff", "pickup"] }, { ...terms, terms_key: "bad" },
]) {
  preview = invalid;
  await assert.rejects(api.previewShortfallCover(owner, 42, signal), /Invalid full detour contribution/);
}
preview = { sides: ["pickup"], total_rubles: 120, maximum_rubles: 300 };
assert.equal(await api.previewShortfallCover(owner, 42, signal), null);
console.log("PASS only the current private offer with strictly validated exact terms can be confirmed");

const pending = await api.prepareShortfallCover(owner, 42, 3, terms, signal);
assert.match(pending.key, /^cmd1_/);
assert.equal(await api.prepareShortfallCover(owner, 42, 3, terms, signal), undefined);
assert.deepEqual(await api.readShortfallCoverCommand(owner, 42), pending);
assert.equal(await api.prepareShortfallCover(owner, 42, 4, newTerms, signal), undefined);
assert.equal(api.canRetryShortfallCover(pending, 4), false);
console.log("PASS changing the booking version keeps the same unresolved attempt and blocks a second key");
assert.equal(await api.readShortfallCoverCommand(api.bookingCommandOwner({ ...user, id: 8 }, owner.generation), 42)
  .then(() => "unexpected", () => "denied"), "denied");
let committed = false;
const calls = [];
globalThis.fetch = async (url, options) => {
  const path = new URL(url).pathname;
  calls.push([options.method, path]);
  if (path.endsWith("/cover-receipt")) {
    assert.equal(new URL(url).searchParams.get("terms_key"), terms.terms_key);
    return committed ? json(receipt) : missing();
  }
  if (path.startsWith("/command-intents/")) return json(state("unseen"));
  if (path.endsWith("/cover-preview")) return json(terms);
  assert.equal(path, "/bookings/42/commands/v1/accept-detour-shortfall-cover");
  assert.equal(options.method, "POST");
  assert.equal(options.headers["Idempotency-Key"], pending.key);
  assert.deepEqual(JSON.parse(options.body), { terms_key: terms.terms_key, total_rubles: terms.total_rubles });
  assert.equal((await api.readShortfallCoverCommand(owner, 42)).key, pending.key);
  committed = true;
  throw new TypeError("lost response after commit");
};
assert.deepEqual(await api.submitShortfallCover(owner, pending, 3, signal, () => true), { state: "saved", receipt });
assert.equal(calls.filter(([method]) => method === "POST").length, 1);
const afterReload = await startPage();
const historical = await afterReload.readShortfallCoverCommand(owner, 42);
assert.equal(historical.state, "applied");
globalThis.fetch = async (url, { method }) => {
  assert.equal(method, "GET");
  assert.equal(new URL(url).pathname, "/bookings/42/detour/shortfall/cover-receipt");
  return json(receipt);
};
assert.deepEqual(await afterReload.checkShortfallCover(owner, historical, signal), { state: "saved", receipt });
console.log("PASS loss after commit and reopening with consent OFF recover the original private receipt");
for (const accepted_at of ["2026-02-29T07:12:00Z", "2026-12-13T07:12:00", "2026-12-13T07:12:00.1234567Z"]) {
  globalThis.fetch = async () => json({ ...receipt, accepted_at });
  await assert.rejects(afterReload.checkShortfallCover(owner, historical, signal), /Unexpected detour contribution receipt/);
}
console.log("PASS receipt time accepts server microseconds and rejects malformed or ambiguous UTC dates");

const pendingRetry = await api.prepareShortfallCover(owner, 43, 3, terms, signal);
const writes = [];
let failFirst = true;
preview = terms;
globalThis.fetch = async (url, options) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/cover-receipt")) return missing();
  if (path.startsWith("/command-intents/")) return json(state("unseen"));
  if (path.endsWith("/cover-preview")) return json(preview);
  assert.equal(path, "/bookings/43/commands/v1/accept-detour-shortfall-cover");
  writes.push([options.headers["Idempotency-Key"], options.body]);
  if (failFirst) {
    failFirst = false;
    throw new TypeError("lost before commit");
  }
  return json(receipt);
};
assert.deepEqual(await api.submitShortfallCover(owner, pendingRetry, 3, signal, () => true), { state: "unseen" });
assert.equal(writes.length, 1);
const reloadedRetry = await afterReload.readShortfallCoverCommand(owner, 43);
assert.equal(reloadedRetry.key, pendingRetry.key);
await afterReload.checkShortfallCover(owner, reloadedRetry, signal);
assert.equal(writes.length, 1);
assert.deepEqual(await api.submitShortfallCover(owner, pendingRetry, 4, signal, () => true), { state: "unseen" });
assert.equal(writes.length, 1);
preview = newTerms;
await api.submitShortfallCover(owner, pendingRetry, 3, signal, () => true);
assert.equal(writes.length, 1);
preview = terms;
await api.submitShortfallCover(owner, pendingRetry, 3, signal, () => false);
assert.equal(writes.length, 1);
assert.equal((await api.submitShortfallCover(owner, pendingRetry, 3, signal, () => true)).state, "saved");
assert.deepEqual(writes, [writes[0], writes[0]]);
console.log("PASS only an explicit repeat under matching terms sends the exact prior key and body");

const stale = await api.prepareShortfallCover(owner, 44, 3, terms, signal);
assert.equal(await api.prepareShortfallCover(owner, 44, 4, newTerms, signal), undefined);
const closed = [];
globalThis.fetch = async (url, options) => {
  const path = new URL(url).pathname;
  if (path.endsWith("/cover-receipt")) return missing();
  if (path.endsWith("/close")) {
    assert.equal(path, "/command-intents/" + stale.key + "/close");
    assert.equal(options.method, "POST");
    closed.push(JSON.parse(options.body));
    return json(state("closed_no_effect", "booking.detour_shortfall_cover"));
  }
  assert.equal(path, "/command-intents/" + stale.key);
  assert.equal(options.method, "GET");
  return json(state("unseen"));
};
assert.equal((await api.checkShortfallCover(owner, stale, signal)).state, "unseen");
assert.equal(closed.length, 0);
assert.equal((await api.closeShortfallCover(owner, stale, signal)).state, "rejected");
assert.deepEqual(closed, [{ scope: "booking.detour_shortfall_cover", target_id: 44, payload_hash: stale.hash }]);
assert.equal(await api.readShortfallCoverCommand(owner, 44), undefined);
assert.equal((await api.prepareShortfallCover(owner, 44, 4, newTerms, signal)).version, 4);
console.log("PASS explicit closing uses the command fingerprint and unblocks the new booking version");

assert.equal(await api.prepareShortfallCover(owner, 42, 4, terms, signal), undefined);
const changed = await api.prepareShortfallCover(owner, 42, 3, newTerms, signal);
assert.notEqual(changed.key, historical.key);
assert.deepEqual(await api.readShortfallCoverCommand(owner, 42), changed);
globalThis.fetch = async (url, { method }) => {
  assert.equal(method, "GET");
  assert.equal(new URL(url).searchParams.get("terms_key"), terms.terms_key);
  return json(receipt);
};
assert.deepEqual(await api.checkShortfallCover(owner, historical, signal), { state: "saved", receipt });
assert.deepEqual(await api.readShortfallCoverCommand(owner, 42), changed);
console.log("PASS different verified terms can be confirmed after a prior receipt without discarding it");

assert.equal((await api.readShortfallCoverCommand(owner, 42)).state, "unknown");
assert.equal((await api.readShortfallCoverCommand(owner, 43)).state, "applied");
await api.setSession(null);
await api.purgeBookingCommands(owner);
const generation = await api.setSession(token, "fixture-refresh-after-deletion");
const afterDeletion = api.bookingCommandOwner(user, generation);
assert.equal(await api.readShortfallCoverCommand(afterDeletion, 42), undefined);
assert.equal(await api.readShortfallCoverCommand(afterDeletion, 43), undefined);
assert.equal(await api.readShortfallCoverCommand(afterDeletion, 44), undefined);
console.log("PASS account deletion removes unresolved commands and saved receipts from the consent namespace");
