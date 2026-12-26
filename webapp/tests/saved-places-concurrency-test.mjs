import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const ownerA = { generation: "fixture-saved-a", userId: 29001 };
const ownerB = { generation: "fixture-saved-b", userId: 29002 };
const home = { id: 29011, kind: "home", label: "", address: "Synthetic home row", created_at: "2026-12-01" };
const work = { id: 29012, kind: "work", label: "", address: "Synthetic work row", created_at: "2026-12-01" };
const canonical = { title: "Synthetic selected point", lat: 0, lon: 13 };
const geo = (title, lat = 12, lon = 14) => ({ title, lat, lon });

class FixtureApiError extends Error {
  constructor(status, message = "Synthetic failure", code = "") {
    super(message);
    this.status = status;
    this.code = code;
  }
}
globalThis.__saved290 = { ApiError: FixtureApiError };

const client = [
  "export const ApiError = globalThis.__saved290.ApiError;",
  "export const getAccountSession = () => globalThis.__saved290.owner;",
  "export const getSessionGeneration = () => getAccountSession()?.generation ?? 'fixture-guest';",
  "export const isAccountSession = owner => getAccountSession()?.userId === owner?.userId && getSessionGeneration() === owner?.generation;",
  "export const apiGet = (path, opts) => globalThis.__saved290.call(path, 'GET', undefined, opts);",
  "export const apiPost = (path, data) => globalThis.__saved290.call(path, 'POST', data);",
  "export const apiDelete = path => globalThis.__saved290.call(path, 'DELETE');",
  "export async function apiCommand(path, owner, opts) {",
  "  const fixture = globalThis.__saved290;",
  "  fixture.scoped.push({ path, owner, opts });",
  "  if (fixture.beforeCommand) await fixture.beforeCommand;",
  "  if (!isAccountSession(owner) || opts.signal?.aborted || (opts.allowAttempt && !await opts.allowAttempt())) {",
  "    throw new ApiError(409, 'Synthetic stale scope', 'command_scope_changed');",
  "  }",
  "  return fixture.call(path, opts.method, opts.body ? JSON.parse(opts.body) : undefined, opts, owner);",
  "}",
].join("\n");

const words = {
  ru: {
    add: "Сохранить адрес", remove: "Удалить", point: "Точка на карте выбрана", empty: "Пока нет адресов",
    declined: "Не получилось удалить адрес. Попробуй ещё раз.", unknown: "Не удалось подтвердить удаление адреса.",
    check: "Проверить список", checkError: "Не удалось обновить список адресов.",
  },
  ba: {
    add: "Адресты һаҡларға", remove: "Юйыу", point: "Картала нөктә һайланды", empty: "Әле адрестар юҡ",
    declined: "Адрес юйылманы. Ҡабат ҡара.", unknown: "Адрес юйылыуын раҫлап булманы.",
    check: "Исемлекте тикшереү", checkError: "Адрестар исемлеген яңыртып булманы.",
  },
};

