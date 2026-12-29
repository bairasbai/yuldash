import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const businessReasons = [
  "too_old",
  "not_sedan",
  "color_business",
  "no_leather",
  "no_ac",
  "clean_salon",
  "body",
  "not_verified_premium",
];

const expectedBusiness = {
  ru: [
    "машина старше нужного",
    "нужен седан",
    "нужен чёрный или белый кузов",
    "нужен кожаный или светлый салон",
    "нужен рабочий кондиционер",
    "салон целый, без чехлов-накидок",
    "кузов без вмятин и ржавчины",
    "нужен осмотр машины — напиши нам",
  ],
  ba: [
    "машина кәрәгенән иҫкерәк",
    "седан кәрәк",
    "ҡара йәки аҡ кузов кәрәк",
    "күн йәки яҡты салон кәрәк",
    "эшләүсе кондиционер кәрәк",
    "салон бөтөн, чехолһыҙ",
    "кузов бөгөлмәгән, тутыҡмаған",
    "машинаны ҡарау кәрәк — беҙгә яҙ",
  ],
};

function row(carClass, available, missing = []) {
  return {
    car_class: carClass,
    category: carClass,
    available,
    enabled: true,
    missing,
    drivers_have: 3,
    drivers_need: 3,
    open: true,
    first: false,
  };
}

async function readRows(language) {
  const fixture = {
    classes: [
      row("business", false, businessReasons),
      row("minivan", false, ["constructor"]),
      row("comfort", false),
      row("economy", true),
    ],
    place: "",
    options: [],
    all_options: [],
    car: {},
  };
  const mock = { reads: 0, writes: 0, fixture };
  globalThis.taxiClassReasonsMock = mock;
  let screen;
  try {
    const Screen = await bundleComponent("src/screens/TaxiClassesScreen.tsx", {
      mocks: {
        "/i18n/lang": langMock(language),
        "react-router-dom": "export const useNavigate = () => () => {};",
        "/api/instant": [
          "const mock = globalThis.taxiClassReasonsMock;",
          "export const fetchDriverClasses = async () => { mock.reads++; return mock.fixture; };",
          "export const saveDriverClasses = async () => { mock.writes++; throw new Error('unexpected write'); };",
        ].join("\n"),
      },
    });
    screen = mount(Screen);
    await screen.settle();
    assert.equal(mock.reads, 1);
    const result = {};
    for (const value of fixture.classes) {
      const node = all(screen.tree).find((child) => child.props?.row === value);
      assert.ok(node, "Class row is missing: " + value.car_class);
      const view = mount(node.type, node.props);
      try {
        const button = view.render();
        assert.equal(button.type, "button");
        const sub = all(button).find((child) => child.props?.className === "class-row__sub");
        assert.ok(sub);
        result[value.car_class] = {
          subtitle: text(sub),
          disabled: button.props.disabled,
          pressed: button.props["aria-pressed"],
        };
      } catch (error) {
        result[value.car_class] = { error: error instanceof Error ? error.message : String(error) };
      } finally {
        view.unmount();
      }
    }
    assert.equal(mock.writes, 0);
    return result;
  } finally {
    screen?.unmount();
    delete globalThis.taxiClassReasonsMock;
  }
}

for (const [language, waiting, available, unknown] of [
  ["ru", "Ждёт подтверждения модератора", "Заказы приходят", "уточни требования у поддержки"],
  ["ba", "Модератор раҫлауын көтә", "Заказдар килә", "талаптарҙы ярҙам хеҙмәтенән асыҡла"],
]) {
  const rows = await readRows(language);
  await checks.test("Бизнес показывает все восемь причин по порядку (" + language + ")", () => {
    assert.deepEqual(rows.business, {
      subtitle: expectedBusiness[language].join(" · "),
      disabled: true,
      pressed: false,
    });
  });
  await checks.test("Незнакомый код получает переведённую подсказку (" + language + ")", () => {
    assert.deepEqual(rows.minivan, { subtitle: unknown, disabled: true, pressed: false });
  });
  await checks.test("Пустой недоступный класс ждёт модератора, доступный включён (" + language + ")", () => {
    assert.deepEqual(rows.comfort, { subtitle: waiting, disabled: true, pressed: false });
    assert.deepEqual(rows.economy, { subtitle: available, disabled: false, pressed: true });
  });
}
checks.done();
