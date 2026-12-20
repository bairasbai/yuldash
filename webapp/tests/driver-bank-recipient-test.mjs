import assert from "node:assert/strict";
import { bundleComponent, button, mount, ofType, text } from "./shallow-harness.mjs";

const base = "/driver/bank-recipient";
const attempt = { setup_id: "a".repeat(32), expires_at: "2030-01-01T00:00:00Z", version: null, mode: "synthetic" };
const ticket = "g".repeat(160);
const receipt = { version: "b".repeat(32), confirmed_at: "2026-11-21T00:00:00Z" };
const revokeVersion = "c".repeat(32);
const original = { state: "unconfigured", version: null, can_revoke: false };
const connected = { state: "configured", version: receipt.version, can_revoke: true };
const props = { userId: 7, generation: "driver-local" };

const transportMock = [
  'export const API_BASE = "http://localhost:8011";',
  "export const authSessionId = () => globalThis.recipientFixture.sessionId;",
  "export const isAccountSession = (owner) => owner.generation === globalThis.recipientFixture.generation;",
  "export const ApiError = class extends Error { constructor(status) { super(); this.status = status; } };",
  "export const apiCommand = (path, owner, options) => globalThis.recipientFixture.command(path, owner, options);",
].join("\n");

const Card = await bundleComponent("src/components/DriverBankRecipientCard.tsx", {
  exportName: "DriverBankRecipientCard",
  real: ["/api/driverBankRecipient", "/utils/driverBankRecipientSetup"],
  mocks: {
    "/api/client": transportMock,
    "./client": transportMock,
    "/i18n/lang": "export const useLang = () => ({ appText: (ru) => ru, lang: \"ru\" });",
  },
});

async function withCard(configure, check) {
  const stored = new Map();
  const calls = [];
  const fixture = {
    generation: props.generation, sessionId: "a".repeat(64),
    state: original, receipt: null, confirm: null, revoke: null, beforeRead: null, captured: false, outage: false, blockStorage: false,
    mode: attempt.mode,
    async command(path, owner, options) {
      assert.equal(owner.userId, props.userId);
      calls.push({ path, method: options.method, body: options.body, oneShot: options.oneShot });
      if (options.method === "POST") assert.equal(options.oneShot, true);
      if (path === base && !this.outage) {
        if (this.beforeRead) await this.beforeRead(owner, options);
        return this.state;
      }
      if (path === `${base}/setup/widget`) return { ...attempt, mode: this.mode, ticket };
      if (path === `${base}/setup/${attempt.setup_id}/widget` && options.method === "DELETE") {
        assert.equal(options.oneShot, true);
        this.captured = false;
        return;
      }
      if (path === `${base}/setup/${attempt.setup_id}/widget` && !this.outage) {
        return { confirmation: this.receipt, capture_ready: this.captured };
      }
      if (path === `${base}/setup/${attempt.setup_id}/widget-confirm`) return this.confirm();
      if (path === `${base}/setup/${attempt.setup_id}/receipt` && !this.outage) return { confirmation: this.receipt };
      if (path === `${base}/setup/${attempt.setup_id}/confirm`) return this.confirm();
      if (path === `${base}/revoke`) {
        if (this.revoke) return this.revoke();
        this.state = { state: "disabled", version: revokeVersion, can_revoke: false };
        return this.state;
      }
      throw new Error("Unexpected or unavailable request");
    },
  };
  globalThis.recipientFixture = fixture;
  globalThis.window = { addEventListener() {}, removeEventListener() {} };
  globalThis.localStorage = {
    getItem: (key) => stored.get(key) ?? null,
    setItem: (key, value) => {
      if (fixture.blockStorage) throw new Error("quota");
      stored.set(key, value);
    },
    removeItem: (key) => stored.delete(key),
  };
  configure(fixture);
  const ui = mount(Card, props);
  try {
    await ui.settle();
    await check(ui, fixture, calls, stored);
  } finally {
    ui.unmount();
    delete globalThis.recipientFixture;
    delete globalThis.window;
    delete globalThis.localStorage;
  }
}

