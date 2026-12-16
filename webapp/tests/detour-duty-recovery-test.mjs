import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount } from "./shallow-harness.mjs";

const t = checker();
const owner = { generation: "synthetic-session", userId: 10 };
const fixture = globalThis.__detourDutyFixture = {};
fixture.ApiError = class extends Error {
  constructor(status) {
    super("fixture failure");
    this.status = status;
  }
};
const api = `
  const f=globalThis.__detourDutyFixture;
  export const ApiError=f.ApiError, isAccountSession=owner=>owner.generation===f.generation;
  export function apiCommand(path, owner, options) {
    f.calls.push({path, owner, method:options.method, body:options.body, oneShot:options.oneShot});
    return Promise.resolve().then(()=>f.request(options.method));
  }
`;
const followup = { assigned: true, responsible_name: "Азат", delay_reason: "", next_review_at: null };
const rights = { responsible_id: owner.userId, offered_to_id: null, can_update: true, can_claim: false, can_accept: false };
const original = { id: 42, status: "under_review", detour_revision: 7, detour_followup: followup, detour_followup_admin: rights };
const refreshed = { ...original, detour_revision: 8 };
const draft = { kind: "schedule", when: "2031-12-01T20:00", reason: "Сверяем объяснения" };
const path = "/admin/incidents/42/detour-followup";
const Controller = await bundleComponent("src/components/AdminDetourDuty.tsx", {
  exportName: "AdminDetourDuty",
  real: ["/api/detourDuty"],
  mocks: {
    "/api/client": api,
    "./client": api,
    "/i18n/lang": langMock("ru"),
    "./DetourDutyStatus": 'export const DetourDutyStatus="status", detourDutyActive=s=>s==="under_review";',
  },
});

function scenario(failure) {
  const verified = [];
  const saved = [];
  const drafts = [];
  fixture.calls = [];
  fixture.generation = owner.generation;
  fixture.request = failure;
  const page = mount(Controller, {
    incident: original, owner, draft, busy: false, begin: () => true, end: () => {},
    onSaved: (...args) => saved.push(args), onDraftChange: (next) => drafts.push(next),
    onVerified: (current) => { verified.push(current); },
  });
  return { page, verified, saved, drafts };
}

const save = page => button(page.tree, "Сохранить сверку");
const refresh = page => button(page.tree, "Обновить разбор");
const reason = page => all(page.tree).find(n => n.type === "textarea").props.value;
const methods = () => fixture.calls.map(({ method }) => method);

await t.test("Потеря ответа сверяет состояние без POST и сохраняет черновик при новом номере редакции", async () => {
  const { page, verified, saved, drafts } = scenario((method) => {
    if (method === "POST") throw new fixture.ApiError(0);
    return refreshed;
  });
  try {
    await page.settle();
    save(page).props.onClick();
    await page.settle();
    assert.deepEqual(methods(), ["POST", "GET"]);
    assert.deepEqual(fixture.calls.map(x => x.path), [path, path]);
    assert(fixture.calls.every(x => x.owner === owner));
    assert.equal(fixture.calls[0].oneShot, true);
    assert.deepEqual(verified, [refreshed]);
    assert.deepEqual(saved, []);
    assert.deepEqual(drafts, []);
    assert.equal(reason(page), draft.reason);
    assert.equal(save(page).props.disabled, false);
    fixture.request = () => ({ ...refreshed, detour_revision: 9 });
    save(page).props.onClick();
    await page.settle();
    assert.deepEqual(methods(), ["POST", "GET", "POST"]);
    const last = JSON.parse(fixture.calls.at(-1).body);
    assert.equal(last.expected_detour_revision, 8);
    assert.equal(last.next_review_at, new Date(draft.when).toISOString());
    assert.equal(last.delay_reason, draft.reason);
    assert.equal(saved.length, 1);
  } finally { page.unmount(); }
});

await t.test("После конфликта без связи кнопка повтора читает дело и не отправляет команду", async () => {
  const { page, verified, drafts } = scenario((method) => {
    throw new fixture.ApiError(method === "POST" ? 409 : 0);
  });
  try {
    await page.settle();
    save(page).props.onClick();
    await page.settle();
    assert.deepEqual(methods(), ["POST", "GET"]);
    assert.equal(save(page).props.disabled, true);
    assert.equal(reason(page), draft.reason);
    fixture.request = () => refreshed;
    refresh(page).props.onClick();
    await page.settle();
    assert.deepEqual(methods(), ["POST", "GET", "GET"]);
    assert.deepEqual(verified, [refreshed]);
    assert.deepEqual(drafts, []);
    assert.equal(save(page).props.disabled, false);
  } finally { page.unmount(); }
});

t.done();
