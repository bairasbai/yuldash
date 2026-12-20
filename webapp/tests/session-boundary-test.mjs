// Run the production HTTP and refresh code; no request reaches a real network.
import assert from 'node:assert/strict';
import { IDBFactory } from 'fake-indexeddb';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';
import { all, bundleComponent, button, langMock, mount, text } from './shallow-harness.mjs';

const bundle = await build({
  stdin: { contents: "export * from './src/api/client'; export { refreshSession } from './src/api/auth';",
    resolveDir: fileURLToPath(new URL('../', import.meta.url)), loader: 'ts' },
  bundle: true, write: false, platform: 'node', format: 'esm',
  define: { 'import.meta.env': '{}' },
});
let serial = 0;
let failed = 0;
const response = (status, body = {}) => new Response(JSON.stringify(body), { status });
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
}
async function environment() {
  globalThis.indexedDB = new IDBFactory();
  const storage = new Map();
  globalThis.localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: key => storage.delete(key),
  };
  // A fresh module per case also isolates the single-flight refresh state.
  const source = bundle.outputFiles[0].text + `\n// case ${serial++}`;
  const api = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
  globalThis.fetch = async () => { throw new Error('Unexpected fetch; no network is allowed'); };
  api.setRefreshHandler(api.refreshSession);
  return api;
}
async function check(name, run) {
  try { await run(await environment()); console.log(`PASS ${name}`); }
  catch (error) { failed++; console.error(`FAIL ${name}\n${error.stack}`); }
}
async function switchToB(api) {
  await api.setSession(null, null);
  await api.setSession('B', 'refresh-B');
}

await check('old unauthorized response cannot clear the new account', async api => {
  const pending = deferred();
  globalThis.fetch = () => pending.promise;
  api.setRefreshHandler(null);
  await api.setSession('A', 'refresh-A');
  const result = api.apiGet('/private').then(value => ({ value }), error => ({ error }));
  await switchToB(api);
  pending.resolve(response(401));
  await result;
  assert.equal(api.getToken(), 'B');
  assert.equal(api.getRefreshToken(), 'refresh-B');
});

await check('old refresh success cannot replace a new account', async api => {
  const pending = deferred();
  globalThis.fetch = () => pending.promise;
  await api.setSession('A', 'refresh-A');
  const result = api.refreshSession();
  await switchToB(api);
  pending.resolve(response(200, { access_token: 'A-new', refresh_token: 'refresh-A-new' }));
  assert.equal(await result, false);
  assert.equal(api.getToken(), 'B');
  assert.equal(api.getRefreshToken(), 'refresh-B');
});

await check('old mutation is never replayed with the new accounts credentials', async api => {
  const pending = deferred();
  const calls = [];
  globalThis.fetch = (url, init) => {
    calls.push({ path: new URL(url).pathname, auth: init.headers.Authorization, body: init.body });
    if (calls.length === 1) return pending.promise;
    return Promise.resolve(response(200, url.endsWith('/auth/refresh')
      ? { access_token: 'B-new', refresh_token: 'refresh-B-new' } : { ok: true }));
  };
  await api.setSession('A', 'refresh-A');
  const result = api.apiPost('/me/delete', {}).then(value => ({ value }), error => ({ error }));
  await switchToB(api);
  pending.resolve(response(401));
  await result;
  assert.deepEqual(calls.map(call => [call.path, call.auth]), [['/me/delete', 'Bearer A']]);
  assert.equal(api.getToken(), 'B');
});

await check('old protected success is rejected after account change', async api => {
  const pending = deferred();
  globalThis.fetch = () => pending.promise;
  await api.setSession('A', 'refresh-A');
  const result = api.apiGet('/trusted-contacts').then(value => ({ value }), error => ({ error }));
  await switchToB(api);
  pending.resolve(response(200, { private: 'account-A' }));
  assert.ok((await result).error, 'Private result of account A escaped to a new session');
});

