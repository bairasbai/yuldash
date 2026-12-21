import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const person = { userId: 28301, generation: "fixture-a" };
const otherPerson = { userId: 28302, generation: "fixture-b" };
function contact(id, name, owner = person) {
  return { id, user_id: owner.userId, name, relation: "fixture", phone: "000000000" + id, notify_by_default: true };
}
const home = contact(1, "Первый");
const work = contact(2, "Второй");
const newContact = contact(3, "Третий");
const lang = {
  ru: { add: "Добавить", inspect: "Проверить список", retry: "Повторить" },
  ba: { add: "Өҫтәргә", inspect: "Исемлекте тикшереү", retry: "Ҡабатлау" },
};
class FixtureError extends Error {
  constructor(status, message = "Synthetic response") { super(message); this.status = status; }
}
function deferred() {
  let resolve, reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}
globalThis.neon283Error = FixtureError;
globalThis.fetch = async () => { throw new Error("Native network forbidden"); };

const transport = "export const ApiError = globalThis.neon283Error; export const API_BASE = 'https://fixture.invalid';" +
  "const test = () => globalThis.neon283;" +
  "export const getAccountSession = () => test().owner;" +
  "export const getSessionGeneration = () => test().owner.generation;" +
  "export const isAccountSession = o => o.userId === test().owner.userId && o.generation === test().owner.generation;" +
  "function wire(method,path,body,options={}) { const s=test(); s.wire.push({method,path,body,oneShot:options.oneShot});" +
  "if(method==='GET')return s.read(); if(method==='POST')return s.add(body);" +
  "return s.remove(Number(path.split('/').at(-1))); }" +
  "export const apiGet = (path) => wire('GET',path);" +
  "export const apiPost = (path,body) => wire('POST',path,body);" +
  "export const apiDelete = path => wire('DELETE',path);" +
  "export async function apiCommand(path,owner,options) { const s=test(); await s.before(options.method);" +
  "if(options.signal?.aborted || !isAccountSession(owner) || (options.allowAttempt && !await options.allowAttempt())) throw new ApiError(409);" +
  "return wire(options.method,path,options.body?JSON.parse(options.body):undefined,options); }";

async function open(language, options = {}) {
  const state = {
    owner: person, auth: person, wire: [], before: async () => {},
    read: async () => [home, work],
    add: async () => newContact,
    remove: async () => ({ ok: true }), ...options,
  };
  globalThis.neon283 = state;
  const Screen = await bundleComponent("src/screens/TrustedContactsScreen.tsx", {
    real: ["/api/family"],
    mocks: {
      "react-router-dom": "export const useNavigate = () => () => {};",
      "/i18n/lang": langMock(language),
      "/api/client": transport, "./client": transport,
      "/auth/AuthProvider": "export const useAuth = () => ({ status: 'authed', user: { id: globalThis.neon283.auth.userId } });",
      "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
    },
  });
  const view = mount(Screen);
  view.render();
  await view.settle();
  const row = name => all(view.tree).find(n => n.props?.className === "list-row" && text(n).includes(name));
  const remove = name => all(row(name)).find(n => n.type === "button").props.onClick;
  const calls = method => state.wire.filter(call => call.method === method);
  async function fill(name = newContact.name, phone = newContact.phone) {
    for (const [index, value] of [name, phone].entries()) {
      all(view.tree).filter(n => n.type === "input")[index].props.onChange({ target: { value } });
      await view.settle();
    }
    return button(view.tree, lang[language].add)?.props.onClick;
  }
  return { state, view, row, remove, calls, fill };
}

for (const language of Object.keys(lang)) {
  await checks.test(language + " failed removal preserves a newly added contact", async () => {
    const held = deferred();
    const f = await open(language, { remove: () => held.promise });
    const removed = f.remove("Первый")();
    await f.view.settle();
    await (await f.fill())();
    await f.view.settle();
    assert.ok(f.row("Третий"));
    held.reject(new FixtureError(503));
    await removed;
    await f.view.settle();
    assert.ok(f.row("Первый"));
    assert.ok(f.row("Второй"));
    assert.ok(f.row("Третий"));
    f.view.unmount();
  });

  await checks.test(language + " failed removal cannot restore an independently deleted contact", async () => {
    const held = deferred();
    const f = await open(language, { remove: id => id === 1 ? held.promise : Promise.resolve({ ok: true }) });
    const removed = f.remove("Первый")();
    await f.view.settle();
    await f.remove("Второй")();
    await f.view.settle();
    assert.equal(f.row("Второй"), undefined);
    held.reject(new FixtureError(403));
    await removed;
    await f.view.settle();
    assert.ok(f.row("Первый"));
    assert.equal(f.row("Второй"), undefined);
    assert.equal(f.calls("DELETE").length, 2);
    f.view.unmount();
  });
}

