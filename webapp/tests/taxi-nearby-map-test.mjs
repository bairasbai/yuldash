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
finish();
