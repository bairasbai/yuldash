import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { all as zoneNodes, bundleComponent, button as zoneButton, langMock, mount, text as zoneText } from "./shallow-harness.mjs";

const fixture = () => globalThis.taxiAdmissionFixture;
const fixtureSource = "const f = () => globalThis.taxiAdmissionFixture;";
const react = fixtureSource + [
  "export const useLayoutEffect = (...args) => useEffect(...args);",
  "export const useId = () => 'fixture-id';",
  "const same = (a, b) => a?.length === b?.length && a?.every((item, i) => Object.is(item, b[i]));",
  "export const useState = initial => {",
  "  const f = globalThis.taxiAdmissionFixture, i = f.cursor++;",
  "  if (!(i in f.slots)) f.slots[i] = typeof initial === 'function' ? initial() : initial;",
  "  return [f.slots[i], value => {",
  "    const next = typeof value === 'function' ? value(f.slots[i]) : value;",
  "    if (!Object.is(next, f.slots[i])) { f.slots[i] = next; f.dirty = true; }",
  "  }];",
  "};",
  "export const useRef = initial => {const f = globalThis.taxiAdmissionFixture; return f.slots[f.cursor++] ??= {current: initial};};",
  "export const useCallback = (fn, deps) => {",
  "  const f = globalThis.taxiAdmissionFixture, i = f.cursor++, old = f.slots[i];",
  "  if (!old || !same(old.deps, deps)) f.slots[i] = {fn, deps};",
  "  return f.slots[i].fn;",
  "};",
  "export const useEffect = (fn, deps) => {",
  "  const f = globalThis.taxiAdmissionFixture, i = f.cursor++, old = f.slots[i];",
  "  if (!old || !same(old.deps, deps)) f.effects.push(() => {old?.cleanup?.(); f.slots[i] = {deps, cleanup: fn()};});",
  "};",
].join("\n");

const delegates = {
  "../api/instant": [
    "fetchTaxiApplication", "fetchTaxiAvailability", "applyTaxi", "updateTaxiDocuments",
    "fetchTaxiDriverAssignment", "fetchInstantOrder", "fetchDriverOffer", "fetchWorkday", "acceptOrder",
    "fetchPretrip", "fetchWorkZone", "fetchDemand",
  ],
  "../api/driver": ["fetchDriverStatus", "setDriverOnline", "uploadDoc", "setDriverProfile", "submitDriverVerify"],
};

async function loadScreen(relative) {
  const entry = fileURLToPath(new URL("../src/" + relative, import.meta.url));
  const source = await readFile(entry, "utf8");
  const stubs = Object.fromEntries(
    [...source.matchAll(/import\s+([\s\S]*?)\s+from\s+"([^"]+)";/g)].map(([, clause, path]) => {
      const names = (clause.match(/\{([\s\S]*?)\}/)?.[1] ?? "").split(",")
        .map(name => name.trim()).filter(name => name && !name.startsWith("type "));
      const exports = names.filter(name => !delegates[path]?.includes(name))
        .map(name => "export function " + name + "() {return null;}");
      return [path, ["export default function Stub() {return null;}", ...exports].join("\n")];
    }),
  );
  delete stubs["../utils/taxiAdmission"];
  delete stubs["../utils/driverActiveOrder"];
  const runtime = {
    ...stubs,
    react,
    "react/jsx-runtime": "export const Fragment='fragment'; export const jsx=(type, props)=>({type,props}); export const jsxs=jsx;",
    "react-router-dom": fixtureSource + "export const useNavigate = () => path => f().navigation.push(path);",
    "../auth/AuthProvider": fixtureSource + "export const useAuth = () => ({user: {id: f().userId}});",
    "../i18n/lang": fixtureSource + "export const useLang = () => ({lang: f().language, appText: (ru, ba) => f().language === 'ru' ? ru : ba});",
    "../api/client": fixtureSource +
      "export const getSessionGeneration = () => f().generation;" +
      "export const getAccountSession = () => ({generation: f().generation, userId: f().userId});" +
      "export class ApiError extends Error {constructor(status,message){super(message);this.status=status;}}" +
      "globalThis.taxiAdmissionApiError = ApiError;",
  };
  for (const [path, names] of Object.entries(delegates)) {
    runtime[path] = fixtureSource + (stubs[path] ?? "") + "\n" + names
      .map(name => "export const " + name + " = (...args) => f()." + name + "(...args);").join("\n");
  }
  const result = await build({
    entryPoints: [entry], bundle: true, write: false, platform: "node", format: "esm", jsx: "automatic",
    plugins: [{
      name: "taxi-admission-fixture",
      setup(builder) {
        builder.onResolve({ filter: /.*/ }, args => Object.hasOwn(runtime, args.path)
          ? { path: args.path, namespace: "fixture" } : undefined);
        builder.onLoad({ filter: /.*/, namespace: "fixture" }, args => ({
          contents: runtime[args.path], loader: "js",
        }));
      },
    }],
  });
  return import("data:text/javascript;base64," + Buffer.from(result.outputFiles[0].text).toString("base64"));
}

