import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const copies = {
  ru: {
    rides: "Поездок в день (по маршруту)",
    routes: "Маршрутов / городов",
    check: "Средний чек места, ₽",
    commission: "Комиссия, %",
    consumption: "Расход бензина, л/100 км",
    fuel: "Цена бензина, ₽/л",
    distance: "Длина поездки, км",
    title: "Прогноз за 30 дней по всем водителям и маршрутам",
    gross: "Общая выручка",
    net: "Остаток после топлива и комиссии",
    warning: "По прогнозу расходы на топливо и комиссию превышают выручку.",
  },
  ba: {
    rides: "Көнөнә сәфәр (маршрут буйынса)",
    routes: "Маршрут / ҡала",
    check: "Урын уртаса хаҡы, ₽",
    commission: "Комиссия, %",
    consumption: "Бензин сарыфы, л/100 км",
    fuel: "Бензин хаҡы, ₽/л",
    distance: "Сәфәр оҙонлоғо, км",
    title: "Бөтә йөрөтөүселәр һәм маршруттар буйынса 30 көнлөк фараз",
    gross: "Дөйөм килем",
    net: "Яғыулыҡтан һәм комиссиянан һуң ҡалғаны",
    warning: "Фараз буйынса яғыулыҡҡа һәм комиссияға сығымдар килемдән арта.",
  },
};

const byClass = (tree, className) => all(tree).find(node => node.props?.className === className);
const driver = (tree) => byClass(tree, "calc-driver");
const ungroupedWhitespace = value => value.replaceAll("\u00a0", " ");

function setSlider(view, label, value) {
  const slider = all(view.tree).find(node => typeof node.type === "function" && node.props.label === label);
  assert.ok(slider, label);
  const [input] = ofType(slider.type(slider.props), "input");
  assert.equal(input.props["aria-label"], label);
  assert.ok(input.props.min <= value && value <= input.props.max, label);
  input.props.onChange({ target: { value: String(value) } });
  view.render();
}

function toggleTaxi(view) {
  const toggle = ofType(view.tree, "button").find(node => node.props.role === "switch");
  assert.ok(toggle);
  toggle.props.onClick();
  view.render();
}

function setup(Calculator, labels) {
  const view = mount(Calculator);
  view.render();
  assert.equal(driver(view.tree), undefined);
  setSlider(view, labels.rides, 1);
  setSlider(view, labels.routes, 2);
  toggleTaxi(view);
  setSlider(view, labels.check, 200);
  setSlider(view, labels.commission, 0);
  setSlider(view, labels.consumption, 10);
  setSlider(view, labels.fuel, 40);
  return view;
}

for (const [language, labels] of Object.entries(copies)) {
  const Calculator = await bundleComponent("src/screens/IncomeCalculatorScreen.tsx", {
    mocks: { "/i18n/lang": langMock(language) },
  });
  await checks.test(language + ": общий прогноз явно подписывает всех водителей, маршруты и 30 дней", () => {
    const view = setup(Calculator, labels);
    try {
      const panel = driver(view.tree);
      assert.equal(text(ofType(panel, "strong")[0]), labels.title);
      const columns = all(panel).filter(node => node.props?.className === "calc-driver__col");
      assert.deepEqual(columns.map(column => text(ofType(column, "small")[0])), [labels.gross, labels.net]);
    } finally {
      view.unmount();
    }
  });

  await checks.test(language + ": действующие суммы сохраняются при 40, 50 и 60 км", () => {
    const view = setup(Calculator, labels);
    try {
      for (const [distance, remainder] of [[40, "2 400 ₽"], [50, "0 ₽"], [60, "0 ₽"]]) {
        setSlider(view, labels.distance, distance);
        const panel = driver(view.tree);
        assert.equal(ungroupedWhitespace(text(ofType(panel, "b")[0])), "12 000 ₽");
        assert.equal(ungroupedWhitespace(text(byClass(panel, "calc-driver__net"))), remainder);
      }
    } finally {
      view.unmount();
    }
  });

  await checks.test(language + ": превышение расходов видно только при 60 км и включённом такси", () => {
    const view = setup(Calculator, labels);
    try {
      for (const [distance, warning] of [[40, false], [50, false], [60, true]]) {
        setSlider(view, labels.distance, distance);
        assert.equal(text(driver(view.tree)).includes(labels.warning), warning, String(distance));
      }
      toggleTaxi(view);
      assert.equal(driver(view.tree), undefined);
      assert.equal(text(view.tree).includes(labels.warning), false);
    } finally {
      view.unmount();
    }
  });

  await checks.test(language + ": равенство при дробном расходе топлива и ноль поездок не дают предупреждения", () => {
    const view = setup(Calculator, labels);
    try {
      setSlider(view, labels.commission, 1);
      setSlider(view, labels.consumption, 8);
      setSlider(view, labels.fuel, 45);
      const reading = () => {
        const panel = driver(view.tree);
        return [
          ungroupedWhitespace(text(ofType(panel, "b")[0])),
          ungroupedWhitespace(text(byClass(panel, "calc-driver__net"))),
          text(panel).includes(labels.warning),
        ];
      };
      const observed = [];
      for (const distance of [54, 55, 56]) {
        setSlider(view, labels.distance, distance);
        observed.push(reading());
      }
      setSlider(view, labels.rides, 0);
      observed.push(reading());
      assert.deepEqual(observed, [
        ["12 000 ₽", "216 ₽", false],
        ["12 000 ₽", "0 ₽", false],
        ["12 000 ₽", "0 ₽", true],
        ["0 ₽", "0 ₽", false],
      ], "54/55/56 км и ноль поездок: " + JSON.stringify(observed));
    } finally {
      view.unmount();
    }
  });
}

checks.done();
