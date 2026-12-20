import assert from "node:assert/strict";
import { bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const key = "rideshare_card_payments";
const blocker = { code: "bank_project_unaccepted", ru: "Банк на проверке", ba: "Банк тикшерелә" };
const base = { stored: null, effective: true, revision: 0, blockers: [], history: [] };
const checks = checker();

class TestApiError extends Error {
  constructor(status, message, code, affected) {
    super(message);
    this.status = status;
    this.code = code;
    this.affected = affected;
  }
}

async function withSwitch(language, row, { writeError, apply = true, readback, initialRead, subject = key, write } = {}, check) {
  let current = row;
  const reads = [];
  const writes = [];
  const deadlines = new Set();
  const fixture = globalThis.cardSwitchFixture = {
    generation: "qa-owner",
    expire() {
      for (const expire of [...deadlines]) expire();
    },
    get(path, options) {
      reads.push({ path, generation: options._generation, cache: options.cache });
      const snapshot = { switches: { [subject]: current } };
      if (reads.length === 1 && initialRead) return initialRead(snapshot, options.signal);
      return reads.length > 1 && readback ? readback(reads.length - 1, snapshot, options.signal) : Promise.resolve(snapshot);
    },
    post(path, body, options) {
      writes.push({ path, body, generation: options._generation });
      if (write) {
        const reply = write(body, current);
        current = reply.row;
        return reply.pending ?? Promise.reject(reply.error);
      }
      if (apply) current = { ...current, stored: body.value, revision: current.revision + 1 };
      return writeError ? Promise.reject(writeError) : Promise.resolve(current);
    },
  };
  globalThis.cardSwitchError = TestApiError;
  const originalSet = globalThis.setTimeout;
  const originalClear = globalThis.clearTimeout;
  let view;
  try {
    const page = await bundleComponent("src/screens/AdminSwitchesScreen.tsx", {
      real: ["/api/ownerSwitches"],
      mocks: {
        "/client": [
          "export const ApiError = globalThis.cardSwitchError;",
          "export const getSessionGeneration = () => globalThis.cardSwitchFixture.generation;",
          "export const apiGet = (...args) => globalThis.cardSwitchFixture.get(...args);",
          "export const apiPost = (...args) => globalThis.cardSwitchFixture.post(...args);",
        ].join("\n"),
        "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
        "/i18n/lang": langMock(language),
      },
    });
    globalThis.setTimeout = (callback, delay, ...args) => {
      if (delay !== 20_000) return originalSet(callback, delay, ...args);
      deadlines.add(callback);
      return callback;
    };
    globalThis.clearTimeout = (timer) => {
      if (!deadlines.delete(timer)) originalClear(timer);
    };
    const wrapper = mount(page);
    const child = wrapper.render();
    wrapper.unmount();
    view = mount(child.type, child.props);
    await view.settle();
    await check(view, reads, writes, fixture);
  } finally {
    view?.unmount();
    globalThis.setTimeout = originalSet;
    globalThis.clearTimeout = originalClear;
    delete globalThis.cardSwitchFixture;
    delete globalThis.cardSwitchError;
  }
}

function toggle(view) {
  return ofType(view.tree, "button").find((node) => node.props.role === "switch");
}

for (const [language, unavailable] of [["ru", "Сейчас недоступно"], ["ba", "Әле эшләмәй"]]) {
  await checks.test(`Карточный выключатель остаётся заблокированным (${language})`, () =>
    withSwitch(language, base, {}, async (view, reads, writes) => {
      assert.equal(toggle(view).props["aria-checked"], false);
      assert.equal(toggle(view).props.disabled, true);
      assert.ok(text(view.tree).includes(unavailable));
      toggle(view).props.onClick();
      await view.settle();
      assert.deepEqual(writes, []);
      assert.deepEqual(reads, [{ path: "/admin/switches", generation: "qa-owner", cache: "no-store" }]);
    }));
}

await checks.test("Сброс отправляет ревизию и подтверждается перечитыванием после потери ответа", () =>
  withSwitch("ba", { ...base, stored: true, blockers: [blocker] }, { writeError: new Error("synthetic reply lost") }, async (view, reads, writes) => {
    assert.ok(text(view.tree).includes(blocker.ba));
    assert.equal(toggle(view).props.disabled, false);
    toggle(view).props.onClick();
    await view.settle();
    assert.deepEqual(writes, [{
      path: `/admin/switches/${key}`, body: { value: false, confirm: false, expected_revision: 0 }, generation: "qa-owner",
    }]);
    assert.equal(reads.length, 2);
    assert.equal(toggle(view).props["aria-checked"], false);
    assert.equal(toggle(view).props.disabled, true);
    assert.match(text(view.tree), /тура килә/);
    assert.doesNotMatch(text(view.tree), /тикшерәбеҙ/);
  }));

await checks.test("Сохранённое включение без известной ревизии нельзя изменить", () =>
  withSwitch("ru", { ...base, stored: true, revision: undefined }, {}, async (view, _reads, writes) => {
    assert.equal(toggle(view).props.disabled, true);
    assert.deepEqual(writes, []);
  }));

await checks.test("Явный тестовый режим разрешает выбор и сохраняет состояние на общей паузе", () =>
  withSwitch("ru", { ...base, effective: false, card_test_mode: true, blockers: ["external_paid_paused"] },
    {}, async (view, _reads, writes) => {
      assert.ok(text(view.tree).includes("Тестовая оплата картой"));
      assert.equal(toggle(view).props.disabled, false);
      toggle(view).props.onClick();
      await view.settle();
      assert.deepEqual(writes, [{
        path: `/admin/switches/${key}`, body: { value: true, confirm: false, expected_revision: 0 }, generation: "qa-owner",
      }]);
      assert.equal(toggle(view).props["aria-checked"], true);
      assert.ok(text(view.tree).includes("Сейчас недоступно"));
    }));

await checks.test("Проверка неизвестного POST блокирует повторы и показывает несовпадение", async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  await withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
    writeError: new TestApiError(503, "Синтетический ответ"),
    apply: false,
    readback: (_count, snapshot) => gate.then(() => snapshot),
  }, async (view, reads, writes) => {
    const first = toggle(view).props.onClick;
    first();
    await view.settle();
    first();
    await view.settle();
    assert.equal(writes.length, 1);
    assert.equal(reads.length, 2);
    assert.match(text(view.tree), /Проверяем текущее состояние/);
    assert.equal(ofType(view.tree, "ListedLoading").length, 0);
    assert.equal(ofType(view.tree, "p").filter(node => node.props.role === "status").length, 1);
    assert.equal(ofType(view.tree, "div").filter(node => node.props.role === "status").length, 0);
    release();
    await view.settle();
    assert.match(text(view.tree), /Сохранение не подтверждено/);
    assert.doesNotMatch(text(view.tree), /Проверяем текущее состояние/);
    assert.equal(toggle(view).props["aria-checked"], true);
  });
});

