import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();

class TestApiError extends Error {
  constructor(status) {
    super("Синтетический ответ");
    this.status = status;
  }
}

function pending() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { resolve, reject, promise };
}

await checks.test("Пульс и жалобы заново читаются без HTTP-кеша", async () => {
  const requests = [];
  globalThis.pulseGetRequests = requests;
  try {
    const signal = new AbortController().signal;
    const mocks = { "./client": [
      'export const API_BASE = "http://127.0.0.1:9";',
      "export const apiGet = (...args) => globalThis.pulseGetRequests.push(args);",
      "export const apiCommand = () => {}, apiPost = () => {}, apiDelete = () => {};",
      "export const getSessionGeneration = () => '', getToken = () => null, isOwnApiUrl = () => false;",
    ].join("\n") };
    const pulse = await bundleComponent("src/api/admin.ts", { mocks, exportName: "fetchTaxiPulse" });
    const complaints = await bundleComponent("src/api/admin.ts", { mocks, exportName: "fetchPriceComplaints" });
    pulse(signal);
    complaints(50, signal);
    complaints(100, signal);
    assert.deepEqual(requests, [
      ["/admin/taxi/pulse", { signal, cache: "no-store" }],
      ["/admin/price-complaints?limit=50", { signal, cache: "no-store" }],
      ["/admin/price-complaints?limit=100", { signal, cache: "no-store" }],
    ]);
  } finally {
    delete globalThis.pulseGetRequests;
  }
});

async function withPulse(language, check) {
  const pendingReads = { pulse: [], complaints: [] };
  const intervals = new Set();
  const timeouts = new Set();
  const schedule = (timers) => (fn) => {
    timers.add(fn);
    return fn;
  };
  const timerNames = ["setInterval", "clearInterval", "setTimeout", "clearTimeout"];
  const originalTimers = timerNames.map((name) => globalThis[name]);
  const fixture = {
    generation: "pulse-a",
    ApiError: TestApiError,
    pendingReads,
    poll() {
      for (const run of intervals) run();
    },
    expireReads() {
      for (const run of [...timeouts]) {
        timeouts.delete(run);
        run();
      }
    },
    read(section, signal) {
      const result = { ...pending(), signal };
      pendingReads[section].push(result);
      return result.promise;
    },
  };
  globalThis.pulseFixture = fixture;
  let view;
  try {
    const Screen = await bundleComponent("src/screens/AdminTaxiPulseScreen.tsx", {
      mocks: {
        "/api/admin": [
          'export const fetchTaxiPulse = (signal) => globalThis.pulseFixture.read("pulse", signal);',
          'export const fetchPriceComplaints = (limit, signal) => globalThis.pulseFixture.read("complaints", signal);',
        ].join("\n"),
        "/api/client": [
          "export const getSessionGeneration = () => globalThis.pulseFixture.generation;",
          "export const ApiError = globalThis.pulseFixture.ApiError;",
        ].join("\n"),
        "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
        "/i18n/lang": langMock(language),
      },
    });
    [globalThis.setInterval, globalThis.clearInterval, globalThis.setTimeout, globalThis.clearTimeout] =
      [schedule(intervals), (fn) => intervals.delete(fn), schedule(timeouts), (fn) => timeouts.delete(fn)];
    view = mount(Screen);
    await view.settle();
    if (typeof view.tree.type === "function") {
      const { type, props } = view.tree;
      view.unmount();
      view = mount(type, props);
      await view.settle();
    }
    await check(view, fixture, { intervals, timeouts });
  } finally {
    view?.unmount();
    timerNames.forEach((name, index) => { globalThis[name] = originalTimers[index]; });
    delete globalThis.pulseFixture;
  }
}

const pulseSample = (city) => ({
  drivers_online: 1, orders_active: 2, orders_today: 3, done_today: 4, cancelled_today: 0,
  no_show_today: 0, gps_suspects_today: 0, contact_then_cancel_today: 0,
  avg_search_sec_today: null, by_city: [{ city, online: 1, active: 2 }],
});

for (const language of ["ru", "ba"]) {
  await checks.test("Пульс разделяет сбой жалоб и сводку (" + language + ")", () =>
    withPulse(language, async (view, fixture) => {
      const { pulse, complaints } = fixture.pendingReads;
      pulse[0].resolve(pulseSample("Тестовый город А"));
      complaints[0].reject(new Error("Синтетический разрыв связи"));
      await view.settle();
      assert.match(text(view.tree), /Тестовый город А/);
      assert.equal(ofType(view.tree, "time").length, 1);
      const fault = ofType(view.tree, "ListedError")[0];
      assert.match(fault.props.message, language === "ru" ? /жалоб/ : /зар/iu);
      assert.doesNotMatch(text(view.tree), /Жалоб нет|Зарҙар юҡ/);
      fault.props.onRetry();
      await view.settle();
      assert.equal(pulse.length, 1);
      complaints[1].resolve({ items: [] });
      await view.settle();
      assert.match(text(view.tree), language === "ru" ? /Жалоб нет/ : /Зарҙар юҡ/);
      assert.equal(ofType(view.tree, "ListedError").length, 0);
    }));
}

