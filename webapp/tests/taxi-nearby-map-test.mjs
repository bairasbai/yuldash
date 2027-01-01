import assert from "node:assert/strict";
import { finish, load, mount, REACT, settle, test } from "./fake-react.mjs";

const calls = [];
globalThis.__nearby = (lat, lng, signal) =>
  new Promise((resolve, reject) => calls.push({ lat, lng, signal, resolve, reject }));

const { useTaxiNearbyMap } = await load('export * from "./src/screens/useTaxiNearbyMap";', [
  [/^react$/, REACT],
  [/\/api\/instant$/, 'export const fetchNearbyDrivers = (...args) => globalThis.__nearby(...args);'],
]);
const render = ({ lat }) => useTaxiNearbyMap(lat, 56);
const marker = (lat, eta_min) => ({ lat, lng: 56, eta_min });

await test("Смена точки подачи очищает маркеры до ответа; A → B → A ждёт новый ответ", async () => {
  const view = mount(render, { lat: 54 });
  calls[0].resolve({ drivers: [marker(54, 1)] });
  await settle(view);
  assert.deepEqual(view.tree, [marker(54, 1)]);

  assert.deepEqual(view.render({ lat: 55 }), []);
  assert.equal(calls[0].signal.aborted, true);
  assert.deepEqual(view.render({ lat: 54 }), []);
  assert.equal(calls[1].signal.aborted, true);
  calls[1].resolve({ drivers: [marker(55, 99)] }); // транспорт мог ответить несмотря на отмену
  await settle(view);
  assert.deepEqual(view.tree, []);
  calls[2].resolve({ drivers: [marker(54, 3)] });
  await settle(view);
  assert.deepEqual(view.tree, [marker(54, 3)]);
  view.unmount();
});

await test("Сбой и удаление точки не возвращают старые маркеры", async () => {
  const view = mount(render, { lat: 54 });
  calls.at(-1).resolve({ drivers: [marker(54, 1)] });
  await settle(view);
  assert.deepEqual(view.render({ lat: 57 }), []);
  calls.at(-1).reject(new Error("503"));
  await settle(view);
  assert.deepEqual(view.tree, []);
  assert.deepEqual(view.render({ lat: 58 }), []);
  calls.at(-1).resolve({ drivers: [marker(58, 8)] });
  await settle(view);
  assert.deepEqual(view.tree, [marker(58, 8)]);
  const reads = calls.length;
  assert.deepEqual(view.render({ lat: undefined }), []);
  assert.equal(calls.length, reads);
  view.unmount();
});
await test("Повторный заказ: пустой ответ устаревает, возврат во вкладку запускает новую проверку", async () => {
  const visible = new Map();
  const listeners = {
    addEventListener: (name, listener) => visible.set(name, listener),
    removeEventListener: name => visible.delete(name),
  };
  const original = { document: globalThis.document, window: globalThis.window,
    setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout };
  const timeouts = new Map();
  let nextTimer = 0;
  globalThis.document = { ...listeners, hidden: false };
  globalThis.window = listeners;
  globalThis.setTimeout = callback => { timeouts.set(++nextTimer, callback); return nextTimer; };
  globalThis.clearTimeout = id => timeouts.delete(id);
  const view = mount(() => useTaxiNearbyMap(54, 56, true));
  try {
    assert.equal(view.tree, null);
    calls.at(-1).resolve({ drivers: [] });
    await settle(view);
    assert.deepEqual(view.tree, []);
    assert.equal(timeouts.size, 1);
    [...timeouts.values()][0]();
    await settle(view);
    assert.equal(view.tree, null);

    const reads = calls.length;
    document.hidden = true;
    visible.get("visibilitychange")();
    assert.equal(calls.length, reads);
    document.hidden = false;
    visible.get("visibilitychange")();
    assert.equal(calls.length, reads + 1);
    assert.equal(view.tree, null);
    calls.at(-1).resolve({ drivers: [marker(54, 3)] });
    await settle(view);
    assert.deepEqual(view.tree, [marker(54, 3)]);
  } finally {
    view.unmount();
    Object.assign(globalThis, original);
  }
  assert.equal(visible.size, 0);
});
finish();
