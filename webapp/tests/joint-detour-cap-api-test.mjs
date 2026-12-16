import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
import { checker } from "./shallow-harness.mjs";

const t = checker();
const origin = "https://joint-cap.example.test";
const path = "/bookings/42/detour/joint-cap";
const scope = {
  pickup_proposal_id: "Посадка /?",
  pickup_proposal_version: 2,
  dropoff_proposal_id: "Төшөү &",
  dropoff_proposal_version: 2_147_483_647,
};
const receipt = {
  offer_id: "a".repeat(24),
  maximum_rubles: 0,
  pickup_proposal_version: scope.pickup_proposal_version,
  dropoff_proposal_version: scope.dropoff_proposal_version,
};
const expires_at = "2030-11-23T19:15:17.123456Z";
const offer = { ...receipt, expires_at, passenger_confirmed: false };
const confirmedOffer = { ...offer, passenger_confirmed: true };
const expectedBody = JSON.stringify({ ...scope, offer_id: receipt.offer_id, maximum_rubles: receipt.maximum_rubles });
const receiptPath = path + "/receipts/" + receipt.offer_id;
const token = id => "synthetic." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".signature";
const response = (data, status = 200) => new Response(JSON.stringify(data), { status });
const unavailable = status => response({ detail: { code: "detour_cap_unavailable" } }, status);

globalThis.indexedDB = new IDBFactory();
const storage = new Map();
globalThis.localStorage = {
  getItem: key => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, String(value)),
  removeItem: key => storage.delete(key),
};
Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
globalThis.location = { href: origin + "/" };
let reply = () => { throw new Error("unexpected fetch"); };
const requests = [];
globalThis.fetch = async (url, init) => {
  const address = new URL(url);
  assert.equal(address.origin, origin);
  requests.push({ address, init });
  return reply(address, init);
};

const { outputFiles } = await build({
  stdin: {
    contents: "export * from './src/api/jointDetourCap'; export { getAccountSession, setSession } from './src/api/client';",
    resolveDir: fileURLToPath(new URL("../", import.meta.url)),
    loader: "ts",
  },
  bundle: true, write: false, format: "esm", platform: "node",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: origin }) },
});
const api = await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64"));
await api.setSession(token(7), "synthetic-refresh");
const owner = api.getAccountSession();
assert(owner);
const signal = new AbortController().signal;
const read = (target = scope) => api.readJointDetourCap(42, owner, signal, target);
const quote = (target = scope) => api.quoteJointDetourCap(42, owner, signal, target);
const accept = (exact = receipt) => api.acceptJointDetourCap(42, owner, signal, scope, exact);
const confirm = (exact = receipt) => api.confirmJointDetourCap(42, owner, signal, scope, exact);
const history = (exact = receipt) => api.readJointDetourCapReceipt(42, owner, signal, scope, exact);
const errorWithStatus = status => error => error?.status === status;

await t.test("Подсказка принимается только как true и требует двух валидных соглашений", async () => {
  const agreed = {
    pickup: { proposal_id: scope.pickup_proposal_id, proposal_version: scope.pickup_proposal_version },
    dropoff: { proposal_id: scope.dropoff_proposal_id, proposal_version: scope.dropoff_proposal_version },
  };
  for (const flag of [undefined, null, false, 1, "true"]) {
    assert.equal(api.jointDetourCapScope({ agreements: agreed, joint_cap_enabled: flag }), null);
  }
  assert.deepEqual(api.jointDetourCapScope({ agreements: agreed, joint_cap_enabled: true }), scope);
  assert.equal(api.jointDetourCapScope({ agreements: { pickup: agreed.pickup }, joint_cap_enabled: true }), null);
  for (const version of [0, 1.5, "2", 2_147_483_648, agreed.dropoff.proposal_version]) {
    const pickup = { ...agreed.pickup, proposal_version: version };
    assert.equal(api.jointDetourCapScope({ agreements: { ...agreed, pickup }, joint_cap_enabled: true }), null);
    await assert.rejects(quote({ ...scope, pickup_proposal_version: version }), /invalid joint detour cap scope/);
  }
  const blankPickup = { ...agreed.pickup, proposal_id: " \t" };
  assert.equal(api.jointDetourCapScope({ agreements: { ...agreed, pickup: blankPickup }, joint_cap_enabled: true }), null);
  await assert.rejects(quote({ ...scope, pickup_proposal_id: blankPickup.proposal_id }), /invalid joint detour cap scope/);
  assert.equal(requests.length, 0);
});

await t.test("Приватное чтение сохраняет состояния и передаёт обе версии с кодированием ID", async () => {
  for (const state of ["available", "waiting_passenger"]) {
    reply = () => response({ state, offer });
    assert.deepEqual(await read(), { state });
  }
  reply = () => response({ state: "offered", offer });
  assert.deepEqual(await read(), {
    state: "offered", offer: { ...receipt, passenger_confirmed: false, expiresAt: Date.parse(expires_at) },
  });
  reply = () => response({ state: "confirmed", receipt });
  assert.deepEqual(await read(), { state: "confirmed", receipt });
  assert.equal(requests.length, 4);
  for (const { address, init } of requests.splice(0)) {
    assert.equal(address.pathname, path);
    assert.deepEqual(Object.fromEntries(address.searchParams), {
      pickup_proposal_id: scope.pickup_proposal_id, pickup_proposal_version: String(scope.pickup_proposal_version),
      dropoff_proposal_id: scope.dropoff_proposal_id, dropoff_proposal_version: String(scope.dropoff_proposal_version),
    });
    assert.equal(init.method, "GET");
    assert.equal(init.signal, signal);
    assert.equal(init.cache, "no-store");
    assert.equal(init.headers.Authorization, "Bearer " + token(7));
  }
});

