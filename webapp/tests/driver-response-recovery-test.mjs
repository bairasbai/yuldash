import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
const isBookingId = await bundleComponent("src/api/requests.ts", { exportName: "isResponseBookingId" });
const offer = {
  id: 11, price: 500, current_price: 450, status: "offered", can_accept: true,
  can_counter: true, bargain_history: "d:500,p:450", bargain_rounds: 1,
};
const saved = { ...offer, status: "accepted", can_accept: false, can_counter: false, accepted_booking_id: 81 };
const doc = new EventTarget();
doc.visibilityState = "visible";
globalThis.document = doc;

for (const language of ["ru", "ba"]) {
  const ru = language === "ru";
  const h = globalThis.__driverRecovery = { isBookingId };
  const lost = ru ? "Ответ потерян" : "Яуап юғалды";
  const open = ru ? "Открыть бронь" : "Бронде асыу";
  const accept = ru ? "Согласиться на 450 ₽" : "450 һ менән килешеү";
  const Screen = await bundleComponent("src/screens/DriverResponsesScreen.tsx", { real: ["/utils/format"], mocks: {
    "/i18n/lang": langMock(language),
    "react-router-dom": "export const useNavigate=()=>path=>globalThis.__driverRecovery.routes.push(path);",
    "/api/client": `export class ApiError extends Error {} globalThis.__driverRecovery.ApiError=ApiError;
      export const getSessionGeneration=()=>globalThis.__driverRecovery.generation;`,
    "/api/requests": `
      const h=globalThis.__driverRecovery;
      export async function acceptResponse(id) { h.accepts.push(id); return h.accept(); }
      export async function fetchMyResponses(signal) { h.reads.push(signal); return h.fetch(); }
      export const isResponseBookingId=h.isBookingId;
      export async function declineResponse(id) { h.declines.push(id); return h.decline(); }
      export const parseBargainHistory=()=>[], counterOffer=(id, price)=>{ h.counters.push([id, price]); return Promise.resolve({ok:true}); },
        withdrawResponse=()=>{}, getRequestTravelerOffer=()=>{}, consentToRequestTraveler=()=>{};`,
  } });
  // Reuse the bundled ApiError so this follows the transport-error path and preserves its message.
  const reset = () => {
    h.generation = "driver"; h.accepts = []; h.routes = []; h.reads = []; h.declines = []; h.counters = [];
    h.accept = async () => { throw new h.ApiError(lost); }; h.decline = async () => {};
    h.fetch = async () => [offer]; h.lost = lost;
  };
  await t.test(language + ": встречное предложение хранит введённый текст и отправляет точную сумму", async () => {
    reset();
    const page = mount(Screen);
    try {
      await page.settle();
      const propose = () => button(page.tree, ru ? "Предложить" : "Тәҡдим итеү");
      const input = () => all(page.tree).find(node => node.type === "input");
      button(page.tree, ru ? "Своя цена" : "Үҙ хаҡым").props.onClick();
      await page.settle();
      for (const value of ["120.5", "", "0", "120,5", "-120", "1e2", "100001"]) {
        input().props.onChange({target: {value}});
        await page.settle();
        assert.equal(input().props.value, value);
        assert.equal(propose().props.disabled, true, value);
        await propose().props.onClick();
      }
      assert.deepEqual(h.counters, []);
      input().props.onChange({target: {value: "100000"}});
      await page.settle();
      assert.equal(propose().props.disabled, false);
      await propose().props.onClick();
      await page.settle();
      assert.deepEqual(h.counters, [[offer.id, 100000]]);
    } finally { page.unmount(); }
  });

  async function acceptOnce(page) {
    const action = all(page.tree).find(n => n.type === "button" && n.props?.className === "btn-primary");
    assert(action);
    await action.props.onClick();
    await page.settle();
  }

  await t.test(language + ": водитель открывает подтверждённую бронь без ложной ошибки и второго POST", async () => {
    reset();
    const page = mount(Screen);
    try {
      await page.settle();
      h.fetch = async () => [saved];
      await acceptOnce(page);
      assert.deepEqual(h.accepts, [offer.id]);
      assert.equal(h.reads.length, 2);
      assert.equal(all(page.tree).find(n => n.props?.className === "taxi-note"), undefined);
      button(page.tree, open).props.onClick();
      assert.deepEqual(h.routes, ["/trip/81"]);
      assert.deepEqual(h.accepts, [offer.id]);
    } finally { page.unmount(); }
  });

  await t.test(language + ": кнопка согласия показывает встречную сумму; чужая бронь и повреждённый ID не снимают ошибку", async () => {
    reset();
    const page = mount(Screen);
    try {
      await page.settle();
      assert(button(page.tree, accept));
      h.fetch = async () => [offer, { ...saved, id: 12 }];
      await acceptOnce(page);
      const note = () => text(all(page.tree).find(n => n.props?.className === "taxi-note"));
      assert.equal(note(), lost);
      for (const id of [null, 0, -1, 1.5, "81", Number.MAX_SAFE_INTEGER + 1]) {
        h.fetch = async () => [{ ...saved, accepted_booking_id: id }];
        doc.dispatchEvent(new Event("visibilitychange")); await page.settle();
        assert.equal(note(), lost); assert.equal(button(page.tree, open), undefined);
      }
      h.fetch = async () => [saved];
      doc.dispatchEvent(new Event("visibilitychange")); await page.settle();
      assert.equal(note(), "");
      assert(button(page.tree, open));
      assert.deepEqual(h.accepts, [offer.id]);
    } finally { page.unmount(); }
  });

  await t.test(language + ": на время запроса заблокированы действия всех карточек, после сверки снова доступны", async () => {
    reset();
    const another = { ...offer, id: 12 };
    const previousBooking = { ...saved, id: 13 };
    another.current_price = 1500;
    h.fetch = async () => [offer, another, previousBooking];
    let fail;
    h.accept = () => new Promise((_, reject) => { fail = reject; });
    const page = mount(Screen);
    try {
      await page.settle();
      assert(button(page.tree, ru ? "Согласиться на 1\u00a0500 ₽" : "1\u00a0500 һ менән килешеү"));
      const pending = button(page.tree, accept).props.onClick();
      await page.settle();
      const controls = all(page.tree).filter(n => n.type === "button");
      assert.equal(controls.length, 7); // Two open bargains with three actions each, plus a saved booking.
      assert(controls.every(n => n.props.disabled));
      button(page.tree, open).props.onClick();
      assert.deepEqual(h.routes, []);
      doc.dispatchEvent(new Event("visibilitychange")); await page.settle();
      assert.equal(h.reads.length, 1);
      fail(new h.ApiError(lost));
      await pending; await page.settle();
      assert.equal(h.reads.length, 2);
      assert(all(page.tree).filter(n => n.type === "button").every(n => !n.props.disabled));
      assert.deepEqual(h.accepts, [offer.id]);
    } finally { page.unmount(); }
  });

  await t.test(language + ": в чужой ход отказ подтверждается сервером и остаётся в списке", async () => {
    const declineLabel = ru ? "Отказаться от торга" : "Һатыулашыуҙан баш тартыу";
    const declinedLabel = ru ? "Не договорились" : "Килешмәнек";
    for (const loseReply of [false, true]) {
      reset();
      const waiting = { ...offer, can_accept: false, can_counter: false };
      h.fetch = async () => [waiting];
      const page = mount(Screen);
      try {
        await page.settle();
        const decline = all(page.tree).find(n => n.props?.["aria-label"] === declineLabel);
        assert(decline && !decline.props.disabled);
        assert.equal(button(page.tree, accept), undefined);
        h.fetch = async () => [{ ...waiting, status: "declined" }];
        h.decline = async () => { if (loseReply) throw new h.ApiError(lost); };
        await decline.props.onClick(); await page.settle();
        assert.deepEqual(h.declines, [offer.id]); assert.deepEqual(h.accepts, []);
        assert.equal(h.reads.length, 2);
        assert(text(page.tree).includes(declinedLabel));
        assert.equal(all(page.tree).filter(n => n.props?.className === "taxi-note").length, 0);
        assert.equal(all(page.tree).filter(n => n.props?.["aria-label"] === declineLabel).length, 0);
      } finally { page.unmount(); }
    }
  });

  await t.test(language + ": устаревшее чтение и ответ прежнего сеанса не снимают ошибку и не открывают бронь", async () => {
    reset();
    const page = mount(Screen);
    try {
      await page.settle();
      let finish;
      h.fetch = () => new Promise(resolve => { finish = resolve; });
      await acceptOnce(page);
      const firstRead = h.reads.at(-1);
      const resolveFirst = finish;
      doc.dispatchEvent(new Event("visibilitychange")); await page.settle();
      assert.equal(firstRead.aborted, true);
      resolveFirst([saved]); await page.settle();
      assert.equal(button(page.tree, open), undefined);
      assert.equal(text(all(page.tree).find(n => n.props?.className === "taxi-note")), lost);
      h.generation = "another-driver";
      finish([saved]); await page.settle();
      assert.equal(button(page.tree, open), undefined);
      assert.deepEqual(h.routes, []);
    } finally { page.unmount(); }
  });
}
t.done();