async function click(ui, label) {
  const action = button(ui.tree, label);
  assert.ok(action, label);
  assert.notEqual(action.props.disabled, true, label);
  action.props.onClick();
  await ui.settle();
}

async function startAndCapture(ui, fixture, calls) {
  await click(ui, "Подключить тестовый реквизит");
  assert.equal(button(ui.tree, "Подтвердить реквизит"), undefined);
  assert.equal(calls.filter((call) => call.path.endsWith("/widget-confirm")).length, 0);
  const [link] = ofType(ui.tree, "a");
  assert.equal(link.props.target, "_blank");
  assert.equal(link.props.rel, "noopener noreferrer");
  const url = new URL(link.props.href);
  assert.equal(url.origin, "http://localhost:8011");
  assert.equal(url.pathname, base + "/widget-page");
  assert.equal(url.search, "");
  const fragment = new URLSearchParams(url.hash.slice(1));
  assert.equal(fragment.get("id"), attempt.setup_id);
  assert.equal(fragment.get("ticket"), ticket);
  assert.equal(fragment.get("mode"), fixture.mode === "yookassa_test" ? fixture.mode : null);
  fixture.captured = true;
  await click(ui, "Проверить статус");
}

await withCard((fixture) => {
  fixture.confirm = () => {
    fixture.state = connected;
    fixture.receipt = receipt;
    fixture.outage = true;
    throw new Error("reply lost");
  };
}, async (ui, fixture, calls, stored) => {
  await startAndCapture(ui, fixture, calls);
  await click(ui, "Подтвердить реквизит");
  assert.match(text(ui.tree), /Не получили подтверждение/);
  assert.equal(stored.size, 1);
  assert.ok([...stored.values()].every((value) => !value.includes(ticket) && !value.includes(`synthetic-${attempt.setup_id}`)));
  assert.deepEqual(JSON.parse(calls.find((call) => call.path.endsWith("/widget-confirm")).body), { consent: true });
  assert.equal(calls.filter((call) => call.path.endsWith("/widget-confirm")).length, 1);
  ui.unmount();
  fixture.outage = false;
  const reopened = mount(Card, props);
  try {
    await reopened.settle();
    assert.match(text(reopened.tree), /Подключение подтверждено/);
    assert.equal(calls.filter((call) => call.path.endsWith("/widget-confirm")).length, 1);
    assert.equal(stored.size, 0);
  } finally {
    reopened.unmount();
  }
});
console.log("✓ Потерянное подтверждение восстановилось после нового запуска без второго POST");

await withCard((fixture) => { fixture.blockStorage = true; }, async (ui, _, calls) => {
  await click(ui, "Подключить тестовый реквизит");
  assert.match(text(ui.tree), /Не получили подтверждение/);
  assert.equal(button(ui.tree, "Подтвердить реквизит"), undefined);
  assert.equal(calls.filter((call) => call.path.endsWith("/widget-confirm")).length, 0);
});
console.log("✓ Ошибка хранилища блокирует подтверждение");

await withCard((fixture) => {
  fixture.confirm = () => { throw new Error("request interrupted"); };
}, async (ui, fixture, calls) => {
  await startAndCapture(ui, fixture, calls);
  await click(ui, "Подтвердить реквизит");
  await click(ui, "Проверить статус");
  assert.equal(calls.filter((call) => call.path.endsWith("/widget-confirm")).length, 1);
  fixture.confirm = () => {
    fixture.state = connected;
    fixture.receipt = receipt;
    return receipt;
  };
  await click(ui, "Подтвердить реквизит");
  const submitted = calls.filter((call) => call.path.endsWith("/widget-confirm"));
  assert.equal(submitted.length, 2);
  assert.equal(submitted[0].body, submitted[1].body);
  assert.match(text(ui.tree), /Подключение подтверждено/);
});
console.log("✓ Ручной повтор использует прежнюю попытку и точное тело");

await withCard((fixture) => {
  fixture.state = { ...connected, state: "disabled" };
}, async (ui, _, calls) => {
  assert.equal(button(ui.tree, "Заменить тестовый реквизит"), undefined);
  await click(ui, "Отключить реквизит");
  await click(ui, "Подтвердить отключение");
  assert.match(text(ui.tree), /Реквизит отключён/);
  assert.deepEqual(calls.filter((call) => call.path.endsWith("/revoke")).map((call) => JSON.parse(call.body)),
    [{ version: connected.version }]);
});
console.log("✓ На паузе можно отозвать реквизит без нового подключения");


