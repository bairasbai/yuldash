import assert from "node:assert/strict";
import { bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
class QuoteError extends Error {}
const screenPath = "src/screens/InstantOrderScreen.tsx";
const from = { lat: 54.73, lng: 55.95, text: "Подача" };
const to = { lat: 54.76, lng: 56, text: "Назначение" };
const a = { lat: 54.74, lng: 55.97, text: "Первая" };
const b = { lat: 54.75, lng: 55.98, text: "Вторая" };
const quote = (price, extra = {}) => ({ price, base_price: price, distance_km: 5, eta_min: 12, ...extra });
const cabin = [
  { code: "seat_1_4", price: 150 },
  { code: "charger", price: 0 },
];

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
    ApiError: QuoteError,
    estimate: input => new Promise((resolve, reject) => requests.push({ input, resolve, reject })),
    order: async (body, beforePost) => {
      beforePost();
      orders.push(body);
      return { id: 8 };
    },
    schedule: async (body, beforePost) => {
      beforePost();
      scheduled.push(body);
      return { id: 9 };
    },
  };
  try {
    const screen = await bundleComponent(screenPath, {
      exportName: "ComposeView",
      real: ["/utils/format", "/utils/taxiPickupTiming"],
      mocks: {
        "/i18n/lang": langMock(lang),
        "/useTaxiNearbyMap": "export const useTaxiNearbyMap = () => [];",
        "/api/client": "export const ApiError = globalThis.__taxiQuote.ApiError; export const getSessionGeneration = () => 1, getAccountSession = () => null;",
        "react-router-dom": "export const useNavigate = () => () => {}, useLocation = () => ({});",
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
          export const createInstantOrder = (body, beforePost) => globalThis.__taxiQuote.order(body, beforePost);
          export const createScheduledOrder = (body, beforePost) => globalThis.__taxiQuote.schedule(body, beforePost);
          export const fetchNearbyDrivers = async () => ({ drivers: [] });
          export const ACTIVE_PASSENGER_STATUSES = [];
          export const fetchTaxiAvailability = unexpected, fetchMyOrders = unexpected,
            fetchInstantOrder = unexpected, isPassengerOrderSnapshot = unexpected, cancelInstantOrder = unexpected, isUnlocked = unexpected,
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

for (const lang of ["ru", "ba"]) {
  await checks.test(`${lang}: новая цена после скидки требует отдельного нажатия`, () =>
    run(lang, async ({ view, sheet, cta, requests, orders }) => {
      const h = globalThis.__taxiQuote;
      const send = h.order;
      h.order = async (body, beforePost) => {
        await send(body, beforePost);
        throw Object.assign(new h.ApiError(), { status: 409, code: "price_changed" });
      };
      requests[0].resolve(quote(390, { ...pickup, price_with_discount: 290, promo_discount_kop: 10000 }));
      await view.settle();
      assert.match(text(cta()), /290/);
      await cta().props.onClick();
      await view.settle();
      assert.equal(orders[0].max_price_kop, 29000);
      assert.equal(cta().props.disabled, true);
      assert.equal(requests.length, 2);
      requests[1].resolve(quote(412));
      await view.settle();
      assert.match(text(sheet().footer), lang === "ru" ? /Цена изменилась/ : /Хаҡ үҙгәрҙе/);
      assert.match(text(cta()), /412/);
      assert.equal(orders.length, 1);
      h.order = send;
      await cta().props.onClick();
      assert.equal(orders[1].max_price_kop, 41200);
    }));

  await checks.test(`${lang}: согласие только владельца, один запрос и перечитывание после потери ответа`, async () => {
    const owner = { generation: "active", userId: 5 };
    const calls = [];
    const previousWindow = globalThis.window;
    globalThis.window = { setTimeout, clearTimeout };
    globalThis.__consent = { owner, calls };
    const Card = await bundleComponent("src/components/TaxiPriceConsent.tsx", {
      real: ["/utils/format"],
      mocks: {
        "/i18n/lang": langMock(lang),
        "/api/client": `
          const h = globalThis.__consent;
          export const getAccountSession = () => h.owner;
          export const isAccountSession = o => h.owner === o;
          export const apiGet = async path => { h.read = path; return h.active; };
          export const apiCommand = async (...args) => { h.calls.push(args); throw Error("lost"); };
        `,
      },
    });
    const order = { id: 7, role: "passenger", status: lang === "ru" ? "offered" : "scheduled", passenger_id: 5,
      price_consent: { id: "proposal", reason: lang === "ru" ? "pickup" : "scheduled", previous_kop: 15000, total_kop: 17250 } };
    let reads = 0;
    const card = mount(Card, { order, generation: owner.generation, refresh: () => reads++ });
    try {
      card.render();
      const button = () => ofType(card.tree, "button")[0];
      assert.match(text(card.tree), /150.*172,50/);
      assert.match(text(button()), /172,50/);
      const confirm = button().props.onClick;
      globalThis.__consent.owner = { ...owner, generation: "other" };
      await confirm();
      globalThis.__consent.owner = { ...owner, userId: 8 };
      await confirm();
      assert.equal(calls.length, 0);
      globalThis.__consent.owner = owner;
      await Promise.all([confirm(), confirm()]);
      await card.settle();
      assert.equal(reads, 1);
      assert.equal(calls.length, 1);
      assert.equal(calls[0][0], "/instant/orders/7/price-consent");
      assert.equal(calls[0][1], owner);
      assert.equal(calls[0][2].oneShot, true);
      assert.equal(calls[0][2].method, "POST");
      assert.deepEqual(JSON.parse(calls[0][2].body), { proposal_id: "proposal", max_price_kop: 17250 });
      assert.equal(button().props.disabled, true);
      card.props.order = { ...order };
      card.render();
      await card.settle();
      assert.equal(button().props.disabled, false);
      await confirm();
      assert.equal(calls.length, 1);
      const h = globalThis.__consent;
      h.active = { ...order, status: "searching" };
      let opened = 0;
      card.props.onActivated = () => opened++;
      card.render();
      await button().props.onClick();
      assert.equal(h.read, "/instant/orders/7");
      assert.equal(opened, 1);
      assert.equal(reads, 1);
    } finally {
      card.unmount();
      globalThis.window = previousWindow;
      delete globalThis.__consent;
    }
  });
}

await checks.test("Восстановление без точки подачи сохраняет поездку и кнопку отмены", async () => {
  const Tracking = await bundleComponent(screenPath, {
    exportName: "TrackingView",
    real: ["/utils/format", "/utils/taxiPoints"],
    mocks: {
      "/i18n/lang": langMock("ru"),
      "/api/instant": `
        export const isUnlocked = () => false, fetchAlternatives = async () => ({options:[{}]});
        export const ACTIVE_PASSENGER_STATUSES = [], fetchTaxiAvailability = unexpected, instantEstimate = unexpected,
          createInstantOrder = unexpected, pendingTaxiAttempt = unexpected, acknowledgeTaxiAttempt = unexpected,
          createScheduledOrder = unexpected, fetchNearbyDrivers = unexpected, fetchMyOrders = unexpected,
          fetchInstantOrder = unexpected, isPassengerOrderSnapshot = unexpected, cancelInstantOrder = unexpected, addAlternative = unexpected;
        export class TaxiAttemptUnknown extends Error {}
        function unexpected() { throw new Error("Unexpected taxi API"); }
      `,
      "react-router-dom": "export const useNavigate = () => () => {}, useLocation = () => ({});",
      "/components/usePassengerCancellation": "export const usePassengerCancellation = ({ enabled }) => ({ open: () => enabled, busy:false });",
    },
  });
  const base = { id: 7, role: "passenger", status: "offered", passenger_price_kop: 15000 };
  const view = mount(Tracking, { from, order: { ...base, price_consent: { id: "proposal" } } });
  const sheet = () => ofType(view.tree, "TaxiSheet")[0].props;
  const cancel = () => ofType(sheet().footer, "button")[0];
  const previousWindow = globalThis.window;
  globalThis.window = { clearTimeout };
  try {
    view.render();
    assert.equal(ofType(sheet().map, "YandexMap")[0].props.from, null);
    assert.equal(ofType(sheet().body, "TaxiPriceConsent").length, 1);
    assert.equal(cancel().props.disabled, false);
    assert.equal(cancel().props.onClick(), true);
    view.props.order = { ...base, from_lat: 0, from_lng: 0 };
    view.render();
    assert.equal(ofType(sheet().map, "YandexMap")[0].props.from, null);
    view.props.order = { ...base, from_lat: 0, from_lng: a.lng, price_consent_approved_kop: 17500 };
    view.render();
    assert.deepEqual(ofType(sheet().map, "YandexMap")[0].props.from, { lat: 0, lng: a.lng });
    assert.match(text(sheet().body), /Подтверждено до 175 ₽, ждём водителя/);
    assert.doesNotMatch(text(sheet().body), /150/);
    assert.equal(cancel().props.onClick(), true);
    view.props.order = { ...base, status: "searching" };
    view.render();
    assert.equal(ofType(sheet().body, "TaxiPriceConsent").length, 0);
    assert.doesNotMatch(text(sheet().body), /175/);
    assert.match(text(sheet().body), /150/);
  } finally {
    view.unmount();
    globalThis.window = previousWindow;
  }
});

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
      requests[0].resolve(quote(301, { ...pickup, option_catalog: cabin }));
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

      option("TaxiOptions").onToggle("seat_1_4");
      update();
      view.props.to = { ...to, text: "Другой адрес в той же точке" };
      update();
      await blocked();
      assert.doesNotMatch(text(cta()), /301/);

      ofType(sheet().body, "button").find(x => x.props.className === "taxi-class").props.onClick();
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
      final.resolve(quote(487, { ...pickup, option_catalog: cabin, options: pickup.options.map(o => ({ ...o, open: true })) }));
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
      const { payment_method, max_price_kop, ...body } = JSON.parse(JSON.stringify(orders[0]));
      assert.equal(max_price_kop, 48700);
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

await checks.test("Изменение адреса в ожидании отправки требует подтвердить новый расчёт", () =>
  run("ru", async ({ view, cta, update, requests, orders }) => {
    requests[0].resolve(quote(310));
    await view.settle();

    let resume;
    const send = globalThis.__taxiQuote.order;
    globalThis.__taxiQuote.order = async (...args) => {
      await new Promise(resolve => { resume = resolve; });
      return send(...args);
    };
    const pending = cta().props.onClick();
    assert.equal(typeof resume, "function");

    view.props.to = b;
    update();
    requests[1].resolve(quote(470));
    await view.settle();
    resume();
    await pending;
    await view.settle();
    assert.deepEqual(orders, []);
    assert.match(text(cta()), /470/);

    globalThis.__taxiQuote.order = send;
    await cta().props.onClick();
    assert.equal(orders.length, 1);
    assert.equal(orders[0].to_text, b.text);
    assert.equal(orders[0].max_price_kop, 47000);
  }));

await checks.test("Истёкшая в пути цена сразу требует повторить расчёт", () =>
  run("ba", async ({ view, cta, buttons, requests, orders }) => {
    const realNow = Date.now;
    const late = realNow() + 3000;
    Date.now = () => late;
    try {
      requests[0].resolve(quote(310, { price_locked_sec: 1 }));
      await view.settle();
      assert.equal(cta().props.disabled, true);
      assert.ok(buttons().some(button => text(button) === "Ҡабат иҫәпләү"));
      assert.deepEqual(orders, []);
    } finally {
      Date.now = realNow;
    }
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
    assert.equal(scheduled[0].max_price_kop, 45600);
    assert.equal(scheduled[0].scheduled_at, last.input.scheduled_at);
    assert.equal(last.input.scheduled_at, new Date("2030-03-01T19:30").toISOString());
  }));

await checks.test("Пропущенное время предзаказа отменяет отправку после ожидания", () =>
  run("ru", async ({ view, sheet, buttons, cta, update, requests, scheduled }) => {
    const h = globalThis.__taxiQuote;
    requests[0].resolve(quote(400));
    await view.settle();
    buttons().find(button => text(button).trim() === "На время").props.onClick();
    update();
    const field = () => ofType(sheet().extra, "input").find(node => node.props.type === "datetime-local");
    const selectedTime = "2030-04-01T18:30";
    field().props.onChange({ target: { value: selectedTime } });
    update();
    requests.at(-1).resolve(quote(420));
    await view.settle();
    assert.equal(cta().props.disabled, false);

    let resume;
    const send = h.schedule;
    h.schedule = async (...args) => {
      await new Promise(resolve => { resume = resolve; });
      return send(...args);
    };
    const actualNow = Date.now;
    try {
      const pending = cta().props.onClick();
      assert.equal(typeof resume, "function");
      Date.now = () => new Date(selectedTime).getTime() + 1;
      resume();
      await pending;
      await view.settle();
      assert.deepEqual(scheduled, []);
      assert.equal(field().props.value, "");
      assert.equal(cta().props.disabled, true);
    } finally {
      Date.now = actualNow;
    }
  }));

for (const mode of ["order", "schedule"]) {
  const isScheduled = mode === "schedule";
  const label = isScheduled ? "Предзаказ" : "Обычный заказ";
  await checks.test(`${label} без POST, если цена истекла после нажатия`, async () => {
    const realNow = Date.now;
    let now = Date.parse("2029-04-01T12:00:00Z");
    Date.now = () => now;
    try {
      await run("ru", async ({ view, sheet, buttons, cta, update, requests, orders, scheduled }) => {
        const pickupTime = "2029-04-02T18:30";
        const input = () => ofType(sheet().extra, "input").find(node => node.props.type === "datetime-local");
        if (isScheduled) {
          requests[0].resolve(quote(415));
          await view.settle();
          buttons().find(button => text(button).trim() === "На время").props.onClick();
          update();
          input().props.onChange({ target: { value: pickupTime } });
          update();
        }

        requests.at(-1).resolve(quote(420, { price_locked_sec: 1 }));
        await view.settle();
        assert.equal(cta().props.disabled, false);
        const attempt = globalThis.__taxiQuote;
        const send = attempt[mode];
        let resume;
        attempt[mode] = async (...args) => {
          await new Promise(resolve => { resume = resolve; });
          return send(...args);
        };

        const pending = cta().props.onClick();
        assert.equal(typeof resume, "function");
        now += 1100;
        resume();
        await pending;
        await view.settle();
        assert.deepEqual(orders, []);
        assert.deepEqual(scheduled, []);
        assert.equal(cta().props.disabled, true);
        if (isScheduled) {
          assert.equal(input().props.value, pickupTime);
          assert.ok(new Date(pickupTime).getTime() > now);
        }

        const retry = buttons().find(button => text(button).trim() === "Повторить расчёт");
        assert.ok(retry);
        assert.notEqual(retry.props.disabled, true);
        attempt[mode] = send;
        const requestCount = requests.length;
        retry.props.onClick();
        update();
        assert.equal(requests.length, requestCount + 1);
        requests.at(-1).resolve(quote(438));
        await view.settle();
        assert.equal(cta().props.disabled, false);
        await cta().props.onClick();

        const posts = isScheduled ? scheduled : orders;
        assert.equal(posts.length, 1);
        assert.equal(isScheduled ? orders.length : scheduled.length, 0);
        assert.equal(posts[0].max_price_kop, 43800);
        assert.equal(posts[0].from_text, from.text);
        assert.equal(posts[0].to_text, to.text);
        if (isScheduled) assert.equal(posts[0].scheduled_at, new Date(pickupTime).toISOString());
      });
    } finally {
      Date.now = realNow;
    }
  });
}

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
      requests[0].resolve(quote(1800, { option_catalog: cabin, round_trip_available: true, round_trip_price: 2770 }));
      await view.settle();

      option("TaxiOptions").onToggle("seat_1_4");
      update();
      option("TaxiRoundTrip").onChecked(true);
      update();
      await blocked();
      const request = requests.at(-1);
      assert.deepEqual(request.input.options, ["seat_1_4"]);
      assert.equal(request.input.round_trip, true);
      request.resolve(quote(3010, {
        round_trip_available: true, round_trip_price: 2770, round_trip: true,
        option_catalog: cabin, options_fee: 150, weather_fee: 90,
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

await checks.test("Каталог салона остаётся при пересчёте, отправка требует последней цены", () =>
  run("ru", async ({ view, cta, option, update, blocked, requests, orders }) => {
    const extras = () => option("TaxiOptions");
    assert.equal(extras().prices, null);
    extras().onToggle("seat_1_4");
    update();
    assert.equal(requests.length, 1);
    assert.deepEqual(extras().selected, []);
    requests[0].resolve(quote(300, { option_catalog: cabin }));
    await view.settle();
    assert.deepEqual([...extras().prices], [["seat_1_4", 150], ["charger", 0]]);

    extras().onToggle("seat_1_4");
    update();
    assert.equal(extras().estimating, true);
    assert.equal(extras().prices.get("seat_1_4"), 150);
    await blocked();
    extras().onToggle("charger");
    update();
    const latest = requests.at(-1);
    latest.resolve(quote(450, { option_catalog: cabin }));
    await view.settle();
    requests[1].resolve(quote(999, { option_catalog: [{ code: "seat_1_4", price: 699 }] }));
    await view.settle();
    assert.equal(extras().prices.get("seat_1_4"), 150);
    assert.match(text(cta()), /450/);
    await cta().props.onClick();
    assert.deepEqual(orders[0].options, ["seat_1_4", "charger"]);
    assert.equal(orders[0].max_price_kop, 45000);
  }));

await checks.test("Удалённую из каталога опцию можно снять, цены другого маршрута скрыты", () =>
  run("ba", async ({ view, sheet, cta, option, update, blocked, requests }) => {
    const extras = () => option("TaxiOptions");
    requests[0].resolve(quote(300, { option_catalog: cabin }));
    await view.settle();
    extras().onToggle("seat_1_4");
    update();
    view.props.to = { ...to, text: "Яңы адрес" };
    update();
    assert.equal(extras().prices, null);
    assert.deepEqual(extras().selected, ["seat_1_4"]);
    requests.at(-1).resolve(quote(300, { option_catalog: [] }));
    await view.settle();
    assert.equal(extras().prices.size, 0);
    await blocked();
    assert.match(text(sheet().footer), /Мөмкин булмаған өҫтәмәне «Салонда нимә кәрәк» бүлегендә алып ташла/);
    extras().onToggle("seat_1_4");
    update();
    requests.at(-1).resolve(quote(310, { option_catalog: [] }));
    await view.settle();
    assert.deepEqual(extras().selected, []);
    assert.equal(cta().props.disabled, false);
    assert.doesNotMatch(text(sheet().footer), /Мөмкин булмаған өҫтәмә/);
  }));

await checks.test("Битые и отсутствующие цены не открывают выбор опций", () =>
  run("ru", async ({ view, cta, option, update, requests }) => {
    const extras = () => option("TaxiOptions");
    const invalid = [undefined, [{ code: "seat_1_4", price: "0" }],
      [{ code: "seat_1_4", price: -1 }], [{ code: "seat_1_4", price: 1.5 }],
      [{ code: "seat_1_4", price: Number.MAX_SAFE_INTEGER }], [cabin[0], cabin[0]]];
    for (const [index, option_catalog] of invalid.entries()) {
      const request = requests.at(-1);
      request.resolve(quote(300, { option_catalog }));
      await view.settle();
      assert.equal(extras().prices, null);
      assert.equal(extras().canAdd, false);
      assert.equal(cta().props.disabled, false);
      extras().onToggle("seat_1_4");
      update();
      assert.deepEqual(extras().selected, []);
      view.props.to = { ...to, text: `Назначение ${index}` };
      update();
    }
  }));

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
