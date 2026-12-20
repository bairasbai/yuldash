import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
import { all, bundleComponent, button, langMock, mount, text } from "./shallow-harness.mjs";

globalThis.indexedDB = new IDBFactory();
const disk = new Map();
let storageFailure;
function guardStorage(operation, key) {
  if (storageFailure?.operation === operation && storageFailure.key === key) {
    throw new Error("Synthetic storage denial");
  }
}
globalThis.localStorage = {
  get length() { return disk.size; },
  key: i => [...disk.keys()][i] ?? null,
  getItem(key) { guardStorage("read", key); return disk.get(key) ?? null; },
  setItem(key, value) { guardStorage("write", key); disk.set(key, value); },
  removeItem(key) { guardStorage("remove", key); disk.delete(key); },
};
const waits = new Map();
const lock = (key, operation) => {
  const done = (waits.get(key) ?? Promise.resolve()).catch(() => {}).then(operation);
  waits.set(key, done);
  return done;
};
Object.defineProperty(globalThis, "navigator", { configurable: true, value: { locks: { request: lock } } });

const bundled = (await build({
  stdin: {
    contents: "export * from './src/utils/searchHistory'; export * from './src/api/client'; export * from './src/utils/privacy'; export * from './src/utils/storageHealth';",
    resolveDir: fileURLToPath(new URL("../", import.meta.url)), loader: "ts",
  },
  bundle: true, write: false, platform: "node", format: "esm", define: { "import.meta.env": "{}" },
})).outputFiles[0].text;
async function tab(label) {
  const module = await import("data:text/javascript;base64," + Buffer.from(bundled + "\n// " + label).toString("base64"));
  module.activateStorageFence();
  await module.initializeSessionStorage();
  return module;
}
const a = await tab("A"), b = await tab("B");
const make = (from, to = []) => ({ from: Array.isArray(from) ? from : [from], to: Array.isArray(to) ? to : [to] });
const ufa = make("Уфа"), byStop = make(["Уфа", "Ургаза"], "Акъяр");
const add = a.updateSearchHistory;
const start = add([], ufa, 1000);
assert.equal(add(start, byStop, 120999).length, 1);
assert.equal(add(start, byStop, 121000).length, 2);
assert.equal(add(start, byStop, 999).length, 2);
console.log("✓ Уточнение заменяет последнюю запись до двух минут, с точной границей и защитой от перевода часов");

let history = add([], make(["Сибай", "Стерлитамак"], "Орёл"), 100);
history = add(history, make("Акъяр", "Ургаза"), 110);
history = add(history, make(["СТЕРЛИТАМАК", "сибай"], "орел"), 120);
assert.equal(history.length, 2);
assert.deepEqual(history[0].to, ["орел"]);
assert.equal(add(history, make(["Стерлитамак"], "Орёл"), 121).length, 3);
assert.deepEqual(add(history, make([], []), 122), history);
assert.deepEqual(add(history, make(["A", "B", "C", "D"]), 122), history);
assert.equal(Array.from({ length: 8 }).reduce((rows, _, index) => add(rows, make("Город " + index), index), []).length, 5);
console.log("✓ Повторы, порядок, ё/е, сужение, пустой маршрут и максимальный размер списка");
const partialLast = add(add([], byStop, 1000), ufa, 1100);
assert.equal(partialLast.length, 2);
assert.deepEqual(add(partialLast, byStop, 1200, false).map(row => a.searchRouteKey(row)),
  [a.searchRouteKey(byStop), a.searchRouteKey(ufa)]);
console.log("✓ Повтор из истории поднимает маршрут, сохраняя более свежий частичный поиск");
const localized = add([], { ...byStop, labels: { "Ургаза": "Урғаҙа", "Акъяр": "Аҡъяр", "Лишнее": "Чужой город" } }, 1000);
assert.deepEqual(Object.entries(localized[0].labels), [["Ургаза", "Урғаҙа"], ["Акъяр", "Аҡъяр"]]);
console.log("✓ Справочные подписи сохраняются только для выбранных городов");



