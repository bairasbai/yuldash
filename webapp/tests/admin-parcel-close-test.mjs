import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const id = 58;
const active = {
  id, status: "in_transit", from_city: "Пункт А", to_city: "Пункт Б", size: "small",
  delivery_type: "courier", fee_kop: 0, delivery_price_kop: 0, courier_id: 4,
};
const listing = (...parcels) => ({
  parcels, statement: { delivered_count: 0, collected_fee_kop: 0, owed_commission_kop: 0, unbilled_fee_kop: 0 },
});

class TestApiError extends Error {
  constructor(status) {
    super(`Синтетический отказ ${status}`);
    this.status = status;
  }
}

function defer() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

async function withScreen(check, rows = [active]) {
  const fixture = {
    owner: { generation: "parcel-admin-a", userId: 12 },
    ApiError: TestApiError,
    calls: { lists: [], close: [], checks: [], other: [] },
    send(kind, data) {
      const request = { ...defer(), ...data };
      this.calls[kind].push(request);
      return request.promise;
    },
  };
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => { throw new Error("Настоящий fetch запрещён"); };
  globalThis.parcelCloseFixture = fixture;
  let screen;
  let card;
  let target = id;

  async function refreshView() {
    globalThis.__sh = screen.state;
    await screen.settle();
    const child = all(screen.tree).find(node => typeof node.type === "function" && node.props?.parcel?.id === target);
    if (!child) {
      card?.unmount();
      card = undefined;
      return;
    }
    if (!card || card.props.parcel.id !== target) {
      card?.unmount();
      card = mount(child.type, child.props);
    } else {
      card.props = child.props;
    }
    globalThis.__sh = card.state;
    card.render();
    await card.settle();
  }

  try {
    const Screen = await bundleComponent("src/screens/AdminParcelsScreen.tsx", { mocks: {
      "react-router-dom": "export const useNavigate = () => () => {};",
      "/api/admin": [
        'export const fetchAdminParcels = options => globalThis.parcelCloseFixture.send("lists", { options });',
        'export const adminCloseParcel = (...args) => globalThis.parcelCloseFixture.send("close", { legacy: args });',
        'export const releaseParcelCourier = (...args) => globalThis.parcelCloseFixture.send("other", { args });',
        "export const adminCancelParcel = releaseParcelCourier;",
      ].join("\n"),
      "/api/client": [
        "export const ApiError = globalThis.parcelCloseFixture.ApiError;",
        "export const getAccountSession = () => globalThis.parcelCloseFixture.owner;",
        "export const getSessionGeneration = () => getAccountSession()?.generation ?? '';",
        "export const isAccountSession = owner => owner.generation === getSessionGeneration() && owner.userId === getAccountSession()?.userId;",
        "export const apiCommand = (path, owner, opts) => {",
        '  const kind = opts.method === "POST" ? "close" : "checks";',
        "  return globalThis.parcelCloseFixture.send(kind, { path, owner, opts });",
        "};",
      ].join("\n"),
      "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
      "/i18n/lang": langMock(),
    } });
    screen = mount(Screen);
    await screen.settle();
    if (typeof screen.tree.type === "function") {
      const { type, props } = screen.tree;
      screen.unmount();
      screen = mount(type, props);
      await screen.settle();
    }
    fixture.calls.lists[0].resolve(listing(...rows));
    await refreshView();

    await check({
      fixture,
      get tree() { return card?.tree; },
      allButtons(label) { return all(card?.tree).filter(node => node.type === "button" && text(node).trim() === label); },
      refreshView,
      async filter(value, parcelId = target) {
        target = parcelId;
        ofType(screen.tree, "AdminFilterChips")[0].props.onChange(value);
        await refreshView();
      },
      async click(label) {
        const hit = button(card?.tree, label);
        assert.ok(hit, `Нет кнопки: ${label}`);
        assert.equal(Boolean(hit.props.disabled), false);
        void hit.props.onClick();
        await refreshView();
      },
      async reason(value) {
        ofType(card?.tree, "textarea")[0].props.onChange({ target: { value } });
        await refreshView();
      },
      radio(label) {
        return ofType(card?.tree, "button").find(node => node.props.role === "radio" && text(node).includes(label));
      },
    });
  } finally {
    card?.unmount();
    screen?.unmount();
    delete globalThis.parcelCloseFixture;
    globalThis.fetch = originalFetch;
  }
}

async function beginClose(view) {
  await view.click("Закрыть вручную");
  await view.click("Подтвердить");
  return view.fixture.calls.close[0];
}

function assertCloseCommand(request, status, reason) {
  assert.equal(request.path, "/admin/parcels/58/close");
  assert.deepEqual(request.owner, { generation: "parcel-admin-a", userId: 12 });
  assert.equal(request.opts.method, "POST");
  assert.equal(request.opts.oneShot, true);
  assert.deepEqual(JSON.parse(request.opts.body), { status, reason });
}

await checks.test("новое открытие сбрасывает выбор и причину, пустая причина допустима", async () => {
  await withScreen(async view => {
    await view.click("Закрыть вручную");
    await view.click("Всё-таки доставлена");
    await view.reason("старый черновик");
    await view.click("Отмена");
    await view.click("Закрыть вручную");
    assert.equal(view.radio("Вернулась отправителю").props["aria-checked"], true);
    assert.equal(ofType(view.tree, "textarea")[0].props.value, "");
    await view.click("Подтвердить");
    const { calls } = view.fixture;
    assertCloseCommand(calls.close[0], "returned", "");
    calls.close[0].resolve({ ok: true, status: "returned", reason: "" });
    await view.refreshView();
    assert.equal(calls.close.length, 1);
    assert.equal(calls.checks.length, 0);
    assert.equal(calls.lists.length, 2);
  });
});

