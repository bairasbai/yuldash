import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
const h = globalThis.__receiptOwner = {};
const receipt = (id = 42, extra = {}) => ({ booking_id: id, ride_id: 7, role: "passenger", from_city: "Сибай", to_city: "Акъяр",
  depart_at: "2030-01-02T10:00:00Z", seats: 1, amount: 450, pay_method: "cash", paid: false, driver_name: `Driver-${id}`, driver_verified: true,
  pickup_stop: "Ургаза", dropoff_stop: "Бурибай", my_stars: 4, ...extra });
const bankReceipt = (status = "unavailable") => ({ currency: "RUB", payment_status: status, amount_kop: 45000,
  paid_kop: status === "succeeded" ? 45000 : 0, refund_status: "not_started", refunded_kop: 0,
  refund_coverage: "none", payout_status: null, paid_out_kop: null, payout_remaining_kop: null });
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const clientMock = `const h=globalThis.__receiptOwner;
export const ApiError=h.ApiError??class ApiError extends Error{constructor(status,code=''){super('fixture');this.status=status;this.code=code;}};
h.ApiError=ApiError;
export const API_BASE='http://127.0.0.1:8000';
export const getSessionGeneration=()=>h.generation;
export const reconcileSession=()=>h.reconcile?.();
export const apiGet=(path, options)=>h.bank(path,options);
export const isAccountSession=(owner)=>owner.userId===h.user?.id&&owner.generation===h.generation;
export const apiCommand=(...args)=>h.command(...args);`;
function reset() {
  globalThis.indexedDB = new IDBFactory();
  Object.assign(h, { generation: "A", bookingId: 42, user: { id: 12, created_at: "2025-01-01T00:00:00Z" }, receiptDateLabel: undefined, calls: [], routes: [], clips: [], shares: [], thanks: [], pays: [], remembered: [], bankLinks: [],
    receipt: async id => receipt(id), tip: async () => ({ already_thanked: false, money: { sbp: "+70000000001", name: "PRIVATE-42" } }),
    thank: async () => ({}), pay: async () => ({ ok: true }), bank: async () => bankReceipt(), share: undefined, clip: async () => {},
    beforeTaxiPost: undefined, taxiPay: async () => { throw Error("unexpected order payment"); },
    taxiReceipt: async id => ({ order_id: id, role: "passenger", paid: false }) });
}
Object.defineProperty(globalThis, "navigator", { configurable: true, value: {
  get share() { return h.share ? async data => { h.shares.push(data); return h.share(data); } : undefined; },
  canShare: ({ files }) => Array.isArray(files) && files.length > 0,
  clipboard: { writeText: async value => { h.clips.push(value); return h.clip(value); } },
} });
const timers = new Map(); const focusListeners = new Set(); let timerId = 0;
globalThis.window = { location: { pathname: "/trips/42/receipt", href: "", assign: url => h.bankLinks.push(url) }, setTimeout: fn => { timers.set(++timerId, fn); return timerId; }, clearTimeout: id => timers.delete(id),
  addEventListener: (event, fn) => { if (event === "focus") focusListeners.add(fn); },
  removeEventListener: (event, fn) => { if (event === "focus") focusListeners.delete(fn); },
};
const mocks = lang => ({
  "/i18n/lang": langMock(lang),
  "/auth/AuthProvider": `export const useAuth=()=>({user:globalThis.__receiptOwner.user});`,
  "react-router-dom": `export const Link='Link',useNavigate=()=> (...a)=>globalThis.__receiptOwner.routes.push(a),useParams=()=>({id:String(globalThis.__receiptOwner.bookingId),orderId:String(globalThis.__receiptOwner.bookingId)});`,
  "/api/client": clientMock,
  "./client": clientMock,
  "/api/bookings": `export const fetchReceipt=(id,signal)=>{const h=globalThis.__receiptOwner;h.calls.push({kind:'receipt',id,generation:h.generation,signal});return h.receipt(id,signal);};export const reportBookingLostItem=async()=>({ok:true,chat_open_until:'2030-01-01T00:00:00Z'});`,
  "/api/family": `export const fetchBookingTip=(id,signal)=>{const h=globalThis.__receiptOwner;h.calls.push({kind:'tip',id,generation:h.generation,signal});return h.tip(id,signal);};export const thankBooking=id=>{const h=globalThis.__receiptOwner;h.thanks.push({id,generation:h.generation});return h.thank(id);};
    export const fetchOrderTip=async()=>({already_thanked:false}),thankOrder=async()=>({});`,
  "/api/wallet": `export const payBooking=(id,method)=>{const h=globalThis.__receiptOwner;h.pays.push({id,method,generation:h.generation});return h.pay(id,method);};
    export const payInstantOrder=async(id,method,scope)=>{const h=globalThis.__receiptOwner;await h.beforeTaxiPost?.();
    if(!await scope.allowAttempt()) throw new h.ApiError(409,'command_scope_changed');h.pays.push({id,method,generation:h.generation});return h.taxiPay(id,method);};`,
  "/api/instant": `export const fetchTaxiReceipt=(id,signal)=>{const h=globalThis.__receiptOwner;h.calls.push({kind:'taxi-receipt',id,signal});return h.taxiReceipt(id,signal);};
    export const fetchInstantOrder=()=>{},markCashReceived=()=>{},rateInstantOrder=()=>{},reportLostItem=()=>{};`,
  "/api/myData": `export const fetchMyData=async()=>({rides:0,bookings:0,messages:0,voices:0,notifications:0,driver_docs:0});
    export const exportMyData=(locale,signal)=>globalThis.__receiptOwner.exportData(locale,signal);
    export const deleteDriverDocs=()=>{throw Error('Unexpected document mutation');};`,
  "/utils/pendingPayment": `export const rememberPayment=(...a)=>globalThis.__receiptOwner.remembered.push(a);`,
  "/utils/format": `export const formatWhen=v=>globalThis.__receiptOwner.receiptDateLabel ?? v,priceLabel=v=>String(v)+' ₽',
    kopExactLabel=v=>String(v)+' коп.',payMethodLabel=v=>v,pluralRu=(_count,word)=>word,rideshareFareLabel=priceLabel;`,
});
function open(Component, props) {
  const s = mount(Component, props), render = s.render;
  s.render = () => { globalThis.__sh = s.state; return render(); };
  return s;
}
const findLeaf = (s, name) => all(s.tree).find(n => n.type === name);
const shareButton = s => all(s.tree).find(n => n.type === "button" && (text(n).includes("Поделиться квитанцией") || text(n).includes("Квитанция менән бүлешеү")));
const copyReceiptButton = s => all(s.tree).find(n => n.type === "button" && ["Копировать квитанцию", "Квитанцияны күсереү"].includes(text(n)));
const sendReceiptButton = s => all(s.tree).find(n => n.type === "button" && ["Отправить", "Ебәреү"].includes(text(n)));
async function openSharePreview(s) {
  shareButton(s).props.onClick();
  await s.settle();
}
const thanksButton = s => all(s.tree).find(n => n.type === "button" && (text(n).includes("Сказать рәхмәт") || text(n).includes("Рәхмәт әйтеү")));

