import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount, text } from "./shallow-harness.mjs";

class TestApiError extends Error {
  constructor(status) {
    super(`HTTP ${status}`);
    this.status = status;
  }
}

const check = checker();
const addresses = ["Тестовый адрес А", "Тестовый адрес Б"];
const list = (tree) => all(tree).filter((node) => node.props.className === "list-row__title").map(text);
const alert = (tree) => all(tree).find((node) => node.props.role === "alert");
const button = (tree, label) => all(tree).find((node) => node.type === "button" &&
  (node.props["aria-label"] ?? text(node)) === label);

for (const [lang, labels] of [
  ["ru", {
    remove: "Убрать адрес", ask: "Очистить все недавние", clear: "Очистить", cancel: "Оставить",
    error: "Не удалось удалить. Повтори.",
  }],
  ["ba", {
    remove: "Адресты алып ташлау", ask: "Барлыҡ һуңғыларҙы таҙартыу", clear: "Таҙартыу", cancel: "Ҡалдырыу",
    error: "Юйып булманы. Ҡабатла.",
  }],
]) {
  const calls = [];
  let fail = true;
  let serverAddresses;
  let missing = false;
  let reads = 0;
  let pendingClear;
  const mock = globalThis.__recentPlacesTest = {
    ApiError: TestApiError,
    load: async () => {
      reads++;
      return serverAddresses;
    },
    remove: async (id) => {
      calls.push(["one", id]);
      if (missing) throw new TestApiError(404);
      if (fail) throw new TestApiError(503);
    },
    clear: async () => {
      calls.push(["all"]);
      if (pendingClear) await pendingClear;
      if (fail) throw new Error("HTTP 503");
    },
  };
  const RecentPlaces = await bundleComponent("src/components/RecentPlaces.tsx", {
    mocks: {
      "/i18n/lang": langMock(lang),
      "/api/client": "export const ApiError = globalThis.__recentPlacesTest.ApiError;",
      "/api/places": `
        export const fetchRecentPlaces = (...args) => globalThis.__recentPlacesTest.load(...args);
        export const deleteRecentPlace = (...args) => globalThis.__recentPlacesTest.remove(...args);
        export const clearRecentPlaces = (...args) => globalThis.__recentPlacesTest.clear(...args);
      `,
    },
  });
  const start = async () => {
    globalThis.__recentPlacesTest = mock;
    calls.length = 0;
    fail = true;
    missing = false;
    reads = 0;
    pendingClear = undefined;
    serverAddresses = addresses.map((address, index) => ({ id: index + 1, address }));
    const screen = mount(RecentPlaces);
    screen.render();
    const tree = await screen.settle();
    assert.deepEqual(list(tree), addresses);
    return { screen, tree };
  };

  await check.test(`${lang}: отказ удаления сохраняет адрес и позволяет повтор`, async () => {
    const { screen, tree } = await start();
    try {
      button(tree, labels.remove).props.onClick();
      const failed = await screen.settle();
      assert.deepEqual(list(failed), addresses);
      assert.equal(text(alert(failed)), labels.error);
      assert.equal(button(failed, labels.remove).props.disabled, false);
      fail = false;
      button(failed, labels.remove).props.onClick();
      const retried = await screen.settle();
      assert.deepEqual(list(retried), [addresses[1]]);
      assert.equal(alert(retried), undefined);
      assert.deepEqual(calls, [["one", 1], ["one", 1]]);
    } finally { screen.unmount(); }
  });

  await check.test(`${lang}: потерянный ответ и 404 сверяются со списком перед удалением строки`, async () => {
    const { screen, tree } = await start();
    try {
      button(tree, labels.remove).props.onClick();
      const first = await screen.settle();
      assert.equal(text(alert(first)), labels.error);
      assert.equal(reads, 1);

      missing = true;
      button(first, labels.remove).props.onClick();
      const stillPresent = await screen.settle();
      assert.deepEqual(list(stillPresent), addresses);
      assert.equal(text(alert(stillPresent)), labels.error);
      assert.equal(reads, 2);

      serverAddresses = serverAddresses.filter((row) => row.id !== 1);
      button(stillPresent, labels.remove).props.onClick();
      const confirmed = await screen.settle();
      assert.deepEqual(list(confirmed), [addresses[1]]);
      assert.equal(alert(confirmed), undefined);
      assert.equal(reads, 3);
    } finally { screen.unmount(); }
  });

  await check.test(`${lang}: отказ очистки сохраняет подтверждение и позволяет повтор`, async () => {
    const { screen, tree } = await start();
    try {
      button(tree, labels.ask).props.onClick();
      const confirm = await screen.settle();
      button(confirm, labels.clear).props.onClick();
      const failed = await screen.settle();
      assert.deepEqual(list(failed), addresses);
      assert.equal(text(alert(failed)), labels.error);
      assert.equal(button(failed, labels.clear).props.disabled, false);
      fail = false;
      button(failed, labels.clear).props.onClick();
      const retried = await screen.settle();
      assert.deepEqual(list(retried), []);
      assert.equal(alert(retried), undefined);
      assert.equal(button(retried, labels.clear), undefined);
      assert.deepEqual(calls, [["all"], ["all"]]);
    } finally { screen.unmount(); }
  });
  await check.test(`${lang}: held clear does not admit a second delete before rerender`, async () => {
    const { screen, tree } = await start();
    let release;
    const settled = new Promise(resolve => { release = resolve; });
    fail = false;
    pendingClear = settled;
    try {
      button(tree, labels.ask).props.onClick();
      const confirm = await screen.settle();
      const clear = button(confirm, labels.clear).props.onClick;
      clear();
      clear();
      button(confirm, labels.remove).props.onClick();
      assert.deepEqual(calls, [["all"]]);
      assert.equal(button(await screen.settle(), labels.clear).props.disabled, true);
      release();
      assert.deepEqual(list(await screen.settle()), []);
    } finally {
      release();
      screen.unmount();
    }
  });

}

check.done();
