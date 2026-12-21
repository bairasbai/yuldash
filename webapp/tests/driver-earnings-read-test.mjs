import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

// Execute the real screen with synthetic session, requests and React state.
const mocks = {
  react: `const f = () => globalThis.earningsTest;
    const same = (a, b) => Array.isArray(a) && a.length === b.length && a.every((value, index) => Object.is(value, b[index]));
    export const useState = initial => {
      const h = f(), index = h.cursor++;
      if (!(index in h.slots)) h.slots[index] = typeof initial === "function" ? initial() : initial;
      return [h.slots[index], value => {
        const previous = h.slots[index];
        h.slots[index] = typeof value === "function" ? value(previous) : value;
        if (!Object.is(previous, h.slots[index])) h.dirty = true;
      }];
    };
    export const useRef = value => {
      const h = f(); return h.slots[h.cursor++] ??= { current: value };
    };
    export const useCallback = (value, deps) => {
      const h = f(), index = h.cursor++, old = h.slots[index];
      if (!old || !same(old.deps, deps)) h.slots[index] = { deps, value };
      return h.slots[index].value;
    };
    const addEffect = (phase, effect, deps) => {
      const h = f(), index = h.cursor++, old = h.slots[index];
      if (!old || !same(old.deps, deps)) h.effects.push(() => {
        old?.dispose?.(); h.slots[index] = { deps, phase, dispose: effect() };
      });
    };
    export const useEffect = (effect, deps) => addEffect("passive", effect, deps);
    export const useLayoutEffect = (effect, deps) => addEffect("layout", effect, deps);
    export const useSyncExternalStore = (_subscribe, snapshot) => snapshot();`,
  "react/jsx-runtime": `export const Fragment = "Fragment";
    export const jsx = (type, props, key) => ({ type, props, key }); export const jsxs = jsx;`,
  "react-router-dom": "export const useNavigate = () => () => {};",
  "../auth/AuthProvider": `export const useAuth = () => ({ status: "authed",
    user: { id: globalThis.earningsTest.owner.userId } });`,
  "../i18n/lang": "export const useLang = () => ({ appText: (ru, ba) => globalThis.earningsTest.ba ? ba : ru });",
  "../utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
  "../utils/format": "export const pluralRu = (_n, _one, _few, many) => many;",
  "../api/client": `export const ApiError = globalThis.EarningsTestApiError;
    export const getSessionGeneration = () => globalThis.earningsTest.owner.generation;
    export const getAccountSession = () => globalThis.earningsTest.owner;
    export const isAccountSession = owner => owner.userId === globalThis.earningsTest.owner.userId &&
      owner.generation === globalThis.earningsTest.owner.generation;`,
  "../api/driver": "export const fetchDriverEarnings = (period, signal) => globalThis.earningsTest.read(period, signal);",
};
const stubs = {
  "../components/States": ["LoadingList", "ErrorState", "EmptyStateCard"],
  "./ConsentsScreen": ["SubHeader"],
  "../components/moneyUi": ["EarnPeriodChips", "MoneyDayRow", "MoneyLine", "MoneySectionHeader", "MoneyTotalsCard"],
  "../components/Icons": ["IconCalendar", "IconCar", "IconClockCal", "IconTrend"],
};
for (const [path, names] of Object.entries(stubs)) {
  mocks[path] = names.map(name => `export const ${name} = "${name}";`).join("\n");
}
globalThis.EarningsTestApiError = class ApiError extends Error {
  constructor(status) { super("failed"); this.status = status; }
};
const built = await build({
  entryPoints: [fileURLToPath(new URL("../src/screens/DriverEarningsScreen.tsx", import.meta.url))],
  platform: "node", format: "esm", jsx: "automatic", bundle: true, write: false,
  plugins: [{ name: "fake-earnings-dependencies", setup(plugin) {
    plugin.onResolve({ filter: /.*/ }, ({ path }) => path in mocks ? { path, namespace: "fake" } : undefined);
    plugin.onLoad({ filter: /.*/, namespace: "fake" }, ({ path }) => ({ contents: mocks[path], loader: "js" }));
  } }],
});
const { default: Screen } = await import(`data:text/javascript;base64,${Buffer.from(built.outputFiles[0].text).toString("base64")}`);

