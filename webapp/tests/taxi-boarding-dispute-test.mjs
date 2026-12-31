import assert from "node:assert/strict";
import { all, JSX, LANG, load, mount, REACT, settle, text } from "./fake-react.mjs";
import { all as nodes, bundleComponent, button, langMock, mount as mountComponent, ofType, text as screenText } from "./shallow-harness.mjs";

const { isOlderBoardingSnapshot, useTaxiBoardingDispute } = await load(
  'export { isOlderBoardingSnapshot, useTaxiBoardingDispute } from "./src/components/TaxiBoardingDispute";',
  [
    [/^react$/, REACT],
    [/^react\/jsx-runtime$/, JSX],
    [/\/i18n\/lang$/, LANG],
    [/\/client$/, `
      export const getSessionGeneration = () => globalThis.__boarding.generation;
      export const apiPost = (...args) => globalThis.__boarding.post(...args);
      export const apiGet = (...args) => globalThis.__boarding.get(...args);
      export const apiCommand = () => { throw new Error("Unexpected command"); };
      export const getAccountSession = () => null, isAccountSession = () => false;
    `],
  ],
);

function start(role) {
  const order = { id: 91, driver_id: 7, role, status: "onboard", boarding_revision: 0 };
  const open = { ...order, boarding_revision: 1, boarding_dispute_id: 45 };
  const state = globalThis.__boarding = {
    generation: "current", posts: [], reads: [], snapshots: [],
    post(...args) { this.posts.push(args); return this.reply(); },
    get(...args) { this.reads.push(args); return this.read(); },
    reply: async () => { throw new Error("lost POST response"); },
    read: async () => { throw new Error("offline"); },
  };
  const view = mount(props => useTaxiBoardingDispute(props.order, "current", fresh => {
    state.snapshots.push(fresh);
    props.order = fresh;
  }), { order });
  const card = () => view.tree.card.type(view.tree.card.props);
  const click = () => all(card(), "button")[0].props.onClick();
  return { order, open, state, view, card, click };
}

for (const role of ["passenger", "driver"]) {
  const { state, view, open, card, click } = start(role);
  const report = all(card(), "button")[0];
  assert.equal(text(report), "Посадка отмечена ошибочно");
  report.props.onClick();
  report.props.onClick();
  assert.equal(view.tree.canChange(), false);
  await settle(view);
  assert.equal(view.tree.blocked, true);
  assert.equal(text(all(card(), "button")[0]), "Проверить заказ");
  assert.equal(state.posts.length, 1);
  const [path, body, options] = state.posts[0];
  assert.equal(path, "/instant/orders/91/boarding-dispute");
  assert.deepEqual(body, { expected_boarding_revision: 0 });
  assert.equal(options.oneShot, true);
  assert.equal(options._generation, "current");
  assert.equal(state.reads.length, 1);
  state.read = async () => open;
  click();
  await settle(view);
  assert.deepEqual(state.snapshots, [open]);
  assert.equal(state.posts.length, 1);
  assert.equal(state.reads.length, 2);
  assert.equal(view.tree.blocked, true);
  assert.match(text(card()), /Разбор посадки открыт · №45/);
  assert.equal(all(card(), "button").length, 0);
  view.unmount();
  console.log(`✓ ${role}: потеря ответа, чтение без повторного POST, видимый спор`);
}

for (const role of ["passenger", "driver"]) {
  const { state, view, order, card, click } = start(role);
  const report = all(card(), "button")[0].props.onClick;
  const kept = { ...order, boarding_revision: 2, boarding_dispute_id: null, boarding_reviewed: true };
  state.read = async () => kept;
  report();
  await settle(view);
  assert.deepEqual(state.snapshots, [kept]);
  assert.equal(view.tree.card, null);
  assert.equal(view.tree.blocked, false);
  assert.equal(view.tree.canChange(), true);
  report();
  await settle(view);
  assert.deepEqual([state.posts.length, state.reads.length], [1, 1]);

  assert.equal(isOlderBoardingSnapshot(order, kept), true);
  assert.equal(isOlderBoardingSnapshot({ ...kept, boarding_reviewed: false }, kept), true);
  assert.equal(isOlderBoardingSnapshot({ ...kept, boarding_reviewed: undefined }, kept), true);
  assert.equal(isOlderBoardingSnapshot({ ...kept, status: "done" }, kept), false);
  const nextBoarding = { ...kept, boarding_revision: 4, boarding_reviewed: false };
  assert.equal(isOlderBoardingSnapshot(nextBoarding, kept), false);
  view.render({ order: nextBoarding });
  state.reply = async () => ({ ...nextBoarding, boarding_revision: 5, boarding_dispute_id: 46 });
  click();
  await settle(view);
  assert.equal(state.posts.length, 2);
  assert.deepEqual(state.posts[1][1], { expected_boarding_revision: 4 });
  assert.match(text(card()), /№46/);
  view.unmount();
  console.log(`✓ ${role}: KEEP после потери ответа, устаревшие снимки и новая посадка`);
}

{
  const { state, view, order, open, click } = start("passenger");
  let reply;
  state.reply = () => new Promise(resolve => { reply = resolve; });
  click();
  const restored = { ...order, status: "arriving", boarding_revision: 2 };
  view.render({ order: restored });
  state.read = async () => restored;
  reply(open);
  await settle(view);
  assert.deepEqual(state.snapshots, [restored]);
  assert.equal(view.tree.card, null);
  assert.equal(view.tree.blocked, false);
  view.unmount();
  console.log("✓ запоздалый ответ об открытии не заменяет восстановленную подачу");
}

