import assert from "node:assert/strict";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
import { ROOT, all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
const origin = "https://detour-fare.example.test";
const path = "/bookings/42/detour-fare";
const terms = {
  version: "one", unit_rubles: 175, paid_seats: 3, traveler_count: 2, baggage_seats: 1,
  section_rubles: 525, detour_rubles: 7, total_rubles: 532, pay_method: "cash",
};
const quote = { ...terms, passenger_accepted: false, driver_accepted: false, can_accept: true };
const receipt = { ...terms, agreed_at: "2026-12-20T10:03:00Z", current: true };
const empty = { quote: null, receipt: null };
const offered = { ...empty, quote };
const agreed = { ...empty, receipt };
const owner = { userId: 7, generation: "first" };
const signal = new AbortController().signal;

await t.test("Транспорт читает приватно, отправляет только точную версию и не подменяет владельца", async () => {
  globalThis.indexedDB = new IDBFactory();
  const storage = new Map();
  globalThis.localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  };
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
  globalThis.location = { href: origin + "/" };
  let next = offered;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    assert.equal(String(url), origin + path);
    assert.equal(init.cache, "no-store");
    calls.push(init);
    return Response.json(next);
  };
  const { outputFiles } = await build({
    stdin: {
      contents: "export * from './src/api/detourFareAgreement'; export { getAccountSession, setSession } from './src/api/client';",
      resolveDir: ROOT, loader: "ts",
    },
    bundle: true, write: false, format: "esm", platform: "node",
    define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: origin }) },
  });
  const api = await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64"));
  const token = id => "synthetic." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".signature";
  await api.setSession(token(7), "synthetic-7");
  const session = api.getAccountSession();
  assert.equal(session.userId, 7);
  assert.deepEqual(await api.readFareAgreement(42, session, signal), offered);
  assert.equal(calls[0].method, "GET");
  assert.equal(calls[0].body, undefined);
  next = agreed;
  assert.deepEqual(await api.acceptFareAgreement(42, session, signal, terms.version), agreed);
  assert.equal(calls[1].method, "POST");
  assert.equal(calls[1].body, JSON.stringify({ version: terms.version }));
  next = { ...agreed, receipt: { ...receipt, current: false } };
  assert.deepEqual(await api.acceptFareAgreement(42, session, signal, terms.version), next);
  assert.equal(calls[2].body, calls[1].body);
  await assert.rejects(api.acceptFareAgreement(42, session, signal, "different"), /acknowledgement/);
  next = { ...offered, quote: { ...quote, total_rubles: 531 } };
  await assert.rejects(api.readFareAgreement(42, session, signal), /Invalid fare agreement response/);
  await api.setSession(token(8), "synthetic-8");
  await assert.rejects(api.readFareAgreement(42, session, signal));
  await assert.rejects(api.acceptFareAgreement(42, session, signal, terms.version));
  assert.equal(calls.length, 5);
});

const componentPath = "src/components/DetourFareAgreement.tsx";
const harness = { owner, read: async () => offered, post: async () => agreed, accepted: [] };
globalThis.__fareTest = harness;
const client = `export class ApiError extends Error {
  constructor(status) { super(String(status)); this.status = status; }
}
globalThis.__fareTest.ApiError = ApiError;
export const isAccountSession = owner => owner.userId === globalThis.__fareTest.owner.userId &&
  owner.generation === globalThis.__fareTest.owner.generation;`;
const transport = `export const readFareAgreement = (...args) => globalThis.__fareTest.read(...args);
export const acceptFareAgreement = (...args) => {
  globalThis.__fareTest.accepted.push(args);
  return globalThis.__fareTest.post(...args);
};
export const isFareReceipt = value => Boolean(value?.agreed_at);`;
const screen = (lang, exportName = "DetourFareAgreement") => bundleComponent(componentPath, {
  exportName,
  mocks: { "/api/client": client, "/api/detourFareAgreement": transport, "/i18n/lang": langMock(lang) },
  real: ["/utils/format"],
});
function marker(tree, name) {
  const nodes = all(tree);
  const embedded = nodes.find(node => typeof node.type === "function" && "receipt" in node.props);
  const receiptNodes = embedded ? all(embedded.type(embedded.props)) : [];
  return [...nodes, ...receiptNodes].find(n => n.props["data-detour-fare"] === name);
}
const props = { ...owner, bookingId: 42, role: "passenger", expected: true, beforeBoarding: true };

