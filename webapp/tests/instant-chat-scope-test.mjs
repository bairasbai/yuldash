import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const screens = new Map();
const f = () => globalThis.__taxiChatFixture;
const labels = {
  ru: { send: "Отправить", input: "Сообщение", readOnly: "Поездка завершена" },
  ba: { send: "Ебәреү", input: "Хәбәр", readOnly: "Сәфәр тамамланды" },
};

function hold() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function frame(id, value, sender = 7, voice_url = "") {
  return { id, text: value, sender_id: sender, voice_url, timestamp: "2031-02-01T00:00:00Z" };
}
function message(id, value, sender = 7, voice_url = "", orderId = Number(f().order)) {
  return { ...frame(id, value, sender, voice_url), order_id: orderId };
}

function order(id, status = "accepted") {
  return { id, status, role: "passenger", driver_id: 99 + id, reassigns: 0, driver_name: "Учебный водитель " + id };
}

function reset(extra = {}) {
  let timer = 0;
  globalThis.__taxiChatFixture = {
    order: "31", owner: 7, generation: "taxi-A", status: "authed",
    reads: [], orders: [], sockets: [], rest: [], media: [], routes: [], timers: new Map(),
    history: async () => [], metadata: async id => order(id),
    receiveRest: async (id, body, voice) => message(301, body, f().owner, voice),
    uploadPhoto: async () => ({ url: "/mock-media/photo.webp" }),
    uploadVoice: async () => ({ url: "/mock-media/voice.webm" }),
    socketSend: () => false,
    ...extra,
  };
  globalThis.window = {
    setInterval(fn, delay) { const id = ++timer; f().timers.set(id, { fn, delay }); return id; },
    clearInterval(id) { f().timers.delete(id); },
  };
}

function screen(language) {
  if (!screens.has(language)) screens.set(language, bundleComponent("src/screens/InstantChatScreen.tsx", {
    real: ["../utils/serverTime"],
    mocks: {
      "/i18n/lang": langMock(language),
      "react-router-dom": "const f=()=>globalThis.__taxiChatFixture;export const useNavigate=()=> (...a)=>f().routes.push(a);export const useParams=()=>({orderId:f().order});",
      "/auth/AuthProvider": "const f=()=>globalThis.__taxiChatFixture;export const useAuth=()=>({status:f().status,user:{id:f().owner,role:'passenger'}});",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/api/client": "const f=()=>globalThis.__taxiChatFixture;export class ApiError extends Error {constructor(status){super('synthetic transport');this.status=status;}}" +
        "(globalThis.__taxiChatErrors??={})[" + JSON.stringify(language) + "]=ApiError;" +
        "export const getSessionGeneration=()=>f().generation;export const getAccountSession=()=>({generation:f().generation,userId:f().owner});" +
        "export const isAccountSession=o=>o.generation===f().generation&&o.userId===f().owner;",
      "/api/instant": "const f=()=>globalThis.__taxiChatFixture;export const isUnlocked=q=>['accepted','arriving','onboard'].includes(q);" +
        "export const fetchInstantOrder=(id,signal,generation)=>{const s=f();s.orders.push({id,signal,generation});return s.metadata(id,signal);};",
      "/api/chat": "const f=()=>globalThis.__taxiChatFixture;export const IMG_PREFIX='[img]';" +
        "export const imageUrlOf=t=>t.startsWith(IMG_PREFIX)?t.slice(IMG_PREFIX.length):null;" +
        "export const fetchOrderMessages=(id,signal,options)=>{const s=f();s.reads.push({id,signal,options});return s.history(id,signal,options);};" +
        "export const sendOrderMessageRest=(id,body,voice,options)=>{const s=f();options?.beforePost?.();s.rest.push({id,body,voice});return s.receiveRest(id,body,voice,options);};" +
        "export const uploadChatPhoto=(file,signal)=>{const s=f();s.media.push({kind:'photo',signal});return s.uploadPhoto(file,signal);};" +
        "export const openOrderChat=(id,handlers,options)=>{const s=f();const socket={id,handlers,options,closeCount:0,attempts:[]," +
        "send(body){this.attempts.push(body);return s.socketSend(id,body);},close(){this.closeCount++;}};s.sockets.push(socket);return socket;};",
      "/api/voice": "export const uploadVoice=(blob,name,signal,generation)=>{const s=globalThis.__taxiChatFixture;s.media.push({kind:'voice',signal,generation});return s.uploadVoice(blob,name,signal);};",
    },
  }));
  return screens.get(language);
}

