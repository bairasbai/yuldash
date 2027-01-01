import { IDBFactory } from 'fake-indexeddb';
// Actual Web Push orchestration and HTTP client, with browser/network boundaries controlled.
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { fileURLToPath } from 'node:url';

const bundle = await build({
  stdin: { contents: "export * from './src/api/client'; export * from './src/push/webPush'; export * from './src/utils/sessionRecord'; export * from './src/push/rateDraft'; export * from './src/api/notificationRating';",
    resolveDir: fileURLToPath(new URL('../', import.meta.url)), loader: 'ts' },
  bundle: true, write: false, platform: 'node', format: 'esm',
  define: { 'import.meta.env': '{"VITE_VAPID_PUBLIC_KEY":"AQID"}' },
});
const deferred = () => { let resolve, reject; const promise = new Promise((r, j) => { resolve = r; reject = j; }); return { promise, resolve, reject }; };
const ok = () => Response.json({ ok: true });
const pushFlag = 'yuldash.push.web.enabled';
let serial = 0;
let passed = 0;
let failed = 0;
async function loadApi() {
  const source = bundle.outputFiles[0].text + `\n// case ${serial++}`;
  return import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
}

async function environment() {
  globalThis.indexedDB = new IDBFactory();
  const store = new Map();
  globalThis.localStorage = { getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k) };
  const env = { calls: [], browserUnsubscribes: 0 };
  const sub = { endpoint: 'https://push.invalid/local-only', toJSON: () => ({ keys: { p256dh: 'synthetic', auth: 'synthetic' } }),
    unsubscribe: async () => { env.browserUnsubscribes++; return true; } };
  const registration = {
    active: { postMessage: (message, ports) => { if (message.type === "supports-session-push") ports[0].postMessage(true); } },
    pushManager: { getSubscription: async () => sub, subscribe: async () => sub },
  };
  globalThis.Notification = { permission: 'granted', requestPermission: async () => 'granted' };
  globalThis.PushManager = { supportedContentEncodings: ['aes128gcm'] };
  const nav = { userAgent: 'local-test', platform: 'test', maxTouchPoints: 0,
    serviceWorker: { ready: Promise.resolve(registration), getRegistration: async () => registration } };
  Object.defineProperty(globalThis, 'navigator', { value: nav, configurable: true });
  globalThis.window = { Notification, PushManager, navigator: nav, matchMedia: () => ({ matches: true }) };
  env.registration = registration;
  env.subscription = sub;
  env.reply = async () => ok();
  globalThis.fetch = (url, init) => {
    const call = { path: new URL(url).pathname, auth: init.headers.Authorization, body: init.body };
    env.calls.push(call);
    return env.reply(call);
  };
  env.api = await loadApi();
  env.reload = async () => {
    env.api = await loadApi();
    await env.api.initializeSessionStorage();
    return env.api;
  };
  return env;
}
async function changeToB(api) { await api.setSession(null, null); await api.setSession('B', 'refresh-B'); }
async function check(name, run) {
  try { await run(await environment()); passed++; console.log(`PASS ${name}`); }
  catch (error) { failed++; console.error(`FAIL ${name}\n${error.stack}`); }
}

await check('permission completion from A cannot subscribe account B', async env => {
  const permission = deferred();
  Notification.requestPermission = () => permission.promise;
  await env.api.setSession('A', 'refresh-A');
  const enabling = env.api.enableWebPush();
  await changeToB(env.api);
  permission.resolve('granted');
  assert.equal(await enabling, 'error');
  assert.deepEqual(env.calls, []);
  assert.equal(env.api.isWebPushEnabled(), false);
});

await check('old registration lookup cannot unsubscribe account B', async env => {
  const lookup = deferred();
  navigator.serviceWorker.getRegistration = () => lookup.promise;
  await env.api.setSession('A', 'refresh-A');
  const disabling = env.api.disableWebPush();
  await changeToB(env.api);
  lookup.resolve(env.registration);
  await disabling;
  assert.deepEqual(env.calls, []);
  assert.equal(env.browserUnsubscribes, 0);
});

await check('old enable result cannot erase the new accounts enabled flag', async env => {
  const oldResponse = deferred();
  const oldStarted = deferred();
  env.reply = call => {
    if (call.auth === 'Bearer A') { oldStarted.resolve(); return oldResponse.promise; }
    return Promise.resolve(ok());
  };
  await env.api.setSession('A', 'refresh-A');
  const enablingA = env.api.enableWebPush();
  await oldStarted.promise;
  await changeToB(env.api);
  assert.equal(await env.api.enableWebPush(), 'ok');
  assert.equal(env.api.isWebPushEnabled(), true);
  oldResponse.resolve(ok());
  assert.equal(await enablingA, 'error');
  assert.equal(env.api.isWebPushEnabled(), true);
});

await check('old disable response cannot cancel the subscription adopted by B', async env => {
  await env.api.setSession('A', 'refresh-A');
  assert.equal(await env.api.enableWebPush(), 'ok');
  const oldResponse = deferred();
  const oldStarted = deferred();
  env.reply = call => {
    if (call.auth === 'Bearer A') { oldStarted.resolve(); return oldResponse.promise; }
    return Promise.resolve(ok());
  };
  const disablingA = env.api.disableWebPush();
  await oldStarted.promise;
  await changeToB(env.api);
  assert.equal(await env.api.enableWebPush(), 'ok');
  oldResponse.resolve(ok());
  await disablingA;
  assert.equal(env.browserUnsubscribes, 0);
  assert.equal(env.api.isWebPushEnabled(), true);
});

await check('normal enable registers the current subscription and enabled flag', async env => {
  await env.api.setSession('A', 'refresh-A');
  assert.equal(await env.api.enableWebPush(), 'ok');
  assert.equal(env.api.isWebPushEnabled(), true);
  assert.deepEqual(env.calls.map(c => [c.path, c.auth]), [['/push/web/subscribe', 'Bearer A']]);
  assert.equal(JSON.parse(env.calls[0].body).endpoint, 'https://push.invalid/local-only');
});

await check('normal disable revokes server and browser subscription', async env => {
  await env.api.setSession('A', 'refresh-A');
  assert.equal(await env.api.enableWebPush(), 'ok');
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.api.isWebPushEnabled(), false);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(c => [c.path, c.auth]), [
    ['/push/web/subscribe', 'Bearer A'], ['/push/web/unsubscribe', 'Bearer A'],
  ]);
});

