import { IDBFactory } from 'fake-indexeddb';
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";
import { LOGIN_METHODS_CACHE_KEY, cachedLoginMethods, cacheLoginMethods, normalizeLoginMethods } from "../src/utils/loginMethods.js";
import { createLoginFlow, nextNeedPhone } from "../src/utils/loginFlow.js";

const t = checker();
const h = globalThis.__honestPromises = {};
const read = path => readFileSync(new URL("../" + path, import.meta.url), "utf8");
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
const storage = new Map();
globalThis.localStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) };
globalThis.document = { visibilityState: "visible", addEventListener: (name, fn) => { h.visible = fn; }, removeEventListener: () => { h.visible = null; } };
globalThis.window = { open: () => {}, location: { pathname: "/login", href: "" } };

await t.test("cache: unknown methods and duplicates cannot create extra login buttons", () => {
  assert.deepEqual(normalizeLoginMethods(["unknown", "telegram", "sms", "sms"]), ["sms", "telegram"]);
  assert.equal(normalizeLoginMethods({ methods: [] }), null);
  assert.deepEqual(cachedLoginMethods(localStorage), ["telegram"]);
  cacheLoginMethods(localStorage, []);
  assert.deepEqual(cachedLoginMethods(localStorage), [], "empty server list is a real cached state");
  storage.set(LOGIN_METHODS_CACHE_KEY, "{broken");
  assert.deepEqual(cachedLoginMethods(localStorage), ["telegram"]);
  assert.deepEqual(cachedLoginMethods({ getItem() { throw Error("blocked"); } }), ["telegram"]);
  cacheLoginMethods({ setItem() { throw Error("blocked"); } }, ["sms"]);
});

const clientMock = `export const isAccountSession=()=>true,API_BASE="https://api.example.test";export class ApiError extends Error {constructor(status,message='fixture',code=''){super(message);this.status=status;this.code=code;}}globalThis.__honestPromises.ApiError=ApiError;
export const getSessionGeneration=()=>'guest',apiPost=async()=>({});`;
const authMock = `export const TELEGRAM_BOT='fixture',lastLoginMethods=()=>globalThis.__honestPromises.cached??['telegram'];
export const fetchLoginMethods=async()=>{const h=globalThis.__honestPromises;h.loads++;if(h.offline)throw Error('offline');return h.held?h.held.promise:h.methods;};
export const tgStart=async()=>({request_id:'synthetic'}),tgVerify=async()=>{const h=globalThis.__honestPromises;if(h.disabled)throw new h.ApiError(403,h.message,'login_method_disabled');return {};};
export const requestSmsCode=async()=>({sent:true}),verifySmsCode=async()=>({}),telegramChatUrl=()=>'',telegramStartUrl=()=>'';`;
const loginMocks = lang => ({
  "/i18n/lang": langMock(lang), "/api/client": clientMock, "/api/auth": authMock,
  "/auth/AuthProvider": "export const useAuth=()=>({login(){}});",
  "react-router-dom": "export const useNavigate=()=>()=>{},useLocation=()=>({});",
});
function reset() { Object.assign(h, { methods: ["telegram"], cached: ["telegram"], loads: 0, offline: false, held: null, disabled: false, message: "" }); }

