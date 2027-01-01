import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { load } from "./fake-react.mjs";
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
    "fetchTaxiDriverAssignment", "fetchInstantOrder", "fetchDriverOffer", "fetchWorkday", "acceptOrder", "arrivedOrder", "onboardOrder",
    "declineOrder", "recordDeclineReason",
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
  delete stubs["../utils/privacy"];
  delete stubs["../utils/taxiRequest"];
  delete stubs["../utils/taxiArrival"];
  delete stubs["../utils/serverTime"];
  delete stubs["../utils/taxiPoints"];
  delete stubs["../components/TaxiBoardingDispute"];
  delete stubs["../components/TaxiEarlyExit"];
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
      "export const isAccountSession = owner => owner.generation === f().generation && owner.userId === f().userId;" +
      "export class ApiError extends Error {constructor(status,message){super(message);this.status=status;}}" +
      "globalThis.taxiAdmissionApiError = ApiError;",
  };
  for (const [path, names] of Object.entries(delegates)) {
    runtime[path] = fixtureSource + (stubs[path] ?? "") + "\n" + names
      .map(name => "export const " + name + " = (...args) => f()." + name + "(...args);").join("\n");
  }
  runtime["../api/instant"] += "\nexport function openBoardingDispute() { throw new Error('Unexpected boarding dispute'); }";
  runtime["../api/instant"] += "\nexport function changeTaxiEarlyExit() { throw new Error('Unexpected early exit'); }";
  runtime["../api/instant"] += "\nexport function isPassengerOrderSnapshot() { return false; }";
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
  const storage = f.storage = new Map();
  globalThis.localStorage = {
    getItem: key => storage.get(key) ?? null,
    removeItem: key => storage.delete(key),
    setItem: (key, value) => storage.set(key, value),
  };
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

function accepted(status, id = 91) {
  return { id, role: 'driver', driver_id: 5, status, from_text: 'Test A', to_text: 'Test B' };
}

await check('Lost accept response restores assigned driver trip without another POST', async f => {
  const offer = { id: 91, offer_expires_at: '2031-01-01T00:01:10Z' };
  let committed = false;
  let posts = 0;
  f.fetchDriverStatus = async () => ({ ...driver, online: true, verified: true, docs_status: 'verified' });
  f.fetchTaxiApplication = async () => ({ ...application, status: 'approved' });
  f.fetchDriverOffer = async () => ({ offer: committed ? null : offer });
  f.fetchTaxiDriverAssignment = async () => committed ? 91 : null;
  f.fetchInstantOrder = async id => accepted('accepted', id);
  f.acceptOrder = async () => {
    ++posts;
    committed = true;
    throw new DriverApiError(0, 'Lost response');
  };
  await settle(TaxiDrive);
  assert.equal(component('OfferOverlay').props.order.id, 91);
  await component('OfferOverlay').props.onAccept();
  await settle(TaxiDrive);
  assert.equal(posts, 1);
  assert.deepEqual(component('DriverTrip')?.props.order, accepted('accepted'));
});

await check('Old GET cannot roll back locally confirmed arrival', async f => {
  let activePoll;
  window.setInterval = (fn, ms) => { if (ms === 3000) activePoll = fn; return 1; };
  f.fetchTaxiDriverAssignment = async () => 91;
  f.fetchInstantOrder = async () => accepted('accepted');
  f.arrivedOrder = async () => accepted('arriving');
  await settle(TaxiDrive);
  assert.equal(component('DriverTrip').props.order.status, 'accepted');
  let release;
  f.fetchInstantOrder = () => new Promise(resolve => { release = resolve; });
  activePoll();
  await component('DriverTrip').props.onAdvance('arrived');
  await settle(TaxiDrive);
  assert.equal(component('DriverTrip').props.order.status, 'arriving');
  release(accepted('accepted'));
  await settle(TaxiDrive);
  assert.equal(component('DriverTrip').props.order.status, 'arriving');
});