function open(Screen, options = {}) {
  const state = {
    ApiError: FixtureApiError, owner: ownerA, auth: { status: "authed", user: { id: ownerA.userId } },
    reads: [], writes: [], geocodes: [], deletes: [], scoped: [], routes: [], beforeCommand: null, ...options,
  };
  state.call = (path, method, data, opts, owner) => {
    let queue;
    if (path === "/places/saved" && method === "GET") queue = state.reads;
    if (path === "/places/saved" && method === "POST") queue = state.writes;
    if (/^\/places\/saved\/[1-9]\d*$/.test(path) && method === "DELETE") queue = state.deletes;
    assert.ok(queue, "unexpected endpoint " + method + " " + path);
    const reply = Promise.withResolvers();
    queue.push({ ...reply, path, data, opts, owner });
    return reply.promise;
  };
  state.geocode = (query, signal) => {
    const reply = Promise.withResolvers();
    state.geocodes.push({ ...reply, query, signal });
    return reply.promise;
  };
  globalThis.__saved290 = state;
  const timers = new Map();
  let lastTime = 0;
  const previous = { setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout };
  globalThis.setTimeout = (fn, delay) => {
    timers.set(++lastTime, { fn, delay });
    return lastTime;
  };
  globalThis.clearTimeout = id => timers.delete(id);

  const root = mount(Screen);
  let view = root;
  const entry = root.render();
  if (typeof entry?.type === "function") {
    root.unmount();
    view = mount(entry.type, entry.props);
    view.render();
  }
  return {
    view, state, timers,
    async ready(places = [home, work]) {
      await view.settle();
      assert.equal(state.reads.length, 1);
      state.reads[0].resolve(places);
      await view.settle();
    },
    async edit(value) {
      addressInput(view.tree).props.onChange({ target: { value } });
      await view.settle();
    },
    async debounce() {
      assert.deepEqual([...timers.values()].map(timer => timer.delay), [350]);
      const [id, timer] = timers.entries().next().value;
      timers.delete(id);
      timer.fn();
      await view.settle();
    },
    close() {
      view.unmount();
      Object.assign(globalThis, previous);
    },
  };
}
const addressInput = tree => all(tree).find(node => node.type === "input" && node.props.placeholder?.includes(","));
const suggestions = tree => all(tree).filter(node => node.type === "button" && node.props.className === "geo-hit");
const labels = tree => suggestions(tree).map(text);
const alerts = tree => all(tree).filter(node => node.props?.role === "alert").map(text).join(" ");
function remove(tree, address, label) {
  const row = all(tree).find(node => node.props?.className === "list-row" && text(node).includes(address));
  return row && all(row).find(node => node.type === "button" && node.props["aria-label"] === label);
}

