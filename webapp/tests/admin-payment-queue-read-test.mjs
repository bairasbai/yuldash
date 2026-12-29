import assert from "node:assert/strict";
import { resolve } from "node:path";
import { ROOT, all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const screenDir = process.argv[2] ?? resolve(ROOT, "src/screens");
const debt = (id, driverId = id) => ({
  debt_id: id, driver_id: driverId, driver_name: "Синтетический водитель", driver_phone: "",
  amount_kop: 12345, amount: 123, weeks: ["2026-W51"], declared_at: null,
});
const payment = {
  payment_id: 19, purpose: "boost", amount: 90, payer_name: "Синтетический плательщик",
  payer_phone: "", note: "", created_at: "2026-12-21",
};
const summary = count => ({
  donate: { count, sum_rub: 0 }, boost: { count: 0, sum_rub: 0 }, support: { count: 0, sum_rub: 0 },
});
const groupPath = "/admin/debts/10/forgive-group";
const group = {
  debt_id: 10, amount_kop: 1225,
  debts: [
    { debt_id: 5, amount_kop: 510, week: "2026-W50" },
    { debt_id: 10, amount_kop: 715, week: "2026-W51" },
  ],
};
const groupReceipt = { ok: true, status: "paid", debt_ids: [5, 10], forgiven_kop: 1225 };
const listedGroupDebt = (preview = group) => ({
  ...debt(preview.debt_id),
  amount_kop: preview.amount_kop,
  amount: Math.floor(preview.amount_kop / 100),
  weeks: [...new Set(preview.debts.map(row => row.week).filter(Boolean))],
});

class TestApiError extends Error {
  constructor(status, code = "") {
    super("Синтетическая ошибка");
    this.status = status;
    this.code = code;
  }
}

const clientMock = [
  "export const ApiError=globalThis.adminQueueError;",
  "export const getSessionGeneration=()=>globalThis.adminQueueFixture.generation;",
  "export const apiGet=(...args)=>globalThis.adminQueueFixture.preview(...args);",
  'export const apiPost=(...args)=>globalThis.adminQueueFixture.action("forgiveDebtGroup",...args);',
].join("\n");

async function withScreen(scenario, file = "AdminPaymentRequestsScreen.tsx") {
  const fixture = {
    generation: "admin-a",
    reads: { payments: [], summary: [], debts: [] },
    previews: [],
    actions: [],
    read(queue, signal) {
      return new Promise((resolve, reject) => this.reads[queue].push({ signal, resolve, reject }));
    },
    preview(path, options) {
      return new Promise((resolve, reject) => this.previews.push({ path, options, resolve, reject }));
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
      real: ["/utils/adminPaymentQueue", "/utils/debtAlready", "/utils/taxiRequest", "/utils/format",
        "/api/adminDebtForgiveness", "./AdminPaymentRequestsScreen"],
      mocks: {
        "./ConsentsScreen": "export const SubHeader='SubHeader';",
        "/components/adminUi": ["AdminIntro", "AdminStatCard", "ListedEmpty", "ListedError", "ListedLoading"]
          .map(name => `export const ${name}="${name}";`).join("\n"),
        "react-router-dom": "export const useNavigate=()=>()=>{};",
        "/api/admin": [
          'export const fetchPendingPayments=signal=>globalThis.adminQueueFixture.read("payments",signal);',
          'export const fetchPaymentsSummary=signal=>globalThis.adminQueueFixture.read("summary",signal);',
          'export const fetchAdminDebts=signal=>globalThis.adminQueueFixture.read("debts",signal);',
          ...["confirmPayment", "rejectPayment", "confirmDebt", "rejectDebt"].map(
            name => `export const ${name}=(...args)=>globalThis.adminQueueFixture.action("${name}",...args);`,
          ),
        ].join("\n"),
        "/api/client": clientMock,
        "./client": clientMock,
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
    fixture.reads.debts[0].reject(new TestApiError(503));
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
    fixture.reads.debts[2].reject(new TestApiError(403));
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
    assert.deepEqual(fixture.actions.map(({ action, args }) => [action, ...args.slice(0, -1)]), [
      ["confirmDebt", 10, 12345],
      ["rejectDebt", 20, 12345],
    ]);
    fixture.actions[1].resolve({ ok: true, status: "unpaid", unpaid_kop: 12345 });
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
    fixture.actions[0].resolve({ ok: true, status: "paid", already: true, paid_kop: 0 });
    await firstCommand;
    fixture.reads.debts[2].resolve([debt(20)]);
    await refresh();
    assert.deepEqual(cards().map(card => card.props.debt.debt_id), [20]);
    assert.match(text(tree()), /Долг уже закрыт/);
  });
});

await checks.test("нулевая сумма ответа требует свежего чтения и отзывает старую карточку", async () => {
  await withScreen(async ({ fixture, refresh, openCard, cards, tree }) => {
    fixture.reads.debts[0].resolve([debt(10)]);
    await refresh();
    const staleClick = button(openCard(10).tree, "Подтвердить").props.onClick;
    const request = staleClick();
    const { beforePost } = fixture.actions[0].args.at(-1);
    assert.doesNotThrow(beforePost);
    fixture.actions[0].resolve({ ok: true, status: "paid", paid_kop: 0 });
    await refresh();
    assert.equal(cards().length, 0);
    assert.equal(fixture.reads.debts.length, 2);
    assert.throws(beforePost, /snapshot changed/);
    await staleClick();
    fixture.reads.debts[1].reject(new TestApiError(503));
    await request;
    await refresh();
    assert.match(text(tree()), /Результат не подтверждён/);
    await staleClick();
    assert.equal(fixture.actions.length, 1);
  }, "AdminDebtsScreen.tsx");
});

await checks.test("потерянный ответ и одобрение другого долга оставляют оба уведомления", async () => {
  await withScreen(async ({ fixture, refresh, openCard, tree }) => {
    fixture.reads.payments[0].resolve([]);
    fixture.reads.summary[0].resolve(summary(0));
    fixture.reads.debts[0].resolve([debt(10), debt(20)]);
    await refresh();
    const unknown = button(openCard(10).tree, "Подтвердить").props.onClick();
    const approved = button(openCard(20).tree, "Подтвердить").props.onClick();
    fixture.actions[0].reject(new TestApiError(401));
    await refresh();
    fixture.actions[1].resolve({ ok: true, status: "paid", paid_kop: 12345 });
    await approved;
    fixture.reads.debts[2].resolve([debt(10)]);
    await unknown;
    await refresh();
    assert.equal(fixture.actions.length, 2);
    const notices = all(tree()).filter(node => node.props?.role === "status").map(text);
    assert.equal(notices.length, 2);
    assert.ok(notices.some(msg => msg.includes("Результат не подтверждён")));
  });
});

await checks.test("чужая квитанция платежа обновляет список и сводку, без повтора", async () => {
  await withScreen(async ({ fixture, refresh, tree }) => {
    fixture.reads.payments[0].resolve([payment]);
    fixture.reads.summary[0].resolve(summary(0));
    fixture.reads.debts[0].resolve([]);
    await refresh();
    const staleClick = button(tree(), "Подтвердить").props.onClick;
    const request = staleClick();
    fixture.actions[0].resolve({ payment_id: payment.payment_id + 1, status: "succeeded" });
    await refresh();
    assert.deepEqual(Object.values(fixture.reads).map(queue => queue.length), [2, 2, 1]);
    fixture.reads.payments[1].resolve([payment]);
    fixture.reads.summary[1].resolve(summary(0));
    await request;
    await refresh();
    assert.match(text(tree()), /Результат не подтверждён/);
    await staleClick();
    assert.equal(fixture.actions.length, 1);
    const declined = button(tree(), "Отклонить").props.onClick();
    assert.equal(fixture.actions[1].action, "rejectPayment");
    fixture.actions[1].resolve({ payment_id: payment.payment_id, status: "canceled" });
    await declined;
    fixture.reads.payments[2].resolve([]);
  });
});

await checks.test("зависшее сверочное чтение долга прерывается, свежий список открывается по запросу", async () => {
  await withScreen(async ({ fixture, refresh, openCard, tree, errors }) => {
    fixture.reads.debts[0].resolve([debt(10)]);
    await refresh();
    const originalSetTimeout = globalThis.setTimeout;
    globalThis.setTimeout = (fn, ms, ...args) => originalSetTimeout(fn, ms === 12_000 ? 50 : ms, ...args);
    try {
      const request = button(openCard(10).tree, "Отклонить").props.onClick();
      fixture.actions[0].reject(new TestApiError(503));
      await request;
      await refresh();
      assert.equal(fixture.reads.debts[1].signal.aborted, true);
      assert.equal(fixture.actions.length, 1);
      assert.match(text(tree()), /Результат не подтверждён/);
    } finally {
      globalThis.setTimeout = originalSetTimeout;
    }
    const retry = errors()[0].props.onRetry();
    fixture.reads.debts[2].resolve([debt(10)]);
    await retry;
    await refresh();
    assert.equal(button(openCard(10).tree, "Отклонить").props.disabled, false);
  }, "AdminDebtsScreen.tsx");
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

const queueFiles = ["AdminPaymentRequestsScreen.tsx", "AdminDebtsScreen.tsx"];
const deniedMessage = /Доступ к заявкам на оплату закрыт\./;
const readCounts = fixture => Object.values(fixture.reads).map(queue => queue.length);

function assertDenied(tree, cards) {
  assert.match(text(tree), deniedMessage);
  assert.equal(cards().length, 0, "карточки с данными скрыты");
  assert.equal(button(tree, "Подтвердить"), undefined);
  assert.equal(button(tree, "Отклонить"), undefined);
  assert.equal(ofType(tree, "input").length, 0, "форма списания скрыта");
  assert.doesNotMatch(text(tree), /Синтетический плательщик|Синтетический водитель|777 чел\./);
  assert.equal(ofType(tree, "SubHeader").length, 1, "заголовок с возвратом сохранён");
}

async function refreshCard(card) {
  globalThis.__sh = card.state;
  await card.settle();
}

async function loadGroup(fixture, card, preview = group) {
  const load = button(card.tree, "Списать долг").props.onClick();
  fixture.previews.at(-1).resolve(preview);
  await load;
  await refreshCard(card);
}

async function enterReason(card) {
  ofType(card.tree, "input")[0].props.onChange({ target: { value: "  Синтетическая причина  " } });
  await refreshCard(card);
}

async function actionClick(context, action) {
  if (action.endsWith("Payment")) {
    return button(context.tree(), action === "confirmPayment" ? "Подтвердить" : "Отклонить").props.onClick;
  }
  const card = context.openCard(10);
  if (action === "forgiveDebtGroup") {
    await loadGroup(context.fixture, card);
    await enterReason(card);
  }
  return button(card.tree, action === "confirmDebt" ? "Подтвердить" : action === "rejectDebt" ? "Отклонить" : "Списать группу").props.onClick;
}

for (const [change, updatedGroup] of [
  ["суммы", {
    ...group, amount_kop: group.amount_kop + 1,
    debts: group.debts.map(row => row.debt_id === 10 ? { ...row, amount_kop: row.amount_kop + 1 } : row),
  }],
  ["недель", {
    ...group,
    debts: group.debts.map(row => row.debt_id === 5 ? { ...row, week: "2026-W49" } : row),
  }],
]) {
  for (const screen of queueFiles) {
    await checks.test(screen + ": смена " + change + " до предпросмотра требует обновить очередь", async () => {
      await withScreen(async ({ fixture, refresh, openCard, tree }) => {
        fixture.reads.debts[0].resolve([listedGroupDebt()]);
        await refresh();
        const card = openCard(10);
        const loading = button(card.tree, "Списать долг").props.onClick();
        fixture.previews.at(-1).resolve(updatedGroup);
        await refresh();
        await refreshCard(card);
        assert.equal(button(card.tree, "Списать группу"), undefined, "изменённая группа не открывается поверх старой карточки");
        assert.equal(fixture.actions.length, 0);
        assert.equal(fixture.reads.debts.length, 2);
        assert.match(text(tree()), /Состав или сумма долгов изменились/);
        fixture.reads.debts[1].resolve([listedGroupDebt(updatedGroup)]);
        await loading;
        await refresh();
        const fresh = openCard(10);
        await loadGroup(fixture, fresh, updatedGroup);
        assert.equal(button(fresh.tree, "Списать группу").props.disabled, true);
      }, screen);
    });
  }
}


await checks.test("предпросмотр с неверным ID представителя не открывает списание", async () => {
  await withScreen(async ({ fixture, refresh, openCard }) => {
    fixture.reads.debts[0].resolve([listedGroupDebt()]);
    await refresh();
    const card = openCard(10);
    const loading = button(card.tree, "Списать долг").props.onClick();
    fixture.previews.at(-1).resolve({
      ...group,
      debts: group.debts.map(row => row.debt_id === 5 ? { ...row, debt_id: 11 } : row),
    });
    await loading;
    await refreshCard(card);
    assert.equal(button(card.tree, "Списать группу"), undefined);
    assert.equal(fixture.actions.length, 0);
  });
});

await checks.test("списывается весь показанный состав с общей суммой и причиной", async () => {
  await withScreen(async ({ fixture, refresh, openCard, tree }) => {
    fixture.reads.debts[0].resolve([listedGroupDebt({ ...group, debts: [...group.debts].reverse() })]);
    await refresh();
    const card = openCard(10);
    const load = button(card.tree, "Списать долг").props.onClick();
    await refreshCard(card);
    assert.equal(ofType(card.tree, "ListedLoading").length, 1);
    assert.equal(button(card.tree, "Списать группу"), undefined);
    const [preview] = fixture.previews;
    assert.equal(preview.path, groupPath);
    assert.equal(preview.options.cache, "no-store");
    preview.resolve(group);
    await load;
    await refreshCard(card);
    assert.deepEqual(ofType(card.tree, "li").map(text), ["№5 · 2026-W50 · 5,10 ₽", "№10 · 2026-W51 · 7,15 ₽"]);
    assert.match(text(card.tree), /Итого к списанию · 12,25 ₽/);
    assert.equal(button(card.tree, "Списать группу").props.disabled, true);
    await enterReason(card);
    const click = button(card.tree, "Списать группу").props.onClick;
    const result = click();
    await click();
    assert.equal(fixture.actions.length, 1, "повторный клик не отправляет команду");
    const [{ action, args: [path, body, options], resolve }] = fixture.actions;
    assert.equal(action, "forgiveDebtGroup");
    assert.equal(path, groupPath);
    assert.deepEqual(body, { debt_ids: [5, 10], amount_kop: 1225, reason: "Синтетическая причина" });
    assert.equal(options.oneShot, true);
    assert.doesNotThrow(options.beforePost);
    resolve({ ...groupReceipt, debt_ids: [10, 5] });
    await result;
    assert.equal(fixture.reads.debts.length, 2);
    fixture.reads.debts[1].resolve([]);
    await refresh();
    assert.match(text(tree()), /Группа долгов списана/);
  });
});

await checks.test("списание включает старый долг без недели", async () => {
  await withScreen(async ({ fixture, refresh, openCard }) => {
    const legacyGroup = {
      ...group,
      debts: group.debts.map(row => row.debt_id === 5 ? { ...row, week: "" } : row),
    };
    fixture.reads.debts[0].resolve([listedGroupDebt(legacyGroup)]);
    await refresh();
    const card = openCard(10);
    const load = button(card.tree, "Списать долг").props.onClick();
    fixture.previews.at(-1).resolve(legacyGroup);
    await load;
    await refreshCard(card);
    assert.deepEqual(ofType(card.tree, "li").map(text), ["№5 · 5,10 ₽", "№10 · 2026-W51 · 7,15 ₽"]);
    await enterReason(card);
    const result = button(card.tree, "Списать группу").props.onClick();
    assert.deepEqual(fixture.actions[0].args[1].debt_ids, [5, 10]);
    assert.equal(fixture.actions[0].args[1].amount_kop, 1225);
    fixture.actions[0].resolve(groupReceipt);
    await result;
  });
});

for (const [label, receipt] of [
  ["подменён один ID", { ...groupReceipt, debt_ids: [6, 10] }],
  ["подменена сумма", { ...groupReceipt, forgiven_kop: 1226 }],
  ["повторяется ID", { ...groupReceipt, debt_ids: [10, 10] }],
  ["признак already", { ...groupReceipt, already: true }],
]) {
  await checks.test(`квитанция списания, ${label}, требует свежего чтения`, async () => {
    await withScreen(async context => {
      const { fixture, refresh, tree } = context;
      fixture.reads.debts[0].resolve([listedGroupDebt()]);
      await refresh();
      const click = await actionClick(context, "forgiveDebtGroup");
      const result = click();
      fixture.actions[0].resolve(receipt);
      await refresh();
      assert.equal(fixture.reads.debts.length, 2);
      fixture.reads.debts[1].resolve([listedGroupDebt()]);
      await result;
      await refresh();
      assert.match(text(tree()), /Результат не подтверждён/);
      assert.doesNotMatch(text(tree()), /Группа долгов списана/);
      await click();
      assert.equal(fixture.actions.length, 1);
    });
  });
}

for (const stage of ["GET", "POST"]) {
  await checks.test(`409 ${stage} состава закрывает форму и требует открыть её заново`, async () => {
    await withScreen(async ({ fixture, refresh, openCard, tree }) => {
      fixture.reads.debts[0].resolve([listedGroupDebt()]);
      await refresh();
      const card = openCard(10);
      const conflict = new TestApiError(409, "debt_group_changed");
      let pending;
      if (stage === "GET") {
        pending = button(card.tree, "Списать долг").props.onClick();
        fixture.previews.at(-1).reject(conflict);
      } else {
        await loadGroup(fixture, card);
        await enterReason(card);
        pending = button(card.tree, "Списать группу").props.onClick();
        fixture.actions.at(-1).reject(conflict);
      }
      await refresh();
      assert.equal(fixture.reads.debts.length, 2);
      assert.match(text(tree()), /Состав или сумма долгов изменились/);
      await refreshCard(card);
      assert.equal(ofType(card.tree, "input").length, 0);
      assert.equal(button(card.tree, "Списать группу"), undefined);
      fixture.reads.debts[1].resolve([listedGroupDebt()]);
      await pending;
      await refresh();
      const fresh = openCard(10);
      await loadGroup(fixture, fresh);
      assert.equal(ofType(fresh.tree, "input")[0].props.value, "");
      assert.equal(button(fresh.tree, "Списать группу").props.disabled, true);
      assert.equal(fixture.actions.length, stage === "GET" ? 0 : 1);
    });
  });
}

await checks.test("старый сервер и некорректный состав оставляют только повтор чтения", async () => {
  await withScreen(async ({ fixture, refresh, openCard }) => {
    fixture.reads.debts[0].resolve([listedGroupDebt()]);
    await refresh();
    const card = openCard(10);
    let load = button(card.tree, "Списать долг").props.onClick();
    fixture.previews.at(-1).reject(new TestApiError(404));
    await load;
    await refreshCard(card);
    load = ofType(card.tree, "ListedError")[0].props.onRetry();
    fixture.previews.at(-1).resolve({ ...group, amount_kop: 1226 });
    await load;
    await refreshCard(card);
    assert.equal(ofType(card.tree, "ListedError").length, 1);
    assert.equal(ofType(card.tree, "input").length, 0);
    assert.equal(button(card.tree, "Списать группу"), undefined);
    assert.deepEqual(fixture.previews.map(preview => preview.path), [groupPath, groupPath]);
    assert.equal(fixture.actions.length, 0);
  });
});

await checks.test("отменённый предпросмотр не возвращает форму и не отзывает доступ поздним 403", async () => {
  await withScreen(async ({ fixture, refresh, openCard, tree }) => {
    fixture.reads.debts[0].resolve([listedGroupDebt()]);
    await refresh();
    const card = openCard(10);
    const stale = button(card.tree, "Списать долг").props.onClick();
    await refreshCard(card);
    button(card.tree, "Отмена").props.onClick();
    await refreshCard(card);
    assert.equal(fixture.previews[0].options.signal.aborted, true);
    await loadGroup(fixture, card);
    fixture.previews[0].reject(new TestApiError(403));
    await stale;
    await refresh();
    await refreshCard(card);
    assert.doesNotMatch(text(tree()), deniedMessage);
    assert.equal(ofType(card.tree, "li").length, 2);
    assert.equal(fixture.actions.length, 0);
  });
});

await checks.test("текущий 403 предпросмотра отзывает доступ и старые обработчики", async () => {
  await withScreen(async ({ fixture, refresh, openCard, tree, cards }) => {
    fixture.reads.debts[0].resolve([listedGroupDebt()]);
    await refresh();
    const card = openCard(10);
    const open = button(card.tree, "Списать долг").props.onClick;
    const request = open();
    fixture.previews[0].reject(new TestApiError(403));
    await request;
    await refresh();
    assertDenied(tree(), cards);
    await open();
    assert.equal(fixture.previews.length, 1);
    assert.equal(fixture.actions.length, 0);
  });
});

await checks.test("новый снимок очереди отзывает предпросмотр даже при сохранении карточки с тем же ключом", async () => {
  await withScreen(async ({ fixture, refresh, openCard, cards }) => {
    fixture.reads.debts[0].resolve([listedGroupDebt(), debt(20)]);
    await refresh();
    const card = openCard(10);
    await loadGroup(fixture, card);
    await enterReason(card);
    const staleClick = button(card.tree, "Списать группу").props.onClick;

    const other = button(openCard(20).tree, "Подтвердить").props.onClick();
    fixture.actions[0].resolve({ ok: true, status: "paid", paid_kop: 12345 });
    await other;
    await staleClick();
    assert.equal(fixture.actions.length, 1);
    fixture.reads.debts[1].resolve([listedGroupDebt()]);
    await refresh();
    card.props = cards()[0].props;
    globalThis.__sh = card.state;
    card.render();
    await refreshCard(card);
    assert.equal(ofType(card.tree, "input").length, 0);
    assert.equal(button(card.tree, "Списать группу"), undefined);
    await loadGroup(fixture, card);
    assert.equal(ofType(card.tree, "input")[0].props.value, "");
    assert.equal(button(card.tree, "Списать группу").props.disabled, true);
    assert.equal(fixture.actions.length, 1);
  });
});

await checks.test("смена сессии отзывает подтверждение и скрывает позднюю квитанцию группы", async () => {
  await withScreen(async context => {
    const { fixture, refresh, tree, remount } = context;
    fixture.reads.debts[0].resolve([listedGroupDebt()]);
    await refresh();
    const click = await actionClick(context, "forgiveDebtGroup");
    const result = click();
    const action = fixture.actions[0];
    fixture.generation = "admin-b";
    assert.throws(action.args.at(-1).beforePost);
    action.resolve(groupReceipt);
    await result;
    await click();
    assert.deepEqual(readCounts(fixture), [1, 1, 1]);
    remount();
    fixture.reads.debts[1].resolve([listedGroupDebt()]);
    await refresh();
    assert.doesNotMatch(text(tree()), /Группа долгов списана/);
    assert.equal(fixture.actions.length, 1);
  });
});

for (const file of queueFiles) {
  const queues = file === queueFiles[0] ? ["payments", "summary", "debts"] : ["debts"];
  for (const deniedQueue of queues) {
    await checks.test(`${file}: текущий 403 GET ${deniedQueue} отзывает экран и конкурентные чтения`, async () => {
      await withScreen(async context => {
        const { fixture, refresh, tree, cards, remount } = context;
        const counts = readCounts(fixture);
        fixture.reads[deniedQueue][0].reject(new TestApiError(403));
        await refresh();
        assertDenied(tree(), cards);
        for (const queue of queues.filter(queue => queue !== deniedQueue)) {
          assert.equal(fixture.reads[queue][0].signal.aborted, true, `${queue} отменён общим scope`);
          fixture.reads[queue][0].resolve(queue === "payments" ? [payment] : queue === "debts" ? [debt(10)] : summary(777));
        }
        await refresh();
        assertDenied(tree(), cards);
        assert.deepEqual(readCounts(fixture), counts, "после отказа нет повторных GET");
        remount();
        for (const queue of queues) {
          assert.equal(fixture.reads[queue].length, 2, "новый mount читает заново");
          fixture.reads[queue][1].resolve(queue === "summary" ? summary(0) : []);
        }
        await refresh();
        assert.doesNotMatch(text(tree()), deniedMessage);
        assert.equal(ofType(tree(), "ListedEmpty").length, 1);
      }, file);
    });
  }

  const actions = file === queueFiles[0]
    ? ["confirmPayment", "rejectPayment", "confirmDebt", "rejectDebt", "forgiveDebtGroup"]
    : ["confirmDebt", "rejectDebt", "forgiveDebtGroup"];
  for (const action of actions) {
    await checks.test(`${file}: 403 ${action} скрывает данные и отзывает старую команду`, async () => {
      await withScreen(async context => {
        const { fixture, refresh, tree, cards, remount } = context;
        fixture.reads.payments[0]?.resolve([payment]);
        fixture.reads.summary[0]?.resolve(summary(777));
        fixture.reads.debts[0].resolve([action === "forgiveDebtGroup" ? listedGroupDebt() : debt(10)]);
        await refresh();
        const staleClick = await actionClick(context, action);
        const request = staleClick();
        assert.equal(fixture.actions[0].action, action);
        const { beforePost } = fixture.actions[0].args.at(-1);
        assert.doesNotThrow(beforePost, "настоящий guard разрешает текущий снимок");
        const counts = readCounts(fixture);
        fixture.actions[0].reject(new TestApiError(403));
        await request;
        await refresh();
        assertDenied(tree(), cards);
        assert.throws(beforePost, undefined, "guard запрещает повтор POST после отзыва");
        await staleClick();
        assert.equal(fixture.actions.length, 1, "сохранённый обработчик не отправляет POST");
        assert.deepEqual(readCounts(fixture), counts, "403 команды не запускает сверочные GET");
        fixture.generation = "admin-b";
        remount();
        for (const queue of queues) {
          assert.equal(fixture.reads[queue].length, 2);
          fixture.reads[queue][1].resolve(queue === "summary" ? summary(0) : []);
        }
        await refresh();
        assert.doesNotMatch(text(tree()), deniedMessage);
        await staleClick();
        assert.equal(fixture.actions.length, 1, "старый владелец не получает права нового");
      }, file);
    });
  }
}

await checks.test("403 сводки отменяет ожидающую команду и скрывает поздний успех", async () => {
  await withScreen(async context => {
    const { fixture, refresh, tree, cards } = context;
    fixture.reads.payments[0].resolve([payment]);
    fixture.reads.debts[0].resolve([debt(10)]);
    await refresh();
    const staleClick = button(tree(), "Подтвердить").props.onClick;
    const request = staleClick();
    const options = fixture.actions[0].args.at(-1);
    fixture.reads.summary[0].reject(new TestApiError(403));
    await refresh();
    assert.equal(options.signal.aborted, true, "ожидающий POST отменён");
    assert.throws(options.beforePost);
    fixture.actions[0].resolve({ payment_id: payment.payment_id, status: "succeeded" });
    await request;
    await refresh();
    assertDenied(tree(), cards);
    await staleClick();
    assert.equal(fixture.actions.length, 1);
    assert.deepEqual(readCounts(fixture), [1, 1, 1]);
  });
});

delete globalThis.adminQueueError;
checks.done();