for (const newerFails of [false, true]) {
  await check("Driver reads apply the newest successful snapshot, newer failure=" + newerFails, async f => {
    const poll = prepareOffers(f);
    f.fetchTaxiDriverAssignment = async () => 91;
    f.fetchInstantOrder = async () => accepted("accepted");
    await settle(TaxiDrive);
    let release;
    f.fetchInstantOrder = () => new Promise(resolve => { release = resolve; });
    poll();
    f.fetchInstantOrder = async () => {
      if (newerFails) throw Error("offline");
      return accepted("onboard");
    };
    component("DriverTrip").props.onRefresh();
    await settle(TaxiDrive);
    release(accepted("arriving"));
    await settle(TaxiDrive);
    assert.equal(component("DriverTrip").props.order.status, newerFails ? "arriving" : "onboard");
  });
}

for (const failure of ["offline", "empty", "wrong-role"]) {
  await check("Uncertain assignment survives lost offer and retries only reads: " + failure, async f => {
    const poll = prepareOffers(f);
    let posts = 0;
    let retry = false;
    f.fetchDriverOffer = async () => ({offer: posts ? null : {id:91, offer_expires_at:"2031-01-01T00:01:10Z"}});
    f.fetchTaxiDriverAssignment = async () => {
      if (!posts || (!retry && failure === "empty")) return null;
      if (!retry && failure === "offline") throw Error("offline");
      return 91;
    };
    f.fetchInstantOrder = async () => retry ? accepted("onboard") : {...accepted("accepted"), role:"passenger"};
    f.acceptOrder = async () => { posts++; throw new DriverApiError(0, "lost"); };
    await settle(TaxiDrive);
    const accept = component("OfferOverlay").props.onAccept;
    await accept();
    poll();
    await settle(TaxiDrive);
    assert.ok(!component("OfferOverlay") && !component("DriverTrip"));
    await accept();
    retry = true;
    button("Проверить").props.onClick();
    await settle(TaxiDrive);
    assert.deepEqual(component("DriverTrip")?.props.order, accepted("onboard"));
    assert.equal(posts, 1);
  });
}

for (const assigned of [91, 92]) {
  await check("Lost response checks the actual assignment after a new offer: " + assigned, async f => {
    const poll = prepareOffers(f);
    let id = 91;
    f.fetchDriverOffer = async () => ({offer:{id, offer_expires_at:"2031-01-01T00:00:10Z"}});
    const pending = Promise.withResolvers();
    f.acceptOrder = () => pending.promise;
    await settle(TaxiDrive);
    const result = component("OfferOverlay").props.onAccept();
    id = 92;
    poll();
    await settle(TaxiDrive);
    assert.equal(component("OfferOverlay").props.order.id, 92);
    f.fetchTaxiDriverAssignment = async () => assigned;
    f.fetchInstantOrder = async orderId => accepted("accepted", orderId);
    pending.reject(new DriverApiError(503, "offline"));
    await result;
    await settle(TaxiDrive);
    assert.deepEqual(component("DriverTrip").props.order, accepted("accepted", assigned));
  });
}

await check("Assignment from a previous session cannot open a trip", async f => {
  prepareOffers(f);
  f.fetchDriverOffer = async () => ({offer:{id:91, offer_expires_at:"2031-01-01T00:00:10Z"}});
  f.acceptOrder = async () => { throw Error("lost"); };
  await settle(TaxiDrive);
  const detail = Promise.withResolvers();
  f.fetchTaxiDriverAssignment = async () => 91;
  f.fetchInstantOrder = () => detail.promise;
  const result = component("OfferOverlay").props.onAccept();
  await settle(TaxiDrive);
  f.generation = "another";
  detail.resolve(accepted("accepted"));
  await result;
  await settle(TaxiDrive);
  assert.ok(!component("DriverTrip"));
});

