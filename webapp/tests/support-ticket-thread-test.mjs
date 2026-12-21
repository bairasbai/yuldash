import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const screens = new Map();
const labels = {
  ru: { close: "Закрыть обращение", send: "Отправить", missing: "Обращение не найдено", retry: "Повторить", refresh: "Проверить переписку" },
  ba: { close: "Мөрәжәғәтте ябырға", send: "Ебәреү", missing: "Мөрәжәғәт табылманы", retry: "Ҡабатлау", refresh: "Хатлашыуҙы тикшерергә" },
};

function msg(id, body, sender = "user") {
  return { id, sender, body, created_at: "2031-03-01T00:00:00Z" };
}
function ticket(id, status = "open", messages = [msg(11, "Синтетическая история " + id)]) {
  return { id, status, subject: "Учебное обращение " + id, messages, created_at: "", updated_at: "" };
}
function held() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const f = () => globalThis.__supportThreadFixture;
function reset(fields = {}) {
  let intervalId = 0;
  globalThis.__supportThreadFixture = {
    id: "31", userId: 7, generation: "thread-A", reads: [], wire: [], timers: new Map(), routes: [],
    read: async id => ticket(id),
    write: async (kind, id, body, wire) => {
      wire();
      return kind === "send" ? ticket(id, "open", [msg(11, "Синтетическая история " + id), msg(91, body)])
        : ticket(id, "closed");
    },
    ...fields,
  };
  globalThis.window = {
    setInterval(fn, delay) { const id = ++intervalId; f().timers.set(id, { fn, delay }); return id; },
    clearInterval(id) { f().timers.delete(id); },
  };
}

function apiMock(language) {
  return "const f=()=>globalThis.__supportThreadFixture; export class ApiError extends Error {constructor(status){super('synthetic error');this.status=status;}};" +
    "(globalThis.__supportThreadErrors??={})[" + JSON.stringify(language) + "]=ApiError;" +
    "export const getSessionGeneration=()=>f().generation; export const getAccountSession=()=>({userId:f().userId,generation:f().generation});" +
    "export const isAccountSession=o=>o.userId===f().userId&&o.generation===f().generation;";
}
function screen(language) {
  if (!screens.has(language)) screens.set(language, bundleComponent("src/screens/SupportTicketScreen.tsx", {
    real: ["/utils/supportTicketDraft"],
    mocks: {
      "/i18n/lang": langMock(language),
      "react-router-dom": "const f=()=>globalThis.__supportThreadFixture;export const useParams=()=>({id:f().id});export const useNavigate=()=>(...a)=>f().routes.push(a);",
      "/auth/AuthProvider": "export const useAuth=()=>({status:'authed',user:{id:globalThis.__supportThreadFixture.userId}});",
      "/api/client": apiMock(language),
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "./sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "./storageHealth": "export const subscribeStorageFailure=()=>()=>{};",
      "./tripPassStore": "export const subscribeTripPassChanges=()=>()=>{};",
      "/api/support": "const f=()=>globalThis.__supportThreadFixture;" +
        "export const fetchTicket=(id,signal,owner,allowAttempt)=>{f().reads.push({id,signal,owner});return f().read(id,allowAttempt??(()=>true));};" +
        "const write=(kind,id,body,opt)=>{const state=f();return state.write(kind,id,body,()=>{opt?.beforePost?.();state.wire.push({kind,id,body,generation:opt?.generation});});};" +
        "export const sendTicketMessage=(id,body,opt)=>write('send',id,body,opt);" +
        "export const closeTicket=(id,opt)=>write('close',id,undefined,opt);",
    },
  }));
  return screens.get(language);
}
function rerender(view) { globalThis.__sh = view.state; return view.render(); }
async function settle(view) { globalThis.__sh = view.state; await view.settle(); }
async function open(language = "ru") {
  const outer = mount(await screen(language));
  rerender(outer);
  let child, key;
  function sync() {
    const tree = rerender(outer);
    if (typeof tree?.type === "function") {
      if (!child || key !== tree.key) {
        child?.unmount();
        key = tree.key;
        child = mount(tree.type, tree.props);
      } else child.props = tree.props;
      rerender(child);
    }
  }
  sync();
  const active = () => child ?? outer;
  await settle(active());
  return {
    get tree() { return active().tree; },
    async ready() { await settle(active()); },
    async move(id, userId = f().userId) {
      f().id = id;
      if (f().userId !== userId) { f().userId = userId; f().generation = "thread-B"; }
      sync();
      await settle(active());
    },
    unmount() { child?.unmount(); outer.unmount(); },
  };
}

