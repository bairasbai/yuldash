import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

// MOCK: only local responses and timers; no HTTP request is allowed in this suite.
const h = globalThis.__paymentConfirmation = {};
const t = checker();
const store = new Map();
const timers = new Map();
const KEY = "yuldash.pendingPayment";
let timerId = 0;
globalThis.fetch = async () => { throw Error("Unexpected network request in payment UI test"); };
globalThis.localStorage = {
  getItem: key => store.get(key) ?? null,
  setItem: (key, value) => store.set(key, String(value)),
  removeItem: key => store.delete(key),
};
globalThis.window = {
  location: { pathname: "/taxi/orders/42/receipt", href: "" },
  setTimeout: fn => { timers.set(++timerId, fn); return timerId; },
  clearTimeout: id => timers.delete(id),
};
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const clientMock = `
const h = globalThis.__paymentConfirmation;
export class ApiError extends Error { constructor(status) { super('fixture'); this.status = status; } }
h.ApiError = ApiError;
export const getSessionGeneration = () => h.generation;
export const apiCommand = () => { throw Error('Unexpected bank command'); };
`;
const mocks = lang => ({
  "/i18n/lang": langMock(lang),
  "react-router-dom": `
    export const Link = 'Link';
    export const useNavigate = () => (...args) => globalThis.__paymentConfirmation.routes.push(args);
  `,
  "/api/client": clientMock,
  "./client": clientMock,
  "/api/wallet": `
    const h = globalThis.__paymentConfirmation;
    const pay = (kind, id, method) => { h.posts.push({kind, id, method, generation: h.generation}); return h.pay(); };
    export const payBooking = (id, method) => pay('booking', id, method);
    export const payInstantOrder = (id, method) => pay('order', id, method);
  `,
  "/api/boost": `
    export const fetchPaymentStatus = (id) => {
      const h = globalThis.__paymentConfirmation;
      h.reads.push({id, generation: h.generation});
      return h.status();
    };
  `,
});
function reset() {
  store.clear(); timers.clear(); window.location.href = "";
  Object.assign(h, {
    generation: "session-A", posts: [], reads: [], routes: [], paid: 0,
    pay: async () => ({ status: "pending", payment_id: 501 }),
    status: async () => ({ status: "pending" }),
  });
}
function remember(id = 501) {
  store.set(KEY, JSON.stringify({ paymentId: id, what: "trip", backTo: "/taxi/orders/42/receipt", at: Date.now() }));
}
const saved = () => JSON.parse(store.get(KEY) ?? "null");
const links = tree => all(tree).filter(n => n.type === "Link");
const click = async (screen, label) => {
  const target = button(screen.tree, label);
  assert.ok(target, `missing button: ${label}`);
  assert.equal(target.props.disabled === true, false);
  target.props.onClick();
  await screen.settle();
};
const tick = async screen => {
  const next = timers.entries().next().value;
  assert.ok(next, "expected another local status timer");
  timers.delete(next[0]); next[1](); await screen.settle();
};
const cardProps = { kind: "order", id: 42, amountLabel: "450 ₽", onPaid: () => { h.paid++; } };