for (const lang of ["ru", "ba"]) {
  const Login = await bundleComponent("src/screens/LoginScreen.tsx", { mocks: loginMocks(lang), real: ["/utils/loginFlow"] });
  for (const methods of [["telegram"], ["sms", "telegram"], [], ["vk"], ["unknown"]]) {
    await t.test(`${lang}: actual login renders only server methods ${JSON.stringify(methods)}`, async () => {
      reset(); h.methods = methods;
      const s = mount(Login); await s.settle();
      assert.equal(!!button(s.tree, lang === "ru" ? "Войти через Telegram" : "Telegram аша инеү"), methods.includes("telegram"));
      assert.equal(!!button(s.tree, lang === "ru" ? "Войти по номеру" : "Телефон номеры аша"), methods.includes("sms"));
      const empty = !methods.some(method => ["sms", "telegram"].includes(method));
      assert.equal(text(s.tree).includes(lang === "ru" ? "Вход временно недоступен" : "Инеү ваҡытлыса мөмкин түгел"), empty);
      if (empty) assert.ok(button(s.tree, lang === "ru" ? "Повторить" : "Ҡабатлау"));
      s.unmount();
    });
  }
  await t.test(`${lang}: initial loading, network fallback and visible-page refresh keep an entrance`, async () => {
    reset(); h.held = deferred();
    const s = mount(Login); s.render();
    assert.ok(all(s.tree).some(n => n.props.className === "skeleton-card"));
    assert.ok(!button(s.tree, lang === "ru" ? "Войти через Telegram" : "Telegram аша инеү"));
    h.held.reject(Error("offline")); await s.settle();
    assert.ok(button(s.tree, lang === "ru" ? "Войти через Telegram" : "Telegram аша инеү"));
    assert.ok(text(s.tree).includes(lang === "ru" ? "Не получилось обновить" : "яңыртып булманы"));
    h.held = null; h.methods = ["sms", "telegram"]; h.visible(); await s.settle();
    assert.ok(button(s.tree, lang === "ru" ? "Войти по номеру" : "Телефон номеры аша"));
    assert.equal(h.loads, 2); s.unmount();
  });
  await t.test(`${lang}: disabled Telegram shows server message and refreshes methods, without phone-required story`, async () => {
    reset(); const s = mount(Login); await s.settle();
    await button(s.tree, lang === "ru" ? "Войти через Telegram" : "Telegram аша инеү").props.onClick(); await s.settle();
    const input = all(s.tree).find(n => n.type === "input" && n.props.autoComplete === "one-time-code");
    input.props.onChange({ target: { value: "123456" } }); await s.settle();
    h.disabled = true; h.methods = []; h.message = lang === "ru" ? "Этот способ входа сейчас выключен." : "Был инеү ысулы хәҙер һүндерелгән.";
    await button(s.tree, lang === "ru" ? "Войти" : "Инеү").props.onClick(); await s.settle();
    assert.equal(h.loads, 2);
    assert.ok(text(s.tree).includes(h.message));
    assert.ok(!text(s.tree).includes(lang === "ru" ? "Для безопасности нужен номер" : "Хәүефһеҙлек өсөн номер кәрәк"));
    s.unmount();
  });
  const Pay = await bundleComponent("src/components/PayTripCard.tsx", { real: ["/utils/bookingCommandStore"], mocks: {
    "/i18n/lang": langMock(lang), "/api/client": clientMock,
    "/auth/AuthProvider": 'export const useAuth=()=>({user:{id:12,created_at:"2026-01-01T00:00:00Z"}});',
    "react-router-dom": "export const Link='Link';",
    "/api/wallet": `export const payBooking=async(id,method)=>{globalThis.__honestPromises.pays.push({id,method});return {ok:true};};
    export const payInstantOrder=async(_id,_method,scope)=>{const ErrorClass=globalThis.__honestPromises.ApiError;
    if(!await scope.allowAttempt()) throw new ErrorClass(409,'fixture','command_scope_changed');
    throw new ErrorClass(503);};`,
  } });
  await t.test(`${lang}: booking never displays a bank button and cash still records the agreement`, async () => {
    h.pays = [];
    const s = mount(Pay, { kind: "booking", id: 42, amountLabel: "450 ₽" }); await s.settle();
    assert.ok(!button(s.tree, lang === "ru" ? "Картой" : "Карта менән"));
    assert.ok(!button(s.tree, "СБП"));
    assert.ok(text(s.tree).includes(lang === "ru" ? "Это отметка, а не платёж" : "Был түләү түгел"));
    await button(s.tree, lang === "ru" ? "Наличными" : "Наличный менән").props.onClick(); await s.settle();
    assert.deepEqual(h.pays, [{ id: 42, method: "cash" }]); s.unmount();
  });
  await t.test(`${lang}: order keeps bank buttons but 503 explains the current refusal`, async () => {
    globalThis.indexedDB = new IDBFactory();
    const s = mount(Pay, { kind: "order", id: 42, amountLabel: "450 ₽" }); await s.settle();
    await button(s.tree, lang === "ru" ? "Картой" : "Карта менән").props.onClick(); await s.settle();
    assert.ok(text(s.tree).includes(lang === "ru" ? "Оплата картой сейчас недоступна" : "Карта менән түләү хәҙер мөмкин түгел"));
    assert.ok(!button(s.tree, lang === "ru" ? "Картой" : "Карта менән")); s.unmount();
  });
  const Feed = await bundleComponent("src/screens/RequestsFeedScreen.tsx", { real: ["/components/PartialFeedNotice", "/utils/format", "/utils/serverTime"], mocks: {
    "/i18n/lang": langMock(lang), "/api/client": clientMock,
    "/api/driver": "export const fetchDriverRides=async()=>{const h=globalThis.__honestPromises;h.ownRideReads++;return h.ownRides??[{status:'active'}];};",
    "/auth/AuthProvider": "export const useAuth=()=>({user:{id:8,role:'driver'}});",
    "/api/requests": "export const fetchChildRestraintOffer=()=>{};export const fetchMyResponses=async()=>[],withdrawResponse=async()=>({ok:true}),fetchRequestsFeed=async()=>({items:globalThis.__honestPromises.feedItems,partial:globalThis.__honestPromises.partial}),respondToRequest=async()=>({});",
  } });
  await t.test(`${lang}: request feed distinguishes all three completed search states`, async () => {
    const Notice = await bundleComponent("src/components/PartialFeedNotice.tsx", { mocks: { "/i18n/lang": langMock(lang) } });
    const emptyText = lang === "ru" ? "Заявок пока нет" : "Әлегә заявкалар юҡ";
    const onRouteText = lang === "ru" ? "По твоим маршрутам заявок пока нет" : "Һинең юлдарың буйынса әлегә заявкалар юҡ";
    const limitedText = lang === "ru" ? "В просмотренной части совпадений нет" : "Ҡаралған өлөштә тап килгәндәре юҡ";
    const shortText = lang === "ru" ? "Показаны не все результаты" : "Бөтә һөҙөмтәләр ҙә күрһәтелмәгән";
    for (const [partial, items] of [[false, []], [true, []], [true, [{ id: 42, from_city: "Баймак", to_city: "Ургаза", prefs: [], seats: 1 }]]]) {
      Object.assign(h, { partial, feedItems: items });
      const s = mount(Feed); await s.settle();
      assert.equal(text(s.tree).includes(emptyText), !partial);
      assert.equal(text(s.tree).includes("Баймак"), items.length > 0);
      const notices = all(s.tree).filter(n => typeof n.type === "function" && n.type.name === "PartialFeedNotice");
      assert.equal(notices.length, Number(partial));
      if (partial && items.length === 0) {
        button(s.tree, lang === "ru" ? "По пути" : "Юл ыңғайында").props.onClick();
        await s.settle();
        assert.ok(!text(s.tree).includes(onRouteText));
        const showAll = button(s.tree, lang === "ru" ? "Все заявки" : "Бөтә заявкалар");
        assert.ok(showAll);
        assert.equal(all(s.tree).filter(n => typeof n.type === "function" && n.type.name === "PartialFeedNotice").length, 1);
        showAll.props.onClick(); await s.settle();
        assert.ok(!button(s.tree, lang === "ru" ? "Все заявки" : "Бөтә заявкалар"));
      }
      s.unmount();
      if (partial) {
        assert.equal(Boolean(notices[0].props.empty), items.length === 0);
        const n = mount(Notice, notices[0].props); n.render();
        assert.ok(text(n.tree).includes(items.length === 0 ? limitedText : shortText)); n.unmount();
      }
    }
  });
  await t.test(`${lang}: today filters by the device day, keeps the partial notice and resets to all`, async () => {
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const yesterday = new Date(start.getTime() - 1);
    const tomorrow = new Date(start); tomorrow.setDate(start.getDate() + 1);
    const place = lang === "ru" ? "Сегодня" : "Бөгөн";
    const none = lang === "ru" ? "Подходящих заявок нет" : "Ярашлы заявкалар юҡ";
    const fixture = (id, from_city, desired_at) => ({ id, from_city, to_city: "Ургаза", desired_at, prefs: [], seats: 1 });
    const outside = [fixture(1, "До полуночи", yesterday.toISOString()), fixture(2, "Завтра", tomorrow.toISOString()),
      fixture(3, "Нет даты", null), fixture(4, "Неверная дата", "invalid")];
    for (const partial of [true, false]) {
      for (const inside of [[], [fixture(5, "Сегодняшняя", start.toISOString().replace(/Z$/, ""))]]) {
        Object.assign(h, { partial, feedItems: [...outside, ...inside] });
        const page = mount(Feed); await page.settle();
        button(page.tree, place).props.onClick(); await page.settle();
        assert.equal(button(page.tree, place).props["aria-pressed"], true);
        assert.ok(text(page.tree).includes(lang === "ru" ? "Сначала — те, кто действительно по пути." : "Тәүҙә — ысынлап юл ыңғайында булғандар."));
        const rows = all(page.tree).filter(n => n.type === "article");
        assert.equal(rows.length, inside.length);
        if (inside.length) assert.ok(text(rows[0]).includes("Сегодняшняя"));
        const notices = all(page.tree).filter(n => n.type?.name === "PartialFeedNotice");
        assert.equal(notices.length, Number(partial));
        if (partial) assert.equal(notices[0].props.empty ?? false, !inside.length);
        assert.equal(text(page.tree).includes(none), !partial && !inside.length);
        const reset = button(page.tree, inside.length ? (lang === "ru" ? "Все" : "Бөтәһе") : (lang === "ru" ? "Все заявки" : "Бөтә заявкалар"));
        reset.props.onClick(); await page.settle();
        assert.equal(all(page.tree).filter(n => n.type === "article").length, outside.length + inside.length);
        page.unmount();
      }
    }
  });
  await t.test(`${lang}: only a complete empty route search can explain that the driver has no rides`, async () => {
    Object.assign(h, { ownRides: [], feedItems: [] });
    const noRide = lang === "ru" ? "Нет опубликованных рейсов" : "Баҫтырылған сәфәрҙәр юҡ";
    for (const partial of [true, false]) {
      h.partial = partial;
      h.ownRideReads = 0;
      const page = mount(Feed); await page.settle();
      button(page.tree, lang === "ru" ? "По пути" : "Юл ыңғайында").props.onClick(); await page.settle();
      assert.equal(text(page.tree).includes(noRide), !partial);
      assert.ok(text(page.tree).includes(lang === "ru" ? "Посадка и высадка идут по порядку остановок" : "Ултырыу һәм төшөү һинең сәфәр туҡталыштары тәртибендә."));
      assert.equal(h.ownRideReads, partial ? 0 : 1);
      assert.ok(button(page.tree, lang === "ru" ? "Все заявки" : "Бөтә заявкалар"));
      page.unmount();
    }
    delete h.ownRides;
  });
  await t.test(`${lang}: legacy route cards without preferences or time keep the offer action`, async () => {
    const card = { id: 7, matched_ride_id: 9, from_city: "Уфа", to_city: "Баймак", seats: 2 };
    for (const item of [card, { ...card, prefs: null }]) {
      Object.assign(h, { partial: true, feedItems: [item] });
      const page = mount(Feed);
      try {
        await page.settle();
        button(page.tree, lang === "ru" ? "По пути" : "Юл ыңғайында").props.onClick();
        await page.settle();
        const row = all(page.tree).find(node => node.type === "article");
        assert.ok(text(row).includes(lang === "ru" ? "Время по договорённости" : "Ваҡытты килешеп"));
        assert.ok(button(row, lang === "ru" ? "Предложить поездку" : "Сәфәр тәҡдим итеү"));
      } finally { page.unmount(); }
    }
  });
  await t.test(`${lang}: a legacy driver ride without status cannot establish that there are no rides`, async () => {
    Object.assign(h, { partial: false, feedItems: [], ownRides: [{ id: 17 }], ownRideReads: 0 });
    const page = mount(Feed);
    try {
      await page.settle();
      button(page.tree, lang === "ru" ? "По пути" : "Юл ыңғайында").props.onClick();
      await page.settle();
      assert.equal(h.ownRideReads, 1);
      assert.ok(text(page.tree).includes(lang === "ru" ? "По твоим маршрутам заявок пока нет" : "Һинең юлдарың буйынса әлегә заявкалар юҡ"));
    } finally { page.unmount(); delete h.ownRides; }
  });
  const matchingMocks = {
    "/i18n/lang": langMock(lang), "/api/client": clientMock,
    "react-router-dom": "export const useNavigate=()=>()=>{},useParams=()=>({id:'22'});",
    "/api/requests": "export const fetchMatchRides=async()=>({items:[],partial:globalThis.__honestPromises.partial}),fetchMyRequests=async()=>[{id:22,status:'active',from_city:'Сибай',to_city:'Акъяр',seats:1}],fetchRequestResponses=async()=>[],isResponseBookingId=()=>false,cancelRequest=async()=>({}),acceptResponse=async()=>({}),counterOffer=async()=>({}),declineResponse=async()=>({}),parseBargainHistory=()=>[];",
  };
  const MyRequests = await bundleComponent("src/screens/MyRequestsScreen.tsx", { mocks: matchingMocks });
  const Responses = await bundleComponent("src/screens/RequestResponsesScreen.tsx", { mocks: matchingMocks });
  await t.test(`${lang}: both matching surfaces distinguish incomplete and complete empty results`, async () => {
    const emptyText = lang === "ru" ? "Пока нет совпадений" : "Әлегә тап килгәне юҡ";
    for (const partial of [false, true]) {
      h.partial = partial;
      const outer = mount(MyRequests); await outer.settle();
      const section = all(outer.tree).find(n => typeof n.type === "function" && n.type.name === "MatchingRidesSection");
      assert.ok(section); outer.unmount();
      const matches = mount(section.type, section.props); await matches.settle();
      const matchingNotice = all(matches.tree).find(n => n.type === "PartialFeedNotice");
      assert.equal(Boolean(matchingNotice), partial);
      if (partial) assert.equal(matchingNotice.props.empty, true);
      assert.equal(text(matches.tree).includes(emptyText), !partial);
      matches.unmount();
      const responses = mount(Responses); await responses.settle();
      const responseNotice = all(responses.tree).find(n => n.type === "PartialFeedNotice");
      assert.equal(Boolean(responseNotice), partial);
      if (partial) assert.equal(responseNotice.props.empty, true);
      assert.equal(text(responses.tree).includes(emptyText), !partial);
      responses.unmount();
    }
  });
}