async function revokeThroughCard(ui) {
  await click(ui, "Отключить реквизит");
  await click(ui, "Подтвердить отключение");
}

function assertOneRevoke(calls) {
  const writes = calls.filter((call) => call.method === "POST");
  assert.deepEqual(writes.map((call) => [call.path, JSON.parse(call.body)]), [
    [base + "/revoke", { version: connected.version }],
  ]);
}

for (const readUnavailable of [false, true]) {
  await withCard((fixture) => {
    fixture.state = connected;
    fixture.revoke = async () => {
      fixture.state = { state: "unconfigured", version: revokeVersion, can_revoke: false };
      fixture.outage = readUnavailable;
      throw new Error("lost synthetic revoke response");
    };
  }, async (ui, fixture, calls) => {
    await revokeThroughCard(ui);
    if (readUnavailable) {
      assert.match(text(ui.tree), /Не получили подтверждение/);
      fixture.outage = false;
      await click(ui, "Проверить статус");
    }
    assert.match(text(ui.tree), /Реквизит отключён/);
    assertOneRevoke(calls);
  });
  console.log(readUnavailable
    ? "✓ Повторное чтение после недоступности подтверждает отзыв без второго POST"
    : "✓ Чтение после потерянного ответа подтверждает отзыв без второго POST");
}

await withCard((fixture) => {
  fixture.state = connected;
  fixture.revoke = async () => { throw new Error("revoke outcome not known"); };
}, async (ui, fixture, calls) => {
  await revokeThroughCard(ui);
  assert.match(text(ui.tree), /Не получили подтверждение/);
  assert.doesNotMatch(text(ui.tree), /Реквизит отключён/);
  assert.equal(button(ui.tree, "Отключить реквизит")?.props.disabled, true);
  fixture.state = { state: "disabled", version: null, can_revoke: false };
  await click(ui, "Проверить статус");
  assert.match(text(ui.tree), /Не получили подтверждение/);
  assert.doesNotMatch(text(ui.tree), /Реквизит отключён/);

  fixture.state = connected;
  await click(ui, "Проверить статус");
  assert.doesNotMatch(text(ui.tree), /Реквизит отключён|Не получили подтверждение/);
  assertOneRevoke(calls);
  await click(ui, "Отключить реквизит");
  assertOneRevoke(calls);

  fixture.revoke = async () => {
    fixture.state = { state: "unconfigured", version: revokeVersion, can_revoke: false };
    return fixture.state;
  };
  await click(ui, "Подтвердить отключение");
  assert.match(text(ui.tree), /Реквизит отключён/);
  const retries = calls.filter((call) => call.method === "POST");
  assert.equal(retries.length, 2);
  assert.deepEqual(retries.map((call) => JSON.parse(call.body)), [
    { version: connected.version }, { version: connected.version },
  ]);
});
console.log("✓ Скрытый реквизит не подтверждает отзыв, явное чтение активной версии возвращает кнопку");

await withCard((fixture) => {
  fixture.state = connected;
  fixture.revoke = async () => { throw new Error("revoke outcome not known"); };
}, async (ui, fixture, calls) => {
  await revokeThroughCard(ui);
  fixture.state = { ...connected, version: "d".repeat(32) };
  await click(ui, "Проверить статус");
  assert.doesNotMatch(text(ui.tree), /Реквизит отключён|Не получили подтверждение/);
  assert.equal(button(ui.tree, "Заменить тестовый реквизит")?.props.disabled, false);
  assertOneRevoke(calls);
});
console.log("✓ Новая активная версия не подтверждает прежнее отключение");