await check("Empty assignment and an open offer stay uncertain until a definite release", async f => {
  prepareOffers(f);
  const offer = {id:91, status:"offered", role:"driver", offer_expires_at:"2031-01-01T00:00:10Z"};
  let posts = 0;
  f.fetchDriverOffer = async () => ({offer: posts ? null : offer});
  f.acceptOrder = async () => { posts++; throw Error("lost"); };
  await settle(TaxiDrive);
  await component("OfferOverlay").props.onAccept();
  await settle(TaxiDrive);
  for (const response of [offer, null, accepted("cancelled")]) {
    f.fetchInstantOrder = async () => response;
    await button("Проверить").props.onClick();
    await settle(TaxiDrive);
  }
  assert.ok(component("DriverWaiting"));
  assert.ok(!component("OfferOverlay"));
  assert.equal(posts, 1);
});

for (const slow of ["accept", "assignment", "detail"]) {
  await check("Silent " + slow + " becomes a retryable read and survives reload", async f => {
    prepareOffers(f);
    const offer = {id:91, offer_expires_at:"2031-01-01T00:00:10Z"};
    let posts = 0;
    const pending = Promise.withResolvers();
    const timers = new Map();
    const original = [globalThis.setTimeout, globalThis.clearTimeout];
    globalThis.setTimeout = (fn, ms) => { timers.set(fn, ms); return fn; };
    globalThis.clearTimeout = fn => timers.delete(fn);
    try {
      f.fetchDriverOffer = async () => ({offer});
      f.acceptOrder = async () => {
        ++posts;
        if (slow === "accept") return pending.promise;
        throw Error("lost");
      };
      await settle(TaxiDrive);
      f.fetchTaxiDriverAssignment = async () => slow === "assignment" ? pending.promise : slow === "detail" ? 91 : null;
      f.fetchInstantOrder = async () => pending.promise;
      const result = component("OfferOverlay").props.onAccept();
      await settle(TaxiDrive);
      assert.ok([...f.storage.values()].includes("91"), "mark intent before waiting for the reply");
      assert.equal(f.storage.get("yuldash.taxi.attempt.v1.driver.5.original"), "91");
      assert.equal(timers.size, 1);
      const [[timeout, ms]] = timers;
      assert.ok(ms > 0 && ms <= 30000);
      timeout();
      await settle(TaxiDrive);
      assert.ok(button("Проверить"), "timeout leaves a read-only retry");
      await result;
      pending.resolve(slow === "assignment" ? 91 : accepted("accepted"));
      await settle(TaxiDrive);
      assert.ok(!component("DriverTrip"), "late response is retired");
      f.fetchTaxiDriverAssignment = async () => null;
      const reload = async () => {
        f.slots = [];
        f.dirty = true;
        await settle(TaxiDrive);
      };
      f.userId = 6;
      await reload();
      assert.ok(!button("Проверить"), "another account cannot inherit this intent");
      f.userId = 5;
      f.generation = "another-login";
      await reload();
      assert.ok(!button("Проверить"), "a new login cannot adopt the earlier pending command");
      f.generation = "original";
      await reload();
      assert.ok(!component("OfferOverlay") && !component("DriverWaiting"));
      f.fetchTaxiDriverAssignment = async () => 91;
      f.fetchInstantOrder = async () => accepted("arriving");
      await button("Проверить").props.onClick();
      await settle(TaxiDrive);
      assert.deepEqual(component("DriverTrip").props.order, accepted("arriving"));
      assert.equal(posts, 1);
      assert.deepEqual([...f.storage.keys()], ["yuldash.taxi.activeOrder"]);
      assert.equal(timers.size, 0);
    } finally {
      [globalThis.setTimeout, globalThis.clearTimeout] = original;
    }
  });
}

await check("Unreadable local assignment cannot hide a confirmed server trip", async f => {
  localStorage.getItem = () => { throw Error("storage unavailable"); };
  f.fetchTaxiDriverAssignment = async () => 91;
  f.fetchInstantOrder = async () => accepted("onboard");
  await settle(TaxiDrive);
  assert.deepEqual(component("DriverTrip")?.props.order, accepted("onboard"));
});

