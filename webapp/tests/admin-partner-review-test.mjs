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
    const firstOwner = { generation: "first-admin-session", userId: 7 };
    const state = globalThis.partnerAdminFixture = {
      owner: firstOwner,
      load: async owner => { assert.deepEqual(owner, firstOwner); reads++; return [latest]; },
      approve: async (id, version, owner) => {
        assert.deepEqual(owner, firstOwner);
        mutations.push(["approve", id, version]);
        return { ...latest, status: "active", review_version: version + 1 };
      },
      reject: async (id, note, version, owner) => {
        assert.deepEqual(owner, firstOwner);
        mutations.push(["reject", id, note, version]);
        throw new state.ApiError(409, conflict);
      },
    };
    let gate;
    let view;
    let card;
    try {
      const Screen = await bundleComponent("src/screens/AdminPartnersScreen.tsx", { mocks: {
        "react-router-dom": "export const useNavigate = () => () => {};",
        "/i18n/lang": langMock(lang),
        "/auth/AuthProvider": "export const useAuth = () => ({ user: { id: globalThis.partnerAdminFixture.owner.userId } });",
        "/api/client": `export class ApiError extends Error {
          constructor(status, message) { super(message); this.status = status; }
        }
        export const getAccountSession = () => globalThis.partnerAdminFixture.owner;
        export const isAccountSession = owner => owner.generation === getAccountSession().generation
          && owner.userId === getAccountSession().userId;
        globalThis.partnerAdminFixture.ApiError = ApiError;`,
        "/api/admin": `export const fetchAdminPartners = (...args) => globalThis.partnerAdminFixture.load(...args);
          export const approvePartner = (...args) => globalThis.partnerAdminFixture.approve(...args);
          export const rejectPartner = (...args) => globalThis.partnerAdminFixture.reject(...args);`,
      } });
      gate = mount(Screen);
      const queue = gate.render();
      gate.unmount();
      view = mount(queue.type, queue.props);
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
      const approve = button(card.tree, approveLabel).props.onClick;
      await approve();
      await card.settle();
      button(card.tree, rejectLabel).props.onClick();
      await card.settle();
      card.props = { ...card.props, partner: latest };
      card.render();
      ofType(card.tree, "textarea")[0].props.onChange({ target: { value: "  Адрес уточняется  " } });
      await card.settle();
      const reject = button(card.tree, rejectLabel).props.onClick;
      await reject();
      assert.deepEqual(mutations, [["approve", 12, 0], ["reject", 12, "Адрес уточняется", 0]]);
      assert.deepEqual(conflicts, [conflict]);
      state.owner = { generation: "second-admin-session", userId: 8 };
      await approve();
      await reject();
      assert.equal(mutations.length, 2, "Old actions cannot send requests as the new admin");

      card.unmount();
      card = mount(before.type, { ...before.props, partner: { ...pending, review_version: undefined } });
      card.render();
      assert.equal(button(card.tree, approveLabel), undefined);
      assert.equal(button(card.tree, rejectLabel), undefined);
    } finally {
      card?.unmount();
      view?.unmount();
      gate?.unmount();
      delete globalThis.partnerAdminFixture;
    }
  });
}

checks.done();
