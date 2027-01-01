import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";

const root = fileURLToPath(new URL("../", import.meta.url));
const product = await build({
  stdin: {
    contents: `export * from "./src/api/controlCall"; export * from "./src/utils/controlCallStore";`,
    resolveDir: root,
  },
  bundle: true, write: false, platform: "node", format: "esm",
  plugins: [{ name: "control-call-network", setup(build) {
    build.onResolve({ filter: /\/(controlCall|controlCallStore)$/ }, ({ path }) => ({
      path: path.endsWith("/controlCall") ? "src/api/controlCall.ts" : "src/utils/controlCallStore.ts",
      namespace: "control-call-source",
    }));
    build.onLoad({ filter: /.*/, namespace: "control-call-source" }, ({ path }) => ({
      contents: readFileSync(new URL(path, new URL("../", import.meta.url)), "utf8"),
      loader: "ts",
    }));
    build.onResolve({ filter: /^\.\/client$/ }, () => ({ path: "api", namespace: "fake" }));
    build.onLoad({ filter: /./, namespace: "fake" }, () => ({ contents: `
      export const API_BASE = "https://api.test";
      export class ApiError extends Error {
        constructor(status, message, code) { super(message); this.status = status; this.code = code; }
      }
      export const isAccountSession = owner => owner === globalThis.controlFixture.owner;
      export const apiCommand = (path, owner, opts) => globalThis.controlFixture.request(path, owner, opts);
      export const apiGet = async () => { throw new Error("unexpected contact read during recovery"); };
    ` }));
  } }],
});
const bundle = "data:text/javascript;base64," + Buffer.from(product.outputFiles[0].text).toString("base64");
const reload = seq => import(bundle + "#" + seq);
const api = await reload(1);
const owner = { generation: "session-a", userId: 12 };
const freshOwner = { generation: "session-b", userId: 12 };
const scope = { origin: "https://api.test", userId: 12, bookingId: 47, epoch: 3 };
const ordinary = "/bookings/47/control-call";
const read = "/bookings/47/role";
const review = "/bookings/47/control-call/reconciliation";
const callable = { role: "driver", status: "confirmed", control_call_required: true, control_call_epoch: 3 };
const accepted = {
  ...callable, control_call_required: false, control_call_started: true,
  no_show_at: "2030-04-10T07:10:00", no_show_wait_sec: 307,
};
const run = (command, module = api, who = owner, target = scope, pending = false) =>
  module.settleControlCall(target, who, new AbortController().signal, command, pending);
const offline = () => { throw new TypeError("Connection lost"); };
const reset = request => {
  globalThis.indexedDB = new IDBFactory();
  globalThis.controlFixture = { owner, request };
};

// No click on confirmation means no write, including on a cold start.
reset(() => assert.fail("Opening the phone had no confirmed attempt to send"));
assert.deepEqual(await run("restore"), { phase: "ready" });
assert.equal(await api.readCallAttempt(scope), null);
console.log("✓ restoring a fresh booking performs no write or request");

const sent = [];
reset(async (path, who, opts) => {
  sent.push(path);
  assert.equal(who, owner);
  if (path === read) return accepted;
  assert.equal(path, ordinary);
  assert.equal(await api.readCallAttempt(scope), "attempted", "the transaction committed before POST");
  assert.equal(opts.oneShot, true);
  assert.deepEqual(JSON.parse(opts.body), { epoch: 3 });
  return offline();
});
const secondTab = await reload(2);
const same = await Promise.all([run("confirm"), run("confirm", secondTab)]);
assert.equal(sent.filter(path => path === ordinary).length, 1);
assert.deepEqual(same.map(value => value.terms), [accepted, accepted]);
console.log("✓ two tabs send one ordinary POST and restore the server's original timer");

let reply, arrived;
const nativeLocks = Object.getOwnPropertyDescriptor(navigator, "locks");
Object.defineProperty(navigator, "locks", { configurable: true, value: undefined });
const waitForPost = new Promise(resolve => { arrived = resolve; });
const waitForReply = new Promise(resolve => { reply = resolve; });
let postFinished = false;
sent.length = 0;
reset((path, _, opts) => {
  sent.push(path);
  if (path === ordinary) {
    arrived();
    return waitForReply;
  }
  if (path === read) return postFinished ? accepted : offline();
  assert.equal(path, review);
  assert.deepEqual(JSON.parse(opts.body), { epoch: 3, continued: true });
  return { state: "pending", continued: true };
});
const inFlight = run("confirm");
await waitForPost;
assert.equal((await run("continue", secondTab)).phase, "continuing");
postFinished = true;
reply(accepted);
assert.deepEqual(await inFlight, { phase: "continued" });
assert.deepEqual(sent, [ordinary, read, read, review]);
if (nativeLocks) Object.defineProperty(navigator, "locks", nativeLocks);
else delete navigator.locks;
console.log("✓ an ordinary response cannot erase explicit continuation saved in another tab during the POST");

reset(offline);
assert.equal((await run("confirm")).phase, "pending");
assert.equal(await api.readCallAttempt({ ...scope, userId: 13 }), null);
assert.equal(await api.readCallAttempt({ ...scope, origin: "https://other.test" }), null);
assert.equal(await api.readCallAttempt({ ...scope, bookingId: 48 }), null);
assert.equal(await api.readCallAttempt({ ...scope, epoch: 4 }), null);
await assert.rejects(run("restore", secondTab, freshOwner), { name: "AbortError" });
assert.equal((await run("continue")).phase, "continuing");
assert.equal(await api.readCallAttempt(scope), "continued");
assert.equal(await api.readUnresolvedCallEpoch(scope), 3);
sent.length = 0;
globalThis.controlFixture = { owner: freshOwner, request: (path, who, opts) => {
  assert.equal(who, freshOwner);
  sent.push(path);
  if (path === read) return callable;
  assert.equal(path, review);
  assert.deepEqual(JSON.parse(opts.body), { epoch: 3, continued: true });
  return { state: "pending", continued: true };
} };
assert.equal((await run("restore", secondTab, freshOwner)).phase, "continued");
assert.deepEqual(sent, [read, review]);
console.log("✓ offline continue survives reload and same-account re-login, scoped to origin, account, booking and epoch");

