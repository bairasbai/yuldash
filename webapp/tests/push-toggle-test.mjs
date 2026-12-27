import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount } from "./shallow-harness.mjs";

const t = checker();
const Toggle = await bundleComponent("src/components/PushToggle.tsx", {
  mocks: {
    "/i18n/lang": langMock("ru"),
    "/api/client": "export const getSessionGeneration = () => globalThis.__pushToggleCase.generation;",
    "/push/webPush": `
      export const isIos = () => false, isStandalone = () => false;
      export const pushSupported = () => true, permission = () => "granted", vapidKey = () => "fixture";
      export const isWebPushEnabled = () => globalThis.__pushToggleCase.enabled;
      export const restoreWebPushEnabled = () => globalThis.__pushToggleCase.restore?.() ?? Promise.resolve(globalThis.__pushToggleCase.enabled);
      export const enableWebPush = () => globalThis.__pushToggleCase.call("enable");
      export const disableWebPush = () => globalThis.__pushToggleCase.call("disable");
    `,
  },
});

const message = view => all(view.tree).find(node => String(node.props?.className ?? "").startsWith("push-block__msg"));

await t.test("a second push action cannot start before the first promise settles", async () => {
  const calls = [];
  let release;
  const action = new Promise(resolve => { release = resolve; });
  globalThis.__pushToggleCase = {
    generation: "first", enabled: null,
    call: method => { calls.push(method); return action; },
  };
  const h = mount(Toggle);
  try {
    h.render();
    const enable = button(h.tree, "Включить пуши");
    const disable = button(h.tree, "Выключить пуши");
    const first = enable.props.onClick();
    disable?.props.onClick();
    enable.props.onClick();
    assert.deepEqual(calls, ["enable"]);
    release("error");
    await first;
    await h.settle();
    assert.equal(message(h)?.props.role, "alert");
    assert.equal(button(h.tree, "Включить пуши").props.disabled, false);
  } finally {
    release("error");
    h.unmount();
    delete globalThis.__pushToggleCase;
  }
});

await t.test("a late push result cannot publish into the new session", async () => {
  const calls = [];
  let release;
  const action = new Promise(resolve => { release = resolve; });
  const fixture = globalThis.__pushToggleCase = {
    generation: "first", enabled: true,
    call: method => {
      calls.push(method);
      return method === "disable" ? action : Promise.resolve("error");
    },
  };
  const h = mount(Toggle);
  try {
    h.render();
    const oldCallback = button(h.tree, "Выключить пуши").props.onClick;
    const old = oldCallback();
    fixture.generation = "second";
    fixture.enabled = false;
    oldCallback();
    await h.settle();
    h.render();
    await h.settle();
    assert.deepEqual(calls, ["disable"]);
    assert.ok(button(h.tree, "Включить пуши"));
    release(true);
    await old;
    await h.settle();
    assert.equal(message(h), undefined);
    await button(h.tree, "Включить пуши").props.onClick();
    await h.settle();
    assert.deepEqual(calls, ["disable", "enable"]);
    assert.equal(message(h)?.props.role, "alert");
  } finally {
    release(false);
    h.unmount();
    delete globalThis.__pushToggleCase;
  }
});


await t.test("a late restored indicator cannot overwrite a completed disable", async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  globalThis.__pushToggleCase = {
    generation: "same", enabled: null, restore: () => pending,
    call: async method => { assert.equal(method, "disable"); return true; },
  };
  const view = mount(Toggle);
  try {
    view.render();
    await button(view.tree, "Выключить пуши").props.onClick();
    await view.settle();
    release(true);
    await view.settle();
    assert.ok(button(view.tree, "Включить пуши"));
    assert.equal(button(view.tree, "Выключить пуши"), undefined);
  } finally { release(true); view.unmount(); delete globalThis.__pushToggleCase; }
});

await t.test("a pending subscription confirmed after reload exposes the disable action", async () => {
  globalThis.__pushToggleCase = {
    generation: "same", enabled: false, restore: async () => true,
    call: async () => false,
  };
  const view = mount(Toggle);
  try {
    view.render();
    await view.settle();
    assert.ok(button(view.tree, "Выключить пуши"));
  } finally { view.unmount(); delete globalThis.__pushToggleCase; }
});

t.done();