for (const stage of ['ready', 'getSubscription', 'subscribe']) {
  await check(`enable session guard after ${stage}`, async env => {
    const pending = deferred();
    const started = deferred();
    if (stage === 'ready') {
      Object.defineProperty(navigator.serviceWorker, 'ready', {
        configurable: true, get: () => { started.resolve(); return pending.promise; },
      });
    } else if (stage === 'getSubscription') {
      env.registration.pushManager.getSubscription = () => { started.resolve(); return pending.promise; };
    } else {
      env.registration.pushManager.getSubscription = async () => null;
      env.registration.pushManager.subscribe = () => { started.resolve(); return pending.promise; };
    }
    await env.api.setSession('A', 'refresh-A');
    const enabling = env.api.enableWebPush();
    await started.promise;
    await changeToB(env.api);
    pending.resolve(stage === 'ready' ? env.registration : env.subscription);
    assert.equal(await enabling, 'error');
    assert.deepEqual(env.calls, []);
    assert.equal(env.browserUnsubscribes, 0, 'Do not remove a subscription that a newer account may already use');
  });
}

await check('disable session guard after subscription lookup', async env => {
  const pending = deferred();
  const started = deferred();
  env.registration.pushManager.getSubscription = () => { started.resolve(); return pending.promise; };
  await env.api.setSession('A', 'refresh-A');
  const disabling = env.api.disableWebPush();
  await started.promise;
  await changeToB(env.api);
  pending.resolve(env.subscription);
  await disabling;
  assert.deepEqual(env.calls, []);
  assert.equal(env.browserUnsubscribes, 0);
});

await check('rejected old permission request preserves the new enabled flag', async env => {
  const pending = deferred();
  Notification.requestPermission = () => pending.promise;
  await env.api.setSession('A', 'refresh-A');
  const enablingA = env.api.enableWebPush();
  await changeToB(env.api);
  Notification.requestPermission = async () => 'granted';
  assert.equal(await env.api.enableWebPush(), 'ok');
  pending.reject(new Error('Old browser request rejected'));
  assert.equal(await enablingA, 'error');
  assert.equal(env.api.isWebPushEnabled(), true);
});

await check('rejected old network request preserves the new enabled flag', async env => {
  const pending = deferred();
  const started = deferred();
  env.reply = call => {
    if (call.auth === 'Bearer A') { started.resolve(); return pending.promise; }
    return Promise.resolve(ok());
  };
  await env.api.setSession('A', 'refresh-A');
  const enablingA = env.api.enableWebPush();
  await started.promise;
  await changeToB(env.api);
  assert.equal(await env.api.enableWebPush(), 'ok');
  pending.reject(new Error('Old network request rejected'));
  assert.equal(await enablingA, 'error');
  assert.equal(env.api.isWebPushEnabled(), true);
});

const scopedAccess = (sid, subject = "42") => "fixture." + Buffer.from(JSON.stringify({ sub: subject, sid })).toString("base64url") + ".fixture";
const idA = "a".repeat(64), idB = "b".repeat(64);
const bindA = "1".repeat(32), bindB = "2".repeat(32);
const bindingReply = id => Response.json({ ok: true, binding_id: id });

function worker(locks = { request: async (_name, fn) => fn() }, maxActions = 2) {
  const handlers = new Map(), notifications = [], targets = [];
  const self = {
    navigator: { locks },
    location: { origin: "https://pwa.invalid" },
    addEventListener: (type, fn) => handlers.set(type, fn),
    registration: {
      async showNotification(title, options) {
        notifications.push({ title, ...options, closed: false, close() { this.closed = true; } });
      },
      async getNotifications(options) {
        return notifications.filter(n => !n.closed && (!options || options.tag === n.tag));
      },
    },
    clients: { matchAll: async () => [], openWindow: async url => { targets.push(url); } },
  };
  runInNewContext(readFileSync(new URL("../public/push-sw.js", import.meta.url), "utf8"), {
    self, indexedDB, URL, atob, Notification: { maxActions },
  });
  return {
    notifications, targets,
    async dispatch(type, detail = {}) {
      let done;
      handlers.get(type)({ ...detail, waitUntil: promise => { done = promise; } });
      await done;
    },
  };
}

await check("current signed-in browser displays its notification and opens only its own URL", async env => {
  const sw = worker();
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  const saved = await env.api.readWebPushBinding();
  assert.equal(saved.sessionId, idA);
  assert.equal(saved.bindingId, bindA);
  assert.equal(JSON.parse(env.calls[0].body).session_bound, true);
  for (const target of ["/rides/17", "https://outside.invalid/rides/17", "//outside.invalid/rides/17"]) {
    await sw.dispatch("push", { data: { json: () => ({
      title: "Booking", body: "Details", url: target, tag: "trip", session_id: idA, binding_id: bindA,
    }) } });
    const shown = sw.notifications.at(-1);
    assert.equal(shown.body, "Details");
    await sw.dispatch("notificationclick", { notification: shown });
  }
  assert.deepEqual(sw.targets, ["https://pwa.invalid/rides/17", "/", "/"]);
});

await check("after account replacement, queued and already shown old pushes hide trip details", async env => {
  const sw = worker();
  const dataA = { data: { json: () => ({
    title: "Account A", body: "Old trip", url: "/rides/17", session_id: idA, binding_id: bindA,
  }) } };
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  await sw.dispatch("push", dataA);
  const old = sw.notifications[0];
  assert.equal(old.body, "Old trip");
  await env.api.setSession(null, null);
  await env.api.setSession(scopedAccess(idB), "refresh-B");
  await sw.dispatch("message", { data: { type: "auth-scope-changed" } });
  assert.equal(old.closed, true);
  await sw.dispatch("notificationclick", { notification: old });
  assert.equal(sw.targets.at(-1), "/");
  await sw.dispatch("push", dataA);
  assert.equal(sw.notifications.at(-1).body, undefined);
  assert.equal(sw.notifications.at(-1).data.url, "/");
  assert.equal(sw.notifications.at(-1).data.binding_id, undefined);

  env.reply = async () => bindingReply(bindB);
  assert.equal(await env.api.enableWebPush(), "ok");
  assert.equal(JSON.parse(env.calls.at(-1).body).expected_binding_id, bindA);
  await sw.dispatch("push", { data: { json: () => ({
    title: "Account B", body: "New trip", url: "/rides/29", session_id: idB, binding_id: bindB,
  }) } });
  assert.equal(sw.notifications.at(-1).body, "New trip");
  await sw.dispatch("push", dataA);
  assert.equal(sw.notifications.at(-1).body, undefined);
});

await check("completed old logout can remove a binding before the browser reuses its endpoint", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  await env.api.setSession(null, null);
  await env.api.setSession(scopedAccess(idB), "refresh-B");
  env.reply = async call => {
    if (call.path.endsWith("/unsubscribe")) return ok();
    return JSON.parse(call.body).expected_binding_id
      ? new Response("old binding removed", { status: 409 })
      : bindingReply(bindB);
  };
  assert.equal(await env.api.enableWebPush(), "ok");
  assert.deepEqual(env.calls.slice(-2).map(call => JSON.parse(call.body).expected_binding_id), [bindA, undefined]);
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(JSON.parse(env.calls.at(-1).body).expected_binding_id, bindB);
  assert.equal(await env.api.readWebPushBinding(), undefined);
  assert.equal(env.browserUnsubscribes, 1);
});

