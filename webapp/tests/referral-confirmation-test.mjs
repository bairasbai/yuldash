import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const owner = { generation: "synthetic-referral-a", userId: 28001 };
const ownerB = { generation: "synthetic-referral-b", userId: 28002 };
const original = { code: "OWNFIXTURE", invited: 1, credits: 2, redeemed: false };
const ack = { ok: true, credits: 7 };
const refPath = "/referral/me";
const redeemPath = "/referral/redeem";

class FixtureApiError extends Error {
  constructor(status, message, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

globalThis.__ref280 = { ApiError: FixtureApiError };

const client = [
  "export const ApiError = globalThis.__ref280.ApiError;",
  "export const getAccountSession = () => globalThis.__ref280.owner;",
  "export const getSessionGeneration = () => globalThis.__ref280.owner?.generation ?? 'fixture-guest';",
  "export const isAccountSession = owner => owner?.generation === getSessionGeneration() && owner?.userId === getAccountSession()?.userId;",
  "export const apiGet = (path, opts) => globalThis.__ref280.call(path, {}, 'GET', opts);",
  "export const apiPost = (path, body) => globalThis.__ref280.call(path, {}, 'POST', { body: JSON.stringify(body) });",
  "export async function apiCommand(path, owner, opts) {",
  "  const state = globalThis.__ref280;",
  "  state.commands.push({ path, owner, opts });",
  "  if (state.beforeTransport) await state.beforeTransport;",
  "  if (opts.signal?.aborted || !isAccountSession(owner) || (opts.allowAttempt && !await opts.allowAttempt())) {",
  "    throw new ApiError(409, 'Synthetic superseded command', 'command_scope_changed');",
  "  }",
  "  return state.call(path, owner, opts.method, opts);",
  "}",
].join("\n");

const languages = {
  ru: {
    apply: "Применить", code: "Код друга", copy: "Копировать", copied: "Скопировано", share: "Поделиться",
    check: "Проверить статус", unknown: "Не удалось подтвердить применение этого кода.",
    found: "В профиле уже есть применённый код.", confirmed: "Код друга применён.",
    shareError: "Не получилось поделиться кодом.", copyError: "Не получилось скопировать код.",
  },
  ba: {
    apply: "Ҡулланыу", code: "Дуҫ коды", copy: "Күсереү", copied: "Күсерелде", share: "Бүлешеү",
    check: "Торошон тикшереү", unknown: "Был кодтың ҡулланылыуын раҫлап булманы.",
    found: "Профилдә ҡулланылған код бар инде.", confirmed: "Дуҫ коды ҡулланылды.",
    shareError: "Код менән бүлешеп булманы.", copyError: "Кодты күсереп булманы.",
  },
};

function deferred() {
  return Promise.withResolvers();
}

function newState(options = {}) {
  const state = {
    ApiError: FixtureApiError, owner, auth: { status: "authed", user: { id: owner.userId } },
    reads: [], posts: [], trusts: [], commands: [], copies: [], shares: [], routes: [],
    beforeTransport: null, clipboard: async () => {}, share: undefined, canShare: undefined, historyIndex: 0,
    ...options,
  };
  state.call = (path, scope, method, opts) => {
    const queue = method === "GET" && path === refPath ? state.reads :
      method === "POST" && path === redeemPath ? state.posts : null;
    assert.ok(queue, "unexpected endpoint " + method + " " + path);
    const response = deferred();
    queue.push({ ...response, path, scope, opts });
    return response.promise;
  };
  return state;
}

function open(Screen, options) {
  const state = newState(options);
  globalThis.__ref280 = state;
  const timers = new Map();
  let timerSequence = 0;
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const oldNavigator = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperties(globalThis, {
    window: { configurable: true, value: {
      history: { state: { idx: state.historyIndex } },
      setTimeout(fn) { timers.set(++timerSequence, fn); return timerSequence; },
      clearTimeout(id) { timers.delete(id); },
    } },
    navigator: { configurable: true, value: {
      clipboard: { writeText(value) { state.copies.push(value); return state.clipboard(value); } },
      get share() {
        return state.share && (value => { state.shares.push(value); return state.share(value); });
      },
      get canShare() { return state.canShare; },
    } },
  });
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
    async ready(summary = original, canInvite = true) {
      await view.settle();
      assert.equal(state.reads.length, 1);
      state.reads[0].resolve(summary);
      state.trusts[0].resolve({ can_invite: canInvite });
      await view.settle();
    },
    close() {
      view.unmount();
      for (const [key, value] of [["window", oldWindow], ["navigator", oldNavigator]]) {
        if (value) Object.defineProperty(globalThis, key, value);
        else delete globalThis[key];
      }
    },
  };
}

const input = (tree, name) => all(tree).find(node => node.type === "input" && node.props["aria-label"] === name);
const alerts = tree => all(tree).filter(node => node.props?.role === "alert").map(text).join(" ");
const balance = tree => text(all(tree).find(node => node.props?.className === "invite-stats")).match(/\d+/g)?.map(Number);
const circle = tree => all(tree).find(node => node.type === "InviteCircle");

for (const [language, words] of Object.entries(languages)) {
  const Screen = await bundleComponent("src/screens/InvitesScreen.tsx", {
    real: ["/api/referral"],
    mocks: {
      "/api/client": client,
      "./client": client,
      "/auth/AuthProvider": "export const useAuth = () => globalThis.__ref280.auth;",
      "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
      "/i18n/lang": langMock(language),
      "/api/trust": [
        "export function fetchMyTrust(signal) {",
        "  return new Promise((resolve, reject) => globalThis.__ref280.trusts.push({ signal, resolve, reject }));",
        "}",
      ].join("\n"),
      "react-router-dom": "export const useNavigate = () => (...args) => globalThis.__ref280.routes.push(args);",
    },
  });

  async function apply(view, draft = " synthetic ") {
    input(view.tree, words.code).props.onChange({ target: { value: draft } });
    await view.settle();
    return button(view.tree, words.apply).props.onClick;
  }

  await checks.test(language + ": начальное чтение сохраняет код, бонусы, право круга", async () => {
    const f = open(Screen);
    try {
      await f.ready();
      assert.match(text(f.view.tree), /OWNFIXTURE/);
      assert.deepEqual(balance(f.view.tree), [1, 2]);
      assert.equal(circle(f.view.tree).props.canInvite, true);
      assert.equal(f.state.posts.length, 0);
    } finally { f.close(); }
  });

  await checks.test(language + ": один POST с текущим владельцем, точный ACK переживает старый GET", async () => {
    const f = open(Screen);
    try {
      await f.ready();
      const click = await apply(f.view);
      click();
      click();
      await f.view.settle();
      assert.equal(f.state.posts.length, 1);
      const sent = f.state.posts[0];
      assert.equal(sent.opts.body, JSON.stringify({ code: "SYNTHETIC" }));
      assert.deepEqual(sent.scope, owner);
      assert.equal(sent.opts.oneShot, true);
      assert.ok(sent.opts.signal instanceof AbortSignal);
      assert.equal(typeof sent.opts.allowAttempt, "function");
      assert.equal(input(f.view.tree, words.code)?.props.disabled, true);
      sent.resolve(ack);
      await f.view.settle();
      assert.equal(f.state.reads.length, 2);
      assert.deepEqual(balance(f.view.tree), [1, 7]);
      assert.match(text(f.view.tree), new RegExp(words.confirmed, "u"));
      assert.equal(input(f.view.tree, words.code), undefined);
      f.state.reads[1].resolve({ ...original, credits: 1 });
      await f.view.settle();
      assert.deepEqual(balance(f.view.tree), [1, 7]);
      assert.match(text(f.view.tree), new RegExp(words.confirmed, "u"));
      click();
      await f.view.settle();
      assert.equal(f.state.posts.length, 1);
    } finally { f.close(); }
  });

  await checks.test(language + ": подтверждение отдельно от свежего меньшего баланса", async () => {
    for (const staleFailure of [false, true]) {
      const f = open(Screen);
      try {
        await f.ready();
        (await apply(f.view))();
        await f.view.settle();
        f.state.posts[0].resolve(ack);
        await f.view.settle();
        if (staleFailure) f.state.reads[1].reject(new FixtureApiError(503, "synthetic"));
        else f.state.reads[1].resolve({ ...original, invited: 4, credits: 1, redeemed: true });
        await f.view.settle();
        assert.deepEqual(balance(f.view.tree), staleFailure ? [1, 7] : [4, 1]);
        assert.match(text(f.view.tree), new RegExp(words.confirmed, "u"));
        assert.equal(input(f.view.tree, words.code), undefined);
      } finally { f.close(); }
    }
  });

  await checks.test(language + ": 503 и битый ACK требуют ручной проверки, не приписывают чужое начисление", async () => {
    const replies = [
      p => p.reject(new FixtureApiError(0, "synthetic network")),
      p => p.reject(new FixtureApiError(408, "synthetic timeout")),
      p => p.reject(new FixtureApiError(503, "synthetic unavailable")),
      p => p.resolve({ ok: false, credits: 40 }),
      p => p.resolve({ ok: true, credits: "7" }),
      p => p.resolve({ ok: true, credits: -1 }),
      p => p.resolve({ ok: true, credits: 3.5 }),
      p => p.resolve(null),
    ];
    for (const respond of replies) {
      const f = open(Screen);
      try {
        await f.ready();
        const click = await apply(f.view);
        click();
        await f.view.settle();
        respond(f.state.posts[0]);
        await f.view.settle();
        assert.equal(f.state.reads.length, 1);
        assert.equal(alerts(f.view.tree), words.unknown);
        assert.equal(input(f.view.tree, words.code), undefined);
        click();
        await f.view.settle();
        assert.equal(f.state.posts.length, 1);
        const verify = button(f.view.tree, words.check).props.onClick;
        verify();
        verify();
        await f.view.settle();
        assert.equal(f.state.reads.length, 2);
        assert.equal(f.state.reads[1].opts.oneShot, true);
        assert.deepEqual(f.state.reads[1].scope, owner);
        f.state.reads[1].resolve({ ...original, credits: 9, redeemed: true });
        await f.view.settle();
        assert.match(alerts(f.view.tree), new RegExp(words.unknown, "u"));
        assert.match(text(f.view.tree), new RegExp(words.found, "u"));
        assert.doesNotMatch(text(f.view.tree), new RegExp(words.confirmed, "u"));
        assert.equal(input(f.view.tree, words.code), undefined);
        assert.equal(f.state.posts.length, 1);
      } finally { f.close(); }
    }
  });

  await checks.test(language + ": подтверждённый отказ сохраняет ввод и требует новый клик", async () => {
    const f = open(Screen);
    try {
      await f.ready();
      (await apply(f.view))();
      await f.view.settle();
      f.state.posts[0].reject(new FixtureApiError(422, "SYNTHETIC VALIDATION"));
      await f.view.settle();
      assert.equal(input(f.view.tree, words.code).props.value, "SYNTHETIC");
      assert.equal(button(f.view.tree, words.apply).props.disabled, false);
      assert.ok(alerts(f.view.tree));
      assert.equal(f.state.posts.length, 1);
      button(f.view.tree, words.apply).props.onClick();
      await f.view.settle();
      assert.equal(f.state.posts.length, 2);
    } finally { f.close(); }
  });

  await checks.test(language + ": отмена Share не пишет в буфер, другой отказ видим", async () => {
    const f = open(Screen, { share: () => { throw new DOMException("synthetic", "AbortError"); } });
    try {
      await f.ready();
      await button(f.view.tree, words.share).props.onClick();
      await f.view.settle();
      assert.equal(f.state.shares.length, 1);
      assert.deepEqual(f.state.copies, []);
      assert.equal(alerts(f.view.tree), "");
      f.state.share = () => { throw new DOMException("synthetic", "NotAllowedError"); };
      await button(f.view.tree, words.share).props.onClick();
      await f.view.settle();
      assert.deepEqual(f.state.copies, []);
      assert.equal(alerts(f.view.tree), words.shareError);
    } finally { f.close(); }
  });

  await checks.test(language + ": fallback сохраняет текст, последняя попытка управляет таймером", async () => {
    const f = open(Screen, { share: () => { throw new DOMException("synthetic", "NotSupportedError"); } });
    try {
      await f.ready();
      await button(f.view.tree, words.share).props.onClick();
      await f.view.settle();
      assert.match(f.state.copies[0], /OWNFIXTURE/);
      assert.equal(f.timers.size, 1);
      const olderTick = [...f.timers.values()][0];
      await button(f.view.tree, words.copied).props.onClick();
      await f.view.settle();
      assert.equal(f.state.copies[1], "OWNFIXTURE");
      assert.equal(f.timers.size, 1);
      olderTick();
      await f.view.settle();
      assert.ok(button(f.view.tree, words.copied));
      f.state.clipboard = () => { throw new DOMException("synthetic", "NotAllowedError"); };
      await button(f.view.tree, words.copied).props.onClick();
      await f.view.settle();
      assert.equal(alerts(f.view.tree), words.copyError);
      assert.equal(f.timers.size, 0);
    } finally { f.close(); }
  });

  if (language === "ru") {
    await checks.test("кнопка Назад при прямом входе заменяет запись на профиль", async () => {
      for (const historyIndex of [0, undefined]) {
        const f = open(Screen, { historyIndex });
        try {
          await f.ready();
          all(f.view.tree).find(node => node.type === "SubHeader").props.onBack();
          assert.deepEqual(f.state.routes, [["/profile", { replace: true }]]);
        } finally { f.close(); }
      }
    });

    await checks.test("кнопка Назад при внутрисайтовом переходе возвращает к прежней записи", async () => {
      for (const historyIndex of [1, 3]) {
        const f = open(Screen, { historyIndex });
        try {
          await f.ready();
          all(f.view.tree).find(node => node.type === "SubHeader").props.onBack();
          assert.deepEqual(f.state.routes, [[-1]]);
        } finally { f.close(); }
      }
    });

    await checks.test("поделиться копирует текст, когда меню отсутствует или canShare=false", async () => {
      for (const options of [
        {},
        { share: () => { throw new Error("share must not open"); }, canShare: () => false },
      ]) {
        const f = open(Screen, options);
        try {
          await f.ready();
          await button(f.view.tree, words.share).props.onClick();
          await f.view.settle();
          assert.deepEqual(f.state.shares, []);
          assert.equal(f.state.copies.length, 1);
          assert.match(f.state.copies[0], /OWNFIXTURE/);
          assert.ok(button(f.view.tree, words.copied));
        } finally { f.close(); }
      }
    });

    await checks.test("явный null своего кода сохраняет сводку и возможность ввести чужой код", async () => {
      const f = open(Screen);
      try {
        await f.ready({ ...original, code: null });
        assert.deepEqual(balance(f.view.tree), [1, 2]);
        assert.equal(button(f.view.tree, words.copy).props.disabled, true);
        assert.equal(button(f.view.tree, words.share).props.disabled, true);
        assert.ok(input(f.view.tree, words.code));
        assert.equal(circle(f.view.tree).props.canInvite, true);
      } finally { f.close(); }
    });

    await checks.test("без подтверждённого совпадения Auth и токена нет GET или Trust", async () => {
      const f = open(Screen, { owner: ownerB, auth: { status: "authed", user: { id: owner.userId } } });
      try {
        await f.view.settle();
        assert.deepEqual(f.state.reads, []);
        assert.deepEqual(f.state.trusts, []);
        assert.equal(f.view.tree, null);
      } finally { f.close(); }
    });

    await checks.test("реальный wrapper не отправляет POST после смены владельца во время подготовки", async () => {
      const f = open(Screen);
      try {
        await f.ready();
        const prepare = deferred();
        f.state.beforeTransport = prepare.promise;
        (await apply(f.view))();
        await f.view.settle();
        assert.equal(f.state.commands.filter(call => call.path === redeemPath).length, 1);
        f.state.owner = ownerB;
        prepare.resolve();
        await f.view.settle();
        assert.equal(f.state.posts.length, 0);
      } finally { f.close(); }
    });

    await checks.test("поздние ответы после Back или owner-change не меняют UI, буфер и Trust", async () => {
      for (const retire of ["back", "owner", "unmount"]) {
        const share = deferred();
        const f = open(Screen, { share: () => share.promise });
        try {
          await f.view.settle();
          f.state.reads[0].resolve(original);
          await f.view.settle();
          const copy = button(f.view.tree, words.share).props.onClick();
          (await apply(f.view))();
          await f.view.settle();
          if (retire === "owner") f.state.owner = ownerB;
          else if (retire === "unmount") f.view.unmount();
          else all(f.view.tree).find(node => node.type === "SubHeader").props.onBack();
          share.reject(new DOMException("synthetic", "NotSupportedError"));
          await copy;
          f.state.trusts[0].resolve({ can_invite: true });
          f.state.posts[0].resolve(ack);
          await f.view.settle();
          assert.equal(f.state.reads.length, 1);
          assert.deepEqual(f.state.copies, []);
          assert.equal(f.timers.size, 0);
          assert.equal(circle(f.view.tree)?.props.canInvite ?? false, false);
        } finally { f.close(); }
      }
    });

    await checks.test("сверка чужого применения не создаёт собственный пустой код", async () => {
      const f = open(Screen);
      try {
        await f.ready({ ...original, code: "" });
        (await apply(f.view))();
        await f.view.settle();
        f.state.posts[0].reject(new FixtureApiError(503, "synthetic"));
        await f.view.settle();
        assert.equal(alerts(f.view.tree), words.unknown);
        assert.equal(button(f.view.tree, words.check), undefined);
        assert.equal(f.state.reads.length, 1);
      } finally { f.close(); }
    });

    await checks.test("ручная сверка после false или сбоя остаётся безопасно повторяемой", async () => {
      const f = open(Screen);
      try {
        await f.ready();
        (await apply(f.view))();
        await f.view.settle();
        f.state.posts[0].reject(new FixtureApiError(503, "synthetic"));
        await f.view.settle();
        button(f.view.tree, words.check).props.onClick();
        await f.view.settle();
        f.state.reads[1].resolve(original);
        await f.view.settle();
        assert.match(alerts(f.view.tree), new RegExp(words.unknown, "u"));
        assert.equal(input(f.view.tree, words.code), undefined);
        button(f.view.tree, words.check).props.onClick();
        await f.view.settle();
        f.state.reads[2].reject(new FixtureApiError(503, "synthetic"));
        await f.view.settle();
        assert.ok(button(f.view.tree, words.check));
        assert.equal(f.state.posts.length, 1);
        assert.equal(input(f.view.tree, words.code), undefined);
      } finally { f.close(); }
    });
  }
}

await checks.test("fetchReferral(signal) продолжает использовать обычный GET для других экранов", async () => {
  const fetchReferral = await bundleComponent("src/api/referral.ts", {
    exportName: "fetchReferral", mocks: { "./client": client },
  });
  const state = newState();
  globalThis.__ref280 = state;
  const { signal } = new AbortController();
  const pending = fetchReferral(signal);
  assert.equal(state.reads[0].opts.signal, signal);
  assert.equal(state.commands.length, 0);
  state.reads[0].resolve(original);
  assert.deepEqual(await pending, original);
});

checks.done();