await checks.test("известный 401 сохраняет черновик, автоматического повтора и чтения нет", async () => {
  await withScreen(async view => {
    await view.click("Закрыть вручную");
    await view.reason("  Синтетический черновик  ");
    await view.click("Подтвердить");
    const { calls } = view.fixture;
    assertCloseCommand(calls.close[0], "returned", "Синтетический черновик");
    calls.close[0].reject(new TestApiError(401));
    await view.refreshView();
    assert.equal(ofType(view.tree, "textarea")[0].props.value, "  Синтетический черновик  ");
    assert.match(text(view.tree), /Синтетический отказ 401/);
    assert.deepEqual([calls.close.length, calls.checks.length, calls.lists.length], [1, 0, 1]);
  });
});

await checks.test("неизвестный исход блокирует старую кнопку и сохраняется при смене фильтра", async () => {
  await withScreen(async view => {
    await view.click("Закрыть вручную");
    await view.reason("Причина останется");
    const sameButton = button(view.tree, "Подтвердить").props.onClick;
    void sameButton();
    void sameButton();
    await view.refreshView();
    const { calls } = view.fixture;
    assert.equal(calls.close.length, 1);
    calls.close[0].reject(new TestApiError(503));
    await view.refreshView();
    assert.deepEqual([calls.close.length, calls.checks.length, calls.lists.length], [1, 0, 1]);
    void sameButton();
    await view.filter("delivered");
    await view.filter("active");
    assert.match(text(view.tree), /Причина останется/);
    assert.equal(view.allButtons("Подтвердить").length, 0);
    assert.equal(view.allButtons("Закрыть вручную").length, 0);

    await view.click("Проверить статус");
    const first = calls.checks[0];
    assert.equal(first.path, "/admin/parcels?limit=300");
    assert.equal(first.opts.method, "GET");
    assert.equal(first.opts.oneShot, true);
    assert.deepEqual(first.owner, calls.close[0].owner);
    first.resolve(listing({ ...active, id: id + 1, status: "returned" }));
    await view.refreshView();
    assert.match(text(view.tree), /не найдена в загруженном списке/);
    assert.equal(view.allButtons("Закрыть вручную").length, 0);

    await view.click("Проверить статус");
    calls.checks[1].resolve(listing(active));
    await view.refreshView();
    assert.match(text(view.tree), /Текущий статус доставки/);
    assert.equal(view.allButtons("Закрыть вручную").length, 0);

    await view.click("Проверить статус");
    calls.checks[2].reject(new TestApiError(503));
    await view.refreshView();
    assert.match(text(view.tree), /Не получилось проверить статус/);
    assert.equal(view.allButtons("Закрыть вручную").length, 0);

    await view.click("Проверить статус");
    calls.checks[3].resolve(listing({ ...active, status: "returned" }));
    await view.refreshView();
    assert.equal(ofType(view.tree, "StatusPillParcel")[0].props.status, "returned");
    assert.equal(view.allButtons("Проверить статус").length, 0);
    assert.equal(view.allButtons("Закрыть вручную").length, 0);
    assert.deepEqual([calls.close.length, calls.checks.length, calls.lists.length, calls.other.length], [1, 4, 1, 0]);
  });
});

await checks.test("битое подтверждение и таймаут требуют только ручной сверки", async () => {
  for (const outcome of [{ ok: true, status: "delivered" }, null, new TestApiError(0), new TestApiError(408)]) {
    await withScreen(async view => {
      const post = await beginClose(view);
      if (outcome instanceof Error) post.reject(outcome);
      else post.resolve(outcome);
      await view.refreshView();
      assert.ok(button(view.tree, "Проверить статус"));
      assert.deepEqual([view.fixture.calls.close.length, view.fixture.calls.checks.length, view.fixture.calls.lists.length], [1, 0, 1]);
    });
  }
});

await checks.test("запоздалый ответ проверки и старая команда не действуют после смены сеанса", async () => {
  await withScreen(async view => {
    await view.click("Закрыть вручную");
    const sameButton = button(view.tree, "Подтвердить").props.onClick;
    void sameButton();
    await view.refreshView();
    const { calls } = view.fixture;
    calls.close[0].reject(new TestApiError(0));
    await view.refreshView();
    await view.click("Проверить статус");
    view.fixture.owner = { generation: "parcel-admin-b", userId: 99 };
    calls.checks[0].resolve(listing({ ...active, status: "delivered" }));
    await view.refreshView();
    assert.equal(ofType(view.tree, "StatusPillParcel")[0].props.status, "in_transit");
    void sameButton();
    assert.equal(calls.close.length, 1);
  });
});

await checks.test("старую дату вручения не показывают на закрытой возвратом карточке", async () => {
  const oldDate = "2026-10-10T08:30:00Z";
  await withScreen(async view => {
    await view.filter("", id + 1);
    assert.doesNotMatch(text(view.tree), /Доставлена 2026-10-10/);
    assert.equal(view.allButtons("Закрыть вручную").length, 0);
    await view.filter("", id + 2);
    assert.match(text(view.tree), /Доставлена 2026-10-10/);
  }, [active, { ...active, id: id + 1, status: "returned", delivered_at: oldDate },
    { ...active, id: id + 2, status: "delivered", delivered_at: oldDate }]);
});

checks.done();