await checks.test("После недоступного чтения ручной повтор делает только GET", () =>
  withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
    writeError: new TestApiError(0, "Синтетический разрыв"),
    readback: (count, snapshot) => count === 1 ? Promise.reject(new Error("Сбой чтения")) : Promise.resolve(snapshot),
  }, async (view, reads, writes) => {
    toggle(view).props.onClick();
    await view.settle();
    const [readError] = ofType(view.tree, "ListedError");
    assert.match(readError.props.message, /Не удалось проверить сохранение/);
    assert.equal(ofType(view.tree, "p").filter(node => node.props.role === "alert").length, 0);
    assert.equal(toggle(view), undefined);
    ofType(view.tree, "ListedError")[0].props.onRetry();
    await view.settle();
    assert.match(text(view.tree), /совпадает с выбранным/);
    assert.equal(reads.length, 3);
    assert.equal(writes.length, 1);
  }));

await checks.test("Изменившаяся ревизия заменяет надпись о проверке актуальным состоянием", () =>
  withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
    writeError: new TestApiError(409, "Проверяем текущее состояние.", "switch_revision_conflict"),
    apply: false,
  }, async (view, reads, writes) => {
    toggle(view).props.onClick();
    await view.settle();
    assert.match(text(view.tree), /Настройка уже изменилась/);
    assert.doesNotMatch(text(view.tree), /Проверяем текущее состояние/);
    assert.equal(reads.length, 2);
    assert.equal(writes.length, 1);
  }));

await checks.test("Позднее завершение записи предыдущей сессии не перечитывает настройки", () =>
  withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
    writeError: new Error("Синтетический разрыв"),
  }, async (view, reads, writes, fixture) => {
    toggle(view).props.onClick();
    fixture.generation = "qa-next-owner";
    await view.settle();
    assert.equal(writes.length, 1);
    assert.equal(reads.length, 1);
  }));

await checks.test("Зависшее чтение завершается по дедлайну, поздний ответ игнорируется", async () => {
  let release;
  const stalled = new Promise((resolve) => { release = resolve; });
  await withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
    writeError: new TestApiError(0, "Синтетический разрыв"),
    readback: (count, snapshot) => count === 1 ? stalled.then(() => snapshot) : Promise.resolve(snapshot),
  }, async (view, reads, writes, fixture) => {
    toggle(view).props.onClick();
    await view.settle();
    fixture.expire();
    await view.settle();
    const [readError] = ofType(view.tree, "ListedError");
    assert.match(readError.props.message, /Не удалось проверить сохранение/);
    assert.equal(ofType(view.tree, "p").filter(node => node.props.role === "alert").length, 0);
    release();
    await view.settle();
    assert.equal(toggle(view), undefined);
    ofType(view.tree, "ListedError")[0].props.onRetry();
    await view.settle();
    assert.match(text(view.tree), /совпадает с выбранным/);
    assert.equal(reads.length, 3);
    assert.equal(writes.length, 1);
  });
});