const input = view => ofType(view.tree, "input")[0]?.props;
const send = (view, language = "ru") => all(view.tree).find(item => item.type === "button" && item.props["aria-label"] === labels[language].send)?.props;
const close = (view, language = "ru") => button(view.tree, labels[language].close)?.props;
const body = view => text(view.tree);
const error = status => new globalThis.__supportThreadErrors.ru(status);
async function edit(view, value) {
  input(view).onChange({ target: { value } });
  await view.ready();
}
const tick = () => [...f().timers.values()].forEach(({fn}) => fn());

await checks.test("нулевые, отрицательные, дробные, экспоненциальные и переполненные идентификаторы не читаются", async () => {
  for (const id of ["0", "-5", "7.1", "1e2", "9007199254740992", "abc"]) {
    reset({ id });
    const view = await open();
    try {
      assert.deepEqual(f().reads, []);
      assert(body(view).includes(labels.ru.missing));
    } finally { view.unmount(); }
  }
});

await checks.test("переход A→B→A игнорирует старые успешные ответы и закрывает старое поле ввода", async () => {
  const first = held(), second = held();
  let count = 0;
  reset({ read: id => ++count === 1 ? first.promise : count === 2 ? second.promise : Promise.resolve(ticket(id)) });
  const view = await open();
  try {
    await view.move("42");
    await view.move("31");
    second.resolve(ticket(42, "open", [msg(82, "Запоздалый B")]));
    first.resolve(ticket(31, "open", [msg(81, "Запоздалый A")]));
    await view.ready();
    assert(body(view).includes("Синтетическая история 31"));
    assert(!body(view).includes("Запоздалый"));
  } finally { view.unmount(); }
});

await checks.test("новый тикет очищает текст и не принимает старый callback отправки", async () => {
  reset();
  const view = await open();
  try {
    await edit(view, "Черновик первого тикета");
    const old = send(view).onClick;
    await view.move("42");
    assert.equal(input(view).value, "");
    await old();
    await view.ready();
    assert.deepEqual(f().wire, []);
  } finally { view.unmount(); }
});

await checks.test("неподтвержденный аккаунт старого экрана не отправляет сообщение после смены владельца", async () => {
  reset();
  const view = await open();
  try {
    await edit(view, "Не для другого аккаунта");
    const old = send(view).onClick;
    await view.move("31", 8);
    await old();
    assert.equal(input(view).value, "");
    assert.deepEqual(f().wire, []);
  } finally { view.unmount(); }
});

await checks.test("секундная сетка проверяется отдельно: одна тихая загрузка каждые 8 секунд, без наложения", async () => {
  let reads = 0;
  const late = held();
  reset({ read: id => ++reads === 1 ? Promise.resolve(ticket(id)) : late.promise });
  const view = await open();
  try {
    assert.deepEqual([...f().timers.values()].map(({delay}) => delay), [8000]);
    tick();
    tick();
    assert.equal(f().reads.length, 2);
    late.reject(new Error("synthetic outage"));
    await view.ready();
    assert(body(view).includes("Синтетическая история 31"));
  } finally { view.unmount(); }
});

await checks.test("поздняя 404 от старой загрузки не скрывает новый тикет", async () => {
  const old = held();
  let reads = 0;
  reset({ read: id => ++reads === 1 ? old.promise : Promise.resolve(ticket(id)) });
  const view = await open();
  try {
    await view.move("42");
    old.reject(error(404));
    await view.ready();
    assert(body(view).includes("Синтетическая история 42"));
    assert(!body(view).includes(labels.ru.missing));
  } finally { view.unmount(); }
});