await check("After reload, inconsistent assignment and detail cannot offer another acceptance", async f => {
  prepareOffers(f);
  f.fetchDriverOffer = async () => ({offer:{id:91, offer_expires_at:"2031-01-01T00:00:10Z"}});
  f.acceptOrder = async () => { throw Error("lost"); };
  await settle(TaxiDrive);
  await component("OfferOverlay").props.onAccept();
  f.fetchTaxiDriverAssignment = async () => 91;
  f.fetchInstantOrder = async () => { throw new DriverApiError(403, "unavailable"); };
  f.slots = [];
  f.dirty = true;
  await settle(TaxiDrive);
  assert.ok(!component("OfferOverlay") && !component("DriverWaiting"));
  assert.ok(button("Проверить"));
});

function prepareOffers(f) {
  let poll;
  window.setInterval = (fn, ms) => { if (ms === 3000) poll = fn; return 1; };
  f.fetchDriverStatus = async () => ({ ...driver, online: true, verified: true, docs_status: "verified" });
  f.fetchTaxiApplication = async () => ({ ...application, status: "approved" });
  return () => poll();
}

const declineApi = await load('export * from "./src/api/instant";', [[/\/client$/, `
  export const apiPost=(...args)=>globalThis.taxiAdmissionFixture.post(...args);
  export const apiGet=()=>null, apiCommand=()=>null, getAccountSession=()=>null, isAccountSession=()=>false;
`]]);

async function arrivalCase(label, run) {
  await check(label, async f => {
    const originalNavigator = Object.getOwnPropertyDescriptor(globalThis, "navigator");
    const originalNow = Date.now;
    const now = Date.parse("2026-12-30T10:00:00Z");
    Date.now = () => now;
    const geo = { permissions: { query: async () => ({ state: "granted" }) } };
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: geo });
    try {
      let poll;
      window.setInterval = (fn, ms) => { if (ms === 3000) poll = fn; return 1; };
      const order = { ...accepted("accepted"), reassigns: 2, waiting_started_at: null };
      const posts = [];
      f.fetchTaxiDriverAssignment = async () => order.id;
      f.fetchInstantOrder = async () => ({ ...order });
      f.arrivedOrder = declineApi.arrivedOrder;
      f.post = async (path, body, options) => {
        posts.push({path, body, options});
        order.status = "arriving";
        return { ...order };
      };
      await run({ f, order, geo, posts, now, trip: () => component("DriverTrip").props, poll: () => poll() });
    } finally {
      Date.now = originalNow;
      if (originalNavigator) Object.defineProperty(globalThis, "navigator", originalNavigator);
      else delete globalThis.navigator;
    }
  });
}

for (const input of ["mouse", "touch", "keyboard"]) {
  await arrivalCase("Fast arrival does not turn a repeated " + input + " activation into boarding", async ({ f, order, posts }) => {
    Object.assign(order, { passenger_name: "Test", driver_gross_kop: 100 });
    f.onboardOrder = async id => {
      posts.push({ path: "/instant/orders/" + id + "/onboard" });
      return { ...order, status: "onboard" };
    };
    // Выполняем и родительские команды, и настоящую смену обработчика одной кнопки.
    const withTrip = () => {
      const tree = TaxiDrive();
      const child = find(tree, node => node.type?.name === "DriverTrip");
      return child ? child.type(child.props) : tree;
    };
    await settle(withTrip);
    const detail = input === "keyboard" ? 0 : 1;
    await button("Я на месте").props.onClick({ detail, timeStamp: 1000 });
    await settle(withTrip);
    const board = button("Пассажир сел").props;
    assert.equal(board.disabled, false);
    let prevented = false;
    if (input === "keyboard") board.onKeyDown?.({ key: "Enter", repeat: true, preventDefault: () => { prevented = true; } });
    if (!prevented) await board.onClick({ detail: input === "mouse" ? 2 : detail, timeStamp: input === "keyboard" ? 1800 : 1100 });
    await settle(withTrip);
    assert.deepEqual(posts.map(p => p.path), ["/instant/orders/91/arrived"]);
    await button("Пассажир сел").props.onClick({ detail, timeStamp: 2300 });
    await settle(withTrip);
    assert.deepEqual(posts.map(p => p.path), ["/instant/orders/91/arrived", "/instant/orders/91/onboard"]);
  });
}

