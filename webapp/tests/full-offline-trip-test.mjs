import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory, IDBObjectStore } from "fake-indexeddb";
import { all, bundleComponent, checker, mount, text } from "./shallow-harness.mjs";

const h = globalThis.__fullOfflineTrip = {};
const t = checker();
const mocks = {
  "/api/client": "const h=globalThis.__fullOfflineTrip; export const getSessionGeneration=()=>h.api.getSessionGeneration(),getAccountSession=()=>h.api.getAccountSession(),isAccountSession=owner=>h.api.isAccountSession(owner),reconcileSession=()=>h.api.reconcileSession();",
  "react-router-dom": `export const useParams=()=>({id:String(globalThis.__fullOfflineTrip.bookingId)}),
    useLocation=()=>({pathname:"/trip/42"}),useNavigate=()=>path=>globalThis.__fullOfflineTrip.navigation.push(path),Navigate="Navigate";`,
  "/AuthProvider": `export const useAuth=()=>({status:globalThis.__fullOfflineTrip.status,retrySession:()=>globalThis.__fullOfflineTrip.retries++});`,
  "/i18n/lang": `export const useLang=()=>({lang:globalThis.__fullOfflineTrip.lang,
    appText:(ru,ba)=>globalThis.__fullOfflineTrip.lang==="ba"?ba:ru});`,
  "/flags": `export const flags={onboarded:()=>true};`,
  "/analytics": `export const trackOnce=()=>{};`,
  "/splashTarget": `export const scheduleSplashNavigation=()=>()=>{};`,
};
const define = { "import.meta.env": JSON.stringify({ VITE_API_BASE: "https://trip.test" }) };
const real = ["/offlineTripPass", "/useStoredTripData", "/format", "/tripPassStore", "/sessionCredentials"];
const component = (entry, exportName) => bundleComponent(entry, { mocks, real, define, exportName });
const RequireAuth = await component("src/components/RequireAuth.tsx");
const Fallback = await component("src/components/OfflineTripFallback.tsx");
const Splash = await component("src/screens/SplashScreen.tsx");
const PassCard = await component("src/components/OfflineTripPass.tsx");
const useStoredTripData = await component("src/utils/useStoredTripData.ts", "useStoredTripData");
const result = await build({
  stdin: {
    contents: `export * from "./src/utils/offlineTripPass"; export * from "./src/utils/tripPassStore";
      export * from "./src/api/client"; export * from "./src/api/bookings";
      export * from "./src/utils/privacy"; export * from "./src/utils/inTransitCancel";`,
    resolveDir: fileURLToPath(new URL("../", import.meta.url)), loader: "ts",
  },
  bundle: true, write: false, format: "esm", platform: "node", define,
});
const bundle = "data:text/javascript;base64," + Buffer.from(result.outputFiles[0].text).toString("base64");
let api, instance = 0;

const id = 42, owner = { userId: 7, generation: "session-A" };
const legacy = "yuldash.tripPass.42";
const snapshot = {
  bookingId: id, rideId: 4, fromCity: "Уфа", toCity: "Сибай", departAt: "2026-10-16T18:00:00+05:00",
  driverName: "QA Driver", driverCar: "QA Car", driverPlate: "QA001", driverPhone: "+79990000000",
  pickup: "QA pickup", price: 300, seats: 1,
};
const token = id => "test." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".test";
const values = new Map();
function putLegacySession(owner) {
  values.set("yuldash.token", token(owner.userId));
  values.set("yuldash.session", owner.generation);
  values.set("yuldash.refresh", "fixture-refresh");
}
function reset() {
  values.clear();
  putLegacySession(owner);
  Object.assign(h, { bookingId: id, status: "unavailable", lang: "ru", navigation: [], retries: 0, views: [] });
  globalThis.localStorage = {
    getItem: k => values.get(k) ?? null,
    setItem: (k,v) => values.set(k,String(v)),
    removeItem: k => values.delete(k), key: i => [...values.keys()][i] ?? null,
    get length() { return values.size; },
  };
  globalThis.sessionStorage = { getItem: () => null, removeItem() {}, length: 0 };
  globalThis.indexedDB = new IDBFactory();
  globalThis.window = new EventTarget();
  globalThis.document = new EventTarget();
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { onLine: false } });
}
function test(name, run) {
  return t.test(name, async () => {
    reset();
    api = h.api = await import(bundle + "#" + ++instance);
    await api.initializeSessionStorage();
    try { await run(); } finally { h.views.forEach(view => view.unmount()); }
  });
}
async function save(value = snapshot, who = owner, code = "4931") {
  const revision = await api.readTripPassRevision(who, value.bookingId);
  await api.observeTripPass(who, value.bookingId, { status: "confirmed" }, revision, value);
  await api.saveTripPassCode(who, value.bookingId, revision, code);
}
const read = async (id = 42) => (await api.readOfflineTrip(id))?.pass ?? null;
const viewOf = async (Component, props) => {
  const view = mount(Component, props);
  h.views.push(view);
  await view.settle();
  return view;
};
const button = (view, label) => all(view.tree).find(node => node.type === "button" &&
  (typeof label === "function" ? label(text(node)) : text(node) === label));
