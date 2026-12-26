import assert from "node:assert/strict";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
import { ROOT, all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";
import { openActiveTrip } from "./active-trip-fixture.mjs";

const t = checker();
const origin = "https://baggage-fare.example.test";
const url = `${origin}/bookings/42/baggage-fare`;
const terms = { version: "1".repeat(64), section_rubles: 350, baggage_rubles: 50, detour_rubles: null, total_rubles: null };
const quote = { ...terms, passenger_accepted: false, driver_accepted: false, can_accept: true };
const receipt = {
  ...terms, version: "2".repeat(64), detour_rubles: 25, total_rubles: 425, agreed_at: "2026-12-20T10:03:00Z", current: true,
};
const offered = { quote, receipt: null };
const signal = new AbortController().signal;

globalThis.indexedDB = new IDBFactory();
const storage = new Map();
globalThis.localStorage = {
  getItem: key => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, value),
  removeItem: key => storage.delete(key),
};
Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
globalThis.location = { href: `${origin}/` };

const calls = [];
let respond = () => Response.json(offered);
let commandRoutes = false;
globalThis.fetch = async (requestUrl, init) => {
  calls.push([String(requestUrl), init]);
  if (!commandRoutes) assert.equal(String(requestUrl), url);
  return respond(new URL(requestUrl).pathname, init);
};

const { outputFiles } = await build({
  stdin: {
    contents: `export * from './src/api/baggageFareAgreement';
      export { getAccountSession, setSession } from './src/api/client';
      export { createBooking, restorePublicBookingInput, bookingCommandOwner, readBookingCommand } from './src/api/bookingCommands';
      export { decideDriverBooking, repeatDriverDecision } from './src/api/bookingDecisions';
      export { readDriverDecisions } from './src/utils/bookingCommandStore';`,
    resolveDir: ROOT,
    loader: "ts",
  },
  bundle: true,
  write: false,
  format: "esm",
  platform: "node",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: origin }) },
});
const api = await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64"));
const token = id => "synthetic." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".signature";
const createdAt = "2026-12-01T10:00:00Z";
await api.setSession(token(7), "synthetic-7");
let owner = api.getAccountSession();
assert.equal(owner?.userId, 7);

await t.test("Доплата читается приватно, а согласие отправляет только принятую версию", async () => {
  assert.deepEqual(await api.readBaggageFareAgreement(42, owner, signal), offered);
  const [, get] = calls[0];
  assert.equal(get.cache, "no-store");
  assert.equal(get.method, "GET");
  assert.equal(get.headers.Authorization, `Bearer ${token(7)}`);
  assert.equal(get.body, undefined);

  const accepted = { quote: { ...quote, passenger_accepted: true, can_accept: false }, receipt: null };
  respond = () => Response.json(accepted);
  assert.deepEqual(await api.acceptBaggageFareAgreement(42, owner, signal, terms.version), accepted);
  const [, post] = calls[1];
  assert.equal(post.cache, "no-store");
  assert.equal(post.method, "POST");
  assert.equal(post.body, JSON.stringify({ version: terms.version }));

  const agreed = { quote: null, receipt };
  respond = () => Response.json(agreed);
  assert.deepEqual(await api.acceptBaggageFareAgreement(42, owner, signal, receipt.version), agreed);
  await assert.rejects(api.acceptBaggageFareAgreement(42, owner, signal, "3".repeat(64)), /acknowledgement/);
});

await t.test("Доплата отклоняет неполные условия, неверный итог и квитанцию без фиксированной суммы", async () => {
  const invalidQuotes = [
    { ...quote, section_rubles: 0 },
    { ...quote, baggage_rubles: 0 },
    { ...quote, baggage_rubles: 0.5 },
    { ...quote, baggage_rubles: Number.MAX_SAFE_INTEGER + 1 },
    { ...quote, detour_rubles: -1, total_rubles: 399 },
    { ...quote, detour_rubles: 25, total_rubles: null },
    { ...quote, total_rubles: 400 },
    { ...quote, detour_rubles: 0, total_rubles: 401 },
    { ...quote, driver_accepted: 0 },
  ];
  const invalidResponses = [
    { quote },
    { ...offered, receipt: { ...receipt, detour_rubles: null, total_rubles: null } },
    { ...offered, receipt: { ...receipt, agreed_at: "" } },
    ...invalidQuotes.map(invalid => ({ ...offered, quote: invalid })),
  ];
  for (const response of invalidResponses) {
    respond = () => Response.json(response);
    await assert.rejects(api.readBaggageFareAgreement(42, owner, signal), /Invalid baggage fare agreement response/);
  }

  respond = () => Response.json({ quote: { ...quote, detour_rubles: 0, total_rubles: 400 }, receipt: null });
  assert.equal((await api.readBaggageFareAgreement(42, owner, signal)).quote.total_rubles, 400);
  assert.equal(api.isBaggageFareReceipt({ ...receipt, current: false }), true);
  const count = calls.length;
  await assert.rejects(api.readBaggageFareAgreement(0, owner, signal), /Invalid baggage fare agreement request/);
  await assert.rejects(api.acceptBaggageFareAgreement(42, owner, signal, " "), /Invalid baggage fare agreement request/);
  assert.equal(calls.length, count);
});

