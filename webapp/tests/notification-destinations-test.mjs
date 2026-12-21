import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const ownerA = { userId: 29201, generation: "fixture-notifications-a" };
const ownerB = { userId: 29202, generation: "fixture-notifications-b" };

class FixtureApiError extends Error {
  constructor(status) {
    super("Synthetic notification failure");
    this.status = status;
  }
}

globalThis.__notice292 = { ApiError: FixtureApiError };

const client = [
  "export const ApiError = globalThis.__notice292.ApiError;",
  "export const getAccountSession = () => globalThis.__notice292.owner;",
  "export const getSessionGeneration = () => getAccountSession()?.generation ?? 'fixture-guest';",
  "export const isAccountSession = owner => owner?.userId === getAccountSession()?.userId && owner?.generation === getSessionGeneration();",
  "export const apiGet = (path, opts) => globalThis.__notice292.call(path, 'GET', undefined, opts);",
  "export const apiPost = (path, body, opts) => globalThis.__notice292.call(path, 'POST', body, opts);",
  "export async function apiCommand(path, owner, opts) {",
  "  const fixture = globalThis.__notice292;",
  "  if (opts.method === 'POST' && fixture.beforePost) await fixture.beforePost;",
  "  if (opts.signal?.aborted || (opts.allowAttempt && !await opts.allowAttempt()) || !isAccountSession(owner)) {",
  "    throw new ApiError(409);",
  "  }",
  "  return fixture.call(path, opts.method, opts.body === undefined ? undefined : JSON.parse(opts.body), opts, owner);",
  "}",
].join("\n");

const labels = {
  ru: {
    readAll: "Прочитать всё", retry: "Повторить", verify: "Обновить список", allRead: "Всё прочитано",
    failure: "Не получилось отметить прочитанным.", unknown: "Не удалось подтвердить прочтение.",
    partial: "Появились новые уведомления. Обнови список.", unread: n => n + " новых",
  },
  ba: {
    readAll: "Барыһын уҡылған итергә", retry: "Ҡабатлау", verify: "Исемлекте яңыртыу",
    allRead: "Барыһы уҡылған", failure: "Уҡылған тип билдәләп булманы.", unknown: "Уҡылғанын раҫлап булманы.",
    partial: "Яңы хәбәрҙәр бар. Исемлекте яңырт.", unread: n => n + " яңы",
  },
};

const notice = (id, name, fields = {}) => ({
  id, type: "system", ref_kind: "", ref_id: null, read: false, title_ru: name, title_ba: name,
  body_ru: "", body_ba: "", created_at: "2026-12-01T10:00:00Z", ...fields,
});
const alpha = notice(29211, "Synthetic notice Alpha");
const beta = notice(29212, "Synthetic notice Beta");
const foreign = notice(29213, "Synthetic replacement");
const linked = notice(29214, "Synthetic deep link", { type: "booking", ref_kind: "booking", ref_id: 29241 });
const snapshot = (items = [alpha, beta], unread = 2) => ({ items, unread });

function fixture(Screen) {
  const state = {
    ApiError: FixtureApiError, owner: ownerA, auth: { status: "authed", user: { id: ownerA.userId } },
    reads: [], posts: [], routes: [], beforePost: null,
  };
  state.call = (path, method, body, opts, owner) => {
    const queue = path === "/notifications?limit=100" && method === "GET" ? state.reads
      : path === "/notifications/read" && method === "POST" ? state.posts : null;
    assert.ok(queue, "unexpected endpoint " + method + " " + path);
    const reply = Promise.withResolvers();
    queue.push({ ...reply, path, body, opts, owner });
    return reply.promise;
  };
  globalThis.__notice292 = state;
  const mounted = [];
  function open() {
    const root = mount(Screen);
    let view = root;
    const entry = root.render();
    if (typeof entry?.type === "function") {
      root.unmount();
      view = mount(entry.type, entry.props);
      view.render();
    }
    mounted.push(view);
    return view;
  }
  return {
    state, open,
    async load(view, items = snapshot()) {
      await view.settle();
      state.reads.at(-1).resolve(items);
      await view.settle();
    },
    close() {
      for (const view of mounted) if (view.state.mounted) view.unmount();
    },
  };
}

