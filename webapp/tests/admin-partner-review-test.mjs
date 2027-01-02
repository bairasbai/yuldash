import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType } from "./shallow-harness.mjs";

const checks = checker();
const pending = {
  id: 12, name: "Кафе", category: "cafe", city: "Уфа", address: "Ленина 10",
  phone: "", description: "", status: "pending", created_at: "", review_version: 0,
};
const findCard = tree => all(tree).find(node => typeof node.type === "function" && node.type.name === "PartnerCard");

for (const lang of ["ru", "ba"]) {
  await checks.test(`Версия заявки фиксируется до ввода причины (${lang})`, async () => {
    const ru = lang === "ru";
    const approveLabel = ru ? "Одобрить" : "Раҫлау";
    const rejectLabel = ru ? "Отклонить" : "Кире ҡағыу";
    const conflict = ru ? "Заявка изменилась. Обнови список." : "Ғариза үҙгәрҙе. Исемлекте яңырт.";
    let latest = pending;
    let reads = 0;
    const mutations = [];
    const conflicts = [];
    const state = globalThis.partnerAdminFixture = {
      load: async () => { reads++; return [latest]; },
      approve: async (id, version) => {
        mutations.push(["approve", id, version]);
        return { ...latest, status: "active", review_version: version + 1 };
      },
      reject: async (id, note, version) => {
        mutations.push(["reject", id, note, version]);
        throw new state.ApiError(409, conflict);
      },
    };
    let view;
    let card;
    try {
      const Screen = await bundleComponent("src/screens/AdminPartnersScreen.tsx", { mocks: {
        "react-router-dom": "export const useNavigate = () => () => {};",
        "/i18n/lang": langMock(lang),
        "/api/client": `export class ApiError extends Error {
          constructor(status, message) { super(message); this.status = status; }
        }
        globalThis.partnerAdminFixture.ApiError = ApiError;`,
        "/api/admin": `export const fetchAdminPartners = (...args) => globalThis.partnerAdminFixture.load(...args);
          export const approvePartner = (...args) => globalThis.partnerAdminFixture.approve(...args);
          export const rejectPartner = (...args) => globalThis.partnerAdminFixture.reject(...args);`,
      } });
      view = mount(Screen);
      await view.settle();
      const before = findCard(view.tree);
      assert.equal(before.props.partner.review_version, 0);
      latest = { ...pending, review_version: 1 };
      before.props.onConflict(conflict);
      await view.settle();
      assert.equal(reads, 2);
      assert.equal(findCard(view.tree).props.partner.review_version, 1);
      assert.equal(all(view.tree).find(node => node.props?.role === "alert")?.props.children, conflict);

      view.unmount();
      card = mount(before.type, {
        ...before.props,
        onPatch: () => {},
        onConflict: message => conflicts.push(message),
      });
      card.render();
      await button(card.tree, approveLabel).props.onClick();
      await card.settle();
      button(card.tree, rejectLabel).props.onClick();
      await card.settle();
      card.props = { ...card.props, partner: latest };
      card.render();
      ofType(card.tree, "textarea")[0].props.onChange({ target: { value: "  Адрес уточняется  " } });
      await card.settle();
      await button(card.tree, rejectLabel).props.onClick();
      assert.deepEqual(mutations, [["approve", 12, 0], ["reject", 12, "Адрес уточняется", 0]]);
      assert.deepEqual(conflicts, [conflict]);

      card.unmount();
      card = mount(before.type, { ...before.props, partner: { ...pending, review_version: undefined } });
      card.render();
      assert.equal(button(card.tree, approveLabel), undefined);
      assert.equal(button(card.tree, rejectLabel), undefined);
    } finally {
      card?.unmount();
      view?.unmount();
      delete globalThis.partnerAdminFixture;
    }
  });
}

checks.done();
