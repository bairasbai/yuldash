import assert from "node:assert/strict";
import { bookingCommandStub } from "./booking-command-stub.mjs";
import { all, bundleComponent, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
const h = globalThis.__multi = { generation: "a", sent: [], routes: [], own: null, refreshed: 0 };
const ride = { id: 7, driver_id: 8, from_city: "Баймак", to_city: "Уфа", waypoints: "", depart_at: "2030-01-02T10:00:00Z", seats_left: 3, price: 500, driver_name: "Тест", category: "regular" };
for (const lang of ["ru", "ba"]) {
  const Sheet = await bundleComponent("src/components/RideSheet.tsx", {
    real: ["/utils/pickupStops", "/utils/childRestraint", "/utils/bookingCommandLabels", "/featureRules", "/useRideBookingMode"], mocks: {
    "/i18n/lang": langMock(lang),
    "/api/client": `export class ApiError extends Error { constructor(status,message){super(message);this.status=status;} } export const getSessionGeneration=()=>globalThis.__multi.generation; globalThis.__multi.ApiError=ApiError;`,
    "/api/rides": "export const fetchRide = (...args) => globalThis.__multi.readRide?.(...args);",
    "/useSheetExit": `export const useSheetExit=()=>({leaving:false,portal:n=>n,close:()=>{}});`,
    "react-router-dom": `export const useNavigate=()=> (...args)=>globalThis.__multi.routes.push(args);`,
    "/features": `export const useFeatures=()=>({rides:true,parcels:true,ready:true}),getFeatures=()=>({rides:true,parcels:true,ready:true});`,
    "/AuthProvider": `export const useAuth=()=>({isAuthed:true,user:globalThis.__multi.roadwayEnabled ? {id:4} : undefined});`,
    "/OwnBookingsProvider": `export const useOwnBooking=()=>globalThis.__multi.own,useRefreshOwnBookings=()=>()=>{globalThis.__multi.refreshed++;};`,
    "/utils/format": `export const formatWhen=()=>'',priceLabel=String,rideshareFareLabel=String,payMethodLabel=v=>v,pluralRu=(n,a,b,c)=>[a,b,c][n%10===1&&n%100!==11?0:n%10>=2&&n%10<=4&&(n%100<10||n%100>=20)?1:2];`,
    "/api/bookingCommands": bookingCommandStub(`export const createBooking=(body,signal,_owner,command,retry,onPrepared)=>{
      const state=globalThis.__multi;
      state.sent.push({body,signal,command,retry});
      return state.send?.({body,onPrepared,BookingCommandProblem})??Promise.resolve({id:55});
    };`, {
      owner: '(user, generation) => user ? { userId: user.id, generation, namespace: "synthetic" } : null',
      roadway: "async body => { globalThis.__multi.roadwaySent.push(body); return { id: 56, status: 'pending' }; }",
      readChildRestraint: "async () => ({ enabled: globalThis.__multi.restraintEnabled, driver: globalThis.__multi.restraintEnabled })",
    }),
    "/api/roadwayPin": "export const readRoadwayCapability=async()=>globalThis.__multi.roadwayEnabled;",
  } });
  const reset = () => {
    h.generation = "a"; h.sent = []; h.routes = []; h.own = null; h.send = undefined;
    h.readRide = undefined; h.refreshed = 0; h.roadwayEnabled = false; h.roadwaySent = []; h.restraintEnabled = false;
  };
  const selector = s => all(s.tree).find(n => n.type === "select");
  const cta = s => all(s.tree).find(n => n.type === "button" && n.props.className?.includes("sheet__cta"));
  const minorToggle = s => all(s.tree).find(n => n.type === "input" && /младше 18|18-ҙән кесе/.test(n.props["aria-label"] ?? ""));
  const minorConsent = s => all(s.tree).find(n => n.type === "label" &&
    /Взрослый едет вместе с подростком|Оло кеше үҫмер менән бергә бара/.test(text(n)))?.props.children[1];
  const fillAdult = s => {
    all(s.tree).find(n => n.props.autoComplete === "name").props.onChange({ target: { value: "Алия" } });
    all(s.tree).find(n => n.props.autoComplete === "tel").props.onChange({ target: { value: "+79990000000" } });
  };
  await t.test(`${lang}: подростку нужны согласие и два места, потерянный ответ повторяет исходную команду`, async () => {
    reset();
    const command = { state: "unknown", key: "minor-command", rideId: ride.id };
    h.send = ({ body, onPrepared, BookingCommandProblem }) => {
      onPrepared(command.key, body);
      return Promise.reject(new BookingCommandProblem("unknown", command));
    };
    const s = mount(Sheet, { ride, onClose() {} });
    s.render();
    minorToggle(s).props.onChange({ target: { checked: true } }); await s.settle();
    fillAdult(s); await s.settle();
    assert.equal(minorConsent(s).props.checked, false);
    minorConsent(s).props.onChange({ currentTarget: { checked: true } }); await s.settle();
    assert.equal(cta(s).props.disabled, true);
    await cta(s).props.onClick(); assert.equal(h.sent.length, 0);
    selector(s).props.onChange({ target: { value: "2" } }); await s.settle();
    minorToggle(s).props.onChange({ target: { checked: false } }); await s.settle();
    minorToggle(s).props.onChange({ target: { checked: true } }); await s.settle();
    fillAdult(s); await s.settle();
    assert.equal(minorConsent(s).props.checked, false);
    await cta(s).props.onClick(); assert.equal(h.sent.length, 0);
    minorConsent(s).props.onChange({ currentTarget: { checked: true } }); await s.settle();
    assert.equal(cta(s).props.disabled, false);
    await cta(s).props.onClick(); await s.settle();
    assert.equal(h.sent[0].body.minor_accompanied, true);
    assert.equal(h.sent[0].body.minor_passenger, true);
    assert.equal(h.sent[0].body.seats, 2);
    s.props = { ...s.props, ride: { ...ride, seats_left: 1, no_minors: true } };
    s.render(); await s.settle();
    assert.equal(cta(s).props.disabled, false);
    h.send = undefined;
    await cta(s).props.onClick();
    assert.equal(h.sent[1].retry, true);
    assert.equal(h.sent[1].command.key, command.key);
    assert.deepEqual(h.sent[1].body, h.sent[0].body);
    s.unmount();
  });
  await t.test(`${lang}: при входе согласие привязано к выбранному участку и запрету 18+`, async () => {
    reset();
    const guest = { minor: true, minorAccompanied: true };
    const selection = { ...guest, seats: 2, pickupStop: ride.from_city, dropoffStop: ride.to_city };
    for (const terms of [{}, { routeChanged: true }, { noMinors: true }]) {
      const s = mount(Sheet, {
        ride: { ...ride, no_minors: terms.noMinors },
        initialGuestOptions: guest,
        initialSelection: terms.routeChanged ? null : selection,
        initialRouteChanged: !!terms.routeChanged,
        onClose() {},
      });
      await s.settle();
      if (terms.noMinors) {
        assert.ok(text(s.tree).includes(lang === "ru" ? "Только 18+" : "Тик 18+"));
        assert.equal(minorConsent(s), undefined);
      } else assert.equal(minorConsent(s).props.checked, !terms.routeChanged);
      assert.equal(cta(s).props.disabled, true);
      await cta(s).props.onClick();
      assert.equal(h.sent.length, 0);
      s.unmount();
    }
  });
  const roadwayToggle = s => all(s.tree).find(n => n.type === "button" && typeof n.props["aria-pressed"] === "boolean" &&
    (lang === "ru" ? /безопасную точку|Вернуться к остановкам/ : /хәүефһеҙ нөктә|туҡталыштарына ҡайтыу/).test(text(n)));
  await t.test(`${lang}: цена с безопасной точкой требует нового согласия после смены числа мест`, async () => {
    reset();
    const rideTerms = { ...ride, terms_version: 8, seats_total: 3 };
    const disabled = mount(Sheet, { ride: rideTerms, onClose() {} });
    disabled.render(); await disabled.settle();
    assert.equal(roadwayToggle(disabled), undefined);
    assert.equal(cta(disabled).props.disabled, false);
    disabled.unmount();

    h.roadwayEnabled = true;
    const s = mount(Sheet, { ride: rideTerms, onClose() {} });
    s.render(); await s.settle();
    roadwayToggle(s).props.onClick(); await s.settle();
    assert.equal(cta(s).props.disabled, true);
    await cta(s).props.onClick();
    assert.deepEqual(h.sent, []);
    const picker = all(s.tree).find(n => n.type === "RoadwayPinChoice");
    picker.props.onQuote({ catalog_version: "synthetic", ride_terms_version: 8, price_rub: 0,
      pickup: { id: "verified-pocket" }, dropoff: { id: "anchor" } });
    await s.settle();
    const consent = () => all(s.tree).find(n => n.type === "input" && n.props.type === "checkbox");
    assert.equal(consent().props.checked, false);
    consent().props.onChange({ currentTarget: { checked: true } }); await s.settle();
    assert.equal(cta(s).props.disabled, false);
    selector(s).props.onChange({ target: { value: "2" } }); await s.settle();
    assert.equal(consent().props.checked, false);
    assert.equal(cta(s).props.disabled, true);
    await cta(s).props.onClick();
    assert.deepEqual(h.roadwaySent, []);
    consent().props.onChange({ currentTarget: { checked: true } }); await s.settle();
    await cta(s).props.onClick();
    assert.deepEqual(h.roadwaySent, [{ ride_id: 7, seats: 2, catalog_version: "synthetic", ride_terms_version: 8,
      pickup_id: "verified-pocket", dropoff_id: "anchor", expected_price_rub: 0 }]);
    assert.deepEqual(h.sent, []);
    assert.deepEqual(h.routes, [["/booking/56"]]);
    s.unmount();
  });
  await t.test(`${lang}: безопасная точка сохраняет запрос кресла и требует отдельного выбора без кресла`, async () => {
    reset();
    h.roadwayEnabled = true;
    h.restraintEnabled = true;
    const rideTerms = { ...ride, terms_version: 8, direct_booking_policy_v52: true, requires_manual_confirmation: false,
      booking_server_at: "2030-01-01T10:00:00Z", child_restraint_stock: { seats: 1, boosters: 1 } };
    h.readRide = async () => rideTerms;
    const previousDocument = globalThis.document;
    globalThis.document = { visibilityState: "visible", addEventListener() {}, removeEventListener() {} };
    const s = mount(Sheet, { ride: rideTerms, onClose() {} });
    try {
      const choice = () => all(s.tree).find(n => n.type === "BookingChildRestraintChoice");
      const picker = () => all(s.tree).find(n => n.type === "RoadwayPinChoice");
      const consent = () => all(s.tree).find(n => n.type === "input" && n.props.type === "checkbox");
      const quote = { catalog_version: "synthetic", ride_terms_version: 8, price_rub: 0,
        pickup: { id: "verified-pocket" }, dropoff: { id: "anchor" } };
      await s.settle();
      assert.equal(roadwayToggle(s).props.disabled, true);
      choice().props.onChange("own");
      await s.settle();
      assert.equal(roadwayToggle(s).props.disabled, true);
      assert.equal(choice().props.mode, "own");
      choice().props.onChange("not_needed");
      await s.settle();
      assert.equal(roadwayToggle(s).props.disabled, false);
      roadwayToggle(s).props.onClick();
      await s.settle();
      picker().props.onQuote(quote);
      await s.settle();
      consent().props.onChange({ currentTarget: { checked: true } });
      await s.settle();
      assert.equal(cta(s).props.disabled, false);
      for (const mode of ["own", "driver", "mixed"]) {
        choice().props.onChange(mode);
        await s.settle();
        assert.equal(choice().props.mode, mode);
        assert.ok(picker());
        assert.equal(cta(s).props.disabled, true);
        await cta(s).props.onClick();
        assert.deepEqual(h.roadwaySent, []);
        assert.deepEqual(h.sent, []);
      }
      roadwayToggle(s).props.onClick();
      await s.settle();
      assert.equal(picker(), undefined);
      assert.equal(choice().props.mode, "mixed");
      choice().props.onChange("not_needed");
      await s.settle();
      roadwayToggle(s).props.onClick();
      await s.settle();
      picker().props.onQuote(quote);
      await s.settle();
      consent().props.onChange({ currentTarget: { checked: true } });
      await s.settle();
      await cta(s).props.onClick();
      assert.deepEqual(h.roadwaySent, [{ ride_id: 7, seats: 1, catalog_version: "synthetic", ride_terms_version: 8,
        pickup_id: "verified-pocket", dropoff_id: "anchor", expected_price_rub: 0, expected_booking_mode: "instant" }]);
      assert.deepEqual(h.sent, []);
    } finally {
      s.unmount();
      globalThis.document = previousDocument;
    }
  });
  await t.test(`${lang}: диапазон 1…свободные, сумма и выбранные места в запросе; двойной тап`, async () => {
    reset(); let resolve; h.send = () => new Promise(r => { resolve = r; });
    const s = mount(Sheet, { ride, onClose() {} }); s.render();
    assert.deepEqual(all(selector(s)).filter(n => n.type === "option").map(n => n.props.value), [1, 2, 3]);
    selector(s).props.onChange({ target: { value: "3" } }); await s.settle();
    assert.ok(text(s.tree).includes((lang === "ru" ? "Итого: " : "Бөтәһе: ") + "1500"));
    const pending = cta(s).props.onClick(); await s.settle();
    assert.equal(selector(s).props.disabled, true); assert.equal(cta(s).props.disabled, true);
    await cta(s).props.onClick(); assert.equal(h.sent.length, 1); assert.equal(h.sent[0].body.seats, 3);
    assert.equal(h.sent[0].body.pickup_stop, "Баймак"); assert.equal(h.sent[0].body.dropoff_stop, "Уфа");
    resolve({ id: 55 }); await pending; s.unmount();
  });
  await t.test(`${lang}: после отказа выбор оплаты обновляется и пользователь подтверждает новый запрос`, async () => {
    reset();
    let finish;
    h.readRide = () => new Promise((resolve) => { finish = resolve; });
    h.send = () => {
      const refusal = new h.ApiError(409, "synthetic method refused");
      refusal.code = "pay_method_not_accepted";
      return Promise.reject(refusal);
    };
    const paymentSelect = (s) => all(s.tree).filter(node => node.type === "select")
      .find(node => all(node).some(option => option.type === "option" && option.props.value === "negotiate"));
    const options = (s) => all(paymentSelect(s)).filter(node => node.type === "option").map(node => node.props.value);
    const s = mount(Sheet, { ride: { ...ride, driver_pay_methods: ["cash"] }, onClose() {} });
    s.render();
    assert.deepEqual(options(s), ["cash", "negotiate"]);
    paymentSelect(s).props.onChange({ currentTarget: { value: "cash" } });
    const amount = all(s.tree).find(node => node.type === "input" && node.props.inputMode === "numeric");
    amount.props.onChange({ currentTarget: { value: "625" } });
    await s.settle();
    await cta(s).props.onClick();
    await s.settle();
    assert.equal(h.sent.length, 1);
    assert.equal(h.sent[0].body.pay_method, "cash");
    assert.equal(h.sent[0].body.pay_amount, 625);
    assert.equal(cta(s).props.disabled, true);
    finish({ ...ride, driver_pay_methods: ["sbp"] });
    await s.settle();
    assert.equal(h.sent.length, 1);
    assert.deepEqual(options(s), ["sbp", "negotiate"]);
    paymentSelect(s).props.onChange({ currentTarget: { value: "sbp" } });
    h.send = undefined;
    await s.settle();
    assert.equal(cta(s).props.disabled, false);
    await cta(s).props.onClick();
    assert.equal(h.sent[1].body.pay_method, "sbp");
    assert.equal(h.sent[1].retry, false);
    s.unmount();
  });
  await t.test(`${lang}: потерянный ответ сохраняет число мест для явного повтора`, async () => {
    reset(); h.send = () => Promise.reject(new Error("synthetic lost reply"));
    const s = mount(Sheet, { ride, onClose() {} }); s.render();
    selector(s).props.onChange({ target: { value: "2" } }); await s.settle();
    await cta(s).props.onClick(); await s.settle();
    assert.equal(selector(s).props.value, 2); assert.equal(cta(s).props.disabled, false);
    assert.ok(all(s.tree).some(n => n.props.className === "auth__error"));
    h.send = undefined; await cta(s).props.onClick();
    assert.deepEqual(h.sent[0].body, h.sent[1].body); assert.equal(h.sent[1].body.seats, 2);
    s.unmount();
  });
  await t.test(`${lang}: прежний запрос можно повторить при изменении остановок и мест`, async () => {
    reset();
    const command = { state: "unknown", key: "first-command", rideId: ride.id };
    h.send = ({ body, onPrepared, BookingCommandProblem }) => {
      onPrepared(command.key, body);
      return Promise.reject(new BookingCommandProblem("unknown", command));
    };
    const s = mount(Sheet, {
      ride: { ...ride, waypoints: "Сибай | Акъяр", terms_version: 1 },
      initialSelection: { seats: 2, pickupStop: "Сибай", dropoffStop: "Акъяр" },
      onClose() {},
    });
    s.render();
    await cta(s).props.onClick(); await s.settle();
    s.props = { ...s.props, ride: { ...ride, seats_left: 1, terms_version: 2 } };
    s.render(); await s.settle();
    assert.equal(selector(s), undefined, "while replaying, the original seat count cannot be edited");
    assert.equal(cta(s).props.disabled, false);
    h.send = undefined; await cta(s).props.onClick();
    assert.equal(h.sent.length, 2);
    assert.equal(h.sent[1].retry, true);
    assert.equal(h.sent[1].command.key, command.key);
    assert.deepEqual(h.sent[1].body, h.sent[0].body);
    assert.equal(h.sent[1].body.seats, 2);
    assert.equal(h.sent[1].body.pickup_stop, "Сибай");
    assert.equal(h.sent[1].body.dropoff_stop, "Акъяр");
    s.unmount();
  });
  await t.test(`${lang}: ключ из другой вкладки не связывается с этой формой`, async () => {
    reset();
    h.send = ({ BookingCommandProblem }) =>
      Promise.reject(new BookingCommandProblem("unknown", { state: "unknown", key: "other-tab", rideId: ride.id }));
    const s = mount(Sheet, { ride, onClose() {} });
    s.render();
    await cta(s).props.onClick(); await s.settle();
    assert.ok(selector(s), "the current form is not shown as the original request");
    s.props = { ...s.props, ride: { ...ride, seats_left: 0 } };
    s.render();
    assert.equal(cta(s).props.disabled, true);
    await cta(s).props.onClick();
    assert.equal(h.sent.length, 1);
    s.unmount();
  });
  await t.test(`${lang}: ноль мест запрещает запрос, известная бронь открывается без нового выбора`, async () => {
    reset(); const s = mount(Sheet, { ride: { ...ride, seats_left: 0 }, onClose() {} }); s.render();
    assert.equal(cta(s).props.disabled, true); await cta(s).props.onClick(); assert.equal(h.sent.length, 0); s.unmount();
    h.own = { id: 90, status: "pending", seats: 2 };
    const own = mount(Sheet, { ride, onClose() {} }); own.render();
    assert.equal(selector(own), undefined); await cta(own).props.onClick(); assert.equal(h.sent.length, 0);
    assert.ok(h.routes[0][0].includes("90")); own.unmount();
  });
  await t.test(`${lang}: кнопка называет число мест; отказ сервера — его словами`, async () => {
    reset(); h.send = () => Promise.reject(new h.ApiError(409, "Мест не хватает: осталось 2."));
    const s = mount(Sheet, { ride, onClose() {} }); s.render();
    assert.equal(text(cta(s)), lang === "ru" ? "Забронировать место" : "Урын бронларға");
    selector(s).props.onChange({ target: { value: "3" } }); await s.settle();
    assert.equal(text(cta(s)), lang === "ru" ? "Забронировать 3 места" : "3 урын бронларға");
    await cta(s).props.onClick(); await s.settle();
    assert.ok(text(s.tree).includes("Мест не хватает: осталось 2."), "слова сервера, а не общий текст");
    assert.equal(h.refreshed, 1, "409 — сервер ответил: свои брони перечитаны, кнопка станет «Открыть поездку»");
    h.send = () => Promise.reject(new Error("synthetic lost reply"));
    await cta(s).props.onClick(); await s.settle();
    assert.equal(h.refreshed, 1, "без ответа сервера список своих броней не трогаем");
    s.unmount();
  });
  await t.test(`${lang}: мест стало меньше выбранного — отправка заблокирована, «Уменьшить» чинит явно`, async () => {
    reset(); const s = mount(Sheet, { ride, onClose() {} }); s.render();
    selector(s).props.onChange({ target: { value: "3" } }); await s.settle();
    s.props = { ...s.props, ride: { ...ride, seats_left: 2 } }; s.render(); await s.settle();
    // RS-02 В: число не трогаем молча — выбранное 3 остаётся, бронь заблокирована, рядом действие.
    assert.equal(cta(s).props.disabled, true, "бронь при seats > доступных заблокирована");
    assert.ok(text(s.tree).includes(lang === "ru" ? "Вас 3, свободно 2 места." : "Һеҙ 3 кеше, 2 буш урын бар."), "показаны размер группы и остаток");
    const shrink = all(s.tree).find(n => n.type === "button" && text(n).includes(lang === "ru" ? "Уменьшить до 2" : "2 тиклем кәметеү"));
    assert.ok(shrink, "кнопка «Уменьшить до 2» на месте");
    shrink.props.onClick(); await s.settle();
    assert.equal(selector(s).props.value, 2);
    assert.ok(text(s.tree).includes((lang === "ru" ? "Итого: " : "Бөтәһе: ") + "1000"));
    assert.equal(cta(s).props.disabled, false);
    s.unmount();
  });
  await t.test(`${lang}: смена аккаунта сбрасывает количество мест`, async () => {
    reset(); const s = mount(Sheet, { ride, onClose() {} }); s.render();
    selector(s).props.onChange({ target: { value: "3" } }); await s.settle();
    h.generation = "b"; s.render(); await s.settle(); assert.equal(selector(s).props.value, 1); s.unmount();
  });
  await t.test(`${lang}: карточка сохраняет три места из фильтра при остатке в два`, async () => {
    reset();
    const s = mount(Sheet, { ride: { ...ride, seats_left: 2 }, initialSeats: 3, onClose() {} });
    s.render();
    assert.equal(cta(s).props.disabled, true);
    assert.ok(text(s.tree).includes((lang === "ru" ? "Итого: " : "Бөтәһе: ") + "1500"));
    await cta(s).props.onClick();
    assert.equal(h.sent.length, 0);
    s.unmount();
  });
}
t.done();