function render(view) { globalThis.__sh = view.state; return view.render(); }
async function settle(view) { globalThis.__sh = view.state; await view.settle(); }
async function open(language = "ru") {
  const outer = mount(await screen(language));
  let child;
  let activeKey;
  function sync() {
    const tree = render(outer);
    if (typeof tree?.type === "function") {
      if (!child || activeKey !== tree.key) {
        child?.unmount();
        child = mount(tree.type, tree.props);
        activeKey = tree.key;
      } else child.props = tree.props;
      render(child);
    }
  }
  sync();
  const current = () => child ?? outer;
  await settle(current());
  return {
    get tree() { return current().tree; },
    async sync() { sync(); await settle(current()); },
    async ready() { await settle(current()); },
    unmount() { child?.unmount(); outer.unmount(); },
  };
}
const field = view => ofType(view.tree, "input")[0]?.props;
const send = (view, language = "ru") => all(view.tree).find(n => n.type === "button" && n.props["aria-label"] === labels[language].send)?.props;
const bubble = view => ofType(view.tree, "ChatMessageBody").map(node => node.props.text);
const voiceBubbles = view => ofType(view.tree, "VoiceBubble").map(node => node.props.url);
const subTitle = view => ofType(view.tree, "SubHeader")[0]?.props.subtitle;
const tick = () => [...f().timers.values()].forEach(({fn}) => fn());

async function type(view, value) {
  field(view).onChange({ target: { value } });
  await view.ready();
}

await checks.test("неканонический номер и неподтвержденная сессия не открывают чат", async () => {
  for (const init of [{ order: "1e2" }, { order: "-42" }, { order: "9007199254740992" }, { status: "loading" }]) {
    reset(init);
    const view = await open();
    try {
      assert.deepEqual(f().reads, []);
      assert.deepEqual(f().orders, []);
      assert.deepEqual(f().sockets, []);
    } finally { view.unmount(); }
  }
});

await checks.test("A→B→A закрывает старые сокеты и отбрасывает их кадры и заголовки", async () => {
  const a = hold(), b = hold();
  let orders = 0;
  reset({
    metadata: id => ++orders === 1 ? a.promise : orders === 2 ? b.promise : Promise.resolve(order(id)),
    history: async id => [message(id, "История " + id, 8)],
  });
  const view = await open();
  try {
    const first = f().sockets[0];
    f().order = "42"; await view.sync();
    const second = f().sockets[1];
    f().order = "31"; await view.sync();
    a.resolve({ ...order(31), driver_name: "Запоздавший старый водитель" });
    b.resolve({ ...order(42), driver_name: "Другой водитель" });
    first?.handlers.onMessage(frame(701, "Старый кадр A", 8));
    second?.handlers.onMessage(frame(702, "Старый кадр B", 8));
    await view.ready();
    assert.equal(subTitle(view), "Учебный водитель 31");
    assert.deepEqual(bubble(view), ["История 31"]);
    if (first) assert.equal(first.closeCount, 1);
    if (second) assert.equal(second.closeCount, 1);
  } finally { view.unmount(); }
});

await checks.test("тот же номер заказа у другого владельца не наследует поле, историю или старый callback", async () => {
  reset({ history: async () => [message(41 + f().owner, "История владельца " + f().owner)] });
  const view = await open();
  try {
    await type(view, "Старый черновик");
    const retained = send(view).onClick;
    const old = f().sockets[0];
    f().owner = 13; f().generation = "taxi-B";
    await view.sync();
    old.handlers.onMessage(frame(602, "Старое приватное сообщение"));
    await retained();
    await view.ready();
    assert.equal(field(view).value, "");
    assert.deepEqual(bubble(view), ["История владельца 13"]);
    assert.deepEqual(f().rest, []);
    assert.equal(old.closeCount, 1);
  } finally { view.unmount(); }
});

