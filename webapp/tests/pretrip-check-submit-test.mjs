import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const firstUser = { userId: 28501, generation: "fake-owner-a" };
const secondUser = { userId: 28502, generation: "fake-owner-b" };
const initial = { required: true, confirmed: false, day: "2026-01-11", confirmed_at: null, note: "" };
const confirmed = { ...initial, confirmed: true, confirmed_at: "2026-01-11T12:00:00", note: "Фиктивная заметка" };
const words = {
  ru: { confirm: "Подтвердить готовность", check: "Проверить статус", done: "Готовность подтверждена" },
  ba: { confirm: "Әҙерлекте раҫлау", check: "Торошто тикшереү", done: "Әҙерлек раҫланды" },
};
class FixtureError extends Error {
  constructor(status, message = "Synthetic response") { super(message); this.status = status; }
}
globalThis.neon285Error = FixtureError;
globalThis.fetch = async () => { throw new Error("Native network forbidden"); };
function deferred() {
  let resolve, reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}
const transport = "export const ApiError=globalThis.neon285Error;" +
  "const test=()=>globalThis.neon285;" +
  "export const getAccountSession=()=>test().current;" +
  "export const getSessionGeneration=()=>getAccountSession().generation;" +
  "export const isAccountSession=o=>o.generation===getSessionGeneration()&&o.userId===getAccountSession().userId;" +
  "export const apiGet=(path)=>{test().wire.push({method:'GET',path});return test().read();};" +
  "export async function apiCommand(path,owner,opts){if(!isAccountSession(owner)||opts.signal?.aborted||!await opts.allowAttempt())throw new ApiError(409);return apiGet(path);}" +
  "export async function apiPost(path,body,opts){await test().beforeWire();opts?.beforePost?.();" +
  "test().wire.push({method:'POST',path,body,oneShot:opts?.oneShot}); return test().post();}";
const fields = tree => all(tree).filter(node => node.props?.role === "checkbox");
const noteField = tree => all(tree).find(node => node.type === "textarea");

async function open(language, options = {}) {
  const state = {
    wire: [], current: firstUser, authed: firstUser,
    read: async () => initial, post: async () => confirmed, beforeWire: async () => {},
    ...options,
  };
  globalThis.neon285 = state;
  const Screen = await bundleComponent("src/screens/PretripCheckScreen.tsx", {
    real: ["/api/instant"],
    mocks: {
      "react-router-dom": "export const useNavigate=()=>()=>{};",
      "/i18n/lang": langMock(language),
      "/auth/AuthProvider": "export const useAuth=()=>({status:'authed',user:{id:globalThis.neon285.authed.userId}});",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/api/client": transport, "./client": transport,
    },
  });
  const view = mount(Screen);
  view.render();
  await view.settle();
  const label = words[language];
  const requests = method => state.wire.filter(req => req.method === method);
  async function select(note = "  Фиктивная заметка  ") {
    for (let index = 0; index < fields(view.tree).length; index++) {
      fields(view.tree)[index].props.onClick();
      await view.settle();
    }
    noteField(view.tree).props.onChange({ target: { value: note } });
    await view.settle();
    return button(view.tree, label.confirm).props.onClick;
  }
  return { view, state, label, requests, select };
}

for (const language of Object.keys(words)) {
  await checks.test(language + " freezes displayed and retained pretrip inputs during a single request", async () => {
    const held = deferred();
    const f = await open(language, { post: () => held.promise });
    const send = await f.select();
    const oldCheckbox = fields(f.view.tree)[0].props.onClick;
    const oldNote = noteField(f.view.tree).props.onChange;
    const one = send();
    const duplicate = send();
    oldCheckbox();
    oldNote({ target: { value: "Другая фиктивная заметка" } });
    await f.view.settle();
    assert.equal(f.requests("POST").length, 1);
    const submitted = f.requests("POST")[0];
    assert.deepEqual([submitted.path, submitted.oneShot, submitted.body], [
      "/taxi/pretrip", true,
      { health_ok: true, car_ok: true, no_alcohol: true, note: "Фиктивная заметка" },
    ]);
    assert.ok(fields(f.view.tree).every(input => input.props.disabled && input.props["aria-checked"]));
    assert.equal(noteField(f.view.tree).props.disabled, true);
    assert.equal(noteField(f.view.tree).props.value, "  Фиктивная заметка  ");
    held.resolve(confirmed);
    await Promise.all([one, duplicate]);
    await f.view.settle();
    await send();
    assert.equal(f.requests("POST").length, 1);
    assert.ok(text(f.view.tree).includes(f.label.done));
    f.view.unmount();
  });

  await checks.test(language + " loss of response calls only an explicit status GET and preserves the form", async () => {
    const f = await open(language, { post: async () => { throw new FixtureError(503); } });
    const send = await f.select();
    await send();
    await f.view.settle();
    await send();
    assert.equal(f.requests("POST").length, 1);
    assert.equal(f.requests("GET").length, 1);
    assert.ok(!text(f.view.tree).includes(f.label.done));
    f.state.read = async () => { throw new FixtureError(503); };
    const receipt = button(f.view.tree, f.label.check).props.onClick;
    receipt();
    await f.view.settle();
    await send();
    assert.equal(f.requests("POST").length, 1);
    assert.ok(fields(f.view.tree).every(input => input.props.disabled));
    f.state.read = async () => initial;
    receipt();
    await f.view.settle();
    assert.equal(f.requests("GET").length, 3);
    assert.equal(f.requests("POST").length, 1);
    assert.equal(noteField(f.view.tree).props.value, "  Фиктивная заметка  ");
    assert.ok(fields(f.view.tree).every(input => !input.props.disabled && input.props["aria-checked"]));
    await send();
    assert.equal(f.requests("POST").length, 1);
    await button(f.view.tree, f.label.confirm).props.onClick();
    await f.view.settle();
    assert.equal(f.requests("POST").length, 2);
    receipt();
    await f.view.settle();
    assert.equal(f.requests("GET").length, 3);
    f.view.unmount();
  });
}

