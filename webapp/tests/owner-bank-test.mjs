import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const amount = await bundleComponent("src/api/ownerBankTest.ts", {
  exportName: "parseSettlementKop", real: ["/utils/format"], mocks: { "/client": "export const apiCommand = () => {};" },
});
const exact = await bundleComponent("src/utils/format.ts", { exportName: "kopExactLabel" });
const scope = "a".repeat(64);
const row = { id: 27, detached: true, blocked_reason: null, refundable_kop: 45000, payable_kop: 0,
  active: null, can_reauthorize: false, can_cancel_unsent: false };
const page = { test_scope: scope, items: [row], before: null, switches: null };

await checks.test("Сумма требует точных копеек и не допускает выход за остаток", () => {
  const max = Number.MAX_SAFE_INTEGER;
  assert.equal(amount("100,50", 10050), 10050);
  assert.equal(amount("100.01", 10050), 10001);
  assert.equal(amount("90071992547409.91", max), max);
  for (const malformed of ["0", "100.51", "1,005", "1e1", "NaN", "-10", "99999999999999999999999"]) {
    assert.equal(amount(malformed, 10050), null, malformed);
  }
  assert.equal(exact(max).replaceAll(/\s/g, ""), "90071992547409,91₽");
});

class OwnerFixtureError extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
    this.code = code;
  }
}
globalThis.OwnerBankFixtureApiError = OwnerFixtureError;

const panel = await bundleComponent("src/components/OwnerBankTestPanel.tsx", {
  exportName: "OwnerBankTestPanel",
  real: ["/utils/format"],
  mocks: {
    "/api/client": [
      "export const ApiError = globalThis.OwnerBankFixtureApiError;",
      "export const isAccountSession = () => globalThis.ownerBankFixture.active;",
    ].join("\n"),
    "/api/ownerBankTest": [
      "export const parseSettlementKop = (value, limit) => globalThis.ownerBankFixture.amount(value, limit);",
      "export const decodeBankCommand = (command) => JSON.parse(command.wire);",
      "export const getOwnerBankPage = (...args) => globalThis.ownerBankFixture.page(...args);",
      "export const getOwnerBankReceipt = (...args) => globalThis.ownerBankFixture.receipt(...args);",
      "export const sendOwnerBankCommand = (...args) => globalThis.ownerBankFixture.write(...args);",
      "export const changeOwnerBankPayout = () => { throw Error('Not used'); };",
    ].join("\n"),
    "/auth/AuthProvider": "export const useAuth = () => ({ user: { id: 7 } });",
    "/i18n/lang": langMock("ru"),
    "/utils/ownerBankPending": [
      "export const bankPendingOwner = (owner, scope) => ({ ...owner, scope });",
      "export const bankPendingOwnerActive = () => globalThis.ownerBankFixture.active;",
      "export const readBankPending = () => globalThis.ownerBankFixture.read();",
      "export const keepBankPending = (...args) => globalThis.ownerBankFixture.keep(...args);",
      "export const clearBankPending = (...args) => globalThis.ownerBankFixture.clear(...args);",
    ].join("\n"),
  },
});
const identity = { generation: "owner-fixture" };

await checks.test("Неизвестный ответ сохраняет UUID, восстановление читает квитанцию и повторяет то же тело", async () => {
  let waiting = null;
  let view;
  const calls = [];
  const operation = { id: "c".repeat(32), resource: "refunds", state: "queued", amount_kop: 1050 };
  globalThis.ownerBankFixture = {
    active: true, amount,
    page: async (_owner, _signal, selectedScope) => {
      assert.ok(selectedScope === undefined || selectedScope === scope);
      return page;
    },
    read: async () => waiting,
    keep: async (owner, command) => {
      assert.equal(owner.scope, scope);
      assert.equal(waiting, null);
      waiting = command;
      calls.push("keep");
      return true;
    },
    clear: async (owner, command) => {
      assert.equal(owner.scope, scope);
      assert.equal(command.wire, waiting.wire);
      waiting = null;
      calls.push("clear");
    },
    receipt: async (_owner, selectedScope, command) => {
      assert.equal(selectedScope, scope);
      assert.equal(command.wire, waiting.wire);
      calls.push("read");
      throw new OwnerFixtureError(404, "bank_command_receipt_missing");
    },
    write: async (_owner, selectedScope, command) => {
      assert.equal(selectedScope, scope);
      assert.equal(command.wire, waiting.wire);
      calls.push(command.wire);
      if (calls.filter(item => item.startsWith("{")).length === 1) throw new Error("reply lost");
      return operation;
    },
  };
  try {
    view = mount(panel, identity);
    await view.settle();
    assert.match(text(view.tree), /Новые выплаты на паузе/);
    assert.equal(button(view.tree, "Выплатить остаток"), undefined);
    button(view.tree, "Вернуть часть").props.onClick();
    await view.settle();
    ofType(view.tree, "input")[0].props.onChange({ currentTarget: { value: "10,50" } });
    await view.settle();
    button(view.tree, "Проверить сумму").props.onClick();
    await view.settle();
    assert.match(text(view.tree), /Тестовый возврат · 10,50 ₽/);
    const confirm = button(view.tree, "Подтвердить команду").props.onClick;
    confirm();
    confirm();
    await view.settle();
    assert.deepEqual(calls.map(item => item.startsWith("{") ? "write" : item), ["keep", "write", "read"]);
    assert.ok(waiting);
    assert.match(text(view.tree), /Исход команды пока неизвестен/);
    const wire = waiting.wire;
    view.unmount();
    view = mount(panel, identity);
    await view.settle();
    assert.equal(waiting.wire, wire);
    assert.equal(calls.filter(item => item.startsWith("{")).length, 1);
    assert.match(text(view.tree), /Исход команды пока неизвестен/);
    assert.equal(button(view.tree, "Вернуть всю сумму").props.disabled, true);
    button(view.tree, "Повторить ту же команду").props.onClick();
    await view.settle();
    assert.deepEqual(calls.filter(item => item.startsWith("{")), [wire, wire]);
    assert.deepEqual(calls.slice(-3), ["read", wire, "clear"]);
    assert.match(text(view.tree), /В очереди/);
    assert.equal(waiting, null);
  } finally {
    view?.unmount();
    delete globalThis.ownerBankFixture;
  }
});

delete globalThis.OwnerBankFixtureApiError;
checks.done();
