import assert from "node:assert/strict";
import { load } from "./fake-react.mjs";

const calls = [];
const store = new Map();
const owner = { userId: 7, generation: "one" };
const h = globalThis.__attempt = { owner, calls };
Object.defineProperty(globalThis, "navigator", { configurable: true, value: {
  locks: { request: (_name, _opts, task) => task({}) },
}});
Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
  getItem: k => store.get(k) ?? null, setItem: (k,v) => store.set(k,v), removeItem: k => store.delete(k),
}});
const { createInstantOrder, pendingTaxiAttempt, acknowledgeTaxiAttempt, TaxiAttemptUnknown } = await load(
  'export * from "./src/api/taxiAttempt";', [[/^\.\/client$/, `
    const h = globalThis.__attempt;
    export const getAccountSession = () => h.owner;
    export const isAccountSession = o => o === h.owner;
    export async function apiPost(path, body, opts) {
      h.calls.push([path, body, opts]);
      return path.endsWith("/attempt/v2") ? h.create() : h.close();
    }
    export async function apiGet(path, opts) {
      h.calls.push([path, null, opts]); return h.get();
    }
  `]]);
const payload = { max_price_kop: 30000, comment: "private" };
const created = { role: "passenger", id: 8, status: "expired" };
const lost = () => { throw Error("offline"); };
h.create = () => {
  const [key] = store.values();
  assert.match(key, /^[0-9a-f-]{14}4[0-9a-f-]{21}$/);
  assert.equal(calls.at(-1)[1].request_key, key);
  assert.equal(calls.at(-1)[1].max_price_kop, 30000);
  assert.equal(calls.at(-1)[2].oneShot, true);
  return lost();
};
h.close = lost;
await assert.rejects(createInstantOrder(payload), TaxiAttemptUnknown);
assert.equal(store.size, 1);
const [key] = store.values();
assert.deepEqual(calls.map(([path]) => path), ["/instant/orders/attempt/v2", "/instant/orders/close-attempt/v1"]);
assert.deepEqual(calls[1][1], { request_key: key });
h.owner = { generation: "other", userId: 9 };
assert.equal(pendingTaxiAttempt(), null);
h.owner = owner;
h.close = () => ({ status: "committed", order_id: 8 });
for (const bad of [{ ...created, id: 10 }, { ...created, role: "driver" }, { ...created, passenger_id: 9 }]) {
  h.get = () => bad;
  await assert.rejects(pendingTaxiAttempt());
  assert.equal(store.size, 1);
}
h.get = () => created;
const restored = pendingTaxiAttempt();
assert.equal(pendingTaxiAttempt(), restored);
assert.deepEqual(await restored, created);
assert.equal(calls.at(-1)[0], "/instant/orders/8");
assert.equal(store.size, 1);
acknowledgeTaxiAttempt({ ...created });
assert.equal(store.size, 1);
acknowledgeTaxiAttempt(created);
assert.equal(store.size, 0);
assert.equal(calls.filter(([path]) => path.endsWith("/attempt/v2")).length, 1);
console.log("✓ Потеря ответа, повтор, чужой заказ и восстановление завершённого поиска");

h.close = () => ({ status: "closed", order_id: null });
await assert.rejects(createInstantOrder(payload), /offline/);
assert.equal(store.size, 0);
h.create = () => ({ ...created });
const late = await createInstantOrder(payload);
assert.equal(store.size, 1);
const [slot] = store.keys();
store.set(slot, crypto.randomUUID());
acknowledgeTaxiAttempt(late);
assert.equal(store.size, 1);
store.clear();
h.create = () => { h.owner = null; return created; };
const before = calls.length;
await assert.rejects(createInstantOrder(payload), TaxiAttemptUnknown);
assert.equal(calls.length, before + 1);
assert.equal(store.size, 1);
console.log("✓ Закрытие попытки и смена сессии не отправляют новый заказ");

const commands = await load(
  'export { createScheduledOrder, activateScheduled, acceptOrder } from "./src/api/instant";',
  [[/^\.\/client$/, `
    export const apiPost = (path, body, opts) => ({ path, body, opts });
    export const apiGet = () => {}, apiCommand = () => {};
    export const getAccountSession = () => null, isAccountSession = () => false;
  `]]);
const scheduled = commands.createScheduledOrder({ ...payload, scheduled_at: "2030-01-01T11:00:00Z" });
assert.equal(scheduled.path, "/instant/scheduled/v2");
assert.equal(scheduled.body.max_price_kop, 30000);
for (const command of [scheduled, commands.activateScheduled(7), commands.acceptOrder(7)]) {
  assert.equal(command.opts.oneShot, true, command.path);
}
console.log("✓ Предзаказ, активация и принятие отключают повтор после 401");
