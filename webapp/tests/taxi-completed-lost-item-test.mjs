import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const actor = { userId: 28601, generation: "fixture-a" };
const secondActor = { userId: 28602, generation: "fixture-b" };
const order = { id: 28681, status: "done", driver_name: "Synthetic driver", driver_car: "Synthetic car", payment_method: "cash" };
const ack = { ok: true, chat_open_until: "2026-01-15T12:01:02.123456" };
const words = {
  ru: { lost: "Забыл вещь?", close: "Закрыть", receipt: "Чек и детали", skip: "Пропустить" },
  ba: { lost: "Әйбер оноттоңмо?", close: "Ябыу", receipt: "Чек һәм ентеклектәр", skip: "Үткәреп ебәреү" },
};

class FixtureError extends Error {
  constructor(status, message = "Synthetic response") { super(message); this.status = status; }
}
globalThis.neon286ApiError = FixtureError;
globalThis.fetch = async () => { throw new Error("Native network forbidden"); };

const transport = "export const ApiError=globalThis.neon286ApiError;" +
  "const test=()=>globalThis.neon286;" +
  "export const getAccountSession=()=>test().owner;" +
  "export const getSessionGeneration=()=>test().owner.generation;" +
  "export const isAccountSession=o=>o.userId===test().owner.userId&&o.generation===getSessionGeneration();" +
  "export const apiGet=()=>{throw new Error('No GET in lost-item scope');};" +
  "export const apiCommand=()=>{throw new Error('Only the scoped POST is expected');};" +
  "export async function apiPost(path,body,opts){ await test().beforeWire(); opts?.beforePost?.();" +
  "if(opts?.signal?.aborted) throw new DOMException('Fixture scope closed','AbortError');" +
  "test().wire.push({path,body,oneShot:opts?.oneShot}); return test().post(); }";
const rating = "export const useTaxiRating=()=>({stars:0,setStars:()=>{},tags:[],setTags:()=>{},sent:false," +
  "sending:false,canRate:true,submit:async()=>{},retry:()=>{},error:'',retryNeeded:false});";

