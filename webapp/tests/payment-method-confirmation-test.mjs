import assert from "node:assert/strict";
import { test } from "node:test";
import { all, bundleComponent, langMock, mount } from "./shallow-harness.mjs";

const codes = ["cash", "sbp", "negotiate"];
class PaymentChangeFixtureError extends Error {
  constructor(status) { super("Отказ"); this.status = status; }
}
globalThis.PaymentChangeFixtureError = PaymentChangeFixtureError;
let serial = 0;
const checked = (name, exercise) => test(name, async () => {
  await exercise();
  console.log("✓ " + name);
});
const deferred = () => {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
};

async function scenario(run, options = {}) {
  const f = globalThis.paymentChangeFixture = {
    id: 11, order: { id: 11, role: "passenger", payment_method: "cash" },
    generation: "fixture-" + ++serial, userId: 19, resolvedMethod: "cash", requests: [], reads: [], saved: [],
    preflight() { return { id: this.id, role: "passenger", status: "accepted", payment_method: this.resolvedMethod }; },
    respond(_id, method) { this.resolvedMethod = method; return { payment_method: method }; },
    ...options,
  };
  const Screen = await bundleComponent("src/screens/PaymentMethodsScreen.tsx", {
    real: ["/utils/useTaxiPaymentChange"],
    mocks: {
      "react-router-dom": "export const useSearchParams=()=>[new URLSearchParams(globalThis.paymentChangeFixture.id ? {orderId:String(globalThis.paymentChangeFixture.id)} : {})];export const useNavigate=()=>()=>{};",
      "/i18n/lang": langMock(options.lang ?? "ru"),
      "/navSignals": "export const useActiveTaxiOrder=()=>globalThis.paymentChangeFixture.order;",
      "/analytics": "export const track=()=>{};",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/components/PayMethodPicker": `const f=()=>globalThis.paymentChangeFixture;
        export const PAY_METHODS_OPEN=[{code:"cash",ru:"Наличные",ba:"Аҡса"},{code:"sbp",ru:"СБП",ba:"СБП"},{code:"negotiate",ru:"Договор",ba:"Килешеү"}];
        export const PAY_METHODS_SOON=[];
        export const rememberedPayMethod=()=>f().saved.at(-1) ?? "negotiate";
        export const rememberPayMethod=method=>f().saved.push(method);`,
      "/api/client": `const f=()=>globalThis.paymentChangeFixture;
        export const ApiError = globalThis.PaymentChangeFixtureError;
        export const getSessionGeneration=()=>f().generation;
        export const getAccountSession=()=>({generation:f().generation,userId:f().userId});
        export const isAccountSession=owner=>owner?.generation===f().generation&&owner?.userId===f().userId;
        export async function apiCommand(path,owner,options) {
          if(options.method!=="GET" || !isAccountSession(owner)) throw new Error("Incorrect verification");
          f().reads.push(path);
          return f().preflight();
        }
`,
      "/api/instant": `export async function setPaymentMethod(id,method,owner,beforePost) {
          const f=globalThis.paymentChangeFixture;
          if(f.beforeSend) await f.beforeSend();
          beforePost();
          if(owner.generation!==f.generation || owner.userId!==f.userId) throw new Error("Wrong owner");
          f.requests.push([id,method]);
          return f.respond(id,method);
        }`,
    },
  });
  const view = mount(Screen);
  try {
    view.render();
    await run(view, f);
  } finally {
    view.unmount();
    delete globalThis.paymentChangeFixture;
  }
}

const rows = view => all(view.tree).filter(node =>
  node.type === "button" && String(node.props.className).startsWith("pay-method-row"));
const selected = view => codes.filter((_code, index) => rows(view)[index].props["aria-pressed"]);
const notice = view => all(view.tree).find(node => node.props?.role === "alert");
const check = view => all(view.tree).find(node => node.type === "button" &&
  ["Проверить способ оплаты", "Түләү ысулын тикшерергә"].includes(node.props.children));
const tick = () => new Promise(resolve => setImmediate(resolve));

await checked("An explicit order does not display another order's method", () => scenario((view, f) => {
  assert.deepEqual(selected(view), []);
  assert.deepEqual(f.requests, []);
}, { id: 22 }));

await checked("Two choices in the same render can reserve only one command", () => scenario(async (view, f) => {
  const release = deferred();
  f.respond = () => release.promise;
  const [cash, sbp, negotiate] = rows(view);
  assert.equal(cash.props["aria-pressed"], true);
  const first = sbp.props.onClick();
  const duplicate = negotiate.props.onClick();
  await tick();
  assert.deepEqual(f.requests, [[11, "sbp"]]);
  f.resolvedMethod = "sbp";
  release.resolve({ payment_method: "sbp" });
  await Promise.all([first, duplicate]);
  view.render();
  assert.deepEqual(selected(view), ["sbp"]);
  assert.deepEqual(f.saved, ["sbp"]);
}));

for (const lang of ["ru", "ba"]) await checked("Only a new read can resolve a lost payment reply in " + lang,
  () => scenario(async (view, f) => {
    f.respond = () => { throw new Error("Disconnected after synthetic payment write"); };
    await rows(view)[1].props.onClick();
    f.order = { ...f.order, payment_method: "sbp" }; // A previously issued poll can arrive after the write.
    view.render();
    assert.deepEqual(selected(view), []);
    assert(rows(view).every(row => row.props.disabled));
    assert.equal(all(notice(view)).find(node => node.type === "strong").props.children,
      lang === "ru" ? "Не удалось подтвердить изменение" : "Үҙгәреште раҫлап булманы");
    check(view).props.onClick();
    await tick();
    view.render();
    assert(notice(view), "A mismatching read must leave uncertainty in place");
    f.resolvedMethod = "sbp";
    check(view).props.onClick();
    await tick();
    view.render();
    assert.deepEqual(selected(view), ["sbp"]);
    assert.equal(notice(view), undefined);
    assert.deepEqual(f.requests, [[11, "sbp"]]);
    assert.deepEqual(f.reads, Array(3).fill("/instant/orders/11"));
    assert.deepEqual(f.saved, []);
  }, { lang }));

await checked("Declining a second change keeps the method confirmed by the first", () => scenario(async (view, f) => {
  await rows(view)[1].props.onClick();
  f.respond = () => { throw new PaymentChangeFixtureError(409); };
  view.render();
  await rows(view)[2].props.onClick();
  view.render();
  assert.deepEqual(selected(view), ["sbp"]);
  assert(rows(view).every(row => !row.props.disabled));
  assert.deepEqual(f.requests, [[11, "sbp"], [11, "negotiate"]]);
  assert.deepEqual(f.saved, ["sbp"]);
}));

await checked("A reply for a different method cannot confirm the attempt", () => scenario(async (view, f) => {
  f.respond = () => ({ payment_method: "cash" });
  await rows(view)[1].props.onClick();
  view.render();
  assert(notice(view));
  assert.deepEqual(selected(view), []);
  assert.deepEqual(f.saved, []);
}));

for (const boundary of ["order", "owner", "unmount"]) await checked("Queued write respects changed " + boundary,
  () => scenario(async (view, f) => {
    const go = deferred();
    f.beforeSend = () => go.promise;
    const pending = rows(view)[1].props.onClick();
    await tick();
    if (boundary === "order") {
      f.id = 22;
      view.render();
    } else if (boundary === "owner") {
      f.userId++;
      f.generation += "-new";
      view.render();
    } else {
      view.unmount();
    }
    go.resolve();
    await pending;
    assert.deepEqual(f.requests, []);
    assert.deepEqual(f.saved, []);
  }));

await checked("An owner swap after dispatch prevents saving a late preference", () => scenario(async (view, f) => {
  const go = deferred();
  f.respond = () => go.promise;
  const pending = rows(view)[1].props.onClick();
  await tick();
  assert.deepEqual(f.requests, [[11, "sbp"]]);
  f.userId++;
  f.generation += "-new";
  view.render();
  go.resolve({ payment_method: "sbp" });
  await pending;
  view.render();
  assert.deepEqual(f.saved, []);
  assert.deepEqual(selected(view), ["cash"]);
}));

await checked("A driver snapshot cannot authorize this passenger mutation", () => scenario(async (view, f) => {
  await rows(view)[1].props.onClick();
  view.render();
  assert(notice(view));
  assert.deepEqual(f.requests, []);
  assert.deepEqual(f.saved, []);
}, { preflight() { return { id: 11, role: "driver", payment_method: "cash" }; } }));

await checked("The preference for a future trip remains local", () => scenario(async (view, f) => {
  await rows(view)[1].props.onClick();
  view.render();
  assert.deepEqual(selected(view), ["sbp"]);
  assert.deepEqual(f.saved, ["sbp"]);
  assert.deepEqual(f.reads, []);
  assert.deepEqual(f.requests, []);
}, { id: 0, order: null }));


await checked("An older SBP poll cannot replace cash confirmed by the later POST", () => scenario(async (view, f) => {
  await rows(view)[1].props.onClick();
  view.render();
  await tick();
  await rows(view)[0].props.onClick();
  view.render();
  assert.deepEqual(selected(view), ["cash"]);
  f.order = { ...f.order, payment_method: "sbp" };
  view.render();
  assert.deepEqual(selected(view), ["cash"]);
  await tick();
  view.render();
  assert.deepEqual(selected(view), ["cash"]);
  assert.deepEqual(f.requests, [[11, "sbp"], [11, "cash"]]);
}));

await checked("After rejection an observed change is reconciled with a fresh owner-scoped read", () => scenario(async (view, f) => {
  await rows(view)[1].props.onClick();
  view.render();
  await tick();
  f.respond = () => { throw new PaymentChangeFixtureError(409); };
  await rows(view)[2].props.onClick();
  f.resolvedMethod = "negotiate";
  f.order = { ...f.order, payment_method: "negotiate" };
  view.render();
  await tick();
  view.render();
  assert.deepEqual(selected(view), ["negotiate"]);
  assert.deepEqual(f.requests, [[11, "sbp"], [11, "negotiate"]]);
}));


await checked("A later equal snapshot retries a failed read without repeating the payment write", () => scenario(async (view, f) => {
  f.respond = () => { throw new PaymentChangeFixtureError(409); };
  await rows(view)[2].props.onClick();
  const originalRead = f.preflight;
  f.preflight = () => { throw new Error("One failed reconciliation"); };
  f.order = { ...f.order, payment_method: "sbp" };
  view.render();
  await tick();
  view.render();
  assert.deepEqual(selected(view), ["cash"]);

  f.preflight = originalRead;
  f.resolvedMethod = "sbp";
  f.order = { ...f.order }; // Different snapshot, same method.
  view.render();
  await tick();
  view.render();
  assert.deepEqual(selected(view), ["sbp"]);
  assert.deepEqual(f.requests, [[11, "negotiate"]]);
}));