await check("a legacy push marker without a session stays unknown until the current login confirms it", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  localStorage.setItem(pushFlag, "1");
  const statusForA = env.api.isWebPushEnabled();
  await env.api.setSession(null, null);
  await env.api.setSession(scopedAccess(idB, "84"), "refresh-B");
  assert.equal(localStorage.getItem(pushFlag), "1");
  const statusForB = env.api.isWebPushEnabled();
  assert.deepEqual([statusForA, statusForB], [null, null]);
  assert.equal(await env.api.disableWebPush(), false);
  assert.deepEqual(env.calls, []);
  assert.equal(env.browserUnsubscribes, 0);

  env.reply = async () => new Response(null, { status: 503 });
  assert.equal(await env.api.enableWebPush(), "error");
  assert.equal(localStorage.getItem(pushFlag), "1");
  assert.equal(env.api.isWebPushEnabled(), null);
  assert.equal(env.browserUnsubscribes, 0);

  env.reply = async () => bindingReply(bindB);
  assert.equal(await env.api.enableWebPush(), "ok");
  assert.equal(localStorage.getItem(pushFlag), `enabled:${env.api.getSessionGeneration()}`);
  assert.equal(env.api.isWebPushEnabled(), true);
  assert.equal((await env.api.readWebPushBinding()).sessionId, idB);
});

for (const method of ["getItem", "removeItem"]) {
  await check(`scoped push can be disabled when localStorage.${method} fails`, async env => {
    await env.api.setSession(scopedAccess(idA), "refresh-A");
    env.reply = async call => call.path.endsWith("/subscribe") ? bindingReply(bindA) : ok();
    assert.equal(await env.api.enableWebPush(), "ok");
    const original = localStorage[method];
    localStorage[method] = key => {
      if (key === pushFlag) throw new DOMException("Storage blocked", "SecurityError");
      return original(key);
    };
    assert.equal(env.api.isWebPushEnabled(), method === "getItem" ? null : true);
    assert.equal(await env.api.disableWebPush(), true);
    assert.equal(env.browserUnsubscribes, 1);
    assert.equal(await env.api.readWebPushBinding(), undefined);
    assert.equal(JSON.parse(env.calls.at(-1).body).expected_binding_id, bindA);
    assert.equal(env.api.isWebPushEnabled(), method === "getItem" ? null : false);
    if (method === "removeItem") assert.equal(localStorage.getItem(pushFlag), "0");
  });
}

await check("failed server and browser revocation stay unconfirmed and can be retried", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  env.reply = async () => new Response(null, { status: 503 });
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  assert.equal(env.api.isWebPushEnabled(), true);
  assert.equal((await env.api.readWebPushBinding()).bindingId, bindA);
  env.reply = async () => ok();
  const unsubscribe = env.subscription.unsubscribe;
  env.subscription.unsubscribe = async () => false;
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal((await env.api.readWebPushBinding()).bindingId, bindA);
  env.subscription.unsubscribe = unsubscribe;
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
});

await check("a new subscription created while the server route is missing can be disabled locally", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  assert.equal(await env.api.readWebPushBinding(), undefined);
  assert.equal(env.api.isWebPushEnabled(), true);
  env.registration.pushManager.getSubscription = async () => ({
    ...env.subscription, endpoint: "https://push.invalid/another-endpoint",
  });
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  env.registration.pushManager.getSubscription = async () => env.subscription;
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
  assert.equal(env.api.isWebPushEnabled(), false);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe"]);
});

await check("a malformed success cannot establish local-only ownership", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => ok();
  assert.equal(await env.api.enableWebPush(), "error");
  assert.equal(await env.api.readWebPushBinding(), undefined);
  env.registration.pushManager.getSubscription = async () => env.subscription;
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe"]);
});

await check("a saved local-only subscription stays removable if reading its marker fails", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  const original = localStorage.getItem;
  localStorage.getItem = key => {
    if (key === pushFlag) throw new DOMException("Storage blocked", "SecurityError");
    return original(key);
  };
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  assert.match(original(pushFlag), /^pending:/);
  assert.equal(env.api.isWebPushEnabled(), true);
  env.registration.pushManager.getSubscription = async () => env.subscription;
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe"]);
});


for (const method of ["getItem", "setItem"]) {
  await check(`the device can disable its pending push after a reload when localStorage.${method} fails`, async env => {
    await env.api.setSession(scopedAccess(idA), "refresh-A");
    const generation = env.api.getSessionGeneration();
    env.registration.pushManager.getSubscription = async () => null;
    const original = localStorage[method];
    localStorage[method] = (key, ...args) => {
      if (key === pushFlag) throw new DOMException("Synthetic push storage unavailable", "SecurityError");
      return original(key, ...args);
    };
    env.reply = async () => new Response(null, { status: 404 });
    assert.equal(await env.api.enableWebPush(), "ok-pending-server");
    env.registration.pushManager.getSubscription = async () => env.subscription;
    await env.reload();
    assert.equal(env.api.getSessionGeneration(), generation);
    assert.equal(await (env.api.restoreWebPushEnabled?.() ?? env.api.isWebPushEnabled()), true);
    assert.equal(await env.api.disableWebPush(), true);
    assert.equal(env.browserUnsubscribes, 1);
    assert.equal(await env.api.readLocalWebPushMarker(generation), undefined);
    assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe"]);
  });
}

await check("the recovered local marker cannot remove a replaced endpoint or change accounts", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  const generation = env.api.getSessionGeneration();
  env.registration.pushManager.getSubscription = async () => null;
  const set = localStorage.setItem;
  localStorage.setItem = (key, value) => {
    if (key === pushFlag) throw new DOMException("Synthetic write unavailable", "SecurityError");
    return set(key, value);
  };
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  await env.reload();
  assert.match(await env.api.readLocalWebPushMarker(generation), /^pending:/);
  env.registration.pushManager.getSubscription = async () => ({
    ...env.subscription, endpoint: "https://push.invalid/replacement",
  });
  assert.equal(await env.api.restoreWebPushEnabled(), null);
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  await env.api.setSession(null, null);
  await env.api.setSession(scopedAccess(idB), "refresh-B");
  env.registration.pushManager.getSubscription = async () => env.subscription;
  assert.equal(await env.api.readLocalWebPushMarker(generation), undefined);
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
});

await check("server confirmation clears the earlier pending ownership", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  const generation = env.api.getSessionGeneration();
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => env.subscription;
  assert.match(await env.api.readLocalWebPushMarker(generation), /^pending:/);
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  assert.equal(await env.api.readLocalWebPushMarker(generation), undefined);
  assert.equal((await env.api.readWebPushBinding()).bindingId, bindA);
});

