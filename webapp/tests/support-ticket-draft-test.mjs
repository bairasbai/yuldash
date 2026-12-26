import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const names = {
  ru: { open: "Новое обращение", send: "Отправить", retry: "Повторить", cancel: "Отмена" },
  ba: { open: "Яңы мөрәжәғәт", send: "Ебәреү", retry: "Ҡабатлау", cancel: "Баш тартыу" },
};
const f = () => globalThis.__supportCreateFixture;
const modules = new Map();
let nextGeneration = 0;
function reset(options = {}) {
  globalThis.__supportCreateFixture = {
    owner: { userId: 42, generation: "support-A-" + ++nextGeneration },
    requests: [], wire: [], reads: [], routes: [], events: [], listeners: new Set(),
    fetching: async () => ({ unread: 0, items: [] }),
    sending: async (subject, body, mark) => { mark(); return ack(subject, body); },
    ...options,
  };
}
function ack(subject, body, id = 77) {
  return { id, subject, status: "open", messages: [{ id: 10, sender: "user", body, created_at: "2030-01-01T00:00:00Z" }] };
}
function listRow(id, subject) {
  return { id, subject, status: "open", updated_at: "2030-01-02T00:00:00Z", created_at: "2030-01-01T00:00:00Z",
    last_message: "Тестовый ответ", last_sender: "admin", unread: true };
}
function held() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function screen(language) {
  if (!modules.has(language)) modules.set(language, bundleComponent("src/screens/SupportTicketsScreen.tsx", {
    real: ["/utils/supportTicketDraft"],
    mocks: {
      "/i18n/lang": langMock(language),
      "react-router-dom": "export const useNavigate=()=> (...a)=>globalThis.__supportCreateFixture.routes.push(a);",
      "/auth/AuthProvider": "export const useAuth=()=>({status:'authed',user:{id:globalThis.__supportCreateFixture.owner.userId}});",
      "/api/client": "const f=()=>globalThis.__supportCreateFixture;export class ApiError extends Error { constructor(status){super('synthetic response');this.status=status;} } (globalThis.__supportCreateApiErrors??={})[" + JSON.stringify(language) + "]=ApiError;export const getSessionGeneration=()=>f().owner.generation;export const getAccountSession=()=>({...f().owner});export const isAccountSession=o=>o?.userId===f().owner.userId&&o?.generation===f().owner.generation;",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=cb=>{const f=globalThis.__supportCreateFixture;f.listeners.add(cb);return()=>f.listeners.delete(cb)};",
      "./sessionCredentials": "export const subscribeSessionChanges=cb=>{const f=globalThis.__supportCreateFixture;f.listeners.add(cb);return()=>f.listeners.delete(cb)};",
      "./storageHealth": "export const subscribeStorageFailure=()=>()=>{};",
      "./tripPassStore": "export const subscribeTripPassChanges=()=>()=>{};",
      "/api/support": "const f=()=>globalThis.__supportCreateFixture;export const createTicket=(subject,body,options)=>{const s=f();s.requests.push([subject,body]);return s.sending(subject,body,()=>{options?.beforePost?.();s.wire.push([subject,body]);});};export const fetchTickets=(signal)=>{const s=f();s.reads.push(signal);return s.fetching();};",
      "/analytics": "export const track=(...args)=>{const f=globalThis.__supportCreateFixture;f.events.push(args);if(f.failAnalytics)throw new Error('synthetic analytics failure');};",
    },
  }));
  return modules.get(language);
}
async function show(language = "ru") { const view = mount(await screen(language)); view.render(); await view.settle(); return view; }
async function open(view, lang = "ru") { button(view.tree, names[lang].open).props.onClick(); view.render(); await view.settle(); }
function fields(view) { return [ofType(view.tree, "input")[0], ofType(view.tree, "textarea")[0]]; }
async function edit(view, subject, body) {
  const [a, b] = fields(view);
  a.props.onChange({ target: { value: subject } });
  b.props.onChange({ target: { value: body } });
  view.render(); await view.settle();
}
const values = (view) => fields(view).map(field => field?.props.value);
const send = (view, lang = "ru") => button(view.tree, names[lang].send).props.onClick;
const alert = (view) => all(view.tree).find(node => node.props?.role === "alert");

