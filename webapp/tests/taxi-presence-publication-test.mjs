import assert from "node:assert/strict";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const publication = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const hook = await build({
  stdin: {
    contents: 'export { startTaxiPresence } from "./src/utils/taxiPresencePublication";',
    resolveDir: fileURLToPath(new URL("../", import.meta.url)),
  },
  bundle: true, format: "esm", platform: "node", write: false,
  plugins: [{
    name: "presence-fixture",
    setup(builder) {
      builder.onResolve({ filter: /^\.\.\/api\/(client|instant)$/ }, args => ({ path: args.path, namespace: "fixture" }));
      builder.onLoad({ filter: /client$/, namespace: "fixture" }, () => ({
        contents: `
          export const getSessionGeneration = () => globalThis.presenceFixture.generation;
          export class ApiError extends Error {
            constructor(status, message, code) {
              super(message); this.status = status; this.code = code;
            }
          }
        `,
      }));
      builder.onLoad({ filter: /instant$/, namespace: "fixture" }, () => ({
        contents: `
          export const isPresencePublicationId = value => typeof value === "string" && value.length === 36;
          import { ApiError } from "../api/client";
          export const openPresencePublication = scope => globalThis.presenceFixture.open(scope, ApiError);
          export const recordPresenceShift = (lat, lng, scope) => globalThis.presenceFixture.shift(lat, lng, scope);
          export const sendPresence = (lat, lng, id, scope) => globalThis.presenceFixture.send(lat, lng, id, scope);
          export const revokePresencePublication = (id, generation) => globalThis.presenceFixture.revoke(id, generation);
        `,
      }));
    },
  }],
});
const { startTaxiPresence } = await import("data:text/javascript;base64," + Buffer.from(hook.outputFiles[0].text).toString("base64"));
const settle = () => new Promise(resolve => setImmediate(resolve));
const hold = () => {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
};

function fixture(stored = new Map(), generation = "driver-a", owners = null) {
  const watchers = [];
  const reads = [];
  const window = new EventTarget();
  const permission = new EventTarget();
  const calls = [];
  const fixes = [];
  const acknowledgements = [];
  const errors = [];
  window.setInterval = (beat) => { r.beat = beat; return 1; };
  window.clearInterval = () => {};
  window.setTimeout = setTimeout;
  window.clearTimeout = clearTimeout;
  permission.state = "granted";
  const r = {
    generation, watchers, reads, calls, stored, fixes, acknowledgements, errors, opened: 0,
    opening: null, sending: null, failRevoke: false, failOpen: false,
    async open(scope, ApiError) {
      scope.beforePost();
      const id = publication(++r.opened);
      calls.push(["open", id, scope.generation]);
      if (r.opening) await r.opening.promise;
      if (r.failOpen) throw new ApiError(503, "Redis unavailable");
      return id;
    },
    async shift(lat, lng, scope) {
      scope.beforePost();
      calls.push(["shift", scope.generation, lat, lng]);
      return { ok: false, ttl_sec: 60, shift_seconds_online: 15, shift_remaining_sec: 5 };
    },
    async send(lat, lng, id, scope) {
      const wait = r.sending;
      if (wait) await wait.promise;
      scope.beforePost();
      calls.push(["send", id, scope.generation, lat, lng]);
      return { ok: true, ttl_sec: 60, shift_seconds_online: 15, shift_remaining_sec: 5 };
    },
    async revoke(id, owner) {
      calls.push(["revoke", id, owner]);
      if (r.failRevoke) throw new Error("network is unavailable");
    },
    point(watch = watchers.at(-1)) {
      watch.fix({ timestamp: Date.now() - 1000 + ++r.tick, coords: { latitude: 50, longitude: 25 } });
    },
    tick: 0,
    silentPermission(state) { permission.state = state; },
    permission(state) {
      permission.state = state;
      permission.dispatchEvent(new Event("change"));
    },
    online() { window.dispatchEvent(new Event("online")); },
    pagehide() { window.dispatchEvent(new Event("pagehide")); },
    stop() {},
    run() {
      r.stop = startTaxiPresence({
        generation: r.generation, period: 15000,
        onFix: point => fixes.push(point),
        onHeartbeat: reply => acknowledgements.push(reply),
        onError: error => errors.push(error),
      });
    },
  };
  const geo = {
    watchPosition(fix, fail) {
      watchers.push({ fix, fail, cleared: false });
      return watchers.length;
    },
    clearWatch(id) { watchers[id - 1].cleared = true; },
    getCurrentPosition(fix, fail) { reads.push({ fix, fail }); },
  };
  globalThis.presenceFixture = r;
  const locks = owners && {
    async request(name, options, run) {
      assert.equal(options.ifAvailable, true);
      if (owners.has(name)) return run(null);
      owners.add(name);
      try { return await run({ name }); }
      finally { owners.delete(name); }
    },
  };
  Object.defineProperty(globalThis, "navigator", {
    value: { geolocation: geo, permissions: { async query() { return permission; } }, locks },
    configurable: true,
  });
  globalThis.window = window;
  globalThis.sessionStorage = {
    getItem: key => stored.get(key) ?? null,
    setItem: (key, value) => stored.set(key, value),
    removeItem: key => stored.delete(key),
  };
  return r;
}