for (const canWriteFlag of [true, false]) {
  await check(`legacy confirmation after 404 still calls server unsubscribe after reload (flag writable: ${canWriteFlag})`, async env => {
    await env.api.setSession("legacy-user", "refresh-legacy");
    env.registration.pushManager.getSubscription = async () => null;
    if (!canWriteFlag) {
      const set = localStorage.setItem;
      localStorage.setItem = (key, value) => {
        if (key === pushFlag) throw new DOMException("Synthetic write unavailable", "SecurityError");
        return set(key, value);
      };
    }
    env.reply = async () => new Response(null, { status: 404 });
    assert.equal(await env.api.enableWebPush(), "ok-pending-server");
    env.registration.pushManager.getSubscription = async () => env.subscription;
    env.reply = async () => ok();
    assert.equal(await env.api.enableWebPush(), "ok");
    await env.reload();
    assert.equal(await env.api.restoreWebPushEnabled(), true);
    assert.equal(await env.api.disableWebPush(), true);
    assert.equal(env.browserUnsubscribes, 1);
    assert.deepEqual(env.calls.map(call => call.path), [
      "/push/web/subscribe", "/push/web/subscribe", "/push/web/unsubscribe",
    ]);
  });
}

await check("the cached legacy flag still requires server unsubscribe", async env => {
  await env.api.setSession("legacy-user", "refresh-legacy");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => env.subscription;
  localStorage.setItem(pushFlag, `enabled:${env.api.getSessionGeneration()}`);
  env.reply = async () => ok();
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe", "/push/web/unsubscribe"]);
});

await check("legacy confirmation by a cached tab during browser lookup stops local-only unsubscribe", async env => {
  await env.api.setSession("legacy-user", "refresh-legacy");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  let reads = 0;
  env.registration.pushManager.getSubscription = async () => {
    if (++reads === 2) localStorage.setItem(pushFlag, `enabled:${env.api.getSessionGeneration()}`);
    return env.subscription;
  };
  env.reply = async () => ok();
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe", "/push/web/unsubscribe", "/push/web/unsubscribe"]);
});

for (const whenCachedTabConfirms of ["before", "during"]) {
  await check(`legacy confirmation ${whenCachedTabConfirms} retry survives another 404`, async env => {
    await env.api.setSession("legacy-user", "refresh-legacy");
    env.registration.pushManager.getSubscription = async () => null;
    env.reply = async () => new Response(null, { status: 404 });
    assert.equal(await env.api.enableWebPush(), "ok-pending-server");
    env.registration.pushManager.getSubscription = async () => env.subscription;
    const flag = `enabled:${env.api.getSessionGeneration()}`;
    if (whenCachedTabConfirms === "before") localStorage.setItem(pushFlag, flag);
    env.reply = async () => {
      if (whenCachedTabConfirms === "during") localStorage.setItem(pushFlag, flag);
      return new Response(null, { status: 404 });
    };
    assert.equal(await env.api.enableWebPush(), "error");
    assert.equal(localStorage.getItem(pushFlag), flag);
    env.reply = async () => ok();
    assert.equal(await env.api.disableWebPush(), true);
    assert.equal(env.browserUnsubscribes, 1);
    assert.deepEqual(env.calls.map(call => call.path), [
      "/push/web/subscribe", "/push/web/subscribe", "/push/web/unsubscribe",
    ]);
  });
}

await check("a failed flag write cannot hide a cached tab confirming during disable", async env => {
  await env.api.setSession("legacy-user", "refresh-legacy");
  env.registration.pushManager.getSubscription = async () => null;
  const set = localStorage.setItem;
  localStorage.setItem = (key, value) => {
    if (key === pushFlag) throw new DOMException("Synthetic flag write failure", "SecurityError");
    return set(key, value);
  };
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  localStorage.setItem = set;
  let reads = 0;
  env.registration.pushManager.getSubscription = async () => {
    if (++reads === 2) localStorage.setItem(pushFlag, `enabled:${env.api.getSessionGeneration()}`);
    return env.subscription;
  };
  env.reply = async () => ok();
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe", "/push/web/unsubscribe", "/push/web/unsubscribe"]);
});

await check("legacy ownership after a reload needs the server when cached confirmation cannot be read", async env => {
  await env.api.setSession("legacy-user", "refresh-legacy");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => env.subscription;
  const flag = `enabled:${env.api.getSessionGeneration()}`;
  localStorage.setItem(pushFlag, flag);
  const read = localStorage.getItem;
  localStorage.getItem = key => {
    if (key === pushFlag) throw new DOMException("Synthetic key read failure", "SecurityError");
    return read(key);
  };
  await env.reload();
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  env.reply = async () => ok();
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), [
    "/push/web/subscribe", "/push/web/unsubscribe", "/push/web/unsubscribe",
  ]);
});

await check("another 404 cannot overwrite an unreadable legacy server flag", async env => {
  await env.api.setSession("legacy-user", "refresh-legacy");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => env.subscription;
  const flag = `enabled:${env.api.getSessionGeneration()}`;
  localStorage.setItem(pushFlag, flag);
  const read = localStorage.getItem;
  localStorage.getItem = key => {
    if (key === pushFlag) throw new DOMException("Synthetic key read failure", "SecurityError");
    return read(key);
  };
  await env.reload();
  assert.equal(await env.api.enableWebPush(), "error");
  assert.equal(read(pushFlag), flag);
  assert.equal(env.browserUnsubscribes, 0);
  env.reply = async () => ok();
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe", "/push/web/subscribe", "/push/web/unsubscribe"]);
});

await check("legacy server uncertainty requires backend confirmation even with a readable pending flag", async env => {
  await env.api.setSession("legacy-user", "refresh-legacy");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => env.subscription;
  assert.match(localStorage.getItem(pushFlag), /^pending:/);
  await env.reload();
  assert.equal(await env.api.enableWebPush(), "error");
  assert.equal(env.browserUnsubscribes, 0);
});

await check("a readable legacy pending flag cannot skip server unsubscription or erase a confirmed flag without the endpoint", async env => {
  await env.api.setSession("legacy-user", "refresh-legacy");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => env.subscription;
  await env.reload();
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe", "/push/web/unsubscribe"]);
  const flag = `enabled:${env.api.getSessionGeneration()}`;
  localStorage.setItem(pushFlag, flag);
  env.registration.pushManager.getSubscription = async () => null;
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(localStorage.getItem(pushFlag), flag);
  assert.equal(env.browserUnsubscribes, 0);
});

