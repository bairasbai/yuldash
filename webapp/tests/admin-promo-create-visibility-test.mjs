import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType } from "./shallow-harness.mjs";

const checks = checker();
const screenPath = "src/screens/AdminPromoScreen.tsx";
const promo = (id, code, active_flag = true) => ({
  id, code, active_flag, created_at: "2026-12-" + String(id).padStart(2, "0") + "T12:00:00Z",
  kind: "welcome", title: code, campaign: "qa-only", applied: 0, active: 0,
});
const created = promo(7, "QA_NEW");
const old = promo(5, "QA_OLD");
const inactive = promo(9, "QA_INACTIVE", false);

class MockApiError extends Error {
  constructor(status) {
    super("Синтетический отказ");
    this.status = status;
  }
}

async function withScreen(language, check) {
  const fixture = {
    generation: "promo-a",
    reads: [],
    posts: [],
    statusPosts: [],
    fetch(signal) {
      return new Promise((resolve, reject) => this.reads.push({ signal, resolve, reject }));
    },
    write(body) {
      this.posts.push(body);
      return Promise.resolve(created);
    },
    changeStatus(id, active) {
      return new Promise(resolve => this.statusPosts.push({ id, active, resolve }));
    },
    ApiError: MockApiError,
  };
  globalThis.promoVisibilityFixture = fixture;
  let view;
  try {
    const screen = await bundleComponent(screenPath, {
      mocks: {
        "/api/admin": [
          "export const fetchAdminPromos = (signal) => globalThis.promoVisibilityFixture.fetch(signal);",
          "export const createAdminPromo = (body) => globalThis.promoVisibilityFixture.write(body);",
          "export const setPromoStatus = (id, active) => globalThis.promoVisibilityFixture.changeStatus(id, active);",
        ].join("\n"),
        "/api/client": [
          "export const getSessionGeneration = () => globalThis.promoVisibilityFixture.generation;",
          "export const ApiError = globalThis.promoVisibilityFixture.ApiError;",
        ].join("\n"),
        "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
        "/i18n/lang": langMock(language),
      },
    });
    view = mount(screen);
    await view.settle();
    if (typeof view.tree.type === "function" && "generation" in view.tree.props) {
      const { type, props } = view.tree;
      view.unmount();
      view = mount(type, props);
      await view.settle();
    }
    const open = async () => {
      button(view.tree, language === "ru" ? "Создать код" : "Код булдырыу").props.onClick();
      await view.settle();
      return view.tree;
    };
    await check(view, fixture, open);
  } finally {
    view?.unmount();
    delete globalThis.promoVisibilityFixture;
  }
}

const cards = view => all(view.tree).filter(node => node.props?.promo).map(node => node.props.promo);
const codes = view => cards(view).map(row => row.code);
const faults = view => ofType(view.tree, "ListedError");

await checks.test("Созданная карточка видна сразу и поздний пустой список её не убирает", () =>
  withScreen("ru", async (view, { reads }, open) => {
    const { props } = await open();
    props.onCreated(created);
    await view.settle();
    assert.deepEqual(codes(view), ["QA_NEW"]);
    assert.equal(reads.length, 2);
    assert.equal(reads[0].signal.aborted, true);
    reads[0].resolve([]);
    await view.settle();
    assert.deepEqual(codes(view), ["QA_NEW"]);
    reads[1].resolve([{ ...created, applied: 3 }, inactive, old]);
    await view.settle();
    assert.deepEqual(codes(view), ["QA_NEW", "QA_OLD", "QA_INACTIVE"]);
    assert.equal(cards(view)[0].applied, 3);
  }));

await checks.test("Поздний отказ игнорируется, сбой свежего чтения сохраняет карточки", () =>
  withScreen("ba", async (view, { reads, posts }, open) => {
    const { props } = await open();
    props.onCreated(created);
    await view.settle();
    assert.equal(reads.length, 2, "после создания нужен свежий список");
    reads[0].reject(new Error("старый отказ"));
    await view.settle();
    assert.deepEqual(codes(view), ["QA_NEW"]);
    assert.equal(faults(view).length, 0);
    reads[1].reject(new Error("сбой свежего чтения"));
    await view.settle();
    assert.equal(faults(view).length, 1);
    assert.deepEqual(codes(view), ["QA_NEW"]);
    faults(view)[0].props.onRetry();
    await view.settle();
    assert.equal(reads.length, 3);
    assert.deepEqual(codes(view), ["QA_NEW"]);
    assert.deepEqual(posts, []);
    reads[2].resolve([{ ...created, active: 2 }]);
    await view.settle();
    assert.equal(cards(view)[0].active, 2);
    assert.equal(faults(view).length, 0);
  }));

await checks.test("Два вызова повтора оставляют только результат последнего чтения", () =>
  withScreen("ru", async (view, { reads, posts }) => {
    reads[0].reject(new Error("первый сбой"));
    await view.settle();
    const retry = faults(view)[0].props.onRetry;
    retry();
    retry();
    await view.settle();
    assert.equal(reads.length, 3);
    assert.equal(reads[1].signal?.aborted, true);
    reads[2].resolve([old]);
    reads[1].resolve([inactive]);
    await view.settle();
    assert.deepEqual(codes(view), ["QA_OLD"]);
    assert.deepEqual(posts, []);
  }));