const childPass = view => all(view.tree).find(node => node.type === "OfflineTripPass")?.props.pass;
const flush = async () => { for (let i = 0; i < 30; i++) await new Promise(setImmediate); };
const tabChanged = () => window.dispatchEvent(Object.assign(new Event("storage"), { key: "yuldash.auth.changed" }));
async function changeRow(change) {
  await api.editTripRecords(owner, () => true, rows => {
    const trips = new Map(rows);
    trips.set(id, change(trips.get(id)));
    return { result: true, trips };
  }, false);
}
async function readList(reply, signal) {
  globalThis.fetch = async () => new Response(JSON.stringify(await reply()), { status: 200 });
  return api.fetchMyBookings(signal);
}

for (const lang of ["ru", "ba"]) await test("F07 private auth gate " + lang, async () => {
  h.lang = lang;
  const view = await viewOf(RequireAuth, { children: "PRIVATE SCREEN", unavailableContent: "SAVED ONLY" });
  assert(text(view.tree).includes("SAVED ONLY"));
  assert(!text(view.tree).includes("PRIVATE SCREEN"));
});

for (const status of ["cancelled", "done"]) await test("F07 list retires " + status, async () => {
  await save();
  const rows = [{ id, status }];
  assert.deepEqual(await readList(() => rows), rows);
  assert.equal(await read(), null);
  await save();
  assert.equal((await api.readOfflineTrip(id)).status, "terminal");
  assert.equal(await read(), null);
});
await test("F07 list marks terminal before first snapshot, repeated history is a no-op", async () => {
  const history = Array.from({ length: 1000 }, (_, i) => ({ id: i+1, status: "done" }));
  let mutations = 0;
  const unsubscribe = api.subscribeTripPassChanges(() => { mutations++; });
  try {
    await readList(() => history);
    await save();
    assert.equal(await read(), null);
    assert.equal(mutations, 1);
    await readList(() => history);
    assert.equal(mutations, 1);
  } finally { unsubscribe(); }
});
await test("F07 list keeps active or absent, while token rotation permits terminal result", async () => {
  await save();
  await readList(() => [{ id, status: "confirmed" }]);
  await readList(() => []);
  assert.equal((await read()).boardingCode, "4931");
  await readList(async () => {
    await api.rotateSession(token(7) + "-rotated", "rotated-refresh", owner.generation);
    return [{ id, status: "done" }];
  });
  assert.equal(await read(), null);
});
await test("F07 late list cannot touch a new account", async () => {
  await save();
  await assert.rejects(readList(async () => {
    const b = { userId: 8, generation: await api.setSession(token(8), "fixture-refresh-B") };
    await save({ ...snapshot, driverName: "QA B" }, b);
    return [{ id, status: "cancelled" }];
  }), error => error.status === 409);
  assert.equal((await read()).driverName, "QA B");
});
await test("F07 aborted list preserves an active card", async () => {
  await save();
  const request = new AbortController();
  await assert.rejects(readList(() => {
    request.abort();
    return [{ id, status: "done" }];
  }, request.signal), error => error.name === "AbortError");
  assert.equal((await read()).boardingCode, "4931");
});