function row(tree, label) {
  return all(tree).find(node => node.type === "button" && node.props.className?.startsWith("notif-row") && text(node).includes(label));
}
const isUnread = (tree, label) => row(tree, label)?.props.className.includes("notif-row--unread");
const subtitle = tree => all(tree).find(node => node.type === "SubHeader")?.props.subtitle;
const alerts = tree => all(tree).filter(node => node.props?.role === "alert").map(text).join(" ");
const byButton = (tree, words) => {
  const node = button(tree, words);
  assert.ok(node, "Missing button: " + words);
  return node;
};

for (const [language, w] of Object.entries(labels)) {
  const Screen = await bundleComponent("src/screens/NotificationsScreen.tsx", {
    real: ["/api/notifications"],
    mocks: {
      "react-router-dom": "export const useNavigate = () => path => globalThis.__notice292.routes.push(path);",
      "/i18n/lang": langMock(language),
      "/auth/AuthProvider": "export const useAuth = () => globalThis.__notice292.auth;",
      "/api/client": client,
      "./client": client,
      "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
      "/utils/format": "export const formatRelative = () => '';",
    },
  });

  if (language === "ru") {
    for (const [label, type, ref_kind, ref_id, path] of [
      ["Новая заявка водителю", "request_watch", "request_watch", 42, "/requests-feed"],
      ["Старое уведомление водителю", "request_watch", "request", 42, "/requests-feed"],
      ["Отклик автору заявки", "request", "request", 42, "/requests/42/responses"],
      ["Подписка пассажира на поездку", "route_watch", "ride", 42, "/rides/42"],
      ["Бронь пассажира", "booking", "booking", 42, "/booking/42"],
      ["Оценка завершённой поездки", "ride", "booking_done", 42, "/trip/42"],
    ]) {
      await checks.test(label, async () => {
        const f = fixture(Screen);
        try {
          const view = f.open();
          await f.load(view, snapshot([notice(7, label, {type, ref_kind, ref_id})], 1));
          row(view.tree, label).props.onClick();
          assert.deepEqual(f.state.routes, [path]);
          await view.settle();
          assert.deepEqual(f.state.posts.map(post => post.body), [{ id: 7 }]);
          f.state.posts[0].resolve({ ok: true, unread: 0 });
          await view.settle();
        } finally { f.close(); }
      });
    }
  }

  await checks.test(language + ": начальный счётчик неизвестен, отказ одного уведомления сохраняет точку и реальный count", async () => {
    const f = fixture(Screen);
    try {
      const view = f.open();
      assert.equal(subtitle(view.tree), undefined);
      await f.load(view, snapshot([alpha, beta], 7));
      row(view.tree, alpha.title_ru).props.onClick();
      await view.settle();
      assert.equal(isUnread(view.tree, alpha.title_ru), true);
      assert.equal(subtitle(view.tree), w.unread(7));
      f.state.posts[0].reject(new FixtureApiError(403));
      await view.settle();
      assert.match(alerts(view.tree), new RegExp(w.failure.replaceAll(".", "\\."), "u"));
      assert.equal(isUnread(view.tree, alpha.title_ru), true);
      assert.equal(f.state.reads.length, 1);
      row(view.tree, alpha.title_ru).props.onClick();
      await view.settle();
      assert.equal(f.state.posts.length, 2);
      assert.equal(f.state.posts[1].opts.oneShot, true);
      f.state.posts[1].resolve({ ok: true, unread: 6 });
      await view.settle();
      assert.equal(isUnread(view.tree, alpha.title_ru), false);
      assert.equal(isUnread(view.tree, beta.title_ru), true);
      assert.equal(subtitle(view.tree), w.unread(6));
    } finally { f.close(); }
  });

  await checks.test(language + ": неопределённое single допускает только ручное чтение, отсутствие на странице не подтверждает ID", async () => {
    const f = fixture(Screen);
    try {
      const view = f.open();
      await f.load(view);
      row(view.tree, alpha.title_ru).props.onClick();
      await view.settle();
      f.state.posts[0].resolve({ ok: "true", unread: 0 });
      await view.settle();
      assert.match(alerts(view.tree), new RegExp(w.unknown.replaceAll(".", "\\."), "u"));
      assert.equal(isUnread(view.tree, alpha.title_ru), true);
      row(view.tree, alpha.title_ru).props.onClick();
      await view.settle();
      assert.equal(f.state.posts.length, 1);
      assert.equal(f.state.reads.length, 1);
      byButton(view.tree, w.verify).props.onClick();
      await view.settle();
      assert.equal(f.state.reads.length, 2);
      assert.deepEqual(f.state.reads[1].owner, ownerA);
      f.state.reads[1].resolve(snapshot([beta, foreign], 102));
      await view.settle();
      assert.equal(subtitle(view.tree), w.unread(102));
      assert.match(alerts(view.tree), new RegExp(w.unknown.replaceAll(".", "\\."), "u"));
      byButton(view.tree, w.verify).props.onClick();
      await view.settle();
      f.state.reads[2].resolve(snapshot([{ ...alpha, read: true }, beta], 1));
      await view.settle();
      assert.equal(isUnread(view.tree, alpha.title_ru), false);
      assert.equal(alerts(view.tree), "");
      assert.equal(f.state.posts.length, 1);
    } finally { f.close(); }
  });

  await checks.test(language + ": batch с unread > 0 не гасит весь список и сверяется одним явным GET", async () => {
    const f = fixture(Screen);
    try {
      const view = f.open();
      await f.load(view);
      const readAll = byButton(view.tree, w.readAll).props.onClick;
      readAll();
      readAll();
      await view.settle();
      assert.equal(f.state.posts.length, 1);
      assert.deepEqual(f.state.posts[0].body, { all: true });
      assert.equal(subtitle(view.tree), w.unread(2));
      f.state.posts[0].resolve({ ok: true, unread: 1 });
      await view.settle();
      assert.equal(subtitle(view.tree), w.unread(1));
      assert.equal(isUnread(view.tree, alpha.title_ru), true);
      assert.equal(isUnread(view.tree, beta.title_ru), true);
      assert.match(text(view.tree), new RegExp(w.partial.replaceAll(".", "\\."), "u"));
      assert.equal(f.state.reads.length, 1);
      byButton(view.tree, w.verify).props.onClick();
      await view.settle();
      f.state.reads[1].resolve(snapshot([foreign, { ...beta, read: true }], 1));
      await view.settle();
      assert.equal(isUnread(view.tree, foreign.title_ru), true);
      assert.equal(isUnread(view.tree, beta.title_ru), false);
      assert.equal(f.state.posts.length, 1);
      assert.equal(f.state.reads.length, 2);
    } finally { f.close(); }
  });

  if (language === "ru") {
    await checks.test("ошибка batch 503 после single ACK не возвращает старый снимок", async () => {
      const f = fixture(Screen);
      try {
        const view = f.open();
        await f.load(view);
        row(view.tree, alpha.title_ru).props.onClick();
        byButton(view.tree, w.readAll).props.onClick();
        await view.settle();
        assert.equal(f.state.posts.length, 1);
        f.state.posts[0].resolve({ ok: true, unread: 1 });
        await view.settle();
        assert.equal(f.state.posts.length, 2);
        f.state.posts[1].reject(new FixtureApiError(503));
        await view.settle();
        assert.equal(isUnread(view.tree, alpha.title_ru), false);
        assert.equal(isUnread(view.tree, beta.title_ru), true);
        assert.equal(subtitle(view.tree), w.unread(1));
        assert.match(alerts(view.tree), new RegExp(w.unknown.replaceAll(".", "\\."), "u"));
        assert.equal(f.state.reads.length, 1);
      } finally { f.close(); }
    });

    await checks.test("активированный deep link переходит до wire, переживает уход, возврат ждёт очередь один раз", async () => {
      const f = fixture(Screen);
      try {
        const first = f.open();
        await f.load(first, snapshot([linked], 1));
        const gate = Promise.withResolvers();
        f.state.beforePost = gate.promise;
        const click = row(first.tree, linked.title_ru).props.onClick;
        click();
        assert.deepEqual(f.state.routes, ["/booking/29241"]);
        first.unmount();
        click();
        assert.deepEqual(f.state.routes, ["/booking/29241"]);
        const next = f.open();
        await next.settle();
        assert.equal(f.state.reads.length, 1);
        assert.equal(f.state.posts.length, 0);
        gate.resolve();
        await next.settle();
        assert.equal(f.state.posts.length, 1);
        assert.deepEqual(f.state.posts[0].owner, ownerA);
        assert.equal(f.state.posts[0].opts.oneShot, true);
        assert.equal(f.state.posts[0].opts.signal, undefined);
        f.state.posts[0].resolve({ ok: true, unread: 0 });
        await next.settle();
        assert.equal(f.state.reads.length, 2);
        f.state.reads[1].resolve(snapshot([{ ...linked, read: true }], 0));
        await next.settle();
        assert.equal(subtitle(next.tree), w.allRead);
        assert.equal(isUnread(next.tree, linked.title_ru), false);
        assert.equal(f.state.reads.length, 2);
      } finally { f.close(); }
    });

    await checks.test("ошибка linked после ухода видна при возврате и отсутствие строки не закрывает её", async () => {
      const f = fixture(Screen);
      try {
        const first = f.open();
        await f.load(first, snapshot([linked], 1));
        row(first.tree, linked.title_ru).props.onClick();
        assert.deepEqual(f.state.routes, ["/booking/29241"]);
        await first.settle();
        assert.equal(f.state.posts.length, 1);
        first.unmount();
        const next = f.open();
        await next.settle();
        assert.equal(f.state.reads.length, 1);
        f.state.posts[0].reject(new FixtureApiError(503));
        await next.settle();
        assert.equal(f.state.reads.length, 2);
        f.state.reads[1].resolve(snapshot([linked], 1));
        await next.settle();
        assert.equal(isUnread(next.tree, linked.title_ru), true);
        assert.match(alerts(next.tree), new RegExp(w.unknown.replaceAll(".", "\\."), "u"));
        byButton(next.tree, w.verify).props.onClick();
        await next.settle();
        f.state.reads[2].resolve(snapshot([foreign], 101));
        await next.settle();
        assert.match(alerts(next.tree), new RegExp(w.unknown.replaceAll(".", "\\."), "u"));
        next.unmount();
        const third = f.open();
        await third.settle();
        f.state.reads[3].resolve(snapshot([linked], 1));
        await third.settle();
        assert.match(alerts(third.tree), new RegExp(w.unknown.replaceAll(".", "\\."), "u"));
        byButton(third.tree, w.verify).props.onClick();
        await third.settle();
        f.state.reads[4].resolve(snapshot([{ ...linked, read: true }], 0));
        await third.settle();
        assert.equal(alerts(third.tree), "");
        assert.equal(f.state.posts.length, 1);
      } finally { f.close(); }
    });

    await checks.test("сохранённый Read all не запускает POST после авторитетного unread=0", async () => {
      const f = fixture(Screen);
      try {
        const view = f.open();
        await f.load(view, snapshot([alpha], 1));
        const staleAll = byButton(view.tree, w.readAll).props.onClick;
        row(view.tree, alpha.title_ru).props.onClick();
        await view.settle();
        f.state.posts[0].resolve({ ok: true, unread: 0 });
        await view.settle();
        assert.equal(subtitle(view.tree), w.allRead);
        assert.equal(button(view.tree, w.readAll), undefined);
        staleAll();
        await view.settle();
        // Drain a mistakenly dispatched command before the next isolated test.
        f.state.posts[1]?.resolve({ ok: true, unread: 0 });
        await view.settle();
        assert.deepEqual(f.state.posts.map(post => post.body), [{ id: alpha.id }]);
      } finally { f.close(); }
    });

    await checks.test("точный ручной GET открывает новое действие после неизвестной общей отметки с предыдущего экрана", async () => {
      const f = fixture(Screen);
      try {
        const first = f.open();
        await f.load(first);
        byButton(first.tree, w.readAll).props.onClick();
        await first.settle();
        assert.deepEqual(f.state.posts.map(post => post.body), [{ all: true }]);
        first.unmount();
        const next = f.open();
        await next.settle();
        assert.equal(f.state.reads.length, 1);
        f.state.posts[0].reject(new FixtureApiError(503));
        await next.settle();
        f.state.reads[1].resolve(snapshot([beta], 1));
        await next.settle();
        assert.match(alerts(next.tree), new RegExp(w.unknown.replaceAll(".", "\\."), "u"));
        assert.equal(byButton(next.tree, w.readAll).props.disabled, true);
        byButton(next.tree, w.verify).props.onClick();
        await next.settle();
        f.state.reads[2].resolve(snapshot([beta, { ...alpha, read: true }], 1));
        await next.settle();
        const observation = {
          alert: alerts(next.tree),
          disabled: byButton(next.tree, w.readAll).props.disabled,
          unread: isUnread(next.tree, beta.title_ru),
          count: subtitle(next.tree),
          calls: f.state.posts.map(post => post.body),
        };
        if (observation.alert) {
          // Drain the old unresolved marker on a known zero to keep later fixtures isolated.
          byButton(next.tree, w.verify).props.onClick();
          await next.settle();
          f.state.reads[3].resolve(snapshot([{ ...beta, read: true }], 0));
          await next.settle();
        }
        assert.deepEqual(observation, { alert: "", disabled: false, unread: true, count: w.unread(1), calls: [{ all: true }] });
        byButton(next.tree, w.readAll).props.onClick();
        await next.settle();
        assert.deepEqual(f.state.posts.map(post => post.body), [{ all: true }, { all: true }]);
        f.state.posts[1].resolve({ ok: true, unread: 0 });
        await next.settle();
        assert.equal(subtitle(next.tree), w.allRead);
      } finally { f.close(); }
    });

    await checks.test("новый аккаунт не отправляет старый wire и отсечённый callback не ведёт по старой ссылке", async () => {
      const f = fixture(Screen);
      try {
        const first = f.open();
        await f.load(first, snapshot([linked], 1));
        const gate = Promise.withResolvers();
        f.state.beforePost = gate.promise;
        const click = row(first.tree, linked.title_ru).props.onClick;
        click();
        await first.settle();
        f.state.owner = ownerB;
        f.state.auth = { status: "authed", user: { id: ownerB.userId } };
        click();
        first.unmount();
        gate.resolve();
        const next = f.open();
        await next.settle();
        assert.deepEqual(f.state.routes, ["/booking/29241"]);
        assert.equal(f.state.posts.length, 0);
        assert.equal(f.state.reads.length, 2);
        assert.deepEqual(f.state.reads[1].owner, ownerB);
        f.state.reads[1].resolve(snapshot([foreign], 1));
        await next.settle();
        assert.equal(isUnread(next.tree, foreign.title_ru), true);
        assert.equal(row(next.tree, linked.title_ru), undefined);
      } finally { f.close(); }
    });
  }
}

checks.done();