await checks.test("отправка и закрытие, нажатые вместе, отправляют только одну команду", async () => {
  const wire = held(), ack = held();
  reset({ write: async (_kind, _id, _body, record) => { record(); wire.resolve(); return ack.promise; } });
  const view = await open();
  try {
    await edit(view, "Учебный ответ");
    const a = send(view).onClick, b = close(view).onClick;
    const pending = [a(), a(), b()];
    await wire.promise;
    ack.resolve(ticket(31, "open", [msg(11, "Синтетическая история 31"), msg(89, "Учебный ответ")]));
    await Promise.all(pending);
    await view.ready();
    assert.deepEqual(f().wire.map(({kind, id}) => [kind, id]), [["send", 31]]);
  } finally { view.unmount(); }
});

await checks.test("запоздалый poll, запущенный до send, не переписывает подтвержденное сообщение", async () => {
  let reads = 0;
  const old = held();
  reset({ read: id => ++reads === 1 ? Promise.resolve(ticket(id)) : old.promise });
  const view = await open();
  try {
    tick();
    await edit(view, "Подтвержденное сообщение");
    await send(view).onClick();
    await view.ready();
    assert.equal(f().reads[1].signal?.aborted, true);
    old.resolve(ticket(31));
    await view.ready();
    assert(body(view).includes("Подтвержденное сообщение"));
  } finally { view.unmount(); }
});

await checks.test("запуск после выхода блокируется перед проводом и не трогает новый тикет", async () => {
  const queued = held(), allow = held();
  reset({ write: async (_kind, id, value, wire) => {
    queued.resolve(); await allow.promise;
    wire();
    return ticket(id, "open", [msg(90, value)]);
  } });
  const view = await open();
  try {
    await edit(view, "Не отправлять после ухода");
    const pending = send(view).onClick();
    await queued.promise;
    await view.move("42");
    allow.resolve();
    await pending;
    await view.ready();
    assert.deepEqual(f().wire, []);
    assert(!body(view).includes("Не отправлять после ухода"));
  } finally { view.unmount(); }
});

await checks.test("прежнее совпадающее сообщение не подтверждает новую отправку; ручной GET не повторяет POST", async () => {
  const old = ticket(31, "open", [msg(11, "Повторяющаяся фраза")]);
  reset({ read: async () => old, write: async (_kind, _id, _body, wire) => { wire(); return old; } });
  const view = await open();
  try {
    await edit(view, "Повторяющаяся фраза");
    await send(view).onClick();
    await view.ready();
    assert.equal(input(view).value, "Повторяющаяся фраза");
    assert.equal(send(view).disabled, true);
    tick();
    await view.ready();
    assert.equal(f().reads.length, 1);
    const reads = f().reads.length;
    button(view.tree, labels.ru.refresh).props.onClick();
    await view.ready();
    assert.equal(f().reads.length, reads + 1);
    await send(view).onClick();
    assert.equal(f().wire.length, 1);
  } finally { view.unmount(); }
});

await checks.test("успешный GET с чужим ID не рисует тред", async () => {
  reset({ read: async () => ticket(42) });
  const view = await open();
  try {
    assert(body(view).includes("Не удалось загрузить"));
    assert(!body(view).includes("Синтетическая история 42"));
    assert.deepEqual(f().wire, []);
  } finally { view.unmount(); }
});

for (const language of ["ru", "ba"]) await checks.test(language + " закрытое обращение переоткрывается ответом, затем закрывается отдельной командой", async () => {
  reset({ read: async id => ticket(id, "closed") });
  const view = await open(language);
  try {
    await edit(view, "Возобновить разговор");
    await send(view, language).onClick();
    await view.ready();
    assert(body(view).includes("Возобновить разговор"));
    assert.equal(input(view).value, "");
    await close(view, language).onClick();
    await view.ready();
    assert.equal(close(view, language), undefined);
    assert.deepEqual(f().wire.map(({kind, id}) => [kind, id]), [["send", 31], ["close", 31]]);
  } finally { view.unmount(); }
});