for (const language of ["ru", "ba"]) await checks.test(language + " поздний ACK сохраняет новое обращение и не уводит с формы", async () => {
  reset();
  const response = held(), onWire = held();
  f().sending = async (subject, body, mark) => { mark(); onWire.resolve(); return response.promise; };
  const view = await show(language);
  try {
    await open(view, language);
    await edit(view, "Тема 1", "Тестовое обращение 1");
    const submit = send(view, language);
    const first = submit(), duplicate = submit();
    await onWire.promise;
    await edit(view, "Тема 2", "Тестовое обращение 2");
    response.resolve(ack("Тема 1", "Тестовое обращение 1"));
    await Promise.all([first, duplicate]);
    view.render(); await view.settle();
    assert.deepEqual(f().requests, [["Тема 1", "Тестовое обращение 1"]]);
    assert.deepEqual(values(view), ["Тема 2", "Тестовое обращение 2"]);
    assert.deepEqual(f().routes, []);
    assert.deepEqual(f().events, [["support_ticket_create"]]);
  } finally { view.unmount(); }
});

await checks.test("после обычного ухода и открытия черновик доступен тому же пассажиру", async () => {
  reset();
  const first = await show();
  await open(first);
  await edit(first, "Тестовая тема", "Черновик формы");
  first.unmount();
  const reopened = await show();
  try {
    assert.deepEqual(values(reopened), ["Тестовая тема", "Черновик формы"]);
    assert.deepEqual(f().requests, []);
  } finally { reopened.unmount(); }
});

await checks.test("обычная отмена скрывает форму и сохраняет оба поля", async () => {
  reset();
  const view = await show();
  try {
    await open(view);
    await edit(view, "Тема отмены", "Черновик отмены");
    button(view.tree, names.ru.cancel).props.onClick();
    view.render(); await view.settle();
    await open(view);
    assert.deepEqual(values(view), ["Тема отмены", "Черновик отмены"]);
  } finally { view.unmount(); }
});

await checks.test("точное живое подтверждение ведёт в созданный тред и отправляет одно событие", async () => {
  reset();
  const view = await show();
  try {
    await open(view);
    await edit(view, " Тема ", " Ответ ");
    await send(view)();
    view.render(); await view.settle();
    assert.deepEqual(f().requests, [["Тема", "Ответ"]]);
    assert.deepEqual(f().routes, [["/support/77"]]);
    assert.deepEqual(f().events, [["support_ticket_create"]]);
    assert.deepEqual(values(view), [undefined, undefined]);
  } finally { view.unmount(); }
});

await checks.test("неизвестный ответ блокирует ту же пару строк, а новый текст отправляется только по отдельному нажатию", async () => {
  reset();
  f().sending = async (subject, body, mark) => { mark(); throw new Error("synthetic transport loss"); };
  const view = await show();
  try {
    await open(view);
    await edit(view, "Раздел", "Первый текст");
    await send(view)();
    view.render(); await view.settle();
    assert.ok(alert(view));
    assert.deepEqual(values(view), ["Раздел", "Первый текст"]);
    const readCount = f().reads.length;
    button(view.tree, "Обновить список").props.onClick();
    view.render(); await view.settle();
    assert.equal(f().reads.length, readCount + 1);
    assert.deepEqual(f().wire, [["Раздел", "Первый текст"]]);
    await edit(view, " Раздел ", " Первый текст ");
    await send(view)();
    view.render(); await view.settle();
    assert.deepEqual(f().wire, [["Раздел", "Первый текст"]]);
    await edit(view, "Другой раздел", "Отдельное обращение");
    assert.equal(f().requests.length, 1);
    await send(view)();
    view.render(); await view.settle();
    assert.deepEqual(f().wire, [["Раздел", "Первый текст"], ["Другой раздел", "Отдельное обращение"]]);
  } finally { view.unmount(); }
});

await checks.test("до провода уход со страницы отменяет только отправку, а черновик переживает возврат", async () => {
  reset();
  const ready = held(), resume = held();
  f().sending = async (subject, body, mark) => { ready.resolve(); await resume.promise; mark(); return ack(subject, body); };
  const view = await show();
  await open(view);
  await edit(view, "Старая тема", "Старый черновик");
  const running = send(view)();
  await ready.promise;
  view.unmount();
  resume.resolve();
  await running;
  const reopened = await show();
  try {
    assert.deepEqual(f().wire, []);
    assert.deepEqual(f().routes, []);
    assert.deepEqual(values(reopened), ["Старая тема", "Старый черновик"]);
  } finally { reopened.unmount(); }
});

