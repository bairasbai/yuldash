import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const helpers = new URL("../src/utils/repeatRequestRoute.ts", import.meta.url);
const transfer = existsSync(helpers)
  ? await bundleComponent("src/utils/repeatRequestRoute.ts", { exportName: "repeatRequestRoute" })
  : undefined;
const fallback = Object.freeze({ stage: () => undefined, consume: () => undefined });
globalThis.__repeatRequestRouteTest = transfer ?? fallback;

const cabin = { id: 101, ride_id: 909, status: "done", from_city: "Город Один",
  to_city: "Город Два", pickup_stop: "  Остановка А  ", dropoff_stop: "Остановка Б",
  ride_has_stops: true, seats: 3, price: 991, boarding_code: "TEST-DO-NOT-COPY",
  driver_name: "Синтетический водитель", depart_at: "2031-01-02T10:00:00Z" };
const copy = {
  ru: { history: "История", activeEmpty: "Ты пока никуда не едешь", historyEmpty: "В истории пока нет поездок",
    retry: "Повторить", submit: "Найти водителя" },
  ba: { history: "Тарих", activeEmpty: "Әлегә бер ҡайҙа ла бармайһың", historyEmpty: "Тарихта әлегә сәфәрҙәр юҡ",
    retry: "Ҡабатлау", submit: "Йөрөтөүсе табырға" },
};

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

const fixture = () => globalThis.__repeatRequestFixture;
function reset(rows = []) {
  globalThis.__repeatRequestFixture = {
    rows, status: "authed", id: 7, generation: "repeat-owner-A",
    location: { key: "direct", state: null }, routes: [], gets: [], requested: [], tracked: [], refreshed: 0,
    inbox: () => Promise.resolve(fixture().rows),
  };
}

const components = new Map();
function screen(name, language = "ru") {
  const key = name + language;
  if (!components.has(key)) {
    components.set(key, bundleComponent("src/screens/" + name + ".tsx", { real: ["/utils/format", "/utils/useRepeatRequestRoute"], mocks: {
      "/i18n/lang": langMock(language),
      "/auth/AuthProvider": "export const useAuth=()=>({status:globalThis.__repeatRequestFixture.status,user:{id:globalThis.__repeatRequestFixture.id}});",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "react-router-dom": "export const useNavigate=()=> (...args)=>globalThis.__repeatRequestFixture.routes.push(args); export const useLocation=()=>globalThis.__repeatRequestFixture.location;",
      "/api/client": "const f=()=>globalThis.__repeatRequestFixture; export class ApiError extends Error {}; export const getSessionGeneration=()=>f().generation; export const getAccountSession=()=>f().status==='authed'?{generation:f().generation,userId:f().id}:null; export const isAccountSession=o=>o?.generation===f().generation&&o?.userId===f().id&&f().status==='authed';",
      "/utils/repeatRequestRoute": "export const repeatRequestRoute=globalThis.__repeatRequestRouteTest;",
      "./repeatRequestRoute": "export const repeatRequestRoute=globalThis.__repeatRequestRouteTest;",
      "./sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/api/bookings": "export const fetchMyBookings=(signal)=>{const f=globalThis.__repeatRequestFixture;f.gets.push(signal);return f.inbox()};",
      "/api/driver": "export const fetchDriverRides=async()=>[];",
      "/booking/OwnBookingsProvider": "export const useRefreshOwnBookings=()=>()=>globalThis.__repeatRequestFixture.refreshed++;",
      "/components/PartnerAd": "export default 'PartnerAdCard'; export const usePartnerAds=()=>[];",
      "/features": "export const getFeatures=()=>({ready:true,rides:true});export const useFeatures=getFeatures;",
      "/featureRules": "export const isRideCategoryOpen=()=>true;",
      "/api/requests": "export const createRequest=async body=>{globalThis.__repeatRequestFixture.requested.push(body);return {id:31}};",
      "/analytics": "export const track=(...args)=>globalThis.__repeatRequestFixture.tracked.push(args);",
    } }));
  }
  return components.get(key);
}

const cities = view => ofType(view.tree, "CityField");
const labels = view => cities(view).map(({ props }) => props.value);
const card = view => all(view.tree).find(node => node.props?.booking);
const cancel = view => ofType(view.tree, "PassengerCancellation")[0].props.onChanged;
async function show(name, language) {
  const view = mount(await screen(name, language));
  await view.settle();
  return view;
}
async function history(language = "ru") {
  const view = await show("MyRidesScreen", language);
  button(view.tree, copy[language].history).props.onClick();
  await view.settle();
  return view;
}

