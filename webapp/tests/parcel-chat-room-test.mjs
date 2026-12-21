import assert from "node:assert/strict";
import { bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const tests = checker();
const fixture = () => globalThis.parcelChatFixture;
globalThis.fetch = async () => { throw new Error("Native network forbidden"); };

function hold() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const message = (id, body) => ({ id, text: body, sender_id: 43, voice_url: "", timestamp: "2031-02-01T00:00:00Z" });
const restMessage = (parcel, id, body) => ({ ...message(id, body), parcel_id: parcel });
const place = (id, status = "in_transit") => ({ id, status, sender_id: 43, from_city: "Точка " + id, to_city: "Учебная точка" });

function reset(extra = {}) {
  let next = 0;
  globalThis.parcelChatFixture = {
    id: "31", userId: 43, generation: "first", status: "authed",
    reads: [], sockets: [], calls: [], timers: new Map(),
    history: async () => [], mine: async () => [place(31), place(32)], carrying: async () => [],
    send: async (id, body) => restMessage(id, 45, body), queue: () => false, ...extra,
  };
  globalThis.window = {
    setInterval(fn, delay) { fixture().timers.set(++next, { fn, delay }); return next; },
    clearInterval(id) { fixture().timers.delete(id); },
  };
}

const modules = new Map();
function screen(language) {
  if (!modules.has(language)) modules.set(language, bundleComponent("src/screens/ParcelChatScreen.tsx", {
    mocks: {
      "react-router-dom": "const f=()=>globalThis.parcelChatFixture;export const useNavigate=()=>()=>{};export const useParams=()=>({parcelId:f().id});",
      "/i18n/lang": langMock(language),
      "/auth/AuthProvider": "const f=()=>globalThis.parcelChatFixture;export const useAuth=()=>({status:f().status,user:{id:f().userId}});",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/api/client": "const f=()=>globalThis.parcelChatFixture;export class ApiError extends Error {constructor(status){super('Synthetic failure');this.status=status;}}" +
        "export const getSessionGeneration=()=>f().generation;export const getAccountSession=()=>({userId:f().userId,generation:f().generation});" +
        "export const isAccountSession=o=>o.userId===f().userId&&o.generation===f().generation;",
      "/api/parcels": "const f=()=>globalThis.parcelChatFixture;export const fetchMyParcels=signal=>f().mine(signal);" +
        "export const fetchCarrying=signal=>f().carrying(signal);",
      "/api/chat": "const f=()=>globalThis.parcelChatFixture;export function fetchParcelMessages(id,signal){f().reads.push({id,signal});return f().history(id,signal);}" +
        "export function sendParcelMessageRest(id,body,voice){f().calls.push({id,body,voice});return f().send(id,body,voice);}" +
        "export function openParcelChat(id,handlers){const socket={id,handlers,closed:0,attempts:[]," +
        "close(){this.closed++;},send(body){this.attempts.push(body);return f().queue(id,body);}};f().sockets.push(socket);return socket;}",
    },
  }));
  return modules.get(language);
}

async function open(language = "ru") {
  const outer = mount(await screen(language));
  let inner;
  let key;
  const current = () => inner ?? outer;
  async function settle() { globalThis.__sh = current().state; await current().settle(); }
  async function sync() {
    globalThis.__sh = outer.state;
    const node = outer.render();
    if (typeof node?.type !== "function") {
      inner?.unmount();
      inner = undefined;
    } else {
      if (!inner || key !== node.key) {
        inner?.unmount();
        inner = mount(node.type, node.props);
        key = node.key;
      }
      globalThis.__sh = inner.state;
      inner.render();
    }
    await settle();
  }
  await sync();
  return { get tree() { return current().tree; }, sync, settle, unmount() { inner?.unmount(); outer.unmount(); } };
}

const field = view => ofType(view.tree, "input")[0]?.props;
const media = (view, name) => ofType(view.tree, name)[0]?.props;
const messages = view => ofType(view.tree, "ChatMessageBody").map(node => node.props.text);
const tick = () => [...fixture().timers.values()].forEach(({fn}) => fn());

await tests.test("invalid parcel ID does not start reads or sockets", async () => {
  reset({ id: "3.1e1" });
  const view = await open();
  assert.equal(fixture().reads.length, 0);
  assert.equal(fixture().sockets.length, 0);
  view.unmount();
});

await tests.test("route change clears the draft and isolates the old wire and attachments", async () => {
  const old = hold();
  let firstRoomReads = 0;
  reset({ history: id => {
    if (id === 32) return Promise.resolve([restMessage(32, 2, "Вторая посылка")]);
    return ++firstRoomReads === 1 ? Promise.resolve([restMessage(31, 1, "Первая посылка")]) : old.promise;
  } });
  const view = await open();
  field(view).onChange({ target: { value: "Черновик" } });
  await view.settle();
  tick();
  const socket = fixture().sockets[0];
  const photo = media(view, "ChatPhotoButton");
  const voice = media(view, "ChatVoiceButton");
  fixture().id = "32";
  await view.sync();
  const draft = field(view).value;
  old.resolve([restMessage(31, 1, "Прежняя посылка")]);
  socket.handlers.onMessage(message(3, "Прежний сокет"));
  photo.onReady("Учебное фото");
  voice.onSend("/mock/voice.webm");
  await view.settle();
  assert.equal(draft, "");
  assert.equal(fixture().reads[0].signal?.aborted, true);
  assert.deepEqual(fixture().calls, []);
  assert.deepEqual(messages(view), ["Вторая посылка"]);
  view.unmount();
});

await tests.test("same parcel ID under a new account reloads current data", async () => {
  reset({ history: async id => [restMessage(id, fixture().userId, "Сеанс " + fixture().userId)] });
  const view = await open();
  fixture().userId = 44;
  fixture().generation = "second";
  await view.sync();
  fixture().sockets[0].handlers.onMessage(message(2, "Старый сеанс"));
  await view.settle();
  assert.deepEqual(messages(view), ["Сеанс 44"]);
  assert.equal(fixture().reads[0].signal?.aborted, true);
  view.unmount();
});

await tests.test("first snapshot preserves and sorts newer arrivals without replacing server copies", async () => {
  const get = hold();
  reset({ history: () => get.promise });
  const view = await open();
  const ws = fixture().sockets[0];
  ws.handlers.onMessage(message(2, "Новое"));
  ws.handlers.onMessage(message(3, "Дубль"));
  get.resolve([restMessage(31, 1, "История"), restMessage(31, 3, "Сервер")]);
  await view.settle();
  assert.deepEqual(messages(view), ["История", "Новое", "Сервер"]);
  view.unmount();
});

await tests.test("one fallback read, no resurrection of rows removed by the newer snapshot", async () => {
  const get = hold();
  let count = 0;
  reset({ history: () => ++count === 1 ? Promise.resolve([restMessage(31, 1, "Ушедшее"), restMessage(31, 2, "Осталось")]) : get.promise });
  const view = await open();
  assert.deepEqual([...fixture().timers.values()].map(timer => timer.delay), [7000]);
  tick();
  tick();
  get.resolve([restMessage(31, 2, "Осталось")]);
  await view.settle();
  fixture().sockets[0].handlers.onMessage(message(1, "Запоздалый дубль"));
  await view.settle();
  assert.equal(count, 2);
  assert.deepEqual(messages(view), ["Осталось"]);
  view.unmount();
});

await tests.test("a closed delivery with metadata has readable history and no composer", async () => {
  reset({ mine: async () => [place(31, "delivered")], history: async id => [restMessage(id, 1, "История")] });
  const view = await open();
  assert.match(text(view.tree), /Доставка закрыта/);
  assert.equal(field(view), undefined);
  assert.deepEqual(messages(view), ["История"]);
  view.unmount();
});

await tests.test("carrier history still loads when the active deliveries list is empty", async () => {
  reset({ userId: 44, mine: async () => [], carrying: async () => [], history: async id => [restMessage(id, 1, "История курьера")] });
  const view = await open("ba");
  assert.deepEqual(messages(view), ["История курьера"]);
  assert.equal(fixture().reads.length, 1);
  view.unmount();
});


await tests.test("a failed initial history read offers one explicit retry", async () => {
  let count = 0;
  reset({ history: async () => {
    if (++count === 1) throw new Error("Synthetic unavailable");
    return [restMessage(31, 1, "Повтор загружен")];
  } });
  const view = await open();
  assert.equal(field(view), undefined);
  assert.equal(fixture().reads.length, 1);
  ofType(view.tree, "ErrorState")[0].props.onRetry();
  await view.settle();
  assert.deepEqual(messages(view), ["Повтор загружен"]);
  assert.equal(fixture().reads.length, 2);
  view.unmount();
});

await tests.test("successful socket queue does not send the same message through REST", async () => {
  reset({ queue: () => true });
  const view = await open("ba");
  field(view).onChange({ target: { value: "Һаумы" } });
  await view.settle();
  field(view).onKeyDown({ key: "Enter" });
  await view.settle();
  assert.deepEqual(fixture().sockets[0].attempts, ["Һаумы"]);
  assert.deepEqual(fixture().calls, []);
  view.unmount();
});

await tests.test("REST history requires the current parcel ID on every message", async () => {
  reset({ history: async () => [message(1, "Некорректная строка")] });
  const view = await open();
  assert.equal(ofType(view.tree, "ErrorState").length, 1);
  assert.deepEqual(messages(view), []);
  view.unmount();
});

await tests.test("REST text and voice results need the current parcel ID", async () => {
  reset({
    send: async (_id, body, voice) => voice
      ? { ...message(10, ""), voice_url: voice }
      : message(9, body),
  });
  const view = await open();
  field(view).onChange({ target: { value: "Учебное сообщение" } });
  await view.settle();
  field(view).onKeyDown({ key: "Enter" });
  media(view, "ChatVoiceButton").onSend("/mock/voice.webm");
  await view.settle();
  assert.equal(fixture().calls.length, 2);
  assert.deepEqual(messages(view), []);
  assert.equal(ofType(view.tree, "VoiceBubble").length, 0);
  view.unmount();
});

await tests.test("valid REST results and socket frames without parcel_id are rendered", async () => {
  reset();
  const view = await open();
  fixture().sockets[0].handlers.onMessage(message(40, "Сокет подтверждён"));
  field(view).onChange({ target: { value: "REST подтверждён" } });
  await view.settle();
  field(view).onKeyDown({ key: "Enter" });
  await view.settle();
  assert.deepEqual(messages(view), ["Сокет подтверждён", "REST подтверждён"]);
  view.unmount();
});

tests.done();