await checks.test("Подтверждение общей паузы сохраняет ревизию и после потерянного ответа только читает", () =>
  withSwitch("ru", { ...base, stored: true, revision: 9 }, {
    subject: "external.paid",
    write: (body, row) => body.confirm
      ? { row: { ...row, stored: false, revision: 10 }, error: new TestApiError(503, "Синтетический разрыв") }
      : { row, error: new TestApiError(409, "Подтверждение", "switch_needs_confirm", 2) },
  }, async (view, reads, writes) => {
    toggle(view).props.onClick();
    await view.settle();
    const dialog = ofType(view.tree, "AlertDialog")[0];
    assert.match(dialog.props.text, /2/);
    assert.equal(reads.length, 1);
    dialog.props.confirm.onClick();
    await view.settle();
    assert.deepEqual(writes.map(({ body }) => body), [
      { value: false, confirm: false, expected_revision: 9 },
      { value: false, confirm: true, expected_revision: 9 },
    ]);
    assert.equal(reads.length, 2);
    assert.match(text(view.tree), /совпадает с выбранным/);
  }));

for (const missing of [true, false]) {
  await checks.test(missing ? "Отсутствующая настройка не подтверждает запись" : "Автоматическое значение не считается сохранённым выбором", () =>
    withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
      writeError: new TestApiError(503, "Синтетическая потеря ответа"),
      readback: () => Promise.resolve({ switches: missing ? {} : { [key]: { ...base, stored: null, effective: false } } }),
    }, async (view, reads, writes) => {
      toggle(view).props.onClick();
      await view.settle();
      assert.match(text(view.tree), /Сохранение не подтверждено/);
      if (missing) assert.match(text(view.tree), /Настройки больше нет/);
      assert.doesNotMatch(text(view.tree), /совпадает с выбранным/);
      assert.equal(reads.length, 2);
      assert.equal(writes.length, 1);
    }));
}

await checks.test("Тайм-аут записи читает текущую настройку и игнорирует поздний ответ POST", async () => {
  let finishWrite;
  const pending = new Promise((resolve) => { finishWrite = resolve; });
  await withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
    write: (_body, row) => ({ row, pending }),
  }, async (view, reads, writes, fixture) => {
    toggle(view).props.onClick();
    await view.settle();
    assert.equal(reads.length, 1);
    fixture.expire();
    await view.settle();
    assert.match(text(view.tree), /Сохранение не подтверждено/);
    finishWrite({ ...base, stored: false, revision: 9 });
    await view.settle();
    assert.equal(toggle(view).props["aria-checked"], true);
    assert.equal(reads.length, 2);
    assert.equal(writes.length, 1);
  });
});

await checks.test("Уход с экрана отменяет чтение после потери ответа", async () => {
  let release;
  let signal;
  const pending = new Promise((resolve) => { release = resolve; });
  await withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
    writeError: new TestApiError(503, "Синтетическая потеря ответа"),
    readback: (_count, snapshot, running) => {
      signal = running;
      return pending.then(() => snapshot);
    },
  }, async (view, reads, writes) => {
    toggle(view).props.onClick();
    await view.settle();
    assert.equal(reads.length, 2);
    view.unmount();
    assert.equal(signal.aborted, true);
    release();
    await view.settle();
    assert.equal(reads.length, 2);
    assert.equal(writes.length, 1);
  });
});

await checks.test("Первичное ожидание сохраняет один родной live-region", async () => {
  let release;
  const waiting = new Promise(resolve => { release = resolve; });
  await withSwitch("ru", base, { initialRead: snapshot => waiting.then(() => snapshot) }, async (view, reads, writes) => {
    assert.equal(ofType(view.tree, "ListedLoading").length, 1);
    assert.equal(ofType(view.tree, "div").filter(node => node.props.role === "status").length, 0);
    assert.equal(ofType(view.tree, "p").filter(node => node.props.role === "status").length, 0);
    release();
    await view.settle();
    assert.equal(reads.length, 1);
    assert.equal(writes.length, 0);
  });
});

await checks.test("Подтверждённый отказ не исчезает после неудачи и успешного повтора GET", () =>
  withSwitch("ru", { ...base, stored: true, blockers: [blocker] }, {
    writeError: new TestApiError(422, "Синтетический отказ записи"),
    apply: false,
    readback: (count, snapshot) => count === 1
      ? Promise.reject(new TestApiError(503, "Синтетический отказ чтения"))
      : Promise.resolve(snapshot),
  }, async (view, reads, writes) => {
    toggle(view).props.onClick();
    await view.settle();
    const [listedError] = ofType(view.tree, "ListedError");
    assert.match(listedError.props.message, /Синтетический отказ записи/);
    assert.match(listedError.props.message, /Синтетический отказ чтения/);
    assert.equal(ofType(view.tree, "p").filter(node => node.props.role === "alert").length, 0);
    listedError.props.onRetry();
    await view.settle();
    assert.match(text(view.tree), /Синтетический отказ записи/);
    assert.doesNotMatch(text(view.tree), /Проверяем текущее состояние/);
    assert.equal(toggle(view).props["aria-checked"], true);
    assert.equal(reads.length, 3);
    assert.equal(writes.length, 1);
  }));

checks.done();