await check("an unknown legacy server state cannot confirm removal without an endpoint", async env => {
  await env.api.setSession("legacy-user", "refresh-legacy");
  env.registration.pushManager.getSubscription = async () => null;
  assert.equal(await env.api.disableWebPush(), false);
  assert.deepEqual(env.calls, []);
  assert.equal(env.browserUnsubscribes, 0);
});

await check("waiting for an active worker does not reserve the push lock", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  const readiness = deferred(), started = deferred();
  const requests = [];
  let tail = Promise.resolve();
  navigator.locks = { request(name, work) {
    requests.push(name);
    const task = tail.then(work);
    tail = task.catch(() => {});
    return task;
  } };
  Object.defineProperty(navigator.serviceWorker, "ready", {
    get() { started.resolve(); return readiness.promise; },
  });
  const enabling = env.api.enableWebPush();
  await started.promise;
  const whileWaiting = requests.length;
  env.reply = async () => ok();
  const disabling = env.api.disableWebPush();
  if (whileWaiting) readiness.resolve(env.registration);
  assert.equal(await disabling, true);
  readiness.resolve(env.registration);
  await enabling;
  assert.equal(whileWaiting, 0);
  assert.equal(env.browserUnsubscribes, 1);
});

await check("an unconfirmed scoped upgrade cannot reuse proof of local-only ownership", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => env.subscription;
  env.reply = async () => ok();
  assert.equal(await env.api.enableWebPush(), "error");
  await env.reload();
  assert.equal(await env.api.restoreWebPushEnabled(), null);
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "error");
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  assert.equal((await env.api.readWebPushBinding()).bindingId, bindA);
});

await check("enabling returns an error when service worker readiness times out", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  navigator.serviceWorker.ready = new Promise(() => {});
  const realTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (work, duration, ...args) => realTimeout(work, duration === 5000 ? 0 : duration, ...args);
  let guard;
  try {
    const safety = new Promise(resolve => { guard = realTimeout(() => resolve("stalled"), 250); });
    assert.equal(await Promise.race([env.api.enableWebPush(), safety]), "error");
    assert.deepEqual(env.calls, []);
  } finally {
    clearTimeout(guard);
    globalThis.setTimeout = realTimeout;
  }
});

await check("an old account's binding only blocks reuse of its own endpoint", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  const oldBinding = await env.api.readWebPushBinding();
  await env.api.setSession(null, null);
  await env.api.setSession(scopedAccess(idB), "refresh-B");
  env.registration.pushManager.getSubscription = async () => null;
  const next = { ...env.subscription, endpoint: "https://push.invalid/next-account" };
  env.registration.pushManager.subscribe = async () => next;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => next;
  await env.reload();
  assert.equal(await env.api.restoreWebPushEnabled(), true);
  assert.equal(await env.api.disableWebPush(), true);
  assert.deepEqual(await env.api.readWebPushBinding(), oldBinding);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe", "/push/web/subscribe"]);
});


await check("scoped pending recovery requires the IndexedDB record for the active endpoint", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  await env.api.setSession(null, null);
  await env.api.setSession(scopedAccess(idB), "refresh-B");
  env.registration.pushManager.getSubscription = async () => null;
  const next = { ...env.subscription, endpoint: "https://push.invalid/pending-proof" };
  env.registration.pushManager.subscribe = async () => next;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  env.registration.pushManager.getSubscription = async () => next;
  const existing = await env.reload();
  assert.equal(await existing.restoreWebPushEnabled(), true);
  const generation = existing.getSessionGeneration();
  const proof = await existing.readLocalWebPushMarker(generation);
  assert.ok(proof);
  assert.equal(await existing.replaceLocalWebPushMarker(generation, next.endpoint, proof, undefined), true);
  assert.equal(await existing.readLocalWebPushMarker(generation), undefined);
  assert.notEqual(await (await env.reload()).restoreWebPushEnabled(), true);
});

await check("unavailable proof storage cannot report a verified local subscription", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  const set = localStorage.setItem;
  localStorage.setItem = (key, value) => {
    if (key === pushFlag) throw new DOMException("Synthetic write unavailable", "SecurityError");
    return set(key, value);
  };
  env.reply = async () => {
    indexedDB.open = () => { throw new DOMException("Synthetic ownership store unavailable", "SecurityError"); };
    return new Response(null, { status: 404 });
  };
  assert.equal(await env.api.enableWebPush(), "error");
  assert.notEqual(env.api.isWebPushEnabled(), true);
  assert.equal(env.browserUnsubscribes, 0);
});

await check("a new enable waits for local unsubscribe under the same browser lock", async env => {
  let tail = Promise.resolve();
  navigator.locks = { request(name, work) {
    assert.equal(name, "yuldash-web-push");
    const task = tail.then(work);
    tail = task.catch(() => {});
    return task;
  } };
  const started = deferred(), unblock = deferred();
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  let active = env.subscription;
  active.unsubscribe = async () => {
    started.resolve();
    await unblock.promise;
    env.browserUnsubscribes++;
    active = null;
    return true;
  };
  env.registration.pushManager.getSubscription = async () => active;
  env.registration.pushManager.subscribe = async () => {
    active = { ...env.subscription, endpoint: "https://push.invalid/new-owner-state" };
    return active;
  };
  const disabling = env.api.disableWebPush();
  await started.promise;
  env.reply = async () => bindingReply(bindA);
  const enabling = env.api.enableWebPush();
  await new Promise(resolve => setImmediate(resolve));
  const callsWhileUnsubscribing = env.calls.length;
  unblock.resolve();
  assert.equal(await disabling, true);
  assert.equal(await enabling, "ok");
  assert.equal(callsWhileUnsubscribing, 1, "An in-flight unsubscribe must precede new registration");
  assert.equal(env.browserUnsubscribes, 1);
  assert.equal((await env.api.readWebPushBinding()).endpoint, active.endpoint);
});

await check("an unreadable enabled flag cannot cause removal of another account's subscription", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  await env.api.setSession(null, null);
  await env.api.setSession(scopedAccess(idB), "refresh-B");
  const original = localStorage.getItem;
  localStorage.getItem = key => {
    if (key === pushFlag) throw new DOMException("Storage blocked", "SecurityError");
    return original(key);
  };
  assert.equal(env.api.isWebPushEnabled(), null);
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  assert.equal((await env.api.readWebPushBinding()).bindingId, bindA);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe"]);
});

for (const value of [null, "1"]) {
  await check(`unowned legacy subscription remains untouched with marker ${value}`, async env => {
    await env.api.setSession("legacy-user", "refresh-legacy");
    if (value !== null) localStorage.setItem(pushFlag, value);
    assert.equal(await env.api.disableWebPush(), false);
    assert.equal(env.browserUnsubscribes, 0);
    assert.equal(env.calls.length, 0);
  });
}