await checks.test("подтвержденная отправка не стирает новый ввод", async () => {
  const started = held(), response = held();
  reset({ write: async (kind, _id, _body, wire) => { assert.equal(kind, "send"); wire(); started.resolve(); return response.promise; } });
  const view = await open();
  try {
    await edit(view, "Первая редакция");
    const first = send(view).onClick();
    await started.promise;
    await edit(view, "Новая редакция");
    response.resolve(ticket(31, "open", [msg(11, "Синтетическая история 31"), msg(92, "Первая редакция")]));
    await first;
    await view.ready();
    assert.equal(input(view).value, "Новая редакция");
    assert(body(view).includes("Первая редакция"));
    assert.equal(f().wire.length, 1);
  } finally { view.unmount(); }
});

await checks.test("ответ open не подтверждает закрытие, и ручное чтение не повторяет POST", async () => {
  reset({ write: async (_kind, id, _body, wire) => { wire(); return ticket(id, "open"); } });
  const view = await open();
  try {
    await close(view).onClick();
    await view.ready();
    assert.equal(close(view).disabled, true);
    assert(body(view).includes("Закрытие не подтверждено"));
    await close(view).onClick();
    assert.equal(f().wire.length, 1);
    button(view.tree, labels.ru.refresh).props.onClick();
    await view.ready();
    assert.equal(f().reads.length, 2);
    assert.equal(f().wire.length, 1);
    assert.equal(close(view).disabled, false);
  } finally { view.unmount(); }
});

await checks.test("404 от действующего тихого чтения убирает ранее подтвержденный тред", async () => {
  const gone = held();
  let reads = 0;
  reset({ read: id => ++reads === 1 ? Promise.resolve(ticket(id)) : gone.promise });
  const view = await open();
  try {
    tick();
    gone.reject(error(404));
    await view.ready();
    assert(body(view).includes(labels.ru.missing));
    assert(!body(view).includes("Синтетическая история 31"));
    assert.deepEqual(f().wire, []);
  } finally { view.unmount(); }
});

await checks.test("адаптеры оставляют пути и JSON, проверяют срок и запрещают повтор", async () => {
  const calls = [];
  globalThis.__threadTransport = calls;
  try {
    const opts = { mocks: {
      "./client": "const f=(...args)=>globalThis.__threadTransport.push(args);export const apiGet=f;export const apiPost=f;export const apiCommand=f;",
    } };
    const sendAdapter = await bundleComponent("src/api/support.ts", { ...opts, exportName: "sendTicketMessage" });
    const closeAdapter = await bundleComponent("src/api/support.ts", { ...opts, exportName: "closeTicket" });
    const readAdapter = await bundleComponent("src/api/support.ts", { ...opts, exportName: "fetchTicket" });
    const signal = new AbortController().signal;
    const beforePost = () => {};
    const scope = { generation: "owned", signal, beforePost };
    const owner = { generation: "owned", userId: 7 };
    const allowAttempt = async () => true;
    readAdapter(31, signal, owner, allowAttempt);
    sendAdapter(31, "Ответ", scope);
    closeAdapter(31, scope);
    const expected = { _generation: "owned", signal, beforePost, oneShot: true };
    assert.deepEqual(calls, [
      ["/support/tickets/31", owner, { method: "GET", signal, allowAttempt }],
      ["/support/tickets/31/messages", { body: "Ответ" }, expected],
      ["/support/tickets/31/close", undefined, expected],
    ]);
  } finally { delete globalThis.__threadTransport; }
});


await checks.test("без WebCrypto неподтвержденный ответ блокирует удержанную кнопку до перерисовки", async () => {
  reset({ write: async (_kind, _id, _body, wire) => { wire(); throw new Error("synthetic transport loss"); } });
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { subtle: {
    async digest() { throw new Error("synthetic WebCrypto unavailable"); },
  } } });
  let view;
  try {
    view = await open();
    await edit(view, "Ответ без отпечатка");
    const retained = send(view).onClick;
    retained();
    await new Promise(setImmediate);
    retained();
    await new Promise(setImmediate);
    assert.equal(f().wire.length, 1);
    await view.ready();
    assert.equal(input(view).value, "Ответ без отпечатка");
    assert.equal(send(view).disabled, true);
  } finally {
    view?.unmount();
    if (descriptor) Object.defineProperty(globalThis, "crypto", descriptor);
    else delete globalThis.crypto;
  }
});