await checks.test("ACK после ухода закрывает только прежний черновик без перехода, новая выдача не откатывается", async () => {
  reset();
  const response = held(), atWire = held(), oldRead = held();
  f().sending = async (subject, body, mark) => { mark(); atWire.resolve(); return response.promise; };
  const view = await show();
  await open(view);
  await edit(view, "Тема ухода", "Текст ухода");
  const running = send(view)();
  await atWire.promise;
  view.unmount();
  let reads = 0;
  f().fetching = () => ++reads === 1 ? oldRead.promise : Promise.resolve({ unread: 0, items: [{
    ...listRow(77, "Новый список"),
  }] });
  const reopened = await show();
  try {
    response.resolve(ack("Тема ухода", "Текст ухода"));
    await running;
    reopened.render(); await reopened.settle();
    oldRead.resolve({ unread: 0, items: [] });
    reopened.render(); await reopened.settle();
    assert.deepEqual(f().routes, []);
    assert.deepEqual(values(reopened), [undefined, undefined]);
    assert(text(reopened.tree).includes("Новый список"));
  } finally { reopened.unmount(); }
});

await checks.test("вкладка другого аккаунта не принимает сохраненный callback, текст или подтверждение прежнего", async () => {
  reset();
  const response = held(), atWire = held();
  f().sending = async (subject, body, mark) => { mark(); atWire.resolve(); return response.promise; };
  const view = await show();
  try {
    await open(view);
    await edit(view, "Тема А", "Текст А");
    const oldChange = fields(view)[1].props.onChange;
    const started = send(view)();
    await atWire.promise;
    f().owner = { userId: 84, generation: "support-B" };
    for (const wake of f().listeners) wake();
    view.render();
    view.render(); await view.settle();
    assert.deepEqual(values(view), [undefined, undefined], "новому пассажиру не виден прежний текст");
    await open(view);
    await edit(view, "Тема Б", "Текст Б");
    oldChange({ target: { value: "Устаревшая запись" } });
    response.resolve(ack("Тема А", "Текст А"));
    await started;
    view.render(); await view.settle();
    assert.deepEqual(values(view), ["Тема Б", "Текст Б"]);
    assert.deepEqual(f().routes, []);
    assert.deepEqual(f().events, []);
  } finally { view.unmount(); }
});

await checks.test("после однозначного 422 можно вручную отправить тот же черновик", async () => {
  reset();
  f().sending = async (_subject, _body, mark) => { mark(); throw new globalThis.__supportCreateApiErrors.ru(422); };
  const view = await show();
  try {
    await open(view);
    await edit(view, "Тема проверки", "Текст проверки");
    await send(view)();
    view.render(); await view.settle();
    assert.deepEqual(values(view), ["Тема проверки", "Текст проверки"]);
    f().sending = async (subject, body, mark) => { mark(); return ack(subject, body); };
    await send(view)();
    view.render(); await view.settle();
    assert.deepEqual(f().wire, [["Тема проверки", "Текст проверки"], ["Тема проверки", "Текст проверки"]]);
    assert.deepEqual(f().routes, [["/support/77"]]);
  } finally { view.unmount(); }
});

await checks.test("чужое содержимое ответа при положительном ID остаётся неподтвержденным", async () => {
  reset();
  f().sending = async (subject, _body, mark) => { mark(); return ack(subject, "Чужое сообщение"); };
  const view = await show();
  try {
    await open(view);
    await edit(view, "Тема проверки", "Синтетический текст");
    await send(view)();
    view.render(); await view.settle();
    assert.deepEqual(values(view), ["Тема проверки", "Синтетический текст"]);
    assert.ok(alert(view));
    assert.deepEqual(f().routes, []);
    assert.deepEqual(f().events, []);
  } finally { view.unmount(); }
});

await checks.test("повтор чтения не принимает поздний ответ более старого GET", async () => {
  reset();
  const initial = held(), stale = held(), latest = held();
  const queue = [initial, stale, latest];
  f().fetching = () => queue.shift().promise;
  const view = await show();
  try {
    initial.reject(new Error("synthetic initial read failure"));
    view.render(); await view.settle();
    const retry = button(view.tree, names.ru.retry).props.onClick;
    retry();
    retry();
    latest.resolve({ unread: 0, items: [listRow(42, "Последняя выдача")] });
    view.render(); await view.settle();
    stale.resolve({ unread: 0, items: [listRow(77, "Устаревшая выдача")] });
    view.render(); await view.settle();
    assert.equal(f().reads[1]?.aborted, true);
    assert(text(view.tree).includes("Последняя выдача"));
    assert(!text(view.tree).includes("Устаревшая выдача"));
    assert.deepEqual(f().requests, []);
  } finally { view.unmount(); }
});