for (const lang of ["ru", "ba"]) {
  const Card = await bundleComponent("src/components/PayTripCard.tsx", {
    mocks: mocks(lang), real: ["/utils/pendingPayment", "/api/rideshareCardCheckout"],
  });
  const Done = await bundleComponent("src/screens/PayDoneScreen.tsx", {
    mocks: mocks(lang), real: ["/utils/pendingPayment"],
  });
  const cardLabel = lang === "ru" ? "Картой" : "Карта менән";
  const cashLabel = lang === "ru" ? "Наличными" : "Наличный менән";
  const markedLabel = lang === "ru" ? "Оплата отмечена" : "Түләү билдәләнде";
  const retryLabel = lang === "ru" ? "Проверить ещё раз" : "Тағы тикшерергә";
  const receiptLabel = lang === "ru" ? "Обнови квитанцию" : "Квитанцияны яңырт";
  const unconfirmedLabel = lang === "ru" ? "Оплата пока не подтверждена" : "Түләү әлегә раҫланмаған";

  for (const status of ["paid", "already_paid", "succeeded"]) {
    await t.test(`${lang}: explicit ${status} confirms one payment`, async () => {
      reset(); h.pay = async () => ({ status });
      const s = mount(Card, cardProps); await s.settle();
      try {
        await click(s, cashLabel);
        assert.equal(h.paid, 1); assert.equal(h.posts.length, 1);
        assert.ok(text(s.tree).includes(markedLabel)); assert.equal(saved(), null);
      } finally { s.unmount(); }
    });
  }

  for (const status of ["pending", "unknown", "canceled", "refund_due", undefined]) {
    await t.test(`${lang}: ${status ?? "missing status"} without checkout remains unconfirmed and only offers status reading`, async () => {
      reset(); h.pay = async () => ({ status, payment_id: 501, confirmation_url: "" });
      const s = mount(Card, cardProps); await s.settle();
      try {
        await click(s, cardLabel);
        assert.equal(h.paid, 0); assert.ok(!text(s.tree).includes(markedLabel));
        assert.ok(text(s.tree).includes(unconfirmedLabel));
        assert.deepEqual(links(s.tree).map(n => n.props.to), ["/pay/done"]);
        assert.equal(saved()?.paymentId, 501); assert.equal(saved()?.what, "trip");
        assert.equal(saved()?.backTo, window.location.pathname);
        assert.equal(all(s.tree).filter(n => n.type === "button").length, 0);
        links(s.tree)[0].props.onClick?.({ preventDefault() {} });
        await s.settle(); assert.equal(h.posts.length, 1); assert.equal(window.location.href, "");
      } finally { s.unmount(); }
    });
  }

  await t.test(`${lang}: absent or unusable payment IDs ask to refresh the receipt without another payment action`, async () => {
    for (const payment_id of [undefined, null, 0, -1, 1.5, Number.MAX_SAFE_INTEGER + 1, "501"]) {
      reset(); h.pay = async () => ({ status: "pending", payment_id });
      const s = mount(Card, cardProps); await s.settle();
      try {
        await click(s, cardLabel);
        assert.equal(h.paid, 0); assert.equal(saved(), null); assert.equal(links(s.tree).length, 0);
        assert.ok(text(s.tree).toLowerCase().includes(receiptLabel.toLowerCase()));
        assert.equal(all(s.tree).filter(n => n.type === "button").length, 0);
        assert.equal(h.posts.length, 1);
      } finally { s.unmount(); }
    }
  });

  await t.test(`${lang}: the existing checkout validator permits the supported bank link`, async () => {
    reset(); const url = "https://yookassa.ru/checkout/fixture";
    h.pay = async () => ({ status: "pending", payment_id: 501, confirmation_url: url });
    const s = mount(Card, cardProps); await s.settle();
    try {
      await click(s, cardLabel);
      assert.equal(window.location.href, url); assert.equal(saved()?.paymentId, 501); assert.equal(h.paid, 0);
    } finally { s.unmount(); }
  });

  await t.test(`${lang}: an unsupported checkout link leaves a status action without claiming success`, async () => {
    reset(); h.pay = async () => ({ status: "pending", payment_id: 501, confirmation_url: "https://example.invalid/checkout" });
    const s = mount(Card, cardProps); await s.settle();
    try {
      await click(s, cardLabel);
      assert.equal(window.location.href, ""); assert.equal(h.paid, 0);
      assert.equal(links(s.tree)[0]?.props.to, "/pay/done"); assert.equal(saved()?.paymentId, 501);
    } finally { s.unmount(); }
  });

  for (const outcome of ["paid", "pending", "checkout", "error"]) {
    await t.test(`${lang}: delayed ${outcome} from the old session cannot update the payment card or storage`, async () => {
      reset(); const held = deferred(); h.pay = () => held.promise;
      const s = mount(Card, cardProps); await s.settle();
      try {
        await click(s, cardLabel); h.generation = "session-B"; remember(502);
        if (outcome === "error") held.reject(new h.ApiError(503));
        else held.resolve({ status: outcome === "paid" ? "paid" : "pending", payment_id: 501,
          ...(outcome === "checkout" ? { confirmation_url: "https://yookassa.ru/checkout/fixture" } : {}) });
        await s.settle();
        assert.equal(h.paid, 0); assert.equal(saved()?.paymentId, 502); assert.equal(window.location.href, "");
        assert.ok(!text(s.tree).includes(markedLabel));
        assert.ok(!text(s.tree).includes(lang === "ru" ? "Оплата картой сейчас недоступна" : "Карта менән түләү хәҙер мөмкин түгел"));
      } finally { s.unmount(); }
    });
  }

  await t.test(`${lang}: missing saved payment makes no claims about money being debited`, async () => {
    reset(); const s = mount(Done); await s.settle();
    try {
      assert.equal(h.reads.length, 0);
      assert.ok(!text(s.tree).includes(lang === "ru" ? "Деньги не списаны" : "Аҡса алынманы"));
      assert.ok(!text(s.tree).includes(lang === "ru" ? "можно попробовать снова" : "ҡабат ҡарап була"));
      assert.ok(text(s.tree).includes(unconfirmedLabel));
    } finally { s.unmount(); }
  });

  await t.test(`${lang}: confirmed payment is shown only after the status response`, async () => {
    reset(); remember(); const held = deferred(); h.status = () => held.promise;
    const s = mount(Done); await s.settle();
    try {
      assert.ok(!text(s.tree).includes(lang === "ru" ? "Спасибо, оплата прошла" : "Рәхмәт, түләү үтте"));
      held.resolve({ status: "succeeded" }); await s.settle();
      assert.ok(text(s.tree).includes(lang === "ru" ? "Спасибо, оплата прошла" : "Рәхмәт, түләү үтте"));
      assert.equal(saved(), null); assert.equal(h.reads.length, 1); assert.equal(timers.size, 0);
    } finally { s.unmount(); }
  });

  for (const status of ["pending", "unknown", "refund_due", "network-error"]) {
    await t.test(`${lang}: five ${status} results remain unconfirmed, with read-only retry`, async () => {
      reset(); remember(); h.status = async () => { if (status === "network-error") throw Error("offline"); return { status }; };
      const s = mount(Done); await s.settle();
      try {
        for (let i = 1; i < 5; i++) await tick(s);
        assert.equal(h.reads.length, 5); assert.equal(timers.size, 0);
        assert.ok(!text(s.tree).includes(lang === "ru" ? "Деньги списаны" : "Аҡса алынды"));
        assert.ok(text(s.tree).includes(unconfirmedLabel)); assert.equal(saved()?.paymentId, 501);
        await click(s, retryLabel);
        assert.equal(h.reads.length, 6); assert.equal(h.posts.length, 0);
      } finally { s.unmount(); }
    });
  }

  await t.test(`${lang}: canceled status does not promise that money was never debited`, async () => {
    reset(); remember(); h.status = async () => ({ status: "canceled" });
    const s = mount(Done); await s.settle();
    try {
      assert.ok(text(s.tree).includes(unconfirmedLabel));
      assert.ok(!text(s.tree).includes(lang === "ru" ? "Деньги не списаны" : "Аҡса алынманы"));
      assert.equal(saved(), null); assert.equal(h.reads.length, 1); assert.equal(timers.size, 0);
    } finally { s.unmount(); }
  });

  for (const outcome of ["succeeded", "canceled", "pending", "network-error"]) {
    await t.test(`${lang}: old-session ${outcome} response cannot clear a new payment or continue polling`, async () => {
      reset(); remember(); const held = deferred(); h.status = () => held.promise;
      const s = mount(Done); await s.settle();
      try {
        h.generation = "session-B"; remember(502);
        if (outcome === "network-error") held.reject(Error("offline")); else held.resolve({ status: outcome });
        await s.settle();
        assert.equal(saved()?.paymentId, 502); assert.equal(timers.size, 0); assert.equal(h.reads.length, 1);
        assert.ok(!text(s.tree).includes(lang === "ru" ? "Спасибо, оплата прошла" : "Рәхмәт, түләү үтте"));
      } finally { s.unmount(); }
    });
  }

  await t.test(`${lang}: a queued timer cannot read the old payment with the new session`, async () => {
    reset(); remember(); const s = mount(Done); await s.settle();
    try {
      assert.equal(h.reads.length, 1); h.generation = "session-B"; remember(502);
      await tick(s);
      assert.equal(h.reads.length, 1); assert.equal(timers.size, 0); assert.equal(saved()?.paymentId, 502);
    } finally { s.unmount(); }
  });

  await t.test(`${lang}: unmount stops the pending status result from clearing a newer payment`, async () => {
    reset(); remember(); const held = deferred(); h.status = () => held.promise;
    const s = mount(Done); await s.settle(); s.unmount(); remember(502);
    held.resolve({ status: "succeeded" }); await s.settle();
    assert.equal(saved()?.paymentId, 502); assert.equal(timers.size, 0);
  });
}
t.done();