await test("START offline selects only current route metadata", async () => {
  await save();
  assert.deepEqual(await api.listOfflineTripOptions(), {
    generation: owner.generation,
    expiresAt: (await read()).savedAt + 6 * 3_600_000,
    trips: [{ bookingId: id, fromCity: snapshot.fromCity, toCity: snapshot.toCity, departAt: snapshot.departAt }],
  });
  const view = await viewOf(Splash);
  assert(button(view, "Открыть сохранённую поездку"));
  assert(!text(view.tree).includes(snapshot.fromCity));
  button(view, "Открыть сохранённую поездку").props.onClick();
  await flush();
  assert.deepEqual(h.navigation, ["/trip/42"]);
});
await test("START online unavailable offers retry without private options", async () => {
  await save();
  navigator.onLine = true;
  const view = await viewOf(Splash);
  assert(button(view, "Повторить"));
  assert(!button(view, "Открыть сохранённую поездку"));
});
await test("START multiple trips expand to routes and time without private fields", async () => {
  await save();
  await save({ ...snapshot, bookingId: 43, fromCity: "Кумертау" });
  const view = await viewOf(Splash);
  const toggle = button(view, "Сохранённые поездки");
  assert(toggle && !toggle.props["aria-expanded"]);
  assert(!text(view.tree).includes(snapshot.fromCity));
  toggle.props.onClick();
  await view.settle();
  const rendered = text(view.tree);
  assert(rendered.includes("Кумертау → Сибай") && rendered.includes("Уфа → Сибай"));
  for (const value of [snapshot.driverPhone, snapshot.driverPlate, snapshot.pickup, "4931"]) assert(!rendered.includes(value));
  const chosen = button(view, label => label.startsWith("Кумертау → Сибай") && /\d{2}:\d{2}/.test(label));
  assert(chosen);
  chosen.props.onClick();
  await flush();
  assert.deepEqual(h.navigation, ["/trip/43"]);
  navigator.onLine = true;
  window.dispatchEvent(new Event("online"));
  await view.settle();
  navigator.onLine = false;
  window.dispatchEvent(new Event("offline"));
  await view.settle();
  assert(!button(view, "Сохранённые поездки").props["aria-expanded"]);
});
for (const [field, value] of [["fromCity", " "], ["departAt", "broken"]]) await test("START invalid " + field, async () => {
  await save({ ...snapshot, [field]: value });
  assert.deepEqual((await api.listOfflineTripOptions()).trips, []);
});
await test("START missing time keeps its route", async () => {
  await save({ ...snapshot, departAt: "" });
  await save({ ...snapshot, bookingId: 43, fromCity: "Кумертау" });
  const view = await viewOf(Splash);
  button(view, "Сохранённые поездки").props.onClick();
  await view.settle();
  assert(text(view.tree).includes("Время уточняется"));
});
for (const change of ["cancel", "online", "new session"]) await test("START stale button closes after " + change, async () => {
  await save();
  const view = await viewOf(Splash);
  const selected = button(view, "Открыть сохранённую поездку");
  if (change === "cancel") await api.finishTripPass(owner, id);
  if (change === "online") navigator.onLine = true;
  if (change === "new session") await api.setSession(token(7), "fixture-refresh-B");
  selected.props.onClick();
  await flush();
  assert.deepEqual(h.navigation, []);
});
await test("START ownership mismatch closes both discovery and the card", async () => {
  await save();
  await api.setSession(token(8), "fixture-refresh-B");
  assert.equal(await read(), null);
  assert.deepEqual((await api.listOfflineTripOptions()).trips, []);
  assert(!button(await viewOf(Splash), "Открыть сохранённую поездку"));
});
await test("START terminal in-transit booking cannot be discovered", async () => {
  await save();
  await api.observeTripPass(owner, id, { status: "cancelled", role: "passenger", cancelled_in_transit: true, cancelled_in_transit_at: new Date().toISOString() }, undefined);
  assert.deepEqual((await api.listOfflineTripOptions()).trips, []);
});
await test("F07 cannot load a legacy pair or an invalid route", async () => {
  values.set(legacy, JSON.stringify({ ...snapshot, ownerId: owner.userId, sessionGeneration: owner.generation, ownershipId: "old" }));
  values.set(legacy + ".owner", JSON.stringify({ ownerId: owner.userId, generation: owner.generation, ownershipId: "old" }));
  assert.equal(await read(), null);
  await save();
  for (const id of [0, -1, NaN, Infinity, 42.5]) assert.equal(await read(id), null);
});
for (const [field, value] of [
  ["ownerId", 8], ["sessionGeneration", "session-B"], ["driverPhone", {}], ["price", "300"],
  ["savedAt", undefined], ["bookingId", 43], ["payMethod", "invalid"],
]) await test("F07 damaged snapshot " + field, async () => {
  await save();
  await changeRow(row => ({ ...row, pass: { ...row.pass, [field]: value } }));
  assert.equal(await read(), null);
});
await test("F07 committed guest cannot open the old card", async () => {
  await save();
  await api.setSession(null, null);
  assert.equal(await read(), null);
});
await test("F07 unavailable IndexedDB does not expose a pass", async () => {
  await save();
  indexedDB.open = () => { throw Error("disk denied"); };
  assert.equal(await read(), null);
});
await test("F07 failed publication preserves the previous pair and card together", async () => {
  await save();
  const put = IDBObjectStore.prototype.put;
  IDBObjectStore.prototype.put = function (...args) {
    if (this.name === "credentials") throw Error("fixture write denied");
    return put.apply(this, args);
  };
  try { await assert.rejects(api.setSession(token(8), "refresh-B")); }
  finally { IDBObjectStore.prototype.put = put; }
  assert.equal(api.getSessionGeneration(), owner.generation);
  assert.equal((await read()).boardingCode, "4931");
});
await test("F07 logout clears legacy snapshots and preserves device language", async () => {
  await save();
  values.set(legacy, "legacy");
  values.set("yuldash.lang", "ba");
  await api.setSession(null, null);
  api.clearPersonalLocal();
  assert(!values.has(legacy));
  assert.equal(values.get("yuldash.lang"), "ba");
  assert.equal(await api.readTripRecords(owner, () => true), null);
});