await checks.test("поздний первый GET сохраняет новый WS-кадр и не дублирует совпадающий id", async () => {
  const read = hold();
  reset({ history: () => read.promise });
  const view = await open();
  try {
    const ws = f().sockets[0];
    ws.handlers.onMessage(frame(21, "Новый кадр", 8));
    ws.handlers.onMessage(frame(21, "Новый кадр", 8));
    read.resolve([message(20, "Ранняя история", 8)]);
    await view.ready();
    assert.deepEqual(bubble(view), ["Ранняя история", "Новый кадр"]);
  } finally { view.unmount(); }
});

await checks.test("тихий GET держит один запрос и не затирает сообщения пришедшие после его старта", async () => {
  let reads = 0;
  const slow = hold();
  reset({ history: () => ++reads === 1 ? Promise.resolve([message(20, "Ранняя история")]) : slow.promise });
  const view = await open();
  try {
    assert.deepEqual([...f().timers.values()].map(({delay}) => delay), [7000]);
    tick(); tick();
    const ws = f().sockets[0];
    ws.handlers.onMessage(frame(25, "Поздний кадр"));
    assert.equal(f().reads.length, 2);
    slow.resolve([message(20, "Ранняя история")]);
    await view.ready();
    assert.deepEqual(bubble(view), ["Ранняя история", "Поздний кадр"]);
  } finally { view.unmount(); }
});

for (const language of ["ru", "ba"]) await checks.test(
  language + " невернувшийся REST не подменяет новый набранный текст",
  async () => {
    const result = hold(), started = hold();
    reset({ receiveRest: () => { started.resolve(); return result.promise; } });
    const view = await open(language);
    try {
      await type(view, "Первая редакция");
      send(view, language).onClick();
      await started.promise;
      await type(view, "Новая редакция");
      result.reject(new globalThis.__taxiChatErrors[language](0));
      await view.ready();
      assert.equal(field(view).value, "Новая редакция");
      assert.deepEqual(f().rest, [{ id: 31, body: "Первая редакция", voice: undefined }]);
    } finally { view.unmount(); }
  },
);

await checks.test("результат очереди WebSocket не запускает REST-повтор", async () => {
  reset({ socketSend: () => true });
  const view = await open();
  try {
    await type(view, "Только сокет");
    const connection = f().sockets[0];
    connection.handlers.onOpen?.();
    await view.ready();
    send(view).onClick();
    await view.ready();
    connection.handlers.onClose?.();
    await view.ready();
    tick();
    await view.ready();
    assert.deepEqual(connection.attempts, ["Только сокет"]);
    assert.deepEqual(f().rest, []);
  } finally { view.unmount(); }
});

await checks.test("старое фото и голос не начинают отправку в новой поездке", async () => {
  const photo = hold(), voice = hold();
  reset({ uploadPhoto: () => photo.promise, uploadVoice: () => voice.promise });
  const view = await open();
  try {
    const photoButton = ofType(view.tree, "ChatPhotoButton")[0].props;
    const voiceButton = ofType(view.tree, "ChatVoiceButton")[0].props;
    const attachPhoto = photoButton.onAttachment
      ? photoButton.onAttachment(new Blob(["synthetic-photo"]))
      : photo.promise.then(({url}) => photoButton.onReady("[img]" + url));
    const attachVoice = voiceButton.onAttachment
      ? voiceButton.onAttachment(new Blob(["synthetic-voice"]), "voice.webm")
      : voice.promise.then(({url}) => voiceButton.onSend(url));
    f().order = "42"; await view.sync();
    photo.resolve({ url: "/mock-media/photo.webp" });
    voice.resolve({ url: "/mock-media/voice.webm" });
    await Promise.all([attachPhoto, attachVoice]);
    await view.ready();
    assert.deepEqual(f().rest, []);
    assert.deepEqual(voiceBubbles(view), []);
  } finally { view.unmount(); }
});

for (const lang of ["ru", "ba"]) {
  await checks.test(lang + ": завершение при открытом WS оставляет историю, повторное окно вещей не возвращает черновик", async () => {
    reset({ history: async () => [message(31, "История")] });
    const view = await open(lang);
    try {
      f().sockets[0].handlers.onOpen();
      await type(view, "Старое сообщение");
      const oldSend = send(view, lang).onClick;
      f().metadata = async id => order(id, "done");
      tick(); await view.ready();
      assert.equal(field(view), undefined);
      assert(text(view.tree).includes(labels[lang].readOnly));
      assert.deepEqual(bubble(view), ["История"]);
      f().metadata = async id => ({ ...order(id, "done"), lost_item_until: "2099-01-01T12:00:00" });
      tick(); await view.ready();
      assert.equal(field(view).value, "");
      await oldSend();
      assert.deepEqual(f().rest, []);
      f().metadata = async id => ({ ...order(id, "done"), lost_item_until: "2000-01-01T12:00:00" });
      tick(); await view.ready();
      assert.equal(field(view), undefined);
    } finally { view.unmount(); }
  });
}