await check('session boundary is checked after asynchronous JSON decoding', async api => {
  const readingBody = deferred();
  const body = deferred();
  globalThis.fetch = async () => ({ status: 200, ok: true,
    json: () => { readingBody.resolve(); return body.promise; } });
  await api.setSession('A', 'refresh-A');
  const result = api.apiGet('/private').then(value => ({ value }), error => ({ error }));
  await readingBody.promise;
  await switchToB(api);
  body.resolve({ private: 'account-A' });
  assert.ok((await result).error, 'Account changed while the old body was being decoded');
});

await check('old failed unauthenticated refresh cannot clear the new session', async api => {
  const pending = deferred();
  globalThis.fetch = () => pending.promise;
  await api.setSession('A', 'refresh-A');
  const result = api.refreshSession();
  await switchToB(api);
  pending.resolve(response(401));
  assert.equal(await result, false);
  assert.equal(api.getToken(), 'B');
  assert.equal(api.getRefreshToken(), 'refresh-B');
});

await check('auth false failure cannot log out an existing session', async api => {
  globalThis.fetch = async () => response(401);
  await api.setSession('B', 'refresh-B');
  await api.apiPost('/auth/verify', { code: 'invalid' }, { auth: false }).catch(() => {});
  assert.equal(api.getToken(), 'B');
  assert.equal(api.getRefreshToken(), 'refresh-B');
});

await check('ordinary refresh still rotates tokens and retries its request', async api => {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ path: new URL(url).pathname, auth: init.headers.Authorization });
    if (url.endsWith('/auth/refresh')) return response(200, { access_token: 'A-new', refresh_token: 'refresh-A-new' });
    return init.headers.Authorization === 'Bearer A' ? response(401) : response(200, { ok: true });
  };
  await api.setSession('A', 'refresh-A');
  assert.deepEqual(await api.apiGet('/private'), { ok: true });
  assert.equal(api.getToken(), 'A-new');
  assert.equal(api.getRefreshToken(), 'refresh-A-new');
  assert.deepEqual(calls.map(call => call.path), ['/private', '/auth/refresh', '/private']);
});

await check('parallel unauthorized requests share one refresh', async api => {
  let refreshes = 0;
  let oldRequests = 0;
  const refreshResponse = deferred();
  const refreshStarted = deferred();
  globalThis.fetch = async (url, init) => {
    if (url.endsWith('/auth/refresh')) {
      refreshes++;
      refreshStarted.resolve();
      return refreshResponse.promise;
    }
    if (init.headers.Authorization === 'Bearer A') { oldRequests++; return response(401); }
    return response(200, { ok: true });
  };
  await api.setSession('A', 'refresh-A');
  const first = api.apiGet('/first');
  const second = api.apiGet('/second');
  await refreshStarted.promise;
  // Drain promise continuations so both 401 handlers observe the same in-flight refresh.
  await Promise.resolve(); await Promise.resolve();
  refreshResponse.resolve(response(200, { access_token: 'A-new', refresh_token: 'refresh-A-new' }));
  assert.deepEqual(await Promise.all([first, second]), [{ ok: true }, { ok: true }]);
  assert.equal(oldRequests, 2);
  assert.equal(refreshes, 1);
});

await check('late parallel 401 uses the already rotated token without another refresh', async api => {
  const late401 = deferred();
  let refreshes = 0;
  globalThis.fetch = async (url, init) => {
    if (url.endsWith('/auth/refresh')) {
      refreshes++;
      return response(200, { access_token: 'A-new', refresh_token: 'refresh-A-new' });
    }
    if (url.endsWith('/slow') && init.headers.Authorization === 'Bearer A') return late401.promise;
    return init.headers.Authorization === 'Bearer A' ? response(401) : response(200, { ok: true });
  };
  await api.setSession('A', 'refresh-A');
  const slow = api.apiGet('/slow');
  assert.deepEqual(await api.apiGet('/fast'), { ok: true });
  late401.resolve(response(401));
  assert.deepEqual(await slow, { ok: true });
  assert.equal(refreshes, 1);
  assert.equal(api.getToken(), 'A-new');
});

