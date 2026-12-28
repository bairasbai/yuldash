import assert from "node:assert/strict";
import { load } from "./fake-react.mjs";

const { isPassengerOrderSnapshot } = await load('export { isPassengerOrderSnapshot } from "./src/api/instant";', [
  [/\/client$/, "export const apiGet=()=>null, apiPost=()=>null, apiCommand=()=>null, getAccountSession=()=>null, isAccountSession=()=>false;"],
]);
import { all, bundleComponent, checker, langMock, mount, ofType } from "./shallow-harness.mjs";

const checks = checker();
const f = () => globalThis.scheduleReadFixture;
const labels = {
  ru: { error: "Не удалось загрузить предзаказы", empty: "Пока предзаказов нет" },
  ba: { error: "Алдан заказдарҙы йөкләп булманы", empty: "Әлегә алдан заказ юҡ" },
};
globalThis.fetch = async () => { throw new Error("Native network forbidden"); };

function hold() {
  let resolve;
  const promise = new Promise(yes => { resolve = yes; });
  return { promise, resolve };
}

const empty = () => ({ scheduled: [], activated: [] });
const sample = { id: 29401, status: "scheduled", role: "passenger", passenger_id: 29401, from_text: "Учебная посадка", to_text: "Учебное прибытие", scheduled_at: "2030-01-01T12:00:00Z", price_estimate: 0 };
const http = (language, status) => new globalThis.scheduledReadErrors[language](status);

function reset(extra = {}) {
  let next = 0;
  globalThis.scheduleReadFixture = {
    generation: "schedule-a", calls: [], intervals: new Map(), timeouts: new Map(),
    scheduled: async () => empty(), recent: async () => [], detail: async () => null, isPassengerOrderSnapshot, ...extra,
  };
  globalThis.window = {
    setTimeout(fn, delay) { f().timeouts.set(++next, { fn, delay }); return next; },
    clearTimeout(id) { f().timeouts.delete(id); },
    setInterval(fn, delay) { f().intervals.set(++next, { fn, delay }); return next; },
    clearInterval(id) { f().intervals.delete(id); },
  };
}

const screens = new Map();
function screen(language) {
  if (!screens.has(language)) screens.set(language, bundleComponent("src/screens/ScheduledOrdersScreen.tsx", {
    mocks: {
      "react-router-dom": "export const useNavigate=()=>()=>{};",
      "/i18n/lang": langMock(language),
      "/api/client": "const f=()=>globalThis.scheduleReadFixture;export class ApiError extends Error{constructor(status){super('Synthetic HTTP');this.status=status;}}" +
        "(globalThis.scheduledReadErrors??={})[" + JSON.stringify(language) + "]=ApiError;" +
        "export const getSessionGeneration=()=>f().generation;export const getAccountSession=()=>({userId:29401,generation:f().generation});",
      "/api/instant": "const f=()=>globalThis.scheduleReadFixture;" +
        "export function fetchScheduled(signal){f().calls.push({kind:'scheduled',signal});return f().scheduled(signal);}" +
        "export function fetchMyOrders(limit,signal,activeFirst){f().calls.push({kind:'recent',limit,signal,activeFirst});return f().recent(signal);}" +
        "export function fetchInstantOrder(id,signal,generation){f().calls.push({kind:'detail',id,signal,generation});return f().detail(id);}" +
        "export function isPassengerOrderSnapshot(...args){return f().isPassengerOrderSnapshot(...args);}" +
        "export function activateScheduled(){throw new Error('Activation not used');}" +
        "export function cancelScheduled(){throw new Error('Cancellation not used');}",
      "/utils/serverTime": "export const serverMs=value=>value?Date.parse(value):NaN;export const serverDate=value=>value?new Date(value):null;",
    },
  }));
  return screens.get(language);
}

async function open(language = "ru") {
  const view = mount(await screen(language));
  view.render();
  await view.settle();
  return view;
}
function error(view) { return ofType(view.tree, "ErrorState")[0]; }
function noOrders(view) { return ofType(view.tree, "EmptyStateCard")[0]; }
const calls = () => f().calls.map(call => call.kind);
function poll() {
  const interval = [...f().intervals.values()][0];
  assert.equal(interval.delay, 30_000);
  interval.fn();
}

for (const language of Object.keys(labels)) {
  await checks.test(language + " primary 404 leaves an error and one deliberate retry", async () => {
    let first = true;
    reset({ scheduled: async () => {
      if (first) {
        first = false;
        throw http(language, 404);
      }
      return empty();
    } });
    const view = await open(language);
    assert.deepEqual(calls(), ["scheduled"]);
    assert.equal(noOrders(view), undefined);
    assert.equal(error(view).props.title, labels[language].error);
    error(view).props.onRetry();
    await view.settle();
    assert.deepEqual(calls(), ["scheduled", "scheduled", "recent"]);
    assert.equal(noOrders(view).props.title, labels[language].empty);
    view.unmount();
  });
}

for (const leg of ["scheduled", "recent"]) {
  await checks.test(leg + " 401 clears the previously visible order without claiming an empty list", async () => {
    reset({ scheduled: async () => ({ scheduled: [sample], activated: [] }) });
    const view = await open();
    assert.equal(ofType(view.tree, "RouteTimeline").length, 1);
    f()[leg] = async () => { throw http("ru", 401); };
    poll();
    await view.settle();
    assert.equal(ofType(view.tree, "RouteTimeline").length, 0);
    assert.equal(noOrders(view), undefined);
    assert.equal(error(view).props.title, labels.ru.error);
    assert.deepEqual(calls(), leg === "scheduled"
      ? ["scheduled", "recent", "scheduled"]
      : ["scheduled", "recent", "scheduled", "recent"]);
    view.unmount();
  });
}

await checks.test("response belonging to an earlier login neither shows cards nor confirms empty", async () => {
  const old = hold();
  reset({ scheduled: () => old.promise });
  const view = await open();
  f().generation = "schedule-b";
  old.resolve({ scheduled: [sample], activated: [] });
  await view.settle();
  assert.deepEqual(calls(), ["scheduled"]);
  assert.equal(ofType(view.tree, "RouteTimeline").length, 0);
  assert.equal(noOrders(view), undefined);
  assert.equal(error(view).props.title, labels.ru.error);
  view.unmount();
});

await checks.test("recent 404 retains valid scheduled rows and labels missing freshness", async () => {
  reset({ scheduled: async () => ({ scheduled: [sample], activated: [] }), recent: async () => { throw http("ru", 404); } });
  const view = await open();
  assert.deepEqual(calls(), ["scheduled", "recent"]);
  assert.equal(ofType(view.tree, "RouteTimeline")[0].props.from, "Учебная посадка");
  assert.equal(noOrders(view), undefined);
  assert.ok(all(view.tree).some(node => node.props?.className === "app-notice"));
  view.unmount();
});

await checks.test("successful empty schedules and recent lists show a confirmed empty state", async () => {
  reset();
  const view = await open();
  assert.deepEqual(calls(), ["scheduled", "recent"]);
  assert.equal(noOrders(view).props.title, labels.ru.empty);
  assert.equal(error(view), undefined);
  assert.equal(f().calls[1].limit, 5);
  assert.equal(f().calls[1].activeFirst, true);
  view.unmount();
});

checks.done();