await t.test("no configured bot: Telegram button is absent even if cached/server list includes it", async () => {
  reset();
  const Login = await bundleComponent("src/screens/LoginScreen.tsx", { mocks: { ...loginMocks("ru"), "/api/auth": authMock.replace("TELEGRAM_BOT='fixture'", "TELEGRAM_BOT=''") }, real: ["/utils/loginFlow"] });
  const s = mount(Login); await s.settle();
  assert.ok(!button(s.tree, "Войти через Telegram")); assert.ok(text(s.tree).includes("Вход временно недоступен")); s.unmount();
});

const apiBuild = await build({ stdin: { contents: "export * from './src/api/client';export {fetchLoginMethods,lastLoginMethods} from './src/api/auth';export {acceptResponse,fetchRequestsFeed,fetchMatchRides} from './src/api/requests';export {fetchDriverRides} from './src/api/driver';", resolveDir: fileURLToPath(new URL("../", import.meta.url)), loader: "ts" }, bundle: true, write: false, format: "esm", platform: "node", define: { "import.meta.env": "{}" } });
const api = await import("data:text/javascript;base64," + Buffer.from(apiBuild.outputFiles[0].text).toString("base64"));
await t.test("public login methods omit Authorization, cache empty/known list and surface transport errors", async () => {
  globalThis.indexedDB = new IDBFactory();
  await api.setSession("synthetic-access", "synthetic-refresh");
  globalThis.fetch = async (url, init) => {
    assert.ok(String(url).endsWith("/config/login-methods")); assert.ok(!init.headers.Authorization);
    return new Response(JSON.stringify({ methods: ["unknown", "sms", "telegram", "sms"] }), { status: 200 });
  };
  assert.deepEqual(await api.fetchLoginMethods(), ["sms", "telegram"]);
  assert.deepEqual(api.lastLoginMethods(), ["sms", "telegram"]);
  globalThis.fetch = async () => new Response(JSON.stringify({ methods: [] }), { status: 200 });
  assert.deepEqual(await api.fetchLoginMethods(), []); assert.deepEqual(api.lastLoginMethods(), []);
  globalThis.fetch = async () => { throw Error("offline"); };
  await assert.rejects(api.fetchLoginMethods(), error => error.status === 0);
  assert.deepEqual(api.lastLoginMethods(), []);
});
await t.test("ApiError preserves the code and rejects unrelated/legacy codes distinctly", async () => {
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: { ru: "Способ выключен", ba: "Ысул һүндерелгән", code: "login_method_disabled" } }), { status: 403 });
  await assert.rejects(api.apiGet("/synthetic", { auth: false }), error => error instanceof api.ApiError && error.status === 403 && error.code === "login_method_disabled" && error.message === "Способ выключен");
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: "phone_required" }), { status: 403 });
  await assert.rejects(api.apiGet("/synthetic", { auth: false }), error => error.code === "");
});
await t.test("accepting an offer requires a positive booking ID within the Android integer range", async () => {
  let attempts = 0;
  function respond(body) {
    globalThis.fetch = async (url, init) => {
      attempts++;
      assert.equal(new URL(url).pathname, "/responses/9/accept");
      assert.equal(init.method, "POST");
      assert.deepEqual(JSON.parse(init.body), { offer_version: "a".repeat(32) });
      return new Response(body, { status: 200 });
    };
  }
  const invalid = ["{}", "null", '{"booking_id":null}', '{"booking_id":"42"}', '{"booking_id":true}',
    '{"booking_id":0}', '{"booking_id":-1}', '{"booking_id":42.5}',
    '{"booking_id":2147483648}', '{"booking_id":4294967297}'];
  for (const body of invalid) {
    respond(body);
    await assert.rejects(api.acceptResponse(9, "a".repeat(32)), TypeError, body);
  }
  for (const [wire, expected] of [["1", 1], ["42.0", 42], ["2147483647", 2147483647]]) {
    respond('{"booking_id":' + wire + '}');
    assert.deepEqual(await api.acceptResponse(9, "a".repeat(32)), { booking_id: expected });
  }
  await assert.rejects(api.acceptResponse(9, null), TypeError);
  assert.equal(attempts, invalid.length + 3);
});
await t.test("HTTP header reaches typed feed and matching results without changing JSON list", async () => {
  for (const partial of [false, true]) {
    globalThis.fetch = async () => new Response(JSON.stringify([{ id: 42 }]), { status: 200, headers: partial ? { "X-Yuldash-Partial": "1" } : {} });
    assert.deepEqual(await api.fetchRequestsFeed(undefined, true), { items: [{ id: 42 }], partial });
    assert.deepEqual(await api.fetchMatchRides(7), { items: [{ id: 42 }], partial });
  }
});

