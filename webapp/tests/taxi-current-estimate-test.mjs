import assert from "node:assert/strict";
import { bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const screenPath = "src/screens/InstantOrderScreen.tsx";
const from = { lat: 54.73, lng: 55.95, text: "Подача" };
const to = { lat: 54.76, lng: 56, text: "Назначение" };
const a = { lat: 54.74, lng: 55.97, text: "Первая" };
const b = { lat: 54.75, lng: 55.98, text: "Вторая" };
const quote = (price, extra = {}) => ({ price, base_price: price, distance_km: 5, eta_min: 12, ...extra });

const pickup = {
  pickup_wait_hint: { ru: "Прогноз скидки", ba: "Ташлама күҙаллау" },
  pickup_eta_min: 9,
  options: [
    { category: "standard", open: true, price: 301, pickup_eta_min: 2 },
    { category: "comfort", open: false, price: 400, pickup_eta_min: 7 },
  ],
};
const minutes = sheet => ofType(sheet().body, "span")
  .filter(x => x.props.className === "taxi-class__eta").map(x => text(x));

async function run(lang, scenario) {
  const requests = [], orders = [], scheduled = [];
  let view;
  globalThis.__taxiQuote = {
    estimate: input => new Promise((resolve, reject) => requests.push({ input, resolve, reject })),
    order: async body => (orders.push(body), { id: 8 }),
    schedule: async body => (scheduled.push(body), { id: 9 }),
  };
  try {
    const screen = await bundleComponent(screenPath, {
      exportName: "ComposeView",
      real: ["/utils/format", "/utils/taxiPickupTiming"],
      mocks: {
        "/i18n/lang": langMock(lang),
        "/useTaxiNearbyMap": "export const useTaxiNearbyMap = () => [];",
        "/api/client": "export class ApiError extends Error {} export const getSessionGeneration = () => 1;",
        "react-router-dom": "export const useNavigate = () => () => {};",
        "/components/PayMethodPicker": `
          export default "PayMethodPicker";
          export const rememberedPayMethod = () => "cash";
          export const PAY_METHODS_OPEN = [];
        `,
        // Stub every imported API so an unexpected call fails without touching a service.
        "/api/instant": `
          export const pendingTaxiAttempt = () => null;
          export const acknowledgeTaxiAttempt = () => {};
          export class TaxiAttemptUnknown extends Error {}
          export const instantEstimate = input => globalThis.__taxiQuote.estimate(input);
          export const createInstantOrder = body => globalThis.__taxiQuote.order(body);
          export const createScheduledOrder = body => globalThis.__taxiQuote.schedule(body);
          export const fetchNearbyDrivers = async () => ({ drivers: [] });
          export const ACTIVE_PASSENGER_STATUSES = [];
          export const fetchTaxiAvailability = unexpected, fetchMyOrders = unexpected,
            fetchInstantOrder = unexpected, cancelInstantOrder = unexpected, isUnlocked = unexpected,
            fetchAlternatives = unexpected, addAlternative = unexpected;
          function unexpected() { throw new Error("Unexpected taxi API"); }
        `,
      },
    });
    view = mount(screen, { from, to, setFrom() {}, setTo() {}, onOrdered() {}, onScheduled() {} });
    await view.settle();
    const sheet = () => ofType(view.tree, "TaxiSheet")[0].props;
    const cta = () => ofType(sheet().footer, "button").find(x => x.props.className.includes("__cta"));
    const option = node => ofType(sheet().extra, node)[0].props;
    const buttons = () => [...ofType(sheet().extra, "button"), ...ofType(sheet().footer, "button")];
    const update = () => view.render();
    const blocked = async () => {
      assert.equal(cta().props.disabled, true, "No send before a current successful estimate");
      await cta().props.onClick();
      assert.equal(orders.length + scheduled.length, 0);
    };
    await scenario({ view, sheet, cta, option, buttons, update, blocked, requests, orders, scheduled });
  } finally {
    view?.unmount();
    delete globalThis.__taxiQuote;
  }
}

await checks.test("Нет расчёта — нет POST; нулевая цена не считается отсутствующей", () =>
  run("ru", async ({ view, cta, blocked, requests, orders }) => {
    await blocked();
    requests[0].resolve(quote(0));
    await view.settle();
    assert.equal(cta().props.disabled, false);
    const submit = cta().props.onClick;
    await Promise.all([submit(), submit()]);
    assert.equal(orders.length, 1);
    assert.equal(orders[0].from_text, requests[0].input.from_text);
  }));

await checks.test("Закрытый класс нельзя выбрать или отправить", () =>
  run("ru", async ({ view, sheet, update, blocked, requests }) => {
    requests[0].resolve(quote(301, pickup));
    await view.settle();
    const closed = ofType(sheet().body, "button").find(x => x.props.className === "taxi-class");
    assert.equal(closed.props.disabled, true);
    closed.props.onClick();
    update();
    assert.equal(requests.length, 1);
    view.props.to = b;
    update();
    requests[1].resolve(quote(301, { options: [{ category: "standard", open: false, price: 301 }] }));
    await view.settle();
    await blocked();
  }));

for (const lang of ["ru", "ba"]) {
  await checks.test(`${lang}: новая точка, класс, опции и порядок остановок требуют новый расчёт`, () =>
    run(lang, async ({ view, sheet, cta, option, update, blocked, requests, orders }) => {
      requests[0].resolve(quote(301, pickup));
      await view.settle();
      assert.match(text(cta()), /301/);
      assert.deepEqual(minutes(sheet), ["2 мин"]);
      const hint = lang === "ru" ? "Прогноз скидки" : "Ташлама күҙаллау";
      assert.ok(text(sheet().body).includes(hint));
      const women = ofType(sheet().extra, "label").find(x => x.props.className === "taxi-women");
      ofType(women, "input")[0].props.onChange({ target: { checked: true } });
      update();
      assert.deepEqual(minutes(sheet), []);
      assert.ok(!text(sheet().body).includes(hint));
      ofType(women, "input")[0].props.onChange({ target: { checked: false } });
      update();

      view.props.to = { ...to, text: "Другой адрес в той же точке" };
      update();
      await blocked();
      assert.doesNotMatch(text(cta()), /301/);

      ofType(sheet().body, "button").find(x => x.props.className === "taxi-class").props.onClick();
      update();
      option("TaxiOptions").onToggle("seat_1_4");
      update();
      option("TaxiStops").onChange([a, b]);
      update();
      option("TaxiStops").onChange([b, a]);
      update();
      const final = requests.at(-1);
      assert.equal(final.input.category, "comfort");
      assert.deepEqual(final.input.options, ["seat_1_4"]);
      assert.deepEqual(final.input.waypoints, [b, a]);
      assert.equal(final.input.to_text, "Другой адрес в той же точке");
      await blocked();
      final.resolve(quote(487, { ...pickup, options: pickup.options.map(o => ({ ...o, open: true })) }));
      await view.settle();
      // More recent quote stays visible even when earlier requests settle afterwards.
      requests[1].reject(new Error("late stale failure"));
      requests.slice(2, -1).forEach(x => x.resolve(quote(338)));
      await view.settle();
      assert.ok(!text(sheet().body).includes(hint));
      assert.deepEqual(minutes(sheet), []);
      assert.match(text(cta()), /487/);
      assert.doesNotMatch(text(cta()), /338/);
      await cta().props.onClick();
      const { payment_method, ...body } = JSON.parse(JSON.stringify(orders[0]));
      assert.equal(payment_method, "cash");
      assert.deepEqual(body, final.input);
    }));
}

await checks.test("Возврат к прежнему адресу не оживляет старый расчёт", () =>
  run("ru", async ({ view, update, blocked, requests }) => {
    requests[0].resolve(quote(310));
    await view.settle();
    view.props.from = a;
    update();
    view.props.from = from;
    update();
    assert.equal(requests.length, 3);
    await blocked();
  }));

await checks.test("При ошибке расчёта можно повторить с теми же параметрами", () =>
  run("ba", async ({ view, cta, buttons, update, blocked, requests }) => {
    requests[0].reject(new Error("offline"));
    await view.settle();
    await blocked();
    const retry = buttons().find(x => text(x) === "Ҡабат иҫәпләү");
    assert.ok(retry);
    retry.props.onClick();
    update();
    assert.deepEqual(requests[1].input, requests[0].input);
    requests[1].resolve(quote(372));
    await view.settle();
    assert.equal(cta().props.disabled, false);
  }));

await checks.test("Предзаказ ждёт расчёт именно на выбранное время", () =>
  run("ru", async ({ view, sheet, buttons, cta, update, blocked, requests, orders, scheduled }) => {
    requests[0].resolve(quote(415));
    await view.settle();
    buttons().find(x => text(x).trim() === "На время").props.onClick();
    update();
    await blocked();
    assert.equal(requests.length, 1, "No estimate for an unset pickup time");
    const input = () => ofType(sheet().extra, "input").find(x => x.props.type === "datetime-local");
    input().props.onChange({ target: { value: "2030-03-01T18:30" } });
    update();
    await blocked();
    requests[1].resolve(quote(423));
    await view.settle();
    input().props.onChange({ target: { value: "2030-03-01T19:30" } });
    update();
    await blocked();
    const last = requests.at(-1);
    last.resolve(quote(456, pickup));
    await view.settle();
    assert.deepEqual(minutes(sheet), []);
    assert.match(text(cta()), /456/);
    await cta().props.onClick();
    assert.equal(orders.length, 0);
    assert.equal(scheduled.length, 1);
    assert.equal(scheduled[0].scheduled_at, last.input.scheduled_at);
    assert.equal(last.input.scheduled_at, new Date("2030-03-01T19:30").toISOString());
  }));

await checks.test("Повторный расчёт не сбрасывает выбранную обратную поездку", () =>
  run("ru", async ({ view, cta, option, update, blocked, requests, orders }) => {
    requests[0].resolve(quote(340, { round_trip_available: true, round_trip_price: 610 }));
    await view.settle();
    option("TaxiRoundTrip").onChecked(true);
    update();
    // Waiting is neither available nor unavailable; a temporary absence of quote
    // must not trigger the round-trip component's explicit refusal behavior.
    assert.equal(option("TaxiRoundTrip").available, undefined);
    assert.equal(option("TaxiRoundTrip").checked, true);
    await blocked();
    option("TaxiRoundTrip").onWaitMin(120);
    update();
    const last = requests.at(-1);
    assert.equal(last.input.return_wait_min, 120);
    last.resolve(quote(642, { round_trip_available: true, round_trip_price: 642 }));
    await view.settle();
    await cta().props.onClick();
    assert.equal(orders[0].round_trip, true);
    assert.equal(orders[0].return_wait_min, 120);
  }));

for (const lang of ["ru", "ba"]) {
  await checks.test(`${lang}: обратная поездка показывает только полную цену с опциями и зимней дорогой`, () =>
    run(lang, async ({ view, cta, option, update, blocked, requests, orders }) => {
      requests[0].resolve(quote(1800, { round_trip_available: true, round_trip_price: 2770 }));
      await view.settle();

      option("TaxiRoundTrip").onChecked(true);
      update();
      option("TaxiOptions").onToggle("seat_1_4");
      update();
      await blocked();
      const request = requests.at(-1);
      assert.deepEqual(request.input.options, ["seat_1_4"]);
      assert.equal(request.input.round_trip, true);
      request.resolve(quote(3010, {
        round_trip_available: true, round_trip_price: 2770, round_trip: true,
        options_fee: 150, weather_fee: 90,
      }));
      await view.settle();
      assert.match(text(cta()).replace(/\s/g, ""), /3010/);
      const roundTrip = await bundleComponent("src/components/TaxiOrderExtras.tsx", {
        exportName: "TaxiRoundTrip",
        mocks: { "/i18n/lang": langMock(lang) },
      });
      const card = mount(roundTrip, option("TaxiRoundTrip"));
      try {
        await card.settle();
        assert.equal(ofType(card.tree, "input")[0].props.checked, true);
        assert.doesNotMatch(text(card.tree).replace(/\s/g, ""), /2770/);
      } finally {
        card.unmount();
      }
      await cta().props.onClick();
      assert.equal(orders.length, 1);
      assert.deepEqual(orders[0].options, request.input.options);
      assert.equal(orders[0].round_trip, true);
    }));
}

await checks.test("Битый успешный ответ без цены не разрешает отправку", () =>
  run("ru", async ({ view, blocked, requests, buttons }) => {
    requests[0].resolve({ base_price: 340, distance_km: 5, eta_min: 12 });
    await view.settle();
    await blocked();
    assert.ok(buttons().some(x => text(x) === "Повторить расчёт"));
  }));

await checks.test("Компонент обратной поездки сохраняет выбор до явного отказа", async () => {
  const roundTrip = await bundleComponent("src/components/TaxiOrderExtras.tsx", {
    exportName: "TaxiRoundTrip",
    mocks: { "/i18n/lang": langMock("ba") },
  });
  const changes = [];
  const view = mount(roundTrip, {
    available: undefined, checked: true, waitMin: 60,
    onChecked: value => changes.push(value),
    onWaitMin() {},
  });
  try {
    await view.settle();
    assert.equal(ofType(view.tree, "input").length, 1, "Passenger can still remove the selection");
    assert.deepEqual(changes, []);
    view.props.available = false;
    view.render();
    assert.deepEqual(changes, [false]);
  } finally {
    view.unmount();
  }
});

checks.done();
