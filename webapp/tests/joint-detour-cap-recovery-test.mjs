import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
import { all, bundleComponent, button, checker, mount, text } from "./shallow-harness.mjs";

const t = checker();
const origin = "https://joint-cap-recovery.example.test";
const basePath = "/bookings/42/detour";
const scope = {
  pickup_proposal_id: "pickup",
  pickup_proposal_version: 2,
  dropoff_proposal_id: "dropoff",
  dropoff_proposal_version: 3,
};
const receipt = {
  offer_id: "a".repeat(24), maximum_rubles: 0,
  pickup_proposal_version: 2, dropoff_proposal_version: 3,
};
const confirm = { kind: "confirm", scope, receipt };
const accept = { kind: "accept", scope, receipt };
const quote = { kind: "quote", scope };
const receiptPath = basePath + "/joint-cap/receipts/" + receipt.offer_id;
const token = id => "synthetic." + Buffer.from(JSON.stringify({ sub: String(id), sid: "a".repeat(64) })).toString("base64url") +
  ".signature";
const response = (data, status = 200) => new Response(JSON.stringify(data), { status });
const notFound = () => response({ detail: { code: "detour_cap_unavailable" } }, 404);

globalThis.indexedDB = new IDBFactory();
const storage = new Map();
globalThis.localStorage = {
  getItem: key => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, String(value)),
  removeItem: key => storage.delete(key),
};
Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
globalThis.location = { href: origin + "/" };
let reply = () => { throw new Error("unexpected fetch"); };
const requests = [];
globalThis.fetch = async (url, init) => {
  const address = new URL(url);
  assert.equal(address.origin, origin);
  assert.equal(init.method, "GET");
  assert.equal(init.cache, "no-store");
  requests.push(address.pathname);
  return reply(address);
};

const { outputFiles } = await build({
  stdin: {
    contents: [
      "export * from './src/utils/jointDetourCapCommand';",
      "export * from './src/utils/jointDetourCapPending';",
      "export { getAccountSession, initializeSessionStorage, setSession } from './src/api/client';",
      "export { AUTH_STORE, openTripDatabase } from './src/utils/tripPassStore';",
      "export { jointDetourPendingKey } from './src/utils/sessionRecord';",
    ].join("\n"),
    resolveDir: fileURLToPath(new URL("../", import.meta.url)),
    loader: "ts",
  },
  bundle: true, write: false, format: "esm", platform: "node",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: origin }) },
});
const bundle = "data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64");
const api = await import(bundle);
await api.setSession(token(7), "synthetic-refresh");
const owner = api.getAccountSession();
const driver = api.jointPendingOwner(owner, 42, "driver");
const passenger = api.jointPendingOwner(owner, 42, "passenger");
assert(driver && passenger);
const signal = new AbortController().signal;
const read = (command, current = true) => api.readJointDetourAction(42, owner, current, signal, command);
const future = () => new Date(Date.now() + 60_000).toISOString();
const confirmed_at = "2030-01-02T03:04:05Z";
const agreements = {
  pickup: { proposal_id: "pickup", proposal_version: 2, fallback: "Alpha", confirmed_at },
  dropoff: { proposal_id: "dropoff", proposal_version: 3, fallback: "Beta", confirmed_at },
};

await t.test("Кнопки зависят от роли, нового согласия и срока, ноль передаётся точно", () => {
  const available = { state: "available" };
  const offer = { ...receipt, expiresAt: 101, passenger_confirmed: false, may_decrease: true };
  const offered = { state: "offered", offer };
  const agreed = { state: "offered", offer: { ...offer, passenger_confirmed: true } };
  assert.deepEqual(api.jointDetourAction("passenger", scope, available, 100), quote);
  assert.equal(api.jointDetourAction("driver", scope, available, 100), undefined);
  assert.equal(api.jointDetourAction("driver", scope, { state: "waiting_passenger" }, 100), undefined);
  assert.equal(api.jointDetourAction("driver", scope, offered, 100), undefined);
  assert.deepEqual(api.jointDetourAction("passenger", scope, offered, 100), accept);
  assert.equal(api.jointDetourAction("passenger", scope, agreed, 100), undefined);
  assert.deepEqual(api.jointDetourAction("driver", scope, agreed, 100), confirm);
  assert.equal(api.jointDetourAction("driver", scope, agreed, 101), undefined);
});