for (const age of [0, 60000, 60001, -1, NaN, "denied", "prompt"]) {
  await arrivalCase("Arrival sends only fresh trip measurements: " + age, async ({ geo, posts, trip, now }) => {
    const timestamp = now - age;
    let requested = 0;
    if (age === "prompt") geo.permissions.query = async () => ({ state: "prompt" });
    geo.geolocation = { getCurrentPosition(ok, fail, options) {
      requested++;
      assert.equal(options.maximumAge, 0);
      if (age === "denied") return fail();
      ok({ timestamp, coords: { latitude: 54, longitude: 55 } });
    }};
    await settle(TaxiDrive);
    await trip().onAdvance("arrived");
    await settle(TaxiDrive);
    assert.equal(requested, age === "prompt" ? 0 : 1);
    assert.equal(posts.length, 1);
    assert.equal(posts[0].path, "/instant/orders/91/arrived");
    assert.equal(posts[0].options.oneShot, true);
    assert.equal(posts[0].options._generation, "original");
    assert.deepEqual(posts[0].body, age === 0 || age === 60000
      ? { reassigns: 2, lat: 54, lng: 55, measured_at: new Date(timestamp).toISOString() }
      : { reassigns: 2 });
    assert.equal(trip().order.status, "arriving");
  });
}

for (const readFails of [false, true]) {
  await arrivalCase("Arrival keeps the server refusal even if read fails: " + readFails, async ({ f, posts, trip }) => {
    await settle(TaxiDrive);
    const reason = "Ты ещё не на месте подачи";
    f.post = async path => { posts.push(path); throw new DriverApiError(409, reason); };
    if (readFails) f.fetchInstantOrder = async () => { throw Error("offline"); };
    await trip().onAdvance("arrived");
    await settle(TaxiDrive);
    assert.equal(trip().note, reason);
    assert.equal(trip().order.status, "accepted");
    assert.deepEqual(posts, ["/instant/orders/91/arrived"]);
  });
}

await arrivalCase("Silent arrival reads the server stage once and ignores late response", async ({ f, order, posts, trip }) => {
  await settle(TaxiDrive);
  const original = [globalThis.setTimeout, globalThis.clearTimeout];
  const timers = new Map();
  globalThis.setTimeout = (fn, ms) => { timers.set(fn, ms); return fn; };
  globalThis.clearTimeout = fn => timers.delete(fn);
  try {
    const pending = Promise.withResolvers();
    f.post = path => { posts.push(path); return pending.promise; };
    const request = trip().onAdvance("arrived");
    await settle(TaxiDrive);
    assert.equal(trip().busy, true);
    assert.deepEqual([...timers.values()], [12000]);
    order.status = "arriving";
    [...timers.keys()][0]();
    await request;
    pending.resolve(accepted("accepted"));
    await settle(TaxiDrive);
    assert.deepEqual(posts, ["/instant/orders/91/arrived"]);
    assert.equal(trip().order.status, "arriving");
    assert.equal(trip().busy, false);
    assert.equal(trip().note, "");
    assert.equal(timers.size, 0);
  } finally {
    [globalThis.setTimeout, globalThis.clearTimeout] = original;
  }
});

for (const change of ["session", "assignment", "board"]) {
  await arrivalCase("Pending location does not follow " + change, async ({ f, geo, order, posts, trip, poll, now }) => {
    order.status = "arriving";
    let locate;
    geo.geolocation = { getCurrentPosition(ok) { locate = ok; } };
    await settle(TaxiDrive);
    const request = trip().onAdvance("arrived");
    await settle(TaxiDrive);
    assert.equal(trip().locating, true);
    assert.equal(trip().busy, false);
    if (change === "session") f.generation = "other";
    if (change === "assignment") { order.reassigns++; poll(); }
    if (change === "board") {
      f.onboardOrder = async () => ({ ...order, status: "onboard" });
      await trip().onAdvance("onboard");
    }
    await settle(TaxiDrive);
    locate({ timestamp: now, coords: { latitude: 54, longitude: 55 } });
    await request;
    await settle(TaxiDrive);
    assert.deepEqual(posts, []);
    assert.equal(trip().locating, false);
    if (change === "board") assert.equal(trip().order.status, "onboard");
    if (change === "assignment") assert.equal(trip().order.reassigns, 3);
  });
}

