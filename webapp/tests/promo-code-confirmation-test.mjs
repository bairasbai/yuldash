import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const empty = { promo: null };
const ack = { ok: true, kind: "welcome", perk_value: 0, message_ru: "Промокод подтверждён", message_ba: "Промокод раҫланды" };
const other = { promo: { code: "EXISTING", title: "", kind: "welcome", perk_value: 0 } };
const wording = {
  ru: { apply: "Применить", check: "Проверить промокод", unknown: "Не удалось подтвердить активацию", confirm: ack.message_ru },
  ba: { apply: "Ҡулланыу", check: "Промокодты тикшереү", unknown: "Әүҙемләштереүҙе раҫлап булманы", confirm: ack.message_ba },
};
const ownerA = { userId: 28101, generation: "synthetic-a" };
const ownerB = { userId: 28102, generation: "synthetic-b" };

class FixtureError extends Error {
  constructor(status, message = "Synthetic response", code = "") {
    super(message);
    this.status = status;
    this.code = code;
  }
}

const client = `export const ApiError = globalThis.NodePromoFixtureError;
export const getAccountSession = () => globalThis.__promo281.owner;
export const getSessionGeneration = () => getAccountSession().generation;
export const isAccountSession = owner => getAccountSession().userId === owner.userId &&
  getAccountSession().generation === owner.generation;
export async function apiCommand(path, owner, request) {
  const test = globalThis.__promo281;
  if (request.method === "POST") await test.beforePost();
  if (request.signal.aborted || !isAccountSession(owner) || !await request.allowAttempt()) {
    throw new ApiError(409, "Fixture scope changed", "command_scope_changed");
  }
  test.wire.push({ path, owner, method: request.method, body: request.body, oneShot: request.oneShot });
  if (request.method === "GET") return test.nextRead();
  return test.nextPost();
}
export function apiGet() { throw new Error("Promo stats are out of scope in this fixture"); }`;

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

const input = tree => all(tree).find(node => node.type === "input");
const alerts = tree => all(tree).filter(node => node.props?.role === "alert").map(text).join(" ");

async function open(lang, overrides = {}) {
  const state = {
    owner: ownerA, authStatus: "authed", authOwner: ownerA,
    wire: [], events: [], failures: [],
    nextRead: async () => empty, nextPost: async () => ack,
    beforePost: async () => {}, analyticsFails: false, ...overrides,
  };
  globalThis.__promo281 = state;
  const Screen = await bundleComponent("src/screens/PromoCodeScreen.tsx", {
    real: ["/api/promo"],
    mocks: {
      "react-router-dom": "export const useNavigate=()=>()=>{};",
      "/i18n/lang": langMock(lang),
      "/api/client": client,
      "./client": client,
      "/auth/AuthProvider": "export const useAuth=()=>({status:globalThis.__promo281.authStatus,user:{id:globalThis.__promo281.authOwner?.userId}});",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "../analytics": "export function track(name){ const s=globalThis.__promo281; s.events.push(name); if(s.analyticsFails) throw new Error('synthetic analytics'); }",
    },
  });
  const view = mount(Screen);
  view.render();
  await view.settle();
  const words = wording[lang];
  const posts = () => state.wire.filter(record => record.method === "POST");
  const reads = () => state.wire.filter(record => record.method === "GET");
  async function enter(value = "synthetic281") {
    input(view.tree).props.onChange({ target: { value } });
    await view.settle();
    return button(view.tree, words.apply).props.onClick;
  }
  return { state, view, words, posts, reads, enter };
}

globalThis.fetch = async () => { throw new Error("Fixture must not reach native network"); };
globalThis.NodePromoFixtureError = FixtureError;

for (const lang of Object.keys(wording)) {
  await checks.test(lang + " exact ACK survives pending and failed detail lookup", async () => {
    const f = await open(lang, { analyticsFails: true });
    const read = deferred();
    f.state.nextRead = () => read.promise.then(() => { throw new FixtureError(503); });
    const submit = await f.enter();
    await Promise.all([submit(), submit()]);
    await f.view.settle();
    assert.match(text(f.view.tree), new RegExp(f.words.confirm));
    assert.equal(input(f.view.tree), undefined);
    assert.deepEqual(f.posts().map(p => [p.path, p.body, p.oneShot]), [
      ["/promo/apply", '{"code":"SYNTHETIC281"}', true],
    ]);
    assert.deepEqual(f.state.events, ["promo_apply"]);
    assert.equal(f.reads().length, 2);
    read.resolve();
    await f.view.settle();
    assert.ok(text(f.view.tree).includes(f.words.confirm));
    assert.ok(button(f.view.tree, f.words.check));
    f.view.unmount();
  });

  await checks.test(lang + " stale and missing readback preserve confirmation", async () => {
    const f = await open(lang);
    f.state.nextRead = async () => other;
    await (await f.enter())();
    await f.view.settle();
    assert.ok(text(f.view.tree).includes(f.words.confirm));
    assert.ok(!text(f.view.tree).includes("EXISTING"));
    f.state.nextRead = async () => empty;
    const reread = button(f.view.tree, f.words.check).props.onClick;
    reread();
    reread();
    await f.view.settle();
    assert.ok(text(f.view.tree).includes(f.words.confirm));
    assert.equal(f.reads().length, 3);
    f.state.nextRead = async () => ({ ...other, promo: { ...other.promo, code: "SYNTHETIC281" } });
    button(f.view.tree, f.words.check).props.onClick();
    await f.view.settle();
    assert.ok(text(f.view.tree).includes("SYNTHETIC281"));
    reread();
    await f.view.settle();
    assert.equal(f.reads().length, 4);
    assert.equal(f.posts().length, 1);
    f.view.unmount();
  });

  for (const failure of [new FixtureError(0), new FixtureError(408), new FixtureError(503), { ...ack, message_ba: "" }]) {
    const kind = failure instanceof FixtureError ? String(failure.status) : "malformed ACK";
    await checks.test(lang + " unknown activation uses only a manual account read: " + kind, async () => {
      const f = await open(lang, {
        nextPost: async () => {
          if (failure instanceof Error) throw failure;
          return failure;
        },
      });
      const submit = await f.enter();
      await submit();
      await f.view.settle();
      assert.ok(alerts(f.view.tree).includes(f.words.unknown));
      assert.equal(input(f.view.tree), undefined);
      assert.equal(f.reads().length, 1);
      await submit();
      assert.equal(f.posts().length, 1);
      button(f.view.tree, f.words.check).props.onClick();
      await f.view.settle();
      assert.ok(alerts(f.view.tree).includes(f.words.unknown));
      f.state.nextRead = async () => other;
      button(f.view.tree, f.words.check).props.onClick();
      await f.view.settle();
      assert.ok(text(f.view.tree).includes("EXISTING"));
      assert.ok(!text(f.view.tree).includes(f.words.confirm));
      await submit();
      assert.equal(f.posts().length, 1);
      assert.equal(f.reads().length, 3);
      assert.deepEqual(f.state.events, []);
      f.view.unmount();
    });
  }
}