await t.test("Оферта, согласие и ответ используют отдельные маршруты и ту же точную сумму", async () => {
  reply = () => response({ ...offer, may_decrease: true });
  const quoted = await quote();
  assert.equal(quoted.may_decrease, true);
  assert.equal(quoted.maximum_rubles, 0);
  reply = () => response({ ...confirmedOffer, may_decrease: true });
  const accepted = await accept();
  assert.equal(accepted.passenger_confirmed, true);
  assert.equal(accepted.may_decrease, true);
  reply = () => response({ ...receipt, may_decrease: true });
  assert.deepEqual(await confirm(), receipt);
  assert.deepEqual(requests.map(({ address, init }) => [address.pathname, init.method, init.body]), [
    [path + "/quote", "POST", JSON.stringify(scope)],
    [path + "/accept", "POST", expectedBody],
    [path + "/confirm", "POST", expectedBody],
  ]);
  requests.length = 0;
});

await t.test("Признак снижения читается только как true и остаётся признаком оферты", async () => {
  for (const flag of [undefined, null, false, 1, "true", true]) {
    reply = () => response({ state: "offered", offer: { ...offer, maximum_rubles: 154, may_decrease: flag } });
    assert.equal((await read()).offer.may_decrease, flag === true ? true : undefined);
  }
  reply = () => response({ state: "confirmed", receipt: { ...receipt, may_decrease: true } });
  assert.deepEqual(await read(), { state: "confirmed", receipt });
  requests.length = 0;
});

await t.test("PWA строго сверяет ID, целые рубли, обе версии и UTC-срок", async () => {
  for (const changes of [
    { offer_id: "bad" }, { maximum_rubles: true }, { maximum_rubles: "0" }, { maximum_rubles: null },
    { maximum_rubles: -1 }, { maximum_rubles: 1.5 }, { maximum_rubles: 2_147_483_648 },
    { pickup_proposal_version: 3 }, { dropoff_proposal_version: "2147483647" },
    { passenger_confirmed: "false" }, { expires_at: "2030-02-30T19:15:17Z" },
    { expires_at: "2030-11-23T19:15:17+03:00" }, { expires_at: "2030-11-23T19:15:17" },
  ]) {
    reply = () => response({ ...offer, ...changes });
    await assert.rejects(quote(), /invalid detour cap|invalid joint detour cap/);
  }
  reply = () => response({ ...offer, maximum_rubles: 2_147_483_647 });
  assert.equal((await quote()).maximum_rubles, 2_147_483_647);
  reply = () => response(offer);
  await assert.rejects(accept(), /invalid joint detour cap consent/);
  reply = () => response({ ...receipt, maximum_rubles: 1 });
  await assert.rejects(confirm(), /invalid joint detour cap receipt/);
  reply = () => response({ ...receipt, offer_id: "b".repeat(24) });
  await assert.rejects(history(), /invalid joint detour cap receipt/);
  reply = () => response({ state: "unexpected" });
  await assert.rejects(read(), /invalid joint detour cap state/);
  requests.length = 0;
});

await t.test("Выключенная оферта и отсутствие точной квитанции различаются с ошибкой чтения", async () => {
  reply = () => unavailable(409);
  assert.equal(await read(), null);
  await assert.rejects(history(), errorWithStatus(409));
  reply = () => response({}, 404);
  await assert.rejects(read(), errorWithStatus(404));
  await assert.rejects(history(), errorWithStatus(404));
  reply = () => unavailable(404);
  assert.equal(await read(), null);
  assert.equal(await history(), null);
  reply = address => address.pathname === receiptPath ? response(receipt) : unavailable(404);
  assert.equal(await read(), null);
  assert.deepEqual(await history(), receipt);
  reply = () => { throw new TypeError("synthetic connection loss"); };
  await assert.rejects(history(), errorWithStatus(0));
  assert(requests.every(({ init }) => init.method === "GET"));
  requests.length = 0;
});

await t.test("Обрыв и 401 оставляют одну отправку, ручной повтор отправляет те же байты", async () => {
  for (const [send, valid] of [[quote, offer], [accept, confirmedOffer], [confirm, receipt]]) {
    reply = () => { throw new TypeError("synthetic connection loss"); };
    await assert.rejects(send(), errorWithStatus(0));
    assert.equal(requests.length, 1);
    const first = requests.pop();
    reply = () => response({}, 401);
    await assert.rejects(send(), errorWithStatus(401));
    assert.equal(requests.length, 1);
    assert.equal(requests.pop().init.body, first.init.body);
    reply = () => response(valid);
    await send();
    assert.equal(requests.length, 1);
    const retry = requests.pop();
    assert.equal(retry.address.pathname, first.address.pathname);
    assert.equal(retry.init.body, first.init.body);
    assert.equal(retry.init.redirect, "error");
  }
});

await t.test("Запоздалый ответ и новая команда старого входа не переходят в другой аккаунт", async () => {
  let start, finish;
  const started = new Promise(resolve => { start = resolve; });
  const held = new Promise(resolve => { finish = resolve; });
  reply = () => { start(); return held; };
  const pending = confirm();
  await started;
  await api.setSession(token(8), "replacement-refresh");
  finish(response(receipt));
  await assert.rejects(pending, errorWithStatus(409));
  await assert.rejects(history(), errorWithStatus(409));
  assert.equal(requests.length, 1);
  assert.equal(requests[0].init.headers.Authorization, "Bearer " + token(7));
});

t.done();
