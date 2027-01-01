import assert from "node:assert/strict";
import { load, mount, settle, REACT, JSX, LANG } from "./fake-react.mjs";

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
const { createInstantOrder, pendingTaxiAttempt, acknowledgeTaxiAttempt, requireNoPendingTaxiAttempt, TaxiAttemptUnknown } = await load(
  'export * from "./src/api/taxiAttempt";', [[/^\.\/client$/, `
    const h = globalThis.__attempt;
    export const getAccountSession = () => h.owner;
    export const isAccountSession = o => o === h.owner;
    export async function apiPost(path, body, opts) {
      opts?.beforePost?.();
      h.calls.push([path, body, opts]);
      return path.endsWith("/attempt/v2") ? h.create() : h.close();
    }
    export async function apiGet(path, opts) {
      h.calls.push([path, null, opts]); return h.get();
    }
  `]]);
const payload = { max_price_kop: 30000, comment: "private" };
const created = { role: "passenger", id: 8, status: "expired", wait_until:null };
requireNoPendingTaxiAttempt(owner.generation);
assert.throws(() => requireNoPendingTaxiAttempt("other"), TaxiAttemptUnknown);
const readMarker = localStorage.getItem;
localStorage.getItem = () => { throw new Error("Storage unavailable"); };
try {
  assert.throws(() => requireNoPendingTaxiAttempt(owner.generation), TaxiAttemptUnknown);
} finally {
  localStorage.getItem = readMarker;
}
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
assert.throws(() => requireNoPendingTaxiAttempt(owner.generation), TaxiAttemptUnknown);
console.log("✓ Перед предзаказом пустая отметка допускает отправку, неизвестная попытка или сбой чтения закрывают её");
assert.deepEqual(calls.map(([path]) => path), ["/instant/orders/attempt/v2", "/instant/orders/close-attempt/v1"]);
assert.deepEqual(calls[1][1], { request_key: key });
h.owner = { generation: "other", userId: 9 };
assert.equal(pendingTaxiAttempt(), null);
h.owner = owner;
const timers = new Set(), originalTimers = [globalThis.setTimeout,globalThis.clearTimeout];
globalThis.setTimeout = fn => { timers.add(fn); return fn; };
globalThis.clearTimeout = fn => timers.delete(fn);
try {
  for (const phase of ["close","detail"]) {
    const delayed = Promise.withResolvers();
    h.close = () => phase === "close" ? delayed.promise : {status:"committed", order_id:8};
    h.get = () => delayed.promise;
    const result = pendingTaxiAttempt();
    await new Promise(resolve => setImmediate(resolve));
    const signal = calls.at(-1)[2].signal;
    assert.equal(timers.size, 1, phase);
    [...timers][0]();
    await assert.rejects(result);
    assert.equal(signal.aborted, true);
    await assert.rejects(createInstantOrder(payload), TaxiAttemptUnknown);
    delayed.resolve(phase === "close" ? {status:"closed",order_id:null} : created);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(store.size,1);
  }
} finally { [globalThis.setTimeout,globalThis.clearTimeout] = originalTimers; }
const readsFrom = calls.length;
h.close = () => ({ status: "committed", order_id: 8 });
for (const bad of [{ ...created, id: 10 }, { ...created, role: "driver" }, { ...created, passenger_id: 9 }, {...created,from_lat:54}]) {
  h.get = () => bad;
  await assert.rejects(pendingTaxiAttempt());
  assert.equal(store.size, 1);
}
h.get = () => created;
const restored = pendingTaxiAttempt();
assert.equal(pendingTaxiAttempt(), restored);
assert.deepEqual(await restored, created);
assert.ok(calls.slice(readsFrom).every(([path])=>path==="/instant/orders/8"),"known ID retries only GET");
assert.equal(calls.at(-1)[0], "/instant/orders/8");
assert.equal(store.size, 1);
acknowledgeTaxiAttempt({ ...created });
assert.equal(store.size, 1);
acknowledgeTaxiAttempt(created);
assert.equal(store.size, 0);
assert.equal(calls.filter(([path]) => path.endsWith("/attempt/v2")).length, 1);
console.log("✓ Потеря ответа, повтор, чужой заказ и восстановление завершённого поиска");

const blockedAtPost = new Error("Pre-order awaits verification");
const callsBeforeBlock = calls.length;
await assert.rejects(createInstantOrder(payload, () => { throw blockedAtPost; }), blockedAtPost);
assert.equal(calls.length, callsBeforeBlock);
assert.equal(store.size, 0);
assert.equal(pendingTaxiAttempt(), null);
console.log("✓ Блокировка до fetch не отправляет заказ и освобождает попытку");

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
  'export { createScheduledOrder, activateScheduled, acceptOrder, fetchMyOrders } from "./src/api/instant";',
  [[/^\.\/client$/, `
    export const apiPost = (path, body, opts) => ({ path, body, opts });
    export const apiGet = async path => { globalThis.__attempt.path = path; return globalThis.__attempt.rows; };
    export const apiCommand = () => {};
    export const getAccountSession = () => ({userId:7, generation:"one"}), isAccountSession = () => true;
  `]]);