const { default: TaxiOnboarding } = await loadScreen("screens/TaxiOnboardingScreen.tsx");
const { default: TaxiDrive } = await loadScreen("screens/InstantDriverTripScreen.tsx");
const DriverApiError = globalThis.taxiAdmissionApiError;
const { default: VerifyDriver } = await loadScreen("screens/VerifyDriverScreen.tsx");
const { useTaxiDocumentsMutation } = await loadScreen("components/TaxiPolicyPhoto.tsx");
const application = {
  id: 31, status: "rejected", inn: "1234567890", permit_number: "123", birth_date: "1980-01-01",
  license_since_year: 2001, license_since_date: "2001-01-01", permit_photo_url: "/permit",
  osago_url: "/old-policy", selfie_url: "/selfie", created_at: "2026-11-01T08:00:00",
  reviewed_at: "2026-11-02T08:00:00", osago_until: "2027-01-01", permit_until: "2027-01-01",
  inspection_until: "2027-01-01", osgop_until: "2026-01-01", osago_photo_required: false,
  docs_expired: false,
};
const driver = {
  online: false, verified: false, docs_status: "none", car_make: "Lada", car_model: "Vesta",
  car_plate: "А123АА", car_color: "белый", seats: 4, license_url: "/license", car_photo_url: "",
};
const kids = node => [node?.props?.children].flat(Infinity);
const find = (node, predicate) => node && typeof node === "object"
  ? predicate(node) ? node : kids(node).map(child => find(child, predicate)).find(Boolean)
  : undefined;
const text = node => typeof node === "string" ? node : kids(node).filter(child => child != null).map(text).join(" ");
const button = label => find(fixture().tree, node => node.type === "button" && text(node).trim().includes(label));
const component = name => find(fixture().tree, node => node.type?.name === name);

async function settle(Screen) {
  const f = fixture();
  for (let i = 0; i < 40; i++) {
    if (f.dirty) {
      f.cursor = 0;
      f.effects = [];
      f.dirty = false;
      f.tree = Screen();
      for (const effect of f.effects) effect();
    }
    await Promise.resolve();
  }
  assert.equal(f.dirty, false, "screen settles after mocked I/O");
}

let total = 0;
let failed = 0;
async function check(name, test) {
  total++;
  const f = globalThis.taxiAdmissionFixture = {
    slots: [], dirty: true, language: "ru", generation: "original", userId: 5, navigation: [],
    fetchTaxiApplication: async () => ({ ...application }),
    fetchTaxiAvailability: async () => ({ enabled: false, reason: "city_off" }),
    fetchDriverStatus: async () => ({ ...driver }),
    fetchTaxiDriverAssignment: async () => null,
    fetchPretrip: async () => null, fetchWorkday: async () => null, fetchWorkZone: async () => null,
    fetchDriverOffer: async () => ({ offer: null, blocked: "not_approved" }),
    fetchDemand: async () => ({ zones: [] }),
    uploadDoc: async () => ({ url: "/new-photo" }),
  };
  globalThis.window = { setInterval: () => 1, clearInterval: () => {} };
  globalThis.localStorage = { getItem: () => null, removeItem: () => {} };
  try {
    await test(f);
    console.log("PASS " + name);
  } catch (error) {
    failed++;
    console.error("FAIL " + name + "\n" + error.stack);
  }
}

