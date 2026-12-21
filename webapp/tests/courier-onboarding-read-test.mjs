import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const draftKey = "courier-application";
const selfieUrl = "/fixture/courier-selfie.png";
const initialName = "Анкета Учебная";
const newerName = "Анкета Изменённая";
const approved = "Поздравляем — ты курьер Юлдаша!";
const pending = "Заявка на проверке";
const refresh = "Обновить статус";

class FixtureError extends Error {
  constructor(status) {
    super("Синтетический отказ");
    this.status = status;
  }
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function application(status) {
  return {
    id: 41, status, transport: "car", selfie_url: selfieUrl, invited_by: null,
    reject_reason: status === "rejected" ? "Фиктивная причина" : "",
    created_at: null, reviewed_at: null,
  };
}

function draft(fullName) {
  return { transport: "car", selfieUrl, fullName, carPlate: "", rulesOk: true };
}

const mock = "globalThis.__courierOnboardingFixture";
const mocks = {
  "/api/client": [
    "export const ApiError = " + mock + ".ApiError;",
    "export const getSessionGeneration = () => " + mock + ".generation;",
  ].join("\n"),
  "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};\n"
    + "export const getSessionGeneration = () => " + mock + ".generation;",
  "/auth/AuthProvider": "export const useAuth = () => " + mock + ".auth;",
  "react-router-dom": "export const useNavigate = () => (...args) => " + mock + ".navigation.push(args);",
  "/api/courier": [
    "export const fetchCourierApplication = (signal) => " + mock + ".get(signal);",
    "export const applyCourier = (body) => " + mock + ".submit(body);",
  ].join("\n"),
  "/api/driver": "export const uploadDoc = (...args) => " + mock + ".upload(...args);",
  "/utils/formDraft": `
    import { useEffect, useRef } from "react";
    const fixture = () => ${mock};
    export const readDraft = (key) => fixture().readDraft(key);
    export const clearDraft = (key) => fixture().clearDraft(key);
    export function useDraftSync(key, values, restore) {
      const owner = useRef(fixture().generation).current;
      const last = useRef(null);
      const serialized = JSON.stringify(values);
      useEffect(() => {
        if (owner !== fixture().generation) return;
        if (last.current === null) {
          last.current = serialized;
          const saved = readDraft(key);
          if (saved) restore(saved);
          return;
        }
        if (last.current !== serialized) {
          last.current = serialized;
          fixture().drafts.set(owner + ":" + key, structuredClone(values));
        }
      });
    }`,
};

async function fixture(language, run) {
  const reads = [];
  const writes = [];
  const uploads = [];
  const clears = [];
  const drafts = new Map();
  const fake = {
    generation: "session-a",
    auth: { isAuthed: true, status: "authed", user: { id: 41, role: "passenger" } },
    ApiError: FixtureError,
    reads, writes, uploads, clears, drafts,
    navigation: [],
    get(signal) {
      // The mock may settle even when aborted, like a callback already in the queue.
      const result = { ...deferred(), generation: this.generation, signal };
      reads.push(result);
      return result.promise;
    },
    submit(body) {
      const result = { ...deferred(), generation: this.generation, body };
      writes.push(result);
      return result.promise;
    },
    async upload(file, signal, generation) {
      uploads.push({ file, signal, generation });
      return { url: selfieUrl };
    },
    readDraft(key) {
      return structuredClone(drafts.get(this.generation + ":" + key) ?? null);
    },
    clearDraft(key) {
      clears.push({ generation: this.generation, key });
      drafts.delete(this.generation + ":" + key);
    },
  };
  const priorShallow = globalThis.__sh;
  const savedFetch = globalThis.fetch;
  globalThis.__courierOnboardingFixture = fake;
  globalThis.fetch = () => { throw new Error("Неподменённый сетевой транспорт"); };
  let outer;
  let inner;
  let identity;
  function focus(view) {
    globalThis.__sh = view.state;
    return view;
  }
  async function redraw() {
    const node = await focus(outer).settle();
    if (typeof node?.type !== "function") return node;
    if (!inner || identity.type !== node.type || identity.key !== node.key) {
      if (inner) focus(inner).unmount();
      identity = node;
      inner = mount(node.type, node.props);
    } else {
      inner.props = node.props;
    }
    return focus(inner).settle();
  }
  function leave() {
    if (inner) focus(inner).unmount();
    if (outer) focus(outer).unmount();
    inner = outer = identity = undefined;
  }
  try {
    const Screen = await bundleComponent("src/screens/CourierOnboardingScreen.tsx", {
      mocks: { ...mocks, "/i18n/lang": langMock(language) },
    });
    async function enter() {
      outer = mount(Screen);
      return redraw();
    }
    async function changeOwner() {
      fake.generation = "session-b";
      fake.auth = { ...fake.auth, user: { id: 42, role: "passenger" } };
      outer.state.dirty = true;
      return redraw();
    }
    await enter();
    await run({ ...fake, redraw, enter, leave, changeOwner, currentDraft: () => fake.readDraft(draftKey) });
  } finally {
    leave();
    delete globalThis.__courierOnboardingFixture;
    if (priorShallow === undefined) delete globalThis.__sh;
    else globalThis.__sh = priorShallow;
    globalThis.fetch = savedFetch;
  }
}

function findButton(tree, name) {
  const control = button(tree, name);
  assert.ok(control, "Кнопка отсутствует: " + name);
  return control;
}

function findInput(tree, kind) {
  const input = ofType(tree, "input").find((node) => (
    kind === "file" ? node.props.type === "file" : String(node.props.className).includes("field__input")
  ));
  assert.ok(input, "Поле анкеты отсутствует: " + kind);
  return input;
}

function show(read, value) {
  read.resolve({ application: value });
}

async function openForm(f, index = 0) {
  show(f.reads[index], null);
  const tree = await f.redraw();
  findButton(tree, "Отправить заявку");
  return tree;
}

async function fill(f, tree, name = initialName) {
  const file = new Blob([Uint8Array.of(137, 80, 78, 71)], { type: "image/png" });
  findInput(tree, "file").props.onChange({ target: { files: [file], value: "fixture.png" } });
  findInput(tree, "name").props.onChange({ target: { value: name } });
  const agreement = ofType(tree, "button").find((node) => node.props.role === "checkbox");
  assert.ok(agreement);
  agreement.props.onClick();
  const result = await f.redraw();
  assert.equal(f.uploads.at(-1).file, file);
  assert.equal(findButton(result, "Отправить заявку").props.disabled, false);
  assert.deepEqual(f.currentDraft(), draft(name));
  return result;
}

function startSubmit(f, tree) {
  const sending = findButton(tree, "Отправить заявку").props.onClick();
  assert.equal(f.writes.length, 1);
  assert.deepEqual(f.writes[0].body, {
    transport: "car", selfie_url: selfieUrl, full_name: initialName, car_plate: "", rules_accepted: true,
  });
  return sending;
}

async function captureReads(f, ru = true) {
  show(f.reads[0], application("pending"));
  const tree = await f.redraw();
  const callback = findButton(tree, ru ? refresh : "Статусты яңыртыу").props.onClick;
  callback();
  callback();
  assert.equal(f.reads.length, 3, "Два уже полученных обработчика запускают отдельные чтения");
}

const tests = checker();

for (const old of ["rejected", 404, 503]) {
  await tests.test("Запоздалый " + old + " сохраняет более новое одобрение", () => fixture(
    old === 503 ? "ba" : "ru", async (f) => {
      await captureReads(f, old !== 503);
      const expected = old === 503 ? "Ҡотлайбыҙ — һин Юлдаш курьеры!" : approved;
      show(f.reads[2], application("approved"));
      assert.ok(text(await f.redraw()).includes(expected));
      if (old === "rejected") show(f.reads[1], application("rejected"));
      else f.reads[1].reject(new FixtureError(old));
      const tree = await f.redraw();
      assert.ok(text(tree).includes(expected), "Старый ответ подменил новое одобрение");
      assert.equal(ofType(tree, "ErrorState").length, 0);
      assert.equal(f.writes.length, 0);
    },
  ));
}

await tests.test("Уход отменяет ручное чтение, поздний ответ не влияет на вернувшийся экран", () => fixture("ru", async (f) => {
  show(f.reads[0], application("pending"));
  findButton(await f.redraw(), refresh).props.onClick();
  const old = f.reads[1];
  f.leave();
  assert.ok(old.signal?.aborted, "Ручное чтение должно отменяться при уходе");
  await f.enter();
  show(f.reads[2], application("approved"));
  assert.ok(text(await f.redraw()).includes(approved));
  show(old, application("rejected"));
  assert.ok(text(await f.redraw()).includes(approved));
  assert.equal(f.writes.length, 0);
}));

await tests.test("Смена владельца отменяет старое чтение и отфильтровывает его ответ", () => fixture("ru", async (f) => {
  const old = f.reads[0];
  await f.changeOwner();
  assert.ok(old.signal?.aborted);
  assert.equal(f.reads[1]?.generation, "session-b", "Новый владелец должен сам прочитать заявку");
  show(f.reads[1], application("approved"));
  assert.ok(text(await f.redraw()).includes(approved));
  show(old, application("rejected"));
  assert.ok(text(await f.redraw()).includes(approved));
  assert.equal(f.writes.length, 0);
}));

await tests.test("Текущий ответ 404 открывает пустую анкету без команды записи", () => fixture("ba", async (f) => {
  f.reads[0].reject(new FixtureError(404));
  const tree = await f.redraw();
  assert.equal(findButton(tree, "Заявка ебәреү").props.disabled, true);
  assert.equal(f.writes.length, 0);
}));

await tests.test("Текущий ответ 503 даёт повтор только чтения", () => fixture("ru", async (f) => {
  f.reads[0].reject(new FixtureError(503));
  const [error] = ofType(await f.redraw(), "ErrorState");
  assert.equal(typeof error?.props.onRetry, "function");
  error.props.onRetry();
  assert.equal(f.reads.length, 2);
  show(f.reads[1], application("approved"));
  assert.ok(text(await f.redraw()).includes(approved));
  assert.equal(f.writes.length, 0);
}));

await tests.test("Подтверждение отправки сохраняет изменённые тем временем поля", () => fixture("ru", async (f) => {
  const tree = await fill(f, await openForm(f));
  const sending = startSubmit(f, tree);
  findInput(await f.redraw(), "name").props.onChange({ target: { value: newerName } });
  await f.redraw();
  assert.deepEqual(f.currentDraft(), draft(newerName));
  f.writes[0].resolve(application("pending"));
  await sending;
  assert.ok(text(await f.redraw()).includes(pending));
  assert.deepEqual(f.currentDraft(), draft(newerName));
  assert.deepEqual(f.clears, []);
}));

await tests.test("Подтверждение с покинутого экрана сохраняет новый черновик того же владельца", () => fixture("ru", async (f) => {
  const sending = startSubmit(f, await fill(f, await openForm(f)));
  f.leave();
  await f.enter();
  const form = await openForm(f, 1);
  assert.equal(findInput(form, "name").props.value, initialName);
  findInput(form, "name").props.onChange({ target: { value: newerName } });
  await f.redraw();
  assert.deepEqual(f.currentDraft(), draft(newerName));
  f.writes[0].resolve(application("pending"));
  await sending;
  assert.equal(findInput(await f.redraw(), "name").props.value, newerName);
  assert.deepEqual(f.currentDraft(), draft(newerName));
  assert.deepEqual(f.clears, []);
  assert.equal(f.writes.length, 1);
}));

await tests.test("Подтверждение очищает отправленный черновик, старое чтение не заменяет подтверждение", () => fixture("ru", async (f) => {
  await captureReads(f);
  const sending = startSubmit(f, await fill(f, await openForm(f, 2)));
  f.writes[0].resolve(application("pending"));
  await sending;
  assert.ok(text(await f.redraw()).includes(pending));
  assert.equal(f.currentDraft(), null);
  assert.deepEqual(f.clears, [{ generation: "session-a", key: draftKey }]);
  show(f.reads[1], application("rejected"));
  assert.ok(text(await f.redraw()).includes(pending), "Чтение началось раньше подтверждённой отправки");
  assert.equal(f.currentDraft(), null);
  assert.equal(f.writes.length, 1);
}));

tests.done();