await checks.test("createTicket передает исходный маршрут и JSON, запрещает auth replay и проводит prewire проверку", async () => {
  reset();
  const calls = [];
  globalThis.__supportWireBoundary = calls;
  try {
    const create = await bundleComponent("src/api/support.ts", { exportName: "createTicket", mocks: {
      "./client": "export const apiGet=()=>{};export const apiCommand=()=>{throw new Error('Unexpected scoped command in list/create fixture');};export const apiPost=async(...args)=>{globalThis.__supportWireBoundary.push(args);return {};};",
    } });
    const beforePost = () => {};
    await create("Тема", "Текст", { generation: "fixture-owner", beforePost });
    assert.deepEqual(calls, [["/support/tickets", { subject: "Тема", body: "Текст" }, {
      _generation: "fixture-owner", oneShot: true, beforePost,
    }]]);
  } finally { delete globalThis.__supportWireBoundary; }
});

await checks.test("при недоступном SHA первая отправка возможна, но неподтвержденное обращение не повторяется", async () => {
  reset();
  const saved = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { subtle: {
    async digest() { throw new Error("synthetic digest unavailable"); },
  } } });
  f().sending = async (_subject, _body, mark) => { mark(); throw new Error("synthetic response lost"); };
  let view;
  try {
    view = await show();
    await open(view);
    await edit(view, "Тема", "Текст");
    await send(view)();
    view.render(); await view.settle();
    assert.deepEqual(f().wire, [["Тема", "Текст"]]);
    assert.deepEqual(values(view), ["Тема", "Текст"]);
    await edit(view, " Тема ", " Текст ");
    await send(view)();
    assert.deepEqual(f().wire, [["Тема", "Текст"]]);
    assert.ok(alert(view));
  } finally {
    view?.unmount();
    if (saved) Object.defineProperty(globalThis, "crypto", saved);
    else delete globalThis.crypto;
  }
});


await checks.test("сбой аналитики не закрывает путь в подтверждённое обращение", async () => {
  reset({ failAnalytics: true });
  const view = await show();
  try {
    await open(view);
    await edit(view, "Тема", "Успешное обращение");
    await assert.doesNotReject(() => send(view)());
    view.render(); await view.settle();
    assert.deepEqual(f().routes, [["/support/77"]]);
    assert.deepEqual(f().wire, [["Тема", "Успешное обращение"]]);
    assert.deepEqual(f().events, [["support_ticket_create"]]);
  } finally { view.unmount(); }
});

for (const [name, payload] of [
  ["пустой контейнер", { unread: 0, items: null }],
  ["невалидная карточка", { unread: 0, items: [null] }],
]) await checks.test(name + " списка показывает ошибку и не сбрасывает черновик", async () => {
  const initial = held();
  reset({ fetching: () => initial.promise });
  const view = mount(await screen("ru"));
  try {
    view.render(); await view.settle();
    await open(view);
    await edit(view, "Отдельная тема", "Несохраненный текст");
    initial.resolve(payload);
    view.render(); await view.settle();
    assert(text(view.tree).includes("Не удалось загрузить"));
    assert.deepEqual(values(view), ["Отдельная тема", "Несохраненный текст"]);
    assert.deepEqual(f().wire, []);
    f().fetching = async () => ({ unread: 0, items: [listRow(19, "После чтения")] });
    button(view.tree, names.ru.retry).props.onClick();
    view.render(); await view.settle();
    assert(text(view.tree).includes("После чтения"));
    assert.deepEqual(values(view), ["Отдельная тема", "Несохраненный текст"]);
  } finally { view.unmount(); }
});

for (const reopen of [false, true]) await checks.test(
  reopen ? "отложенная кнопка после Отмена и повторного открытия не отправляет черновик"
    : "отложенная кнопка после правки не отправляет новую редакцию",
  async () => {
    reset();
    const view = await show();
    try {
      await open(view);
      await edit(view, "Прежняя тема", "Прежний текст");
      const retained = send(view);
      if (reopen) {
        button(view.tree, names.ru.cancel).props.onClick();
        view.render(); await view.settle();
        await open(view);
      } else {
        await edit(view, "Новая тема", "Новый текст");
      }
      const current = values(view);
      await retained();
      view.render(); await view.settle();
      assert.deepEqual(f().wire, []);
      assert.deepEqual(values(view), current);
      await send(view)();
      view.render(); await view.settle();
      assert.deepEqual(f().wire, [current]);
      assert.deepEqual(f().routes, [["/support/77"]]);
    } finally { view.unmount(); }
  },
);


delete globalThis.__supportCreateApiErrors;
delete globalThis.__supportCreateFixture;
checks.done();