function createFixture() {
  const h = globalThis.earningsTest = {
    owner: { generation: "fixture-a", userId: 42 }, slots: [], effects: [], cursor: 0,
    dirty: true, key: null, tree: null, ba: false, calls: [],
    read(period, signal) {
      return new Promise((resolve, reject) => h.calls.push({ period, signal, resolve, reject }));
    },
  };
  return h;
}
function flushEffects(h) {
  for (const effect of h.effects) effect();
}
function unmount(h) {
  for (const slot of h.slots) slot?.dispose?.();
  h.slots = [];
  h.key = null;
}
async function render(h) {
  for (let attempt = 0; attempt < 12; attempt++) {
    if (h.dirty) {
      h.dirty = false;
      h.cursor = 0;
      h.effects = [];
      const root = Screen();
      if (typeof root?.type === "function") {
        if (h.key !== root.key) unmount(h);
        h.key = root.key;
        h.tree = root.type(root.props);
      } else {
        h.tree = root;
      }
      flushEffects(h);
    }
    await Promise.resolve();
  }
  assert.equal(h.dirty, false);
}
function find(tree, type) {
  if (!tree || typeof tree !== "object") return undefined;
  if (tree.type === type) return tree;
  return [tree.props?.children].flat(Infinity).map(child => find(child, type)).find(Boolean);
}
function data(period, total = 100) {
  return { period, total, trips: total ? 1 : 0, by_day: total ? [{ date: "2026-12-16", sum: total, trips: 1 }] : [] };
}
function failure(status) { return Object.assign(new Error("fixture failure"), { status }); }
const cases = [
  ["запоздалый повтор недели не подменяет полученный месяц", async h => {
    h.calls[0].reject(failure(503)); await render(h);
    const retry = find(h.tree, "ErrorState").props.onRetry;
    retry(); await render(h);
    const week = h.calls[1];
    find(h.tree, "EarnPeriodChips").props.onSelect("month"); await render(h);
    h.calls[2].resolve(data("month", 221)); await render(h);
    week.resolve(data("week", 333)); await render(h);
    assert.equal(find(h.tree, "MoneyTotalsCard").props.value, "221 ₽");
    assert.equal(week.signal?.aborted, true);
    retry(); await render(h);
    assert.deepEqual(h.calls.map(call => call.period), ["week", "week", "month"]);
  }],
  ["отмена первого чтения не публикует его запоздалый результат", async h => {
    const week = h.calls[0];
    find(h.tree, "EarnPeriodChips").props.onSelect("all"); await render(h);
    h.calls[1].resolve(data("all", 444)); await render(h);
    week.resolve(data("week", 555)); await render(h);
    assert.equal(week.signal?.aborted, true);
    assert.equal(find(h.tree, "MoneyTotalsCard").props.value, "444 ₽");
  }],
  ["отложенный отказ повтора не скрывает данные выбранного периода", async h => {
    h.calls[0].reject(failure(503)); await render(h);
    find(h.tree, "ErrorState").props.onRetry(); await render(h);
    find(h.tree, "EarnPeriodChips").props.onSelect("month"); await render(h);
    h.calls[2].resolve(data("month", 777)); await render(h);
    h.calls[1].reject(failure(503)); await render(h);
    assert.equal(find(h.tree, "ErrorState"), undefined);
    assert.equal(find(h.tree, "MoneyTotalsCard").props.value, "777 ₽");
  }],
  ["один показ ошибки разрешает только один повтор текущего чтения", async h => {
    h.calls[0].reject(failure(503)); await render(h);
    const retry = find(h.tree, "ErrorState").props.onRetry;
    retry(); retry(); await render(h);
    assert.equal(h.calls.length, 2);
    assert.ok(h.calls[1].signal);
  }],
  ["после смены аккаунта результат прежнего сеанса не возвращается", async h => {
    const initial = h.calls[0];
    h.owner = { userId: 43, generation: "fixture-b" }; h.dirty = true; await render(h);
    assert.equal(initial.signal?.aborted, true);
    assert.equal(h.calls.length, 2);
    h.calls[1].resolve(data("week", 215)); await render(h);
    initial.resolve(data("week", 176)); await render(h);
    assert.equal(find(h.tree, "MoneyTotalsCard").props.value, "215 ₽");
  }],
  ...[404, 405].map(status => [`HTTP ${status} показывает ошибку и один повтор чтения`, async h => {
    h.calls[0].reject(new globalThis.EarningsTestApiError(status)); await render(h);
    find(h.tree, "ErrorState").props.onRetry(); await render(h);
    assert.deepEqual(h.calls.map(call => call.period), ["week", "week"]);
    assert.ok(h.calls[1].signal);
  }]),
  ["ответ с чужим периодом не отображается как текущий", async h => {
    h.calls[0].resolve(data("month", 999)); await render(h);
    assert.equal(find(h.tree, "MoneyTotalsCard"), undefined);
    assert.ok(find(h.tree, "ErrorState"));
  }],
  ["быстрое переключение обратно загружает окончательно выбранный период", async h => {
    const select = find(h.tree, "EarnPeriodChips").props.onSelect;
    select("month");
    select("week");
    await render(h);
    assert.deepEqual(h.calls.map(call => call.period), ["week", "week"]);
    assert.equal(h.calls[0].signal?.aborted, true);
    h.calls[1].resolve(data("week", 163)); await render(h);
    assert.equal(find(h.tree, "MoneyTotalsCard").props.value, "163 ₽");
  }],
  ["прежний повтор заблокирован до пассивной очистки при уходе", async h => {
    h.calls[0].reject(failure(503)); await render(h);
    const retry = find(h.tree, "ErrorState").props.onRetry;
    for (const slot of h.slots) {
      if (slot?.phase === "layout") slot.dispose?.();
    }
    retry();
    assert.equal(h.calls.length, 1);
  }],
  ["повтор из покинутого экрана не начинает чтение", async h => {
    h.calls[0].reject(failure(503)); await render(h);
    const retry = find(h.tree, "ErrorState").props.onRetry;
    unmount(h);
    retry();
    assert.equal(h.calls.length, 1);
  }],
  ["успешный нулевой заработок остаётся пустой историей", async h => {
    h.calls[0].resolve(data("week", 0)); await render(h);
    assert.ok(find(h.tree, "EmptyStateCard"));
    assert.equal(find(h.tree, "MoneyTotalsCard").props.value, "0 ₽");
  }],
];
let failed = 0;
for (const [name, run] of cases) {
  const h = createFixture();
  try {
    await render(h);
    await run(h);
    console.log(`✓ ${name}`);
  } catch (error) {
    failed++;
    console.error(`✗ ${name}: ${error.message}`);
  } finally {
    unmount(h);
  }
}
if (failed) process.exitCode = 1;