for (const scoped of [false, true]) {
  await check(`an unconfirmed 2xx does not enable ${scoped ? "scoped" : "legacy"} push`, async env => {
    await env.api.setSession(scoped ? scopedAccess(idA) : "legacy-user", "refresh-A");
    env.reply = async () => Response.json(scoped ? { ok: false, binding_id: bindA } : {});
    assert.equal(await env.api.enableWebPush(), "error");
    assert.notEqual(env.api.isWebPushEnabled(), true);
    assert.equal(await env.api.readWebPushBinding(), undefined);
  });
}

await check("a local-only push remains removable while saving its marker fails", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  const write = localStorage.setItem;
  localStorage.setItem = (key, value) => {
    if (key === pushFlag) throw new DOMException("Synthetic write unavailable", "SecurityError");
    return write(key, value);
  };
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  assert.equal(env.api.isWebPushEnabled(), true);
  env.registration.pushManager.getSubscription = async () => env.subscription;
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe"]);
});

await check("logout can release its browser subscription when removal of the enabled flag fails", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  await env.api.setSession(null, null);
  const original = localStorage.removeItem;
  localStorage.removeItem = key => {
    if (key === pushFlag) throw new DOMException("Storage blocked", "SecurityError");
    return original(key);
  };
  await env.api.disableLocalPushAfterLogout(env.api.getSessionGeneration());
  assert.equal(env.browserUnsubscribes, 1);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe"]);
});

await check("notification click waits for a pending logout under the same browser lock", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  const signOut = deferred();
  const lockEntered = deferred();
  const sw = worker({ request: async (name, run) => {
    assert.equal(name, "yuldash-session-write");
    lockEntered.resolve();
    await signOut.promise;
    return run();
  } });
  const notification = { data: { session_id: idA, binding_id: bindA, url: "/rides/17" }, close() {} };
  const clicked = sw.dispatch("notificationclick", { notification });
  await lockEntered.promise;
  assert.deepEqual(sw.targets, []);
  await env.api.setSession(null, null);
  signOut.resolve();
  await clicked;
  assert.deepEqual(sw.targets, ["/"]);
});

await check("old active worker cannot register a scoped subscription", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.active = null;
  assert.equal(await env.api.enableWebPush(), "error");
  assert.equal(env.api.isWebPushEnabled(), false);
  assert.deepEqual(env.calls, []);
});

await check("worker without browser locks shows only the app name and opens its start page", async env => {
  const sw = worker(null);
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  await sw.dispatch("push", { data: { json: () => ({
    body: "Private", url: "/rides/17", session_id: idA, binding_id: bindA,
  }) } });
  assert.equal(sw.notifications.at(-1).body, undefined);
  await sw.dispatch("notificationclick", { notification: {
    data: { session_id: idA, binding_id: bindA, url: "/rides/17" }, close() {},
  } });
  assert.deepEqual(sw.targets, ["/"]);
});

await check("notification with missing storage or old payload exposes no private body", async env => {
  const sw = worker();
  await sw.dispatch("push", { data: { json: () => ({ title: "Private", body: "Private", url: "/rides/5" }) } });
  assert.equal(sw.notifications.at(-1).body, undefined);
  assert.equal(sw.notifications.at(-1).data.url, "/");
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok", "worker must not create an empty database before the app");
  await sw.dispatch("push", { data: { json: () => { throw Error("invalid JSON"); } } });
  assert.equal(sw.notifications.at(-1).body, undefined);
});

async function ratingNotification(env, overrides = {}, actionLimit = 2) {
  navigator.locks = { request: async (_name, run) => run() };
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  const sw = worker(navigator.locks, actionLimit);
  await sw.dispatch("push", { data: { json: () => ({
    url: "/trip/17", session_id: idA, binding_id: bindA,
    rate: { booking_id: 17, recipient_user_id: 42, until: Math.ceil(Date.now() / 1000) + 300 },
    actions: [{ action: "rate_five", title: "5 ★" }, { action: "rate_details", title: "Иҫкәрмәләр бар" }],
    ...overrides,
  }) } });
  return { sw, notification: sw.notifications.at(-1) };
}

await check("quick rating click creates one draft for its own booking, with no HTTP write", async env => {
  const { sw, notification } = await ratingNotification(env);
  assert.equal(JSON.stringify(notification.actions), JSON.stringify([
    { action: "rate_five", title: "5 ★" }, { action: "rate_details", title: "Иҫкәрмәләр бар" },
  ]));
  assert.equal(await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration()), undefined);
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  assert.deepEqual(sw.targets, ["https://pwa.invalid/trip/17"]);
  assert.equal(await env.api.takeRatingDraft(18, 42, env.api.getSessionGeneration()), undefined);
  assert.equal(await env.api.takeRatingDraft(17, 43, env.api.getSessionGeneration()), undefined);
  const reads = await Promise.all([env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration()), env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration())]);
  assert.equal(reads.filter(Boolean).length, 1);
  assert.match(reads.find(Boolean).bindingId, /^1{32}$/);
  assert.deepEqual(env.calls.map(call => call.path), ["/push/web/subscribe"]);
});

await check("the regular link, details action, and browsers without buttons create no draft", async env => {
  const { sw, notification } = await ratingNotification(env, { url: "/trip/17?rate=5" });
  assert.equal(notification.actions, undefined);
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  assert.equal(await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration()), undefined);
  const plain = await ratingNotification(env);
  for (const action of ["", "rate_details"]) {
    await plain.sw.dispatch("notificationclick", { notification: plain.notification, action });
  }
  assert.equal(await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration()), undefined);
  const unsupported = await ratingNotification(env, {}, 0);
  assert.equal(unsupported.notification.actions, undefined);
  await unsupported.sw.dispatch("notificationclick", { notification: unsupported.notification });
  assert.deepEqual(unsupported.sw.targets, ["https://pwa.invalid/trip/17"]);
  const omitted = await ratingNotification(env, { actions: [] });
  assert.equal(omitted.notification.actions, undefined);
  await omitted.sw.dispatch("notificationclick", { notification: omitted.notification, action: "rate_five" });
  assert.equal(await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration()), undefined);
});

await check("a wrong recipient, expired notification, and changed binding cannot leave a draft", async env => {
  for (const rate of [
    { booking_id: 17, recipient_user_id: 43, until: Math.ceil(Date.now() / 1000) + 300 },
    { booking_id: 17, recipient_user_id: 42, until: 1 },
    { booking_id: 18, recipient_user_id: 42, until: Math.ceil(Date.now() / 1000) + 300 },
  ]) {
    const { sw, notification } = await ratingNotification(env, { rate });
    assert.equal(notification.actions, undefined);
    await sw.dispatch("notificationclick", { notification, action: "rate_five" });
    assert.equal(await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration()), undefined);
  }
  const { sw, notification } = await ratingNotification(env);
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  const draft = await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration());
  assert.equal(await env.api.isCurrentRatingDraft(draft), true);
  assert.equal(await env.api.isCurrentRatingDraft({ ...draft, expiresAt: Date.now() - 1 }), false);
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  await env.api.setSession(null, null);
  await env.api.pruneRatingDraft();
  await env.api.setSession(scopedAccess(idB), "refresh-B");
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  assert.equal(sw.targets.at(-1), "/");
  assert.equal(await env.api.isCurrentRatingDraft(draft), false);
  assert.equal(await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration()), undefined);
});

