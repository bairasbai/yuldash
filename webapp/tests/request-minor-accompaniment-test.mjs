import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const t = checker();
const fixture = globalThis.__minorOffer = {};
const offer = { state: "offered", version: "terms-a", seats: 2, from_city: "Уфа", to_city: "Сибай" };

for (const lang of ["ru", "ba"]) {
  const Form = await bundleComponent("src/components/RequestTravelerForm.tsx", {
    real: ["/utils/bookingCommandLabels"],
    mocks: {
      "/i18n/lang": langMock(lang),
      "/api/client": `export class ApiError extends Error {
        constructor(status, code) { super(code); Object.assign(this, { status, code }); }
      }
      globalThis.__minorOffer.ApiError = ApiError;
      export const getSessionGeneration = () => "test-owner";`,
      "/api/requests": `export const getRequestTravelerOffer = async () => globalThis.__minorOffer.offer;
      export const confirmRequestTraveler = async (id, body, key, generation) => {
        const fixture = globalThis.__minorOffer;
        fixture.sent.push({ id, body, key, generation });
        if (fixture.error) throw fixture.error;
        return { booking_id: 88 };
      };`,
    },
  });
  const open = async terms => {
    Object.assign(fixture, { offer: terms, sent: [], accepted: [], error: null });
    const form = mount(Form, { responseId: 23, generation: "test-owner", onClose() {},
      onAccepted: booking => fixture.accepted.push(booking) });
    await form.settle();
    return form;
  };
  const input = (form, type) => ofType(form.tree, "input").filter(node => node.props.type === type);
  const submit = form => ofType(form.tree, "button").find(node => node.props.className === "btn-primary");
  const consent = form => input(form, "checkbox")[1];
  const fillMinor = async form => {
    input(form, "radio")[0].props.onChange();
    input(form, "checkbox")[0].props.onChange({ target: { checked: true } });
    await form.settle();
    ofType(form.tree, "input").find(node => node.props.maxLength === 120).props.onChange({ target: { value: "Алия" } });
    input(form, "tel")[0].props.onChange({ target: { value: "+79990000000" } });
    await form.settle();
  };
  const checkConsent = async form => {
    consent(form).props.onChange({ currentTarget: { checked: true } });
    await form.settle();
  };
  await t.test(`${lang}: отклик требует два места и отдельное согласие при заполненных контактах`, async () => {
    for (const seats of [1, 2]) {
      const form = await open({ ...offer, seats });
      await fillMinor(form);
      assert.equal(consent(form).props.checked, false);
      assert.equal(submit(form).props.disabled, true);
      submit(form).props.onClick(); await form.settle();
      assert.deepEqual(fixture.sent, []);
      await checkConsent(form);
      assert.equal(submit(form).props.disabled, seats === 1);
      submit(form).props.onClick(); await form.settle();
      if (seats === 1) assert.deepEqual(fixture.sent, []);
      else {
        assert.deepEqual(fixture.sent[0].body, { version: offer.version, for_another: false,
          minor_passenger: true, minor_accompanied: true, minor_guardian_name: "Алия", minor_guardian_phone: "+79990000000" });
        assert.deepEqual(fixture.accepted, [88]);
      }
      form.unmount();
    }
  });
  await t.test(`${lang}: неизвестный ответ повторяет тело и ключ, окончательный отказ возвращает согласие`, async () => {
    const form = await open(offer);
    await fillMinor(form); await checkConsent(form);
    fixture.error = new TypeError("lost response");
    submit(form).props.onClick(); await form.settle();
    assert.equal(ofType(form.tree, "fieldset")[0].props.disabled, true);
    fixture.error = new fixture.ApiError(409, "booking_minor_accompaniment_required");
    submit(form).props.onClick(); await form.settle();
    assert.deepEqual(fixture.sent[1], fixture.sent[0]);
    assert.equal(consent(form).props.checked, false);
    assert.equal(submit(form).props.disabled, true);
    assert.equal(ofType(form.tree, "p").find(node => node.props.role === "alert") != null, true);
    fixture.error = null;
    await checkConsent(form);
    submit(form).props.onClick(); await form.settle();
    assert.notEqual(fixture.sent[2].key, fixture.sent[1].key);
    assert.deepEqual(fixture.accepted, [88]);
    form.unmount();
  });
  await t.test(`${lang}: смена пассажира или предложения сбрасывает согласие, для 18+ поле отсутствует`, async () => {
    const form = await open(offer);
    await fillMinor(form); await checkConsent(form);
    input(form, "radio")[1].props.onChange(); await form.settle();
    assert.equal(consent(form).props.checked, false);
    input(form, "radio")[0].props.onChange(); await form.settle();
    await checkConsent(form);
    fixture.offer = { ...offer, version: "terms-b", no_minors: true };
    button(form.tree, lang === "ru" ? "Проверить отклик" : "Яуапты тикшереү").props.onClick();
    await form.settle();
    assert.equal(input(form, "checkbox").length, 0);
    assert.ok(text(form.tree).includes(lang === "ru" ? "Только 18+" : "Тик 18+"));
    input(form, "radio")[0].props.onChange(); await form.settle();
    submit(form).props.onClick(); await form.settle();
    assert.deepEqual(fixture.sent[0].body, { version: "terms-b", for_another: false, minor_passenger: false });
    form.unmount();
  });
}
t.done();