await check('old refresh finishing cannot replace or clear a new sessions in-flight refresh', async api => {
  const responseA = deferred();
  const responseB = deferred();
  const startedA = deferred();
  const startedB = deferred();
  const refreshTokens = [];
  globalThis.fetch = async (url, init) => {
    if (url.endsWith('/auth/refresh')) {
      const token = JSON.parse(init.body).refresh_token;
      refreshTokens.push(token);
      if (token === 'refresh-A') { startedA.resolve(); return responseA.promise; }
      if (token === 'refresh-B') { startedB.resolve(); return responseB.promise; }
      throw new Error('Unexpected refresh token');
    }
    return init.headers.Authorization === 'Bearer B-new' ? response(200, { ok: true }) : response(401);
  };
  await api.setSession('A', 'refresh-A');
  const old = api.apiGet('/old').then(value => ({ value }), error => ({ error }));
  await startedA.promise;
  await switchToB(api);
  const firstB = api.apiGet('/new');
  await startedB.promise;
  responseA.resolve(response(200, { access_token: 'A-new', refresh_token: 'refresh-A-new' }));
  assert.ok((await old).error);
  assert.equal(api.getToken(), 'B');
  // A's finally handler must not erase B's flight: this third request should join it.
  const secondB = api.apiGet('/also-new');
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  responseB.resolve(response(200, { access_token: 'B-new', refresh_token: 'refresh-B-new' }));
  assert.deepEqual(await Promise.all([firstB, secondB]), [{ ok: true }, { ok: true }]);
  assert.deepEqual(refreshTokens, ['refresh-A', 'refresh-B']);
  assert.equal(api.getToken(), 'B-new');
});

await check('durable account changes invalidate an old request even if token is reused', async api => {
  const pending = deferred();
  globalThis.fetch = () => pending.promise;
  await api.setSession('A', 'refresh-A');
  const old = api.apiGet('/old').then(value => ({ value }), error => ({ error }));
  await api.setSession(null, null);
  await api.setSession('A', 'refresh-A');
  pending.resolve(response(200, { private: 'old-session' }));
  assert.ok((await old).error, 'Token equality is not sufficient after logout and re-login');
  assert.equal(api.getToken(), 'A');
});

// Действующие компоненты читают данные только через управляемые заглушки.
class ReadUiApiError extends Error {
  constructor(status) {
    super("fixture read failed");
    this.status = status;
  }
}

function readUiState() {
  const current = {
    generation: `ui-${serial}`,
    ApiError: ReadUiApiError,
    invite: [],
    issue: [],
    history: [],
    conversations: [],
  };
  globalThis.__neonReadUi = current;
  return current;
}

const readUiClient = `
export const ApiError = globalThis.__neonReadUi.ApiError;
export const getSessionGeneration = () => globalThis.__neonReadUi.generation;
`;
const readUiSubscription = "export const subscribeSessionChanges = () => () => {};";

async function inviteView() {
  const ui = readUiState();
  const Invite = await bundleComponent("src/components/InviteCircle.tsx", {
    mocks: {
      "/i18n/lang": langMock(),
      "/api/client": readUiClient,
      "/utils/sessionCredentials": readUiSubscription,
      "/api/trust": `
        const request = (key, args) => new Promise((resolve, reject) => {
          globalThis.__neonReadUi[key].push({ args, resolve, reject });
        });
        export const fetchMyInvites = (...args) => request("invite", args);
        export const createInvite = (...args) => request("issue", args);
        export const redeemInvite = () => { throw new Error("unexpected redeem"); };
      `,
    },
  });
  return { ui, view: mountReadUi(Invite, { canInvite: true }) };
}