await check("manual retry reports the existing stars and a malformed receipt cannot imply success", async env => {
  const { sw, notification } = await ratingNotification(env);
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  const draft = await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration());
  const signal = new AbortController().signal;
  env.reply = async call => {
    if (call.path.endsWith("/details")) return Response.json({
      booking_id: 17, can_rate: true, status: "done", role: "driver", my_stars: 3,
    });
    throw new TypeError("response lost");
  };
  assert.deepEqual(await env.api.fetchNotificationRatingState(17, draft, signal), { allowed: true, stars: 3 });
  await assert.rejects(() => env.api.rateBookingFromNotification(draft, signal));
  env.reply = async () => Response.json({ kept: true, my_stars: 3 });
  assert.deepEqual(await env.api.rateBookingFromNotification(draft, signal), { kept: true, stars: 3 });
  env.reply = async () => Response.json({ kept: false, my_stars: 3 });
  assert.equal(await env.api.rateBookingFromNotification(draft, signal), undefined);
  env.reply = async () => new Response("", { status: 200 });
  assert.equal(await env.api.rateBookingFromNotification(draft, signal), undefined);
  const posts = env.calls.filter(call => call.path === "/bookings/17/rate");
  assert.deepEqual(posts.map(call => JSON.parse(call.body)), Array.from({ length: 4 }, () => ({
    stars: 5, from_notification: true,
  })));
});

await check("rating timeout and throttling leave the write outcome unconfirmed", async env => {
  const { sw, notification } = await ratingNotification(env);
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  const draft = await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration());
  const signal = new AbortController().signal;
  const outcomes = [];
  for (const status of [408, 429]) {
    env.reply = async () => new Response(null, { status });
    outcomes.push(await env.api.rateBookingFromNotification(draft, signal).catch(error => error.status));
  }
  assert.deepEqual(outcomes, [undefined, undefined]);
  env.reply = async () => new Response(null, { status: 403 });
  await assert.rejects(() => env.api.rateBookingFromNotification(draft, signal), { status: 403 });
  assert.equal(env.calls.filter(call => call.path === "/bookings/17/rate").length, 3);
});

await check("only a complete rating read can confirm zero stars or a refusal", async env => {
  const { sw, notification } = await ratingNotification(env);
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  const draft = await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration());
  const signal = new AbortController().signal;
  const valid = { booking_id: 17, role: "passenger", status: "done", can_rate: true, my_stars: 0 };
  const rows = [
    {}, null, { ...valid, booking_id: 18 }, { ...valid, role: "other" },
    { ...valid, status: "other" }, { ...valid, can_rate: undefined },
    { ...valid, can_rate: "false" }, { ...valid, my_stars: undefined }, { ...valid, my_stars: null },
    { ...valid, my_stars: "3" }, { ...valid, my_stars: 3.5 }, { ...valid, my_stars: 6 },
  ];
  const errors = [];
  for (const row of rows) {
    env.reply = async () => Response.json(row);
    errors.push(await env.api.fetchNotificationRatingState(17, draft, signal).then(() => false, error =>
      error instanceof SyntaxError));
  }
  assert.deepEqual(errors, rows.map(() => true));
  env.reply = async () => Response.json(valid);
  assert.deepEqual(await env.api.fetchNotificationRatingState(17, draft, signal), { allowed: true, stars: 0 });
  env.reply = async () => Response.json({ ...valid, can_rate: false, my_stars: 3 });
  assert.deepEqual(await env.api.fetchNotificationRatingState(17, draft, signal), { allowed: false, stars: 3 });
});

await check("replacing the browser binding during auth refresh blocks the second rating POST", async env => {
  const { sw, notification } = await ratingNotification(env);
  await sw.dispatch("notificationclick", { notification, action: "rate_five" });
  const draft = await env.api.takeRatingDraft(17, 42, env.api.getSessionGeneration());
  const endpoint = (await env.api.readWebPushBinding()).endpoint;
  env.api.setRefreshHandler(async () => {
    const access = scopedAccess(idA).replace(".fixture", ".refreshed");
    await env.api.writeWebPushBinding(draft.generation, {
      generation: draft.generation, sessionId: idA, bindingId: bindB, endpoint,
    });
    return { access, refresh: "refreshed" };
  });
  env.reply = async () => new Response(null, { status: 401 });
  await assert.rejects(() => env.api.rateBookingFromNotification(draft, new AbortController().signal),
    { code: "command_scope_changed" });
  assert.equal(env.calls.filter(call => call.path === "/bookings/17/rate").length, 1);
});

await check("two tabs without Web Locks never confirm a removed browser subscription", async env => {
  assert.equal(navigator.locks, undefined);
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  const first = env.api;
  const second = await env.reload();
  const started = deferred(), unblock = deferred();
  let active = env.subscription;
  let attempts = 0;
  active.unsubscribe = async () => {
    if (++attempts > 1) return false;
    started.resolve();
    await unblock.promise;
    env.browserUnsubscribes++;
    active = null;
    return true;
  };
  env.registration.pushManager.getSubscription = async () => active;
  env.registration.pushManager.subscribe = async () => {
    active = { ...env.subscription, endpoint: "https://push.invalid/new-subscription" };
    return active;
  };
  const disabling = first.disableWebPush();
  await started.promise;
  env.reply = async () => bindingReply(bindA);
  const resultBeforeRemoval = await second.enableWebPush();
  unblock.resolve();
  const removed = await disabling;
  const enabled = await second.enableWebPush();
  const binding = await second.readWebPushBinding();
  assert.equal(resultBeforeRemoval, "error", "The second tab declines an endpoint still being removed");
  assert.equal(removed, true);
  assert.equal(enabled, "ok");
  assert.equal(active?.endpoint, "https://push.invalid/new-subscription");
  assert.equal(binding?.endpoint, active?.endpoint);
});