await checks.test("переназначение в том же заказе отсекает прежний ввод, фото, WS и запоздалую сверку", async () => {
  const photo = hold(), slow = hold();
  reset({ uploadPhoto: () => photo.promise });
  const view = await open();
  try {
    await type(view, "Для первого");
    const old = f().sockets[0], oldField = field(view);
    const upload = ofType(view.tree, "ChatPhotoButton")[0].props.onAttachment(new Blob(["test"]));
    f().metadata = () => slow.promise;
    tick();
    f().metadata = async id => ({ ...order(id), driver_id: 42, driver_name: "Второй", reassigns: 1 });
    old.handlers.onClose();
    await view.ready();
    assert.equal(subTitle(view), "Второй");
    assert.equal(field(view).value, "");
    oldField.onChange({ target: { value: "Старый ввод" } });
    old.handlers.onMessage(frame(88, "Старый кадр"));
    slow.resolve(order(31));
    photo.resolve({ url: "/mock-media/old" });
    await upload; await view.ready();
    assert.equal(subTitle(view), "Второй");
    assert.equal(field(view).value, "");
    assert.deepEqual(bubble(view), []);
    assert.deepEqual(f().rest, []);
    await type(view, "Для второго");
    await send(view).onClick();
    assert.deepEqual(f().rest.map(r => r.body), ["Для второго"]);
  } finally { view.unmount(); }
});

for (const outcome of ["список", "403"]) {
  await checks.test("поздний GET истории (" + outcome + ") не меняет уже полученную историю нового назначения", async () => {
    const old = hold(), current = hold();
    let reads = 0;
    reset({ history: () => ++reads === 1 ? old.promise : current.promise });
    const view = await open();
    try {
      assert.equal(reads, 1);
      f().metadata = async id => ({ ...order(id), driver_id: 42, driver_name: "Второй", reassigns: 1 });
      tick(); await view.ready();
      assert.deepEqual(f().reads.map(read => read.id), [31, 31]);
      current.resolve([message(82, "Новая история", 42)]);
      await view.ready();
      assert.deepEqual(bubble(view), ["Новая история"]);
      await type(view, "Второму");
      if (outcome === "403") old.reject(new globalThis.__taxiChatErrors.ru(403));
      else old.resolve([message(81, "Старая история", 130)]);
      await view.ready();
      assert.deepEqual(bubble(view), ["Новая история"]);
      assert.equal(subTitle(view), "Второй");
      assert.equal(field(view).value, "Второму");
      assert.equal(reads, 2);
    } finally { view.unmount(); }
  });
}

await checks.test("новый водитель до первого тика не получает прежний текст даже по открытому WS", async () => {
  reset({ socketSend: () => true });
  const view = await open();
  try {
    f().sockets[0].handlers.onOpen();
    await type(view, "Первому");
    f().metadata = async id => ({ ...order(id), driver_name: "Второй", driver_id: 77, reassigns: 1 });
    await send(view).onClick(); await view.ready();
    assert.deepEqual(f().sockets[0].attempts, []);
    assert.deepEqual(f().rest, []);
    assert.equal(subTitle(view), "Второй");
    assert.equal(field(view).value, "");
  } finally { view.unmount(); }
});

await checks.test("недоступная сверка перед отправкой оставляет черновик и не отправляет сообщение", async () => {
  reset();
  const view = await open();
  try {
    await type(view, "Оставить");
    f().metadata = async () => { throw new globalThis.__taxiChatErrors.ru(0); };
    await send(view).onClick(); await view.ready();
    assert.equal(field(view).value, "Оставить");
    assert.deepEqual(f().sockets[0].attempts, []);
    assert.deepEqual(f().rest, []);
  } finally { view.unmount(); }
});

