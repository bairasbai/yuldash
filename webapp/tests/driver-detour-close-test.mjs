import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ROOT, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const stamp = "2026-12-06T10:00:00Z";
const ride = { id: 81, driver_id: 41, status: "active", can_close_detour_requests: true };
const owner = { generation: "same-owner", userId: ride.driver_id };
const client = `
  const h = () => globalThis.__detourClose;
  export class ApiError extends Error { constructor(status){super("fixture");this.status=status;} }
  export const getAccountSession = () => h().owner;
  export const isAccountSession = (owner) => h().owner?.generation === owner.generation && h().owner?.userId === owner.userId;
`;
const driver = `
  const h = () => globalThis.__detourClose;
  export const closeRideDetourRequests = async (id, owner, signal, allowAttempt) => {
    if (!await allowAttempt()) throw new Error("stale scope");
    h().writes.push({id, owner, signal});
    return h().post(signal);
  };
  export const fetchDriverRides = async (status, signal, owner) => {
    h().reads.push({status, signal, owner});
    return h().read(signal);
  };
`;

const t = checker();

function deferred() {
  let resolve;
  const promise = new Promise(settle => { resolve = settle; });
  return { promise, resolve };
}

async function controls(lang = "ru", options = {}) {
  const state = globalThis.__detourClose = {
    owner, writes: [], reads: [],
    post: async () => ({ id: ride.id, detour_requests_closed_at: stamp }),
    read: async () => [ride],
  };
  const Action = await bundleComponent("src/components/RideCloseDetourRequestsAction.tsx", {
    mocks: { "/api/client": client, "/api/driver": driver, "/i18n/lang": langMock(lang) },
  });
  const wrapper = mount(Action, { ride: { ...ride, ...options } }).render();
  if (!wrapper) return { state, wrapper };
  const h = mount(wrapper.type, wrapper.props);
  h.render();
  return { h, state, wrapper };
}

const labels = {
  ru: {
    action: "Закрыть заявки на заезд", closed: "Новые заявки на заезд закрыты",
    text: "Ранее поданные заявки сохранятся. Открыть приём заново для этого рейса нельзя.",
    confirm: "Закрыть", cancel: "Отмена", busy: "Закрываем…",
  },
  ba: {
    action: "Өҫтәмә инеүгә ғаризаларҙы ябыу", closed: "Өҫтәмә инеүгә яңы ғаризалар ябылды",
    text: "Алдан бирелгән ғаризалар һаҡланасаҡ. Был рейсҡа ҡабул итеүҙе яңынан асып булмай.",
    confirm: "Ябыу", cancel: "Кире алыу", busy: "Ябабыҙ…",
  },
};

async function open(h, label = labels.ru.action) {
  button(h.tree, label).props.onClick();
  await h.settle();
  return dialog(h);
}

function dialog(h) {
  return ofType(h.tree, "AlertDialog")[0];
}

for (const [lang, copy] of Object.entries(labels)) {
  await t.test(`${lang}: закрытие требует подтверждения, сохраняет заявку один раз`, async () => {
    const { h, state } = await controls(lang);
    const pending = deferred();
    state.post = () => pending.promise;
    const sheet = await open(h, copy.action);
    assert.equal(sheet.props.title, copy.action);
    assert.equal(sheet.props.text, copy.text);
    assert.equal(sheet.props.confirm.label, copy.confirm);
    assert.equal(sheet.props.dismiss.label, copy.cancel);
    assert.equal(state.writes.length, 0);
    sheet.props.confirm.onClick();
    sheet.props.confirm.onClick();
    await h.settle();
    assert.equal(dialog(h).props.confirm.label, copy.busy);
    assert.equal(dialog(h).props.confirm.disabled, true);
    assert.equal(state.writes.length, 1);
    assert.equal(state.writes[0].id, ride.id);
    assert.deepEqual(state.writes[0].owner, owner);
    pending.resolve({ id: ride.id, detour_requests_closed_at: stamp });
    await h.settle();
    assert.equal(text(h.tree), copy.closed);
    assert.equal(dialog(h), undefined);
    assert.equal(state.reads.length, 0);
  });
}

await t.test("старый сервер, чужой рейс и смена доступности закрывают действие", async () => {
  const old = await controls("ru", { can_close_detour_requests: undefined });
  assert.equal(old.h.tree, null);
  const alreadyClosed = await controls("ru", { can_close_detour_requests: false, detour_requests_closed_at: stamp });
  assert.equal(text(alreadyClosed.h.tree), labels.ru.closed);
  assert.equal(alreadyClosed.state.writes.length, 0);
  const other = await controls("ru", { driver_id: 86 });
  assert.equal(other.wrapper, null);
  const { h, state } = await controls();
  const sheet = await open(h);
  h.props = { ...h.props, ride: { ...ride, has_departed: true } };
  h.render();
  assert.equal(h.tree, null);
  sheet.props.confirm.onClick();
  await h.settle();
  assert.equal(state.writes.length, 0);
});