reset(offline);
await run("confirm");
await run("continue");
sent.length = 0;
globalThis.controlFixture.request = (path, _, opts) => {
  sent.push(path);
  if (path === read) return accepted;
  assert.equal(path, review);
  assert.deepEqual(JSON.parse(opts.body), { epoch: 3, continued: true });
  return { state: "pending", continued: true };
};
assert.deepEqual(await run("restore", secondTab), { phase: "continued" });
assert.deepEqual(sent, [read, review], "confirmed offline continuation survives discovery of the original accepted timer");
console.log("✓ a saved explicit continuation reaches review even when readback finds the original timer");

globalThis.controlFixture.owner = freshOwner;
globalThis.controlFixture.request = path => {
  assert.equal(path, read, "a stale intent cannot write for a rescheduled booking");
  return { ...callable, control_call_epoch: 4 };
};
assert.equal((await run("restore", secondTab, freshOwner)).phase, "changed");
assert.equal(await api.readUnresolvedCallEpoch(scope), null);
assert.equal((await run("restore", secondTab, freshOwner, { ...scope, epoch: 4 })).phase, "ready");
console.log("✓ a rescheduled pickup creates a clean call cycle without replaying an old request");

reset(offline);
await run("confirm");
await run("continue");
sent.length = 0;
globalThis.controlFixture.request = (path, _, opts) => {
  sent.push(path);
  if (path === read) return { ...accepted, status: "onboard", control_call_review_pending: true };
  assert.equal(path, review);
  assert.deepEqual(JSON.parse(opts.body), { epoch: 3, continued: true });
  return { state: "pending", continued: true };
};
assert.deepEqual(await run("restore", secondTab, owner, scope, true), { phase: "continued" });
assert.deepEqual(sent, [read, review]);
console.log("✓ saved continuation reaches the same pending review after another device boards the passenger");

reset(offline);
await run("confirm");
globalThis.controlFixture.request = path => {
  assert.equal(path, read);
  return { role: "passenger", status: "cancelled", control_call_epoch: 9 };
};
assert.equal((await run("restore")).phase, "changed");
assert.equal(await api.readUnresolvedCallEpoch(scope), 3);
await assert.rejects(run("restore", api, freshOwner), { name: "AbortError" });
assert.equal(await api.readUnresolvedCallEpoch(scope), 3);
globalThis.controlFixture.request = path => {
  assert.equal(path, read);
  return { role: "driver", status: "done" };
};
assert.equal((await run("restore")).phase, "changed");
assert.equal(await api.readUnresolvedCallEpoch(scope), null);
console.log("✓ only an authorized terminal read retires the exact saved attempt and prevents offline revival");

reset(() => assert.fail("applying an already read role snapshot does not send a request"));
globalThis.document = { baseURI: "https://web.test/" };
const newer = { ...scope, epoch: 4 };
assert.equal(await api.claimCallAttempt(newer), true);
await api.retireInvalidControlCall(scope.bookingId, { role: "driver", status: "done", control_call_epoch: 3 }, owner);
assert.equal(await api.readUnresolvedCallEpoch(scope), 4, "delayed old snapshot leaves the new cycle intact");
await api.retireInvalidControlCall(scope.bookingId, { role: "driver", status: "confirmed", control_call_epoch: 5 }, owner);
assert.equal(await api.readUnresolvedCallEpoch(scope), null);
delete globalThis.document;
console.log("✓ a fresh role snapshot retires old epochs without touching a newer saved cycle");

reset((path) => {
  if (path === ordinary) return offline();
  if (path === read) return callable;
  assert.equal(path, review);
  return { state: "resolved", continued: false };
});
assert.deepEqual(await run("confirm"), { phase: "closed" });
console.log("✓ manual resolution without confirmed call never starts a timer");

reset(path => {
  assert.equal(path, read);
  return { ...accepted, control_call_review_pending: true, control_call_review_continued: true };
});
assert.deepEqual(await run("restore", api, owner, scope, true), { phase: "continued" });
console.log("✓ a pending review takes precedence over an accepted timer");

reset(path => path === ordinary ? offline() : path === read ? callable : {});
assert.deepEqual(await run("confirm"), { phase: "pending", unreachable: true });
assert.equal(await api.readCallAttempt(scope), "attempted");
console.log("✓ an incomplete review response leaves the durable attempt available for readback");

reset(() => assert.fail("a storage write failure must block the ordinary POST"));
const factory = indexedDB;
globalThis.indexedDB = { open(name, version) {
  const request = factory.open(name, version);
  request.addEventListener("success", () => {
    const db = request.result;
    const transaction = db.transaction.bind(db);
    db.transaction = (name, mode, options) => {
      assert.equal(options.durability, "strict");
      const tx = transaction(name, mode, options);
      queueMicrotask(() => tx.abort());
      return tx;
    };
  });
  return request;
} };
await assert.rejects(run("confirm"), /transaction aborted/);
console.log("✓ aborted durable transaction surfaces an error and blocks the ordinary POST");