await checks.test("отказ 409 при отправке сразу сверяет завершение без повтора текста", async () => {
  reset({ receiveRest: async () => {
    f().metadata = async id => order(id, "done");
    throw new globalThis.__taxiChatErrors.ru(409);
  } });
  const view = await open();
  try {
    await type(view, "Один раз");
    await send(view).onClick(); await view.ready();
    assert.equal(field(view), undefined);
    assert.equal(f().rest.length, 1);
  } finally { view.unmount(); }
});

await checks.test("ответ сверки после выхода не возобновляет доступ к закрытому чату", async () => {
  reset({ metadata: async id => order(id, "done") });
  const view = await open();
  try {
    const slow = hold();
    f().metadata = () => slow.promise;
    tick();
    assert.equal(f().orders.length, 2);
    f().generation = "guest"; f().owner = 0;
    slow.resolve(order(31)); await view.ready();
    assert.equal(field(view), undefined);
  } finally { view.unmount(); }
  assert.equal(f().timers.size, 0);
});

await checks.test("обычное завершенное обращение показывает подтвержденную историю без поля отправки", async () => {
  reset({ metadata: async id => order(id, "done"), history: async () => [message(31, "Последняя история")] });
  const view = await open();
  try {
    assert(text(view.tree).includes(labels.ru.readOnly));
    assert.equal(field(view), undefined);
    assert.deepEqual(bubble(view), ["Последняя история"]);
    assert.deepEqual(f().rest, []);
  } finally { view.unmount(); }
});

await checks.test("поздний дубль не возвращает снятую сервером строку истории", async () => {
  const confirmation = hold();
  let count = 0;
  reset({ history: () => ++count === 1 ? Promise.resolve([message(20, "Прежняя строка")]) : confirmation.promise });
  const view = await open();
  try {
    tick();
    f().sockets[0].handlers.onMessage(frame(20, "Запоздалый дубль"));
    confirmation.resolve([]);
    await view.ready();
    assert.deepEqual(bubble(view), []);
  } finally { view.unmount(); }
});

await checks.test("актуальный временный отказ предлагает одно повторное чтение, отказ доступа закрывает чат", async () => {
  const retry = hold();
  let count = 0;
  reset({ history: async () => {
    if (++count === 1) throw new globalThis.__taxiChatErrors.ru(503);
    return retry.promise;
  } });
  const view = await open();
  try {
    const retryButton = button(view.tree, "Повторить");
    assert(retryButton);
    retryButton.props.onClick();
    retryButton.props.onClick();
    tick();
    assert.equal(f().reads.length, 2);
    retry.reject(new globalThis.__taxiChatErrors.ru(403));
    await view.ready();
    const old = f().sockets[0];
    old.handlers.onMessage(frame(60, "Недоступный чат"));
    await view.ready();
    assert.equal(old.closeCount, 1);
    assert.deepEqual(bubble(view), []);
    assert.equal(field(view), undefined);
    assert.equal(f().rest.length, 0);
  } finally { view.unmount(); }
});

await checks.test("неверный номер в метаданных блокирует заголовок и отправку", async () => {
  reset({ metadata: async () => order(42) });
  const view = await open();
  try {
    assert.notEqual(subTitle(view), "Учебный водитель 42");
    assert.equal(field(view), undefined);
    assert.deepEqual(f().rest, []);
  } finally { view.unmount(); }
});

await checks.test("кадры и подтверждение REST другого заказа не меняют историю и черновик", async () => {
  reset({ receiveRest: async (_id, body) => ({ ...message(91, body), order_id: 42 }) });
  const view = await open();
  try {
    const ws = f().sockets[0];
    ws.handlers.onMessage({ ...message(91, "Другая поездка"), order_id: 42 });
    ws.handlers.onMessage(frame(0, "Неверный идентификатор"));
    await type(view, "Свой черновик");
    await send(view).onClick();
    await view.ready();
    assert.deepEqual(bubble(view), []);
    assert.equal(field(view).value, "Свой черновик");
    assert.equal(f().rest.length, 1);
  } finally { view.unmount(); }
});