await t.test("malformed request feeds and driver ride lists reject without becoming empty results", async () => {
  for (const body of [{}, { items: null }, { items: {} }, [null], [42], null]) {
    globalThis.fetch = async () => new Response(JSON.stringify(body));
    await assert.rejects(api.fetchRequestsFeed(undefined, true), TypeError);
    await assert.rejects(api.fetchDriverRides(), TypeError);
  }
  for (const header of [false, true]) for (const flag of [false, true]) {
    const rows = [{ id: 17 }];
    globalThis.fetch = async () => new Response(JSON.stringify({ items: rows, _partial: flag }), {
      headers: header ? { "X-Yuldash-Partial": "1" } : {},
    });
    assert.deepEqual(await api.fetchRequestsFeed(undefined, true), { items: rows, partial: header || flag });
    assert.deepEqual(await api.fetchDriverRides(), rows);
  }
});

await t.test("all login operations handle disabled code; legacy 403 alone keeps phone-required behavior", async () => {
  for (const operation of ["start", "verify", "smsRequest", "smsVerify"]) {
    const errors = [], refusals = [];
    const refused = async () => { throw { status: 403, code: "login_method_disabled" }; };
    const flow = createLoginFlow({ getGeneration: () => "guest", botAvailable: () => true, getStatus: e => e.status, getCode: e => e.code || "", onBusy() {}, onError: e => errors.push(e), onMethodDisabled: e => refusals.push(e), track() {}, tgStart: refused, tgVerify: refused, smsRequest: refused, smsVerify: refused });
    if (operation === "start") await flow.start();
    if (operation === "verify") await flow.verify("id", "123456", "");
    if (operation === "smsRequest") await flow.smsRequest("synthetic");
    if (operation === "smsVerify") await flow.smsVerify("synthetic", "123456", "");
    assert.equal(errors.at(-1), "methodDisabled"); assert.equal(refusals.length, 1); assert.equal(nextNeedPhone(true, errors.at(-1)), false);
  }
  for (const [code, expected] of [["phone_required", "phoneRequired"], ["", "phoneRequired"], ["unrelated_forbidden", "verify"]]) {
    const errors = [];
    const flow = createLoginFlow({ getGeneration: () => "guest", getStatus: e => e.status, getCode: e => e.code, onBusy() {}, onError: e => errors.push(e), tgVerify: async () => { throw { status: 403, code }; } });
    await flow.verify("id", "123456", ""); assert.equal(errors.at(-1), expected);
  }
});