const old = a.getSessionGeneration();
await a.recordSearch(old, ufa);
assert.deepEqual((await a.readSearchHistory(old))[0].from, ["Уфа"]);
assert.deepEqual((await b.readSearchHistory(old))[0].from, ["Уфа"]);
const storage = a.SEARCH_HISTORY_KEY;
assert.deepEqual(Object.keys(JSON.parse(disk.get(storage)).entries[0]).sort(), ["at", "from", "to"]);
console.log("✓ Другая вкладка того же входа видит только города и время записи");

const after = await b.setSession("synthetic-access", "synthetic-refresh", undefined, old);
b.clearPersonalSearchHistory();
assert.ok(after && after !== old && !disk.has(storage));
assert.equal(a.getSessionGeneration(), old, "старая вкладка ещё не получила сигнал");
assert.equal(await a.readSearchHistory(old), undefined);
assert.equal(await a.recordSearch(old, ufa), undefined);
assert.deepEqual(await a.removeSearch(old, a.searchRouteKey(ufa)), { status: "stale" });
assert.deepEqual(await a.clearSearchHistory(old), { status: "stale" });
assert.equal(disk.has(storage), false);
await b.recordSearch(after, byStop);
await a.clearSearchHistory(old);
assert.deepEqual((await b.readSearchHistory(after))[0].to, ["Акъяр"]);
console.log("✓ Устаревшая вкладка не читает, не пишет и не стирает историю нового входа");

disk.set(storage, JSON.stringify({ generation: old, entries: start }));
assert.deepEqual(await b.readSearchHistory(after), []);
disk.set(storage, "{");
assert.deepEqual(await b.readSearchHistory(after), []);
await b.recordSearch(after, byStop);
assert.deepEqual(await b.removeSearch(after, b.searchRouteKey(byStop)), { status: "ok", value: [] });
assert.equal(disk.has(storage), false);
console.log("✓ Чужая и повреждённая запись скрыты, удаление сохраняется сразу");
await b.recordSearch(after, byStop);
const remove = b.removeSearch(after, b.searchRouteKey(byStop));
const repeat = b.repeatSearch(after, b.searchRouteKey(byStop), () => true);
assert.deepEqual(await remove, { status: "ok", value: [] });
assert.equal(await repeat, undefined);
assert.equal(disk.has(storage), false);
await b.recordSearch(after, byStop);
assert.equal(await b.repeatSearch(after, b.searchRouteKey(byStop), () => false), undefined);
assert.equal((await b.readSearchHistory(after)).length, 1);
await b.clearSearchHistory(after);
console.log("✓ Повтор не восстанавливает запись, удалённую другой вкладкой, и не продолжает после закрытия шторки");


const guest = b.setSession(null, null, undefined, after);
const stale = b.recordSearch(after, byStop);
assert.ok(await guest);
assert.equal(await stale, undefined);
assert.equal(disk.has(storage), false);

for (const [operation, kind] of [["read", "clear"], ["write", "remove"], ["remove", "clear"]]) {
  const denied = await tab(`denied-${operation}`);
  const generation = denied.getSessionGeneration();
  await denied.recordSearch(generation, ufa, false);
  await denied.recordSearch(generation, byStop, false);
  const stored = disk.get(storage);
  assert.equal(JSON.parse(stored).entries.length, 2);
  storageFailure = { operation, key: storage };
  try {
    const result = kind === "clear"
      ? await denied.clearSearchHistory(generation)
      : await denied.removeSearch(generation, denied.searchRouteKey(byStop));
    assert.deepEqual(result, { status: "unavailable" });
    assert.equal(disk.get(storage), stored);
    assert.equal(denied.storageFenced(), true);
    assert.equal(await denied.readSearchHistory(generation), undefined);
  } finally {
    storageFailure = undefined;
    disk.delete(storage);
  }
}
console.log("✓ Отказ чтения, записи или удаления не подтверждает успех и активирует защиту хранилища");

const guestGeneration = b.getSessionGeneration();
await b.recordSearch(guestGeneration, byStop);
const lockedSnapshot = disk.get(storage);
assert.ok(lockedSnapshot);
Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
assert.equal(await b.recordSearch(guestGeneration, ufa), undefined);
assert.deepEqual(await b.clearSearchHistory(guestGeneration), { status: "unavailable" });
assert.deepEqual(await b.removeSearch(guestGeneration, b.searchRouteKey(byStop)), { status: "unavailable" });
assert.equal(disk.get(storage), lockedSnapshot);
console.log("✓ Без межвкладочной блокировки запись и удаление не меняют историю");