for (const read of ["success", "passenger", "other-driver", "reassigned", "other-order", "offline"]) {
  await arrivalCase("Lost GPS confirmation: " + read, async ({ f, order, trip, posts, poll }) => {
    order.status = "arriving";
    await settle(TaxiDrive);
    const verified = { ...order, waiting_started_at: "2026-12-30T10:00:00" };
    f.post = async path => { posts.push(path); throw Error("lost"); };
    f.fetchInstantOrder = async () => {
      if (read === "offline") throw Error("offline");
      return { ...verified, ...({ passenger: { role:"passenger" }, "other-driver": { driver_id:8 },
        reassigned: { reassigns:3 }, "other-order": { id:93 } })[read] };
    };
    await trip().onAdvance("arrived");
    await settle(TaxiDrive);
    assert.equal(trip().order.waiting_started_at, read === "success" ? verified.waiting_started_at : null);
    assert.equal(trip().note === "", read === "success");
    f.fetchInstantOrder = async () => verified;
    poll();
    await settle(TaxiDrive);
    assert.equal(trip().order.waiting_started_at, verified.waiting_started_at);
    assert.equal(trip().note, "");
    assert.deepEqual(posts, ["/instant/orders/91/arrived"]);
  });
}
const firstOffer={id:91,offer_expires_at:"2031-01-01T00:00:10.123456Z"};
const secondOffer={...firstOffer,offer_expires_at:"2031-01-01T00:00:30.654321Z"};
const question=()=>component("DriverWaiting")?.props.declinePanel?.props;
async function prepareDecline(f, offer=firstOffer) {
  const poll=prepareOffers(f);
  f.offer=offer;
  f.fetchDriverOffer=async()=>({offer:f.offer});
  f.declineOrder=declineApi.declineOrder;
  f.recordDeclineReason=declineApi.recordDeclineReason;
  f.posts=[];
  f.post=async (path,body,opts)=>{
    f.posts.push({path,body,opts});
    return f.reply ? f.reply() : {id:91,decline_event_id:47};
  };
  await settle(TaxiDrive);
  return async next=>{f.offer=next;poll();await settle(TaxiDrive);};
}