await t.test("Результат текущей пары разрешает повтор только точного ещё доступного действия", () => {
  const offer = { ...receipt, expiresAt: 101, passenger_confirmed: true };
  const offered = { state: "offered", offer };
  assert.equal(api.jointDetourOutcome(confirm, scope, offered, 100), "repeat");
  assert.equal(api.jointDetourOutcome(confirm, scope, offered, 101), "closed");
  assert.equal(api.jointDetourOutcome(accept, scope, offered, 100), "saved");
  assert.equal(api.jointDetourOutcome(quote, scope, offered, 100), "saved");
  for (const different of [{ ...offer, maximum_rubles: 1 }, { ...offer, offer_id: "b".repeat(24) },
    { ...offer, passenger_confirmed: false }]) {
    assert.equal(api.jointDetourOutcome(confirm, scope, { state: "offered", offer: different }, 100), "closed");
  }
  assert.equal(api.jointDetourOutcome(confirm, { ...scope, dropoff_proposal_id: "new" }, offered, 100), "closed");
  assert.equal(api.jointDetourOutcome(confirm, scope, { state: "confirmed", receipt }, 100), "saved");
  const paused = { ...offered, offer: { ...offered.offer, branch_paused: true } };
  assert.equal(api.jointDetourAction("driver", scope, paused, 100), undefined);
  assert.equal(api.jointDetourOutcome(accept, scope, paused, 100), "saved");
  assert.equal(api.jointDetourOutcome(confirm, scope, paused, 100), "closed");
});

await t.test("После OFF сначала читается точная квитанция обеих ролей, без проекции суммы в текущую пару", async () => {
  requests.length = 0;
  reply = () => response(receipt);
  assert.deepEqual(await read(confirm, false), { outcome: "saved" });
  assert.deepEqual(await read(accept, false), { outcome: "saved" });
  assert.deepEqual(requests, [receiptPath, receiptPath]);
});

