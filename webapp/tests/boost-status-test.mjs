import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const plan = { tier: "quick", title: "Синтетический тариф", price: 20, hours: 2 };
const ride = { id: 21, from_city: "Начало", to_city: "Конец", depart_at: null };
const testPaymentId = 71;
const manualResult = {
  status: "pending", method: "sbp_manual", payment_id: testPaymentId, amount: 20,
  payee: { phone: "synthetic", bank: "Synthetic", name: "Synthetic" },
};

class TestApiError extends Error {
  constructor(status) {
    super("Синтетическая ошибка");
    this.status = status;
  }
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

async function withScreen(check, language = "ru") {
  const fixture = {
    generation: "boost-account-a",
    ApiError: TestApiError,
    requests: { plans: [], rides: [], create: [], status: [] },
    request(kind, details) {
      const request = { ...deferred(), ...details };
      this.requests[kind].push(request);
      return request.promise;
    },
  };
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => { throw new Error("Реальные сетевые запросы запрещены"); };
  globalThis.boostFixture = fixture;

  let view;
  try {
    const Screen = await bundleComponent("src/screens/BoostScreen.tsx", {
      mocks: {
        "react-router-dom": "export const useLocation = () => ({state:null}), useNavigate = () => () => {};",
        "/api/boost": [
          'export const fetchBoostPlans = (signal) => globalThis.boostFixture.request("plans", { signal });',
          'export const createBoost = (rideId, tier) => globalThis.boostFixture.request("create", { rideId, tier });',
          'export const fetchPaymentStatus = (id, signal) => globalThis.boostFixture.request("status", { id, signal });',
        ].join("\n"),
        "/api/driver": 'export const fetchDriverRides = (status, signal) => globalThis.boostFixture.request("rides", { status, signal });',
        "/api/client": "export const getSessionGeneration = () => globalThis.boostFixture.generation, ApiError = globalThis.boostFixture.ApiError;",
        "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
        "/i18n/lang": langMock(language),
      },
    });
    view = mount(Screen);
    await view.settle();
    if (typeof view.tree.type === "function") {
      const { type, props } = view.tree;
      view.unmount();
      view = mount(type, props);
      await view.settle();
    }
    await check(view, fixture);
  } finally {
    view?.unmount();
    delete globalThis.boostFixture;
    globalThis.fetch = originalFetch;
  }
}

function click(view, label) {
  const target = button(view.tree, label);
  assert.ok(target, `Кнопка не найдена: ${label}`);
  assert.equal(Boolean(target.props.disabled), false);
  void target.props.onClick();
}

async function openPayment(view, fixture, result = manualResult, payLabel = "Оплатить и поднять") {
  fixture.requests.plans[0].resolve([plan]);
  fixture.requests.rides[0].resolve([ride]);
  await view.settle();
  click(view, payLabel);
  assert.deepEqual(fixture.requests.create.map(({ rideId, tier }) => ({ rideId, tier })), [
    { rideId: ride.id, tier: plan.tier },
  ]);
  fixture.requests.create[0].resolve(result);
  await view.settle();
  assert.equal(fixture.requests.status.length, 0, "проверка не начинается автоматически");
}

async function readPayment(view, fixture, outcome, label = "Я оплатил") {
  const before = fixture.requests.status.length;
  click(view, label);
  assert.equal(fixture.requests.status.length, before + 1);
  const request = fixture.requests.status.at(-1);
  assert.equal(request.id, testPaymentId);
  if (outcome instanceof Error) request.reject(outcome);
  else request.resolve(outcome === null ? null : { payment_id: testPaymentId, purpose: "boost", ...outcome });
  await view.settle();
}

await checks.test("сбой поездок отделён от пустого списка и повтор читает только поездки", async () => {
  await withScreen(async (view, fixture) => {
    fixture.requests.plans[0].resolve([plan]);
    fixture.requests.rides[0].reject(new TestApiError(503));
    await view.settle();
    assert.match(text(view.tree), /Не получилось загрузить активные поездки/);
    assert.doesNotMatch(text(view.tree), /Нет активных поездок|Опубликовать поездку/);
    click(view, "Повторить");
    await view.settle();
    assert.equal(fixture.requests.plans.length, 1);
    assert.equal(fixture.requests.rides.length, 2);
    fixture.requests.rides[1].resolve([]);
    await view.settle();
    assert.match(text(view.tree), /Нет активных поездок для поднятия/);
    assert.ok(button(view.tree, "Опубликовать поездку"));
    assert.equal(fixture.requests.create.length, 0);
    assert.equal(fixture.requests.status.length, 0);
  });
});

await checks.test("404 тарифов сохраняет заглушку Поднятие скоро", async () => {
  await withScreen(async (view, fixture) => {
    fixture.requests.plans[0].reject(new TestApiError(404));
    fixture.requests.rides[0].resolve([ride]);
    await view.settle();
    assert.match(text(view.tree), /Поднятие скоро/);
    assert.equal(fixture.requests.create.length, 0);
  });
});

function assertOnlyReadback(view, fixture) {
  assert.equal(ofType(view.tree, "SbpPay").length, 0, "Реквизиты СБП скрыты");
  assert.doesNotMatch(text(view.tree), /Переведи|20 ₽|Я оплатил|Оплатить и поднять/);
  assert.deepEqual(ofType(view.tree, "button").map(text), ["Проверить статус"]);
  const [header] = ofType(view.tree, "SubHeader");
  assert.equal(typeof header?.props.onBack, "function");
  assert.equal(fixture.requests.create.length, 1);
}

await checks.test("отмена скрывает реквизиты и сохраняет только проверку статуса", async () => {
  await withScreen(async (view, fixture) => {
    await openPayment(view, fixture);
    assert.equal(ofType(view.tree, "SbpPay").length, 1);
    await readPayment(view, fixture, { status: "canceled" });
    assert.match(text(view.tree), /Платёж отменён/);
    assertOnlyReadback(view, fixture);
    await readPayment(view, fixture, { status: "pending" }, "Проверить статус");
    assert.match(text(view.tree), /Платёж отменён/);
    assertOnlyReadback(view, fixture);
  });
});

await checks.test("необходимость возврата не предлагает оплату и сохраняется при сбое проверки", async () => {
  await withScreen(async (view, fixture) => {
    await openPayment(view, fixture);
    assert.equal(ofType(view.tree, "SbpPay").length, 1);
    await readPayment(view, fixture, { status: "refund_due" });
    assert.match(text(view.tree), /По платежу требуется возврат/);
    assertOnlyReadback(view, fixture);
    await readPayment(view, fixture, new TestApiError(503), "Проверить статус");
    assert.match(text(view.tree), /Не получилось проверить оплату/);
    assert.match(text(view.tree), /По платежу требуется возврат/);
    assertOnlyReadback(view, fixture);
  });
});

await checks.test("ручная проверка показывает ожидание и подтверждение уже созданного платежа", async () => {
  await withScreen(async (view, fixture) => {
    await openPayment(view, fixture);
    await readPayment(view, fixture, { status: "pending" });
    assert.match(text(view.tree), /Платёж ещё не подтверждён/);
    await readPayment(view, fixture, { status: "succeeded" });
    assert.ok(button(view.tree, "В кабинет водителя"));
    assert.equal(fixture.requests.create.length, 1);
  });
});

await checks.test("другой id, назначение или неизвестный статус не показывают успех", async () => {
  await withScreen(async (view, fixture) => {
    await openPayment(view, fixture);
    for (const reply of [
      { status: "succeeded", payment_id: testPaymentId + 1 },
      { status: "succeeded", purpose: "ad" },
      { status: "unknown_mapped_value" },
      null,
    ]) {
      await readPayment(view, fixture, reply);
      assert.match(text(view.tree), /Не удалось распознать ответ проверки/);
      assert.ok(button(view.tree, "Я оплатил"));
      assert.equal(button(view.tree, "В кабинет водителя"), undefined);
    }
  });
});

await checks.test("одна незавершённая ручная проверка и защита от старого сеанса", async () => {
  await withScreen(async (view, fixture) => {
    await openPayment(view, fixture);
    const handle = button(view.tree, "Я оплатил").props.onClick;
    void handle();
    void handle();
    assert.equal(fixture.requests.status.length, 1);
    fixture.generation = "boost-account-b";
    fixture.requests.status[0].resolve({ payment_id: testPaymentId, purpose: "boost", status: "succeeded" });
    await view.settle();
    assert.equal(button(view.tree, "В кабинет водителя"), undefined);
    void handle();
    assert.equal(fixture.requests.status.length, 1);
  });
});

await checks.test("подтверждение создания из прежнего сеанса не показывается и не проверяется", async () => {
  await withScreen(async (view, fixture) => {
    fixture.requests.plans[0].resolve([plan]);
    fixture.requests.rides[0].resolve([ride]);
    await view.settle();
    click(view, "Оплатить и поднять");
    fixture.generation = "boost-account-b";
    fixture.requests.create[0].resolve(manualResult);
    await view.settle();
    assert.equal(button(view.tree, "Я оплатил"), undefined);
    assert.equal(fixture.requests.status.length, 0);
  });
});

await checks.test("башкирская панель ожидания показывает статус и сохраняет ручную проверку", async () => {
  await withScreen(async (view, fixture) => {
    const returned = { status: "pending", method: "yookassa", payment_id: testPaymentId };
    await openPayment(view, fixture, returned, "Түләп күтәреү");
    await readPayment(view, fixture, { status: "canceled" }, "Түләүҙе тикшереү");
    assert.match(text(view.tree), /Түләү кире ҡағылды/);
    assert.deepEqual(ofType(view.tree, "button").map(text), ["Торошон тикшереү"]);
    assert.equal(fixture.requests.create.length, 1);
  }, "ba");
});

await checks.test("уход с экрана отменяет проверку и не показывает поздний успех", async () => {
  await withScreen(async (view, fixture) => {
    await openPayment(view, fixture);
    click(view, "Я оплатил");
    const request = fixture.requests.status[0];
    assert.equal(request.signal.aborted, false);
    view.unmount();
    assert.equal(request.signal.aborted, true);
    request.resolve({ payment_id: testPaymentId, purpose: "boost", status: "succeeded" });
    await view.settle();
    assert.equal(button(view.tree, "В кабинет водителя"), undefined);
  });
});

checks.done();