for (const lang of ["ru", "ba"]) await test("F07 offline card shows the code only before boarding " + lang, async () => {
  h.lang = lang;
  await save();
  const pass = childPass(await viewOf(Fallback));
  assert(pass);
  const view = await viewOf(PassCard, { pass });
  assert(text(view.tree).includes("QA001"));
  assert(text(view.tree).includes("4931"));
  assert(text(view.tree).includes(snapshot.pickup));

  await api.observeTripPass(owner, id, {
    status: "onboard", role: "passenger", onboard_at: new Date().toISOString(),
  }, await api.readTripPassRevision(owner, id));
  const boarded = childPass(await viewOf(Fallback));
  assert(boarded);
  const boardedText = text((await viewOf(PassCard, { pass: boarded })).tree);
  assert(boardedText.includes("QA001"));
  assert(!boardedText.includes("4931"));
  assert(!boardedText.toLowerCase().includes(lang === "ba" ? "ултырыу коды" : "код посадки"));
  assert(boardedText.includes(lang === "ba" ? "Бәйләнеш булғас, сәфәрҙең хәлен тикшер."
    : "Когда появится связь, проверь статус поездки."));
});

for (const lang of ["ru", "ba"]) await test("офлайн-паспорт показывает сохранённый ориентир и убирает его после чтения паузы: " + lang, async () => {
  h.lang = lang;
  const details = {
    booking_id: id, ride_id: 4, status: "confirmed", role: "passenger", contact_unlocked: true,
    from_city: snapshot.fromCity, to_city: snapshot.toCity, depart_at: snapshot.departAt,
    driver_name: snapshot.driverName, driver_car: snapshot.driverCar, driver_phone: snapshot.driverPhone,
    pickup: "Ургаза", pickup_stop: "Ургаза", dropoff_stop: "Бурибай", ride_has_stops: true, price: 300, seats: 1,
  };
  const landmark = {
    meet_landmark_ru: "Тестовые ворота", meet_landmark_ba: "Һынау ҡапҡаһы", meet_lat: 52.4, meet_lng: 58.2,
  };
  globalThis.fetch = async () => new Response(JSON.stringify({ ...details, ...landmark }));
  await api.fetchBookingDetails(id, undefined, true);
  globalThis.fetch = async () => { throw new Error("offline passport must not fetch"); };
  api = h.api = await import(bundle + "#" + ++instance);
  await api.initializeSessionStorage();
  const pass = childPass(await viewOf(Fallback));
  const card = await viewOf(PassCard, { pass });
  const label = lang === "ba" ? landmark.meet_landmark_ba : landmark.meet_landmark_ru;
  assert.ok(text(card.tree).includes(label));
  assert.ok(text(card.tree).includes(lang === "ba" ? "Һаҡланған урын" : "Сохранённое место"));
  assert.ok(text(card.tree).includes(lang === "ba" ? "Бәйләнеш булғас" : "когда появится связь"));
  assert.ok(!text(card.tree).includes("Точка встречи"));
  assert.ok(!JSON.stringify(pass).includes("52.4"), "паспорт PWA хранит название, не точные координаты");

  const requestingOldDetails = Promise.withResolvers();
  const oldResponse = Promise.withResolvers();
  globalThis.fetch = async () => {
    requestingOldDetails.resolve();
    return oldResponse.promise;
  };
  const oldDetails = api.fetchBookingDetails(id, undefined, true);
  await requestingOldDetails.promise;
  globalThis.fetch = async () => new Response(JSON.stringify({ ...details, paused_points: ["pickup"] }));
  try {
    await api.fetchBookingDetails(id, undefined, lang === "ba");
    const fresh = await viewOf(PassCard, { pass: await read() });
    const meetingTitle = lang === "ba" ? "Йыйылыу урыны" : "Точка сбора";
    assert.ok(!text(fresh.tree).includes(meetingTitle), "пауза не переносит встречу на исходную остановку");
  } finally {
    oldResponse.resolve(new Response(JSON.stringify({ ...details, ...landmark })));
    await oldDetails;
  }

  globalThis.fetch = async () => { throw new Error("offline passport must not fetch"); };
  api = h.api = await import(bundle + "#" + ++instance);
  await api.initializeSessionStorage();
  const restarted = await viewOf(PassCard, { pass: childPass(await viewOf(Fallback)) });
  assert.ok(!text(restarted.tree).includes(label), "устаревший ответ не восстановил ориентир");
  assert.ok(text(restarted.tree).includes(lang === "ba" ? "Өҫтәмә инеү туҡтатылды." : "Заезд приостановлен."));
  const segment = all(restarted.tree).find(node => node.type === "BookingSegmentNote");
  assert.equal(segment?.props.pickupStop, "Ургаза");
  assert.deepEqual(segment?.props.pausedMeetingPoints, ["pickup"]);

  globalThis.fetch = async () => new Response(JSON.stringify(details));
  await api.fetchBookingDetails(id, undefined, true);
  const moved = await viewOf(PassCard, { pass: await read() });
  assert.ok(text(moved.tree).includes(lang === "ba" ? "Йыйылыу урыныУргаза" : "Точка сбораУргаза"));
});