await t.test("guard: source has no false promises or build-time SMS switch", () => {
  const root = new URL("../src/", import.meta.url);
  const source = readdirSync(root, { recursive: true, withFileTypes: true })
    .filter(entry => entry.isFile() && /\.(tsx?|js)$/.test(entry.name))
    .map(entry => readFileSync(`${entry.parentPath}/${entry.name}`, "utf8")).join("\n");
  for (const old of ["Сошлись — сажай", "Это та самая машина", "Telegram скоро", "Онлайн-оплата скоро", "Скоро: оплата картой", "Не звоним и не шлём SMS", "SMS_LOGIN_ENABLED", "VK_APP_ID", "Шифруем и не передаём третьим"]) assert.ok(!source.includes(old), `obsolete claim: ${old}`);
  assert.ok(read("src/screens/LoginScreen.tsx").includes("fetchLoginMethods"));
  for (const file of [new URL("../src/legal.ts", import.meta.url), new URL("../../web/components/legal-content.ts", import.meta.url)]) {
    const legal = readFileSync(file, "utf8");
    assert.ok(legal.includes("Вход в сервис — по одноразовому коду. Доступные способы входа"));
    assert.ok(!legal.includes("Вход в сервис — по номеру телефона и одноразовому коду из SMS"));
  }
});

t.done();