function mountReadUi(Component, props) {
  const root = mount(Component, props);
  const node = root.render();
  if (typeof node.type !== "function") return root;
  root.unmount();
  const child = mount(node.type, node.props);
  child.render();
  return child;
}

const invite = (code) => ({ code, uses_left: 1 });

await check("invites distinguish read failure from an empty result and allow retry", async () => {
  const { ui, view } = await inviteView();
  try {
    ui.invite[0].reject(new ReadUiApiError(503));
    await view.settle();
    assert.ok(all(view.tree).some((node) => node.props?.role === "alert" && text(node).includes("Не получилось загрузить приглашения")));
    assert.doesNotMatch(text(view.tree), /Кодов приглашения пока нет/);
    button(view.tree, "Повторить").props.onClick();
    await view.settle();
    assert.equal(ui.invite.length, 2);
    ui.invite[1].resolve([]);
    await view.settle();
    assert.match(text(view.tree), /Кодов приглашения пока нет/);
    assert.doesNotMatch(text(view.tree), /Не получилось загрузить приглашения/);
  } finally { view.unmount(); }
});

await check("an invite issued during a list read survives its older reply", async () => {
  const { ui, view } = await inviteView();
  try {
    button(view.tree, "Создать код приглашения").props.onClick();
    ui.issue[0].resolve(invite("FIXTURE-A"));
    await view.settle();
    ui.invite[0].resolve([]);
    await view.settle();
    assert.match(text(view.tree), /FIXTURE-A/);
  } finally { view.unmount(); }
});

await check("a fresh invite list removes an old code absent from the server", async () => {
  const { ui, view } = await inviteView();
  try {
    button(view.tree, "Создать код приглашения").props.onClick();
    ui.issue[0].resolve(invite("OLD-FIXTURE"));
    ui.invite[0].reject(new ReadUiApiError(503));
    await view.settle();
    assert.match(text(view.tree), /OLD-FIXTURE/);

    button(view.tree, "Повторить").props.onClick();
    await view.settle();
    ui.invite[1].resolve([]);
    await view.settle();
    assert.doesNotMatch(text(view.tree), /OLD-FIXTURE/);
    assert.match(text(view.tree), /Кодов приглашения пока нет/);
  } finally { view.unmount(); }
});

await check("a late issuance response preserves the newer server quota for the same code", async () => {
  const { ui, view } = await inviteView();
  try {
    button(view.tree, "Создать код приглашения").props.onClick();
    ui.invite[0].resolve([{ code: "EXISTING-FIXTURE", uses_left: 0 }]);
    await view.settle();
    assert.match(text(view.tree), /Код израсходован/);
    ui.issue[0].resolve(invite("EXISTING-FIXTURE"));
    await view.settle();
    assert.match(text(view.tree), /Код израсходован/);
    assert.equal(all(view.tree).filter((node) => node.props?.className === "list-row").length, 1);
  } finally { view.unmount(); }
});

await check("late invite list and issuance cannot populate another login", async () => {
  const { ui, view } = await inviteView();
  try {
    button(view.tree, "Создать код приглашения").props.onClick();
    ui.generation = "different-owner";
    ui.invite[0].resolve([invite("PREVIOUS-LIST")]);
    ui.issue[0].resolve(invite("PREVIOUS-ISSUE"));
    await view.settle();
    assert.doesNotMatch(text(view.tree), /PREVIOUS-LIST|PREVIOUS-ISSUE/);
  } finally { view.unmount(); }
});

await check("double clicks before rerender cannot issue duplicate codes", async () => {
  const { ui, view } = await inviteView();
  try {
    const create = button(view.tree, "Создать код приглашения").props.onClick;
    create();
    create();
    assert.equal(ui.issue.length, 1);
    ui.issue[0].resolve(invite("ONE-FIXTURE"));
    ui.invite[0].resolve([]);
    await view.settle();
    assert.match(text(view.tree), /ONE-FIXTURE/);
  } finally { view.unmount(); }
});