function checkoutFixture(action) {
  const priorId = "a".repeat(32);
  const nextId = "b".repeat(32);
  const terms = { amount_kop: 45000, paid_revision: 1, card_revision: 1, recipient_version: "c".repeat(32),
    driver_consent_at: "2026-11-21T04:00:00Z", retry_after_payment_id: action === "retry" ? priorId : null };
  const fixture = { outcome: "unseen", status: action === "retry" ? "canceled" : "unavailable",
    attemptId: action === "retry" ? priorId : null, posts: [], offer: { action, confirmation: terms } };
  h.user = { id: 12, created_at: "2025-01-01T00:00:00Z" };
  h.bank = async () => ({ ...bankReceipt(fixture.status), payment_attempt_id: fixture.attemptId });
  h.command = async (path, owner, options) => {
    assert.equal(owner.userId, h.user.id);
    assert.equal(owner.generation, h.generation);
    assert.equal(options.signal.aborted, false);
    if (path === "/bookings/42/card-payment/terms") return fixture.offer ?? {};
    if (path === "/bookings/42/commands/v1/card-confirm") {
      assert.equal(options.method, "POST");
      assert.equal(options.oneShot, true);
      assert.match(options.key, /^cmd1_/);
      assert.deepEqual(JSON.parse(options.body), terms);
      fixture.posts.push(options.key);
      if (action === "retry") {
        fixture.outcome = "applied";
        return { accepted: true };
      }
      throw new Error("Simulated loss before any client acknowledgement");
    }
    if (path.startsWith("/command-intents/")) {
      assert.equal(options.method, "GET");
      assert.equal(path, "/command-intents/" + fixture.posts[0]);
      return fixture.outcome === "unseen" ? { state: "unseen", scope: null } :
        { state: "applied", scope: "booking.card_confirm", ref_id: 42, current: { accepted: true } };
    }
    assert.equal(path, "/bookings/42/card-payment/checkout-link?expected_payment_id=" + nextId);
    return { checkout_url: "https://yoomoney.ru/checkout/synthetic" };
  };
  return { fixture, nextId };
}

async function checkoutUntil(s, condition) {
  for (let i = 0; i < 30; i++) {
    await new Promise(resolve => setImmediate(resolve));
    await s.settle();
    const controls = findLeaf(s, "RideshareCardCheckout")?.props.checkout;
    if (controls && condition(controls)) return controls;
  }
  throw new Error("Checkout control did not reach the expected state");
}

await t.test("the bank redirect accepts only exact trusted HTTPS authorities", async () => {
  const trusted = await bundleComponent("src/api/rideshareCardCheckout.ts", { mocks: mocks("ru"), exportName: "trustedCardCheckoutUrl" });
  assert.equal(trusted("https://yoomoney.ru/checkout/synthetic"), true);
  assert.equal(trusted("https://yookassa.ru:443/checkout/synthetic"), true);
  for (const url of ["http://yoomoney.ru", "https://yoomoney.ru.invalid", "https://user@yoomoney.ru",
    "https://yoomoney.ru@invalid.example", "https://yoomoney.ru:444", "https://yoomoney.ru:",
    "https://%79oomoney.ru/checkout", " https://yoomoney.ru", ["https://yoomoney.ru"]]) {
    assert.equal(trusted(url), false);
  }
});