await checks.test("Пульс сохраняет время последнего успеха после сбоя, затем восстанавливается", () =>
  withPulse("ru", async (view, fixture) => {
    const { pulse, complaints } = fixture.pendingReads;
    pulse[0].resolve(pulseSample("Последний известный город"));
    complaints[0].resolve({ items: [] });
    await view.settle();
    const firstTime = ofType(view.tree, "time")[0].props.dateTime;
    fixture.poll();
    pulse[1].reject(new Error("Синтетический разрыв связи"));
    complaints[1].resolve({ items: [] });
    await view.settle();
    assert.match(text(view.tree), /Последний известный город/);
    assert.equal(ofType(view.tree, "time")[0].props.dateTime, firstTime);
    const fault = ofType(view.tree, "ListedError")[0];
    assert.match(fault.props.message, /Показаны последние данные/);
    fault.props.onRetry();
    await view.settle();
    assert.match(text(view.tree), /Показаны последние данные/);
    assert.equal(ofType(view.tree, "ListedError").length, 0);
    pulse[2].resolve(pulseSample("Свежий тестовый город"));
    await view.settle();
    assert.match(text(view.tree), /Свежий тестовый город/);
    assert.doesNotMatch(text(view.tree), /Последний известный город/);
    assert.equal(ofType(view.tree, "ListedError").length, 0);
  }));

await checks.test("Пульс игнорирует ответы после дедлайна и смены сессии", () =>
  withPulse("ru", async (view, fixture, timers) => {
    const { pulse, complaints } = fixture.pendingReads;
    complaints[0].resolve({ items: [] });
    await view.settle();
    fixture.expireReads();
    await view.settle();
    assert.ok(pulse[0].signal.aborted);
    const fault = ofType(view.tree, "ListedError")[0];
    assert.match(fault.props.message, /сводку/);
    fault.props.onRetry();
    pulse[1].resolve(pulseSample("Город свежего запроса"));
    pulse[0].resolve(pulseSample("Город просроченного запроса"));
    await view.settle();
    assert.doesNotMatch(text(view.tree), /Город просроченного запроса/);
    assert.match(text(view.tree), /Город свежего запроса/);
    fixture.poll();
    await view.settle();
    fixture.generation = "pulse-b";
    pulse.at(-1).resolve(pulseSample("Чужой сеанс"));
    await view.settle();
    assert.doesNotMatch(text(view.tree), /Чужой сеанс/);
    view.unmount();
    assert.ok(complaints.at(-1).signal.aborted);
    assert.equal(timers.intervals.size + timers.timeouts.size, 0);
  }));

await checks.test("Пульс скрывает свой сохранённый ответ после отказа в доступе", () =>
  withPulse("ru", async (view, fixture) => {
    const { pulse, complaints } = fixture.pendingReads;
    pulse[0].resolve(pulseSample("Данные до отзыва доступа"));
    complaints[0].resolve({ items: [] });
    await view.settle();
    fixture.poll();
    pulse[1].reject(new TestApiError(403));
    await view.settle();
    assert.doesNotMatch(text(view.tree), /Данные до отзыва доступа/);
    assert.match(text(view.tree), /Жалоб нет/);
    assert.equal(ofType(view.tree, "time").length, 0);
    assert.match(ofType(view.tree, "ListedError")[0].props.message, /Доступ к сводке ограничен/);
    complaints[1].reject(new TestApiError(401));
    await view.settle();
    assert.doesNotMatch(text(view.tree), /Жалоб нет/);
    assert.match(ofType(view.tree, "ListedError")[1].props.message, /Доступ к списку жалоб ограничен/);
  }));

await checks.test("Пульс перестаёт показывать данные, когда заголовки или тело ответа зависли", () =>
  withPulse("ru", async (view, fixture) => {
    const { pulse, complaints } = fixture.pendingReads;
    pulse[0].resolve(pulseSample("Старый тестовый город"));
    complaints[0].resolve({ items: [] });
    await view.settle();
    fixture.poll();
    fixture.expireReads();
    pulse[1].reject(new TestApiError(403));
    await view.settle();
    assert.doesNotMatch(text(view.tree), /Старый тестовый город|Жалоб нет/);
    assert.equal(ofType(view.tree, "time").length, 0);
    assert.equal(ofType(view.tree, "ListedError").length, 2);
  }));