async function chatView() {
  const ui = readUiState();
  const Card = await bundleComponent("src/components/TripChatCard.tsx", {
    real: ["/utils/tripChat.js"],
    mocks: {
      "/i18n/lang": langMock(),
      "/api/client": readUiClient,
      "/utils/sessionCredentials": readUiSubscription,
      "/utils/useVisibleInterval": "export const useVisibleInterval = (_, refresh) => { globalThis.__neonReadUi.poll = refresh; };",
      "/api/chat": `
        const request = (key, args) => new Promise((resolve, reject) => {
          globalThis.__neonReadUi[key].push({ args, resolve, reject });
        });
        export const IMG_PREFIX = "[img]";
        export const fetchMessages = (...args) => request("history", args);
        export const fetchConversations = (...args) => request("conversations", args);
      `,
    },
  });
  const opened = [];
  const view = mountReadUi(Card, { bookingId: 17, myId: 1, onOpen: () => opened.push(17) });
  return { ui, view, opened };
}

const msg = (id, body) => ({ id, sender_id: 2, text: body });
await check("chat history failure hides the old preview and count but keeps the entry", async () => {
  const { ui, view, opened } = await chatView();
  try {
    ui.history[0].resolve([msg(1, "предыдущее превью")]);
    ui.conversations[0].resolve([{ booking_id: 17, unread: 9 }]);
    await view.settle();
    assert.match(text(view.tree), /предыдущее превью/);
    ui.poll();
    ui.history[1].reject(new ReadUiApiError(503));
    ui.conversations[1].resolve([{ booking_id: 17, unread: 9 }]);
    await view.settle();
    assert.match(text(view.tree), /Не удалось загрузить чат/);
    assert.doesNotMatch(text(view.tree), /предыдущее превью/);
    assert.equal(all(view.tree).some((node) => node.props?.className === "tchat__badge"), false);
    button(view.tree, "Написать").props.onClick();
    assert.deepEqual(opened, [17]);
  } finally { view.unmount(); }
});

await check("unread failures hide the stale total and a legacy 404 uses local messages", async () => {
  const { ui, view } = await chatView();
  const badge = () => all(view.tree).find((node) => node.props?.className === "tchat__badge");
  try {
    ui.history[0].resolve([msg(1, "прочитанное")]);
    ui.conversations[0].resolve([{ booking_id: 17, unread: 9 }]);
    await view.settle();
    assert.equal(text(badge()), "9");

    ui.poll();
    ui.history[1].resolve([msg(1, "прочитанное"), msg(2, "свежее превью")]);
    ui.conversations[1].reject(new ReadUiApiError(503));
    await view.settle();
    assert.match(text(view.tree), /свежее превью/);
    assert.equal(badge(), undefined);

    ui.poll();
    ui.history[2].resolve([msg(1, "прочитанное"), msg(2, "свежее превью")]);
    ui.conversations[2].resolve([{ booking_id: 19, unread: 2 }]);
    await view.settle();
    assert.equal(badge(), undefined);

    ui.poll();
    ui.history[3].resolve([msg(1, "прочитанное"), msg(2, "свежее превью")]);
    ui.conversations[3].reject(new ReadUiApiError(404));
    await view.settle();
    assert.equal(text(badge()), "1");
  } finally { view.unmount(); }
});


await check("ready chat does not reuse a stale unread total after a history failure", async () => {
  const { ui, view } = await chatView();
  const badge = () => all(view.tree).find((node) => node.props?.className === "tchat__badge");
  try {
    ui.history[0].resolve([msg(1, "initial preview")]);
    ui.conversations[0].resolve([{ booking_id: 17, unread: 9 }]);
    await view.settle();
    assert.equal(text(badge()), "9");

    ui.poll();
    ui.history[1].reject(new ReadUiApiError(503));
    ui.conversations[1].resolve([{ booking_id: 17, unread: 8 }]);
    await view.settle();
    assert.equal(badge(), undefined);

    ui.poll();
    ui.history[2].resolve([msg(2, "current preview")]);
    await view.settle();
    assert.match(text(view.tree), /current preview/);
    assert.equal(badge(), undefined);
    ui.conversations[2].resolve([{ booking_id: 17, unread: 2 }]);
    await view.settle();
    assert.equal(text(badge()), "2");
  } finally { view.unmount(); }
});