await test("пауза до первой записи защищает паспорт от запоздалых деталей", async () => {
  const revision = await api.readTripPassRevision(owner, id);
  const paused = { role: "passenger", status: "confirmed", paused_points: ["dropoff"] };
  await api.observeTripPass(owner, id, paused, revision);
  await api.observeTripPass(owner, id, { role: "passenger", status: "confirmed" }, revision, snapshot);
  assert.equal(await read(), null);

  const fresh = await api.readTripPassRevision(owner, id);
  await api.observeTripPass(owner, id, paused, fresh, snapshot);
  const pass = await read();
  assert.equal(pass.pickup, snapshot.pickup, "пауза высадки не меняет посадку");
  assert.deepEqual(pass.pausedMeetingPoints, ["dropoff"]);
});

await test("ответ о повторной паузе убирает точку, даже когда другой запрос успел открыть ветвь", async () => {
  const value = { ...snapshot, savedMeeting: { ru: "Ворота", ba: "Ҡапҡа" } };
  const confirmed = { role: "passenger", status: "confirmed" };
  const paused = { ...confirmed, paused_points: ["pickup"] };
  await save(value);
  await api.observeTripPass(owner, id, paused, await api.readTripPassRevision(owner, id));

  const { revision, pauseRevision } = await api.readTripPassStamp(owner, id);
  await api.observeTripPass(owner, id, confirmed, revision, value, undefined, pauseRevision);
  assert.equal((await read()).savedMeeting?.ru, "Ворота");
  await api.observeTripPass(owner, id, paused, revision, value, undefined, pauseRevision);
  api = h.api = await import(bundle + "#" + ++instance);
  await api.initializeSessionStorage();
  const pass = await read();
  assert.deepEqual(pass.pausedMeetingPoints, ["pickup"]);
  assert.equal(pass.savedMeeting, undefined);
  assert.equal(pass.pickup, "");
});