await t.test("Доля водителя приходит тем же GET, требует действующих соглашений и целых рублей", async () => {
  const fixed = { sides: ["pickup"], minimum_status: "met", split_available: true, share_rubles: 0, maximum_rubles: 45 };
  let contributions = [fixed, { ...fixed, sides: ["dropoff"], share_rubles: 45 }];
  reply = address => {
    assert.equal(address.pathname, basePath);
    return response({ agreements, joint_cap_enabled: false, contributions });
  };
  requests.length = 0;
  assert.deepEqual((await read()).shares, [{ kind: "pickup", rubles: 0 }, { kind: "dropoff", rubles: 45 }]);
  assert.deepEqual(requests, [basePath]);
  contributions = [{ ...fixed, sides: ["dropoff", "pickup"] }];
  assert.deepEqual((await read()).shares, [{ kind: "both", rubles: 0 }]);
  contributions = [];
  assert.deepEqual((await read()).shares, []);
  contributions = undefined;
  assert.equal((await read()).shares, undefined);
  contributions = { sides: ["pickup"], share_rubles: 0 };
  assert.equal((await read()).shares, undefined);

  for (const bad of [
    { minimum_status: "shortfall" }, { minimum_status: "unknown" }, { split_available: false }, { split_available: 1 },
    { share_rubles: undefined }, { share_rubles: -1 }, { share_rubles: 0.5 }, { share_rubles: "0" }, { share_rubles: 46 },
    { maximum_rubles: undefined }, { maximum_rubles: 2_147_483_648 }, { maximum_rubles: "45" },
    { sides: [] }, { sides: ["pickup", "pickup"] }, { sides: ["dropoff", "future"] }, { sides: "pickup" },
  ]) {
    contributions = [{ ...fixed, ...bad }];
    assert.deepEqual((await read()).shares, []);
  }
  contributions = [{ ...fixed, sides: ["pickup", "dropoff"] }, fixed];
  assert.deepEqual((await read()).shares, []);
  reply = () => response({ agreements: { dropoff: agreements.dropoff }, contributions: [fixed] });
  assert.deepEqual((await read()).shares, []);

  for (const invalid of [
    {}, { ...agreements.pickup, proposal_id: " " }, { ...agreements.pickup, proposal_id: "p".repeat(41) },
    { ...agreements.pickup, proposal_version: 0 }, { ...agreements.pickup, proposal_version: "2" },
    { ...agreements.pickup, proposal_version: 1.5 }, { ...agreements.pickup, proposal_version: 2_147_483_648 },
    { ...agreements.pickup, fallback: undefined }, { ...agreements.pickup, fallback: 123 },
    { ...agreements.pickup, confirmed_at: undefined }, { ...agreements.pickup, confirmed_at: " " },
  ]) {
    reply = () => response({ agreements: { pickup: invalid, dropoff: agreements.dropoff }, contributions: [
      fixed, { ...fixed, sides: ["pickup", "dropoff"] },
    ] });
    assert.deepEqual((await read()).shares, []);
  }
});