await check("своя отклонённая заявка открывается без координат, ОСГОП можно исправить и подать снова", async f => {
  let availabilityCalls = 0;
  f.fetchTaxiAvailability = async () => { availabilityCalls++; return { enabled: false, reason: "city_off" }; };
  await settle(TaxiOnboarding);
  assert.equal(availabilityCalls, 0);
  button("Подать снова").props.onClick();
  await settle(TaxiOnboarding);
  const osgop = find(f.tree, node => node.type === "input" && node.props.value === application.osgop_until);
  osgop.props.onChange({ target: { value: "2027-06-01" } });
  await settle(TaxiOnboarding);
  let sent;
  f.applyTaxi = async (body, generation) => {
    sent = { body, generation };
    return { ...application, ...body, status: "pending", created_at: "2026-12-16T19:00:00" };
  };
  await button("Отправить заявку").props.onClick();
  await settle(TaxiOnboarding);
  assert.equal(sent.generation, "original");
  assert.equal(sent.body.osgop_until, "2027-06-01");
  assert.equal(sent.body.osago_url, "/old-policy");
  assert.equal(sent.body.car_color, undefined);
  assert.match(text(f.tree), /Заявка на проверке/);
});

await check("продление в отклонённой заявке требует нового фото ОСАГО", async f => {
  f.fetchTaxiApplication = async () => ({ ...application, osago_until: "2026-11-01" });
  await settle(TaxiOnboarding);
  button("Подать снова").props.onClick();
  await settle(TaxiOnboarding);
  const date = find(f.tree, node => node.type === "input" && node.props.value === "2026-11-01");
  date.props.onChange({ target: { value: "2028-01-01" } });
  await settle(TaxiOnboarding);
  assert.equal(button("Отправить заявку").props.disabled, true);
  const photo = find(f.tree, node => node.type?.name === "DocSlot" && node.props.title === "Полис ОСАГО");
  photo.props.onPick({});
  await settle(TaxiOnboarding);
  assert.equal(button("Отправить заявку").props.disabled, false);
});

await check("отозванный допуск не скрывает назначенный сервером заказ", async f => {
  f.fetchTaxiDriverAssignment = async () => 91;
  f.fetchInstantOrder = async () => ({ id: 91, role: "driver", driver_id: 5, status: "onboard" });
  await settle(TaxiDrive);
  assert.equal(component("DriverTrip").props.order.id, 91);
});

await check("чужая роль не открывает поездку и не разрешает новые заказы", async f => {
  f.fetchTaxiDriverAssignment = async () => 91;
  f.fetchInstantOrder = async () => ({ id: 91, role: "passenger", driver_id: 5, status: "onboard" });
  await settle(TaxiDrive);
  assert.ok(!component("DriverTrip"));
  assert.ok(!component("DriverWaiting"));
  assert.match(text(f.tree), /Повторить/);
});

await check("отозванный допуск оставляет уход с линии, ошибка видна", async f => {
  f.fetchDriverStatus = async () => ({ ...driver, online: true });
  const calls = [];
  f.setDriverOnline = async online => { calls.push(online); throw new Error("disconnected"); };
  await settle(TaxiDrive);
  component("DriverWaiting").props.onGoOffline();
  await settle(TaxiDrive);
  assert.deepEqual(calls, [false]);
  assert.match(component("DriverWaiting").props.lineError, /Не удалось/);
});

await check("документы с истёкшим сроком блокируют вход, фото в льготный срок само по себе не блокирует", async f => {
  f.fetchDriverStatus = async () => ({ ...driver, verified: true, docs_status: "verified" });
  f.fetchTaxiApplication = async () => ({ ...application, status: "approved", docs_expired: true, osago_photo_required: true });
  await settle(TaxiDrive);
  assert.equal(component("SettingSwitchRow").props.disabled, true);
  assert.ok(button("Обновить документы"));
  f.slots = [];
  f.dirty = true;
  f.fetchTaxiApplication = async () => ({ ...application, status: "approved", osago_photo_required: true });
  await settle(TaxiDrive);
  assert.equal(component("SettingSwitchRow").props.disabled, false);
});

function prepareOffers(f) {
  let poll;
  window.setInterval = (fn, ms) => { if (ms === 3000) poll = fn; return 1; };
  f.fetchDriverStatus = async () => ({ ...driver, online: true, verified: true, docs_status: "verified" });
  f.fetchTaxiApplication = async () => ({ ...application, status: "approved" });
  return () => poll();
}

