import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const cases = checker();
const fix = () => globalThis.myRequestReadTest;
const appLabels = {
  ru: { partial: "Повторить поиск", retry: "Повторить", edit: "Редактировать" },
  ba: { partial: "Эҙләүҙе ҡабатлау", retry: "Ҡабатлау", edit: "Үҙгәртеү" },
};
globalThis.fetch = async () => { throw new Error("Native network forbidden"); };

function hold() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const row = (id, from = "Учебная точка") => ({ id, status: "active", from_city: from, to_city: "Учебное прибытие", seats: 1, desired_at: null, max_price: null });
const ride = (id) => ({ id, from_city: "Начало", to_city: "Конец" });

function reset(extra = {}) {
  globalThis.myRequestReadTest = {
    generation: "test-a", listCalls: [], matchCalls: [], routes: [],
    list: async () => [row(31)], matches: async () => ({ items: [], partial: false }),
    ...extra,
  };
}

const screens = new Map();
function screen(language) {
  if (!screens.has(language)) screens.set(language, bundleComponent("src/screens/MyRequestsScreen.tsx", {
    mocks: {
      "react-router-dom": "export const useNavigate=()=>path=>globalThis.myRequestReadTest.routes.push(path);",
      "/i18n/lang": langMock(language),
      "/api/client": "export const getSessionGeneration=()=>globalThis.myRequestReadTest.generation;",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/api/requests": "const f=()=>globalThis.myRequestReadTest;" +
        "export function fetchMyRequests(signal){const data=f();data.listCalls.push(signal);return data.list(signal);}" +
        "export function fetchMatchRides(id,signal){const data=f();data.matchCalls.push({id,signal});return data.matches(id,signal);}" +
        "export function cancelRequest(){throw new Error('Write path not used');}",
    },
  }));
  return screens.get(language);
}

function render(view) { globalThis.__sh = view.state; return view.render(); }
async function settle(view) { globalThis.__sh = view.state; await view.settle(); }
async function open(language = "ru") {
  const view = mount(await screen(language));
  render(view);
  await settle(view);
  return view;
}

async function matches(view) {
  const node = all(view.tree).find(n => typeof n.type === "function" && n.type.name === "MatchingRidesSection");
  assert.ok(node, "matching section is rendered inside the current request");
  const child = mount(node.type, node.props);
  render(child);
  await settle(child);
  return child;
}

await cases.test("manual retry of the request list is aborted on leave", async () => {
  const later = hold();
  let first = true;
  reset({ list: () => {
    if (first) {
      first = false;
      return Promise.reject(new Error("Synthetic unavailable"));
    }
    return later.promise;
  } });
  const view = await open();
  const retry = ofType(view.tree, "ErrorState")[0].props.onRetry;
  retry();
  await settle(view);
  assert.equal(fix().listCalls.length, 2);
  const signal = fix().listCalls[1];
  view.unmount();
  assert.equal(signal?.aborted, true);
  later.resolve([row(31)]);
});

await cases.test("retained list Retry is ignored after the successful response", async () => {
  let count = 0;
  reset({ list: async () => {
    if (++count === 1) throw new Error("Synthetic unavailable");
    return [row(31)];
  } });
  const view = await open();
  const old = ofType(view.tree, "ErrorState")[0].props.onRetry;
  old();
  await settle(view);
  old();
  await settle(view);
  assert.equal(fix().listCalls.length, 2);
  assert.match(text(view.tree), /Учебная точка/);
  view.unmount();
});

await cases.test("manual matching retry does not publish upon a different request", async () => {
  const prior = hold();
  let run = 0;
  reset({ matches: async id => {
    if (id === 32) return { items: [ride(32)], partial: false };
    if (++run === 1) throw new Error("Synthetic unavailable");
    return prior.promise;
  } });
  const list = await open("ba");
  const section = await matches(list);
  const retry = button(section.tree, appLabels.ba.retry).props.onClick;
  retry();
  await settle(section);
  const oldSignal = fix().matchCalls[1].signal;
  section.props = { requestId: 32 };
  render(section);
  await settle(section);
  prior.resolve({ items: [ride(31)], partial: false });
  await settle(section);
  assert.equal(oldSignal?.aborted, true);
  assert.deepEqual(ofType(section.tree, "RideCard").map(node => node.props.ride.id), [32]);
  section.unmount();
  list.unmount();
});

for (const [language, empty] of [["ru", true], ["ba", false]]) {
  await cases.test(language + " partial matching offers an explicit retry and keeps exact empty states", async () => {
    let hit = 0;
    reset({ matches: async () => ++hit === 1
      ? { items: empty ? [] : [ride(301)], partial: true }
      : { items: empty ? [] : [ride(302)], partial: false } });
    const list = await open(language);
    const section = await matches(list);
    assert.equal(ofType(section.tree, "PartialFeedNotice")[0].props.empty, empty);
    assert.equal(ofType(section.tree, "RideCard").length, empty ? 0 : 1);
    const retry = button(section.tree, appLabels[language].partial);
    assert.ok(retry);
    retry.props.onClick();
    await settle(section);
    assert.equal(fix().matchCalls.length, 2);
    assert.equal(ofType(section.tree, "PartialFeedNotice").length, 0);
    retry.props.onClick();
    await settle(section);
    assert.equal(fix().matchCalls.length, 2);
    assert.equal(ofType(section.tree, "RideCard").length, empty ? 0 : 1);
    if (!empty) {
      const action = all(section.tree).find(node => node.type === "button" && node.props.className === "ride-card-btn");
      action.props.onClick();
      await settle(section);
      assert.equal(ofType(section.tree, "RideSheet")[0].props.ride.id, 302);
    }
    section.unmount();
    list.unmount();
  });
}

await cases.test("a new opening after the matching request was edited can read the same ID again", async () => {
  reset({ matches: async () => ({ items: [ride(301)], partial: false }) });
  let list = await open();
  let section = await matches(list);
  assert.equal(ofType(section.tree, "RideCard")[0].props.ride.id, 301);
  globalThis.__sh = list.state;
  button(list.tree, appLabels.ru.edit).props.onClick();
  assert.deepEqual(fix().routes, ["/requests/31/edit"]);
  section.unmount();
  list.unmount();
  fix().list = async () => [row(31, "Обновлённое начало")];
  fix().matches = async () => ({ items: [ride(302)], partial: false });
  list = await open();
  section = await matches(list);
  assert.match(text(list.tree), /Обновлённое начало/);
  assert.equal(ofType(section.tree, "RideCard")[0].props.ride.id, 302);
  assert.deepEqual(fix().matchCalls.map(call => call.id), [31, 31]);
  section.unmount();
  list.unmount();
});

await cases.test("a changed account aborts the previous list and exposes only the latest rows", async () => {
  const old = hold();
  reset({ list: () => fix().generation === "test-a" ? old.promise : Promise.resolve([row(42, "Текущий аккаунт")]) });
  const view = await open();
  assert.equal(fix().listCalls.length, 1);
  const signal = fix().listCalls[0];
  fix().generation = "test-b";
  render(view);
  await settle(view);
  old.resolve([row(31, "Предыдущий аккаунт")]);
  await settle(view);
  assert.equal(signal.aborted, true);
  assert.equal(fix().listCalls.length, 2);
  assert.match(text(view.tree), /Текущий аккаунт/);
  assert.doesNotMatch(text(view.tree), /Предыдущий аккаунт/);
  view.unmount();
});

cases.done();
