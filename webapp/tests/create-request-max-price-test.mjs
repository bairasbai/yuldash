import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const input = (form) => ofType(form.tree, "input").find(node => node.props.type === "number");
const expectedBody = {
  from_city: "Сибай", to_city: "Акъяр", desired_at: null, seats: 1,
  category: "regular", only_trusted: false, comment: "",
  baggage: false, child_seat: false, pets: false, women_only: false,
  non_smoking: false, air_conditioner: false,
};
const copy = {
  ru: { submit: "Найти водителя", error: "Введи целую сумму от 0 до 1 000 000 ₽." },
  ba: { submit: "Йөрөтөүсе табырға", error: "0-ҙән 1 000 000 һумға тиклем бөтөн һан индер." },
};

async function withForm(language, check) {
  const evidence = { requests: [], events: [], focus: 0 };
  globalThis.maxPriceFixture = evidence;
  let form;
  try {
    const Screen = await bundleComponent("src/screens/CreateRequestScreen.tsx", {
      real: ["/utils/format"],
      mocks: {
        "/features": "export const getFeatures = () => ({ ready: true, rides: true }); export const useFeatures = getFeatures;",
        "/featureRules": "export const isRideCategoryOpen = () => true;",
        "/api/requests": "export const createRequest = async body => { globalThis.maxPriceFixture.requests.push(body); return { id: 501 }; };",
        "/analytics": "export const track = (...args) => globalThis.maxPriceFixture.events.push(args);",
        "/i18n/lang": langMock(language),
      },
    });
    form = mount(Screen);
    await form.settle();
    const [from, to] = ofType(form.tree, "CityField");
    from.props.onChange(" Сибай ");
    to.props.onChange(" Акъяр ");
    await form.settle();
    const control = {
      value: "",
      validity: { badInput: false },
      focus() { evidence.focus++; },
    };
    if (input(form).props.ref) input(form).props.ref.current = control;

    const fill = async (raw, badInput = false) => {
      const field = input(form);
      control.value = raw;
      control.validity.badInput = badInput;
      const event = { target: control, currentTarget: control };
      field.props.onInput?.(event);
      field.props.onChange?.(event);
      await form.settle();
    };
    const submit = async () => {
      const action = button(form.tree, copy[language].submit);
      assert.equal(action.props.disabled, false);
      await action.props.onClick();
      await form.settle();
    };
    await check(form, evidence, control, fill, submit);
  } finally {
    form?.unmount();
    delete globalThis.maxPriceFixture;
  }
}

function unchangedForm(form, evidence, language, raw) {
  assert.equal(evidence.requests.length, 0, "недопустимый бюджет не отправляет заявку");
  assert.equal(evidence.events.length, 0, "недопустимый бюджет не отправляет аналитику");
  assert.equal(evidence.focus, 1, "фокус возвращён в поле цены");
  const field = input(form).props;
  assert.equal(field.value, raw);
  assert.equal(field["aria-invalid"], true);
  const message = all(form.tree).find(node => node.props?.id === field["aria-describedby"]);
  assert.ok(field["aria-describedby"] && message, "поле ссылается на существующую ошибку");
  assert.equal(message.props.role, "alert");
  assert.equal(text(message), copy[language].error);
}

function sent(evidence, maximum) {
  assert.deepEqual(evidence.requests, [{ ...expectedBody, max_price: maximum }]);
  assert.deepEqual(evidence.events, [["create_request", { category: "regular" }]]);
}

for (const language of ["ru", "ba"]) {
  for (const raw of ["450.5", "1e3", "-20", "1000001"]) {
    await checks.test(language + ": цена " + raw + " оставляет форму и поле без отправки", () =>
      withForm(language, async (form, evidence, _control, fill, submit) => {
        await fill(raw);
        await submit();
        unchangedForm(form, evidence, language, raw);
      }));
  }
  await checks.test(language + ": пустое значение с DOM badInput не считается отсутствием цены", () =>
    withForm(language, async (form, evidence, control, _fill, submit) => {
      control.validity.badInput = true;
      await submit();
      unchangedForm(form, evidence, language, "");
    }));

  for (const [raw, maximum] of [["", null], ["0", 0], ["450", 450], ["1000000", 1_000_000]]) {
    await checks.test(language + ": передаёт цену " + JSON.stringify(raw) + " по прежнему контракту", () =>
      withForm(language, async (_form, evidence, _control, fill, submit) => {
        await fill(raw);
        await submit();
        sent(evidence, maximum);
      }));
  }
}

await checks.test("Испорченный ввод переживает blur, а настоящее очищение допускает отправку", () =>
  withForm("ru", async (form, evidence, control, fill, submit) => {
    await fill("", true);
    control.validity.badInput = false;
    await submit();
    unchangedForm(form, evidence, "ru", "");
    await fill("", false);
    assert.equal(Boolean(input(form).props["aria-invalid"]), false);
    await submit();
    sent(evidence, null);
  }));

checks.done();