await check("один версионный отказ и отдельная причина подтверждённого события",async f=>{
  const next=await prepareDecline(f);
  let resolve;
  f.reply=()=>new Promise(r=>{resolve=r;});
  const skip=component("OfferOverlay").props.onSkip;
  const pending=skip();
  skip();
  await settle(TaxiDrive);
  assert.equal(component("OfferOverlay"),undefined);
  assert.equal(question().orderId,null);
  await next(firstOffer);
  assert.equal(component("OfferOverlay"),undefined,"опрос не возвращает отклонённую версию");
  f.reply=null;
  resolve({id:91,decline_event_id:47});
  await pending;
  await settle(TaxiDrive);
  assert.equal(question().orderId,91);
  const choose=question().onPick;
  choose("far");choose("busy");
  await settle(TaxiDrive);
  assert.deepEqual(f.posts.map(({path,body})=>[path,body]),[
    ["/instant/orders/91/decline",{offer_expires_at:firstOffer.offer_expires_at,track_reason:true}],
    ["/instant/orders/91/decline-reason",{decline_id:47,reason:"far"}],
  ]);
  for(const {opts} of f.posts){
    assert.equal(opts.oneShot,true);
    assert.equal(opts._generation,"original");
    assert.ok(opts.signal instanceof AbortSignal);
  }
  await next(null);
  assert.equal(question().orderId,null);
});
await check("таймер или неудачный приём не запрашивают причину",async f=>{
  await prepareDecline(f);
  await component("OfferOverlay").props.onSkip(true);
  await settle(TaxiDrive);
  assert.deepEqual(f.posts.map(p=>p.body),[{offer_expires_at:firstOffer.offer_expires_at,track_reason:false}]);
  assert.equal(question().orderId,null);
});
for(const reply of [{id:91},{id:92,decline_event_id:47},{id:91,decline_event_id:0},{id:91,decline_event_id:1.2}]){
  await check("неподтверждённое событие не открывает вопрос "+JSON.stringify(reply),async f=>{
    await prepareDecline(f);
    f.reply=()=>reply;
    await component("OfferOverlay").props.onSkip();
    await settle(TaxiDrive);
    assert.equal(question().orderId,null);
    assert.equal(f.posts.length,1);
  });
}
await check("поздний отказ не заменяет событие нового предложения с тем же номером",async f=>{
  const next=await prepareDecline(f);
  let resolve;
  f.reply=()=>new Promise(r=>{resolve=r;});
  const pending=component("OfferOverlay").props.onSkip();
  await next(secondOffer);
  f.reply=()=>({id:91,decline_event_id:48});
  await component("OfferOverlay").props.onSkip();
  await settle(TaxiDrive);
  resolve({id:91,decline_event_id:47});
  await pending;
  await settle(TaxiDrive);
  question().onPick("other");
  await settle(TaxiDrive);
  assert.equal(f.posts.length,3);
  assert.deepEqual(f.posts[2].body,{decline_id:48,reason:"other"});
});
for(const change of ["offer","generation"]){
  await check("устаревшая панель не записывает причину: "+change,async f=>{
    const next=await prepareDecline(f);
    await component("OfferOverlay").props.onSkip();
    await settle(TaxiDrive);
    const choose=question().onPick;
    if(change==="offer"){await next(secondOffer);await next(null);}
    else f.generation="next";
    choose("busy");
    await settle(TaxiDrive);
    assert.equal(f.posts.length,1);
  });
}
await check("пропуск без исходной версии не отправляет отказ",async f=>{
  await prepareDecline(f,{id:91,offer_expires_at:null});
  await component("OfferOverlay").props.onSkip();
  await settle(TaxiDrive);
  assert.equal(f.posts.length,0);
  assert.equal(question().orderId,null);
});
await check("ошибка отказа не вызывает повтор без версии",async f=>{
  const next=await prepareDecline(f);
  f.reply=()=>{throw new DriverApiError(403,"late");};
  await component("OfferOverlay").props.onSkip();
  await next(firstOffer);
  assert.equal(f.posts.length,1);
  assert.equal(question().orderId,null);
  assert.equal(component("OfferOverlay"),undefined);
});
await check("после смены сеанса нельзя отправить сохранённый отказ",async f=>{
  await prepareDecline(f);
  const skip=component("OfferOverlay").props.onSkip;
  f.generation="other";
  await skip();
  assert.deepEqual(f.posts,[]);
});
await check("позднее закрытие первого вопроса не скрывает новый",async f=>{
  const next=await prepareDecline(f);
  await component("OfferOverlay").props.onSkip();
  await settle(TaxiDrive);
  const old=question();
  await next(secondOffer);
  f.reply=()=>({id:91,decline_event_id:48});
  await component("OfferOverlay").props.onSkip();
  await settle(TaxiDrive);
  old.onDismiss();old.onPick("busy");
  await settle(TaxiDrive);
  assert.equal(question().orderId,91);
  question().onPick("break");
  await settle(TaxiDrive);
  assert.deepEqual(f.posts.slice(2).map(p=>p.body),[{decline_id:48,reason:"break"}]);
});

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
    rejectFirst(Object.assign(new DriverApiError(status, "Отказ по старому предложению"),
      status === 503 ? {code:"pickup_position_unavailable"} : {}));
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

