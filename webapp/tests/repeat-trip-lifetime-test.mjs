import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const screen = "src/screens/RepeatTripScreen.tsx";
const firstRoute = { from_city: "Учебная Уфа", to_city: "Учебный Баймак", count: 2 };
const otherRoute = { from_city: "Новая точка А", to_city: "Новая точка Б" };
const recentAddress = "Синтетическая недавняя точка";
const serverError = "Синтетический отказ записи";

class FixtureError extends Error {
  constructor(status, message = "Синтетический отказ чтения") {
    super(message);
    this.status = status;
  }
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

const f = "globalThis.__repeatTrip272";
const mocks = {
  "../api/client": [
    "export const ApiError = " + f + ".ApiError;",
    "export const getAccountSession = () => " + f + ".credentials;",
    "export const getSessionGeneration = () => " + f + ".credentials?.generation ?? '';",
    "export const isAccountSession = (owner) => owner.userId === " + f + ".credentials?.userId && owner.generation === " + f + ".credentials.generation;",
  ].join("\n"),
  "../auth/AuthProvider": "export const useAuth = () => " + f + ".auth;",
  "../utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
  "../features": "export const getFeatures = () => ({rides: " + f + ".rides});",
  "../api/discovery": "export const fetchMyRoutes = signal => " + f + ".read('routes', signal);",
  "../api/places": "export const fetchRecentPlaces = signal => " + f + ".read('recent', signal);",
  "../api/requests": "export const createRequest = body => " + f + ".post(body);",
  "react-router-dom": "export const useNavigate = () => " + f + ".navigate;",
};

async function fixture(language, run) {
  const fake = {
    ApiError: FixtureError, rides: true, routes: [], recent: [], writes: [], navigation: [],
    credentials: { generation: "a", userId: 27201 },
    auth: { status: "authed", user: { id: 27201 } },
    read(kind, signal) {
      // Model a response already queued for delivery even as its signal is aborted.
      const call = { ...deferred(), signal, owner: this.credentials };
      this[kind].push(call);
      return call.promise;
    },
    post(body) {
      const call = { ...deferred(), body, owner: this.credentials };
      this.writes.push(call);
      return call.promise;
    },
    navigate(to) { fake.navigation.push(to); },
  };

  const priorShallow = globalThis.__sh;
  const priorFetch = globalThis.fetch;
  globalThis.__repeatTrip272 = fake;
  globalThis.fetch = () => { throw new Error("Unexpected network in the RepeatTrip fixture"); };
  let outer, inner, identity;
  const focus = view => { globalThis.__sh = view.state; return view; };
  function retireInner() {
    if (inner) focus(inner).unmount();
    inner = identity = undefined;
  }
  async function redraw() {
    const node = focus(outer).render();
    if (typeof node?.type !== "function") {
      retireInner();
      return focus(outer).settle(3);
    }
    if (!inner || identity.type !== node.type || identity.key !== node.key) {
      retireInner();
      identity = node;
      inner = mount(node.type, node.props);
    } else {
      inner.props = node.props;
      focus(inner).render();
    }
    return focus(inner).settle(3);
  }
  function close() {
    retireInner();
    if (outer) focus(outer).unmount();
    outer = undefined;
  }

  try {
    const Component = await bundleComponent(screen, { mocks: { ...mocks, "../i18n/lang": langMock(language) } });
    const view = {
      async open() { outer = mount(Component); this.tree = await redraw(); },
      async flush() { this.tree = await redraw(); },
      close,
      action(label = firstRoute.from_city) {
        const action = button(this.tree, label);
        assert.ok(action, label + " should be in the current screen");
        return action.props.onClick;
      },
      details(label) { return button(this.tree, label); },
      retry() {
        const error = ofType(this.tree, "ErrorState")[0];
        assert.equal(typeof error?.props.onRetry, "function");
        return error.props.onRetry;
      },
      back() { ofType(this.tree, "SubHeader")[0].props.onBack(); },
      alerts() { return all(this.tree).filter(node => node.props?.role === "alert").map(text); },
    };
    await view.open();
    await run(fake, view);
  } finally {
    close();
    globalThis.fetch = priorFetch;
    globalThis.__sh = priorShallow;
    delete globalThis.__repeatTrip272;
  }
}

async function ready(fake, view, routes = [firstRoute]) {
  fake.routes.at(-1).resolve(routes);
  await view.flush();
}
async function initialError(fake, view) {
  fake.routes[0].reject(new FixtureError(503));
  await view.flush();
  return view.retry();
}

const c = checker();

await c.test("Два синхронных тапа по разным маршрутам отправляют один прежний POST", () => fixture("ru", async (fake, view) => {
  await ready(fake, view, [firstRoute, otherRoute]);
  void view.action()();
  void view.action(otherRoute.from_city)();
  assert.deepEqual(fake.writes.map(call => call.body), [{ from_city: firstRoute.from_city, to_city: firstRoute.to_city }]);
  await view.flush();
  assert.ok(view.details(otherRoute.from_city).props.disabled);
  fake.writes[0].resolve({ id: 27210 });
  await view.flush();
  assert.deepEqual(fake.navigation, ["/requests/27210/responses"]);
}));

await c.test("Поздний успех после Back не открывает отклики", () => fixture("ru", async (fake, view) => {
  await ready(fake, view);
  void view.action()();
  view.back();
  view.close();
  fake.writes[0].resolve({ id: 27210 });
  await Promise.resolve();
  assert.deepEqual(fake.navigation, [-1]);
}));

await c.test("Обработчик закрытого экрана не отправляет POST", () => fixture("ru", async (fake, view) => {
  await ready(fake, view);
  const oldAction = view.action();
  view.close();
  void oldAction();
  assert.equal(fake.writes.length, 0);
  assert.deepEqual(fake.navigation, []);
}));

await c.test("Смена поколения того же пользователя скрывает маршруты и поглощает позднюю ошибку", () => fixture("ru", async (fake, view) => {
  await ready(fake, view);
  const oldAction = view.action();
  void oldAction();
  fake.credentials = { generation: "b", userId: fake.auth.user.id };
  fake.writes[0].reject(new FixtureError(503, serverError));
  await view.flush();
  assert.doesNotMatch(text(view.tree), new RegExp(serverError));
  assert.equal(view.details(firstRoute.from_city), undefined);
  assert.equal(fake.routes.length, 1);
  assert.equal(fake.recent.length, 0);
  void oldAction();
  assert.equal(fake.writes.length, 1);
  assert.deepEqual(fake.navigation, []);
}));

await c.test("Смена владельца и новое открытие не принимают успех старой команды", () => fixture("ru", async (fake, view) => {
  await ready(fake, view);
  void view.action()();
  view.close();
  fake.credentials = { generation: "b", userId: 27202 };
  fake.auth = { status: "authed", user: { id: 27202 } };
  await view.open();
  await ready(fake, view, [otherRoute]);
  void view.action(otherRoute.from_city)();
  fake.writes[0].resolve({ id: 27210 });
  await view.flush();
  assert.deepEqual(fake.navigation, []);
  assert.deepEqual(fake.writes.map(call => call.owner), [{ generation: "a", userId: 27201 }, { generation: "b", userId: 27202 }]);
  fake.writes[1].resolve({ id: 27211 });
  await view.flush();
  assert.deepEqual(fake.navigation, ["/requests/27211/responses"]);
}));

await c.test("Повтор чтения отменяет старый GET и сохраняет более свежий ответ", () => fixture("ru", async (fake, view) => {
  const retry = await initialError(fake, view);
  void retry();
  void retry();
  assert.equal(fake.routes.length, 3);
  assert.equal(fake.routes[1].signal?.aborted, true);
  await ready(fake, view, [otherRoute]);
  fake.routes[1].resolve([firstRoute]);
  await view.flush();
  assert.ok(view.details(otherRoute.from_city));
  assert.equal(view.details(firstRoute.from_city), undefined);
  assert.equal(fake.recent.length, 0);
}));

await c.test("При новом чтении отменяется и запасной GET, его поздняя ошибка не заменяет список", () => fixture("ru", async (fake, view) => {
  const retry = await initialError(fake, view);
  void retry();
  await ready(fake, view, []);
  assert.equal(fake.recent.length, 1);
  assert.equal(fake.recent[0].signal, fake.routes[1].signal);
  void retry();
  assert.equal(fake.recent[0].signal?.aborted, true);
  await ready(fake, view, [otherRoute]);
  fake.recent[0].reject(new FixtureError(503));
  await view.flush();
  assert.ok(view.details(otherRoute.from_city));
  assert.equal(ofType(view.tree, "ErrorState").length, 0);
}));

await c.test("После ухода поздний 404 исходного GET не запускает запасное чтение", () => fixture("ru", async (fake, view) => {
  view.close();
  assert.equal(fake.routes[0].signal?.aborted, true);
  fake.routes[0].reject(new FixtureError(404));
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(fake.recent.length, 0);
}));

await c.test("Устаревший успех исходного GET не дочитывает чужие недавние точки", () => fixture("ru", async (fake, view) => {
  fake.credentials = { generation: "b", userId: 27202 };
  fake.routes[0].resolve([]);
  await view.flush();
  assert.equal(fake.recent.length, 0);
  assert.equal(fake.routes.length, 1);
}));

await c.test("Пустой список и 404 недавних дают пустой экран после одного запасного GET", () => fixture("ru", async (fake, view) => {
  await ready(fake, view, []);
  fake.recent[0].reject(new FixtureError(404));
  await view.flush();
  assert.equal(fake.recent.length, 1);
  view.action("Создать заявку")();
  assert.deepEqual(fake.navigation, ["/request"]);
  assert.equal(fake.writes.length, 0);
}));

await c.test("Ошибка текущего POST объявляется и освобождает кнопки без автоповтора", () => fixture("ba", async (fake, view) => {
  await ready(fake, view);
  void view.action()();
  fake.writes[0].reject(new FixtureError(503, serverError));
  await view.flush();
  assert.deepEqual(view.alerts(), [serverError]);
  assert.equal(view.details(firstRoute.from_city).props.disabled, false);
  assert.equal(fake.writes.length, 1);
  assert.deepEqual(fake.navigation, []);
  assert.equal(fake.routes.length, 1);
}));

await c.test("404 частых маршрутов открывает недавние точки и форму без POST", () => fixture("ru", async (fake, view) => {
  fake.routes[0].reject(new FixtureError(404));
  await view.flush();
  assert.equal(fake.recent.length, 1);
  fake.recent[0].resolve([{ address: "" }, { address: recentAddress }]);
  await view.flush();
  view.action(recentAddress)();
  assert.deepEqual(fake.navigation, ["/request"]);
  assert.equal(fake.writes.length, 0);
}));

await c.test("503 основного GET даёт ручной Retry, обычный успех открывает отклики", () => fixture("ru", async (fake, view) => {
  const retry = await initialError(fake, view);
  assert.equal(fake.recent.length, 0);
  void retry();
  await ready(fake, view);
  void view.action()();
  fake.writes[0].resolve({ id: 27210 });
  await view.flush();
  assert.deepEqual(fake.navigation, ["/requests/27210/responses"]);
  assert.equal(fake.writes.length, 1);
}));

await c.test("Выключение попуток блокирует даже уже полученный обработчик строки", () => fixture("ru", async (fake, view) => {
  await ready(fake, view);
  const action = view.action();
  fake.rides = false;
  void action();
  assert.equal(fake.writes.length, 0);
  assert.deepEqual(fake.navigation, []);
}));

c.done();
