import assert from "node:assert/strict";
import { resolve } from "node:path";
import { ROOT, all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const screenDir = process.argv[2] ?? resolve(ROOT, "src/screens");
const debt = (id, driverId = id) => ({
  debt_id: id, driver_id: driverId, driver_name: "Синтетический водитель", driver_phone: "",
  amount_kop: 12000, amount: 120, weeks: ["2026-W51"], declared_at: null,
});
const payment = {
  payment_id: 19, purpose: "boost", amount: 90, payer_name: "Синтетический плательщик",
  payer_phone: "", note: "", created_at: "2026-12-21",
};
const summary = count => ({
  donate: { count, sum_rub: 0 }, boost: { count: 0, sum_rub: 0 }, support: { count: 0, sum_rub: 0 },
});

class TestApiError extends Error {
  constructor(status) {
    super("Синтетическая ошибка");
    this.status = status;
  }
}

async function withScreen(scenario, file = "AdminPaymentRequestsScreen.tsx") {
  const fixture = {
    generation: "admin-a",
    reads: { payments: [], summary: [], debts: [] },
    actions: [],
    read(queue, signal) {
      return new Promise((resolve, reject) => this.reads[queue].push({ signal, resolve, reject }));
    },
    action(action, ...args) {
      return new Promise((resolve, reject) => this.actions.push({ action, args, resolve, reject }));
    },
  };
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => { throw new Error("Настоящий fetch запрещён"); };
  globalThis.adminQueueFixture = fixture;
  let outer;
  let active;
  const cards = [];

  function render(harness) {
    globalThis.__sh = harness.state;
    return harness.render();
  }

  async function refresh() {
    globalThis.__sh = active.state;
    await active.settle();
  }

  function remount() {
    if (active && active !== outer) active.unmount();
    const root = render(outer);
    active = typeof root.type === "function" && root.props.generation ? mount(root.type, root.props) : outer;
    if (active !== outer) render(active);
  }

  try {
    const Screen = await bundleComponent(resolve(screenDir, file), {
      real: ["/utils/adminPaymentQueue", "/utils/debtAlready"],
      mocks: {
        "react-router-dom": "export const useNavigate=()=>()=>{};",
        "/api/admin": [
          'export const fetchPendingPayments=signal=>globalThis.adminQueueFixture.read("payments",signal);',
          'export const fetchPaymentsSummary=signal=>globalThis.adminQueueFixture.read("summary",signal);',
          'export const fetchAdminDebts=signal=>globalThis.adminQueueFixture.read("debts",signal);',
          ...["confirmPayment", "rejectPayment", "confirmDebt", "rejectDebt", "forgiveDebt"].map(
            name => `export const ${name}=(...args)=>globalThis.adminQueueFixture.action("${name}",...args);`,
          ),
        ].join("\n"),
        "/api/client": [
          "export const ApiError=globalThis.adminQueueError;",
          "export const getSessionGeneration=()=>globalThis.adminQueueFixture.generation;",
        ].join("\n"),
        "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
        "/i18n/lang": langMock(),
      },
    });
    outer = mount(Screen);
    remount();

    await scenario({
      fixture,
      refresh,
      remount,
      tree: () => active.tree,
      errors: () => ofType(active.tree, "ListedError"),
      cards: () => all(active.tree).filter(node => node.props?.debt),
      openCard(driverId) {
        const node = all(active.tree).find(item => item.props?.debt?.driver_id === driverId);
        assert.ok(node, "карточка водителя видна");
        const card = mount(node.type, node.props);
        cards.push(card);
        render(card);
        return card;
      },
    });
  } finally {
    for (const card of cards) card.unmount();
    active?.unmount();
    if (outer !== active) outer?.unmount();
    delete globalThis.adminQueueFixture;
    globalThis.fetch = originalFetch;
  }
}

globalThis.adminQueueError = TestApiError;

await checks.test("ошибка долгов при пустых платежах видна отдельно, повторяет один GET", async () => {
  await withScreen(async ({ fixture, refresh, tree, errors }) => {
    fixture.reads.payments[0].resolve([]);
    fixture.reads.summary[0].resolve(summary(0));
    fixture.reads.debts[0].reject(new TestApiError(503));
    await refresh();
    assert.equal(ofType(tree(), "ListedEmpty").length, 0);
    assert.equal(errors().length, 1);
    assert.match(errors()[0].props.message, /долги за такси/);
    errors()[0].props.onRetry();
    assert.deepEqual(Object.values(fixture.reads).map(queue => queue.length), [1, 1, 2]);
    fixture.reads.debts[1].resolve([]);
    await refresh();
    assert.equal(ofType(tree(), "ListedEmpty").length, 1);
  });
});

await checks.test("пустое тело сводки — ошибка сводки, нулевая сводка — успех", async () => {
  await withScreen(async ({ fixture, refresh, tree, errors }) => {
    fixture.reads.payments[0].resolve([]);
    fixture.reads.debts[0].resolve([]);
    fixture.reads.summary[0].resolve(null);
    await refresh();
    assert.equal(errors().length, 1);
    assert.match(errors()[0].props.message, /сводку оплат/);
    errors()[0].props.onRetry();
    assert.deepEqual(Object.values(fixture.reads).map(queue => queue.length), [1, 2, 1]);
    fixture.reads.summary[1].resolve(summary(0));
    await refresh();
    assert.equal(errors().length, 0);
    assert.match(text(tree()), /0 чел\./);
  });
});

await checks.test("запаздывающие успех и ошибка не заменяют новый список долгов", async () => {
  await withScreen(async ({ fixture, refresh, cards, errors }) => {
    fixture.reads.payments[0].resolve([]);
    fixture.reads.summary[0].resolve(summary(0));
    fixture.reads.debts[0].reject(new TestApiError(403));
    await refresh();
    const retry = errors()[0].props.onRetry;
    retry();
    retry();
    retry();
    assert.equal(fixture.reads.debts[1].signal.aborted, true);
    assert.equal(fixture.reads.debts[2].signal.aborted, true);
    fixture.reads.debts[3].resolve([debt(8)]);
    await refresh();
    fixture.reads.debts[1].resolve([debt(5)]);
    fixture.reads.debts[2].reject(new TestApiError(500));
    await refresh();
    assert.deepEqual(cards().map(card => card.props.debt.debt_id), [8]);
    assert.equal(errors().length, 0);
  });
});

await checks.test("успех платежа инвалидирует старую сводку и перечитывает платежи", async () => {
  await withScreen(async ({ fixture, refresh, tree }) => {
    fixture.reads.payments[0].resolve([payment]);
    fixture.reads.debts[0].resolve([]);
    await refresh();
    const confirmation = button(tree(), "Подтвердить").props.onClick();
    fixture.actions[0].resolve({ payment_id: payment.payment_id, status: "succeeded" });
    await confirmation;
    assert.equal(fixture.reads.summary[0].signal.aborted, true);
    assert.deepEqual(Object.values(fixture.reads).map(queue => queue.length), [2, 2, 1]);
    fixture.reads.payments[1].resolve([]);
    fixture.reads.summary[1].resolve(summary(4));
    fixture.reads.summary[0].resolve(summary(999));
    await refresh();
    assert.equal(button(tree(), "Подтвердить"), undefined);
    assert.match(text(tree()), /4 чел\./);
    assert.doesNotMatch(text(tree()), /999/);
  });
});

await checks.test("обновление рядом не разблокирует текущую операцию по группе долга", async () => {
  await withScreen(async ({ fixture, refresh, cards, openCard, tree }) => {
    fixture.reads.payments[0].resolve([]);
    fixture.reads.summary[0].resolve(summary(0));
    fixture.reads.debts[0].resolve([debt(10), debt(20)]);
    await refresh();
    const first = openCard(10);
    const firstCommand = button(first.tree, "Подтвердить").props.onClick();
    const second = openCard(20);
    const secondCommand = button(second.tree, "Отклонить").props.onClick();
    fixture.actions[1].resolve({ ok: true, status: "unpaid" });
    await secondCommand;
    await refresh();
    assert.equal(cards().length, 0);
    fixture.reads.debts[1].resolve([debt(11, 10), debt(20)]);
    await refresh();
    const newFirst = openCard(10);
    const activeControl = button(newFirst.tree, "Подтвердить");
    assert.equal(activeControl.props.disabled, true);
    await activeControl.props.onClick();
    assert.equal(fixture.actions.length, 2);
    fixture.actions[0].resolve({ ok: true, status: "paid", already: true });
    await firstCommand;
    fixture.reads.debts[2].resolve([debt(20)]);
    await refresh();
    assert.deepEqual(cards().map(card => card.props.debt.debt_id), [20]);
    assert.match(text(tree()), /Долг уже закрыт/);
  });
});

await checks.test("поздняя команда прежнего владельца не обновляет очередь", async () => {
  await withScreen(async ({ fixture, refresh, remount, tree }) => {
    fixture.reads.payments[0].resolve([payment]);
    fixture.reads.debts[0].resolve([]);
    fixture.reads.summary[0].resolve(summary(0));
    await refresh();
    const request = button(tree(), "Подтвердить").props.onClick();
    fixture.generation = "admin-b";
    fixture.actions[0].resolve({ payment_id: payment.payment_id, status: "succeeded" });
    await request;
    assert.deepEqual(Object.values(fixture.reads).map(queue => queue.length), [1, 1, 1]);
    remount();
    fixture.reads.payments[1].resolve([]);
    fixture.reads.debts[1].resolve([]);
    fixture.reads.summary[1].resolve(summary(0));
    await refresh();
    assert.equal(button(tree(), "Подтвердить"), undefined);
    assert.equal(ofType(tree(), "ListedEmpty").length, 1);
  });
});

await checks.test("404 отдельной очереди долгов показывает ошибку, а не пустой список", async () => {
  await withScreen(async ({ fixture, refresh, tree, errors }) => {
    fixture.reads.debts[0].reject(new TestApiError(404));
    await refresh();
    assert.equal(ofType(tree(), "ListedEmpty").length, 0);
    assert.equal(errors().length, 1);
    errors()[0].props.onRetry();
    assert.deepEqual(Object.values(fixture.reads).map(queue => queue.length), [0, 0, 2]);
    fixture.reads.debts[1].resolve([]);
    await refresh();
    assert.equal(ofType(tree(), "ListedEmpty").length, 1);
  }, "AdminDebtsScreen.tsx");
});

delete globalThis.adminQueueError;
checks.done();