await t.test("отмена диалога отбрасывает старое подтверждение", async () => {
  const { h, state } = await controls();
  const dismissed = await open(h);
  dismissed.props.dismiss.onClick();
  await h.settle();
  assert.equal(dialog(h), undefined);
  const active = await open(h);
  dismissed.props.confirm.onClick();
  await h.settle();
  assert.equal(state.writes.length, 0);
  active.props.confirm.onClick();
  await h.settle();
  assert.equal(state.writes.length, 1);
});

await t.test("таймаут POST открывает свежую сверку того же владельца", async () => {
  const { h, state } = await controls();
  state.post = signal => new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(new Error("request timed out")), { once: true }));
  state.read = async () => [{ ...ride, can_close_detour_requests: false, detour_requests_closed_at: stamp }];
  const sheet = await open(h);
  const scheduled = [];
  const original = globalThis.setTimeout;
  globalThis.setTimeout = (fn, ms, ...args) => {
    if (ms === 10000) scheduled.push(fn);
    return original(fn, ms, ...args);
  };
  try {
    sheet.props.confirm.onClick();
    await h.settle();
    assert.equal(state.writes.length, 1);
    scheduled[0]();
    await h.settle();
    assert.equal(state.reads.length, 1);
    assert.equal(state.reads[0].status, "all");
    assert.deepEqual(state.reads[0].owner, owner);
    assert.equal(state.writes[0].signal.aborted, true);
    assert.equal(state.reads[0].signal.aborted, false);
    assert.equal(text(h.tree), labels.ru.closed);
    assert.equal(state.writes.length, 1);
  } finally {
    globalThis.setTimeout = original;
    h.unmount();
  }
});

await t.test("если исход неизвестен, эту команду можно повторить вручную", async () => {
  const { h, state } = await controls("ba");
  state.post = async () => { throw new Error("response lost"); };
  state.read = async () => { throw new Error("read unavailable"); };
  (await open(h, labels.ba.action)).props.confirm.onClick();
  await h.settle();
  const sheet = dialog(h);
  assert.equal(state.writes.length, 1);
  assert.equal(state.reads.length, 1);
  assert.equal(text(sheet.props.children), "Ғаризаларҙы ябып булманы. Ҡабатла.");
  state.post = async () => ({ id: ride.id, detour_requests_closed_at: stamp });
  sheet.props.confirm.onClick();
  await h.settle();
  assert.deepEqual(state.writes.map(write => [write.id, write.owner]), [[ride.id, owner], [ride.id, owner]]);
  assert.equal(text(h.tree), labels.ba.closed);
});

await t.test("сверка не выдаёт закрытие по ошибочному штампу или чужому рейсу", async () => {
  const { h, state } = await controls();
  state.post = async () => ({ id: ride.id + 1, detour_requests_closed_at: stamp });
  state.read = async () => [{ ...ride, driver_id: 2, detour_requests_closed_at: stamp }];
  (await open(h)).props.confirm.onClick();
  await h.settle();
  assert.equal(h.tree, null);
  assert.equal(state.reads.length, 1);
  assert.equal(state.writes.length, 1);
});

await t.test("уход или смена аккаунта до ответа POST прекращают работу со старым рейсом", async () => {
  for (const reason of ["unmount", "owner"]) {
    const { h, state } = await controls();
    const pending = deferred();
    state.post = () => pending.promise;
    (await open(h)).props.confirm.onClick();
    await h.settle();
    if (reason === "unmount") {
      h.unmount();
      assert.equal(state.writes[0].signal.aborted, true);
    } else {
      state.owner = { generation: "new-owner", userId: owner.userId + 1 };
      h.render();
      assert.equal(h.tree, null);
    }
    pending.resolve({ id: ride.id, detour_requests_closed_at: stamp });
    await h.settle();
    assert.equal(state.reads.length, 0);
    assert.ok(!text(h.tree).includes(labels.ru.closed));
  }
});

await t.test("кабинет показывает действие рядом с контролем посадки, POST нельзя перепроиграть транспортом", async () => {
  const source = readFileSync(ROOT + "src/screens/DriverCabinetScreen.tsx", "utf8");
  assert.match(source, /<RideCloseBoardingAction[\s\S]*?<RideCloseDetourRequestsAction ride=\{r\} \/>[\s\S]*?<RideSeatReviewAction/);
  const scope = globalThis.__detourTransport = [];
  const close = await bundleComponent("src/api/driver.ts", {
    exportName: "closeRideDetourRequests",
    mocks: { "/client": `export const apiGet=()=>{},apiPost=()=>{},apiDelete=()=>{},apiUpload=()=>{};
      export const apiCommand=(...args)=>{globalThis.__detourTransport.push(args);return Promise.resolve({});};` },
  });
  const signal = new AbortController().signal;
  const guard = () => Promise.resolve(true);
  await close(ride.id, owner, signal, guard);
  assert.deepEqual(scope, [[`/rides/${ride.id}/close-detour-requests`, owner, {
    method: "POST", signal, oneShot: true, allowAttempt: guard,
  }]]);
});

t.done();