for (const [lang, role, consent, waiting] of [
  ["ru", "passenger", "Согласиться с суммой", "Ждём согласия водителя."],
  ["ba", "driver", "Суммаға ризалашыу", "Юлсының ризалығын көтәбеҙ."],
]) {
  await t.test(`${lang}/${role}: явное согласие, отсутствие дубля, ожидание второй стороны и восстановление квитанции`, async () => {
    harness.read = async () => offered;
    harness.accepted = [];
    harness.post = async () => ({
      ...empty, quote: { ...quote, [`${role}_accepted`]: true, can_accept: false },
    });
    const Screen = await screen(lang);
    let s = mount(Screen, { ...props, role });
    s.render();
    await s.settle();
    assert.ok(marker(s.tree, "quote"));
    const click = button(s.tree, consent).props.onClick;
    click(); click();
    await s.settle();
    assert.equal(harness.accepted.length, 1);
    assert.equal(harness.accepted[0][3], terms.version);
    assert.ok(text(s.tree).includes(waiting));
    assert.equal(button(s.tree, consent), undefined);
    click();
    assert.equal(harness.accepted.length, 1);
    s.unmount();
    harness.read = async () => agreed;
    s = mount(Screen, { ...props, role });
    s.render();
    await s.settle();
    const result = marker(s.tree, "current");
    assert.ok(result);
    assert.ok(all(result).some(row => row.props.value === "532 ₽"));
    assert.equal(button(s.tree, consent), undefined);
    s.unmount();
  });
}

await t.test("Потерянный ответ и 409 требуют чтения; новая сумма требует нового согласия", async () => {
  const Screen = await screen("ru");
  for (const loseResponse of [true, false]) {
    harness.read = async () => offered;
    harness.accepted = [];
    harness.post = async () => {
      if (loseResponse) throw new Error("response lost");
      throw new harness.ApiError(409);
    };
    const s = mount(Screen, props);
    s.render();
    await s.settle();
    button(s.tree, "Согласиться с суммой").props.onClick();
    await s.settle();
    assert.equal(marker(s.tree, "quote"), undefined);
    assert.equal(marker(s.tree, "current"), undefined);
    const latest = { ...offered, quote: { ...quote, version: "two", detour_rubles: 9, total_rubles: 534 } };
    harness.read = async () => loseResponse ? agreed : latest;
    button(s.tree, "Проверить ещё раз").props.onClick();
    await s.settle();
    assert.equal(harness.accepted.length, 1);
    if (loseResponse) assert.ok(marker(s.tree, "current"));
    else {
      assert.ok(all(marker(s.tree, "quote")).some(row => row.props.value === "534 ₽"));
      assert.ok(button(s.tree, "Согласиться с суммой"));
    }
    s.unmount();
  }
});

await t.test("Без расчёта блок скрыт; после посадки согласие недоступно; история без обещания оплаты", async () => {
  const Screen = await screen("ru");
  harness.read = async () => empty;
  let s = mount(Screen, { ...props, expected: false });
  s.render();
  await s.settle();
  assert.equal(text(s.tree), "");
  s.unmount();
  harness.read = async () => ({ ...offered, receipt: { ...receipt, current: false } });
  s = mount(Screen, { ...props, beforeBoarding: false });
  s.render();
  await s.settle();
  assert.ok(marker(s.tree, "history"));
  assert.equal(button(s.tree, "Согласиться с суммой"), undefined);
  assert.equal(marker(s.tree, "current"), undefined);
  assert.ok(!text(s.tree).includes("Оплачено"));
  s.unmount();
});

await t.test("Поздний ответ и сохранённая кнопка прежнего пользователя не действуют", async () => {
  const Screen = await screen("ru");
  harness.owner = owner;
  harness.read = async () => offered;
  harness.accepted = [];
  let complete;
  harness.post = () => new Promise(resolve => { complete = resolve; });
  const s = mount(Screen, props);
  s.render();
  await s.settle();
  const click = button(s.tree, "Согласиться с суммой").props.onClick;
  click();
  harness.owner = { userId: 8, generation: "second" };
  s.render();
  assert.equal(text(s.tree), "");
  click();
  complete(agreed);
  await s.settle();
  assert.equal(marker(s.tree, "current"), undefined);
  assert.equal(harness.accepted.length, 1);
  s.unmount();
});

t.done();