{
  const { state, view, open, click } = start("driver");
  let reply;
  state.reply = () => new Promise(resolve => { reply = resolve; });
  click();
  state.generation = "next";
  reply(open);
  await settle(view);
  assert.deepEqual(state.snapshots, []);
  assert.equal(state.reads.length, 0);
  view.unmount();
  console.log("✓ ответ старого аккаунта не применяется и не запускает чтение");
}

for (const [lang, motion, pick, resolution] of [
  ["ru", false, 0, "taxi_boarding_restore"], ["ba", true, 0, "taxi_boarding_keep"], ["ru", true, 1, "taxi_boarding_no_trip"],
]) {
  const ru = lang === "ru";
  const row = { id: 45, type: "taxi_boarding_dispute", status: "under_review",
    taxi_boarding_motion_detected: motion, taxi_boarding_revision: 8 };
  const writes = [];
  globalThis.__boardingAdmin = {
    read: async () => [row],
    resolve: async (id, body) => {
      writes.push([id, body]);
      return { ...row, status: "resolved", resolution: body.resolution };
    },
  };
  const Admin = await bundleComponent("src/screens/AdminIncidentsScreen.tsx", { real: ["/utils/taxiBoardingIncident"], mocks: {
    "react-router-dom": "export const useNavigate = () => () => {};",
    "/auth/AuthProvider": "export const useAuth = () => ({ user: { id: 7 } });",
    "/api/client": `export class ApiError extends Error {} export const API_BASE = "http://fixture.test";
      export const getAccountSession = () => ({ userId: 7, generation: "admin" }); export const isOwnApiUrl = () => true;`,
    "/api/admin": "export const resolveIncident = (...args) => globalThis.__boardingAdmin.resolve(...args);",
    "/components/AdminDetourQueues": `export const AdminDetourQueues = "AdminDetourQueues";
      export const useAdminDetourDuty = () => ({ select() {} });
      export const loadIncidents = () => globalThis.__boardingAdmin.read();`,
    "/utils/lateDisruption": `export const LATE_DISRUPTION_RESOLUTIONS = [], LATE_DISRUPTION_TYPE = "disruption";
      export const LATE_DISRUPTION_TITLE = [], LATE_DISRUPTION_DESCRIPTION = [];
      export const lateDisruptionAppealSuffix = () => "", lateDisruptionResolutionLabel = () => "";`,
    "/i18n/lang": langMock(lang),
  } });
  const gate = mountComponent(Admin);
  const root = gate.render();
  const view = mountComponent(root.type, root.props);
  gate.unmount();
  try {
    await view.settle();
    nodes(view.tree).find(node => node.props?.label === (ru ? "Все" : "Барыһы")).props.onClick();
    await view.settle();
    button(view.tree, ru ? "Принять решение" : "Ҡарар ҡабул итеү").props.onClick();
    await view.settle();
    const choices = nodes(view.tree).filter(node => node.type?.name === "ChoiceRow");
    const labels = ru ? ["Оставить поездку в пути", "Закрыть как несостоявшуюся"]
      : ["Сәфәрҙе юлда ҡалдырырға", "Сәфәр булманы тип ябырға"];
    if (!motion) labels.unshift("Вернуть заказ на подачу");
    assert.deepEqual(choices.map(choice => choice.props.label), labels);
    choices[pick].props.onClick();
    await view.settle();
    if (resolution === "taxi_boarding_no_trip") assert.match(screenText(view.tree), /Если машина уже уехала без пассажира/);
    const label = ru ? "Сохранить решение" : "Ҡарарҙы һаҡлау";
    assert.equal(button(view.tree, label).props.disabled, true);
    const note = ofType(view.tree, "textarea")[0];
    assert.equal(note.props.required, true);
    note.props.onChange({ target: { value: "Проверены сведения о посадке" } });
    await view.settle();
    button(view.tree, label).props.onClick();
    await view.settle();
    assert.deepEqual(writes, [[45, {
      resolution,
      fault: "none", note: "Проверены сведения о посадке", expected_boarding_revision: 8,
    }]]);
    if (resolution === "taxi_boarding_no_trip") assert.match(screenText(view.tree), /Поездка не состоялась/);
    console.log(`✓ ${resolution} (${lang}): движение, обоснование, ревизия`);
  } finally {
    view.unmount();
  }
}

for (const lang of ["ru", "ba"]) {
  const Cancelled = await bundleComponent("src/screens/TaxiDriverCancelledScreen.tsx", {
    real: ["/utils/taxiCancellation", "/utils/format", "/utils/serverTime"],
    mocks: { "/i18n/lang": langMock(lang), "react-router-dom": "export const useNavigate = () => () => {};" },
  });
  const view = mountComponent(Cancelled, {
    order: { id: 91, status: "cancelled", cancel_by: "support", cancel_reason: "boarding_dispute_no_trip", cancel_fee_kop: 0, no_show: false },
  });
  try {
    await view.settle();
    const page = screenText(view.tree);
    assert.ok(page.includes(lang === "ru" ? "Поездка не состоялась. За отмену не начислено."
      : "Сәфәр булманы. Кире алған өсөн түләү иҫәпләнмәне."));
    assert.doesNotMatch(page, /Чек|Пассажир не вышел|Пассажир сыҡманы/);
    console.log(`✓ водитель (${lang}): итог без платы за отмену, неявки и чека`);
  } finally {
    view.unmount();
  }
}