await t.test("Ошибка сети и 401 оставляют одну попытку согласия", async () => {
  for (const [status, next] of [
    [0, () => { throw new TypeError("response lost"); }],
    [401, () => new Response("unauthorized", { status: 401 })],
  ]) {
    respond = next;
    const count = calls.length;
    await assert.rejects(api.acceptBaggageFareAgreement(42, owner, signal, quote.version), { status });
    assert.equal(calls.length, count + 1);
    assert.equal(calls[count][1].method, "POST");
  }
});

await t.test("Смена владельца блокирует ответ уже отправленной команды и новые запросы со старой сессией", async () => {
  const started = Promise.withResolvers();
  const response = Promise.withResolvers();
  respond = () => {
    started.resolve();
    return response.promise;
  };
  const pending = api.acceptBaggageFareAgreement(42, owner, signal, receipt.version);
  await Promise.race([started.promise, pending.then(() => assert.fail("POST completed before the response"))]);
  await api.setSession(token(8), "synthetic-8");
  response.resolve(Response.json({ quote: null, receipt }));
  await assert.rejects(pending);

  const count = calls.length;
  await assert.rejects(api.readBaggageFareAgreement(42, owner, signal), { name: "AbortError" });
  await assert.rejects(api.acceptBaggageFareAgreement(42, owner, signal, receipt.version), { name: "AbortError" });
  assert.equal(calls.length, count);
  await api.setSession(token(7), "synthetic-7");
  owner = api.getAccountSession();
});

await t.test("Подача с доплатой проверяет capability и после потери ответа повторяет тот же ключ и тело", async () => {
  const input = {
    ride_id: 9, seats: 2, traveler_count: 2, baggage_seats: 0, large_baggage: true, baggage_surcharge_rubles: 50,
    baggage_fare_accepted: true, pickup_stop: "Уфа", dropoff_stop: "Дюртюли", expected_price: 175,
    expected_terms_version: 3, expected_booking_mode: "manual",
  };
  const commandOwner = api.bookingCommandOwner({ id: owner.userId, created_at: createdAt }, owner.generation);
  const route = [input.pickup_stop, input.dropoff_stop];
  const row = { id: 42, ride_id: input.ride_id, passenger_id: owner.userId, status: "pending", baggage_surcharge_requested: true };
  const postPath = "/bookings/with-baggage-surcharge/commands/v1";
  const posts = [];
  let supported = false;
  commandRoutes = true;
  respond = (path, init) => {
    if (path === "/bookings/capabilities") return Response.json({ baggage_surcharge: supported });
    assert.equal(path, postPath);
    posts.push({ key: init.headers["Idempotency-Key"], body: init.body });
    if (posts.length === 1) throw new TypeError("response lost");
    return Response.json(row);
  };
  try {
    await assert.rejects(api.createBooking(input, signal, commandOwner), { kind: "unsupported" });
    assert.equal(posts.length, 0);
    supported = true;
    await assert.rejects(api.createBooking(input, signal, commandOwner, undefined, false, undefined, route), { kind: "unknown" });
    const pending = await api.readBookingCommand(commandOwner, input.ride_id);
    assert.equal(pending.withBaggageSurcharge, true);
    const restored = await api.restorePublicBookingInput(pending);
    assert.equal(restored.baggage_surcharge_rubles, 50);
    await assert.rejects(api.createBooking({ ...restored, baggage_surcharge_rubles: 51 }, signal, commandOwner, pending, true),
      { kind: "changed" });
    assert.equal(posts.length, 1);
    assert.deepEqual(await api.createBooking(restored, signal, commandOwner, pending, true), row);
    assert.deepEqual(posts[0], posts[1]);
    assert.deepEqual(JSON.parse(posts[1].body), input);
  } finally {
    commandRoutes = false;
  }
});