const historyCard = await bundleComponent("src/components/SearchHistory.tsx", {
  mocks: {
    "/i18n/lang": langMock("ru"),
    "/nearbyFeed": "export const chosenNames = (cities) => cities;",
    "/api/client": "export const getSessionGeneration = () => 'fixture-session';",
    "/utils/sessionCredentials": "export const isSessionStorageSignal = () => false; export const subscribeSessionChanges = () => () => {};",
    "/utils/storageHealth": "export const storageFenced = () => globalThis.historyUiFixture.fenced; export const subscribeStorageFailure = callback => { globalThis.historyUiFixture.onFailure = callback; return () => {}; };",
    "/utils/searchHistory": [
      "export const searchRouteKey = route => route.from[0];",
      "export const readSearchHistory = async () => globalThis.historyUiFixture.entries;",
      "export const repeatSearch = async () => undefined;",
      "export const removeSearch = (...args) => globalThis.historyUiFixture.remove(...args);",
      "export const clearSearchHistory = (...args) => globalThis.historyUiFixture.clear(...args);",
    ].join("\n"),
  },
});

const historyFixtures = [make("Уфа", "Бирск"), make("Сибай", "Баймак")];
const uiFixture = globalThis.historyUiFixture = { fenced: false, entries: historyFixtures };
const savedWindow = globalThis.window;
const savedFrame = globalThis.requestAnimationFrame;
globalThis.window = { addEventListener() {}, removeEventListener() {} };
globalThis.requestAnimationFrame = (callback) => { callback(); return 1; };
try {
  for (const kind of ["clear", "remove"]) {
    const view = mount(historyCard, {
      generation: "fixture-session",
      filter: { fromOptions: [], toOptions: [], found: [] },
      onRepeat() {},
    });
    let calls = 0;
    const nextRows = kind === "clear" ? [] : historyFixtures.slice(1);
    uiFixture.entries = historyFixtures;
    uiFixture[kind] = async () => {
      calls += 1;
      if (calls === 1) return { status: "unavailable" };
      uiFixture.entries = nextRows;
      return { status: "ok", value: nextRows };
    };
    const alert = () => all(view.tree).find((node) => node.props?.role === "alert");
    const confirm = () => all(view.tree).find((node) => node.props?.role === "group");
    const remove = () => all(view.tree).find((node) => node.props?.className === "search-history__remove");
    try {
      await view.settle();
      view.tree.props.ref.current = {
        closest(selector) { return selector === ".nbs" ? { focus() {} } : null; },
        querySelector() { return null; },
      };
      if (kind === "clear") {
        button(view.tree, "Очистить историю").props.onClick();
        await view.settle();
      }
      const click = () => (kind === "clear" ? button(view.tree, "Очистить") : remove()).props.onClick();
      click();
      await view.settle();
      assert.match(text(alert()), /Не удалось (очистить|удалить)/);
      assert.match(text(view.tree), /Уфа.*Бирск/);
      assert.equal(Boolean(confirm()), kind === "clear");
      click();
      await view.settle();
      assert.equal(calls, 2);
      assert.equal(alert(), undefined);
      assert.doesNotMatch(text(view.tree), /Уфа.*Бирск/);
      if (kind === "remove") assert.match(text(view.tree), /Сибай.*Баймак/);
    } finally { view.unmount(); }
  }

  uiFixture.entries = historyFixtures;
  const hidden = mount(historyCard, {
    generation: "fixture-session",
    filter: { fromOptions: [], toOptions: [], found: [] },
    onRepeat() {},
  });
  try {
    await hidden.settle();
    assert.match(text(hidden.tree), /Уфа.*Бирск/);
    uiFixture.fenced = true;
    uiFixture.onFailure();
    await hidden.settle();
    assert.equal(hidden.tree, null);
  } finally { hidden.unmount(); }
} finally {
  globalThis.window = savedWindow;
  globalThis.requestAnimationFrame = savedFrame;
  delete globalThis.historyUiFixture;
}
console.log("✓ История показывает отказ обеих команд, сохраняет записи и принимает явный повтор");
console.log("✓ Глобальная блокировка скрывает историю до восстановления");