await t.test("Водитель узнаёт долю после пустого ответа, но выключение чтения прекращает опрос", async () => {
  const useJointView = await bundleComponent("src/utils/useJointDetourCap.ts", {
    exportName: "useJointDetourCap",
    real: ["/bookingDetour"],
    mocks: {
      "/client": `
        export const getAccountSession=()=>({});
        export const ApiError=globalThis.__shareApiError=class extends Error { constructor(status) { super(); this.status=status; } };
        export const apiCommand=()=>{throw new Error("unexpected request");};
      `,
      "/jointDetourCapCommand": "export const readJointDetourAction=()=>globalThis.__shareRead();",
      "/jointDetourCapPending": `
        export const jointPendingOwner=account=>account, jointPendingOwnerActive=()=>true;
        export const JOINT_DETOUR_REQUEST_MS=1000, readJointPending=async()=>undefined;
        export const claimJointPending=undefined, clearJointPending=undefined, releaseJointPending=undefined;
      `,
      "/useVisibleInterval": "export const useVisibleInterval=(_,task,enabled)=>{globalThis.__shareTick=enabled?task:null};",
    },
  });
  const share = { kind: "pickup", rubles: 17 };
  globalThis.__shareRead = async () => { throw new Error("offline"); };
  const previousWindow = globalThis.window;
  globalThis.window = { setTimeout, clearTimeout };
  const hook = mount(({ revision, checkFixedShares = true }) => useJointView(42, "driver", true, revision, checkFixedShares),
    { revision: "confirmed" });
  try {
    hook.render();
    assert.equal((await hook.settle()).view.failed, true);
    assert.equal(globalThis.__shareTick, null);
    globalThis.__shareRead = async () => ({ shares: [] });
    await hook.tree.refresh();
    assert.deepEqual((await hook.settle()).view.shares, []);

    globalThis.__shareRead = async () => ({ shares: [share] });
    globalThis.__shareTick();
    assert.deepEqual((await hook.settle()).view.shares, [share]);

    globalThis.__shareRead = async () => { throw new Error("offline"); };
    globalThis.__shareTick();
    const failed = (await hook.settle()).view;
    assert.equal(failed.failed, true);
    assert.deepEqual(failed.shares, []);

    globalThis.__shareRead = async () => ({});
    globalThis.__shareTick();
    assert.equal((await hook.settle()).view.shares, undefined);
    assert.equal(globalThis.__shareTick, null);

    globalThis.__shareRead = async () => ({ shares: [share] });
    await hook.tree.refresh();
    assert.deepEqual((await hook.settle()).view.shares, [share]);
    globalThis.__shareRead = async () => { throw new globalThis.__shareApiError(403); };
    globalThis.__shareTick();
    assert.equal((await hook.settle()).view.shares, undefined);
    assert.equal(globalThis.__shareTick, null);

    globalThis.__shareRead = async () => ({ shares: [share] });
    await hook.tree.refresh();
    assert.deepEqual((await hook.settle()).view.shares, [share]);
    hook.props = { revision: "onboard", checkFixedShares: false };
    assert.equal(hook.render().view, undefined);
    await hook.settle();
    assert.equal(globalThis.__shareTick, null);
  } finally {
    hook.unmount();
    delete globalThis.__shareApiError;
    delete globalThis.__shareRead;
    delete globalThis.__shareTick;
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

await t.test("Обрыв до записи даёт ручной повтор только после чтения точной действующей оферты", async () => {
  requests.length = 0;
  reply = address => {
    if (address.pathname === receiptPath) return notFound();
    if (address.pathname === basePath) return response({ agreements, joint_cap_enabled: true });
    assert.equal(address.pathname, basePath + "/joint-cap");
    return response({ state: "offered", offer: { ...receipt, expires_at: future(), passenger_confirmed: true } });
  };
  assert.equal((await read(confirm)).outcome, "repeat");
  assert.deepEqual(requests, [receiptPath, basePath, basePath + "/joint-cap"]);

  requests.length = 0;
  reply = address => address.pathname === receiptPath ? notFound() : response({}, 503);
  await assert.rejects(read(confirm), error => error?.status === 503);
  assert.deepEqual(requests, [receiptPath, basePath]);
});

await t.test("Старая точная квитанция, появившаяся при смене условий, перекрывает отсутствие текущей пары", async () => {
  requests.length = 0;
  let reads = 0;
  reply = address => {
    if (address.pathname === receiptPath) return ++reads === 1 ? notFound() : response(receipt);
    assert.equal(address.pathname, basePath);
    return response({ agreements, joint_cap_enabled: false });
  };
  assert.deepEqual(await read(confirm), { outcome: "saved" });
  assert.deepEqual(requests, [receiptPath, basePath, receiptPath]);
});

await t.test("Две вкладки не занимают один POST, ручной повтор наследует точный сохранённый запрос", async () => {
  const claims = await Promise.all([api.claimJointPending(driver, confirm), api.claimJointPending(driver, confirm)]);
  const first = claims.find(Boolean);
  assert.equal(claims.filter(Boolean).length, 1);
  assert.deepEqual(first.command, confirm);
  assert.equal(await api.claimJointPending(driver, confirm, first), undefined);
  assert.equal(await api.readJointPending(passenger), undefined);
  await api.releaseJointPending(driver, first);
  const second = await api.claimJointPending(driver, { ...confirm, receipt: { ...receipt, maximum_rubles: 999 } }, first);
  assert.notEqual(second.attemptId, first.attemptId);
  assert.equal(second.createdAt, first.createdAt);
  assert.deepEqual(second.command, confirm);
  await api.clearJointPending(driver, first);
  assert.deepEqual(await api.readJointPending(driver), second);
  await api.clearJointPending(driver, second);
  assert.equal(await api.readJointPending(driver), undefined);
});

await t.test("После переоткрытия команда сохраняется максимум сутки с первой отправки", async () => {
  const first = await api.claimJointPending(driver, confirm);
  const reopened = await import(bundle + "#reopened");
  await reopened.initializeSessionStorage();
  const reopenedOwner = reopened.jointPendingOwner(reopened.getAccountSession(), 42, "driver");
  assert.deepEqual(await reopened.readJointPending(reopenedOwner), first);
  const realNow = Date.now;
  try {
    Date.now = () => first.createdAt + 86_400_000;
    assert.equal(await reopened.readJointPending(reopenedOwner), undefined);
  } finally {
    Date.now = realNow;
  }
  assert.equal(await api.readJointPending(driver), undefined);
});

await t.test("Выход удаляет запись даже для закрытого экрана, устаревшая вкладка не восстанавливает её", async () => {
  await api.claimJointPending(driver, confirm);
  await api.claimJointPending(passenger, accept);
  const tab = await import(bundle + "#bystander");
  await tab.initializeSessionStorage();
  const staleOwner = tab.jointPendingOwner(tab.getAccountSession(), 42, "driver");
  await api.setSession(null);
  assert.equal(tab.jointPendingOwnerActive(staleOwner), true);
  await assert.rejects(tab.readJointPending(staleOwner), /session changed/);
  await assert.rejects(tab.claimJointPending(staleOwner, confirm), /session changed/);
  const db = await api.openTripDatabase();
  try {
    const stored = await new Promise((resolve, reject) => {
      const tx = db.transaction(api.AUTH_STORE, "readonly");
      const read = tx.objectStore(api.AUTH_STORE).get(api.jointDetourPendingKey(owner.generation));
      read.onsuccess = () => resolve(read.result);
      read.onerror = () => reject(read.error);
    });
    assert.equal(stored, undefined);
  } finally {
    db.close();
  }
});

const Card = await bundleComponent("src/components/JointDetourCapActions.tsx", {
  exportName: "JointDetourCapActions",
  real: ["/dict", "/useDetourCapExpired", "/FixedDetourShares"],
  mocks: {
    "/lang": `export const useLang=()=>({appText:(ru,ba)=>globalThis.__jointCard.lang==="ba"?ba:ru});`,
    "/format": `export const rideshareFareLabel=amount=>amount+" ₽";`,
    "/jointDetourCapCommand": `export const jointDetourAction=(...args)=>globalThis.__jointCard.action(...args);
      export const sameJointScope=(...args)=>globalThis.__jointCard.sameScope(...args);`,
    "/useJointDetourCap": `export const useJointDetourCap=()=>globalThis.__jointCard;`,
  },
});
globalThis.__jointCard = {
  action: api.jointDetourAction, sameScope: api.sameJointScope, refresh() {}, send() {}, busy: false,
};
const cardProps = { bookingId: 42, role: "driver", canCheckCurrent: true, revision: "current-booking" };

await t.test("Зафиксированная доля видна водителю отдельно от согласия и без новой кнопки", () => {
  for (const [lang, label] of [["ru", "Доля заезда · Обе точки"], ["ba", "Өҫтәмә инеү өлөшө · Ике урын"]]) {
    const shareView = { shares: [{ kind: "both", rubles: 55 }] };
    Object.assign(globalThis.__jointCard, { lang, view: shareView });
    const card = mount(Card, { ...cardProps, showFixedShares: true });
    const tree = card.render();
    const lines = all(tree).find(node => node.type?.name === "FixedDetourShares");
    assert.equal(lines.type(lines.props).map(text).join(), label + " · 55 ₽");
    assert.equal(all(tree).filter(node => node.type === "button").length, 0);
    card.props = { ...cardProps, showFixedShares: false };
    assert.equal(card.render(), null);
    card.props = { ...cardProps, showFixedShares: true };
    globalThis.__jointCard.view = { ...shareView, failed: true };
    assert(!all(card.render()).some(node => node.type?.name === "FixedDetourShares"));
    card.unmount();
  }
});

await t.test("Первая ошибка проверки видна на двух языках, после успешного OFF карточка скрыта", () => {
  for (const lang of ["ru", "ba"]) {
    Object.assign(globalThis.__jointCard, { lang, view: { failed: true } });
    const card = mount(Card, cardProps);
    const tree = card.render();
    assert.equal(text(all(tree).find(node => node.props?.role === "alert")), lang === "ba"
      ? "Өҫтәмә инеү суммаһын тикшереп булманы" : "Не получилось проверить сумму заезда");
    assert(button(tree, lang === "ba" ? "Тағы бер тикшерергә" : "Проверить ещё раз"));
    globalThis.__jointCard.view = {};
    assert.equal(card.render(), null);
    card.unmount();
  }
});

await t.test("Старая пара и квитанция после OFF не показывают чужой текущей паре сумму или запись", () => {
  globalThis.__jointCard.view = { snapshot: { scope, state: { state: "confirmed", receipt } } };
  const card = mount(Card, { ...cardProps, expectedScope: { ...scope, dropoff_proposal_version: 4 } });
  assert.equal(card.render(), null);
  card.props = { ...cardProps, expectedScope: null, canCheckCurrent: false };
  globalThis.__jointCard.view = { saved: true };
  const tree = card.render();
  assert(text(tree).includes("Өҫтәмә инеү килешелде"));
  assert(!text(tree).includes("₽"));
  assert.equal(all(tree).filter(node => node.type === "button").length, 1);
  card.unmount();
});

await t.test("Водитель видит максимум и кнопку только после согласия пассажира", () => {
  const offer = { ...receipt, expiresAt: Date.now() + 60_000, passenger_confirmed: false };
  const card = mount(Card, cardProps);
  globalThis.__jointCard.view = { snapshot: { scope, state: { state: "offered", offer } } };
  assert(text(card.render()).includes("Юлсының ризалығын көтәбеҙ"));
  assert(!text(card.tree).includes("₽"));
  assert(!button(card.tree, "Өҫтәмә инеүҙе раҫлау"));
  globalThis.__jointCard.view = { snapshot: { scope, state: { state: "offered", offer: { ...offer, passenger_confirmed: true } } } };
  assert(text(card.render()).includes("0 ₽"));
  assert(button(card.tree, "Өҫтәмә инеүҙе раҫлау"));
  card.unmount();
});

await t.test("Условие снижения видно в живой общей оферте обеим ролям на русском и башкирском", () => {
  for (const role of ["passenger", "driver"]) {
    for (const lang of ["ru", "ba"]) {
      const copy = lang === "ba"
        ? "Өҫтәмә инеү сығымдарын бүлешеп булһа, сумма кәмеүе мөмкин."
        : "Сумма может уменьшиться, если расходы на заезд получится разделить.";
      const offer = { ...receipt, maximum_rubles: 154, expiresAt: Date.now() + 60_000,
        passenger_confirmed: role === "driver", may_decrease: true };
      const show = (value, extra = {}) => {
        globalThis.__jointCard.view = { snapshot: { scope, state: { state: "offered", offer: value } }, ...extra };
      };
      globalThis.__jointCard.lang = lang;
      show(offer);
      const card = mount(Card, { ...cardProps, role });
      const visible = text(card.render());
      assert(visible.includes("154 ₽"));
      assert(visible.includes(copy));
      for (const hidden of [
        { ...offer, expiresAt: 0 },
        { ...offer, maximum_rubles: 0 },
        { ...offer, may_decrease: undefined },
        { ...offer, may_decrease: "true" },
      ]) {
        show(hidden);
        assert(!text(card.render()).includes(copy), JSON.stringify(hidden));
      }
      show(offer, { failed: true });
      assert(!text(card.render()).includes(copy));
      show(offer);
      card.props = { ...cardProps, role, canCheckCurrent: false };
      assert(!text(card.render()).includes(copy));
      card.props = { ...cardProps, role };
      globalThis.__jointCard.view = { snapshot: { scope, state: { state: "confirmed", receipt: offer } } };
      assert(!text(card.render()).includes(copy));
      card.unmount();
    }
  }
});

t.done();
