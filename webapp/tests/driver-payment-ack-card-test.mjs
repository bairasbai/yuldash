import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { transform } from "esbuild";

const source = readFileSync(new URL("../src/components/TaxiDriverTripActions.tsx", import.meta.url), "utf8");
const section = source.match(/function DriverPaymentMethod\([\s\S]+?\n}\n/)?.[0];
assert.ok(section);
const { code } = await transform(section + "\nreturn DriverPaymentMethod;", { loader: "tsx" });
const scope = new Function("useLang", "useRef", "useState", "getAccountSession", "isAccountSession",
  "PAY_METHODS_OPEN", "acknowledgeDisplayedPayment", "React", "IconWallet", "IconCheck", code);
const revisionA = "a".repeat(64), revisionB = "b".repeat(64);
const order = { id: 42, driver_id: 7, role: "driver", payment_method: "cash", payment_changed: true,
  payment_change_revision: revisionA };
const methods = [{ code: "cash", ru: "Наличными", ba: "Наличный менән" },
  { code: "sbp", ru: "СБП", ba: "СБП" }, { code: "negotiate", ru: "Договоримся", ba: "Килешәбеҙ" }];
const find = (node, type) => {
  if (!node || typeof node !== "object") return undefined;
  return node.type === type ? node : node.children.map(child => find(child, type)).find(Boolean);
};
function fixture(lang = "ru") {
  let owner = { generation: "one", userId: 7 };
  const calls = [];
  function mount() {
    const ref = { current: false };
    const states = [false, null];
    let slot;
    const component = scope(() => ({ lang, appText: (ru, ba) => lang === "ba" ? ba : ru }), () => ref,
      () => { const at = slot++; return [states[at], value => { states[at] = value; }]; },
      () => owner, candidate => candidate === owner, methods,
      (session, sent) => new Promise(resolve => calls.push({ session, sent, resolve })),
      { createElement: (type, props, ...children) => ({ type, props, children }) }, "wallet", "check");
    return value => { slot = 0; return component({ order: value }); };
  }
  return { calls, mount, switchAccount: () => { owner = { generation: "two", userId: 7 }; } };
}
for (const lang of ["ru", "ba"]) {
  const f = fixture(lang), render = f.mount();
  for (const patch of [{ payment_change_revision: null }, { payment_method: "future" }, { driver_id: 8 }]) {
    const card = render({ ...order, ...patch });
    const button = find(card, "button");
    assert.equal(button.props.disabled, true);
    button.props.onClick();
    assert.ok(card.children.some(child => child?.props?.role === "status" &&
      child.children[0] === (lang === "ru" ? "Ждём актуальный способ оплаты." : "Актуаль түләү ысулын көтәбеҙ.")));
  }
  assert.equal(f.calls.length, 0);
  const button = find(render(order), "button");
  button.props.onClick(); button.props.onClick();
  assert.equal(f.calls.length, 1);
  assert.deepEqual(f.calls[0].sent, { orderId: 42, revision: revisionA, method: "cash" });
  f.calls[0].resolve("unconfirmed");
  await Promise.resolve();
  assert.equal(find(render(order), "button").props.disabled, false);
}
console.log("✓ RU/BA card submits the displayed payment revision once per tap and fails closed on incomplete data");

const f = fixture(), renderA = f.mount(), renderB = f.mount();
const orderB = { ...order, payment_method: "sbp", payment_change_revision: revisionB };
find(renderA(order), "button").props.onClick();
assert.equal(find(renderB(orderB), "button").props.disabled, false);
f.calls[0].resolve("acknowledged");
await Promise.resolve();
assert.equal(find(renderA(order), "button").props.disabled, true);
assert.equal(find(renderB(orderB), "button").props.disabled, false);
find(renderB(orderB), "button").props.onClick();
assert.equal(f.calls[1].sent.revision, revisionB);
f.switchAccount();
f.calls[1].resolve("changed");
await Promise.resolve();
assert.equal(find(f.mount()(orderB), "button").props.disabled, false);
assert.match(source, /<DriverPaymentMethod key=\{JSON\.stringify\(\[order\.id, order\.driver_id, order\.payment_change_revision,/);
assert.doesNotMatch(section, /onDone\(|ackPaymentMethod\(/);
console.log("✓ A late result for A cannot hide B or mutate the new login's card");