for (const [id, status] of [[92, 403], [92, 409], [91, 410], [92, 503]]) {
  await check(`поздний ${status} не закрывает следующее предложение ${id} и не оставляет текст ошибки`, async f => {
    const poll = prepareOffers(f);
    let offer = { id: 91, offer_expires_at: "2031-01-01T00:00:10Z" };
    f.fetchDriverOffer = async () => ({ offer });
    let rejectFirst;
    f.acceptOrder = () => new Promise((_, reject) => { rejectFirst = reject; });
    await settle(TaxiDrive);
    const first = component("OfferOverlay").props.onAccept();
    let releasePoll;
    const fetchOffer = f.fetchDriverOffer;
    f.fetchDriverOffer = () => new Promise(resolve => { releasePoll = resolve; });
    poll();
    f.fetchDriverOffer = fetchOffer;
    const old = offer;
    offer = { id, offer_expires_at: "2031-01-01T00:01:10Z" };
    poll();
    await settle(TaxiDrive);
    assert.equal(component("OfferOverlay").props.order, offer);
    releasePoll({ offer: old });
    await settle(TaxiDrive);
    assert.equal(component("OfferOverlay").props.order, offer);
    rejectFirst(new DriverApiError(status, "Отказ по старому предложению"));
    await first;
    await settle(TaxiDrive);
    const next = component("OfferOverlay")?.props;
    assert.equal(next?.order, offer);
    assert.equal(next.note, "");
    assert.equal(next.accepting, false);
    f.acceptOrder = async accepted => {
      assert.equal(accepted, id);
      throw new DriverApiError(status === 403 ? 403 : 409, status === 403 ? "Ты не на линии" : "Изменились условия");
    };
    f.fetchDriverOffer = () => new Promise(resolve => { releasePoll = resolve; });
    poll();
    assert.equal(await next.onAccept(), "closed");
    releasePoll({ offer });
    await settle(TaxiDrive);
    assert.equal(component("OfferOverlay"), undefined);
    assert.equal(component("DriverWaiting").props.acceptNote, status === 403 ? "Ты не на линии" : "Изменились условия");
  });
}

await check("согласие с новой ценой оставляет отказ и требует повторного нажатия водителя", async f => {
  const poll = prepareOffers(f);
  const offer = { id: 91, offer_expires_at: "2031-01-01T00:00:10Z" };
  f.fetchDriverOffer = async () => ({ offer });
  let calls = 0;
  f.acceptOrder = async () => {
    calls++;
    throw Object.assign(new DriverApiError(409, "Цена"), { code: "price_consent_required" });
  };
  await settle(TaxiDrive);
  assert.equal(await component("OfferOverlay").props.onAccept(), "retry");
  await settle(TaxiDrive);
  const pending = component("OfferOverlay").props;
  assert.equal(pending.order.price_consent_waiting, true);
  assert.equal(typeof pending.onSkip, "function");
  await pending.onAccept();
  poll();
  await settle(TaxiDrive);
  assert.equal(calls, 1);
  await component("OfferOverlay").props.onAccept();
  assert.equal(calls, 2);
});

await check("пустой опрос до ответа не скрывает причину отказа текущего заказа", async f => {
  const poll = prepareOffers(f);
  f.fetchDriverOffer = async () => ({ offer: { id: 91, offer_expires_at: "2031-01-01T00:00:10Z" } });
  let reject;
  f.acceptOrder = () => new Promise((_, fail) => { reject = fail; });
  await settle(TaxiDrive);
  const response = component("OfferOverlay").props.onAccept();
  f.fetchDriverOffer = async () => ({ offer: null });
  poll();
  await settle(TaxiDrive);
  reject(new DriverApiError(409, "Изменились условия"));
  await response;
  await settle(TaxiDrive);
  assert.equal(component("DriverWaiting").props.acceptNote, "Изменились условия");
});