await checks.test("обычные фото и голос отправляются в текущий заказ и не стирают текст", async () => {
  let id = 90;
  reset({ receiveRest: async (orderId, body, voice) => ({
    ...message(++id, body, f().owner, voice),
    order_id: orderId,
  }) });
  const view = await open();
  try {
    await type(view, "Текст остаётся");
    await ofType(view.tree, "ChatPhotoButton")[0].props.onAttachment(new Blob(["synthetic-photo"]));
    await ofType(view.tree, "ChatVoiceButton")[0].props.onAttachment(new Blob(["synthetic-voice"]), "voice.webm");
    await view.ready();
    assert.equal(field(view).value, "Текст остаётся");
    assert.deepEqual(bubble(view), ["[img]/mock-media/photo.webp"]);
    assert.deepEqual(voiceBubbles(view), ["/mock-media/voice.webm"]);
    assert.deepEqual(f().rest, [
      { id: 31, body: "[img]/mock-media/photo.webp", voice: undefined },
      { id: 31, body: "", voice: "/mock-media/voice.webm" },
    ]);
    assert(f().media.every(({ signal }) => signal instanceof AbortSignal && !signal.aborted));
  } finally { view.unmount(); }
});

await checks.test("адаптер WS не передаёт авторизацию и сообщения после смены владельца или закрытия", async () => {
  reset();
  const sockets = [];
  const events = [];
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    frames = [];
    closes = 0;

    constructor(url) { this.url = url; sockets.push(this); }
    send(frame) { this.frames.push(JSON.parse(frame)); }
    close() { this.closes++; }
  };
  const openOrderChat = await bundleComponent("src/api/chat.ts", {
    exportName: "openOrderChat",
    mocks: {
      "./client": 'export const API_BASE="http://127.0.0.1:1";' +
        'export const getToken=()=>"synthetic-token";' +
        'export const isAccountSession=o=>o.generation===globalThis.__taxiChatFixture.generation&&o.userId===globalThis.__taxiChatFixture.owner;' +
        'export const apiCommand=()=>{throw new Error("Unexpected HTTP");};' +
        'export const apiGet=apiCommand,apiPost=apiCommand,apiDelete=apiCommand,apiUpload=apiCommand;' +
        'export const getSessionGeneration=()=>globalThis.__taxiChatFixture.generation;' +
        'export const isOwnApiUrl=()=>false,refreshRejectedToken=apiCommand;export class ApiError extends Error{}',
    },
  });
  try {
    const controller = new AbortController();
    const handlers = {
      onMessage: (value) => events.push(value.text),
      onOpen: () => events.push("open"),
      onClose: () => events.push("close"),
    };
    const first = openOrderChat(31, handlers, {
      owner: { generation: "taxi-A", userId: 7 },
      signal: controller.signal,
    });
    assert.equal(sockets[0].url, "ws://127.0.0.1:1/ws/instant/31/chat");
    const oldOpen = sockets[0].onopen;
    const oldMessage = sockets[0].onmessage;
    const oldClose = sockets[0].onclose;
    f().owner = 13;
    f().generation = "taxi-B";
    oldOpen();
    oldMessage({ data: JSON.stringify({ type: "message", text: "stale" }) });
    assert.equal(first.send("stale"), false);
    assert.deepEqual(sockets[0].frames, []);
    first.close();
    oldClose();
    first.close();
    assert.equal(sockets[0].closes, 1);
    assert.deepEqual(events, []);

    const second = openOrderChat(31, handlers, {
      owner: { generation: "taxi-B", userId: 13 },
      signal: controller.signal,
    });
    sockets[1].onopen();
    sockets[1].onmessage({ data: JSON.stringify({ type: "message", text: "current" }) });
    assert.equal(second.send("current"), true);
    assert.deepEqual(events, ["open", "current"]);
    assert.deepEqual(sockets[1].frames, [
      { type: "auth", token: "synthetic-token" },
      { type: "message", text: "current" },
    ]);
    controller.abort();
    assert.equal(second.send("after abort"), false);
    second.close();
  } finally { delete globalThis.WebSocket; }
});

await checks.test("снятая строка не возвращается после снимка и во время следующего чтения", async () => {
  let reads = 0;
  const current = hold();
  reset({ history: () => {
    reads++;
    if (reads === 1) return Promise.resolve([message(20, "Убранная строка")]);
    if (reads === 2) return Promise.resolve([]);
    return current.promise;
  } });
  const view = await open();
  try {
    const ws = f().sockets[0];
    tick();
    await view.ready();
    assert.deepEqual(bubble(view), []);
    ws.handlers.onMessage(frame(20, "Запоздалый дубль после снимка"));
    await view.ready();
    const afterSnapshot = bubble(view);
    tick();
    ws.handlers.onMessage(frame(20, "Запоздалый дубль при чтении"));
    ws.handlers.onMessage(frame(25, "Новый кадр"));
    current.resolve([]);
    await view.ready();
    assert.deepEqual([afterSnapshot, bubble(view)], [[], ["Новый кадр"]]);
  } finally { view.unmount(); }
});

