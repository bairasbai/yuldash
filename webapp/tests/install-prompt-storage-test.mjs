import assert from "node:assert/strict";
import { bundleComponent, button, checker, mount } from "./shallow-harness.mjs";

const InstallPrompt = await bundleComponent("src/components/InstallPrompt.tsx", {
  mocks: {
    "/i18n/lang": "export const useLang = () => ({ t: key => key });",
    "/analytics": `
      export const trackOnce = () => {
        if (globalThis.__installPromptFixture.analyticsUnavailable) throw new Error("analytics unavailable");
      };
      export const track = trackOnce;
    `,
  },
});
const t = checker();

async function scenario({ storageUnavailable = false, analyticsUnavailable = false, later = false, saved = false }) {
  const previous = Object.fromEntries(["window", "navigator", "localStorage"].map(key => [
    key, Object.getOwnPropertyDescriptor(globalThis, key),
  ]));
  const events = new EventTarget();
  const navigator = { standalone: false, userAgent: "Chromium", platform: "Linux", maxTouchPoints: 0 };
  globalThis.window = Object.assign(events, {
    matchMedia: () => ({ matches: false }),
    navigator,
  });
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: navigator });
  globalThis.__installPromptFixture = { analyticsUnavailable };
  let remembered = saved;
  globalThis.localStorage = {
    getItem: () => {
      if (storageUnavailable) throw new Error("storage unavailable");
      return remembered ? "1" : null;
    },
    setItem: () => {
      if (storageUnavailable) throw new Error("storage unavailable");
      remembered = true;
    },
  };
  const h = mount(InstallPrompt);
  const createEvent = () => new Event("beforeinstallprompt", { cancelable: true });
  try {
    h.render();
    let prompted = 0;
    const event = Object.assign(createEvent(), {
      prompt: async () => { prompted++; },
      userChoice: Promise.resolve({ outcome: "accepted" }),
    });
    events.dispatchEvent(event);
    await h.settle();
    if (saved) {
      assert.equal(h.tree, null);
      assert.equal(event.defaultPrevented, false);
      return;
    }
    assert.ok(h.tree);
    assert.equal(event.defaultPrevented, true);
    const action = button(h.tree, later ? "installLater" : "installBtn");
    assert.ok(action);
    await action.props.onClick();
    await h.settle();
    assert.equal(h.tree, null);
    assert.equal(prompted, later ? 0 : 1);
    assert.equal(remembered, !storageUnavailable);
  } finally {
    h.unmount();
    const event = createEvent();
    events.dispatchEvent(event);
    assert.equal(event.defaultPrevented, false);
    for (const [key, descriptor] of Object.entries(previous)) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
    delete globalThis.__installPromptFixture;
  }
}

await t.test("unavailable preference does not break the install event or Later", () =>
  scenario({ storageUnavailable: true, later: true }));
await t.test("unavailable analytics does not interrupt the install", () =>
  scenario({ analyticsUnavailable: true }));
await t.test("a stored dismissal still suppresses the install prompt", () => scenario({ saved: true }));
t.done();