await check("подтверждённый сервером заказ важнее новой карточки, ошибка связи разрешает повтор", async f => {
  const poll = prepareOffers(f);
  let offer = { id: 91, offer_expires_at: "2031-01-01T00:00:10Z" };
  f.fetchDriverOffer = async () => ({ offer: { ...offer } });
  f.acceptOrder = async () => { throw new DriverApiError(503, "Ошибка связи"); };
  await settle(TaxiDrive);
  assert.equal(await component("OfferOverlay").props.onAccept(), "retry");
  poll();
  await settle(TaxiDrive);
  assert.match(component("OfferOverlay").props.note, /Проверь связь/);
  let accept;
  f.acceptOrder = () => new Promise(resolve => { accept = resolve; });
  localStorage.setItem = () => {};
  const response = component("OfferOverlay").props.onAccept();
  offer = { ...offer, id: 92 };
  poll();
  await settle(TaxiDrive);
  assert.equal(component("OfferOverlay").props.order.id, 92);
  accept({ id: 91, driver_id: 5, status: "accepted" });
  assert.equal(await response, "accepted");
  await settle(TaxiDrive);
  assert.equal(component("DriverTrip").props.order.id, 91);
  assert.equal(component("OfferOverlay"), undefined);
});

await check("потеря ответа после сохранения фото сверяется с заявкой без повторной загрузки", async f => {
  const order = [];
  f.uploadDoc = async () => { order.push("upload"); return { url: "/new-policy" }; };
  f.updateTaxiDocuments = async () => { order.push("save"); throw new Error("response lost"); };
  f.fetchTaxiApplication = async () => { order.push("read"); return { ...application, osago_url: "/new-policy" }; };
  const Screen = () => useTaxiDocumentsMutation(() => {});
  await settle(Screen);
  const result = await f.tree(31, {}, {});
  assert.deepEqual(order, ["upload", "save", "read"]);
  assert.equal(result.osago_url, "/new-policy");
});

await check("после восстановления связи фото сверяется без второй загрузки или записи", async f => {
  const calls = [];
  f.uploadDoc = async () => { calls.push("upload"); return { url: "/new-policy" }; };
  f.updateTaxiDocuments = async () => { calls.push("save"); throw new Error("response lost"); };
  f.fetchTaxiApplication = async () => { calls.push("read"); throw new Error("offline"); };
  const Screen = () => useTaxiDocumentsMutation(() => {});
  await settle(Screen);
  const file = {};
  await assert.rejects(f.tree(31, {}, file), /response lost/);
  f.fetchTaxiApplication = async () => {
    calls.push("read");
    return { ...application, osago_url: "/new-policy" };
  };
  assert.equal((await f.tree(31, {}, file)).osago_url, "/new-policy");
  assert.deepEqual(calls, ["upload", "save", "read", "read"]);
});

for (const status of [403, 404, 409]) {
  await check("после отказа " + status + " водитель может выбрать другое фото", async f => {
    let uploads = 0;
    const writes = [];
    f.uploadDoc = async () => ({ url: "/photo-" + ++uploads });
    f.updateTaxiDocuments = async body => {
      writes.push(body.osago_url);
      if (writes.length === 1) throw new globalThis.taxiAdmissionApiError(status, "Отказ");
      return { ...application, osago_url: body.osago_url };
    };
    f.fetchTaxiApplication = async () => ({ ...application, osago_photo_required: true });
    const Screen = () => useTaxiDocumentsMutation(() => {});
    await settle(Screen);
    const chosenFile = {};
    await assert.rejects(f.tree(31, {}, chosenFile), error => error.status === status);
    assert.equal((await f.tree(31, {}, chosenFile)).osago_url, "/photo-2");
    assert.deepEqual(writes, ["/photo-1", "/photo-2"]);
  });
}

await check("чужое параллельное обновление не подтверждает сохранение выбранного фото", async f => {
  let writes = 0;
  f.uploadDoc = async () => ({ url: "/attempted-photo" });
  f.updateTaxiDocuments = async () => { writes++; throw new Error("response lost"); };
  f.fetchTaxiApplication = async () => { throw new Error("offline"); };
  const Screen = () => useTaxiDocumentsMutation(() => {});
  const original = {};
  await settle(Screen);
  await assert.rejects(f.tree(31, {}, original), /response lost/);
  f.fetchTaxiApplication = async () => ({ ...application, osago_url: "/other-photo" });
  await assert.rejects(f.tree(31, {}, original), error => error.status === 409);
  assert.equal(writes, 1);
});