await t.test("Подтверждение вместимости проверяет capability и восстанавливает исходную версию", async () => {
  const commandOwner = api.bookingCommandOwner({ id: owner.userId, created_at: createdAt }, owner.generation);
  const row = { id: 42, ride_id: 9, passenger_id: 8, status: "confirmed", baggage_surcharge_requested: true };
  const postPath = "/bookings/42/commands/v1/confirm-baggage-surcharge";
  const posts = [];
  let supported = false;
  commandRoutes = true;
  respond = (path, init) => {
    if (path === "/bookings/capabilities") return Response.json({ baggage_surcharge: supported });
    assert.equal(path, postPath);
    posts.push({ key: init.headers["Idempotency-Key"], body: init.body });
    if (posts.length === 1) throw new TypeError("response lost");
    return Response.json(row);
  };
  try {
    const confirm = () => api.decideDriverBooking(commandOwner, 42, "confirm_baggage_surcharge", signal, terms.version);
    await assert.rejects(confirm(), { kind: "unsupported" });
    assert.equal(posts.length, 0);
    supported = true;
    await assert.rejects(confirm(), { kind: "pending" });
    const [pending] = await api.readDriverDecisions(commandOwner);
    assert.equal(pending.termsKey, terms.version);
    assert.equal(pending.state, "unknown");
    assert.equal((await api.repeatDriverDecision(commandOwner, pending, signal)).booking.status, "confirmed");
    assert.deepEqual(posts[0], posts[1]);
    assert.deepEqual(JSON.parse(posts[1].body), { version: terms.version, capacity_confirmed: true });
  } finally {
    commandRoutes = false;
  }
});

function baggageFareScreen(ui, language) {
  globalThis.__baggageFareUi = ui;
  return bundleComponent("src/components/BaggageFareAgreement.tsx", {
    exportName: "BaggageFareAgreement",
    mocks: {
      "/i18n/lang": langMock(language),
      "/api/client": `export const isAccountSession = owner => owner === globalThis.__baggageFareUi.owner ||
        (owner.generation === globalThis.__baggageFareUi.owner.generation && owner.userId === globalThis.__baggageFareUi.owner.userId);`,
      "/api/baggageFareAgreement": `export const readBaggageFareAgreement = async () => globalThis.__baggageFareUi.result;
        export const acceptBaggageFareAgreement = (...args) => globalThis.__baggageFareUi.accept(...args);`,
    },
    real: ["/utils/format"],
  });
}

await t.test("Водитель видит условие и ждёт согласия пассажира, затем подтверждает точную версию", async () => {
  const ui = { owner, result: offered, capacity: [], accept: () => assert.fail("Use the driver decision command") };
  const Screen = await baggageFareScreen(ui, "ba");
  const mounted = mount(Screen, { bookingId: 42, owner, role: "driver", phase: "pending",
    onConfirmCapacity: async version => ui.capacity.push(version) });
  try {
    mounted.render();
    await mounted.settle();
    const label = "Багаж һыя. Заявканы раҫлау";
    assert.equal(button(mounted.tree, label).props.disabled, true);
    assert.match(text(mounted.tree), /Юлсының ризалығын көтәбеҙ/);
    ui.result = { ...offered, quote: { ...quote, passenger_accepted: true, can_accept: false } };
    button(mounted.tree, "Хаҡты яңыртыу").props.onClick();
    await mounted.settle();
    const confirm = button(mounted.tree, label);
    assert.equal(confirm.props.disabled, false);
    confirm.props.onClick();
    confirm.props.onClick();
    await mounted.settle();
    assert.deepEqual(ui.capacity, [terms.version]);
  } finally {
    mounted.unmount();
  }
});

await t.test("После фиксации доли заезда пассажир соглашается с новой версией, старая кнопка не отправляет согласие", async () => {
  const ui = { owner, result: offered, versions: [], accept: async (_id, _owner, _signal, version) => {
    ui.versions.push(version);
    return { quote: null, receipt };
  } };
  const Screen = await baggageFareScreen(ui, "ru");
  const mounted = mount(Screen, { bookingId: 42, owner, role: "passenger", phase: "confirmed" });
  try {
    mounted.render();
    await mounted.settle();
    const label = "Согласиться с итогом";
    const previous = button(mounted.tree, "Подтвердить известные суммы").props.onClick;
    ui.result = { quote: { ...quote, version: receipt.version, total_rubles: receipt.total_rubles,
      detour_rubles: receipt.detour_rubles }, receipt: null };
    button(mounted.tree, "Обновить стоимость").props.onClick();
    previous();
    await mounted.settle();
    previous();
    assert.deepEqual(ui.versions, []);
    button(mounted.tree, label).props.onClick();
    await mounted.settle();
    assert.deepEqual(ui.versions, [receipt.version]);
    assert.equal(button(mounted.tree, label), undefined);
  } finally {
    mounted.unmount();
  }
});