await checks.test("a retained submit cannot send an earlier revision or another owner's form", async () => {
  const f = await open("ru");
  const previous = await f.select();
  fields(f.view.tree)[0].props.onClick();
  await f.view.settle();
  await previous();
  assert.equal(f.requests("POST").length, 0);
  fields(f.view.tree)[0].props.onClick();
  await f.view.settle();
  const beforeSwap = button(f.view.tree, f.label.confirm).props.onClick;
  f.state.current = secondUser;
  f.state.authed = secondUser;
  f.view.render();
  await f.view.settle();
  await beforeSwap();
  assert.equal(f.requests("POST").length, 0);
  assert.ok(fields(f.view.tree).every(row => !row.props["aria-checked"]));
  f.view.unmount();
});

await checks.test("a definite rejection restores normal editing without clearing answers", async () => {
  const f = await open("ba", { post: async () => { throw new FixtureError(422); } });
  const original = await f.select("Черновик");
  await original();
  await f.view.settle();
  assert.equal(f.requests("POST").length, 1);
  assert.equal(f.requests("GET").length, 1);
  assert.ok(fields(f.view.tree).every(row => !row.props.disabled && row.props["aria-checked"]));
  assert.equal(noteField(f.view.tree).props.value, "Черновик");
  const available = button(f.view.tree, f.label.confirm);
  assert.ok(available);
  await original();
  assert.equal(f.requests("POST").length, 1);
  f.state.post = async () => confirmed;
  await available.props.onClick();
  await f.view.settle();
  assert.equal(f.requests("POST").length, 2);
  assert.ok(text(f.view.tree).includes(f.label.done));
  f.view.unmount();
});

await checks.test("an unconfirmed success-shaped reply requires a status read", async () => {
  const f = await open("ru", { post: async () => initial });
  await (await f.select())();
  await f.view.settle();
  assert.ok(button(f.view.tree, f.label.check));
  f.state.read = async () => confirmed;
  button(f.view.tree, f.label.check).props.onClick();
  await f.view.settle();
  assert.ok(text(f.view.tree).includes(f.label.done));
  assert.equal(f.requests("POST").length, 1);
  f.view.unmount();
});

await checks.test("a mounted screen represents already confirmed status without a new command", async () => {
  const f = await open("ba", { read: async () => confirmed });
  assert.ok(text(f.view.tree).includes(f.label.done));
  assert.equal(f.requests("POST").length, 0);
  f.view.unmount();
});

await checks.test("a held pre-wire submit cannot pass the current-owner check after a switch", async () => {
  const beforeWire = deferred();
  const f = await open("ru", { beforeWire: () => beforeWire.promise });
  const submit = await f.select();
  const pending = submit();
  f.state.current = secondUser;
  f.state.authed = secondUser;
  f.view.render();
  await f.view.settle();
  beforeWire.resolve();
  await pending;
  await f.view.settle();
  assert.equal(f.requests("POST").length, 0);
  assert.equal(noteField(f.view.tree).props.value, "");
  assert.ok(fields(f.view.tree).every(row => !row.props["aria-checked"]));
  f.view.unmount();
});

await checks.test("a malformed positive result is not shown as a confirmation", async () => {
  const f = await open("ba", { post: async () => ({ ...confirmed, confirmed_at: "bad date" }) });
  await (await f.select())();
  await f.view.settle();
  assert.ok(!text(f.view.tree).includes(f.label.done));
  assert.ok(button(f.view.tree, f.label.check));
  assert.equal(f.requests("POST").length, 1);
  assert.equal(f.requests("GET").length, 1);
  f.view.unmount();
});

await checks.test("initial unavailable status keeps the Soon card and an old failing retry is retired", async () => {
  const soon = await open("ru", { read: async () => { throw new FixtureError(403); } });
  assert.ok(all(soon.view.tree).some(node => node.type === "EmptyStateCard"));
  assert.equal(soon.requests("POST").length, 0);
  soon.view.unmount();

  const f = await open("ru", { read: async () => { throw new FixtureError(503); } });
  const retry = all(f.view.tree).find(node => node.type === "ErrorState").props.onRetry;
  f.state.read = async () => initial;
  retry();
  await f.view.settle();
  assert.equal(fields(f.view.tree).length, 3);
  retry();
  await f.view.settle();
  assert.equal(f.requests("GET").length, 2);
  f.view.unmount();
});


for (const bad of [
  { day: "2026-99-99" },
  { day: "2026-02-31" },
  { confirmed_at: "2026-01-11" },
  { confirmed_at: "1" },
]) {
  await checks.test("untrusted date cannot confirm the pretrip: " + (bad.day ?? bad.confirmed_at), async () => {
    const f = await open("ru", { post: async () => ({ ...confirmed, ...bad }) });
    await (await f.select())();
    await f.view.settle();
    assert.ok(button(f.view.tree, f.label.check));
    assert.ok(!text(f.view.tree).includes(f.label.done));
    f.view.unmount();
  });
}

for (const stamp of ["2026-01-11T12:00:00.123456", "2026-01-11T12:00:00.123456+03:00"]) {
  await checks.test("the server's precise timestamp is accepted: " + stamp, async () => {
    const f = await open("ba", { post: async () => ({ ...confirmed, required: false, confirmed_at: stamp }) });
    await (await f.select())();
    await f.view.settle();
    assert.ok(text(f.view.tree).includes(f.label.done));
    assert.equal(f.requests("POST").length, 1);
    f.view.unmount();
  });
}

checks.done();