for (const lang of ["ru", "ba"]) {
  const Screen = await bundleComponent("src/screens/TripReceiptScreen.tsx", { mocks: mocks(lang),
    real: ["/utils/completedBookingPrivacy", "/utils/useRideshareCardPayment", "/api/rideshareCardPayment",
      "/utils/useRideshareCardCheckout", "/utils/bookingCommandStore", "/api/detourFareAgreement"] });
  const Pay = await bundleComponent("src/components/PayTripCard.tsx", { mocks: mocks(lang), real: ["/api/rideshareCardCheckout", "/utils/bookingCommandStore"] });
  const Taxi = await bundleComponent("src/screens/TaxiReceiptScreen.tsx", { mocks: mocks(lang), real: ["/utils/useTaxiRating", "/utils/bookingCommandStore"] });
  const MyData = await bundleComponent("src/screens/MyDataScreen.tsx", { mocks: mocks(lang) });
  const Sbp = await bundleComponent("src/components/SbpPay.tsx", { mocks: mocks(lang) });
  const payCard = lang === "ru" ? "Картой" : "Карта менән";
  const checkPay = lang === "ru" ? "Проверить по квитанции" : "Квитанция буйынса тикшерергә";
  const donePay = lang === "ru" ? "Оплата отмечена" : "Түләү билдәләнде";
  const linkUnavailable = lang === "ru" ? "Ссылка на оплату недоступна." : "Түләү һылтанмаһын асып булмай.";

  await t.test(`${lang}: личный экспорт отменяется после ухода и сверяет владельца перед отправкой`, async () => {
    reset();
    const readyFile = { filename: "fixture.txt", text: "synthetic export only" };
    const label = lang === "ru" ? "Скачать" : "Йөкләргә";
    const h0 = open(MyData);
    const ownerA = h0.render();
    const screen = open(ownerA.type, ownerA.props);
    const held = deferred();
    let signal;
    h.exportData = (locale, value) => {
      assert.equal(locale, lang);
      signal = value;
      return held.promise;
    };
    h.share = async () => {};
    await screen.settle();
    const start = button(screen.tree, label).props.onClick;
    start();
    screen.unmount();
    assert.equal(signal.aborted, true);
    held.resolve(readyFile);
    await screen.settle();
    assert.equal(h.shares.length, 0);

    const fresh = open(ownerA.type, ownerA.props);
    try {
      await fresh.settle();
      h.exportData = async () => readyFile;
      h.reconcile = async () => { h.generation = "B"; };
      button(fresh.tree, label).props.onClick();
      await fresh.settle();
      assert.equal(h.shares.length, 0, "reading the new session cannot release the earlier file");
      const ownerB = h0.render();
      const current = open(ownerB.type, ownerB.props);
      try {
        h.reconcile = undefined;
        await current.settle();
        button(current.tree, label).props.onClick();
        await current.settle();
        assert.equal(h.shares.length, 1);
        assert.equal(h.shares[0].files[0].name, "fixture.txt");
      } finally { current.unmount(); }
    } finally { fresh.unmount(); h0.unmount(); h.reconcile = undefined; }
  });

  await t.test(`${lang}: ожидающий платёж без ссылки подтверждается только совпадающей квитанцией`, async () => {
    reset(); timers.clear();
    const schedule = globalThis.setTimeout;
    const cancel = globalThis.clearTimeout;
    const delays = [];
    globalThis.setTimeout = (callback, delay) => {
      delays.push(delay);
      return window.setTimeout(callback);
    };
    globalThis.clearTimeout = window.clearTimeout;
    h.taxiPay = async () => ({ status: "pending", confirmation_url: "" });
    let paidCalls = 0;
    const s = open(Pay, { kind: "order", id: 42, amountLabel: "450 ₽", onPaid: () => { paidCalls++; } });
    try {
      await s.settle();
      const start = button(s.tree, payCard).props.onClick;
      await start(); await s.settle();
      assert.equal(paidCalls, 0, "pending without a link cannot mark the receipt as paid");
      assert(text(s.tree).includes(linkUnavailable));
      assert.equal(button(s.tree, payCard), undefined);
      assert.equal(timers.size, 1);
      assert.deepEqual(delays, [2000]);
      await start(); assert.equal(h.pays.length, 1);
      const [timer, callback] = [...timers.entries()][0];
      timers.delete(timer); callback(); await s.settle();
      assert.deepEqual(h.calls.map(({kind,id}) => ({kind,id})), [{ kind: "taxi-receipt", id: 42 }]);
      assert(text(s.tree).includes(linkUnavailable));
      h.taxiReceipt = async () => ({ order_id: 43, role: "passenger", paid: true });
      await button(s.tree, checkPay).props.onClick(); await s.settle();
      assert.equal(paidCalls, 0);
      h.taxiReceipt = async () => ({ order_id: 42, role: "driver", paid: true });
      await button(s.tree, checkPay).props.onClick(); await s.settle();
      assert.equal(paidCalls, 0);
      h.taxiReceipt = async () => ({ order_id: 42, role: "passenger", paid: true });
      await button(s.tree, checkPay).props.onClick(); await s.settle();
      assert.equal(paidCalls, 1);
      assert.ok(text(s.tree).includes(donePay));
      assert.equal(h.pays.length, 1, "all status checks are read-only");
    } finally {
      s.unmount();
      globalThis.setTimeout = schedule;
      globalThis.clearTimeout = cancel;
    }
  });

  await t.test(`${lang}: позднее обновление после оплаты не заменяет другую квитанцию такси`, async () => {
    reset();
    const taxiReceipt = (id, paid = false) => ({
      order_id: id, role: "passenger", paid, from_text: `from-${id}`, to_text: `to-${id}`,
      driver_name: `driver-${id}`, amount: 450, amount_kop: 45000, payment_method: "cash", my_stars: 4,
    });
    h.taxiReceipt = async id => taxiReceipt(id);
    const screen = open(Taxi);
    let view = screen.render();
    let s = open(view.type, view.props);
    function changeScope() {
      const next = screen.render();
      assert.notEqual(next.key, view.key);
      s.unmount();
      s = open(next.type, next.props);
      s.render();
      view = next;
      assert.equal(findLeaf(s, "PayTripCard"), undefined);
      assert(!text(s.tree).includes("driver-"));
    }
    try {
      await s.settle();
      const held = deferred();
      h.taxiReceipt = () => held.promise;
      const firstOrder = findLeaf(s, "PayTripCard").props;
      assert.equal(firstOrder.canAct(), true);
      firstOrder.onPaid();
      await s.settle();
      const oldRequest = h.calls.at(-1);
      h.bookingId = 43;
      h.taxiReceipt = async id => taxiReceipt(id);
      changeScope();
      assert.equal(firstOrder.canAct(), false, "the earlier card cannot act after its order is removed");
      await s.settle();
      assert.equal(oldRequest.signal?.aborted, true);
      held.resolve(taxiReceipt(42, true));
      await s.settle();
      assert.equal(findLeaf(s, "RouteTimeline").props.from, "from-43");
      assert(text(s.tree).includes("driver-43"));
      assert(!text(s.tree).includes("driver-42"));
      assert.equal(findLeaf(s, "PayTripCard").props.id, 43);
      const oldCard = findLeaf(s, "PayTripCard").props;
      h.generation = "B";
      const newOwner = deferred();
      h.taxiReceipt = () => newOwner.promise;
      changeScope();
      const requests = h.calls.length;
      assert.equal(oldCard.canAct(), false, "the earlier card cannot act after its session is replaced");
      oldCard.onPaid();
      assert.equal(h.calls.length, requests, "a callback from the former account must not read a new receipt");
      newOwner.resolve(taxiReceipt(99));
      await s.settle();
      assert.equal(findLeaf(s, "ErrorState")?.type, "ErrorState");
      assert(!text(s.tree).includes("driver-99"));
      h.bookingId = 44;
      h.taxiReceipt = async id => taxiReceipt(id);
      changeScope();
      await s.settle();
      assert.equal(findLeaf(s, "PayTripCard").props.id, 44);
    } finally { s.unmount(); screen.unmount(); }
  });

  await t.test(lang + ": обе кнопки сначала показывают тот же текст, который уйдёт в отправку или буфер", async () => {
    reset();
    h.share = async () => {};
    h.receiptDateLabel = "QA дата";
    h.taxiReceipt = async id => ({
      order_id: id, role: "passenger", paid: false, from_text: "QA A", to_text: "QA B",
      driver_name: "QA Driver", amount_kop: 45000, payment_method: "cash", my_stars: 4,
    });
    const app = open(Taxi);
    const root = app.render();
    const s = open(root.type, root.props);
    const actions = lang === "ba" ? {
      open: "Чек менән бүлешеү", title: "Юлдаш · Сәфәр чегы", driver: "Йөрөтөүсе", copy: "Күсереү",
    } : { open: "Поделиться чеком", title: "Юлдаш · Чек за поездку", driver: "Водитель", copy: "Копировать" };
    const expected = [actions.title, "Заказ № 42", "QA A → QA B", "QA дата", "Сумма: 45000 коп. · cash", actions.driver + ": QA Driver"].join("\n");
    try {
      await s.settle();
      const header = all(s.tree).find(node => node.type === "button" && node.props["aria-label"] === actions.open);
      header.props.onClick();
      await s.settle();
      assert.equal(h.shares.length, 0);
      assert.equal(h.clips.length, 0);
      const first = findLeaf(s, "AlertDialog")?.props;
      assert.ok(first);
      assert.ok(text(first.children).includes(expected));
      first.dismiss.onClick();
      await s.settle();
      assert.equal(h.shares.length, 0);

      const row = all(s.tree).find(node => node.type?.name === "ActionRow" && node.props.title === actions.open);
      assert.ok(row);
      row.props.onClick();
      await s.settle();
      const preview = findLeaf(s, "AlertDialog")?.props;
      assert.ok(preview);
      assert.ok(text(preview.children).includes(expected));
      assert.equal(h.shares.length, 0);
      assert.equal(h.clips.length, 0);
      await preview.confirm.onClick();
      assert.deepEqual(h.shares, [{ title: actions.title, text: expected }]);
      await button(preview.children, actions.copy).props.onClick();
      assert.deepEqual(h.clips, [expected]);
    } finally { s.unmount(); app.unmount(); }
  });

  await t.test(lang + ": без системной отправки нужен явный клик, а повторная загрузка гасит старый предпросмотр", async () => {
    reset();
    h.taxiReceipt = async id => ({
      order_id: id, role: "passenger", paid: false, from_text: "QA A", to_text: "QA B",
      driver_name: "QA Driver", amount_kop: 45000, payment_method: "cash", my_stars: 4,
    });
    const title = lang === "ba" ? "Чек менән бүлешеү" : "Поделиться чеком";
    const copyText = lang === "ba" ? "Күсереү" : "Копировать";
    const app = open(Taxi);
    const root = app.render();
    const s = open(root.type, root.props);
    try {
      await s.settle();
      const openPreview = () => all(s.tree).find(node => node.type === "button" && node.props["aria-label"] === title);
      const oldHeader = openPreview();
      oldHeader.props.onClick();
      await s.settle();
      assert.equal(h.clips.length, 0);
      const stalePreview = findLeaf(s, "AlertDialog")?.props;
      assert.ok(stalePreview);
      assert.equal(stalePreview.confirm, undefined);
      const staleCopy = button(stalePreview.children, copyText).props.onClick;
      findLeaf(s, "PayTripCard").props.onPaid();
      await s.settle();
      staleCopy();
      oldHeader.props.onClick();
      await s.settle();
      assert.equal(h.clips.length, 0);
      assert.equal(findLeaf(s, "AlertDialog"), undefined);

      openPreview().props.onClick();
      await s.settle();
      const current = findLeaf(s, "AlertDialog")?.props;
      assert.ok(current);
      await button(current.children, copyText).props.onClick();
      assert.equal(h.clips.length, 1);
      assert.ok(text(current.children).includes(h.clips[0]));
      h.generation = "B";
      await button(current.children, copyText).props.onClick();
      assert.equal(h.clips.length, 1);
    } finally { s.unmount(); app.unmount(); }
  });

  await t.test(`${lang}: потерянный банковский ответ и смена квитанции не создают второй платёж`, async () => {
    reset(); timers.clear();
    h.taxiPay = async () => { throw new h.ApiError(503); };
    let paidCalls = 0;
    const s = open(Pay, { kind: "order", id: 42, amountLabel: "450 ₽", onPaid: () => { paidCalls++; } });
    try {
      await s.settle();
      await button(s.tree, payCard).props.onClick(); await s.settle();
      assert.equal(button(s.tree, lang === "ru" ? "Наличными" : "Наличный менән"), undefined);
      const held = deferred(); h.taxiReceipt = () => held.promise;
      button(s.tree, checkPay).props.onClick(); await s.settle();
      const request = h.calls.at(-1);
      s.props = { ...s.props, id: 43 }; h.generation = "B"; s.render(); await s.settle();
      assert.equal(request.signal.aborted, true);
      held.resolve({ order_id: 42, role: "passenger", paid: true }); await s.settle();
      assert.equal(paidCalls, 0);
      assert(!text(s.tree).includes(donePay));
      assert.equal(h.pays.length, 1);
    } finally { s.unmount(); }
  });
  await t.test(`${lang}: конечные статусы отмечают оплату, а доверенная ссылка только открывает банк`, async () => {
    for (const status of ["paid", "already_paid", "succeeded", "pending", "unsafe"]) {
      reset();
      window.location.href = "";
      let paidCalls = 0;
      const link = status === "unsafe" ? "https://invalid.example/checkout" : "https://yookassa.ru/checkout";
      h.taxiPay = async () => ({
        status: status === "unsafe" ? "pending" : status, confirmation_url: link, payment_id: 17,
      });
      const s = open(Pay, { kind: "order", id: 42, amountLabel: "450 ₽", onPaid: () => { paidCalls++; } });
      try {
        await s.settle();
        await button(s.tree, payCard).props.onClick(); await s.settle();
        if (status === "pending") {
          assert.equal(window.location.href, link);
          assert.equal(h.remembered[0]?.[0], 17);
          assert.equal(paidCalls, 0);
          assert(!text(s.tree).includes(linkUnavailable));
        } else if (status === "unsafe") {
          assert.equal(window.location.href, "");
          assert.equal(h.remembered.length, 0);
          assert.equal(paidCalls, 0);
          assert(text(s.tree).includes(linkUnavailable));
          assert(button(s.tree, checkPay));
        } else if (status === "already_paid") {
          assert.equal(window.location.href, "");
          assert.equal(h.remembered.length, 0);
          assert.equal(paidCalls, 0);
          assert.equal(button(s.tree, payCard), undefined);
          await button(s.tree, checkPay).props.onClick(); await s.settle();
          assert.equal(paidCalls, 0, "a receipt with paid=false must not confirm an existing payment");
          h.taxiReceipt = async id => ({ order_id: id, role: "passenger", paid: true });
          await button(s.tree, checkPay).props.onClick(); await s.settle();
          assert.equal(paidCalls, 1);
          assert.equal(h.pays.length, 1);
        } else {
          assert.equal(window.location.href, "");
          assert.equal(paidCalls, 1);
          assert(text(s.tree).includes(donePay));
        }
      } finally { s.unmount(); }
    }
  });
  await t.test(`${lang}: ожидание оплаты такси сохраняется после перезапуска PWA`, async () => {
    for (const outcome of ["pending", "lost", "in-flight"]) {
      reset();
      const pending = deferred();
      h.taxiPay = async () => {
        if (outcome === "lost") throw new h.ApiError(0);
        if (outcome === "in-flight") return pending.promise;
        return { status: "pending", confirmation_url: "" };
      };
      const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
      const starting = open(Pay, props);
      await starting.settle();
      button(starting.tree, payCard).props.onClick();
      await starting.settle();
      assert.equal(h.pays.length, 1);
      starting.unmount();

      h.generation = "B";
      const reopened = open(Pay, props);
      try {
        await reopened.settle();
        const cash = lang === "ru" ? "Наличными" : "Наличный менән";
        assert.equal(
          [payCard, cash, "СБП"].filter(method => button(reopened.tree, method)).length,
          0, `после ${outcome} повтор оплаты должен быть скрыт`,
        );
        button(reopened.tree, checkPay).props.onClick();
        await reopened.settle();
        assert.equal(h.pays.length, 1);
        assert(button(reopened.tree, checkPay), "неоплаченная квитанция сохраняет ожидание");
      } finally {
        pending.resolve({ status: "pending", confirmation_url: "" });
        reopened.unmount();
      }
    }
  });

  await t.test(`${lang}: две вкладки такси делят одну попытку оплаты`, async () => {
    reset();
    const pending = deferred();
    h.taxiPay = () => pending.promise;
    const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
    const first = open(Pay, props);
    const second = open(Pay, props);
    try {
      await first.settle();
      await second.settle();
      button(first.tree, payCard).props.onClick();
      button(second.tree, lang === "ru" ? "Наличными" : "Наличный менән").props.onClick();
      await first.settle();
      await second.settle();
      assert.equal(h.pays.length, 1, "одна вкладка получает право отправить команду");
      assert(button(second.tree, checkPay) || button(first.tree, checkPay));
    } finally {
      pending.resolve({ status: "pending", confirmation_url: "" });
      first.unmount();
      second.unmount();
    }
  });

  await t.test(`${lang}: вторая вкладка после точного отказа перечитывает освобождённую попытку`, async () => {
    reset();
    const refused = deferred();
    h.taxiPay = () => refused.promise;
    const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
    const first = open(Pay, props);
    const second = open(Pay, props);
    try {
      await first.settle();
      await second.settle();
      button(first.tree, payCard).props.onClick();
      await first.settle();
      button(second.tree, payCard).props.onClick();
      await second.settle();
      assert.equal(h.pays.length, 1);
      button(second.tree, checkPay).props.onClick();
      await second.settle();
      assert.equal(button(second.tree, payCard), undefined);

      refused.reject(new h.ApiError(409, "taxi_payment_not_started"));
      await first.settle();
      button(second.tree, checkPay).props.onClick();
      await second.settle();
      assert.ok(button(second.tree, payCard));
      assert.equal(h.pays.length, 1, "сверка не отправляет платёж");
      h.taxiPay = async () => ({ status: "paid" });
      button(second.tree, payCard).props.onClick();
      await second.settle();
      assert.equal(h.pays.length, 2, "новая команда только после нового нажатия");
    } finally { first.unmount(); second.unmount(); }
  });

  await t.test(`${lang}: смена сеанса до отправки снимает только неотправленную попытку`, async () => {
    reset();
    const gate = deferred();
    let reserved = false;
    h.beforeTaxiPost = () => { reserved = true; return gate.promise; };
    const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
    const starting = open(Pay, props);
    await starting.settle();
    button(starting.tree, payCard).props.onClick();
    await starting.settle();
    assert.equal(reserved, true);
    starting.unmount();
    h.generation = "B";
    gate.resolve();
    await starting.settle();
    const reopened = open(Pay, props);
    try {
      await reopened.settle();
      assert.equal(h.pays.length, 0);
      assert(button(reopened.tree, payCard));
    } finally { reopened.unmount(); }
  });

  await t.test(`${lang}: чужой аккаунт не наследует ожидание такси, оплаченная квитанция сохраняет запрет повтора`, async () => {
    reset();
    const account = h.user;
    h.taxiPay = async () => ({ status: "pending", confirmation_url: "" });
    const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
    const first = open(Pay, props);
    await first.settle();
    button(first.tree, payCard).props.onClick();
    await first.settle();
    assert(button(first.tree, checkPay));
    first.unmount();

    h.user = { ...account, id: 34 }; h.generation = "B";
    const other = open(Pay, props);
    await other.settle();
    assert(button(other.tree, payCard));
    other.unmount();

    h.user = account; h.generation = "C";
    h.taxiReceipt = async id => ({
      order_id: id, role: "passenger", paid: true, amount: 450, amount_kop: 45000, payment_method: "card",
    });
    const shell = open(Taxi);
    const receiptView = shell.render();
    const paid = open(receiptView.type, receiptView.props);
    await paid.settle();
    assert.equal(findLeaf(paid, "PayTripCard"), undefined);
    const reopened = open(Pay, props);
    try {
      await reopened.settle();
      assert.equal(button(reopened.tree, payCard), undefined, "оплаченная квитанция сохраняет запрет новой команды");
      assert.equal(h.pays.length, 1);
    } finally { reopened.unmount(); paid.unmount(); shell.unmount(); }
  });

  await t.test(`${lang}: подтверждение оплаченной квитанции блокирует команду из старой вкладки`, async () => {
    reset();
    h.taxiPay = async () => ({ status: "pending", confirmation_url: "" });
    const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
    const paying = open(Pay, props);
    const stale = open(Pay, props);
    try {
      await paying.settle();
      await stale.settle();
      const staleCash = button(stale.tree, lang === "ru" ? "Наличными" : "Наличный менән").props.onClick;
      button(paying.tree, payCard).props.onClick();
      await paying.settle();
      h.taxiReceipt = async id => ({ order_id: id, role: "passenger", paid: true });
      button(paying.tree, checkPay).props.onClick();
      await paying.settle();
      assert(text(paying.tree).includes(donePay));
      staleCash();
      await stale.settle();
      assert.equal(h.pays.length, 1, "старая вкладка не отправляет новую команду после подтверждённой оплаты");
    } finally { paying.unmount(); stale.unmount(); }
  });

  await t.test(`${lang}: поздняя отмена своей команды сохраняет отметку оплаченного заказа`, async () => {
    reset();
    const gate = deferred();
    h.beforeTaxiPost = () => gate.promise;
    const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
    const starting = open(Pay, props);
    await starting.settle();
    button(starting.tree, payCard).props.onClick();
    await starting.settle();

    h.taxiReceipt = async id => ({
      order_id: id, role: "passenger", paid: true, amount: 450, amount_kop: 45000, payment_method: "card",
    });
    const shell = open(Taxi);
    const receiptView = shell.render();
    const paid = open(receiptView.type, receiptView.props);
    await paid.settle();
    starting.unmount();
    gate.resolve();
    await starting.settle();

    const reopened = open(Pay, props);
    try {
      await reopened.settle();
      assert.equal(h.pays.length, 0);
      assert.equal(button(reopened.tree, payCard), undefined);
    } finally { reopened.unmount(); paid.unmount(); shell.unmount(); }
  });

  await t.test(`${lang}: перед отправкой открытая вкладка учитывает подтверждённую квитанцию`, async () => {
    reset();
    const gate = deferred();
    h.beforeTaxiPost = () => gate.promise;
    const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
    const starting = open(Pay, props);
    await starting.settle();
    button(starting.tree, payCard).props.onClick();
    await starting.settle();

    h.taxiReceipt = async id => ({
      order_id: id, role: "passenger", paid: true, amount: 450, amount_kop: 45000, payment_method: "card",
    });
    const shell = open(Taxi);
    const receiptView = shell.render();
    const paid = open(receiptView.type, receiptView.props);
    await paid.settle();
    gate.resolve();
    await starting.settle();

    const reopened = open(Pay, props);
    try {
      await reopened.settle();
      assert.equal(h.pays.length, 0);
      assert.equal(button(reopened.tree, payCard), undefined);
    } finally { starting.unmount(); reopened.unmount(); paid.unmount(); shell.unmount(); }
  });

  await t.test(`${lang}: точный отказ до платежа возвращает наличные, неопределённый 503 их скрывает`, async () => {
    for (const [status, code, retry] of [
      [401, "", true], [503, "taxi_cashless_unavailable", true], [503, "", false],
      [409, "taxi_payment_not_started", true], [409, "", false],
    ]) {
      reset();
      h.taxiPay = async () => { throw new h.ApiError(status, code); };
      const props = { kind: "order", id: 42, amountLabel: "450 ₽" };
      const first = open(Pay, props);
      const cash = lang === "ru" ? "Наличными" : "Наличный менән";
      try {
        await first.settle();
        button(first.tree, payCard).props.onClick();
        await first.settle();
        assert.equal(Boolean(button(first.tree, cash)), retry, `status ${status}, code ${code}`);
      } finally { first.unmount(); }
      const reopened = open(Pay, props);
      try {
        await reopened.settle();
        assert.equal(Boolean(button(reopened.tree, cash)), retry, "решение сохраняется после перезапуска");
        assert.equal(h.pays.length, 1, "без автоматических повторов");
      } finally { reopened.unmount(); }
    }
  });

  await t.test(`${lang}: недоступное хранилище блокирует оплату до успешной сверки`, async () => {
    reset();
    const indexedDB = globalThis.indexedDB;
    globalThis.indexedDB = undefined;
    const s = open(Pay, { kind: "order", id: 42, amountLabel: "450 ₽" });
    try {
      await s.settle();
      assert.equal(button(s.tree, payCard), undefined);
      assert.equal(all(s.tree).find(n => n.type === "Link")?.props.to, "/support");
      globalThis.indexedDB = indexedDB;
      button(s.tree, checkPay).props.onClick();
      await s.settle();
      assert(button(s.tree, payCard));
      assert.equal(h.pays.length, 0);
    } finally { globalThis.indexedDB = indexedDB; s.unmount(); }
  });

  await t.test(`${lang}: поздняя банковская ссылка не открывается после смены адреса страницы`, async () => {
    reset();
    const originalPath = window.location.pathname;
    window.location.href = "";
    const pending = deferred();
    h.taxiPay = () => pending.promise;
    const s = open(Pay, { kind: "order", id: 42, amountLabel: "450 ₽" });
    try {
      await s.settle();
      button(s.tree, payCard).props.onClick();
      await s.settle();
      assert.equal(h.pays.length, 1, "the bank request must have left before changing routes");
      window.location.pathname = "/taxi-receipt/43";
      pending.resolve({ status: "pending", confirmation_url: "https://yookassa.ru/checkout", payment_id: 17 });
      await s.settle();
      assert.equal(window.location.href, "");
      assert.equal(h.remembered.length, 0);
      assert.equal(h.pays.length, 1);
    } finally {
      window.location.pathname = originalPath;
      s.unmount();
    }
  });
  await t.test(`${lang}: the receipt caption does not prescribe a payment method`, async () => {
    reset();
    const { fixture } = checkoutFixture("start");
    const s = open(Screen);
    try {
      const idleOffer = await checkoutUntil(s, read => read.offer?.action === "start");
      assert.equal(idleOffer.holdsDirect, false);
      assert.ok(findLeaf(s, "PayTripCard"));
      const caption = all(s.tree).find(node => node.props?.className === "receipt__foot");
      assert.equal(text(caption), lang === "ru"
        ? "Это запись о поездке, как вы договорились."
        : "Был — килешеү буйынса сәфәр яҙмаһы.");
      assert.deepEqual(fixture.posts, []);
      assert.deepEqual(h.pays, []);
    } finally {
      s.unmount();
    }
  });
  await t.test(`${lang}: a lost card confirmation survives reopening and no automatic POST is sent`, async () => {
    reset();
    const { fixture, nextId } = checkoutFixture("start");
    const starting = open(Screen);
    await starting.settle();
    const initial = await checkoutUntil(starting, read => read.offer?.action === "start");
    initial.choose();
    const confirmation = await checkoutUntil(starting, read => read.view.selected !== null);
    assert.equal(confirmation.view.selected.confirmation.amount_kop, 45000);
    confirmation.confirm();
    confirmation.confirm();
    await checkoutUntil(starting, read => read.canRepeat && !read.view.busy);
    assert.equal(fixture.posts.length, 1);
    assert.equal(findLeaf(starting, "PayTripCard"), undefined);
    starting.unmount();
    const restored = open(Screen);
    await restored.settle();
    const pending = await checkoutUntil(restored, read => read.canRepeat && !read.view.busy);
    assert.equal(fixture.posts.length, 1);
    assert.equal(findLeaf(restored, "PayTripCard"), undefined);
    fixture.outcome = "applied";
    fixture.status = "waiting_bank";
    fixture.attemptId = nextId;
    fixture.offer = null;
    pending.refresh();
    const waiting = await checkoutUntil(restored, read => read.canOpenBank && !read.view.pending && !read.view.busy);
    waiting.openBank();
    await checkoutUntil(restored, read => !read.view.busy && h.bankLinks.length === 1);
    assert.deepEqual(h.bankLinks, ["https://yoomoney.ru/checkout/synthetic"]);
    assert.equal(fixture.posts.length, 1);
    restored.unmount();
  });

  await t.test(`${lang}: old canceled status cannot release direct payment during a new card attempt`, async () => {
    reset();
    const { fixture, nextId } = checkoutFixture("retry");
    const s = open(Screen);
    await s.settle();
    const retry = await checkoutUntil(s, read => read.offer?.action === "retry");
    retry.choose();
    const confirmation = await checkoutUntil(s, read => read.view.selected !== null);
    confirmation.confirm();
    const stillPending = await checkoutUntil(s, read => read.view.confirmationState === "applied" && !read.view.busy);
    assert.equal(stillPending.canRepeat, false);
    assert.equal(findLeaf(s, "PayTripCard"), undefined);
    let reads = 0;
    const old = { ...bankReceipt("canceled"), payment_attempt_id: fixture.attemptId };
    const next = { ...bankReceipt("waiting_bank"), payment_attempt_id: nextId };
    h.bank = async () => reads++ === 0 ? old : next;
    fixture.offer = null;
    stillPending.refresh();
    await checkoutUntil(s, read => !read.view.pending && read.canOpenBank && !read.view.busy);
    assert.equal(findLeaf(s, "PayTripCard"), undefined);
    assert.equal(findLeaf(s, "RideshareCardPaymentSummary").props.read.payment.payment_attempt_id, nextId);
    assert.equal(fixture.posts.length, 1);
    s.unmount();
  });

  await t.test(`${lang}: a retained card confirmation never starts the next booking with identical terms`, async () => {
    reset();
    const { fixture } = checkoutFixture("start");
    const original = h.command;
    const posts = [];
    h.command = async (path, owner, options) => {
      if (path === "/bookings/43/card-payment/terms") return fixture.offer;
      if (options.method === "POST") posts.push(path);
      if (path === "/bookings/43/commands/v1/card-confirm") return { accepted: true };
      return original(path, owner, options);
    };
    const s = open(Screen);
    await s.settle();
    const available = await checkoutUntil(s, read => read.offer?.action === "start");
    available.choose();
    const retained = await checkoutUntil(s, read => read.view.selected !== null);
    h.bookingId = 43;
    s.render();
    await checkoutUntil(s, read => read.offer?.action === "start" && !read.view.selected && !read.view.busy);
    retained.confirm();
    for (let i = 0; i < 5; i++) {
      await new Promise(resolve => setImmediate(resolve));
      await s.settle();
    }
    assert.deepEqual(posts, []);
    s.unmount();
  });
  await t.test(`${lang}: an admitted card payment takes precedence and a canceled charge releases direct payment`, async () => {
    reset();
    h.receipt = async id => receipt(id, { card_payment_obligation: true });
    let status = "first_read_failed";
    h.bank = async (path, options) => {
      assert.equal(path, "/bookings/42/card-payment");
      assert.equal(options._generation, "A");
      assert.equal(options.cache, "no-store");
      if (status === "first_read_failed") throw new Error("offline");
      return bankReceipt(status);
    };
    const s = open(Screen); await s.settle();
    assert.equal(findLeaf(s, "PayTripCard"), undefined);
    const card = findLeaf(s, "RideshareCardPaymentSummary");
    assert.equal(card.props.read.phase, "error");
    status = "waiting_bank";
    card.props.read.refresh(); await s.settle();
    assert.equal(findLeaf(s, "RideshareCardPaymentSummary").props.read.payment.payment_status, "waiting_bank");
    assert.equal(findLeaf(s, "PayTripCard"), undefined);
    status = "canceled";
    card.props.read.refresh(); await s.settle();
    assert.ok(findLeaf(s, "PayTripCard"));
    assert.equal(findLeaf(s, "RideshareCardPaymentSummary").props.read.payment.payment_status, "canceled");
    assert.deepEqual(h.pays, []);
    s.unmount();
  });
  await t.test(`${lang}: a late private bank receipt cannot follow the old account to another booking`, async () => {
    reset();
    const held = deferred();
    h.bank = (path, options) => options._generation === "A" ? held.promise : Promise.resolve(bankReceipt());
    const s = open(Screen); await s.settle();
    h.generation = "B"; h.bookingId = 43;
    s.render(); await s.settle();
    held.resolve(bankReceipt("succeeded")); await s.settle();
    assert.equal(findLeaf(s, "RideshareCardPaymentSummary"), undefined);
    assert.equal(findLeaf(s, "PayTripCard").props.id, 43);
    assert.deepEqual(h.pays, []);
    s.unmount();
  });
  await t.test(`${lang}: receipt distinguishes own segment and parent ride, displays only my rating 1..5`, async () => {
    reset(); const s = open(Screen); await s.settle();
    assert.ok(text(s.tree).includes("Ургаза")); assert.ok(text(s.tree).includes("Бурибай"));
    assert.ok(text(s.tree).includes(lang === "ru" ? "Рейс водителя" : "Йөрөтөүсенең сәфәре"));
    assert.ok(text(s.tree).includes(lang === "ru" ? "Участок пассажира" : "Юлсының юл өлөшө"));
    assert.ok(text(s.tree).includes(lang === "ru" ? "Твоя оценка" : "Һинең баһаң")); assert.ok(text(s.tree).includes("4")); s.unmount();
  });
  await t.test(`${lang}: open driver receipt hides both stops when the server window expires`, async () => {
    reset();
    const deadline = { monotonic: performance.now() + 60_000, wall: Date.now() + 60_000 };
    h.receipt = async id => receipt(id, { role: "driver", completedContactDeadline: deadline });
    const s = open(Screen);
    await s.settle();
    assert.ok(text(s.tree).includes("Ургаза"));
    const realNow = performance.now;
    try {
      performance.now = () => deadline.monotonic;
      for (const expire of [...timers.values()]) expire();
      await s.settle();
      assert.match(text(s.tree), /Сибай.*Акъяр/);
      assert.doesNotMatch(text(s.tree), /Ургаза|Бурибай/);
      assert.equal(h.calls.filter(call => call.kind === "receipt").length, 1);
    } finally {
      performance.now = realNow;
      s.unmount();
    }
  });
  await t.test(`${lang}: driver receipt hides stale stops after sleep even with a stopped monotonic clock`, async () => {
    reset();
    const deadline = { monotonic: performance.now() + 3_600_000, wall: Date.now() + 60_000 };
    h.receipt = async id => receipt(id, { role: "driver", completedContactDeadline: deadline });
    const s = open(Screen);
    await s.settle();
    assert.match(text(s.tree), /Ургаза.*Бурибай/);
    const wallNow = Date.now;
    try {
      Date.now = () => deadline.wall;
      for (const resume of focusListeners) resume();
      await s.settle();
      assert.doesNotMatch(text(s.tree), /Ургаза|Бурибай/);
      Date.now = wallNow;
      s.render();
      assert.doesNotMatch(text(s.tree), /Ургаза|Бурибай/, "перевод часов не открывает тот же снимок");
      assert.equal(h.calls.filter(call => call.kind === "receipt").length, 1);
    } finally {
      Date.now = wallNow;
      s.unmount();
    }
  });
  await t.test(`${lang}: own completed rating is shown for each integer 1..5`, async () => {
    for (const stars of [1, 2, 3, 4, 5]) {
      reset(); h.receipt = async id => receipt(id, { my_stars: stars }); const s = open(Screen); await s.settle();
      const row = all(s.tree).find(n => n.props.className === "info-row" && text(n).includes(lang === "ru" ? "Твоя оценка" : "Һинең баһаң"));
      assert.ok(row, `Missing own rating ${stars}`); assert.ok(text(row).includes(String(stars))); s.unmount();
    }
  });
  await t.test(`${lang}: raw empty strings mean endpoints; NULL/absent never guesses a private segment; zero/bad rating is hidden`, async () => {
    for (const extra of [{ pickup_stop: "", dropoff_stop: "", my_stars: 5 }, { pickup_stop: null, dropoff_stop: "Бурибай", my_stars: 0 },
      { pickup_stop: "Ургаза", dropoff_stop: null, my_stars: null }, { pickup_stop: undefined, dropoff_stop: undefined, my_stars: 6 },
      { pickup_stop: null, dropoff_stop: null, my_stars: -1 }, { pickup_stop: null, dropoff_stop: null, my_stars: 2.5 }]) {
      reset(); h.receipt = async id => receipt(id, extra); const s = open(Screen); await s.settle();
      const out = text(s.tree), segmentLabel = lang === "ru" ? "Участок пассажира" : "Юлсының юл өлөшө", ratingLabel = lang === "ru" ? "Твоя оценка" : "Һинең баһаң";
      assert.equal(out.includes(segmentLabel), extra.pickup_stop === "" && extra.dropoff_stop === "");
      assert.equal(out.includes(ratingLabel), extra.my_stars === 5); s.unmount();
    }
  });
  await t.test(`${lang}: share and clipboard keep full parent route without stops, rating or tip phone`, async () => {
    reset(); const s = open(Screen); await s.settle(); await openSharePreview(s);
    const preview = all(s.tree).find(n => n.type === "p" && n.props.style?.whiteSpace === "pre-wrap");
    assert.ok(text(preview).includes("Сибай → Акъяр"));
    assert.equal(h.clips.length, 0);
    assert.equal(sendReceiptButton(s), undefined);
    await copyReceiptButton(s).props.onClick(); await s.settle();
    assert.deepEqual(h.clips, [text(preview)]);
    for (const privatePart of ["Ургаза", "Бурибай", "+70000000001", "PRIVATE-42", "Твоя оценка", "Һинең баһаң"]) assert.ok(!h.clips[0].includes(privatePart)); s.unmount();
  });
  for (const boundary of ["booking", "account", "same-user-login"]) for (const outcome of ["success", "error"]) {
    await t.test(`${lang}: held receipt ${outcome} after ${boundary} cannot replace current owner`, async () => {
      reset(); const held = deferred(); h.receipt = id => id === 42 && h.generation === "A" ? held.promise : Promise.resolve(receipt(id, { driver_name: "CURRENT" }));
      const s = open(Screen); s.render();
      if (boundary === "booking") h.bookingId = 43; else h.generation = boundary === "account" ? "B" : "A-new-login";
      s.render(); await s.settle(); assert.ok(text(s.tree).includes("CURRENT"));
      if (outcome === "success") held.resolve(receipt(42, { driver_name: "STALE-PRIVATE" })); else held.reject(new h.ApiError(500));
      await s.settle(); assert.ok(text(s.tree).includes("CURRENT")); assert.ok(!text(s.tree).includes("STALE-PRIVATE")); s.unmount();
    });
  }
  await t.test(`${lang}: cancelling native share never writes the clipboard`, async () => {
    reset(); h.share = async () => { throw new DOMException("Cancelled", "AbortError"); };
    const s = open(Screen); await s.settle(); await openSharePreview(s);
    assert.equal(h.shares.length, 0); assert.equal(h.clips.length, 0);
    await sendReceiptButton(s).props.onClick(); await s.settle();
    assert.equal(h.shares.length, 1); assert.equal(h.clips.length, 0);
    assert.ok(!text(s.tree).includes(lang === "ru" ? "Скопировано" : "Күсерелде"));
    s.unmount();
  });
  await t.test(`${lang}: send and copy use the last displayed receipt, even when the formatter changes`, async () => {
    reset();
    h.share = async () => { throw new Error("native menu unavailable"); };
    h.receiptDateLabel = lang === "ru" ? "Сегодня" : "Бөгөн";
    h.receipt = async id => receipt(id, {
      amount: 525,
      detour_fare_agreement: {
        version: "synthetic", unit_rubles: 175, paid_seats: 3, traveler_count: 2, baggage_seats: 1,
        section_rubles: 525, detour_rubles: 7, total_rubles: 532, pay_method: "negotiate",
        agreed_at: "2030-01-02T09:00:00Z", current: true,
      },
    });
    const s = open(Screen); await s.settle(); await openSharePreview(s);
    const preview = all(s.tree).find(n => n.type === "p" && n.props.style?.whiteSpace === "pre-wrap");
    assert.deepEqual(text(preview).split("\n").slice(-2), lang === "ru"
      ? ["Сумма в записи о поездке · 525 ₽", "Согласованная сумма · 532 ₽"]
      : ["Сәфәр яҙмаһындағы сумма · 525 ₽", "Килешелгән сумма · 532 ₽"]);
    assert.deepEqual(h.shares, []);
    assert.deepEqual(h.clips, []);
    const send = sendReceiptButton(s).props.onClick;
    const copy = copyReceiptButton(s).props.onClick;
    h.receiptDateLabel = "different date";
    await send();
    await copy();
    assert.deepEqual(h.shares.map(data => data.text), [text(preview)]);
    assert.deepEqual(h.clips, [text(preview)]);
    s.unmount();
  });
  await t.test(`${lang}: native share failure shows a message without copying`, async () => {
    reset(); h.share = async () => { throw new Error("native menu unavailable"); };
    const s = open(Screen); await s.settle(); await openSharePreview(s);
    await sendReceiptButton(s).props.onClick(); await s.settle();
    assert.equal(h.shares.length, 1);
    assert.equal(h.clips.length, 0);
    assert.ok(text(s.tree).includes(lang === "ru" ? "Не удалось открыть меню отправки." : "Ебәреү менюһын асып булманы."));
    s.unmount();
  });
  await t.test(`${lang}: stale callbacks never start share/thanks/payment/reload under new session or booking`, async () => {
    for (const boundary of ["booking", "account", "same-user-login", "account-no-render"]) {
      reset(); h.share = async () => {}; const s = open(Screen); await s.settle(); await openSharePreview(s);
      const share = sendReceiptButton(s).props.onClick, copy = copyReceiptButton(s).props.onClick, thanks = thanksButton(s).props.onClick;
      const payProps = findLeaf(s, "PayTripCard").props;
      if (boundary === "booking") h.bookingId = 43; else h.generation = boundary === "account" ? "B" : "A-new-login";
      if (boundary !== "account-no-render") { s.render(); await s.settle(); }
      const before = h.calls.length;
      share(); copy(); thanks(); payProps.onPaid();
      const pay = open(Pay, payProps); pay.render(); button(pay.tree, lang === "ru" ? "Наличными" : "Наличный менән").props.onClick(); await pay.settle(); await s.settle();
      assert.equal(h.calls.length, before); assert.equal(h.thanks.length, 0); assert.equal(h.clips.length, 0); assert.equal(h.shares.length, 0); assert.equal(h.pays.length, 0);
      pay.unmount(); s.unmount();
    }
  });
  await t.test(`${lang}: retained manual retry and delayed tip are owned, and failed refresh removes old private card`, async () => {
    reset(); h.receipt = async () => { throw new h.ApiError(500); }; const s = open(Screen); await s.settle();
    const retry = findLeaf(s, "ErrorState").props.onRetry;
    h.bookingId = 43; h.receipt = async id => receipt(id, { driver_name: "CURRENT" }); s.render(); await s.settle();
    const before = h.calls.length; retry(); await s.settle(); assert.equal(h.calls.length, before); assert.ok(text(s.tree).includes("CURRENT"));
    const refresh = findLeaf(s, "PayTripCard").props.onPaid; h.receipt = async () => { throw new h.ApiError(500); }; refresh(); await s.settle();
    assert.ok(findLeaf(s, "ErrorState")); assert.ok(!text(s.tree).includes("CURRENT")); assert.ok(!findLeaf(s, "SbpPay")); s.unmount();
    reset(); const tipHeld = deferred(); h.tip = () => tipHeld.promise; const a = open(Screen); await a.settle();
    h.bookingId = 43; h.tip = async () => ({ already_thanked: false, money: null }); a.render(); await a.settle();
    tipHeld.resolve({ already_thanked: true, money: { sbp: "+70000000001", name: "STALE-TIP" } }); await a.settle();
    assert.ok(!findLeaf(a, "SbpPay")); assert.ok(!text(a.tree).includes("STALE-TIP")); a.unmount();
  });
  await t.test(`${lang}: share rejection after owner change must not fall back to clipboard or show copied`, async () => {
    reset(); const held = deferred(); h.share = () => held.promise; const s = open(Screen); await s.settle();
    await openSharePreview(s); sendReceiptButton(s).props.onClick();
    assert.equal(h.shares.length, 1);
    h.generation = "B"; s.render(); await s.settle();
    held.reject(Error("cancelled")); await s.settle(); assert.equal(h.clips.length, 0);
    assert.ok(!text(s.tree).includes(lang === "ru" ? "Скопировано" : "Күсерелде")); s.unmount();
  });
  await t.test(`${lang}: completed child payment after owner change does not redirect, remember or reload`, async () => {
    reset(); const s = open(Screen); await s.settle(); const props = findLeaf(s, "PayTripCard").props;
    const held = deferred(); h.pay = () => held.promise; window.location.href = "";
    const pay = open(Pay, props); pay.render(); button(pay.tree, lang === "ru" ? "Наличными" : "Наличный менән").props.onClick();
    h.generation = "B"; s.render(); await s.settle(); const before = h.calls.length;
    held.resolve({ confirmation_url: "https://example.invalid/fixture", payment_id: "synthetic" }); await pay.settle(); await s.settle();
    assert.equal(h.calls.length, before); assert.equal(window.location.href, ""); assert.equal(h.remembered.length, 0); pay.unmount(); s.unmount();
  });
  await t.test(`${lang}: manual reload success/error is cancelled across booking, account and same-user new login`, async () => {
    for (const boundary of ["booking", "account", "same-user-login"]) for (const outcome of ["success", "error"]) {
      reset(); h.receipt = async () => { throw new h.ApiError(500); }; const s = open(Screen); await s.settle();
      const held = deferred(); h.receipt = () => held.promise; findLeaf(s, "ErrorState").props.onRetry(); await s.settle();
      const reload = h.calls.filter(c => c.kind === "receipt").at(-1);
      if (boundary === "booking") h.bookingId = 43; else h.generation = boundary === "account" ? "B" : "A-new-login";
      h.receipt = async id => receipt(id, { driver_name: "CURRENT-RELOAD" }); s.render(); await s.settle();
      assert.equal(reload.signal.aborted, true);
      if (outcome === "success") held.resolve(receipt(42, { driver_name: "STALE-RELOAD" })); else held.reject(new h.ApiError(500));
      await s.settle(); assert.ok(text(s.tree).includes("CURRENT-RELOAD")); assert.ok(!text(s.tree).includes("STALE-RELOAD")); s.unmount();
    }
  });
  await t.test(`${lang}: late tip success/error cannot replace or clear current owner's phone`, async () => {
    for (const outcome of ["success", "error"]) {
      reset(); const held = deferred(); h.tip = () => held.promise; const s = open(Screen); await s.settle();
      h.generation = "B"; h.tip = async () => ({ already_thanked: false, money: { sbp: "+70000000002", name: "CURRENT-TIP" } }); s.render(); await s.settle();
      assert.equal(findLeaf(s, "SbpPay").props.phone, "+70000000002");
      if (outcome === "success") held.resolve({ already_thanked: true, money: { sbp: "+70000000001", name: "STALE-TIP" } }); else held.reject(new h.ApiError(500));
      await s.settle(); assert.equal(findLeaf(s, "SbpPay").props.phone, "+70000000002"); s.unmount();
    }
  });
  await t.test(`${lang}: held thanks and clipboard completion cannot update a new owner; unmounted buttons cannot act`, async () => {
    reset(); const thanksHeld = deferred(), clipboardHeld = deferred(); h.thank = () => thanksHeld.promise; h.clip = () => clipboardHeld.promise;
    const s = open(Screen); await s.settle(); await openSharePreview(s);
    const oldShare = copyReceiptButton(s).props.onClick, oldThanks = thanksButton(s).props.onClick, oldPay = findLeaf(s, "PayTripCard").props;
    oldThanks(); oldShare(); h.generation = "B"; s.render(); await s.settle();
    thanksHeld.resolve({}); clipboardHeld.resolve(); await s.settle();
    assert.ok(!text(s.tree).includes(lang === "ru" ? "Рәхмәт сказан" : "Рәхмәт әйтелде"));
    assert.ok(!text(s.tree).includes(lang === "ru" ? "Скопировано" : "Күсерелде"));
    s.unmount(); const before = h.calls.length; oldShare(); oldThanks(); oldPay.onPaid(); await new Promise(setImmediate);
    assert.equal(h.calls.length, before); assert.equal(h.thanks.length, 1); assert.equal(h.clips.length, 1);
  });
  await t.test(`${lang}: retained tip-phone copy and bank link cannot act for an old receipt owner`, async () => {
    reset(); const s = open(Screen); await s.settle(); const props = findLeaf(s, "SbpPay").props;
    const tip = open(Sbp, props); tip.render();
    const copy = button(tip.tree, lang === "ru" ? "Копировать" : "Күсереү").props.onClick;
    const bankLink = all(tip.tree).find(n => n.type === "a");
    h.generation = "B"; s.render(); await s.settle();
    await copy(); assert.equal(h.clips.length, 0);
    let prevented = false; bankLink.props.onClick?.({ preventDefault() { prevented = true; } }); assert.equal(prevented, true);
    tip.unmount(); s.unmount();
  });
  await t.test(`${lang}: current tip copy works; delayed clipboard result cannot show old-owner copied state`, async () => {
    reset(); const s = open(Screen); await s.settle(); const props = findLeaf(s, "SbpPay").props;
    const tip = open(Sbp, props); tip.render();
    await button(tip.tree, lang === "ru" ? "Копировать" : "Күсереү").props.onClick(); await tip.settle();
    assert.deepEqual(h.clips, ["+70000000001"]); assert.ok(text(tip.tree).includes(lang === "ru" ? "Скопировано" : "Күсерелде"));
    tip.unmount(); const held = deferred(); h.clip = () => held.promise; const late = open(Sbp, props); late.render();
    const pending = button(late.tree, lang === "ru" ? "Копировать" : "Күсереү").props.onClick();
    h.generation = "B"; s.render(); await s.settle(); held.resolve(); await pending; await late.settle();
    assert.ok(!text(late.tree).includes(lang === "ru" ? "Скопировано" : "Күсерелде")); late.unmount(); s.unmount();
  });
}
await t.test("taxi cash uses checked wire payment with one POST even after 401", async () => {
  const bundle = await build({
    stdin: {
      contents: "export { initializeSessionStorage } from './src/api/client'; export { payInstantOrder } from './src/api/wallet';",
      resolveDir: fileURLToPath(new URL("../", import.meta.url)),
      loader: "ts",
    },
    bundle: true, write: false, format: "esm", platform: "node",
    define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: "https://taxi-receipt.test" }) },
  });
  const token = "header." + Buffer.from(JSON.stringify({ sub: "7" })).toString("base64url") + ".sig";
  const values = new Map([
    ["yuldash.session", "taxi-wire-owner"], ["yuldash.token", token], ["yuldash.refresh", "fixture-refresh"],
  ]);
  const saved = { fetch: globalThis.fetch, localStorage: globalThis.localStorage, indexedDB: globalThis.indexedDB };
  globalThis.indexedDB = new IDBFactory();
  globalThis.localStorage = {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
  try {
    const api = await import("data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64"));
    await api.initializeSessionStorage();
    const posts = [];
    globalThis.fetch = async (url, options) => {
      posts.push({ url, method: options.method, redirect: options.redirect, body: JSON.parse(options.body) });
      return new Response("{}", { status: 401 });
    };
    const scope = { owner: { generation: "taxi-wire-owner", userId: 7 }, signal: new AbortController().signal };
    await assert.rejects(api.payInstantOrder(42, "cash", { ...scope, allowAttempt: async () => false }),
      { status: 409, code: "command_scope_changed" });
    assert.equal(posts.length, 0);
    await assert.rejects(api.payInstantOrder(42, "cash", { ...scope, allowAttempt: async () => true }), { status: 401 });
    assert.deepEqual(posts, [{
      url: "https://taxi-receipt.test/instant/orders/42/pay", method: "POST", redirect: "error",
      body: { method: "cash_if_clear" },
    }]);
  } finally {
    Object.assign(globalThis, saved);
  }
});

t.done();