await checks.test("Позднее создание прошлой формы не закрывает новую", () =>
  withScreen("ru", async (view, { reads }, open) => {
    reads[0].resolve([old]);
    await view.settle();
    const first = await open();
    first.props.onBack();
    await view.settle();
    const second = await open();
    first.props.onCreated(created);
    await view.settle();
    assert.equal(view.tree.type, second.type);
    assert.equal(typeof view.tree.props.onCreated, "function");
    view.tree.props.onBack();
    await view.settle();
    assert.deepEqual(codes(view), ["QA_NEW", "QA_OLD"]);
    assert.equal(reads.length, 2);
  }));

await checks.test("Ответы прошлого сеанса не закрывают форму и не запускают повтор", () =>
  withScreen("ru", async (view, fixture, open) => {
    const form = await open();
    fixture.generation = "promo-b";
    form.props.onCreated(created);
    fixture.reads[0].resolve([old]);
    await view.settle();
    assert.equal(view.tree.type, form.type);
    assert.equal(typeof view.tree.props.onCreated, "function");
    assert.equal(fixture.reads.length, 1);
    assert.deepEqual(fixture.posts, []);
  }));

for (const status of [401, 403]) {
  await checks.test("Отказ " + status + " скрывает предыдущие карточки без POST", () =>
    withScreen("ru", async (view, fixture, open) => {
      fixture.reads[0].resolve([old]);
      await view.settle();
      (await open()).props.onCreated(created);
      await view.settle();
      assert.equal(fixture.reads.length, 2, "после создания нужен свежий список");
      assert.deepEqual(codes(view), ["QA_NEW", "QA_OLD"]);
      fixture.reads[1].reject(new fixture.ApiError(status));
      await view.settle();
      assert.deepEqual(codes(view), []);
      assert.equal(faults(view).length, 1);
      assert.deepEqual(fixture.posts, []);
    }));
}

await checks.test("Свежий успешный список авторитетен и может быть пустым", () =>
  withScreen("ru", async (view, { reads }, open) => {
    (await open()).props.onCreated(created);
    await view.settle();
    assert.equal(reads.length, 2, "после создания нужен свежий список");
    reads[1].resolve([]);
    await view.settle();
    assert.deepEqual(codes(view), []);
    assert.equal(ofType(view.tree, "ListedEmpty").length, 1);
  }));

await checks.test("Подтверждение старой формы не открывает карточки после явного отказа", () =>
  withScreen("ru", async (view, fixture, open) => {
    fixture.reads[0].resolve([old]);
    await view.settle();
    const first = await open();
    first.props.onBack();
    await view.settle();
    const second = await open();
    second.props.onCreated(created);
    await view.settle();
    fixture.reads[1].reject(new fixture.ApiError(403));
    await view.settle();
    assert.deepEqual(codes(view), []);
    first.props.onCreated(promo(8, "QA_LATE"));
    await view.settle();
    assert.deepEqual(codes(view), [], "карточки скрыты до нового успешного чтения");
    assert.equal(fixture.reads.length, 3);
    fixture.reads[2].resolve([old]);
    await view.settle();
    assert.deepEqual(codes(view), ["QA_OLD"]);
  }));

async function clickStatus(view, promoId) {
  const card = all(view.tree).find(node => node.props?.promo?.id === promoId);
  assert.ok(card, "видна нужная карточка");
  const cardView = mount(card.type, card.props);
  try {
    await cardView.settle();
    const toggle = ofType(cardView.tree, "button").find(node => node.props.role === "switch");
    assert.ok(toggle, "есть прежний переключатель");
    return { completion: toggle.props.onClick() };
  } finally {
    cardView.unmount();
    globalThis.__sh = view.state;
  }
}

await checks.test("Подтверждённый статус переживает более ранний список", () =>
  withScreen("ru", async (view, fixture, open) => {
    fixture.reads[0].resolve([old]);
    await view.settle();
    (await open()).props.onCreated(created);
    await view.settle();
    const olderRead = fixture.reads[1];
    const { completion } = await clickStatus(view, old.id);
    assert.deepEqual(fixture.statusPosts.map(({ id, active }) => [id, active]), [[old.id, false]]);
    assert.equal(olderRead.signal.aborted, false);
    const updated = { ...old, active_flag: false };
    fixture.statusPosts[0].resolve(updated);
    await completion;
    await view.settle();
    assert.equal(cards(view).find(row => row.id === old.id).active_flag, false);

    olderRead.resolve([created, old]);
    await view.settle();
    assert.equal(cards(view).find(row => row.id === old.id).active_flag, false,
      "прежний GET не должен откатить подтверждённый статус");
    assert.equal(olderRead.signal.aborted, true);
    assert.equal(fixture.reads.length, 3);
    fixture.reads[2].resolve([created, updated]);
    await view.settle();
    assert.equal(cards(view).find(row => row.id === old.id).active_flag, false);
    assert.equal(fixture.statusPosts.length, 1);
    assert.deepEqual(fixture.posts, []);
  }));

await checks.test("Обычная смена статуса без ожидающего списка не запускает GET", () =>
  withScreen("ru", async (view, fixture) => {
    fixture.reads[0].resolve([old]);
    await view.settle();
    const { completion } = await clickStatus(view, old.id);
    assert.deepEqual(fixture.statusPosts.map(({ id, active }) => [id, active]), [[old.id, false]]);
    fixture.statusPosts[0].resolve({ ...old, active_flag: false });
    await completion;
    await view.settle();
    assert.equal(cards(view)[0].active_flag, false);
    assert.equal(fixture.reads.length, 1);
    assert.equal(fixture.statusPosts.length, 1);
  }));

checks.done();