let failed = 0;
async function check(name, run) {
  try {
    await run();
    console.log(`  ✓ ${name}`);
  } catch (error) {
    failed++;
    console.error(`  ✗ ${name}: ${error.message}`);
  } finally {
    globalThis.presenceFixture?.stop();
    await settle();
  }
}

await check("Отправка ждёт выданный идентификатор и привязана к текущему входу", async () => {
  const r = fixture();
  r.opening = hold();
  r.run();
  await settle();
  r.point();
  await settle();
  assert.deepEqual(r.calls, [["open", publication(1), "driver-a"]]);
  r.opening.resolve();
  await settle();
  assert.deepEqual(r.calls.at(-1), ["send", publication(1), "driver-a", 50, 25]);
  assert.equal(r.acknowledgements[0].shift_seconds_online, 15);
  r.stop();
  await settle();
});

await check("Отказ наблюдателя отзывает текущую точку и ограждает поздние callbacks", async () => {
  const r = fixture();
  r.run();
  const old = r.watchers[0];
  await settle();
  r.point();
  await settle();
  old.fail({ code: 1 });
  r.point(old);
  r.reads[0].fail({ code: 1 });
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open", "send", "revoke"]);
  assert.deepEqual(r.calls.at(-1), ["revoke", publication(1), "driver-a"]);
  assert.equal(old.cleared, true);
  assert.equal(r.fixes.at(-1), null);
  assert.equal(r.errors.length, 0);
  r.stop();
});

await check("Отказ при запросе разрешения сервера не отправляет позднюю точку", async () => {
  const r = fixture();
  r.opening = hold();
  r.run();
  await settle();
  r.point();
  await settle();
  r.permission("denied");
  r.opening.resolve();
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open", "revoke"]);
  assert.equal(r.acknowledgements.length, 0);
  r.stop();
});

await check("Отзыв между запросом и повторной проверкой не пропускает отправку", async () => {
  const r = fixture();
  r.sending = hold();
  r.run();
  await settle();
  r.point();
  await settle();
  r.permission("denied");
  r.sending.resolve();
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open", "revoke"]);
  assert.equal(r.errors.length, 0);
  r.stop();
});

await check("После отказа новый доступ создаёт новый источник, старый callback игнорируется", async () => {
  const r = fixture();
  r.run();
  await settle();
  const old = r.watchers[0];
  r.point();
  await settle();
  r.permission("denied");
  await settle();
  r.permission("granted");
  r.point(old);
  r.point();
  await settle();
  assert.deepEqual(r.calls, [
    ["open", publication(1), "driver-a"],
    ["send", publication(1), "driver-a", 50, 25],
    ["revoke", publication(1), "driver-a"],
    ["open", publication(2), "driver-a"],
    ["send", publication(2), "driver-a", 50, 25],
  ]);
  r.stop();
  await settle();
});

await check("Неудачный отзыв переживает перезапуск и уходит только с исходным входом", async () => {
  const r = fixture();
  r.failRevoke = true;
  r.run();
  await settle();
  r.point();
  await settle();
  r.permission("denied");
  await settle();
  r.stop();
  assert.equal(r.stored.size, 1);
  const other = fixture(r.stored, "driver-b");
  other.run();
  await settle();
  assert.deepEqual(other.calls, []);
  other.stop();
  const retry = fixture(r.stored);
  retry.run();
  await settle();
  assert.deepEqual(retry.calls, [["revoke", publication(1), "driver-a"]]);
  assert.equal(retry.stored.size, 0);
  retry.stop();
});

await check("Переключение входа во время отправки запрещает повтор запроса", async () => {
  const r = fixture();
  r.sending = hold();
  r.run();
  await settle();
  r.point();
  await settle();
  r.generation = "driver-b";
  r.sending.resolve();
  await settle();
  assert.deepEqual(r.calls, [["open", publication(1), "driver-a"]]);
  assert.equal(r.acknowledgements.length, 0);
  r.stop();
});