await checks.test("a definite code rejection remains editable on a ready screen", async () => {
  const f = await open("ru", { nextPost: async () => { throw new FixtureError(404, "Синтетический отказ"); } });
  await (await f.enter())();
  await f.view.settle();
  assert.ok(alerts(f.view.tree).includes("Синтетический отказ"));
  assert.equal(input(f.view.tree).props.disabled, false);
  assert.equal(f.posts().length, 1);
  assert.equal(f.reads().length, 1);
  assert.deepEqual(f.state.events, []);
  f.view.unmount();
});

for (const boundary of ["owner", "unmount"]) {
  await checks.test(boundary + " prevents a pending wire command", async () => {
    const held = deferred();
    const f = await open("ru", { beforePost: () => held.promise });
    const oldSubmit = await f.enter();
    const pending = oldSubmit();
    if (boundary === "unmount") f.view.unmount();
    else {
      f.state.owner = ownerB;
      f.state.authOwner = ownerB;
      f.view.render();
      await f.view.settle();
    }
    held.resolve();
    await pending;
    await oldSubmit();
    assert.equal(f.posts().length, 0);
    assert.deepEqual(f.state.events, []);
    if (boundary === "owner") f.view.unmount();
  });
}

await checks.test("an older account's ACK never becomes the new account's promo", async () => {
  const held = deferred();
  const f = await open("ba", { nextPost: () => held.promise });
  const oldSubmit = await f.enter();
  const pending = oldSubmit();
  await f.view.settle();
  assert.equal(f.posts().length, 1);
  f.state.owner = ownerB;
  f.state.authOwner = ownerB;
  f.view.render();
  await f.view.settle();
  held.resolve(ack);
  await pending;
  await oldSubmit();
  await f.view.settle();
  assert.equal(input(f.view.tree).props.value, "");
  assert.ok(!text(f.view.tree).includes(f.words.confirm));
  assert.equal(f.posts().length, 1);
  assert.deepEqual(f.state.events, []);
  f.view.unmount();
});

await checks.test("initial unavailable feature retains Soon, initial ordinary error can retry", async () => {
  const soon = await open("ru", { nextRead: async () => { throw new FixtureError(405); } });
  assert.match(text(soon.view.tree), /Промокоды скоро/);
  assert.equal(input(soon.view.tree), undefined);
  soon.view.unmount();

  const error = await open("ru", { nextRead: async () => { throw new FixtureError(503); } });
  assert.match(text(error.view.tree), /Не получилось загрузить/);
  error.state.nextRead = async () => empty;
  button(error.view.tree, "Повторить").props.onClick();
  await error.view.settle();
  assert.ok(input(error.view.tree));
  assert.equal(error.reads().length, 2);
  error.view.unmount();
});


await checks.test("a retained initial read retry cannot hide a later activation", async () => {
  const f = await open("ru", { nextRead: async () => { throw new FixtureError(503); } });
  const initialRetry = button(f.view.tree, "Повторить").props.onClick;
  f.state.nextRead = async () => empty;
  initialRetry();
  await f.view.settle();
  await (await f.enter())();
  await f.view.settle();
  assert.ok(text(f.view.tree).includes(f.words.confirm));
  f.state.nextRead = async () => { throw new FixtureError(503); };
  initialRetry();
  await f.view.settle();
  assert.ok(text(f.view.tree).includes(f.words.confirm));
  assert.equal(f.reads().length, 3);
  f.view.unmount();
});

const malformed = { promo: { code: "SYNTHETIC281", title: { wrong: true }, kind: "welcome", perk_value: 0 } };

await checks.test("malformed readback cannot replace or crash a confirmed screen", async () => {
  const f = await open("ba");
  f.state.nextRead = async () => malformed;
  await (await f.enter())();
  await f.view.settle();
  assert.ok(text(f.view.tree).includes(f.words.confirm));
  assert.ok(button(f.view.tree, f.words.check));
  assert.ok(!text(f.view.tree).includes("SYNTHETIC281"));
  f.view.unmount();
});

await checks.test("malformed first read shows the initial error and remains retryable", async () => {
  const f = await open("ru", { nextRead: async () => malformed });
  assert.match(text(f.view.tree), /Не получилось загрузить/);
  f.state.nextRead = async () => empty;
  button(f.view.tree, "Повторить").props.onClick();
  await f.view.settle();
  assert.ok(input(f.view.tree));
  f.view.unmount();
});

checks.done();