function installUiTimers() {
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const timers = new Map();
  let timerId = 0;
  Object.defineProperty(globalThis, "window", {
    configurable: true,
    value: {
      setTimeout(callback) {
        timers.set(++timerId, callback);
        return timerId;
      },
      clearTimeout(id) { timers.delete(id); },
    },
  });
  return {
    timers,
    runNext() {
      const entry = timers.entries().next().value;
      assert.ok(entry, "expected a scheduled callback");
      const [id, callback] = entry;
      timers.delete(id);
      callback();
    },
    restore() {
      if (oldWindow) Object.defineProperty(globalThis, "window", oldWindow);
      else delete globalThis.window;
    },
  };
}

await check("copy feedback belongs to the committed number and its latest timer", async () => {
  const SbpPay = await bundleComponent("src/components/SbpPay.tsx", { mocks: { "/i18n/lang": langMock() } });
  const phoneA = "000-100-001";
  const phoneB = "000-100-002";
  const clipboard = [];
  const oldNavigator = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: { clipboard: { writeText(phone) {
      const entry = { phone, ...deferred() };
      clipboard.push(entry);
      return entry.promise;
    } } },
  });
  const clock = installUiTimers();
  const view = mount(SbpPay, { phone: phoneA });
  function copy() {
    const control = button(view.render(), "Копировать") ?? button(view.tree, "Скопировано");
    assert.ok(control);
    return control.props.onClick();
  }
  try {
    const late = copy();
    view.props.phone = phoneB;
    assert.ok(button(view.render(), "Копировать"));
    view.props.phone = phoneA;
    view.render();
    clipboard[0].resolve();
    await late;
    assert.ok(button(view.render(), "Копировать"));
    assert.equal(clock.timers.size, 0);

    const first = copy();
    clipboard[1].resolve();
    await first;
    assert.ok(button(view.render(), "Скопировано"));
    const [staleTimer] = clock.timers.values();
    const second = copy();
    clipboard[2].resolve();
    await second;
    assert.equal(clock.timers.size, 1);
    staleTimer();
    assert.ok(button(view.render(), "Скопировано"));
    clock.runNext();
    assert.ok(button(view.render(), "Копировать"));

    const beforeUnmount = copy();
    clipboard[3].resolve();
    await beforeUnmount;
    assert.equal(clock.timers.size, 1);
    view.unmount();
    assert.equal(clock.timers.size, 0);
    assert.deepEqual(clipboard.map(({ phone }) => phone), [phoneA, phoneA, phoneA, phoneA]);
  } finally {
    view.unmount();
    clock.restore();
    if (oldNavigator) Object.defineProperty(globalThis, "navigator", oldNavigator);
    else delete globalThis.navigator;
  }
});