await check("Тайм-аут запроса позволяет отправить новый замер в том же источнике", async () => {
  const r = fixture();
  const callbacks = new Map();
  let serial = 0;
  window.setTimeout = callback => { callbacks.set(++serial, callback); return serial; };
  window.clearTimeout = id => callbacks.delete(id);
  r.sending = hold();
  r.run();
  await settle();
  r.point();
  await settle();
  assert.equal(callbacks.size, 1);
  for (const terminate of callbacks.values()) terminate();
  r.sending.resolve();
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open"]);
  r.sending = null;
  r.beat();
  r.reads.at(-1).fix({
    timestamp: Date.now() - 500,
    coords: { latitude: 51, longitude: 26 },
  });
  await settle();
  assert.deepEqual(r.calls.at(-1), ["send", publication(1), "driver-a", 51, 26]);
  assert.equal(r.acknowledgements.length, 1);
  r.stop();
  await settle();
});

await check("Завершение старого входа не восстанавливает очередь уже очищенной вкладки", async () => {
  const r = fixture();
  r.run();
  await settle();
  r.point();
  await settle();
  r.generation = "driver-b";
  r.stored.clear();
  r.stop();
  await settle();
  assert.equal(r.stored.size, 0);
  assert.deepEqual(r.calls.map(call => call[0]), ["open", "send"]);
});

await check("Перед отправкой проверяется отказ браузера даже до события change", async () => {
  const r = fixture();
  r.sending = hold();
  r.run();
  await settle();
  r.point();
  await settle();
  r.silentPermission("denied");
  r.sending.resolve();
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open", "revoke"]);
  assert.equal(r.fixes.at(-1), null);
  r.stop();
});

await check("Тайм-аут GPS не отзывает разрешение публикации", async () => {
  const r = fixture();
  r.run();
  await settle();
  r.point();
  await settle();
  r.watchers[0].fail({ code: 3 });
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open", "send"]);
  assert.equal(r.fixes.at(-1), null);
  r.stop();
  await settle();
});

await check("Смена продолжает считаться, если Redis недоступен при первой выдаче источника", async () => {
  const r = fixture();
  r.failOpen = true;
  r.run();
  await settle();
  r.point();
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open", "shift"]);
  assert.equal(r.acknowledgements[0].shift_seconds_online, 15);
  assert.equal(r.acknowledgements[0].ok, false);
  r.stop();
});

await check("После отзыва запоздалая ошибка регистрации не инициирует отметку смены", async () => {
  const r = fixture();
  r.opening = hold();
  r.failOpen = true;
  r.run();
  await settle();
  r.point();
  await settle();
  r.permission("denied");
  r.opening.resolve();
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open"]);
  assert.equal(r.acknowledgements.length, 0);
  r.stop();
});

await check("Перезагрузка до обработчика отзыва восстанавливает свой сохранённый источник", async () => {
  const r = fixture(new Map(), "driver-a", new Set());
  r.run();
  await settle();
  r.point();
  await settle();
  assert.deepEqual(r.calls.map(call => call[0]), ["open", "send"]);

  // Reload destroys the previous document and its locks without running React cleanup.
  const cold = fixture(r.stored, "driver-a", new Set());
  cold.silentPermission("denied");
  cold.run();
  await settle();
  assert.deepEqual(cold.calls, [["revoke", publication(1), "driver-a"]]);
  assert.equal(cold.stored.size, 0);
});

await check("Дубликат вкладки не отзывает источник, которым ещё владеет открытый документ", async () => {
  const locks = new Set();
  const original = fixture(new Map(), "driver-a", locks);
  original.run();
  await settle();
  original.point();
  await settle();
  const duplicate = fixture(new Map(original.stored), "driver-a", locks);
  duplicate.silentPermission("denied");
  duplicate.run();
  await settle();
  assert.deepEqual(duplicate.calls, []);
  assert.equal(locks.size, 1);
});

await check("При уходе со страницы без Web Locks отзыв восстанавливается из очереди", async () => {
  const old = fixture();
  old.failRevoke = true;
  old.run();
  await settle();
  old.point();
  await settle();
  old.pagehide();
  old.point();
  await settle();
  assert.deepEqual(old.calls.map(call => call[0]), ["open", "send", "revoke"]);
  const cold = fixture(old.stored);
  cold.silentPermission("denied");
  cold.run();
  await settle();
  assert.deepEqual(cold.calls, [["revoke", publication(1), "driver-a"]]);
  assert.equal(cold.stored.size, 0);
});

if (failed) throw new Error(`${failed} taxi presence checks failed`);