await checks.test("Неполный ответ сводки или жалоб не выглядит как успешное чтение", () =>
  withPulse("ru", async (view, fixture) => {
    fixture.pendingReads.pulse[0].resolve({});
    fixture.pendingReads.complaints[0].resolve({});
    await view.settle();
    assert.equal(ofType(view.tree, "ListedError").length, 2);
    assert.equal(ofType(view.tree, "time").length, 0);
    assert.doesNotMatch(text(view.tree), /Жалоб нет/);
  }));

await checks.test("Повреждённая строка из одного ответа не гасит соседнюю секцию", () =>
  withPulse("ru", async (view, fixture) => {
    const { pulse, complaints } = fixture.pendingReads;
    const report = { id: 1, price: 30, reason: "other", comment: "Тестовая жалоба", breakdown: {} };
    pulse[0].resolve({ ...pulseSample("Город"), by_city: [null] });
    complaints[0].resolve({ items: [report] });
    await view.settle();
    assert.match(ofType(view.tree, "ListedError")[0].props.message, /загрузить сводку/);
    assert.ok(all(view.tree).some((node) => node.props?.c === report));
    fixture.poll();
    pulse[1].resolve(pulseSample("Доступный город"));
    complaints[1].resolve({ items: [null] });
    await view.settle();
    assert.match(text(view.tree), /Доступный город/);
    assert.match(ofType(view.tree, "ListedError")[0].props.message, /обновить жалобы/);
  }));

await checks.test("Последний пустой список жалоб помечен устаревшим при сбое обновления", () =>
  withPulse("ru", async (view, fixture) => {
    const { pulse, complaints } = fixture.pendingReads;
    pulse[0].resolve(pulseSample("Доступный город"));
    complaints[0].resolve({ items: [] });
    await view.settle();
    fixture.poll();
    pulse[1].resolve(pulseSample("Свежий город"));
    complaints[1].reject(new Error("Синтетический разрыв связи"));
    await view.settle();
    assert.match(ofType(view.tree, "ListedError")[0].props.message, /Показан последний список/);
    assert.match(text(view.tree), /Жалоб нет/);
  }));

async function withCard(language, breakdown, detailed, check) {
  const PriceComplaintCard = await bundleComponent("src/screens/AdminTaxiPulseScreen.tsx", {
    exportName: "PriceComplaintCard",
    mocks: { "/i18n/lang": langMock(language) },
  });
  const c = {
    id: 42, kind: "courier", order_id: 17, price: 450,
    reason: "other", comment: "Синтетическая жалоба", handled: true, breakdown,
  };
  const view = mount(PriceComplaintCard, { c, detailed });
  try {
    await view.settle();
    check(text(view.tree));
  } finally {
    view.unmount();
  }
}

await checks.test("Краткая карточка сохраняет отрицательные и положительные строки расчёта", () =>
  withCard("ru", {
    ride_price: 300, discount: -25.5, legacy: "-15.25", zero: 0, blank: " ",
    boolean: true, infinite: Infinity, nested: { value: 10 }, list: [5], not_a_number: Number.NaN,
  }, false, (card) => {
    assert.match(card, /ride_price: 300 · discount: -25\.5 · legacy: -15\.25/);
    assert.doesNotMatch(card, /zero:|blank:|boolean:|infinite:|nested:|list:|not_a_number:/);
    assert.doesNotMatch(card, /Разобрано|Доставка|#17/);
  }));

await checks.test("Подробная карточка разбирает сохранённый JSON и сохраняет свой контекст", () =>
  withCard("ba", '{"ride_price":300,"discount":-30,"legacy":"25.5","boolean":true,"infinite":"Infinity"}',
    true, (card) => {
      assert.match(card, /ride_price: 300 · discount: -30 · legacy: 25\.5/);
      assert.match(card, /Ҡаралған/);
      assert.match(card, /Илтеү.*#17/);
      assert.doesNotMatch(card, /boolean:|infinite:/);
    }));

for (const [name, invalid] of [
  ["повреждённый JSON", '{"unparsed_marker":123'],
  ["JSON-массив", '[123,456]'],
  ["JSON-примитив", '"unparsed_marker"'],
]) {
  await checks.test("Карточка скрывает " + name + " и сохраняет сумму жалобы", () =>
    withCard("ru", invalid, true, (card) => {
      assert.match(card, /450 ₽/);
      assert.match(card, /Синтетическая жалоба/);
      assert.doesNotMatch(card, /unparsed_marker|0: 123|1: 456/);
    }));
}

checks.done();