await withCard((fixture) => {
  fixture.state = connected;
  fixture.revoke = async () => { throw new Error("lost synthetic revoke response"); };
}, async (ui, fixture, calls) => {
  await click(ui, "Отключить реквизит");
  let deliver;
  fixture.beforeRead = () => new Promise((resolve) => { deliver = resolve; });
  button(ui.tree, "Подтвердить отключение").props.onClick();
  await ui.settle();
  assert.equal(typeof deliver, "function");
  fixture.generation = "another-local-login";
  fixture.sessionId = "e".repeat(64);
  fixture.state = { state: "disabled", version: revokeVersion, can_revoke: false };
  deliver();
  await ui.settle();
  assert.doesNotMatch(text(ui.tree), /Реквизит отключён/);
  assertOneRevoke(calls);
});
console.log("✓ Позднее чтение не подтверждает отзыв после смены входа");

await withCard(() => {}, async (ui, fixture, calls, stored) => {
  await startAndCapture(ui, fixture, calls);
  let delivered;
  fixture.confirm = () => new Promise((resolve) => { delivered = resolve; });
  button(ui.tree, "Подтвердить реквизит").props.onClick();
  await ui.settle();
  assert.equal(calls.filter((call) => call.path.endsWith("/widget-confirm")).length, 1);
  fixture.generation = "new-login";
  fixture.sessionId = "d".repeat(64);
  const callsBeforeResponse = calls.length;
  delivered(receipt);
  await ui.settle();
  assert.equal(calls.length, callsBeforeResponse);
  assert.doesNotMatch(text(ui.tree), /Подключение подтверждено/);
  assert.equal(stored.size, 1);
  ui.unmount();
  const anotherLogin = mount(Card, { ...props, generation: fixture.generation });
  try {
    await anotherLogin.settle();
    assert.ok(button(anotherLogin.tree, "Подключить тестовый реквизит"));
    assert.equal(button(anotherLogin.tree, "Подтвердить реквизит"), undefined);
  } finally {
    anotherLogin.unmount();
  }
});
console.log("✓ Запоздалое подтверждение остаётся в границах исходного входа");


await withCard(() => {}, async (ui, fixture, calls, stored) => {
  await click(ui, "Подключить тестовый реквизит");
  assert.equal(stored.size, 1);
  fixture.state = { ...connected, state: "disabled", version: null };
  await click(ui, "Проверить статус");
  assert.equal(ofType(ui.tree, "a").length, 0);
  await click(ui, "Отменить подключение");
  assert.equal(stored.size, 0);
  assert.equal(calls.filter((call) => call.method === "DELETE").length, 1);
  assert.equal(calls.filter((call) => call.path.endsWith("/widget-confirm")).length, 0);
});

await withCard((fixture) => {
  fixture.confirm = () => { fixture.state = connected; fixture.receipt = receipt; return receipt; };
}, async (ui, fixture, calls, stored) => {
  stored.set("yuldash.driver.bank.recipient.setup.http://localhost:8011:7:" + fixture.sessionId, JSON.stringify(attempt));
  ui.unmount();
  const legacy = mount(Card, props);
  try {
    await legacy.settle();
    await click(legacy, "Подтвердить реквизит");
    const submitted = calls.find((call) => call.path.endsWith("/confirm"));
    assert.deepEqual(JSON.parse(submitted.body), { consent: true, token: "synthetic-" + attempt.setup_id });
    assert.equal(calls.filter((call) => call.path.endsWith("/widget-confirm")).length, 0);
  } finally {
    legacy.unmount();
  }
});

await withCard((fixture) => {
  fixture.mode = "yookassa_test";
  fixture.confirm = () => { fixture.state = connected; fixture.receipt = receipt; return receipt; };
}, async (ui, fixture, calls, stored) => {
  await startAndCapture(ui, fixture, calls);
  const [recovery] = stored.values();
  assert.equal(JSON.parse(recovery).mode, "yookassa_test");
  assert.ok(!recovery.includes(ticket));
  ui.unmount();
  const reopened = mount(Card, props);
  try {
    await reopened.settle();
    await click(reopened, "Подтвердить реквизит");
    const [command] = calls.filter((call) => call.path.endsWith("/widget-confirm"));
    assert.deepEqual(JSON.parse(command.body), { consent: true });
    assert.equal(calls.filter((call) => call.path.endsWith("/confirm")).length, 0);
  } finally {
    reopened.unmount();
  }
});
console.log("✓ Режим тестового магазина восстанавливается без билета и банковского токена");