await checks.test("a rapid repeated click sends one delete", async () => {
  const held = deferred();
  const f = await open("ru", { remove: () => held.promise });
  const remove = f.remove("Первый");
  const one = remove();
  const two = remove();
  held.resolve({ ok: true });
  await Promise.all([one, two]);
  assert.deepEqual(f.calls("DELETE").map(c => c.path), ["/trusted-contacts/1"]);
  f.view.unmount();
});

await checks.test("unconfirmed removal keeps the row until an explicit read", async () => {
  const f = await open("ba", { remove: async () => ({ ok: false }) });
  const previousRemove = f.remove("Первый");
  await previousRemove();
  await f.view.settle();
  assert.ok(f.row("Первый"));
  await previousRemove();
  await f.remove("Первый")();
  assert.equal(f.calls("DELETE").length, 1);
  assert.equal(f.calls("GET").length, 1);
  f.state.read = async () => [work];
  button(f.view.tree, lang.ba.inspect).props.onClick();
  await f.view.settle();
  assert.equal(f.row("Первый"), undefined);
  assert.ok(f.row("Второй"));
  assert.equal(f.calls("DELETE").length, 1);
  assert.equal(f.calls("GET").length, 2);
  f.view.unmount();
});

await checks.test("reply with the same contact id updates rather than duplicates the row", async () => {
  const changed = { ...home, name: "Обновлённое имя" };
  const f = await open("ru", { add: async () => changed });
  await (await f.fill(changed.name, home.phone))();
  await f.view.settle();
  assert.ok(f.row(changed.name));
  assert.equal(f.row(home.name), undefined);
  assert.equal(all(f.view.tree).filter(n => n.props?.className === "list-row").length, 2);
  f.view.unmount();
});

await checks.test("operations for the same contact cannot race", async () => {
  const deletion = deferred();
  const first = await open("ru", { remove: () => deletion.promise });
  const deleting = first.remove(home.name)();
  await first.view.settle();
  await (await first.fill("Обновлённое имя", home.phone))();
  assert.equal(first.calls("POST").length, 0);
  deletion.resolve({ ok: true });
  await deleting;
  first.view.unmount();

  const addition = deferred();
  const second = await open("ru", { add: () => addition.promise });
  const adding = (await second.fill("Обновлённое имя", home.phone))();
  await second.view.settle();
  await second.remove(home.name)();
  assert.equal(second.calls("DELETE").length, 0);
  addition.resolve({ ...home, name: "Обновлённое имя" });
  await adding;
  second.view.unmount();
});

await checks.test("confirmed deletion removes only the selected contact", async () => {
  const f = await open("ru");
  await f.remove(home.name)();
  await f.view.settle();
  assert.equal(f.row(home.name), undefined);
  assert.ok(f.row(work.name));
  assert.deepEqual(f.calls("DELETE").map(c => c.path), ["/trusted-contacts/1"]);
  f.view.unmount();
});

await checks.test("a retained delete after account change cannot use the next account", async () => {
  const f = await open("ru");
  const remove = f.remove(home.name);
  const incoming = { ...home, user_id: otherPerson.userId, name: "Другой аккаунт" };
  f.state.owner = otherPerson;
  f.state.auth = otherPerson;
  f.state.read = async () => [incoming];
  f.view.render();
  await f.view.settle();
  await remove();
  await f.view.settle();
  assert.equal(f.calls("DELETE").length, 0);
  assert.ok(f.row(incoming.name));
  f.view.unmount();
});

await checks.test("a stale row button cannot delete the contact after an update", async () => {
  const updated = { ...home, name: "Обновлённое имя" };
  const f = await open("ru", { add: async () => updated });
  const oldRemove = f.remove(home.name);
  await (await f.fill(updated.name, updated.phone))();
  await f.view.settle();
  await oldRemove();
  assert.equal(f.calls("DELETE").length, 0);
  await f.remove(updated.name)();
  assert.equal(f.calls("DELETE").length, 1);
  f.view.unmount();
});