const ride = {id:91, role:"passenger", status:"accepted", passenger_id:7};
h.rows = [{...ride, status:"expired"}];
await assert.rejects(() => commands.fetchMyOrders(5, undefined, true), "Missing wait_until cannot end a queue");
assert.equal(await commands.fetchMyOrders(5), h.rows);
for (const wait_until of [null, "2031-01-01T00:00:00", "2031-01-01T00:00:00+05:00"]) {
  h.rows = [{...ride, status:"expired", wait_until}];
  assert.equal(await commands.fetchMyOrders(5, undefined, true), h.rows);
}
for (const wait_until of ["garbage", "", 42]) {
  h.rows = [{...ride, status:"expired", wait_until}];
  await assert.rejects(() => commands.fetchMyOrders(5, undefined, true));
}
for (const point of [{from_lat:"broken"}, {from_lng:181}, {to_lat:91}, {to_lng:"58.317"}, {from_lat:54.735}, {to_lat:null,to_lng:58}]) {
  h.rows = [{...ride,...point}];
  await assert.rejects(() => commands.fetchMyOrders(5, undefined, true), "Unreadable route point must not replace the order");
}
for (const rows of [[], [ride], [{...ride,status:"scheduled"}], [{...ride,status:"expired",wait_until:"2031-01-01T00:00:00Z"}]]) {
  h.rows = rows;
  assert.deepEqual(await commands.fetchMyOrders(5, undefined, true), rows);
  assert.equal(h.path, "/instant/orders/mine?limit=5&active_first=true");
}
for (const rows of [[{}], null, {}, [ride, null], ...[{id:0}, {role:"driver"}, {passenger_id:8}, {status:"other"}].map(change => [{...ride,...change}])]) {
  h.rows = rows;
  await assert.rejects(() => commands.fetchMyOrders(5, undefined, true));
  assert.equal(await commands.fetchMyOrders(5), rows);
}
const scheduled = commands.createScheduledOrder({ ...payload, scheduled_at: "2030-01-01T11:00:00Z" });
assert.equal(scheduled.path, "/instant/scheduled/v2");
assert.equal(scheduled.body.max_price_kop, 30000);
for (const command of [scheduled, commands.activateScheduled(7), commands.acceptOrder(7)]) {
  assert.equal(command.opts.oneShot, true, command.path);
}
console.log("✓ Предзаказ, активация и принятие отключают повтор после 401");

const { default: ActiveTaxiBar } = await load("src/components/ActiveTaxiBar.tsx", [
  [/^react$/, REACT], [/^react\/jsx-runtime$/, JSX], [/i18n\/lang$/, LANG],
  [/react-router-dom$/, "export const useNavigate = () => () => {};"],
  [/auth\/AuthProvider$/, 'export const useAuth = () => ({status:"authed",user:{role:"passenger",id:7}});'],
  [/\/client$/, `
    export const getSessionGeneration = () => globalThis.__bar.generation;
    export const getAccountSession = () => ({generation:getSessionGeneration(), userId:7}), isAccountSession = () => true;
    export const apiPost = () => { throw Error("Unexpected POST"); }, apiCommand = apiPost;
    export const apiGet = path => {
      if (path.startsWith("/instant/orders/mine")) return globalThis.__bar.list(path);
      return globalThis.__bar.detail(Number(path.split("/").at(-1)));
    };
  `],
  [/navSignals$/, `
    export const getActiveOrderSnapshot = () => globalThis.__bar.order;
    export const useActiveTaxiOrder = getActiveOrderSnapshot;
    export const setActiveTaxiOrder = order => { globalThis.__bar.order = order; };
  `],
  [/useVisibleInterval$/, "export const useVisibleInterval = (_, tick) => { globalThis.__bar.tick = tick; };"],
  [/Icons$/, "export const IconCar = () => null, IconChevron = IconCar;"],
]);
for (const scenario of ["restore", "new-order", "new-session", "new-stage"]) {
  const read = Promise.withResolvers();
  const bar = globalThis.__bar = {
    generation:"one", order:scenario === "new-stage" ? ride : null,
    list(path) {
      assert.equal(path, "/instant/orders/mine?limit=8&active_first=true");
      return read.promise;
    },
    detail(id) { assert.equal(id, ride.id); return read.promise; },
  };
  const view = mount(ActiveTaxiBar, {visible:true});
  if (scenario === "new-order") bar.order = {...ride, id:92};
  if (scenario === "new-stage") bar.order = {...ride, status:"onboard"};
  if (scenario === "new-session") bar.generation = "two";
  const expected = scenario === "restore" ? ride : bar.order;
  read.resolve(scenario === "new-stage" ? ride : [ride]);
  await settle(view);
  assert.equal(bar.order, expected, scenario);
  view.unmount();
}
console.log("✓ Полоса находит активную поездку и сохраняет новый заказ, сеанс и стадию");

for (const status of [null, undefined, "unknown", "cancelled", "done", "expired", "scheduled", "searching"]) {
  const bar = globalThis.__bar = {
    generation:"one", order:ride,
    detail: async () => status === undefined ? {id:91, role:"passenger"} : {...ride, status, wait_until:null},
  };
  const view = mount(ActiveTaxiBar, {visible:true});
  await settle(view);
  assert.equal(bar.order, status == null || status === "unknown" ? ride : null, "status=" + status);
  view.unmount();
}
console.log("✓ Неизвестный статус не скрывает поездку, подтверждённый конец снимает полосу");

{
  const bar = globalThis.__bar = { generation:"one", order:ride, detail:async () => ({...ride, status:"expired"}) };
  const view = mount(ActiveTaxiBar, {visible:true});
  await settle(view);
  assert.equal(bar.order, ride, "Missing queue deadline cannot release a known order");
  view.unmount();
}

for (const failed of [false, true]) {
  const older = Promise.withResolvers(), newer = Promise.withResolvers();
  const reads = [older, newer];
  const bar = globalThis.__bar = {generation:"one", order:null, list:() => reads.shift().promise};
  const view = mount(ActiveTaxiBar, {visible:true});
  bar.tick();
  if (failed) newer.reject(Error("offline"));
  else newer.resolve([]);
  await settle(view);
  older.resolve([ride]);
  await settle(view);
  assert.equal(bar.order, failed ? ride : null, "Only successful newer reads retire an older list");
  view.unmount();
}