async function openRepeated(row, language = "ru") {
  reset([row]);
  const list = await history(language);
  try {
    card(list).props.onPrimary();
    const [[target, options]] = fixture().routes;
    assert.equal(target, "/request");
    fixture().location = { key: "repeat", state: options?.state };
    return { options, form: await show("CreateRequestScreen", language), list };
  } catch (error) {
    list.unmount();
    throw error;
  }
}

for (const language of ["ru", "ba"]) {
  await checks.test(language + " пустая история отличается от пустых активных поездок", async () => {
    reset();
    const view = await show("MyRidesScreen", language);
    try {
      assert(text(view.tree).includes(copy[language].activeEmpty));
      button(view.tree, copy[language].history).props.onClick();
      await view.settle();
      assert(text(view.tree).includes(copy[language].historyEmpty));
      assert(!text(view.tree).includes(copy[language].activeEmpty));
    } finally { view.unmount(); }
  });

  await checks.test(language + " повтор передает две остановки и маркер, затем отправка только вручную", async () => {
    const { options, form, list } = await openRepeated(cabin, language);
    try {
      assert.deepEqual(labels(form), ["Остановка А", "Остановка Б"]);
      assert.deepEqual(Object.keys(options.state), ["repeatRequestMarker"]);
      assert.equal(typeof options.state.repeatRequestMarker, "string");
      assert(options.state.repeatRequestMarker.length > 10);
      assert.deepEqual(cities(form).map(node => node.props.suggestionsEnabled), [false, false]);
      assert.deepEqual(fixture().requested, []);
      assert.deepEqual(fixture().tracked, []);
      await button(form.tree, copy[language].submit).props.onClick();
      assert.deepEqual(fixture().requested, [{
        from_city: "Остановка А", to_city: "Остановка Б", desired_at: null, seats: 1, max_price: null,
        category: "regular", only_trusted: false, comment: "", baggage: false, child_seat: false,
        pets: false, women_only: false, non_smoking: false, air_conditioner: false,
      }]);
      assert.deepEqual(fixture().tracked, [["create_request", { category: "regular" }]]);
    } finally { form.unmount(); list.unmount(); }
  });
}

for (const [name, fields, expected] of [
  ["явные концы", { pickup_stop: "", dropoff_stop: "" }, ["Город Один", "Город Два"]],
  ["неуказанная посадка", { pickup_stop: null }, ["", "Остановка Б"]],
  ["неуказанная высадка старого ответа", { dropoff_stop: undefined, ride_has_stops: undefined }, ["Остановка А", ""]],
  ["поездка без остановок", { pickup_stop: null, dropoff_stop: undefined, ride_has_stops: false }, ["Город Один", "Город Два"]],
  ["известное название при несовместимом флаге", { pickup_stop: "Остановка А", dropoff_stop: "", ride_has_stops: false }, ["Остановка А", "Город Два"]],
]) {
  await checks.test(name, async () => {
    const { form, list } = await openRepeated({ ...cabin, ...fields });
    try {
      assert.deepEqual(labels(form), expected);
      assert.deepEqual(fixture().requested, []);
    } finally { form.unmount(); list.unmount(); }
  });
}

await checks.test("повтор не перехватывает ручное редактирование и одна и та же запись истории не повторяет подстановку", async () => {
  const { form, list } = await openRepeated(cabin);
  try {
    assert.deepEqual(labels(form), ["Остановка А", "Остановка Б"]);
    cities(form)[0].props.onChange("Новый город");
    await form.settle();
    assert.deepEqual(labels(form), ["Новый город", "Остановка Б"]);
    assert.deepEqual(cities(form).map(node => node.props.suggestionsEnabled), [true, false]);
    const reopened = await show("CreateRequestScreen");
    try { assert.deepEqual(labels(reopened), ["", ""]); } finally { reopened.unmount(); }
    assert.deepEqual(fixture().requested, []);
  } finally { form.unmount(); list.unmount(); }
});

await checks.test("маркеры не передают маршрут в чужой аккаунт и обычная форма пустая", async () => {
  reset([cabin]);
  const list = await history();
  try {
    card(list).props.onPrimary();
    const state = fixture().routes[0][1]?.state;
    assert.ok(state?.repeatRequestMarker);
    const direct = await show("CreateRequestScreen");
    try { assert.deepEqual(labels(direct), ["", ""]); } finally { direct.unmount(); }
    fixture().location = { key: "other", state };
    fixture().generation = "repeat-owner-B";
    fixture().id = 8;
    const other = await show("CreateRequestScreen");
    try { assert.deepEqual(labels(other), ["", ""]); } finally { other.unmount(); }
    assert.deepEqual(fixture().requested, []);
  } finally { list.unmount(); }
});

