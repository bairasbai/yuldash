import assert from "node:assert/strict";
import { load, mount, REACT } from "./fake-react.mjs";

const { usePassengerCancellation, ApiError, acceptDestination, declineDestination, cancelPassengerOrder } = await load(`
  export { usePassengerCancellation } from "./src/components/usePassengerCancellation";
  export { acceptDestination, declineDestination, cancelPassengerOrder } from "./src/api/instant";
  export { ApiError } from "./src/api/client";
`, [
  [/^react$/, REACT],
  [/\/client$/, `
    export class ApiError extends Error { constructor(status) { super(); this.status = status; } }
    export const getSessionGeneration = () => globalThis.__cancel.generation;
    export const getAccountSession = () => null, isAccountSession = () => false;
    export const apiPost = (...args) => globalThis.__cancel.post(...args);
    export function apiCommand() { throw new Error("Unexpected command"); }
    export const apiGet = (...args) => globalThis.__cancel.get(...args);
  `],
]);

const base = {
  id: 18, status: "arriving", role: "passenger", cancel_fee_now_kop: 1043,
  cancel_fee_parts: { base_kop: 1000, pickup_kop: 0, waiting_kop: 43, total_kop: 1043 },
};
const raised = {
  ...base, cancel_fee_now_kop: 1245,
  cancel_fee_parts: { ...base.cancel_fee_parts, waiting_kop: 245, total_kop: 1245 },
};
const paid = { ...raised, status: "cancelled", cancel_fee_kop: 1245 };
const free = { ...paid, cancel_fee_kop: 0 };
function start(order = base, lang = "ru") {
  const h = globalThis.__cancel = {
    generation: "owner", posts: [], gets: [], receipts: [], closed: 0, refreshed: 0,
    post(...args) { this.posts.push(args); return this.reply(); },
    get(...args) { this.gets.push(args); return this.read(); },
    reply: async () => { throw new ApiError(409); }, read: async () => raised,
  };
  const c = mount(usePassengerCancellation, {
    generation: h.generation, order, enabled: true,
    appText: (ru, ba) => lang === "ru" ? ru : ba,
    onCancelled: () => h.closed++, onClosed: (row) => h.receipts.push(row),
    onRefresh: () => h.refreshed++,
  });
  c.tree.open();
  c.render().sheet.onPick("plans");
  c.render();
  return { h, c };
}

for (const lang of ["ru", "ba"]) {
  const { h, c } = start(base, lang);
  const old = c.render({ ...c.props, order: raised }).sheet;
  assert.equal(old.feeKop, 1043);
  assert.match(old.details, /0,43 ₽/);
  await Promise.all([old.onConfirm(), old.onConfirm()]);
  assert.equal(h.posts.length, 1);
  const [path, body, options] = h.posts[0];
  assert.equal(path, "/instant/orders/18/cancel");
  assert.deepEqual(body, { reason: "plans", max_cancel_fee_kop: 1043 });
  assert.equal(options._generation, "owner");
  assert.equal(h.gets.length, 1);
  assert.equal(h.gets[0][0], "/instant/orders/18");
  assert.equal(h.gets[0][1]._generation, "owner");
  const updated = c.render().sheet;
  assert.match(updated.note, lang === "ru" ? /Цена отмены выросла/ : /хаҡы артты/);
  assert.equal(updated.feeKop, 1245);
  assert.match(updated.details, /2,45 ₽/);
  await old.onConfirm();
  assert.equal(h.posts.length, 1);
  h.reply = async () => paid;
  await updated.onConfirm();
  assert.deepEqual(h.posts.map(([, b]) => b.max_cancel_fee_kop), [1043, 1245]);
  assert.deepEqual(h.receipts, [paid]);
  assert.equal(h.closed, 0);
  assert.equal(c.render().sheet, null);
  c.unmount();
  console.log("✓", lang, "Открытый диалог сохраняет цену, 409 требует нового согласия, платный итог виден");
}

{
  const { h, c } = start({ ...base, status: "searching" });
  const before = c.render({ ...c.props, order: raised }).sheet;
  assert.equal(before.feeKop, 0);
  assert.equal(before.details, "");
  h.read = async () => { throw new Error("offline"); };
  await before.onConfirm();
  assert.equal(h.posts[0][1].max_cancel_fee_kop, 0);
  assert.equal(c.render().sheet.retryRead, true);
  await before.onConfirm();
  assert.equal(h.posts.length, 1);
  h.read = async () => raised;
  await c.tree.sheet.onConfirm();
  assert.equal(h.posts.length, 1);
  assert.equal(h.gets.length, 2);
  assert.equal(c.render().sheet.feeKop, 1245);
  c.unmount();
  console.log("✓ Поиск → подача сохраняет бесплатный предел, повтор чтения не отменяет заказ");
}

for (const result of [new ApiError(503), new Error("offline"), base, { ...free, id: 19 }, { ...paid, role: "driver" }]) {
  const { h, c } = start();
  h.reply = async () => { if (result instanceof Error) throw result; return result; };
  await c.tree.sheet.onConfirm();
  assert.equal(h.closed, 0);
  assert.deepEqual(h.receipts, []);
  assert.ok(c.render().sheet.note && !c.tree.busy);
  c.unmount();
}
{
  const { h, c } = start({ ...base, status: "offered" });
  h.reply = async () => free;
  await c.tree.sheet.onConfirm();
  assert.equal(h.closed, 1);
  assert.equal(h.posts[0][1].max_cancel_fee_kop, 0);
  c.unmount();
}
console.log("✓ Ошибки, неподтверждённая отмена и чужой ответ не закрывают заказ, бесплатное подтверждение закрывает");