for (const fullDetails of [false, true]) await test(`повторная пауза не даёт запоздалому ответу вернуть точку (${fullDetails})`, async () => {
  const value = { ...snapshot, savedMeeting: { ru: "Ворота", ba: "Ҡапҡа" } };
  const confirmed = { role: "passenger", status: "confirmed" };
  const paused = { ...confirmed, paused_points: ["pickup"] };
  await save(value);
  await api.observeTripPass(owner, id, paused, await api.readTripPassRevision(owner, id));

  const { revision, pauseRevision } = await api.readTripPassStamp(owner, id);
  await api.observeTripPass(owner, id, paused, revision, fullDetails ? value : undefined, undefined, pauseRevision);
  await api.observeTripPass(owner, id, confirmed, revision, value, undefined, pauseRevision);
  await api.saveTripPassCode(owner, id, revision, "6973");
  const pass = await read();
  assert.deepEqual(pass.pausedMeetingPoints, ["pickup"]);
  assert.equal(pass.savedMeeting, undefined);
  assert.equal(pass.boardingCode, "6973");
});

await test("F07 hide unmounts private fields while the disk write is running and keeps the receipt", async () => {
  await save();
  const pass = await read();
  const view = await viewOf(PassCard, { pass });
  const hide = button(view, "Скрыть личные данные");
  assert(hide);
  hide.props.onClick();
  const pending = text(view.render());
  assert(pending.includes("Скрываем личные данные"));
  for (const value of ["QA001", "4931", snapshot.driverPhone]) assert(!pending.includes(value));
  await view.settle();
  assert.equal(await read(), null);
  view.props.pass = null;
  assert(text(view.render()).includes("Копия паспорта удалена"));
});

await test("F07 expired card clears while a focus refresh is still waiting on disk", async () => {
  await save();
  const result = await api.readOfflineTrip(id);
  const savedTimer = globalThis.setTimeout;
  const savedClear = globalThis.clearTimeout;
  const realNow = Date.now;
  const timers = new Set();
  const delayed = [];
  let first = true;
  const reader = () => {
    if (first) { first = false; return Promise.resolve(result); }
    return new Promise(resolve => delayed.push(resolve));
  };
  globalThis.setTimeout = callback => { const timer = { callback }; timers.add(timer); return timer; };
  globalThis.clearTimeout = timer => timers.delete(timer);
  try {
    const view = await viewOf(() => useStoredTripData(true, reader, false));
    assert.equal(view.tree.pass.boardingCode, "4931");
    const [deadline] = timers;
    assert(deadline);
    window.dispatchEvent(new Event("focus"));
    await view.settle();
    assert.equal(delayed.length, 1);
    assert(timers.has(deadline));

    Date.now = () => result.expiresAt;
    deadline.callback();
    await view.settle();
    assert.equal(view.tree, null);
    assert.equal(delayed.length, 2);
    for (const resolve of delayed) resolve(result);
    await view.settle();
    assert.equal(view.tree, null);
  } finally {
    Date.now = realNow;
    globalThis.setTimeout = savedTimer;
    globalThis.clearTimeout = savedClear;
  }
});

