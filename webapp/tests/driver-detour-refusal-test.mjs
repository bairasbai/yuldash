import assert from "node:assert/strict";
import { IDBFactory } from "fake-indexeddb";
import { bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const t = checker();
const user = { id: 7, created_at: "2026-01-01T10:00:00Z" };
const path = "/bookings/42/detour/driver-refusal";
const terms = "a".repeat(64);
const junctionTerms = "b".repeat(64);
const target = { kind: "pickup", agreement_id: "selected-side", agreement_version: 2,
  terms_key: terms, junction_stop: "Развилка Сосны", base_price_rubles: 300 };
const pending = { ...target, refusal_id: "current-refusal", revision: 1, junction_terms_key: junctionTerms,
  choices: ["cancel_without_penalty", "junction"] };
const signalOff = { driver_refusal_enabled: false };
const newOffer = { revision: 0, targets: [target], pending: null, can_choose: false };
const passengerOffer = { revision: 1, targets: [], pending, can_choose: true };
const driverLabel = "Не смогу выполнить согласованный заезд";
const junctionLabel = "Поехать от развилки";
const freeCancel = "Отменить бронь без штрафа";
const savedLabel = "Отказ водителя сохранён";
const unknownLabel = "Результат пока неизвестен";
const repeatLabel = "Повторить отправку";
const fixture = () => globalThis.__driverRefusalTest;
const receipts = (source, decision = null) => ({
  refusal_id: source.refusal_id, revision: source.revision, kind: source.kind,
  junction_stop: source.junction_stop, base_price_rubles: source.base_price_rubles, decision,
});

const client = `
export const API_BASE = "https://detour-fixture.test";
export class ApiError extends Error {
  constructor(status, code) { super(code); this.status = status; this.code = code; }
}
const fixture = () => globalThis.__driverRefusalTest;
export const getSessionGeneration = () => fixture().generation;
export const isAccountSession = owner => owner.generation === fixture().generation && owner.userId === fixture().user.id;
export async function apiCommand(url, owner, init) {
  if (!isAccountSession(owner) || init.signal.aborted || init.allowAttempt && !await init.allowAttempt()) {
    throw new ApiError(0, "session changed");
  }
  const state = fixture();
  state.calls.push({ url, init });
  if (url === "/bookings/42/detour") {
    if (state.advertisementUnavailable) throw new ApiError(503, "first detour read failed");
    return state.advertisement;
  }
  if (init.method === "POST") return state.write(url, init, ApiError);
  if (url === ${JSON.stringify(path)}) return state.offer;
  const requested = new URL(url, API_BASE).searchParams.get("refusal_id");
  if (url.startsWith(${JSON.stringify(path + "/receipt?")}) && requested === state.receipt?.refusal_id) return state.receipt;
  throw new ApiError(404, "detour_driver_refusal_receipt_missing");
}
`;
const mocks = {
  "/client": client,
  "/lang": langMock(),
  "/AuthProvider": "export const useAuth = () => ({ user: globalThis.__driverRefusalTest.user });",
  "/useVisibleInterval": "export const useVisibleInterval = (_delay, check) => { globalThis.__driverRefusalTest.poll = check; };",
};
const real = ["driverDetourRefusal", "useDriverDetourRefusal", "bookingCommandStore", "/utils/format"];
const Component = await bundleComponent("src/components/DriverDetourRefusal.tsx", { exportName: "DriverDetourRefusal", real, mocks });
const BashkirComponent = await bundleComponent("src/components/DriverDetourRefusal.tsx",
  { exportName: "DriverDetourRefusal", real, mocks: { ...mocks, "/lang": langMock("ba") } });
const purge = await bundleComponent("src/utils/bookingCommandStore.ts", {
  exportName: "purgeBookingCommands", real: ["/outboxStore", "/commandFingerprint"], mocks,
});

function fixtureFor(offer = newOffer) {
  globalThis.indexedDB = new IDBFactory();
  Object.defineProperty(globalThis, "localStorage", { configurable: true,
    value: { getItem: () => null, removeItem: () => {} } });
  globalThis.__driverRefusalTest = {
    user, generation: "synthetic-account", advertisement: { driver_refusal_enabled: true }, offer,
    receipt: offer.pending ? receipts(offer.pending) : null, calls: [], updates: [],
    write: () => assert.fail("Неожиданная команда"),
  };
  return fixture();
}

function open(role, canCheckCurrent = true, Boundary = Component) {
  const active = fixture();
  const shell = mount(Boundary, { bookingId: 42, role, scope: "confirmed:2", canCheckCurrent,
    onChanged: (...outcome) => active.updates.push(outcome) });
  const card = shell.render();
  shell.unmount();
  const h = mount(card.type, card.props);
  return {
    h,
    posts: () => active.calls.filter(({ init }) => init.method === "POST"),
    click(label, shouldBeDisabled = false) {
      const control = button(h.tree, label);
      assert.ok(control, `Не найдена кнопка «${label}»`);
      assert.equal(control.props.disabled, shouldBeDisabled);
      if (!shouldBeDisabled) control.props.onClick();
    },
    dialog() {
      const dialog = ofType(h.tree, "AlertDialog")[0];
      assert.ok(dialog);
      assert.equal(dialog.props.modal, true);
      return dialog.props;
    },
  };
}

await t.test("Без точного сигнала сервера PWA не открывает новый API и ничего не отправляет", async () => {
  const state = fixtureFor();
  state.advertisement = { driver_refusal_enabled: 1 };
  const { h } = open("driver");
  await h.settle();
  assert.equal(h.tree, null);
  assert.deepEqual(state.calls.map(({ url, init }) => [init.method, url]), [["GET", "/bookings/42/detour"]]);
  h.unmount();
});

for (const failure of ["storage", "network"]) {
  await t.test("Первая ошибка условий показывает повтор без подтверждения: " + failure, async () => {
    const state = fixtureFor();
    const database = globalThis.indexedDB;
    if (failure === "storage") globalThis.indexedDB = undefined;
    else state.advertisementUnavailable = true;
    const driver = open("driver");
    try {
      await driver.h.settle();
      assert.match(text(driver.h.tree), /Не получилось проверить условия заезда/);
      assert.equal(button(driver.h.tree, driverLabel + " · Посадка"), undefined);
      globalThis.indexedDB = database;
      state.advertisementUnavailable = false;
      driver.click("Проверить ещё раз");
      await driver.h.settle();
      assert.ok(button(driver.h.tree, driverLabel + " · Посадка"));
      assert.equal(driver.posts().length, 0);
    } finally {
      globalThis.indexedDB = database;
      driver.h.unmount();
    }
  });
}

await t.test("Подтверждение выбирает одну сторону; потеря ответа после записи восстанавливается без второго POST и после OFF", async () => {
  const state = fixtureFor();
  const driver = open("driver");
  await driver.h.settle();
  driver.click(driverLabel + " · Посадка");
  await driver.h.settle();
  assert.equal(driver.posts().length, 0);
  assert.equal(driver.dialog().title, driverLabel);
  assert.equal(driver.dialog().text, "Посадка");
  assert.equal(driver.dialog().confirm.label, "Подтвердить отказ");
  state.write = (url, init, ApiError) => {
    assert.equal(url, path);
    assert.equal(init.oneShot, true);
    const { refusal_id, ...body } = JSON.parse(init.body);
    assert.match(refusal_id, /^[0-9a-f-]{36}$/);
    assert.deepEqual(body, { kind: "pickup", agreement_id: target.agreement_id, agreement_version: 2,
      expected_revision: 0, terms_key: terms });
    const active = { ...pending, refusal_id };
    state.offer = { ...passengerOffer, pending: active, can_choose: false };
    state.receipt = receipts(active);
    throw new ApiError(503, "lost before receiving response");
  };
  const confirm = driver.dialog().confirm.onClick;
  confirm();
  confirm();
  await driver.h.settle();
  assert.equal(driver.posts().length, 1);
  assert.match(text(driver.h.tree), new RegExp(savedLabel));
  assert.equal(button(driver.h.tree, junctionLabel), undefined);
  driver.h.unmount();
  state.advertisement = signalOff;
  state.calls.length = 0;
  const after = open("driver", false);
  await after.h.settle();
  assert.deepEqual(state.calls.map(({ url, init }) => [init.method, url]),
    [["GET", path + "/receipt?refusal_id=" + state.receipt.refusal_id]]);
  assert.match(text(after.h.tree), new RegExp(savedLabel));
  assert.equal(button(after.h.tree, driverLabel), undefined);
  after.h.unmount();
});

for (const decision of ["junction", "cancel_without_penalty"]) {
  await t.test(`Пассажир явно подтверждает ${decision}, точная квитанция обновляет бронь`, async () => {
    const state = fixtureFor(passengerOffer);
    const passenger = open("passenger");
    await passenger.h.settle();
    assert.match(text(passenger.h.tree), /Водитель отказался от согласованного заезда/);
    assert.match(text(passenger.h.tree), /Без доплаты за заезд.*300/);
    assert.equal(button(passenger.h.tree, driverLabel), undefined);
    const junction = decision === "junction";
    const label = junction ? junctionLabel : freeCancel;
    passenger.click(label);
    await passenger.h.settle();
    assert.equal(passenger.posts().length, 0);
    assert.equal(passenger.dialog().title, label);
    if (junction) assert.match(passenger.dialog().text, /Развилка Сосны.*Без доплаты за заезд.*300/);
    state.write = (url, init, ApiError) => {
      assert.equal(url, path + "/answer");
      assert.equal(init.oneShot, true);
      assert.deepEqual(JSON.parse(init.body), { refusal_id: pending.refusal_id, revision: 1, terms_key: terms, decision,
        ...(junction ? { junction_terms_key: junctionTerms } : {}) });
      state.receipt = receipts(pending, decision);
      state.offer = { ...passengerOffer, pending: null, can_choose: false };
      throw new ApiError(503, "lost after committing passenger choice");
    };
    passenger.dialog().confirm.onClick();
    await passenger.h.settle();
    assert.equal(passenger.posts().length, 1);
    assert.deepEqual(state.updates, [[junction ? "pickup" : undefined, decision]]);
    assert.match(text(passenger.h.tree), junction ? /Развилка подтверждена/ : /Бронь отменена без штрафа/);
    assert.equal(button(passenger.h.tree, freeCancel), undefined);
    passenger.h.unmount();
  });
}

await t.test("Потеря до записи и перезагрузка оставляют один явный повтор с прежним телом", async () => {
  const state = fixtureFor(passengerOffer);
  state.write = (_url, _init, ApiError) => { throw new ApiError(503, "lost before committing"); };
  const passenger = open("passenger");
  await passenger.h.settle();
  passenger.click(junctionLabel);
  await passenger.h.settle();
  passenger.dialog().confirm.onClick();
  await passenger.h.settle();
  assert.match(text(passenger.h.tree), new RegExp(unknownLabel));
  assert.equal(passenger.posts().length, 1);
  passenger.h.unmount();
  const after = open("passenger");
  await after.h.settle();
  assert.equal(after.posts().length, 1);
  after.click(freeCancel, true);
  after.click(repeatLabel);
  await after.h.settle();
  fixture().poll();
  await after.h.settle();
  assert.equal(after.dialog().confirm.disabled, false);
  state.write = (_url, init) => {
    assert.equal(init.body, after.posts()[0].init.body);
    return receipts(pending, "junction");
  };
  after.dialog().confirm.onClick();
  await after.h.settle();
  assert.match(text(after.h.tree), /Развилка подтверждена/);
  assert.equal(after.posts().length, 2);
  after.h.unmount();
});

await t.test("Если развилка изменилась во время подтверждения, старая команда не отправляется", async () => {
  const state = fixtureFor(passengerOffer);
  const passenger = open("passenger");
  await passenger.h.settle();
  passenger.click(junctionLabel);
  await passenger.h.settle();
  state.offer = { ...passengerOffer, pending: { ...pending, junction_stop: null, junction_terms_key: null,
    choices: ["cancel_without_penalty"] } };
  passenger.dialog().confirm.onClick();
  await passenger.h.settle();
  assert.equal(passenger.posts().length, 0);
  assert.equal(button(passenger.h.tree, junctionLabel), undefined);
  assert.ok(button(passenger.h.tree, freeCancel));
  passenger.h.unmount();
});

await t.test("Развилка без подтверждённого ключа показывает ошибку и закрывает оба действия", async () => {
  fixtureFor({ ...passengerOffer, pending: { ...pending, junction_terms_key: null } });
  const passenger = open("passenger");
  await passenger.h.settle();
  assert.match(text(passenger.h.tree), /Не получилось проверить условия заезда/);
  assert.equal(button(passenger.h.tree, junctionLabel), undefined);
  assert.equal(button(passenger.h.tree, freeCancel), undefined);
  assert.equal(passenger.posts().length, 0);
  passenger.h.unmount();
});

await t.test("Поздний ответ прежней учётной записи не подтверждает действие в новой сессии", async () => {
  const state = fixtureFor(passengerOffer);
  let finish;
  state.write = () => new Promise(resolve => { finish = resolve; });
  const passenger = open("passenger");
  await passenger.h.settle();
  passenger.click(freeCancel);
  await passenger.h.settle();
  passenger.dialog().confirm.onClick();
  await passenger.h.settle();
  assert.equal(passenger.posts().length, 1);
  state.generation = "other-session";
  state.user = { ...user, id: 8 };
  finish(receipts(pending, "cancel_without_penalty"));
  await passenger.h.settle();
  assert.equal(passenger.h.render(), null);
  assert.deepEqual(state.updates, []);
  passenger.h.unmount();
});

await t.test("Чтение старой попытки ограничено аккаунтом; удаление стирает незавершённые записи", async () => {
  const state = fixtureFor(passengerOffer);
  state.write = (_url, _init, ApiError) => { throw new ApiError(503, "lost before committing"); };
  const passenger = open("passenger");
  await passenger.h.settle();
  passenger.click(freeCancel);
  await passenger.h.settle();
  passenger.dialog().confirm.onClick();
  await passenger.h.settle();
  assert.ok(button(passenger.h.tree, repeatLabel));
  const owner = { generation: state.generation, userId: user.id,
    namespace: JSON.stringify(["https://detour-fixture.test", user.id, user.created_at]) };
  state.generation = "other-session";
  state.user = { ...user, id: 8 };
  assert.equal(passenger.h.render(), null);
  passenger.h.unmount();
  state.calls.length = 0;
  const other = open("passenger", false);
  await other.h.settle();
  assert.equal(other.h.tree, null);
  assert.equal(state.calls.length, 0);
  other.h.unmount();
  await purge(owner);
  state.generation = "fresh-session";
  state.user = user;
  const same = open("passenger", false);
  await same.h.settle();
  assert.equal(same.h.tree, null);
  assert.equal(state.calls.length, 0);
  same.h.unmount();
});

await t.test("Башкирские подписи различают отказ водителя и отмену пассажира", async () => {
  fixtureFor(passengerOffer);
  const { h } = open("passenger", true, BashkirComponent);
  await h.settle();
  assert.ok(button(h.tree, "Юл айырсағынан барыу"));
  assert.ok(button(h.tree, "Бронде штрафһыҙ кире алырға"));
  assert.match(text(h.tree), /Өҫтәмә инеү өсөн өҫтәп түләүһеҙ/);
  h.unmount();
});

t.done();