const timedOut = { ...free, status: "expired", cancel_reason: "scheduled_pickup_timeout" };
{
  const { h, c } = start({ ...base, status: "searching",
    scheduled_pickup_deadline: new Date(Date.now() - 1000).toISOString() });
  await c.tree.sheet.onConfirm();
  assert.deepEqual(h.posts, []);
  assert.equal(h.refreshed, 1);
  assert.equal(c.render().sheet, null);
  c.unmount();
}
for (const transport of ["post", "read"]) {
  const { h, c } = start({ ...base, status: "searching",
    scheduled_pickup_deadline: new Date(Date.now() + 10000).toISOString() });
  if (transport === "post") {
    h.reply = async () => timedOut;
    h.read = async () => { throw new Error("offline"); };
  } else {
    h.read = async () => timedOut;
  }
  await c.tree.sheet.onConfirm();
  assert.equal(h.posts.length, 1);
  assert.equal(h.gets.length, transport === "post" ? 0 : 1);
  assert.deepEqual(h.receipts, [timedOut]);
  assert.equal(h.closed, 0);
  assert.equal(c.render().sheet, null);
  c.unmount();
}
console.log("✓ Закрытие предзаказа сохраняется при позднем ответе отмены на экране поиска");

for (const change of ["order", "session", "unmount"]) {
  const { h, c } = start();
  let release;
  h.reply = () => new Promise(resolve => { release = resolve; });
  const submit = c.tree.sheet.onConfirm;
  const pending = submit();
  if (change === "order") c.render({ ...c.props, order: { ...base, id: 19 } });
  if (change === "session") h.generation = "next";
  if (change === "unmount") c.unmount();
  if (change !== "session") assert.ok(h.posts[0][2].signal.aborted);
  release(paid);
  await pending;
  await submit();
  assert.equal(h.posts.length, 1);
  assert.deepEqual(h.receipts, []);
  assert.equal(h.closed, 0);
  if (change !== "unmount") c.unmount();
}
{
  const { h, c } = start();
  let release;
  h.read = () => new Promise(resolve => { release = resolve; });
  const pending = c.tree.sheet.onConfirm();
  await new Promise(resolve => setImmediate(resolve));
  c.tree.sheet.onClose();
  release(raised);
  await pending;
  assert.equal(c.render().sheet, null);
  assert.equal(h.posts.length, 1);
  c.unmount();
}
{
  const { h, c } = start();
  h.read = async () => paid;
  await c.tree.sheet.onConfirm();
  assert.deepEqual(h.receipts, [paid]);
  assert.equal(c.render().sheet, null);
  assert.equal(h.posts.length, 1);
  c.unmount();
}
console.log("✓ Позднее чтение не открывает закрытый диалог, завершённая платная отмена сохраняет квитанцию");
{
  const { h, c } = start();
  for (const value of [-1, 0.5, Number.NaN, Number.MAX_SAFE_INTEGER + 1]) {
    assert.throws(() => cancelPassengerOrder(18, "plans", value, "owner"), RangeError);
  }
  assert.equal(h.posts.length, 0);
  h.reply = async () => ({ ok: true });
  for (const askedAt of ["2026-12-16T12:01:02.234567", ""]) {
    await declineDestination(18, "other", askedAt);
    assert.deepEqual(h.posts.at(-1), ["/instant/orders/18/destination/decline", { reason: "other", asked_at: askedAt }, { oneShot: true }]);
  }
  for (const missing of [undefined, null, "", "   "]) assert.throws(() => acceptDestination(18, missing), RangeError);
  assert.equal(h.posts.length, 2);
  const version = "2026-12-16T12:01:02.234567";
  await acceptDestination(18, version);
  assert.deepEqual(h.posts.at(-1), ["/instant/orders/18/destination/accept", { asked_at: version }, { oneShot: true }]);
  c.unmount();
}
// Commit succeeded, but its POST response vanished. The retry is a read, not another cancel.
for (const lang of ["ru", "ba"]) {
  const { h, c } = start(base, lang);
  h.reply = async () => { throw new ApiError(503); };
  h.read = async () => { throw new Error("readback delayed"); };
  await c.tree.sheet.onConfirm();
  assert.equal(h.posts.length, 1);
  assert.equal(h.gets.length, 1);
  assert.equal(c.render().sheet.retryRead, true);
  c.tree.sheet.onClose();
  assert.equal(c.render().sheet, null);
  c.tree.open();
  assert.equal(c.render().sheet.retryRead, true);
  h.read = async () => paid;
  await c.tree.sheet.onConfirm();
  assert.equal(h.posts.length, 1);
  assert.equal(h.gets.length, 2);
  assert.deepEqual(h.receipts, [paid]);
  assert.equal(c.render().sheet, null);
  c.unmount();
}
// The lookup may hang after the POST was already forwarded.
for (const lang of ["ru", "ba"]) {
  const { h, c } = start(base, lang);
  let release;
  h.reply = async () => { throw new ApiError(503); };
  h.read = () => new Promise(resolve => { release = resolve; });
  const pending = c.tree.sheet.onConfirm();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(c.render().sheet.retryRead, true);
  assert.equal(c.tree.sheet.busy, true);
  assert.equal(h.posts.length, 1);
  release(raised);
  await pending;
  assert.equal(c.render().sheet.retryRead, false);
  assert.equal(c.tree.sheet.feeKop, 1245);
  assert.equal(h.posts.length, 1);
  c.unmount();
}
delete globalThis.__cancel;
console.log("✓ После смены заказа или сессии и ухода с экрана старое подтверждение недействительно");