await check("interrupted removal cannot confirm the old endpoint from another tab", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.registration.pushManager.getSubscription = async () => null;
  env.reply = async () => new Response(null, { status: 404 });
  assert.equal(await env.api.enableWebPush(), "ok-pending-server");
  const first = env.api;
  const second = await env.reload();
  const started = deferred();
  const browserCompletion = deferred();
  const response = deferred();
  let active = env.subscription;
  let attempts = 0;
  active.unsubscribe = () => {
    void browserCompletion.promise.then(() => { active = null; });
    if (++attempts > 1) return false;
    started.resolve();
    return response.promise;
  };
  env.registration.pushManager.getSubscription = async () => active;
  env.registration.pushManager.subscribe = async () => {
    active = { ...env.subscription, endpoint: "https://push.invalid/after-interruption" };
    return active;
  };

  const disabling = first.disableWebPush();
  await started.promise;
  response.reject(new DOMException("Synthetic interruption", "AbortError"));
  const failedDisable = await disabling;
  env.reply = async () => bindingReply(bindA);
  const previousCalls = env.calls.length;
  const resultBeforeRemoval = await second.enableWebPush();
  const newRequests = env.calls.length - previousCalls;
  browserCompletion.resolve();
  await browserCompletion.promise;
  assert.equal(failedDisable, false);
  assert.equal(resultBeforeRemoval, "error");
  assert.equal(newRequests, 0);
  assert.equal(await second.enableWebPush(), "ok");
  assert.equal((await second.readWebPushBinding())?.endpoint, active?.endpoint);
  assert.equal(active?.endpoint, "https://push.invalid/after-interruption");
});


await check("a different account cannot reuse a browser endpoint undergoing logout cleanup", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  await env.api.setSession(null, null);
  const guest = env.api.getSessionGeneration();
  const started = deferred();
  const response = deferred();
  const browserCompletion = deferred();
  let active = env.subscription;
  let attempts = 0;
  active.unsubscribe = () => {
    void browserCompletion.promise.then(() => { active = null; });
    if (++attempts > 1) return false;
    started.resolve();
    return response.promise;
  };
  env.registration.pushManager.getSubscription = async () => active;
  env.registration.pushManager.subscribe = async () => {
    active = { ...env.subscription, endpoint: "https://push.invalid/next-account" };
    return active;
  };

  const cleaning = env.api.disableLocalPushAfterLogout(guest);
  await started.promise;
  const second = await env.reload();
  await second.setSession(scopedAccess(idB), "refresh-B");
  env.reply = async () => bindingReply(bindB);
  const previousCalls = env.calls.length;
  const resultBeforeRemoval = await second.enableWebPush();
  const newRequests = env.calls.length - previousCalls;
  response.reject(new DOMException("Synthetic interruption", "AbortError"));
  await cleaning;
  browserCompletion.resolve();
  await browserCompletion.promise;
  assert.equal(resultBeforeRemoval, "error");
  assert.equal(newRequests, 0);
  assert.equal(await second.enableWebPush(), "ok");
  assert.equal((await second.readWebPushBinding())?.endpoint, "https://push.invalid/next-account");
});

await check("a late registration answer cannot confirm an endpoint removed while waiting", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  const first = env.api;
  const second = await env.reload();
  const requested = deferred();
  const late = deferred();
  let active = env.subscription;
  active.unsubscribe = async () => { active = null; return true; };
  env.registration.pushManager.getSubscription = async () => active;
  env.reply = async call => {
    if (call.path.endsWith("/unsubscribe")) return ok();
    requested.resolve();
    return late.promise;
  };

  const enabling = second.enableWebPush();
  await requested.promise;
  const removed = await first.disableWebPush();
  late.resolve(bindingReply(bindA));
  assert.equal(removed, true);
  assert.equal(await enabling, "error");
  assert.equal(active, null);
  assert.equal(await second.readWebPushBinding(), undefined);
});


await check("explicit enable recovers an unfinished logout removal before acquiring a fresh endpoint", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  await env.api.setSession(null, null);
  let active = env.subscription;
  active.unsubscribe = async () => false;
  env.registration.pushManager.getSubscription = async () => active;
  await env.api.disableLocalPushAfterLogout(env.api.getSessionGeneration());

  const second = await env.reload();
  await second.setSession(scopedAccess(idB), "refresh-B");
  env.registration.pushManager.subscribe = async () => {
    assert.equal(active, null);
    active = { ...env.subscription, endpoint: "https://push.invalid/recovered" };
    return active;
  };
  env.reply = async () => bindingReply(bindB);
  const previousCalls = env.calls.length;
  assert.equal(await second.enableWebPush(), "error");
  assert.equal(env.calls.length, previousCalls);
  active.unsubscribe = async () => { active = null; return true; };
  assert.equal(await second.enableWebPush(), "ok");
  assert.equal((await second.readWebPushBinding())?.endpoint, "https://push.invalid/recovered");
});

await check("a pending removal hides an enabled flag restored by another tab", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  env.reply = async () => ok();
  const started = deferred();
  const completed = deferred();
  env.subscription.unsubscribe = async () => { started.resolve(); return completed.promise; };
  const disabling = env.api.disableWebPush();
  await started.promise;
  const second = await env.reload();
  const restored = await second.restoreWebPushEnabled();
  completed.resolve(true);
  assert.equal(await disabling, true);
  assert.equal(restored, false);
});


await check("a stale binding cannot restore enabled after registration of a fresh endpoint fails", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");

  let active = env.subscription;
  active.unsubscribe = async () => false;
  env.registration.pushManager.getSubscription = async () => active;
  env.reply = async () => ok();
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(await (await env.reload()).restoreWebPushEnabled(), false);

  active.unsubscribe = async () => { active = null; return true; };
  env.registration.pushManager.subscribe = async () => {
    active = { ...env.subscription, endpoint: "https://push.invalid/fresh-after-remove" };
    return active;
  };
  env.reply = async () => new Response(null, { status: 503 });
  assert.equal(await env.api.enableWebPush(), "error");
  const restored = await env.reload();
  assert.equal((await restored.readWebPushBinding())?.endpoint, env.subscription.endpoint);
  assert.equal(await restored.restoreWebPushEnabled(), false);
});

await check("an unavailable fallback gate leaves the browser subscription in place", async env => {
  await env.api.setSession(scopedAccess(idA), "refresh-A");
  env.reply = async () => bindingReply(bindA);
  assert.equal(await env.api.enableWebPush(), "ok");
  const open = indexedDB.open.bind(indexedDB);
  indexedDB.open = (...args) => {
    if (args[0] === "yuldash-web-push-order") throw new DOMException("Synthetic gate unavailable", "SecurityError");
    return open(...args);
  };
  env.reply = async () => ok();
  assert.equal(await env.api.disableWebPush(), false);
  assert.equal(env.browserUnsubscribes, 0);
  assert.equal(await env.registration.pushManager.getSubscription(), env.subscription);
  indexedDB.open = open;
  assert.equal(await env.api.disableWebPush(), true);
  assert.equal(env.browserUnsubscribes, 1);
});

console.log(`Web Push session cases: ${passed} passed, ${failed} failed`);
if (failed) process.exitCode = 1;
