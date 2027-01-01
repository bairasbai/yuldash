import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import ts from "typescript";

const source = readFileSync(new URL("../components/analytics.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const key = "yuldash_analytics_choice";

function memoryStorage(data, blocked = {}) {
  return {
    getItem(key) {
      if (blocked.read) throw new Error("storage read unavailable");
      return data.get(key) ?? null;
    },
    setItem(key, value) {
      if (blocked.write) throw new Error("storage write unavailable");
      data.set(key, value);
    },
    removeItem(key) {
      if (blocked.remove) throw new Error("storage remove unavailable");
      data.delete(key);
    },
  };
}

function setup({
  saved, blocked, data = new Map([["yuldash_cookie_ok", "1"]]),
  sessionData = new Map(), sessionBlocked, channelFactory, id = "42",
} = {}) {
  const counterCalls = [];
  const scripts = [];
  if (saved) data.set(key, saved);

  const window = new EventTarget();
  if (channelFactory) window.BroadcastChannel = channelFactory;
  window.localStorage = memoryStorage(data, blocked);
  window.sessionStorage = memoryStorage(sessionData, sessionBlocked);
  const document = {
    createElement(tag) {
      assert.equal(tag, "script");
      return { remove() { this.removed = true; } };
    },
    head: {
      append(script) { scripts.push(script); },
    },
  };

  const exports = {};
  let cleanup;
  runInNewContext(compiled, {
    exports,
    window,
    document,
    Event,
    require(module) {
      if (module === "./config") return { METRIKA_ID: id };
      assert.equal(module, "react");
      return {
        useEffect(effect) { cleanup = effect(); },
        useSyncExternalStore(_subscribe, getSnapshot) { return getSnapshot(); },
      };
    },
  });

  return {
    ...exports,
    window,
    scripts,
    data,
    sessionData,
    mount() { exports.LandingAnalytics(); },
    unmount() { cleanup?.(); },
    loadTag(index = 0) {
      window.ym = (...args) => counterCalls.push(args);
      scripts[index].onload();
    },
    commands() { return counterCalls.map((call) => call[1]); },
    storageChoice(value, notify = true) {
      if (value === null) data.delete(key);
      else data.set(key, value);
      if (!notify) return;
      const event = new Event("storage");
      event.key = key;
      event.newValue = value;
      window.dispatchEvent(event);
    },
  };
}

test("legacy acknowledgment does not load Metrika or send goals", () => {
  const app = setup();
  app.mount();
  app.track("pending");
  assert.equal(app.setAnalyticsChoice("deny"), true);
  app.track("denied");
  assert.deepEqual(app.scripts, []);
  assert.deepEqual(app.commands(), []);
  assert.equal(app.data.get(key), "deny");
  assert.equal(app.window.disableYaCounter42, true);
});

test("a saved choice only starts analytics after a new explicit grant", () => {
  const app = setup({ saved: "allow" });
  app.mount();
  assert.equal(app.useAnalyticsChoice(), null);
  app.track("old_grant");
  assert.deepEqual(app.scripts, []);
  assert.deepEqual(app.commands(), []);
  assert.equal(app.setAnalyticsChoice("allow"), true);
  app.loadTag();
  assert.deepEqual(app.commands(), ["init"]);

  const denied = setup({ saved: "deny" });
  denied.mount();
  assert.equal(denied.useAnalyticsChoice(), "deny");
  assert.deepEqual(denied.scripts, []);
});

test("a new document stays off when a prior denial could not be stored", () => {
  const blocked = {};
  const sessionBlocked = { read: true, write: true, remove: true };
  const initial = setup({ blocked, sessionBlocked });
  initial.mount();
  assert.equal(initial.setAnalyticsChoice("allow"), true);
  initial.loadTag();
  blocked.write = true;
  blocked.remove = true;
  assert.equal(initial.setAnalyticsChoice("deny"), false);
  assert.equal(initial.data.get(key), "allow");
  assert.deepEqual(initial.commands(), ["init", "destruct"]);
  initial.unmount();

  const reopened = setup({ data: initial.data, blocked, sessionBlocked });
  reopened.mount();
  reopened.track("stale_grant");
  assert.equal(reopened.useAnalyticsChoice(), null);
  assert.deepEqual(reopened.scripts, []);
  assert.deepEqual(reopened.commands(), []);
  blocked.write = false;
  assert.equal(reopened.setAnalyticsChoice("allow"), true);
  reopened.loadTag();
  assert.deepEqual(reopened.commands(), ["init"]);
});

test("allow loads one tag and only an initialized counter receives goals", () => {
  const app = setup({ saved: "allow" });
  app.mount();
  assert.equal(app.setAnalyticsChoice("allow"), true);
  app.track("too_early");
  app.unmount();
  app.mount();
  assert.equal(app.scripts.length, 1);
  app.loadTag();
  app.setAnalyticsChoice("allow");
  app.track("after_init");
  app.setAnalyticsChoice("deny");
  app.track("after_revoke");
  assert.equal(app.scripts[0].removed, true);
  assert.equal(app.window.disableYaCounter42, true);
  assert.deepEqual(app.commands(), ["init", "reachGoal", "destruct"]);
  app.setAnalyticsChoice("allow");
  assert.equal(app.scripts.length, 1);
  assert.deepEqual(app.commands(), ["init", "reachGoal", "destruct", "init"]);
});

test("revoking a pending load removes the tag, shim and old callbacks", () => {
  const app = setup();
  app.mount();
  app.setAnalyticsChoice("allow");
  const first = app.scripts[0];
  const lateLoad = first.onload;
  const lateError = first.onerror;
  app.setAnalyticsChoice("deny");
  assert.equal(first.removed, true);
  assert.equal(first.onload, null);
  assert.equal(first.onerror, null);
  assert.equal(app.window.ym, undefined);
  app.setAnalyticsChoice("allow");
  assert.equal(app.scripts.length, 2);
  lateLoad();
  lateError();
  assert.deepEqual(app.commands(), []);
  assert.equal(app.scripts[1].removed, undefined);
  app.loadTag(1);
  assert.deepEqual(app.commands(), ["init"]);
});

test("a revoked old callback cannot initialize an already available SDK", () => {
  const app = setup();
  app.mount();
  app.setAnalyticsChoice("allow");
  const oldCallback = app.scripts[0].onload;
  app.setAnalyticsChoice("deny");
  app.setAnalyticsChoice("allow");
  const calls = [];
  app.window.ym = (...args) => calls.push(args[1]);
  oldCallback();
  assert.deepEqual(calls, []);
  app.scripts[1].onload();
  assert.deepEqual(calls, ["init"]);
});

test("a failed permission write leaves analytics off and allows a later retry", () => {
  const blocked = { read: true, write: true, remove: true };
  const app = setup({ blocked });
  app.mount();
  assert.equal(app.setAnalyticsChoice("allow"), false);
  assert.equal(app.useAnalyticsSettingsOpen(), true);
  assert.deepEqual(app.scripts, []);
  app.setAnalyticsChoice("deny");
  assert.deepEqual(app.scripts, []);
  blocked.read = false;
  blocked.write = false;
  assert.equal(app.setAnalyticsChoice("allow"), true);
  assert.equal(app.scripts.length, 1);
  app.loadTag();
  assert.deepEqual(app.commands(), ["init"]);
});

test("a denial in storage stops an active counter before its storage event", () => {
  const app = setup({ saved: "allow" });
  app.mount();
  assert.equal(app.setAnalyticsChoice("allow"), true);
  app.loadTag();
  app.storageChoice("allow"); // Observe the current stored choice without caching it.
  app.storageChoice("deny", false);
  app.track("after_storage_deny");
  assert.deepEqual(app.commands(), ["init", "destruct"]);
  assert.equal(app.window.disableYaCounter42, true);
});

for (const selection of ["deny", null]) {
  const description = selection === "deny" ? "stored denial" : "removed permission";

  test(`${description} stops active goals before a storage event`, () => {
    const app = setup({ sessionBlocked: { remove: true } });
    app.mount();
    app.setAnalyticsChoice("allow");
    app.loadTag();
    app.storageChoice(selection, false);
    app.track("after_storage_deny");
    assert.deepEqual(app.commands(), ["init", "destruct"]);
    assert.equal(app.window.disableYaCounter42, true);
  });

  test(`${description} blocks pending initialization before a storage event`, () => {
    const app = setup({ sessionBlocked: { remove: true } });
    app.mount();
    app.setAnalyticsChoice("allow");
    app.storageChoice(selection, false);
    app.loadTag();
    assert.deepEqual(app.commands(), []);
    assert.equal(app.scripts[0].removed, true);
  });
}

test("a background tab also stops tracking as soon as the shared event arrives", () => {
  const app = setup({ saved: "allow" });
  app.mount();
  assert.equal(app.setAnalyticsChoice("allow"), true);
  app.loadTag();
  app.storageChoice("deny");
  app.storageChoice("allow");
  app.track("another_tab_allowed");
  assert.deepEqual(app.commands(), ["init", "destruct"]);
});

test("an active counter stops when stored consent is no longer readable", () => {
  const blocked = {};
  const app = setup({ saved: "allow", blocked, sessionBlocked: { remove: true } });
  app.mount();
  assert.equal(app.setAnalyticsChoice("allow"), true);
  app.loadTag();
  blocked.read = true;
  app.track("unreadable_consent");
  blocked.read = false;
  app.window.dispatchEvent(new Event("pageshow"));
  app.track("readable_again_without_new_choice");
  assert.deepEqual(app.commands(), ["init", "destruct"]);
});

test("a read-only prior grant cannot override a rejected choice after a tab reload", () => {
  const blocked = {};
  const app = setup({ blocked });
  app.mount();
  assert.equal(app.setAnalyticsChoice("allow"), true);
  app.loadTag();
  blocked.write = true;
  blocked.remove = true;
  assert.equal(app.setAnalyticsChoice("deny"), false);
  assert.deepEqual(app.commands(), ["init", "destruct"]);
  const reloaded = setup({ data: app.data, blocked, sessionData: app.sessionData });
  reloaded.mount();
  assert.deepEqual(reloaded.scripts, []);
  assert.equal(reloaded.setAnalyticsChoice("allow"), false);
  assert.deepEqual(reloaded.scripts, []);
  blocked.write = false;
  assert.equal(reloaded.setAnalyticsChoice("allow"), true);
  assert.equal(reloaded.scripts.length, 1);
});

test("if writing a denial fails, remove the old local grant when possible", () => {
  const blocked = {};
  const app = setup({ blocked });
  app.mount();
  assert.equal(app.setAnalyticsChoice("allow"), true);
  app.loadTag();
  blocked.write = true;
  assert.equal(app.setAnalyticsChoice("deny"), false);
  assert.equal(app.data.has(key), false);
});

test("failed loads can retry, and closing settings restores focus", () => {
  const app = setup();
  app.mount();
  app.setAnalyticsChoice("allow");
  app.scripts[0].onerror();
  assert.equal(app.scripts[0].removed, true);
  let focused = false;
  app.openAnalyticsSettings({ isConnected: true, focus() { focused = true; } });
  assert.equal(app.useAnalyticsSettingsOpen(), true);
  app.setAnalyticsChoice("allow");
  assert.equal(focused, true);
  assert.equal(app.useAnalyticsSettingsOpen(), false);
  assert.equal(app.scripts.length, 2);
  app.loadTag(1);
  assert.deepEqual(app.commands(), ["init"]);
});

test("an invalid counter id does not load any tag", () => {
  const app = setup({ saved: "allow", id: "invalid" });
  app.mount();
  assert.equal(app.analyticsEnabled, false);
  assert.deepEqual(app.scripts, []);
});

test("a denial reaches active tabs when the original tab cannot change shared storage", () => {
  const channels = new Set();
  class TestChannel {
    constructor(name) {
      this.name = name;
      channels.add(this);
    }
    postMessage(data) {
      for (const peer of channels) {
        if (peer !== this && peer.name === this.name) peer.onmessage?.({ data });
      }
    }
    close() {
      channels.delete(this);
    }
  }

  const blocked = {};
  const first = setup({ saved: "allow", blocked, channelFactory: TestChannel });
  const writable = setup({ saved: "allow", channelFactory: TestChannel });
  const readOnly = setup({ saved: "allow", blocked, channelFactory: TestChannel });
  for (const tab of [first, writable, readOnly]) {
    tab.mount();
    assert.equal(tab.setAnalyticsChoice("allow"), true);
    tab.loadTag();
  }
  blocked.write = true;
  blocked.remove = true;

  assert.equal(first.setAnalyticsChoice("deny"), false);
  assert.equal(first.data.get(key), "allow");
  assert.equal(writable.data.get(key), "deny");
  assert.equal(readOnly.data.get(key), "allow");
  assert.equal(readOnly.sessionData.get(key), "deny");
  for (const tab of [first, writable, readOnly]) {
    tab.track("after_denial");
    assert.deepEqual(tab.commands(), ["init", "destruct"]);
    tab.unmount();
  }
  assert.equal(channels.size, 0);
});