await check("weather disappears on route change and late replies cannot clear the fresh forecast", async () => {
  const requests = [];
  globalThis.__neonWeatherRequests = requests;
  const useRouteWeather = await bundleComponent("src/components/WeatherWarningCard.tsx", {
    exportName: "useRouteWeather",
    mocks: {
      "/api/weather": "export const fetchRouteWeather = (query, signal) => new Promise((resolve, reject) => globalThis.__neonWeatherRequests.push({query, signal, resolve, reject}));",
    },
  });
  const clock = installUiTimers();
  const view = mount(({ query, enabled }) => ({ weather: useRouteWeather(query, enabled) }), {
    query: { fromCity: "fixture A" }, enabled: true,
  });
  try {
    view.render();
    clock.runNext();
    requests[0].resolve({ fixture: "A" });
    await view.settle();
    assert.deepEqual(view.tree.weather, { fixture: "A" });

    view.props.query = { fromCity: "fixture B" };
    assert.equal(view.render().weather, null);
    assert.equal(requests[0].signal.aborted, true);
    clock.runNext();
    view.props.query = { fromCity: "fixture C" };
    assert.equal(view.render().weather, null);
    assert.equal(requests[1].signal.aborted, true);
    clock.runNext();
    requests[2].resolve({ fixture: "C" });
    await view.settle();
    requests[1].reject(new Error("late local fixture"));
    await view.settle();
    assert.deepEqual(view.tree.weather, { fixture: "C" });

    view.props.enabled = false;
    assert.equal(view.render().weather, null);
    assert.equal(requests[2].signal.aborted, true);
    assert.equal(clock.timers.size, 0);
  } finally {
    view.unmount();
    clock.restore();
    delete globalThis.__neonWeatherRequests;
  }
});

async function mountNotificationLanguage(api, initialLang) {
  const fixture = { api, lang: initialLang, user: null, isAuthed: false };
  globalThis.__notificationLanguage = fixture;
  const Provider = await bundleComponent("src/i18n/lang.tsx", {
    exportName: "LangProvider",
    mocks: {
      "/auth/AuthProvider": `export const useAuth = () => globalThis.__notificationLanguage;`,
      "/api/client": `
        const api = () => globalThis.__notificationLanguage.api;
        export const getToken = () => api().getToken();
        export const getSessionGeneration = () => api().getSessionGeneration();
        export const getAccountSession = () => api().getAccountSession();
        export const isAccountSession = (owner) => api().isAccountSession(owner);
        export const apiCommand = (...args) => api().apiCommand(...args);
      `,
      "/api/auth": `export const updateMe = (body) => globalThis.__notificationLanguage.api.apiPost("/me/update", body);`,
      "./languagePreference": `
        export const getLanguage = () => globalThis.__notificationLanguage.lang;
        export const getLanguageSaveStatus = () => "idle";
        export const subscribeLanguage = () => () => {};
        export const subscribeLanguageSaveStatus = subscribeLanguage;
        export const saveLanguage = async () => true;
      `,
    },
  });
  const view = mount(Provider);
  const signIn = async (userId) => {
    const token = "e30." + Buffer.from(JSON.stringify({ sub: String(userId) })).toString("base64url") + ".fixture";
    await api.setSession(token, "fixture-refresh-" + userId);
    fixture.user = { id: userId };
    fixture.isAuthed = true;
    return token;
  };
  return { fixture, view, signIn };
}

for (const [lang, message, retry] of [
  ["ru", "Не получилось обновить язык уведомлений.", "Повторить"],
  ["ba", "Белдереүҙәрҙең телен яңыртып булманы.", "Ҡабатлау"],
]) {
  await check("notification language failure keeps " + lang + " and permits manual retry", async api => {
    const { view, signIn } = await mountNotificationLanguage(api, lang);
    const owner = await signIn(19);
    const requests = [];
    globalThis.fetch = async (url, opts) => {
      assert.equal(url, api.API_BASE + "/me/update");
      assert.equal(opts.method, "POST");
      requests.push([new Headers(opts.headers).get("Authorization"), JSON.parse(opts.body)]);
      return response(requests.length === 1 ? 503 : 200, { ok: true, language: lang });
    };
    try {
      view.render();
      await view.settle();
      assert.equal(view.tree.props.value.lang, lang);
      assert.equal(text(all(view.tree).find(node => node.props?.role === "alert")), message);
      const retryAction = button(view.tree, retry).props.onClick;
      retryAction();
      retryAction();
      await view.settle();
      assert.equal(button(view.tree, retry), undefined);
      assert.deepEqual(requests, Array.from({ length: 2 }, () => ["Bearer " + owner, { language: lang }]));
    } finally {
      view.unmount();
    }
  });
}