for (const status of ["guest", "loading", "authed", "online"]) await test("F07 fallback stays closed for " + status, async () => {
  await save();
  if (status === "online") navigator.onLine = true;
  else h.status = status;
  assert(!childPass(await viewOf(Fallback)));
});
for (const event of ["storage", "online"]) await test("F07 visible card rechecks after " + event, async () => {
  await save();
  const view = await viewOf(Fallback);
  assert(childPass(view));
  if (event === "storage") {
    await api.setSession(token(7), "fixture-refresh-B");
    tabChanged();
  } else {
    navigator.onLine = true;
    window.dispatchEvent(new Event("online"));
  }
  await view.settle();
  assert(!childPass(view));
});
const payLabels = { cash: ["Наличными", "Аҡса менән"], sbp: ["Перевод (СБП)", "Күсереү (СБП)"], negotiate: ["По договорённости", "Килешеү буйынса"] };
for (const [method, labels] of Object.entries(payLabels)) for (const [index, lang] of ["ru", "ba"].entries()) await test("METHOD07 " + method + " " + lang, async () => {
  h.lang = lang;
  await save({ ...snapshot, payMethod: method });
  const pass = childPass(await viewOf(Fallback));
  assert.equal(pass.payMethod, method);
  const view = await viewOf(PassCard, { pass });
  assert(text(view.tree).includes(labels[index]));
  assert(text(view.tree).includes("300"));
});
for (const lang of ["ru", "ba"]) await test("METHOD07 missing or unknown method is not interpreted as cash " + lang, async () => {
  h.lang = lang;
  const view = await viewOf(PassCard, { pass: { ...snapshot, payMethod: "future-unknown" } });
  assert(text(view.tree).includes(lang === "ba" ? "Түләү ысулы һаҡланмаған" : "Способ оплаты не сохранён"));
  assert(!text(view.tree).includes(payLabels.cash[lang === "ba" ? 1 : 0]));
});
for (const lang of ["ru", "ba"]) await test("CANCEL08 offline help keeps only 112 " + lang, async () => {
  h.lang = lang;
  await save();
  await api.observeTripPass(owner, id, { status: "cancelled", role: "passenger", cancelled_in_transit: true, cancelled_in_transit_at: new Date().toISOString() }, undefined);
  const fallback = await viewOf(Fallback);
  assert(!childPass(fallback));
  const help = await viewOf(fallback.tree.type, fallback.tree.props);
  assert(text(help.tree).includes(lang === "ba" ? "SOS хәбәре ебәрелмәй" : "сообщение SOS не отправится"));
  assert(all(help.tree).some(node => node.type === "a" && node.props.href === "tel:112"));
  assert(!all(help.tree).some(node => node.type === "a" && node.props.href?.startsWith("/sos")));
  for (const secret of ["QA001", "4931", "QA Car", snapshot.driverPhone]) assert(!text(help.tree).includes(secret));
});
await test("booking auth fallback offers only general help for its own cancellation marker", async () => {
  await save();
  const fallback = await viewOf(Fallback, { helpOnly: true });
  assert.equal(fallback.tree, null, "An active passport is never mounted on /booking");
  assert.equal((await read()).driverPlate, snapshot.driverPlate);

  await api.observeTripPass(owner, id, {
    status: "cancelled", role: "passenger", cancelled_in_transit: true,
    cancelled_in_transit_at: new Date().toISOString(),
  }, undefined);
  const afterRestart = await viewOf(Fallback, { helpOnly: true });
  assert.equal(afterRestart.tree?.props.bookingId, id);
  const help = await viewOf(afterRestart.tree.type, afterRestart.tree.props);
  assert(all(help.tree).some(node => node.type === "a" && node.props.href === "tel:112"));
  assert(!all(help.tree).some(node => node.type === "a" && node.props.href?.startsWith("/sos")));
  for (const secret of [snapshot.driverPlate, snapshot.driverPhone, snapshot.driverCar]) {
    assert(!text(help.tree).includes(secret));
  }
  h.bookingId = id + 1;
  assert.equal((await viewOf(Fallback, { helpOnly: true })).tree, null, "Another booking cannot reuse the marker");
  h.bookingId = id;
  await api.setSession(token(8), "fixture-refresh-B");
  assert.equal((await viewOf(Fallback, { helpOnly: true })).tree, null, "Another owner cannot read the marker");
});

for (const kind of ["expired", "future", "other login", "no token"]) await test("CANCEL08 offline help stays closed for " + kind, async () => {
  await api.observeTripPass(owner, id, { status: "cancelled", role: "passenger", cancelled_in_transit: true, cancelled_in_transit_at: new Date().toISOString() }, undefined);
  if (kind === "expired") await changeRow(row => ({ ...row, cancelledInTransitAt: Date.now() - api.IN_TRANSIT_MARKER_TTL_MS - 1 }));
  if (kind === "future") await changeRow(row => ({ ...row, cancelledInTransitAt: Date.now() + 10000 }));
  if (kind === "other login") await api.setSession(token(7), "fixture-refresh-B");
  if (kind === "no token") await api.setSession(null, null);
  const fallback = await viewOf(Fallback);
  if (fallback.tree) {
    assert.equal(fallback.tree.type, "OfflineTripPass");
    assert.equal(fallback.tree.props.pass, null);
    assert.equal((await viewOf(PassCard, fallback.tree.props)).tree, null);
  }
});

t.done();