for (const outcome of ["open", "503"]) await checks.test(outcome +
  " после неизвестного закрытия ждёт ровно одного явного GET, блокируя старую и новую отправку", async () => {
  reset({ write: async (kind, id, body, wire) => {
    wire();
    if (kind === "close" && outcome === "503") throw error(503);
    return kind === "close" ? ticket(id, "open") : ticket(id, "open", [msg(94, body)]);
  } });
  const view = await open();
  try {
    await edit(view, "Сохранённый ответ после закрытия");
    const previousSend = send(view).onClick;
    close(view).onClick();
    await view.ready();
    previousSend();
    send(view).onClick();
    tick();
    await view.ready();
    assert.deepEqual(f().wire.map(({kind}) => kind), ["close"]);
    assert.equal(f().reads.length, 1);
    assert.equal(send(view).disabled, true);
    assert.equal(close(view).disabled, true);
    assert.equal(input(view).value, "Сохранённый ответ после закрытия");
    const fresh = held();
    f().read = () => fresh.promise;
    const checkNow = button(view.tree, labels.ru.refresh).props.onClick;
    checkNow();
    checkNow();
    assert.equal(f().reads.length, 2);
    fresh.resolve(ticket(31, outcome === "503" ? "closed" : "open"));
    await view.ready();
    assert.equal(send(view).disabled, false);
    assert.equal(close(view)?.disabled, outcome === "503" ? undefined : false);
    assert.deepEqual(f().wire.map(({kind}) => kind), ["close"]);
  } finally { view.unmount(); }
});

await checks.test("удержанный редактор не восстанавливает очищенное поле и не заменяет новую редакцию", async () => {
  reset();
  const view = await open();
  try {
    await edit(view, "Подтвержденная редакция");
    const oldEdit = input(view).onChange;
    send(view).onClick();
    await view.ready();
    oldEdit({ target: { value: "Запоздалый ввод" } });
    await view.ready();
    assert.equal(input(view).value, "");
    await edit(view, "Новый ответ");
    oldEdit({ target: { value: "Запоздалый ввод" } });
    await view.ready();
    assert.equal(input(view).value, "Новый ответ");
  } finally { view.unmount(); }
});

await checks.test("задержанная проверка старого GET не разрешает провод после смены обращения", async () => {
  const ready = held(), resume = held();
  const reached = [];
  reset({ read: async (id, allowAttempt) => {
    if (id === 31) {
      ready.resolve();
      await resume.promise;
    }
    if (await allowAttempt()) reached.push(id);
    return ticket(id);
  } });
  const view = await open();
  try {
    await ready.promise;
    await view.move("42");
    resume.resolve();
    await view.ready();
    assert.deepEqual(reached, [42]);
    assert(body(view).includes("Синтетическая история 42"));
  } finally { view.unmount(); }
});


for (const [command, status] of [["send", 422], ["close", 403]]) await checks.test(
  command + " после явного отказа требует свежего нажатия, удержанный обработчик не повторяет POST",
  async () => {
    reset({ write: async (_kind, _id, _body, wire) => { wire(); throw error(status); } });
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, "crypto");
    Object.defineProperty(globalThis, "crypto", { configurable: true, value: { subtle: {
      async digest() { return new Uint8Array([42]).buffer; },
    } } });
    const view = await open();
    try {
      await edit(view, "Ответ после явного отказа");
      const retained = command === "send" ? send(view).onClick : close(view).onClick;
      retained();
      await new Promise(setImmediate);
      retained();
      await new Promise(setImmediate);
      assert.deepEqual(f().wire.map(({kind}) => kind), [command]);
      await view.ready();
      f().write = async (kind, id, value, wire) => {
        wire();
        return kind === "send" ? ticket(id, "open", [msg(92, value)]) : ticket(id, "closed");
      };
      const deliberate = command === "send" ? send(view).onClick : close(view).onClick;
      await deliberate();
      await view.ready();
      assert.deepEqual(f().wire.map(({kind}) => kind), [command, command]);
    } finally {
      view.unmount();
      if (descriptor) Object.defineProperty(globalThis, "crypto", descriptor);
      else delete globalThis.crypto;
    }
  },
);


delete globalThis.__supportThreadErrors;
delete globalThis.__supportThreadFixture;
delete globalThis.window;
checks.done();