await check("notification language writes for one owner are ordered", async api => {
  const { fixture, view, signIn } = await mountNotificationLanguage(api, "ru");
  const held = deferred();
  const requested = [];
  globalThis.fetch = (_, opts) => {
    requested.push(JSON.parse(opts.body).language);
    return requested.length === 1 ? held.promise : response(200, { ok: true, language: "ba" });
  };
  try {
    view.render();
    await view.settle();
    assert.deepEqual(requested, []);
    await signIn(19);
    view.render();
    await view.settle();
    assert.deepEqual(requested, ["ru"]);
    fixture.lang = "ba";
    view.render();
    await view.settle();
    assert.deepEqual(requested, ["ru"]);
    held.resolve(response(200, { ok: true, language: "ru" }));
    await view.settle();
    assert.deepEqual(requested, ["ru", "ba"]);
  } finally {
    held.resolve(response(200));
    view.unmount();
  }
});

await check("notification language gives a new account its own queue and rejects a retained retry", async api => {
  const { fixture, view, signIn } = await mountNotificationLanguage(api, "ru");
  const oldOwner = await signIn(19);
  const held = deferred();
  const requested = [];
  globalThis.fetch = (_, opts) => {
    requested.push([new Headers(opts.headers).get("Authorization"), JSON.parse(opts.body).language]);
    if (requested.length === 2) return held.promise;
    return response(requested.length === 1 ? 503 : 200, { ok: true, language: "ba" });
  };
  try {
    view.render();
    await view.settle();
    const oldRetry = button(view.tree, "Повторить").props.onClick;
    oldRetry();
    await view.settle();
    assert.equal(requested.length, 2);
    const nextOwner = await signIn(41);
    fixture.lang = "ba";
    oldRetry();
    view.render();
    await view.settle();
    assert.deepEqual(requested, [["Bearer " + oldOwner, "ru"], ["Bearer " + oldOwner, "ru"], ["Bearer " + nextOwner, "ba"]]);
    held.resolve(response(503));
    await view.settle();
    assert.equal(all(view.tree).find(node => node.props?.role === "alert"), undefined);
    assert.equal(requested.length, 3);
  } finally {
    held.resolve(response(503));
    view.unmount();
    delete globalThis.__notificationLanguage;
  }
});

await check("returning to a failed language hides its superseded error during the new write", async api => {
  const { fixture, view, signIn } = await mountNotificationLanguage(api, "ru");
  await signIn(19);
  const heldBa = deferred();
  const heldRu = deferred();
  const requested = [];
  globalThis.fetch = (_, opts) => {
    requested.push(JSON.parse(opts.body).language);
    if (requested.length === 1) return response(503);
    return requested.length === 2 ? heldBa.promise : heldRu.promise;
  };
  try {
    view.render();
    await view.settle();
    const staleRetry = button(view.tree, "Повторить").props.onClick;
    fixture.lang = "ba";
    view.render();
    await view.settle();
    assert.deepEqual(requested, ["ru", "ba"]);
    fixture.lang = "ru";
    view.render();
    assert.equal(button(view.tree, "Повторить"), undefined);
    staleRetry();
    heldBa.resolve(response(200, { ok: true, language: "ba" }));
    await view.settle();
    assert.deepEqual(requested, ["ru", "ba", "ru"]);
    assert.equal(button(view.tree, "Повторить"), undefined);
    staleRetry();
    heldRu.resolve(response(200, { ok: true, language: "ru" }));
    await view.settle();
    assert.deepEqual(requested, ["ru", "ba", "ru"]);
    assert.equal(button(view.tree, "Повторить"), undefined);
  } finally {
    heldBa.resolve(response(200, { ok: true, language: "ba" }));
    heldRu.resolve(response(200, { ok: true, language: "ru" }));
    view.unmount();
    delete globalThis.__notificationLanguage;
  }
});

console.log(`Session boundary cases: ${serial - failed} passed, ${failed} failed`);
if (failed) process.exitCode = 1;
