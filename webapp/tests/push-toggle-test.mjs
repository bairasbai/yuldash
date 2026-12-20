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

t.done();