await check("смена сессии при загрузке фото не запускает сохранение под другой учёткой", async f => {
  let writes = 0;
  f.uploadDoc = async () => { f.generation = "new"; return { url: "/new-policy" }; };
  f.updateTaxiDocuments = async () => { writes++; };
  const Screen = () => useTaxiDocumentsMutation(() => {});
  await settle(Screen);
  assert.equal(await f.tree(31, {}, {}), null);
  assert.equal(writes, 0);
});

await check("старый вердикт без бейджа требует новое фото машины, подписи доступны по-башкирски", async f => {
  f.language = "ba";
  f.fetchDriverStatus = async () => ({ ...driver, docs_status: "verified" });
  await settle(VerifyDriver);
  assert.doesNotMatch(text(f.tree), /Һин тикшерелгән йөрөтөүсе/);
  assert.match(text(f.tree), /машинаның яңы фотоһын/);
  const photo = find(f.tree, node => node.type?.name === "PhotoSlot" && node.props.url === "");
  photo.props.onPick({});
  await settle(VerifyDriver);
  const submit = find(f.tree, node => node.type === "button" && typeof node.props.disabled === "boolean");
  assert.equal(submit.props.disabled, false);
});

const zoneDraft = {
  work_zone: "district", work_city: null, work_district: "", work_intercity: false, work_regions: false,
};
const zoneFixture = globalThis.__neonZoneFixture = {};
const zoneCandidate = (district) => ({ district, region: "QA", count: 1 });