await checks.test("прямой повтор чтения уступает более свежему чтению после отмены", async () => {
  reset();
  const first = deferred(), retry = deferred(), latest = deferred();
  const queue = [first, retry, latest];
  fixture().inbox = () => queue.shift().promise;
  const view = await show("MyRidesScreen");
  try {
    first.reject(new Error("synthetic initial read failed"));
    await view.settle();
    button(view.tree, copy.ru.retry).props.onClick();
    cancel(view)();
    assert.equal(fixture().gets.length, 3);
    assert.equal(fixture().gets[1]?.aborted, true);
    assert.equal(fixture().refreshed, 1);
    latest.resolve([{ ...cabin, id: 102, status: "confirmed" }]);
    await view.settle();
    retry.resolve([{ ...cabin, status: "confirmed" }]);
    await view.settle();
    assert.equal(card(view)?.props.booking.id, 102);
  } finally { view.unmount(); }
});

await checks.test("смена подтвержденного пассажира скрывает историю и блокирует сохраненный callback старой карточки", async () => {
  reset([cabin]);
  const view = await history();
  try {
    const repeat = card(view).props.onPrimary;
    const next = deferred();
    fixture().inbox = () => next.promise;
    fixture().generation = "repeat-owner-B";
    fixture().id = 8;
    view.render();
    repeat();
    assert.equal(card(view), undefined);
    assert.equal(fixture().routes.length, 0);
    assert.equal(fixture().gets.length, 2);
    next.resolve([]);
    await view.settle();
  } finally { view.unmount(); }
});

await checks.test("обычный вход в форму сохраняет пустые поля и не отправляет запрос", async () => {
  reset();
  const form = await show("CreateRequestScreen");
  try {
    assert.deepEqual(labels(form), ["", ""]);
    assert.deepEqual(fixture().requested, []);
  } finally { form.unmount(); }
});

await checks.test("устаревшая кнопка отправки не переносит заполненный маршрут другому пассажиру", async () => {
  const { form, list } = await openRepeated(cabin);
  try {
    const submit = button(form.tree, copy.ru.submit).props.onClick;
    fixture().generation = "repeat-owner-B";
    fixture().id = 8;
    await submit();
    form.render();
    await form.settle();
    assert.deepEqual(labels(form), ["", ""]);
    assert.deepEqual(fixture().requested, []);
    assert.deepEqual(fixture().tracked, []);
  } finally { form.unmount(); list.unmount(); }
});

await checks.test("гость видит обычную пустую вкладку и открывает форму без маркера", async () => {
  reset([cabin]);
  fixture().status = "guest";
  const view = await show("MyRidesScreen");
  try {
    assert(text(view.tree).includes(copy.ru.activeEmpty));
    button(view.tree, "Создать заявку").props.onClick();
    assert.deepEqual(fixture().routes, [["/request"]]);
    assert.deepEqual(fixture().gets, []);
  } finally { view.unmount(); }
});

await checks.test("настоящее поле города не ищет подставленное имя, но ищет после ручного изменения", async () => {
  const previousWindow = globalThis.window;
  const timers = new Map();
  const searches = [];
  let id = 0;
  globalThis.window = {
    setTimeout(callback) { const handle = ++id; timers.set(handle, callback); return handle; },
    clearTimeout(handle) { timers.delete(handle); },
  };
  globalThis.__repeatRequestCitySearches = searches;
  let view;
  try {
    const City = await bundleComponent("src/components/CityField.tsx", { mocks: {
      "/i18n/lang": langMock(),
      "/api/geo": "export const searchSettlements=async(q,n)=>{globalThis.__repeatRequestCitySearches.push([q,n]);return [];};",
    } });
    view = mount(City, { label: "Откуда", value: "Остановка А", onChange() {}, suggestionsEnabled: false });
    await view.settle();
    assert.equal(timers.size, 0);
    assert.deepEqual(searches, []);
    view.props = { ...view.props, value: "Новый город", suggestionsEnabled: true };
    view.render();
    assert.equal(timers.size, 1);
    const [[handle, search]] = timers;
    timers.delete(handle);
    search();
    await view.settle();
    assert.deepEqual(searches, [["Новый город", 8]]);
  } finally {
    view?.unmount();
    globalThis.window = previousWindow;
    delete globalThis.__repeatRequestCitySearches;
  }
});


delete globalThis.__repeatRequestRouteTest;
delete globalThis.__repeatRequestFixture;
checks.done();