await checks.test("снимок и пришедший во время чтения кадр сохраняют серверный порядок ID", async () => {
  const read = hold();
  reset({ history: () => read.promise });
  const view = await open();
  try {
    f().sockets[0].handlers.onMessage(frame(11, "Середина"));
    read.resolve([message(10, "Начало"), message(12, "Конец")]);
    await view.ready();
    assert.deepEqual(bubble(view), ["Начало", "Середина", "Конец"]);
  } finally { view.unmount(); }
});

await checks.test("REST-история без order_id не принимает строки, обычный Retry сохраняет чат", async () => {
  let reads = 0;
  reset({ history: async () => ++reads === 1 ? [frame(10, "Строка без заказа")] : [message(12, "Подтверждённая история")] });
  const view = await open();
  try {
    assert.deepEqual(bubble(view), []);
    button(view.tree, "Повторить").props.onClick();
    await view.ready();
    assert.deepEqual(bubble(view), ["Подтверждённая история"]);
    assert.equal(f().reads.length, 2);
  } finally { view.unmount(); }
});

await checks.test("REST ACK без order_id не публикует строку и не стирает черновик", async () => {
  reset({ receiveRest: async (_id, body) => frame(91, body) });
  const view = await open();
  try {
    await type(view, "Защищённый черновик");
    await send(view).onClick();
    await view.ready();
    assert.deepEqual(bubble(view), []);
    assert.equal(field(view).value, "Защищённый черновик");
    assert.equal(f().rest.length, 1);
  } finally { view.unmount(); }
});

await checks.test("точный REST-адаптер такси разрешает одну попытку и проверяет владельца перед wire", async () => {
  reset();
  let recorded;
  let wire = 0;
  globalThis.__recordOneShotTaxi = (path, body, options) => {
    recorded = { path, body, options };
    options?.beforePost();
    wire++;
    return Promise.resolve(message(91, body.text));
  };
  const execute = await bundleComponent("src/api/chat.ts", {
    exportName: "sendOrderMessageRest",
    mocks: {
      "./client": 'export const API_BASE="http://127.0.0.1:1";' +
        'export const getToken=()=>"synthetic-token";' +
        'export const isAccountSession=o=>o.generation===globalThis.__taxiChatFixture.generation&&o.userId===globalThis.__taxiChatFixture.owner;' +
        'export const apiCommand=()=>{throw new Error("Unexpected HTTP");};' +
        'export const apiGet=apiCommand,apiDelete=apiCommand,apiUpload=apiCommand;' +
        'export const apiPost=(...args)=>globalThis.__recordOneShotTaxi(...args);' +
        'export const getSessionGeneration=()=>globalThis.__taxiChatFixture.generation;' +
        'export const isOwnApiUrl=()=>false,refreshRejectedToken=apiCommand;export class ApiError extends Error{}',
    },
  });
  try {
    const original = { generation: "taxi-A", userId: 7 };
    const controller = new AbortController();
    let callbacks = 0;
    const scope = { owner: original, signal: controller.signal, beforePost: () => { callbacks++; } };
    await execute(31, "Проверка одной попытки", undefined, scope);
    assert.equal(recorded.path, "/instant/orders/31/messages");
    assert.deepEqual(recorded.body, { text: "Проверка одной попытки", voice_url: undefined });
    assert.equal(recorded.options.signal, controller.signal);
    assert.equal(recorded.options._generation, original.generation);
    assert.equal(recorded.options.oneShot, true);
    f().owner = 12;
    f().generation = "taxi-B";
    assert.throws(() => execute(31, "Чужой вызов", undefined, scope), /scope changed/);
    assert.equal(callbacks, 1);
    assert.equal(wire, 1);
  } finally { delete globalThis.__recordOneShotTaxi; }
});

delete globalThis.__taxiChatFixture;
delete globalThis.__taxiChatErrors;
delete globalThis.window;
checks.done();