await t.test("Пассажир видит стоимость с багажом и повторно соглашается после изменения суммы", async () => {
  const sent = [];
  globalThis.__baggageFareForm = sent;
  globalThis.__baggageFareCapabilities = [new Error("lost response"), false, true];
  const Sheet = await bundleComponent("src/components/RideSheet.tsx", {
    real: ["/utils/pickupStops", "/featureRules", "/utils/bookingComposition", "/utils/bookingCommandLabels"],
    mocks: {
      "/i18n/lang": langMock("ru"),
      "/api/client": 'export class ApiError extends Error {}; export const getSessionGeneration = () => "baggage";',
      "/api/baggageFareAgreement": `export const MAX_BAGGAGE_SURCHARGE_RUBLES = 100000;
        export const readBaggageSurchargeCapability = async () => {
          const result = globalThis.__baggageFareCapabilities.shift();
          if (result instanceof Error) throw result;
          return result;
        };`,
      "/api/bookingCommands": `export class BookingCommandProblem extends Error {};
        export const CHILD_RESTRAINT_BOOKING_UNAVAILABLE = "child_restraint_booking_unavailable";
        export const fetchChildRestraintCapability = async () => ({ enabled: false, driver: false });
        export const bookingCommandOwner = () => ({ userId: 7, generation: "baggage" });
        export const readBookingCommand = async () => undefined;
        export const reconcileBookingCommand = async () => undefined;
        export const restorePublicBookingInput = async () => undefined;
        export const restoreRoadwayBookingInput = async () => undefined;
        export const createRoadwayBooking = async () => { throw new Error("Unexpected roadway booking"); };
        export const createBooking = async input => {
          globalThis.__baggageFareForm.push(input);
          return { id: 77, status: "pending" };
        };`,
      "/useSheetExit": "export const useSheetExit = () => ({ leaving: false, portal: node => node, close() {} });",
      "/useRideBookingMode": `export const isBookingTimingValid = () => true;
        export const useRideBookingMode = () => ({ mode: "manual", readMode: () => "manual" });`,
      "react-router-dom": "export const useNavigate = () => () => {};",
      "/api/roadwayPin": "export const readRoadwayCapability = async () => false;",
      "/features": "export const useFeatures = () => ({ rides: true, ready: true }); export const getFeatures = useFeatures;",
      "/AuthProvider": "export const useAuth = () => ({ isAuthed: true, user: {id: 7} });",
      "/OwnBookingsProvider": "export const useOwnBooking = () => null; export const useRefreshOwnBookings = () => () => {};",
      "/utils/format": "export const formatWhen = () => ''; export const priceLabel = String; export const rideshareFareLabel = String; export const payMethodLabel = String; export const pluralRu = (_n,_a,b) => b;",
    },
  });
  const ride = {
    id: 42, driver_id: 8, from_city: "Уфа", to_city: "Дюртюли", waypoints: "", terms_version: 3,
    seats_left: 3, price: 175, category: "regular", direct_booking_policy_v52: true, traveler_count_available: true,
  };
  const view = mount(Sheet, { ride, onClose() {}, initialSeats: 2, initialGuestOptions: { largeBaggage: true } });
  const control = label => all(all(view.tree).find(node => node.type === "label" && text(node).includes(label)))
    .find(node => node.type === "input");
  const amount = value => control("Доплата за багаж, ₽").props.onChange({ currentTarget: { value } });
  const consent = () => control("Согласен с показанной суммой").props.onChange({ currentTarget: { checked: true } });
  const action = () => button(view.tree, "Отправить заявку");
  try {
    view.render();
    await view.settle();
    assert.match(text(view.tree), /Не удалось проверить доступность доплаты/);
    button(view.tree, "Повторить").props.onClick();
    await view.settle();
    assert.doesNotMatch(text(view.tree), /Предложить доплату за багаж|Не удалось проверить доступность доплаты/);
    control("Крупный багаж").props.onChange({ target: { checked: false } });
    await view.settle();
    control("Крупный багаж").props.onChange({ target: { checked: true } });
    await view.settle();
    control("Сумма, ₽ (необязательно)").props.onChange({ currentTarget: { value: "600" } });
    control("Предложить доплату за багаж").props.onChange({ currentTarget: { checked: true } });
    await view.settle();
    amount("50");
    await view.settle();
    assert.equal(action().props.disabled, true);
    assert.deepEqual(all(view.tree).find(node => node.type === "BaggageFareRows").props.fare, {
      section_rubles: 350, baggage_rubles: 50, detour_rubles: 0, total_rubles: 400,
    });
    consent();
    await view.settle();
    assert.equal(action().props.disabled, false);
    const previous = action().props.onClick;
    amount("60");
    await view.settle();
    assert.equal(action().props.disabled, true);
    await previous();
    assert.equal(sent.length, 0);
    consent();
    await view.settle();
    await action().props.onClick();
    assert.equal(sent.length, 1);
    assert.deepEqual([sent[0].traveler_count, sent[0].baggage_seats, sent[0].baggage_surcharge_rubles], [2, 0, 60]);
    assert.equal(sent[0].baggage_fare_accepted, true);
    assert.equal(Object.hasOwn(sent[0], "pay_amount"), false);
  } finally {
    view.unmount();
  }
});