await check("подтверждённый заказ важнее новой карточки, отказ из-за позиции разрешает повтор", async f => {
  const poll = prepareOffers(f);
  let offer = { id: 91, offer_expires_at: "2031-01-01T00:00:10Z" };
  f.fetchDriverOffer = async () => ({ offer: { ...offer } });
  f.acceptOrder = async () => { throw Object.assign(new DriverApiError(503, "Ошибка позиции"), {code:"pickup_position_unavailable"}); };
  await settle(TaxiDrive);
  assert.equal(await component("OfferOverlay").props.onAccept(), "retry");
  poll();
  await settle(TaxiDrive);
  assert.match(component("OfferOverlay").props.note, /Обнови геопозицию/);
  let accept;
  f.acceptOrder = () => new Promise(resolve => { accept = resolve; });
  const response = component("OfferOverlay").props.onAccept();
  offer = { ...offer, id: 92 };
  poll();
  await settle(TaxiDrive);
  assert.equal(component("OfferOverlay").props.order.id, 92);
  accept(accepted("accepted"));
  assert.equal(await response, "accepted");
  await settle(TaxiDrive);
  assert.equal(component("DriverTrip").props.order.id, 91);
  assert.equal(component("OfferOverlay"), undefined);
});

await check("No acceptance POST when private storage fails", async f => {
  prepareOffers(f);
  f.fetchDriverOffer = async () => ({offer:{id:91, offer_expires_at:"2031-01-01T00:00:10Z"}});
  let posts = 0;
  f.acceptOrder = async () => { posts++; return accepted("accepted"); };
  await settle(TaxiDrive);
  localStorage.setItem = () => { throw Error("quota"); };
  await component("OfferOverlay").props.onAccept();
  await settle(TaxiDrive);
  assert.equal(posts, 0);
  assert.ok(component("OfferOverlay").props.note);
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

for (const [first, second] of [
  ["license", "car"],
  ["car", "license"],
]) {
  await check(`замена фото водителя (${first}) блокирует оба слота и отправляет только новые снимки`, async f => {
    let status = { ...driver, docs_status: "rejected", car_photo_url: "/old-car" };
    f.fetchDriverStatus = async () => ({ ...status });
    const submitted = [];
    f.submitDriverVerify = async payload => {
      submitted.push(payload);
      status = { ...status, ...payload, docs_status: "pending" };
    };
    let finishFirstUpload;
    const firstUpload = new Promise(resolve => { finishFirstUpload = resolve; });
    f.uploadDoc = async file => {
      if (file.name === first + ".jpg") return firstUpload;
      if (file.name === "unavailable.jpg") throw new DriverApiError(503, "Фото недоступно");
      return { url: "/new-" + second };
    };
    const titles = { license: "Водительские права", car: "Фото автомобиля" };
    const slot = key => find(f.tree, node => node.type?.name === "PhotoSlot" && node.props.title === titles[key]);
    const submit = () => button("Отправить на проверку");

    await settle(VerifyDriver);
    assert.equal(submit().props.disabled, true);
    const replacing = slot(first).props.onPick({ name: first + ".jpg" });
    try {
      await settle(VerifyDriver);
      assert.ok(slot(first).props.disabled || slot(first).props.uploading);
      assert.ok(slot(second).props.disabled || slot(second).props.uploading);
      assert.equal(submit().props.disabled, true);
    } finally {
      finishFirstUpload({ url: "/new-" + first });
      await replacing;
    }
    await settle(VerifyDriver);
    assert.equal(slot(second).props.disabled || slot(second).props.uploading, false);
    await slot(second).props.onPick({ name: "unavailable.jpg" });
    await settle(VerifyDriver);
    assert.equal(slot(second).props.url, "");
    assert.equal(submit().props.disabled, true);
    assert.equal(submitted.length, 0);

    await slot(second).props.onPick({ name: second + ".jpg" });
    await settle(VerifyDriver);
    assert.equal(submit().props.disabled, false);
    await submit().props.onClick();
    await settle(VerifyDriver);
    assert.deepEqual(submitted, [{ license_url: "/new-license", car_photo_url: "/new-car" }]);
  });
}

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
