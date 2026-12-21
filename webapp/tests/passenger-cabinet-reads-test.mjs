import assert from "node:assert/strict";
import { bundleComponent, checker, langMock, mount, ofType } from "./shallow-harness.mjs";

const checks = checker();
const labels = {
  ru: { active: "Активные", requests: "Заявки", rating: "Рейтинг", error: "Не удалось загрузить поездки", retry: "Повторить", empty: "Активных поездок нет" },
  ba: { active: "Актив", requests: "Заявкалар", rating: "Рейтинг", error: "Сәфәрҙәрҙе йөкләп булманы", retry: "Ҡабатлау", empty: "Актив сәфәрҙәр юҡ" },
};

globalThis.fetch = async () => { throw new Error("Native network forbidden"); };

for (const [language, label] of Object.entries(labels)) {
  const Screen = await bundle(language);

  await checks.test(language + " failed trip read keeps an unknown count and shows retry", async () => {
    const view = open(Screen);
    assert.equal(metric(view, label.active), "—");
    assert.equal(ofType(view.tree, "LoadingList").length, 1);
    globalThis.cabinetBookings.reject(new Error("Synthetic unavailable"));
    await view.settle();
    assert.equal(card(view, label.error).props.action, label.retry);
    assert.equal(card(view, label.empty), undefined);
    assert.equal(metric(view, label.requests), "2");
    assert.equal(metric(view, label.rating), "4.5");
    assert.equal(metric(view, label.active), "—");
    view.unmount();
  });

  await checks.test(language + " successful empty retry shows zero and the empty card", async () => {
    const view = open(Screen);
    globalThis.cabinetBookings.reject(new Error("Synthetic unavailable"));
    await view.settle();
    card(view, label.error).props.onAction();
    await view.settle();
    assert.equal(metric(view, label.active), "—");
    globalThis.cabinetBookings.resolve([]);
    await view.settle();
    assert.equal(metric(view, label.active), "0");
    assert.equal(ofType(view.tree, "LoadingList").length, 0);
    assert.equal(card(view, label.error), undefined);
    assert.equal(card(view, label.empty).props.title, label.empty);
    view.unmount();
  });

  await checks.test(language + " successful nonempty read counts only active statuses", async () => {
    const view = open(Screen);
    globalThis.cabinetBookings.resolve([
      { id: 1, status: "pending" }, { id: 2, status: "confirmed" },
      { id: 3, status: "onboard" }, { id: 4, status: "done" },
    ]);
    await view.settle();
    assert.equal(metric(view, label.active), "3");
    assert.equal(card(view, label.error), undefined);
    assert.equal(card(view, label.empty), undefined);
    assert.equal(ofType(view.tree, "MyTripCard")[0].props.booking.id, 1);
    view.unmount();
  });
}

checks.done();

function metric(view, label) {
  return ofType(view.tree, "CabinetMetric").find(node => node.props.label === label)?.props.value;
}

function card(view, title) {
  return ofType(view.tree, "EmptyStateCard").find(node => node.props.title === title);
}

function open(Screen) {
  const view = mount(Screen);
  view.render();
  return view;
}

async function bundle(language) {
  return bundleComponent("src/screens/PassengerCabinetScreen.tsx", {
    mocks: {
      "react-router-dom": "export const useNavigate = () => () => {};",
      "/i18n/lang": langMock(language),
      "/auth/AuthProvider": "export const useAuth = () => ({ user: { id: 28801, rating: 4.5 } });",
      "/api/bookings": "export function fetchMyBookings() { return new Promise((resolve, reject) => { globalThis.cabinetBookings = { resolve, reject }; }); }",
      "/api/requests": "export const fetchMyRequests = async () => [{ id: 1 }, { id: 2 }];",
      "/api/safety": "export const fetchMyRestrictions = async () => ({ items: [] });",
    },
  });
}
