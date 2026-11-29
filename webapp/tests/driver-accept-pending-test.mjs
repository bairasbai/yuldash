import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
import { fileURLToPath } from "node:url";

globalThis.indexedDB = new IDBFactory();
const bundle = await build({
  stdin: {
    contents: "export * from './src/utils/sessionRecord'; export * from './src/utils/driverAcceptPending';",
    resolveDir: fileURLToPath(new URL("../", import.meta.url)), loader: "ts",
  },
  bundle: true, write: false, platform: "node", format: "esm",
});
const importTab = name => import("data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text + "\n// " + name).toString("base64"));
const [first, second] = await Promise.all([importTab("first tab"), importTab("second tab")]);
const A = { generation: "A", access: "synthetic-a", refresh: "refresh-a" };
const B = { generation: "B", access: "synthetic-b", refresh: "refresh-b" };
await first.initializeSessionRecord("guest", () => A);
const deadline = "2026-11-28T13:00:21.654321+03:00";
const one = { attempt: "00000000-0000-4000-8000-000000000001", orderId: 42, deadline, offerRevision: "a".repeat(64) };
const two = { ...one, attempt: "00000000-0000-4000-8000-000000000002", offerRevision: "b".repeat(64) };
const wins = await Promise.all([
  first.reserveDriverAccept("A", { ...one, unnecessary: "not part of the saved record" }),
  second.reserveDriverAccept("A", two),
]);
assert.equal(wins.filter(Boolean).length, 1);
const winner = wins[0] ? one : two;
const loser = wins[0] ? two : one;
assert.deepEqual(await second.readDriverAcceptPending("A"), winner);
const reopened = await importTab("reopened browser context");
assert.deepEqual(await reopened.readDriverAcceptPending("A"), winner);
assert.equal(await reopened.releaseDriverAccept("A", loser.attempt), false);
console.log("✓ two tabs reserve exactly one attempt; reopen sees the exact deadline and only minimal fields");

await second.replaceSessionRecord("A", { ...A, access: "renewed-a" }, () => {});
assert.deepEqual(await first.readDriverAcceptPending("A"), winner);
assert.equal(await first.releaseDriverAccept("A", winner.attempt), true);
assert.equal(await second.reserveDriverAccept("A", loser), true);
assert.equal(await first.releaseDriverAccept("A", winner.attempt), false);
assert.deepEqual(await second.readDriverAcceptPending("A"), loser);
console.log("✓ refresh keeps the pending record; a late old result cannot clear a later attempt");

await second.replaceSessionRecord("A", B, () => {});
await assert.rejects(first.readDriverAcceptPending("A"));
await assert.rejects(first.releaseDriverAccept("A", loser.attempt));
await assert.rejects(first.reserveDriverAccept("A", one));
assert.equal(await second.readDriverAcceptPending("B"), null);
assert.equal(await second.reserveDriverAccept("B", one), true);
await second.replaceSessionRecord("B", { generation: "guest", access: null, refresh: null }, () => {});
await assert.rejects(first.readDriverAcceptPending("B"));
await assert.rejects(first.reserveDriverAccept("guest", one));
console.log("✓ account switch and logout retire the pending record and stale handles");

const C = { generation: "C", access: "synthetic-c", refresh: "refresh-c" };
await first.replaceSessionRecord("guest", C, () => {});
await assert.rejects(first.reserveDriverAccept("C", { ...one, offerRevision: "bad" }));
assert.equal(await first.readDriverAcceptPending("C"), null);
console.log("✓ invalid input fails before the record can be installed");

const D = { generation: "D", access: "synthetic-d", refresh: "refresh-d" };
await first.replaceSessionRecord("C", D, () => {});
const proven = { ...one, writeProtocol: "v3", offerProof: "c".repeat(64) };
const secondOffer = { ...two, writeProtocol: "v3", offerProof: "d".repeat(64) };
assert.equal(await first.reserveDriverAccept("D", one), true);
assert.equal(await second.reserveDriverAccept("D", secondOffer), false);
const legacyReopen = await importTab("legacy reopen");
assert.deepEqual(await legacyReopen.readDriverAcceptPending("D"), one);
assert.equal(await legacyReopen.releaseDriverAccept("D", one.attempt), true);
for (const invalid of [
  { ...one, offerProof: proven.offerProof },
  { ...one, writeProtocol: "v3" },
  { ...proven, writeProtocol: "v2" },
  { ...proven, offerProof: null },
  { ...proven, offerProof: "not-a-proof" },
  Object.assign(Object.create({ writeProtocol: "v3", offerProof: proven.offerProof }), one),
]) await assert.rejects(first.reserveDriverAccept("D", invalid));
assert.equal(await first.readDriverAcceptPending("D"), null);
assert.equal(await first.reserveDriverAccept("D", { ...proven, route: "never stored" }), true);
assert.equal(await second.reserveDriverAccept("D", secondOffer), false);
// The raw persisted shape must not match the pre-v3 validator, including after a reload.
const rawDatabase = await new Promise((resolve, reject) => {
  const req = indexedDB.open("yuldash-trip-passes-v1", 2);
  req.onsuccess = () => resolve(req.result);
  req.onerror = () => reject(req.error);
});
const key = "taxi-driver-accept-pending";
const savedRow = await new Promise((resolve, reject) => {
  const req = rawDatabase.transaction("credentials").objectStore("credentials").get(key);
  req.onsuccess = () => resolve(req.result);
  req.onerror = () => reject(req.error);
});
assert.deepEqual(savedRow, { generation: "D", intent: { format: "taxi-accept-v3", binding: proven } });
assert.equal(Object.hasOwn(savedRow.intent, "attempt"), false);
await new Promise((resolve, reject) => {
  const tx = rawDatabase.transaction("credentials", "readwrite");
  tx.oncomplete = resolve;
  tx.onabort = () => reject(tx.error);
  tx.objectStore("credentials").put({ generation: "D", intent: proven }, key);
});
const proofReopen = await importTab("proven reopen");
assert.deepEqual(await proofReopen.readDriverAcceptPending("D"), proven);
const migratedRow = await new Promise((resolve, reject) => {
  const req = rawDatabase.transaction("credentials").objectStore("credentials").get(key);
  req.onsuccess = () => resolve(req.result);
  req.onerror = () => reject(req.error);
});
assert.deepEqual(migratedRow, savedRow);
rawDatabase.close();
await first.replaceSessionRecord("D", { ...D, access: "renewed-d" }, () => {});
assert.deepEqual(await proofReopen.readDriverAcceptPending("D"), proven);
assert.equal(await proofReopen.releaseDriverAccept("D", secondOffer.attempt), false);
assert.equal(await proofReopen.releaseDriverAccept("D", proven.attempt), true);
console.log("✓ v3 keeps the original proof across reopen and refresh; legacy and malformed pairs never gain proof");

const native = readFileSync(new URL("../../android/app/src/main/java/com/yuldash/app/data/DriverAcceptPendingStore.kt", import.meta.url), "utf8");
const api = readFileSync(new URL("../../android/app/src/main/java/com/yuldash/app/data/ApiClient.kt", import.meta.url), "utf8");
assert.match(native, /putString\(DRIVER_ACCEPT_PENDING_KEY, value\.toString\(\)\)\.commit\(\)/);
assert.match(native, /getString\("scope"\) == scope/);
assert.match(native, /pending\(\)\?\.attempt != attempt/);
const access = api.slice(api.indexOf("internal fun <T : Any> driverAcceptPendingStorage("), api.indexOf("private fun sameSession("));
assert.match(access, /synchronized\(sessionLock\)/);
assert.match(access, /isCurrentSession\(generation\)[^\n]*myUserId\(\) != driverId/);
assert.match(access, /secureAuthPrefs\?\.takeIf \{ it === prefs \}/);
assert.match(api, /editor\.remove\(DRIVER_ACCEPT_PENDING_KEY\)/);
console.log("✓ Android source persists under the current encrypted login and erases on new sign-in");
