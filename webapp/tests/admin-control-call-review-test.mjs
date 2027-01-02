import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType } from "./shallow-harness.mjs";

const checks = checker();
const pending = { id: 12, type: "control_call_review", status: "under_review", resolution: "", control_call_review_revision: 5 };
const cancelled = { ...pending, id: 13, status: "resolved", resolution: "not_boarded", resolution_note: "Старый итог" };

for (const lang of ["ru", "ba"]) {
  await checks.test(`Особые разборы сохраняют только разрешённое решение и объяснение (${lang})`, async () => {
    const ru = lang === "ru";
    const calls = [];
    let latest = ru ? pending : { ...pending, control_call_review_revision: null };
    globalThis.callReviewAdmin = {
      load: async filter => filter === "all" ? [latest, cancelled] : [latest],
      resolve: async (id, body) => {
        calls.push({ id, ...body });
        if (ru && calls.length === 1) {
          latest = { ...pending, control_call_review_revision: 6 };
          throw new globalThis.callReviewAdmin.ApiError(409);
        }
        if (latest.type === "taxi_payment_dispute") {
          latest = { ...latest, status: "resolved", ...body, resolution_note: body.note };
          return latest;
        }
        return { ...pending, status: "resolved", resolution: body.resolution, resolution_note: "Ответ сервера" };
      },
    };
    const Screen = await bundleComponent("src/screens/AdminIncidentsScreen.tsx", { real: ["/utils/taxiBoardingIncident"], mocks: {
      "react-router-dom": "export const useNavigate = () => () => {};",
      "/auth/AuthProvider": "export const useAuth = () => ({ user: { id: 7 } });",
      "/api/client": `export class ApiError extends Error { constructor(status) { super("Reload review"); this.status = status; } }
        globalThis.callReviewAdmin.ApiError = ApiError; export const API_BASE = "http://fixture.test";
        export const getAccountSession = () => ({ userId: 7, generation: "synthetic-admin" });
        export const isOwnApiUrl = () => true;`,
      "/api/admin": "export const resolveIncident = (...args) => globalThis.callReviewAdmin.resolve(...args);",
      "/api/incidents": 'export const TAXI_PAYMENT_DISPUTE_TYPE = "taxi_payment_dispute", TAXI_PAYMENT_DISPUTE_TITLE = ["Спор об оплате", "Түләү буйынса бәхәс"];',
      "/components/AdminDetourQueues": `export const AdminDetourQueues = "AdminDetourQueues";
        export const useAdminDetourDuty = () => ({ select() {} });
        export const loadIncidents = (filter) => globalThis.callReviewAdmin.load(filter);`,
      "/utils/lateDisruption": `export const LATE_DISRUPTION_RESOLUTIONS = [], LATE_DISRUPTION_TYPE = "disruption";
        export const LATE_DISRUPTION_TITLE = [], LATE_DISRUPTION_DESCRIPTION = [];
        export const lateDisruptionAppealSuffix = () => "", lateDisruptionResolutionLabel = () => "";`,
      "/i18n/lang": langMock(lang),
    } });
    const gate = mount(Screen);
    const root = gate.render();
    gate.unmount();
    const view = mount(root.type, root.props);
    try {
      await view.settle();
      all(view.tree).find(node => node.props?.label === (ru ? "Все" : "Барыһы")).props.onClick();
      await view.settle();
      assert.equal(all(view.tree).filter(node => node.type === "button" && node.props.className?.includes("inc-card__act")).length, 1);
      button(view.tree, ru ? "Принять решение" : "Ҡарар ҡабул итеү").props.onClick();
      await view.settle();
      if (!ru) {
        assert.equal(button(view.tree, "Ҡарарҙы һаҡлау"), undefined);
        latest = pending;
        button(view.tree, "Ҡарауҙы яңыртыу").props.onClick();
        await view.settle();
        button(view.tree, "Ҡарар ҡабул итеү").props.onClick();
        await view.settle();
      }
      assert.equal(ofType(view.tree, "SettingSwitchRow").length, 0);
      assert.equal(ofType(view.tree, "input").length, 0);
      const choices = all(view.tree).filter(node => typeof node.type === "function" && node.type.name === "ChoiceRow");
      assert.deepEqual(choices.map(node => node.props.label), ru ? ["Пассажир сел", "Пассажир не сел"] : ["Юлсы ултырҙы", "Юлсы ултырманы"]);
      choices[ru ? 0 : 1].props.onClick();
      await view.settle();
      const saveLabel = ru ? "Сохранить решение" : "Ҡарарҙы һаҡлау";
      assert.equal(button(view.tree, saveLabel).props.disabled, true);
      assert.equal(ofType(view.tree, "textarea")[0].props.required, true);
      ofType(view.tree, "textarea")[0].props.onChange({ target: { value: "  Проверили с обеими сторонами  " } });
      await view.settle();
      assert.equal(button(view.tree, saveLabel).props.disabled, false);
      button(view.tree, saveLabel).props.onClick();
      await view.settle();
      const expected = { id: 12, resolution: ru ? "boarded" : "not_boarded", fault: "none", note: "Проверили с обеими сторонами", expected_control_call_review_revision: 5 };
      assert.deepEqual(calls, [expected]);
      if (ru) {
        assert.equal(button(view.tree, saveLabel), undefined);
        button(view.tree, "Обновить разбор").props.onClick();
        await view.settle();
        button(view.tree, "Принять решение").props.onClick();
        await view.settle();
        assert.equal(button(view.tree, saveLabel).props.disabled, true);
        all(view.tree).find(node => typeof node.type === "function" && node.type.name === "ChoiceRow").props.onClick();
        ofType(view.tree, "textarea")[0].props.onChange({ target: { value: expected.note } });
        await view.settle();
        button(view.tree, saveLabel).props.onClick();
        await view.settle();
        assert.deepEqual(calls, [expected, { ...expected, expected_control_call_review_revision: 6 }]);
      }
      assert.equal(ofType(view.tree, "textarea").length, 0);
      assert.equal(all(view.tree).filter(node => node.props?.children === "Ответ сервера").length, 1);
      assert.equal(button(view.tree, ru ? "Принять решение" : "Ҡарар ҡабул итеү"), undefined);

      latest = { id: 14, type: "taxi_payment_dispute", status: ru ? "awaiting_response" : "under_review" };
      all(view.tree).find(node => node.props?.label === (ru ? "На разборе" : "Ҡарала")).props.onClick();
      await view.settle();
      button(view.tree, ru ? "Принять решение" : "Ҡарар ҡабул итеү").props.onClick();
      await view.settle();
      const paymentChoices = all(view.tree).filter(node => typeof node.type === "function" && node.type.name === "ChoiceRow");
      assert.deepEqual(paymentChoices.map(node => node.props.label), ru ? ["Дать ответ", "Не подтвердилось"] : ["Яуап бирергә", "Раҫланманы"]);
      assert.equal(paymentChoices[0].props.selected, true);
      assert.equal(ofType(view.tree, "SettingSwitchRow").length, 0);
      assert.equal(ofType(view.tree, "input").length, 0);
      assert.equal(button(view.tree, saveLabel).props.disabled, true);
      assert.equal(ofType(view.tree, "textarea")[0].props.required, true);
      if (!ru) paymentChoices[1].props.onClick();
      ofType(view.tree, "textarea")[0].props.onChange({ target: { value: "  Синтетическое решение  " } });
      await view.settle();
      button(view.tree, saveLabel).props.onClick();
      await view.settle();
      assert.deepEqual(calls.at(-1), {
        id: 14, resolution: ru ? "none" : "dismissed", fault: "none", note: "Синтетическое решение",
      });
      assert.equal(button(view.tree, ru ? "Пересмотреть решение" : "Ҡарарҙы ҡабат ҡарау"), undefined);
    } finally {
      view.unmount();
      delete globalThis.callReviewAdmin;
    }
  });
}

checks.done();