function deferred() {
  let resolve, reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

async function open(language, options = {}) {
  const state = {
    owner: actor, authed: actor, wire: [], routes: [],
    beforeWire: async () => {}, post: async () => ack, ...options,
  };
  globalThis.neon286 = state;

  const Completed = await bundleComponent("src/screens/TaxiPassengerCompletedScreen.tsx", {
    real: ["/api/instant"],
    mocks: {
      "/i18n/lang": langMock(language),
      "/api/client": transport, "./client": transport,
      "/auth/AuthProvider": "export const useAuth=()=>({status:'authed',user:{id:globalThis.neon286.authed.userId}});",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/utils/useTaxiRating": rating,
      "./TaxiDriverCompletedScreen": "export const fullPriceKop=()=>12400,passengerPayKop=()=>12400;",
      "/utils/format": "export const kopExactLabel=()=> '124 ₽';export const payMethodLabel=()=> 'fixture';export const pluralRu=()=>'';",
    },
  });
  const wrapper = mount(Completed, {
    order, onClose: () => state.routes.push("close"), onNewOrder: () => state.routes.push("new"),
    onOpenReceipt: () => state.routes.push("receipt"), onOpenChat: () => state.routes.push("chat"),
  });
  const inner = wrapper.render();
  assert.equal(typeof inner.type, "function");
  const view = mount(inner.type, inner.props);
  view.render();
  await view.settle();
  const copy = words[language];
  const lost = () => button(view.tree, copy.lost);
  const close = () => all(view.tree).find(n => n.props?.["aria-label"] === copy.close);
  const receipt = () => button(view.tree, copy.receipt);
  const skip = () => button(view.tree, copy.skip);
  return { state, view, lost, close, receipt, skip };
}

for (const language of Object.keys(words)) {
  await checks.test(language + " double press leads to one confirmed chat for the current ride", async () => {
    const held = deferred();
    const f = await open(language, { post: () => held.promise });
    const press = f.lost().props.onClick;
    press();
    press();
    await f.view.settle();
    assert.equal(f.state.wire.length, 1);
    assert.deepEqual(f.state.wire[0], { path: "/instant/orders/28681/lost-item", body: undefined, oneShot: true });
    held.resolve(ack);
    await f.view.settle();
    press();
    await f.view.settle();
    assert.deepEqual(f.state.routes, ["chat"]);
    assert.equal(f.state.wire.length, 1);
    f.view.unmount();
  });
}

for (const [control, route] of [["close", "close"], ["receipt", "receipt"], ["skip", "new"]]) {
  await checks.test("an accepted response after " + control + " cannot open the chat", async () => {
    const delayed = deferred();
    const f = await open("ru", { post: () => delayed.promise });
    f.lost().props.onClick();
    await f.view.settle();
    assert.equal(f.state.wire.length, 1);
    f[control]().props.onClick();
    delayed.resolve(ack);
    await f.view.settle();
    assert.deepEqual(f.state.routes, [route]);
    f.view.unmount();
  });
}

for (const boundary of ["unmount", "owner", "close"]) {
  await checks.test("before-wire guard cancels after " + boundary, async () => {
    const delayed = deferred();
    const f = await open("ba", { beforeWire: () => delayed.promise });
    f.lost().props.onClick();
    if (boundary === "unmount") f.view.unmount();
    else if (boundary === "close") f.close().props.onClick();
    else {
      f.state.owner = secondActor;
      f.state.authed = secondActor;
      f.view.render();
    }
    delayed.resolve();
    await f.view.settle();
    assert.equal(f.state.wire.length, 0);
    assert.deepEqual(f.state.routes, boundary === "close" ? ["close"] : []);
    if (boundary !== "unmount") f.view.unmount();
  });
}

await checks.test("an accepted reply of previous owner is ignored after switch", async () => {
  const delayed = deferred();
  const f = await open("ru", { post: () => delayed.promise });
  f.lost().props.onClick();
  await f.view.settle();
  f.state.owner = secondActor;
  f.state.authed = secondActor;
  f.view.render();
  await f.view.settle();
  delayed.resolve(ack);
  await f.view.settle();
  assert.equal(f.state.wire.length, 1);
  assert.deepEqual(f.state.routes, []);
  f.view.unmount();
});

for (const invalid of [
  { ok: false },
  { ok: true, until: "2026-01-15T12:01:02" },
  { ok: true, chat_open_until: "2026-01-15" },
]) {
  await checks.test("an invalid confirmation leaves chat closed and does not repeat: " + JSON.stringify(invalid), async () => {
    const f = await open("ba", { post: async () => invalid });
    const old = f.lost().props.onClick;
    old();
    await f.view.settle();
    old();
    await f.view.settle();
    assert.equal(f.state.wire.length, 1);
    assert.deepEqual(f.state.routes, []);
    assert.ok(f.lost().props.disabled);
    assert.ok(text(all(f.view.tree).find(n => n.props?.role === "alert")));
    f.view.unmount();
  });
}

await checks.test("an explicit rejection allows only a newly rendered action", async () => {
  const f = await open("ru", { post: async () => { throw new FixtureError(403); } });
  const old = f.lost().props.onClick;
  old();
  await f.view.settle();
  old();
  await f.view.settle();
  assert.equal(f.state.wire.length, 1);
  assert.deepEqual(f.state.routes, []);
  f.state.post = async () => ack;
  f.lost().props.onClick();
  await f.view.settle();
  assert.equal(f.state.wire.length, 2);
  assert.deepEqual(f.state.routes, ["chat"]);
  f.view.unmount();
});

await checks.test("existing receipt and skip actions stay available with no synthetic command", async () => {
  const f = await open("ru");
  f.receipt().props.onClick();
  f.skip().props.onClick();
  assert.deepEqual(f.state.routes, ["receipt", "new"]);
  assert.equal(f.state.wire.length, 0);
  f.view.unmount();
});

await checks.test("a transient network failure leaves a neutral result and cannot repeat the command", async () => {
  const f = await open("ru", { post: async () => { throw new FixtureError(503); } });
  f.lost().props.onClick();
  await f.view.settle();
  assert.ok(f.lost().props.disabled);
  f.lost().props.onClick();
  await f.view.settle();
  assert.equal(f.state.wire.length, 1);
  assert.deepEqual(f.state.routes, []);
  assert.match(text(all(f.view.tree).find(n => n.props?.role === "alert")), /Не удалось подтвердить/);
  f.view.unmount();
});

await checks.test("a no-op back before the wire leaves the current screen usable", async () => {
  const held = deferred();
  const f = await open("ru", { beforeWire: () => held.promise });
  f.lost().props.onClick();
  f.close().props.onClick();
  held.resolve();
  await f.view.settle();
  assert.equal(f.state.wire.length, 0);
  assert.equal(f.lost().props.disabled, false);
  f.lost().props.onClick();
  await f.view.settle();
  assert.equal(f.state.wire.length, 1);
  assert.deepEqual(f.state.routes, ["close", "chat"]);
  f.view.unmount();
});

checks.done();