for (const [language, w] of Object.entries(words)) {
  const Screen = await bundleComponent("src/screens/SavedPlacesScreen.tsx", {
    real: ["/api/places"],
    mocks: {
      "react-router-dom": "export const useNavigate = () => path => globalThis.__saved290.routes.push(path);",
      "/i18n/lang": langMock(language),
      "/auth/AuthProvider": "export const useAuth = () => globalThis.__saved290.auth;",
      "/api/client": client,
      "./client": client,
      "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
      "/api/discovery": "export const geocode = (query, signal) => globalThis.__saved290.geocode(query, signal);",
    },
  });

  await checks.test(language + ": A→B→A принимает только последний положительный ответ и игнорирует старый отказ", async () => {
    const f = open(Screen);
    try {
      await f.ready();
      await f.edit(" a ");
      assert.equal(f.timers.size, 0);
      await f.edit("AA");
      await f.debounce();
      await f.edit("BB");
      await f.debounce();
      await f.edit("AA");
      await f.debounce();
      const [oldA, oldB, freshA] = f.state.geocodes;
      assert.deepEqual(f.state.geocodes.map(r => r.query), ["AA", "BB", "AA"]);
      assert.equal(oldA.signal.aborted, true);
      assert.equal(oldB.signal.aborted, true);
      oldA.resolve({ items: [geo("Late old A")] });
      await f.view.settle();
      assert.deepEqual(labels(f.view.tree), []);
      const hits = [canonical, geo("Second"), geo("Third"), geo("Fourth"), geo("Fifth")];
      freshA.resolve({ items: hits });
      await f.view.settle();
      assert.deepEqual(labels(f.view.tree), hits.slice(0, 4).map(hit => hit.title));
      oldB.reject(new Error("Late old B failure"));
      await f.view.settle();
      assert.deepEqual(labels(f.view.tree), hits.slice(0, 4).map(hit => hit.title));
    } finally { f.close(); }
  });

  await checks.test(language + ": старую подсказку нельзя выбрать после ввода, текущая точка не ищется снова", async () => {
    const f = open(Screen);
    try {
      await f.ready();
      await f.edit("AA");
      await f.debounce();
      f.state.geocodes[0].resolve({ items: [geo("Older suggestion")] });
      await f.view.settle();
      const stalePick = suggestions(f.view.tree)[0].props.onClick;
      await f.edit("BB");
      assert.deepEqual(labels(f.view.tree), []);
      stalePick();
      await f.view.settle();
      assert.equal(addressInput(f.view.tree).props.value, "BB");
      await f.debounce();
      f.state.geocodes[1].resolve({ items: [canonical] });
      await f.view.settle();
      suggestions(f.view.tree)[0].props.onClick();
      await f.view.settle();
      assert.equal(addressInput(f.view.tree).props.value, canonical.title);
      assert.match(text(f.view.tree), new RegExp(w.point, "u"));
      assert.deepEqual(labels(f.view.tree), []);
      assert.equal(f.timers.size, 0);
      button(f.view.tree, w.add).props.onClick();
      await f.view.settle();
      assert.deepEqual(f.state.writes[0].data, {
        kind: "custom", label: "", address: canonical.title, lat: 0, lng: 13,
      });
    } finally { f.close(); }
  });

  await checks.test(language + ": ручной адрес отправляет null-координаты и обычный save перечитывает список", async () => {
    const f = open(Screen);
    try {
      await f.ready();
      await f.edit("  Synthetic manual address  ");
      button(f.view.tree, w.add).props.onClick();
      await f.view.settle();
      assert.deepEqual(f.state.writes[0].data, {
        kind: "custom", label: "", address: "Synthetic manual address", lat: null, lng: null,
      });
      f.state.writes[0].resolve(home);
      await f.view.settle();
      assert.equal(f.state.reads.length, 2);
      f.state.reads[1].resolve([home, work]);
      await f.view.settle();
      assert.equal(addressInput(f.view.tree).props.value, "");
      assert.equal(f.timers.size, 0);
    } finally { f.close(); }
  });

  await checks.test(language + ": раньше ACK строка остаётся, известный отказ виден, повтор только явный", async () => {
    const f = open(Screen);
    try {
      await f.ready();
      const old = remove(f.view.tree, home.address, w.remove).props.onClick;
      old();
      old();
      await f.view.settle();
      assert.equal(f.state.deletes.length, 1);
      assert.equal(f.state.deletes[0].opts.oneShot, true);
      assert.deepEqual(f.state.deletes[0].owner, ownerA);
      assert.equal(remove(f.view.tree, home.address, w.remove)?.props.disabled, true);
      assert.ok(remove(f.view.tree, work.address, w.remove));
      f.state.deletes[0].reject(new FixtureApiError(403));
      await f.view.settle();
      assert.equal(alerts(f.view.tree), w.declined);
      assert.equal(f.state.reads.length, 1);
      assert.equal(remove(f.view.tree, home.address, w.remove).props.disabled, false);
      remove(f.view.tree, home.address, w.remove).props.onClick();
      await f.view.settle();
      f.state.deletes[1].resolve({ ok: true });
      await f.view.settle();
      assert.equal(remove(f.view.tree, home.address, w.remove), undefined);
      assert.ok(remove(f.view.tree, work.address, w.remove));
    } finally { f.close(); }
  });

  await checks.test(language + ": неизвестное удаление даёт одну ручную сверку и не откатывает соседний ACK", async () => {
    for (const response of [
      p => p.reject(new FixtureApiError(0)),
      p => p.reject(new FixtureApiError(503)),
      p => p.resolve({ ok: false }),
      p => p.resolve(undefined),
    ]) {
      const f = open(Screen);
      try {
        await f.ready();
        const old = remove(f.view.tree, home.address, w.remove).props.onClick;
        old();
        await f.view.settle();
        response(f.state.deletes[0]);
        await f.view.settle();
        assert.equal(alerts(f.view.tree), w.unknown);
        assert.equal(remove(f.view.tree, home.address, w.remove).props.disabled, true);
        assert.equal(f.state.reads.length, 1);
        old();
        await f.view.settle();
        assert.equal(f.state.deletes.length, 1);

        const verify = button(f.view.tree, w.check).props.onClick;
        verify();
        verify();
        await f.view.settle();
        assert.equal(f.state.reads.length, 2);
        remove(f.view.tree, work.address, w.remove).props.onClick();
        await f.view.settle();
        f.state.deletes[1].resolve({ ok: true });
        await f.view.settle();
        f.state.reads[1].resolve([home, work]);
        await f.view.settle();
        assert.equal(remove(f.view.tree, home.address, w.remove).props.disabled, false);
        assert.equal(remove(f.view.tree, work.address, w.remove), undefined);
        assert.equal(f.state.deletes.length, 2);
      } finally { f.close(); }
    }
  });

  if (language === "ru") {
    await checks.test("DELETE 404 оставляет строку до одного явного чтения", async () => {
      const f = open(Screen);
      try {
        await f.ready();
        remove(f.view.tree, home.address, w.remove).props.onClick();
        await f.view.settle();
        f.state.deletes[0].reject(new FixtureApiError(404));
        await f.view.settle();
        assert.equal(alerts(f.view.tree), w.unknown);
        assert.equal(remove(f.view.tree, home.address, w.remove)?.props.disabled, true);
        assert.equal(f.state.reads.length, 1);
        button(f.view.tree, w.check).props.onClick();
        await f.view.settle();
        assert.equal(f.state.reads[1].opts.oneShot, true);
        assert.deepEqual(f.state.reads[1].owner, ownerA);
        f.state.reads[1].resolve([]);
        await f.view.settle();
        assert.equal(remove(f.view.tree, home.address, w.remove), undefined);
        assert.equal(alerts(f.view.tree), "");
        assert.equal(f.state.reads.length, 2);
        assert.equal(f.state.deletes.length, 1);
      } finally { f.close(); }
    });

    await checks.test("сохранённая кнопка сверки A не запускает сверку новой неопределённости B", async () => {
      const f = open(Screen);
      try {
        await f.ready();
        remove(f.view.tree, home.address, w.remove).props.onClick();
        await f.view.settle();
        f.state.deletes[0].reject(new FixtureApiError(503));
        await f.view.settle();
        const oldVerify = button(f.view.tree, w.check).props.onClick;
        oldVerify();
        await f.view.settle();
        f.state.reads[1].resolve([work]);
        await f.view.settle();
        remove(f.view.tree, work.address, w.remove).props.onClick();
        await f.view.settle();
        f.state.deletes[1].reject(new FixtureApiError(503));
        await f.view.settle();
        oldVerify();
        await f.view.settle();
        assert.equal(f.state.reads.length, 2);
        button(f.view.tree, w.check).props.onClick();
        await f.view.settle();
        assert.equal(f.state.reads.length, 3);
        f.state.reads[2].resolve([]);
        await f.view.settle();
        assert.equal(alerts(f.view.tree), "");
        assert.equal(f.state.deletes.length, 2);
      } finally { f.close(); }
    });

    await checks.test("сохранённый Retry старой ошибки не запускает чтение из нового состояния", async () => {
      const f = open(Screen);
      const retry = () => all(f.view.tree).find(node => node.type === "ErrorState")?.props.onRetry;
      try {
        await f.view.settle();
        f.state.reads[0].reject(new FixtureApiError(503));
        await f.view.settle();
        const oldRetry = retry();
        assert.equal(typeof oldRetry, "function");
        oldRetry();
        await f.view.settle();
        assert.equal(f.state.reads.length, 2);
        f.state.reads[1].reject(new FixtureApiError(503));
        await f.view.settle();
        oldRetry();
        await f.view.settle();
        assert.equal(f.state.reads.length, 2);
        retry()();
        await f.view.settle();
        assert.equal(f.state.reads.length, 3);
        f.state.reads[2].resolve([home]);
        await f.view.settle();
        oldRetry();
        await f.view.settle();
        assert.equal(f.state.reads.length, 3);
        assert.ok(remove(f.view.tree, home.address, w.remove));
      } finally { f.close(); }
    });

    await checks.test("обычная загрузка после save не выдаёт неопределённое удаление за сверенное", async () => {
      const f = open(Screen);
      try {
        await f.ready();
        remove(f.view.tree, home.address, w.remove).props.onClick();
        await f.view.settle();
        f.state.deletes[0].reject(new FixtureApiError(503));
        await f.view.settle();
        await f.edit("Synthetic next saved address");
        button(f.view.tree, w.add).props.onClick();
        await f.view.settle();
        f.state.writes[0].resolve(work);
        await f.view.settle();
        f.state.reads[1].resolve([work]);
        await f.view.settle();
        assert.equal(remove(f.view.tree, home.address, w.remove)?.props.disabled, true);
        assert.equal(alerts(f.view.tree), w.unknown);
        button(f.view.tree, w.check).props.onClick();
        await f.view.settle();
        f.state.reads[2].resolve([work]);
        await f.view.settle();
        assert.equal(remove(f.view.tree, home.address, w.remove), undefined);
        assert.equal(f.state.deletes.length, 1);
      } finally { f.close(); }
    });

    for (const scenario of [
      { read: 200, outcome: 503 },
      { read: 404, outcome: 404 },
      { read: 200, outcome: 200 },
    ]) {
      await checks.test("DELETE в полёте сохраняет строку после чтения " + scenario.read + " до своего исхода " + scenario.outcome, async () => {
        const f = open(Screen);
        try {
          await f.ready();
          remove(f.view.tree, home.address, w.remove).props.onClick();
          await f.view.settle();
          await f.edit("Synthetic next saved address");
          button(f.view.tree, w.add).props.onClick();
          await f.view.settle();
          f.state.writes[0].resolve(work);
          await f.view.settle();
          if (scenario.read === 404) f.state.reads[1].reject(new FixtureApiError(404));
          else f.state.reads[1].resolve([work]);
          await f.view.settle();
          assert.equal(remove(f.view.tree, home.address, w.remove)?.props.disabled, true);
          assert.equal(alerts(f.view.tree), "");
          assert.equal(f.state.deletes.length, 1);
          assert.equal(f.state.reads.length, 2);
          if (scenario.outcome === 200) {
            f.state.deletes[0].resolve({ ok: true });
            await f.view.settle();
            assert.equal(remove(f.view.tree, home.address, w.remove), undefined);
            assert.equal(button(f.view.tree, w.check), undefined);
            assert.equal(f.state.reads.length, 2);
            return;
          }
          f.state.deletes[0].reject(new FixtureApiError(scenario.outcome));
          await f.view.settle();
          assert.equal(alerts(f.view.tree), w.unknown);
          assert.equal(remove(f.view.tree, home.address, w.remove)?.props.disabled, true);
          assert.equal(f.state.reads.length, 2);
          button(f.view.tree, w.check).props.onClick();
          await f.view.settle();
          assert.equal(f.state.reads[2].opts.oneShot, true);
          f.state.reads[2].resolve([work]);
          await f.view.settle();
          assert.equal(remove(f.view.tree, home.address, w.remove), undefined);
          assert.equal(alerts(f.view.tree), "");
          assert.equal(f.state.deletes.length, 1);
          assert.equal(f.state.reads.length, 3);
        } finally { f.close(); }
      });
    }

    await checks.test("смена аккаунта отменяет геокодер и старое удаление до фактической отправки", async () => {
      const f = open(Screen);
      try {
        await f.ready();
        await f.edit("AA");
        await f.debounce();
        const held = Promise.withResolvers();
        f.state.beforeCommand = held.promise;
        remove(f.view.tree, home.address, w.remove).props.onClick();
        await f.view.settle();
        f.state.owner = ownerB;
        f.state.auth = { status: "authed", user: { id: ownerB.userId } };
        held.resolve();
        f.state.geocodes[0].resolve({ items: [canonical] });
        await f.view.settle();
        f.view.render();
        assert.equal(f.state.deletes.length, 0);
        assert.deepEqual(labels(f.view.tree), []);
      } finally { f.close(); }
    });

    await checks.test("404 начального чтения — пусто, 404 сверки сохраняет строки и unknown", async () => {
      const initial = open(Screen);
      try {
        await initial.view.settle();
        initial.state.reads[0].reject(new FixtureApiError(404));
        await initial.view.settle();
        assert.match(text(initial.view.tree), new RegExp(w.empty, "u"));
        assert.ok(addressInput(initial.view.tree));
      } finally { initial.close(); }

      const f = open(Screen);
      try {
        await f.ready();
        remove(f.view.tree, home.address, w.remove).props.onClick();
        await f.view.settle();
        f.state.deletes[0].resolve({ ok: false });
        await f.view.settle();
        const check = button(f.view.tree, w.check);
        assert.ok(check, "an unknown delete should provide an explicit readback button");
        check.props.onClick();
        await f.view.settle();
        f.state.reads[1].reject(new FixtureApiError(404));
        await f.view.settle();
        assert.match(text(f.view.tree), new RegExp(w.checkError, "u"));
        assert.equal(remove(f.view.tree, home.address, w.remove).props.disabled, true);
        assert.ok(remove(f.view.tree, work.address, w.remove));
        button(f.view.tree, w.check).props.onClick();
        await f.view.settle();
        f.state.reads[2].resolve([work]);
        await f.view.settle();
        assert.equal(remove(f.view.tree, home.address, w.remove), undefined);
        assert.equal(f.state.deletes.length, 1);
      } finally { f.close(); }
    });
  }
}

checks.done();