await checks.test("before-wire session check refuses a held deletion after account change", async () => {
  const barrier = deferred();
  const f = await open("ba", { before: method => method === "DELETE" ? barrier.promise : Promise.resolve() });
  const pending = f.remove(home.name)();
  const incoming = contact(8, "Новый владелец", otherPerson);
  f.state.owner = otherPerson;
  f.state.auth = otherPerson;
  f.state.read = async () => [incoming];
  f.view.render();
  await f.view.settle();
  barrier.resolve();
  await pending;
  await f.view.settle();
  assert.equal(f.calls("DELETE").length, 0);
  assert.ok(f.row(incoming.name));
  f.view.unmount();
});

await checks.test("an older contact read cannot replace a new account's list", async () => {
  const reading = deferred();
  const f = await open("ru", { read: () => reading.promise });
  const incoming = contact(8, "Новый владелец", otherPerson);
  f.state.owner = otherPerson;
  f.state.auth = otherPerson;
  f.state.read = async () => [incoming];
  f.view.render();
  await f.view.settle();
  reading.resolve([home, work]);
  await f.view.settle();
  assert.ok(f.row(incoming.name));
  assert.equal(f.row(home.name), undefined);
  f.view.unmount();
});

await checks.test("malformed list stays retryable and an old initial retry is retired", async () => {
  const f = await open("ru", { read: async () => [home, { ...work, name: { bad: true } }] });
  const fallback = all(f.view.tree).find(n => n.type === "ErrorState");
  assert.ok(fallback);
  assert.equal(f.row(home.name), undefined);
  const retry = fallback.props.onRetry;
  f.state.read = async () => [home, work];
  retry();
  await f.view.settle();
  assert.ok(f.row(home.name));
  retry();
  await f.view.settle();
  assert.equal(f.calls("GET").length, 2);
  f.view.unmount();
});

await checks.test("failed explicit reconciliation keeps the current list and a successful one retires its button", async () => {
  const f = await open("ru", { remove: async () => { throw new FixtureError(503); } });
  await f.remove(home.name)();
  await f.view.settle();
  const reread = button(f.view.tree, lang.ru.inspect).props.onClick;
  f.state.read = async () => { throw new FixtureError(503); };
  reread();
  await f.view.settle();
  assert.match(text(f.view.tree), /Не получилось обновить список контактов/);
  assert.ok(f.row(home.name));
  f.state.read = async () => [work];
  reread();
  await f.view.settle();
  assert.equal(f.row(home.name), undefined);
  assert.equal(f.calls("GET").length, 3);
  assert.equal(f.calls("DELETE").length, 1);
  reread();
  await f.view.settle();
  assert.equal(f.calls("GET").length, 3);
  f.view.unmount();
});

await checks.test("an ambiguous addition blocks the same phone until a current list is confirmed", async () => {
  const f = await open("ru", { add: async () => { throw new FixtureError(503); } });
  const add = await f.fill("Обновлённое имя", home.phone);
  await add();
  await f.view.settle();
  await add();
  await f.remove(home.name)();
  await f.view.settle();
  assert.equal(f.calls("POST").length, 1);
  assert.equal(f.calls("DELETE").length, 0);
  assert.ok(f.row(home.name));

  f.state.add = async () => newContact;
  await (await f.fill())();
  await f.view.settle();
  assert.ok(f.row(newContact.name));
  assert.equal(f.calls("POST").length, 2);

  button(f.view.tree, lang.ru.inspect).props.onClick();
  await f.view.settle();
  await f.remove(home.name)();
  assert.equal(f.calls("DELETE").length, 1);
  f.view.unmount();
});

await checks.test("an addition ACK cannot replace a different stored phone for its returned ID", async () => {
  const malformed = { ...newContact, id: work.id };
  const f = await open("ba", { add: async () => malformed });
  await (await f.fill())();
  await f.view.settle();
  assert.ok(f.row(work.name));
  assert.equal(f.row(newContact.name), undefined);
  assert.ok(button(f.view.tree, lang.ba.inspect));
  assert.equal(f.calls("POST").length, 1);
  assert.equal(f.calls("GET").length, 1);
  f.view.unmount();
});

checks.done();