for (const language of ["ru", "ba"]) {
  const Card = await bundleComponent("src/components/WorkZoneCard.tsx", {
    mocks: {
      "/i18n/lang": langMock(language),
      "/api/client": 'export class ApiError extends Error { constructor(status) { super("fixture response");this.status=status; } }',
      "/api/instant": `import { ApiError } from '../api/client';
        export async function fetchWorkZone(signal) {
          const f = globalThis.__neonZoneFixture;
          f.loads++;
          const zone = await f.read(signal);
          if (typeof zone === "number") throw new ApiError(zone);
          return zone;
        }
        export function saveWorkZone(body) { return globalThis.__neonZoneFixture.save(body); }`,
      "/api/geo": 'export const fetchDistricts = (query, signal) => globalThis.__neonZoneFixture.search(query, signal);',
      "/analytics": 'export const track = () => { if (globalThis.__neonZoneFixture.analyticsUnavailable) throw new Error("fixture storage denied"); };',
    },
  });
  const head = language === "ru" ? "Где работаю" : "Ҡайҙа эшләйем";
  const retry = language === "ru" ? "Повторить" : "Ҡабатлау";
  const saveLabel = language === "ru" ? "Сохранить зону" : "Зонаны һаҡларға";
  const field = (view) => zoneNodes(view.tree).find((node) => node.type === "input" && node.props.autoComplete === "off");
  const setField = (view, value) => field(view).props.onChange({ target: { value } });

  await check(`${language}: work zone can retry a failed read`, async () => {
    Object.assign(zoneFixture, { loads: 0, read: async () => {
      if (zoneFixture.loads === 1) throw new TypeError("fixture offline");
      return zoneDraft;
    } });
    const view = mount(Card);
    try {
      await view.settle();
      assert.equal(zoneFixture.loads, 1);
      assert.ok(zoneNodes(view.tree).some((node) => node.props?.role === "alert" && zoneText(node)));
      zoneButton(view.tree, retry).props.onClick();
      await view.settle();
      assert.equal(zoneFixture.loads, 2);
      assert.ok(zoneButton(view.tree, head));
    } finally { view.unmount(); }
  });

  for (const status of [403, 404]) await check(`${language}: ${status} keeps the unavailable zone hidden`, async () => {
    Object.assign(zoneFixture, { loads: 0, read: async () => status });
    const view = mount(Card);
    try {
      await view.settle();
      assert.equal(zoneFixture.loads, 1);
      assert.equal(view.tree, null);
    } finally { view.unmount(); }
  });

  for (const outcome of ["rejected", "resolved"]) await check(`${language}: ${outcome} old district request cannot replace current hints`, async () => {
    let finishOld;
    let oldSignal;
    const old = new Promise((resolve, reject) => {
      finishOld = outcome === "rejected"
        ? () => reject(new DOMException("fixture aborted", "AbortError"))
        : () => resolve([zoneCandidate("QA old candidate")]);
    });
    Object.assign(zoneFixture, { loads: 0, read: async () => zoneDraft, search: (query, signal) => {
      if (query === "old") { oldSignal = signal; return old; }
      return Promise.resolve(query === "new" ? [zoneCandidate("QA candidate")] : []);
    } });
    const view = mount(Card);
    try {
      await view.settle();
      zoneButton(view.tree, head).props.onClick();
      await view.settle();
      setField(view, "old");
      await view.settle();
      setField(view, "new");
      await view.settle();
      assert.equal(oldSignal.aborted, true);
      assert.ok(zoneButton(view.tree, "QA candidate"));
      finishOld();
      await view.settle();
      assert.ok(zoneButton(view.tree, "QA candidate"));
      assert.equal(zoneButton(view.tree, "QA old candidate"), undefined);
    } finally { view.unmount(); }
  });

  for (const scenario of ["saved form adopts the returned zone", "failed save preserves draft", "analytics refusal cannot hide a saved zone"]) await check(language + ": " + scenario, async () => {
    const shouldFail = scenario === "failed save preserves draft";
    window.setTimeout = () => 1;
    const previous = { ...zoneDraft, work_zone: "city", work_city: "Уфа" };
    const savedZone = { ...previous, work_city: "г. Сибай" };
    const writes = [];
    let finishSave;
    const response = new Promise((resolve, reject) => {
      finishSave = shouldFail ? () => reject(new Error("fixture offline")) : () => resolve(savedZone);
    });
    Object.assign(zoneFixture, {
      analyticsUnavailable: scenario === "analytics refusal cannot hide a saved zone",
      loads: 0,
      read: async () => previous,
      search: async () => [],
      save(body) {
        writes.push(body);
        return response;
      },
    });
    const view = mount(Card);
    try {
      await view.settle();
      zoneButton(view.tree, head).props.onClick();
      await view.settle();
      setField(view, "  Сибай  ");
      await view.settle();
      const saving = zoneButton(view.tree, saveLabel).props.onClick();
      await view.settle();
      const editable = zoneNodes(view.tree).filter((node) =>
        node.type === "input" || (node.type === "button" && node.props.className !== "workzone__head"));
      const wasLocked = editable.every((node) => node.props.disabled);
      finishSave();
      await saving;
      await view.settle();
      assert.deepEqual(writes, [{ zone: "city", work_city: "Сибай", work_district: null, work_intercity: false, work_regions: false }]);
      if (!shouldFail) {
        assert.ok(zoneText(zoneButton(view.tree, head)).includes(savedZone.work_city));
        zoneButton(view.tree, head).props.onClick();
        await view.settle();
      }
      assert.equal(field(view).props.value, shouldFail ? "  Сибай  " : savedZone.work_city);
      assert.equal(field(view).props.disabled, false);
      assert.ok(wasLocked);
    } finally { view.unmount(); }
  });
}
delete globalThis.__neonZoneFixture;


for (const [language, label] of [["ru", "Завершена"], ["ba", "Тамамланды"]]) {
  const ArchiveRideRow = await bundleComponent("src/components/cabinetUi.tsx", {
    exportName: "ArchiveRideRow",
    real: ["/utils/format"],
    mocks: { "/i18n/lang": langMock(language) },
  });
  await check(language + ": archive shows zero and correctly formats a price in whole rubles", async () => {
    const view = mount(ArchiveRideRow, { from: "Уфа", to: "Сибай", when: "17 декабря", status: "done", price: 0 });
    const renderedPrice = () => zoneText(zoneNodes(view.tree).find(node => node.props?.className === "archive-row__price"));
    assert.match(zoneText(view.render()), new RegExp(label));
    assert.equal(renderedPrice(), "0 ₽");
    view.props.price = 1234;
    view.render();
    assert.equal(renderedPrice(), "1234 ₽");
    view.props.price = -1;
    view.render();
    assert.equal(renderedPrice(), "");
  });
}

console.log(String(total - failed) + "/" + String(total) + " checks passed");
process.exitCode = failed ? 1 : 0;