await t.test("В поездке с доплатой обычную сумму видно в записи, а меняется только способ оплаты", async () => {
  const { h, at } = await openActiveTrip({ details: { baggage_surcharge_requested: true, route_detour: false, pay_amount: 500 } });
  const card = () => all(h.tree).find(node => node.props?.className === "act-card" &&
    all(node).some(control => control.props?.className === "seg active-trip-pay-methods"));
  const baggageKey = () => all(h.tree).find(node => node.type === "BaggageFareAgreement").key;
  try {
    assert.match(text(h.tree), /Запись об оплате/);
    assert.match(text(card()), /Запись об оплате/);
    assert.equal(all(card()).some(node => node.type === "input"), false);
    const initialKey = baggageKey();
    const priorReads = at.gets.filter(path => path === "/bookings/42/details").length;
    await button(card(), "Проверить запись").props.onClick();
    await h.settle();
    assert.equal(at.gets.filter(path => path === "/bookings/42/details").length, priorReads + 1);
    assert.deepEqual(at.posts, []);

    at.post = async (path, body) => {
      at.posts.push([path, JSON.parse(JSON.stringify(body))]);
      at.details.pay_method = body.pay_method;
      return { ok: true, pay_method: at.details.pay_method, pay_amount: at.details.pay_amount };
    };
    button(card(), "Перевод по СБП").props.onClick();
    await h.settle();
    await button(card(), "Сохранить запись").props.onClick();
    await h.settle();
    assert.deepEqual(at.posts, [["/bookings/42/pay-agreement", { pay_method: "sbp" }]]);
    assert.equal(at.details.pay_amount, 500);
    assert.notEqual(baggageKey(), initialKey);
  } finally {
    h.unmount();
  }
});

await t.test("Действующая квитанция позволяет обновить итог, завершённая показывается без действия", async () => {
  const ui = { owner, result: { quote: null, receipt } };
  const Screen = await baggageFareScreen(ui, "ru");
  const mounted = mount(Screen, { bookingId: 42, owner, role: "passenger", phase: "confirmed" });
  const renderedReceipt = tree => {
    const card = all(tree).find(node => typeof node.type === "function" && node.props.receipt);
    return card?.type(card.props);
  };
  try {
    mounted.render();
    await mounted.settle();
    const refresh = button(renderedReceipt(mounted.tree), "Обновить стоимость");
    assert.ok(refresh);
    const updated = { ...quote, version: "4".repeat(64), detour_rubles: 26, total_rubles: 426 };
    ui.result = { quote: updated, receipt: { ...receipt, current: false } };
    refresh.props.onClick();
    await mounted.settle();
    assert.ok(button(mounted.tree, "Согласиться с итогом"));
  } finally {
    mounted.unmount();
  }

  ui.result = { quote: null, receipt: { ...receipt, current: false } };
  const history = mount(Screen, { bookingId: 42, owner, role: "passenger", phase: "history" });
  try {
    history.render();
    await history.settle();
    assert.equal(button(renderedReceipt(history.tree), "Обновить стоимость"), undefined);
  } finally {
    history.unmount();
  }
});

t.done();
