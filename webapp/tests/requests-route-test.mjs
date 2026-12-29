import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
globalThis.window = { ...globalThis.window, location: { href: "https://pwa.example.test/requests-feed" } };
const h = globalThis.__requestRoute = { generation: "a", sent: [], feed: [], routes: [], done: [], closed: 0 };
const item = { id: 22, passenger_name: "Тест", from_city: "Ургаза", to_city: "Бурибай", seats: 1, prefs: [], responded: false,
  matched_ride_id: 7, matched_ride_from_city: "Сибай", matched_ride_to_city: "Акъяр", matched_ride_depart_at: "2030-01-02T10:00:00Z", matched_pickup_stop: "Ургаза", matched_dropoff_stop: "Бурибай", detour_km: 0 };
const apiMock = `export const fetchChildRestraintOffer=()=>{};export const withdrawResponse=(...args)=>globalThis.__requestRoute.withdraw(...args);
  export const fetchMyResponses=(...args)=>globalThis.__requestRoute.history(...args);
  export const fetchRequestsFeed=(signal,onRoute)=>{globalThis.__requestRoute.feed.push({signal,onRoute});return Promise.resolve(globalThis.__requestRoute.fetch?.()??globalThis.__requestRoute.items??[]).then(items=>({items,partial:false}))};
  export const respondToRequest=(...args)=>{globalThis.__requestRoute.sent.push(args);return globalThis.__requestRoute.send?.()??Promise.resolve({id:82})};`;
const clientMock = `export class ApiError extends Error {constructor(status,message='fixture',code=''){super(message);this.status=status;this.code=code;}} globalThis.__requestRoute.ApiError=ApiError; export const getSessionGeneration=()=>globalThis.__requestRoute.generation; export const isAccountSession=o=>o.userId===8&&o.generation===getSessionGeneration(); export const API_BASE="https://api.example.test";`;
const mocks = lang => ({ "/features": "export const getFeatures=()=>({rides:true,ready:true,...globalThis.__requestRoute.flags}); export const useFeatures=getFeatures;", "/auth/AuthProvider": "export const useAuth=()=>({user:{id:8,role:globalThis.__requestRoute.role??'driver'}});", "/api/driver": "export const fetchDriverRides=async()=>[{status:'active'}];", "/i18n/lang": langMock(lang), "/api/requests": apiMock, "/api/client": clientMock,
  "/RequestChildRestraint": "export const useRestraintOfferCapability=()=>({state:'off'});export const RestraintOfferStatus='RestraintOfferStatus',RequestRestraintEditor='RequestRestraintEditor',ResponseRestraintPromise='ResponseRestraintPromise';export const canAcceptRestraintOffer=()=>true;",
  "react-router-dom": `export const useNavigate=()=> (...a)=>globalThis.__requestRoute.routes.push(a);export const useParams=()=>({id:'22'});`,
  "/useSheetExit": `export const useSheetExit=()=>({leaving:false,portal:n=>n,dialogProps:{},close:()=>globalThis.__requestRoute.closed++});`,
  "/utils/requestPassengerAvatar": `export * from ${JSON.stringify(fileURLToPath(new URL("../src/utils/requestPassengerAvatar.ts", import.meta.url)))};`,
  "/utils/format": `export {dayMonthClock,parseWholeRubles,pluralRu,rideshareFareLabel,routeCityNames} from ${JSON.stringify(fileURLToPath(new URL("../src/utils/format.ts", import.meta.url)))};export const formatWhen=v=>v??'',priceLabel=v=>String(v);`,
});
for (const lang of ["ru", "ba"]) {
  const Feed = await bundleComponent("src/screens/RequestsFeedScreen.tsx", { real: ["/featureRules", "/utils/requestWheelchair"], mocks: mocks(lang) });
  const FeedError = h.ApiError;
  const Respond = await bundleComponent("src/screens/RequestsFeedScreen.tsx", { real: ["/featureRules", "/utils/requestWheelchair"], mocks: mocks(lang), exportName: "RespondSheet" });
  const Note = await bundleComponent("src/components/ResponseRouteNote.tsx", { mocks: mocks(lang) });
  const createClient = `export class ApiError extends Error {};
    export const getSessionGeneration=()=>globalThis.__requestRoute.generation;
    export const apiPost=async(path,body)=>{globalThis.__requestRoute.created.push({path,body});return{id:91}};
    export const apiGet=async()=>[],apiDelete=async()=>{},apiCommand=async()=>{};`;
  const CreateRequest = await bundleComponent("src/screens/CreateRequestScreen.tsx", {
    real: ["/api/requests", "/components/StopSuggestField", "/featureRules", "/utils/requestWheelchair"],
    mocks: { ...mocks(lang), "/api/client": createClient, "./client": createClient,
      "/api/geo": "export const searchSettlements=async()=>[];" },
  });
  const towns = [
    { id: 501, name_ru: "Давлетово", name_ba: "Дәүләт", district: "Абзелиловский р-н", kind: "village", region: "РБ", lat: null, lng: null },
    { id: 502, name_ru: "Давлетово", name_ba: null, district: "Баймакский р-н", kind: "village", region: "РБ", lat: null, lng: null },
  ];
  const cityFields = tree => all(tree).filter(n => n.type === "CityField");
  const townName = town => lang === "ba" ? town.name_ba || town.name_ru : town.name_ru;
  // Execute the form callbacks in CityField.pick's real order: bare onChange, then full onPick.
  async function pickTown(form, index, town) {
    const field = cityFields(form.tree)[index];
    field.props.onChange(townName(town));
    assert.equal(typeof field.props.onPick, "function", "the form must preserve the selected settlement identity");
    field.props.onPick(town);
    await form.settle();
  }
  for (const reversed of [false, true]) await t.test(`${lang}: заявка сохраняет район обоих Давлетово, направление ${reversed ? "обратное" : "прямое"}`, async () => {
    h.created = [];
    const from = towns[reversed ? 1 : 0], to = towns[reversed ? 0 : 1];
    const form = mount(CreateRequest); form.render();
    try {
      await pickTown(form, 0, from);
      await pickTown(form, 1, to);
      const expectedFrom = `${townName(from)} (${from.district})`;
      const expectedTo = `${townName(to)} (${to.district})`;
      assert.equal(cityFields(form.tree)[0].props.value, expectedFrom);
      assert.equal(cityFields(form.tree)[1].props.value, expectedTo);
      const submit = button(form.tree, lang === "ru" ? "Найти водителя" : "Йөрөтөүсе табырға");
      assert.equal(submit.props.disabled, false);
      await submit.props.onClick(); await form.settle();
      assert.equal(h.created.length, 1);
      assert.equal(h.created[0].path, "/requests"); // actual createRequest -> captured transport
      assert.equal(h.created[0].body.from_city, expectedFrom);
      assert.equal(h.created[0].body.to_city, expectedTo);
      assert.ok(text(form.tree).includes(lang === "ru" ? "Готово! Ищем водителя" : "Әҙер! Йөрөтөүсе эҙләйбеҙ"));
    } finally { form.unmount(); }
  });
  await t.test(`${lang}: город и райцентр не получают суффикс села; отсутствие района не создаёт пустые скобки`, async () => {
    const city = { ...towns[0], id: 503, kind: "city", name_ru: "Сибай", name_ba: "Сибай" };
    const center = { ...towns[1], id: 504, kind: "district_center", name_ru: "Акъяр", name_ba: "Аҡъяр" };
    const noDistrict = { ...towns[1], id: 505, district: null };
    for (const [from, to] of [[city, center], [noDistrict, city]]) {
      h.created = [];
      const form = mount(CreateRequest); form.render();
      try {
        await pickTown(form, 0, from); await pickTown(form, 1, to);
        await button(form.tree, lang === "ru" ? "Найти водителя" : "Йөрөтөүсе табырға").props.onClick();
        assert.equal(h.created[0].body.from_city, townName(from));
        assert.equal(h.created[0].body.to_city, townName(to));
      } finally { form.unmount(); }
    }
  });
  await t.test(`${lang}: фильтр запрашивается с сервера; оценка крюка не обещает совпадение маршрута`, async () => {
    h.generation = "a"; h.feed = []; h.fetch = undefined; h.items = [{ ...item, matched_ride_id: null }];
    const s = mount(Feed); await s.settle(); assert.equal(h.feed[0].onRoute, false);
    assert.ok(text(s.tree).includes(lang === "ru" ? "Крюк ≈ 0 км" : "Урау ≈ 0 км"));
    assert.ok(!text(all(s.tree).find(n => n.type === "article")).includes(lang === "ru" ? "По пути" : "Юл ыңғайында"));
    button(s.tree, lang === "ru" ? "По пути" : "Юл ыңғайында").props.onClick();
    h.items = []; await s.settle(); assert.equal(h.feed.at(-1).onRoute, true); assert.equal(h.feed[0].signal.aborted, true);
    assert.ok(text(s.tree).includes(lang === "ru" ? "По твоим маршрутам заявок пока нет" : "Һинең юлдарың буйынса әлегә заявкалар юҡ"));
    assert.ok(button(s.tree, lang === "ru" ? "Все заявки" : "Бөтә заявкалар")); s.unmount(); assert.equal(h.feed.at(-1).signal.aborted, true);
  });
  const a = (ru, ba) => lang === "ru" ? ru : ba;
  const withdrawLabel = a("Отозвать", "Кире алыу");
  await t.test(`${lang}: пояснение ведёт к помощи по маршруту /help`, async () => {
    const Notice = await bundleComponent("src/components/RequestWheelchairNotice.tsx", {
      real: ["/utils/requestWheelchair"], mocks: { "/i18n/lang": langMock(lang) },
    });
    const n = mount(Notice);
    try {
      n.render();
      assert.ok(text(n.tree).includes(a("Подходящая машина пока не подтверждена", "Яраҡлы машина әлегә раҫланмаған")));
      assert.equal(all(n.tree).find(row => row.type === "Link").props.to, "/help");
    } finally { n.unmount(); }
  });
  await t.test(`${lang}: заявка передаёт выбранный тип коляски; сброс убирает потребность`, async () => {
    for (const [selected, expected] of [["folded", "folded"], ["seated", "seated"], ["", undefined]]) {
      h.created = [];
      const form = mount(CreateRequest); form.render();
      try {
        await pickTown(form, 0, towns[0]); await pickTown(form, 1, towns[1]);
        button(form.tree, a("Дополнительно", "Өҫтәмә")).props.onClick(); await form.settle();
        const select = () => all(form.tree).find(n => n.type === "select" && all(n).some(o => o.props.value === "seated"));
        assert.deepEqual(all(select()).filter(n => n.type === "option").slice(1).map(text),
          [a("Складная коляска", "Бөкләнә торған коляска"), a("Еду в коляске", "Коляскала барам")]);
        if (!selected) { select().props.onChange({ target: { value: "seated" } }); await form.settle(); }
        select().props.onChange({ target: { value: selected } }); await form.settle();
        const notice = all(form.tree).find(n => n.type === "RequestWheelchairNotice");
        assert.equal(Boolean(notice), Boolean(expected));
        if (notice) assert.equal(notice.props.showHelp, false);
        const submit = expected ? a("Опубликовать заявку", "Заявканы баҫтырыу") : a("Найти водителя", "Йөрөтөүсе табырға");
        await button(form.tree, submit).props.onClick();
        assert.equal(h.created.length, 1);
        assert.equal(h.created[0].body.wheelchair_type, expected);
        assert.equal(h.created[0].body.wheelchair, expected ? true : undefined);
        await form.settle();
        if (expected) {
          assert.ok(text(form.tree).includes(a("Заявка сохранена", "Ғариза һаҡланды")));
          assert.ok(all(form.tree).some(n => n.type === "RequestWheelchairNotice"));
          assert.equal(button(form.tree, a("Смотреть отклики", "Яуаптарҙы ҡарарға")), undefined);
          h.routes = [];
          button(form.tree, a("Мои заявки", "Минең заявкалар")).props.onClick();
          assert.deepEqual(h.routes, [["/my-requests"]]);
        }
      } finally { form.unmount(); }
    }
  });
  await t.test(`${lang}: лента показывает тип или старую метку, закрывает новый отклик, сохраняет отзыв`, async () => {
    const fixtures = [
      { label: a("Складная коляска", "Бөкләнә торған коляска"), wheelchair_type: "folded", wheelchair_vehicle_unconfirmed: true },
      { label: a("Еду в коляске", "Коляскала барам"), wheelchair_type: "seated", prefs: ["wheelchair"], responded: true, my_response_id: 82 },
      { label: "Коляска", prefs: ["wheelchair"] },
    ];
    h.generation = "a"; h.fetch = undefined; h.items = fixtures.map((row, index) => ({ ...item, ...row, id: index + 1 }));
    const f = mount(Feed);
    try {
      await f.settle();
      const cards = all(f.tree).filter(n => n.type === "article");
      assert.equal(cards.length, fixtures.length);
      for (const [index, card] of cards.entries()) {
        assert.ok(text(card).includes(fixtures[index].label));
        assert.ok(all(card).some(n => n.type === "RequestWheelchairNotice"));
        assert.equal(all(card).some(n => n.type === "button" && text(n) === a("Предложить поездку", "Сәфәр тәҡдим итеү")), false);
      }
      assert.ok(button(cards[1], withdrawLabel));
    } finally { f.unmount(); }
  });
  await t.test(`${lang}: в своих заявках тип виден и после бронирования, помощь нужна только активным`, async () => {
    const fixtures = [
      { ...item, id: 1, status: "active", category: "regular", wheelchair_type: "seated" },
      { ...item, id: 2, status: "active", category: "regular", wheelchair: true, wheelchair_type: null },
      { ...item, id: 3, status: "matched", category: "regular", wheelchair: true, wheelchair_type: "folded" },
    ];
    h.ownRequests = fixtures; h.routes = [];
    const Screen = await bundleComponent("src/screens/MyRequestsScreen.tsx", {
      real: ["/utils/requestWheelchair"], mocks: { ...mocks(lang),
        "/api/requests": "export const fetchMyRequests=async()=>globalThis.__requestRoute.ownRequests;export const fetchMatchRides=()=>{},cancelRequest=()=>{};" },
    });
    const s = mount(Screen);
    try {
      await s.settle();
      const cards = all(s.tree).filter(n => n.type === "article");
      assert.equal(cards.length, fixtures.length);
      assert.ok(text(cards[0]).includes(a("Еду в коляске", "Коляскала барам")));
      assert.ok(text(cards[1]).includes("Коляска"));
      assert.ok(text(cards[2]).includes(a("Складная коляска", "Бөкләнә торған коляска")));
      assert.deepEqual(cards.map(card => all(card).some(n => n.type === "RequestWheelchairNotice")), [true, true, false]);
      button(cards[0], a("История откликов", "Яуаптар тарихы")).props.onClick();
      assert.deepEqual(h.routes, [["/requests/1/responses"]]);
    } finally { s.unmount(); }
  });
  await t.test(`${lang}: полная карточка показывает маршрут, участок, четыре показателя и сведения пассажира в порядке Android`, async () => {
    h.generation = "a"; h.fetch = undefined;
    const rich = { ...item, desired_at:"2030-01-02T10:34:00Z", max_price:1250, distance_km:8.4, category:"hospital",
      passenger_name:"Гульназ", passenger_avatar:"/media/avatar.jpg", passenger_rating:4.7, passenger_rating_count:22,
      passenger_verified:true, comment:"С коляской", matched_segment_price:0, prefs:["child","baggage","nosmoke","unknown"] };
    for (const responded of [false,true]) {
      h.items = [{ ...rich, responded, my_response_id:82 }];
      const f = mount(Feed);
      try {
        await f.settle();
        const card = all(f.tree).find(n => n.type === "article");
        const within = css => all(card).filter(n => (n.props.className || "").split(" ").includes(css));
        const sections = all(card).filter(n => [ "request-card__head","request-card__ride","request-card__fare","request-card__metrics",
          "request-card__passenger","request-card__comment","request-card__prefs","request-feed__response","request-card__offer" ]
          .some(name => (n.props.className || "").split(" ").includes(name)));
        assert.deepEqual(sections.map(n => n.props.className.split(" ").at(-1)), ["request-card__head","request-card__ride","request-card__fare",
          "request-card__metrics","request-card__passenger","request-card__comment","request-card__prefs",responded ? "request-feed__response" : "request-card__offer"]);
        assert.equal(text(all(card).find(n=>n.type==="h2")),"Ургаза → Бурибай");
        assert.match(text(within("request-card__head")[0]), /02\.01, \d\d:34/);
        assert.equal(text(within("request-card__detour")[0]),a("По пути · крюк ≈ 0 км","Юл ыңғайында · урау ≈ 0 км"));
        assert.ok(text(within("request-card__ride")[0]).includes(a("Рейс: Сибай → Акъяр","Сәфәр: Сибай → Акъяр")));
        assert.ok(text(within("request-card__ride")[0]).includes(a("Выезд рейса: 02.01, ","Сәфәрҙең юлға сығыуы: 02.01, ")));
        const segment = all(card).find(n=>n.type==="BookingSegmentNote").props;
        assert.deepEqual([segment.pickupStop, segment.dropoffStop, segment.rideHasStops, segment.segmentLabel],
          ["Ургаза","Бурибай",true,a("Участок","Юл өлөшө")]);
        assert.equal(text(within("request-card__fare")[0]),a("Участок заявки: 0 ₽ за место","Заявка участкаһы: бер урын 0 ₽"));
        assert.deepEqual(within("request-card__metric").map(text),[a("1Мест","1Урын"),"1250 ₽Бюджет",a("≈ 8.4 кмПо прямой","≈ 8.4 кмТура юлдан"),a("В больницуКатегория","ДауаханағаТөр")]);
        assert.ok(text(within("request-card__passenger")[0]).includes(a("★ 4.7 · 22 оценки","★ 4.7 · 22 баһа")));
        assert.equal(all(card).find(n=>n.type==="RequestFeedPassengerAvatar").props.src,"https://api.example.test/media/avatar.jpg");
        assert.equal(text(within("request-card__verified")[0]),a("Проверен","Тикшерелгән"));
        assert.deepEqual(all(within("request-card__prefs")[0]).filter(n=>n.type==="span").map(text),
          [a("Детское кресло","Балалар ултырғысы"),a("Багаж","Йөк"),a("Без курения","Тәмәке тартмаҫҡа")]);
        assert.ok(button(card, responded ? withdrawLabel : a("Предложить поездку","Сәфәр тәҡдим итеү")));
      } finally { f.unmount(); }
    }
  });
  await t.test(`${lang}: старые поля, один известный город и один конец участка не придумывают маршрут или рейтинг`, async () => {
    h.generation="a"; h.fetch=undefined;
    for (const [from,to,expected] of [[null,null,""],["Сибай",null,": Сибай"],[null,"Акъяр",": Акъяр"]]) {
      h.items=[{ ...item, seats:0, max_price:0, category:"unrecognized", distance_km:null, passenger_rating:4.9, passenger_rating_count:0,
        passenger_avatar:"https://unowned.invalid/p.jpg", detour_km:null, matched_ride_from_city:from, matched_ride_to_city:to,
        matched_pickup_stop:null, matched_dropoff_stop:"Акъяр", matched_ride_depart_at:null, matched_segment_price:null }];
      const f=mount(Feed);
      try {
        await f.settle(); const card=all(f.tree).find(n=>n.type==="article");
        const within = css=>all(card).filter(n=>n.props.className===css);
        const ride=within("request-card__ride")[0];
        assert.equal(text(all(ride).find(n=>n.type==="strong")),a("Рейс","Сәфәр")+expected);
        assert.ok(!text(ride).includes("→")); assert.ok(!text(ride).includes(a("Выезд рейса","Сәфәрҙең юлға сығыуы")));
        assert.ok(text(ride).includes(a("Время посадки уточни в чате.","Ултырыу ваҡытын чатта асыҡла.")));
        const segment=all(ride).find(n=>n.type==="BookingSegmentNote").props;
        assert.equal(segment.pickupStop,null); assert.equal(segment.dropoffStop,"Акъяр");
        assert.equal(within("request-card__fare").length,0); assert.equal(within("request-card__detour").length,0);
        assert.deepEqual(within("request-card__metric").map(text),[a("1Мест","1Урын"),a("ДоговоримсяБюджет","КилешербеҙБюджет"),
          a("Не рассчитаноПо прямой","ИҫәпләнмәгәнТура юлдан"),a("ОбычнаяКатегория","ҒәҙәтиТөр")]);
        assert.ok(text(card).includes(a("Новый пассажир","Яңы пассажир"))); assert.equal(within("request-card__verified").length,0);
        assert.equal(all(card).find(n=>n.type==="RequestFeedPassengerAvatar").props.src,undefined);
        const response=mount(Note,{response:{ride_id:7,ride_from_city:from,ride_to_city:to}});
        try {
          response.render();const title=all(response.tree).find(n=>n.props.className==="list-row__title");
          assert.equal(text(title),expected ? a("Рейс водителя","Йөрөтөүсенең сәфәре")+expected : a("Рейс","Сәфәр"));
        } finally { response.unmount(); }
      } finally { f.unmount(); }
    }
  });
  const offered = { ...item, responded: true, my_response_id: 82 };
  const historyRow = { id: 82, request_id: item.id, status: "withdrawn" };
  const dialog = s => all(s.tree).find(n => n.type === "AlertDialog");
  const notice = s => text(all(s.tree).find(n => n.props?.role === "status"));
  async function withdrawalFeed(items = [offered]) {
    h.feed = []; h.items = items; h.fetch = undefined; h.generation = "driver-session"; h.role = "driver";
    const calls = { del: [], history: [] };
    h.withdraw = async (...args) => { calls.del.push(args); return { ok: true }; };
    h.history = async (...args) => { calls.history.push(args); return []; };
    const f = mount(Feed); await f.settle();
    return { f, calls, open: async () => { button(f.tree, withdrawLabel).props.onClick(); await f.settle(); return dialog(f).props; } };
  }
  await t.test(`${lang}: отозвать можно только свой действительный ID, в том числе сразу после отправки`, async () => {
    const { f, calls, open } = await withdrawalFeed([item, ...[null, 0, -3, 1.4, "82", 2_147_483_648].map((id, n) => ({
      ...offered, id: 50 + n, my_response_id: id,
    })), { ...offered, id: 0 }, { ...item, id: 60, my_response_id: 88 }, { ...offered, responded: "true" }]);
    try {
      assert.equal(button(f.tree, withdrawLabel), undefined);
      assert.ok(text(f.tree).includes(a("Отклик отправлен", "Яуап ебәрелде")));
      button(f.tree, a("Предложить поездку", "Сәфәр тәҡдим итеү")).props.onClick(); await f.settle();
      const sheet = all(f.tree).find(n => n.type?.name === "RespondSheet");
      sheet.props.onDone(182); sheet.props.onClose(); await f.settle();
      const first = await open();
      assert.equal(first.title, a("Отозвать отклик?", "Яуапты кире аларғамы?"));
      assert.ok(first.text.includes("Ургаза → Бурибай"));
      assert.equal(first.dismiss.label, a("Оставить", "Ҡалдырыу"));
      first.dismiss.onClick(); await f.settle(); assert.equal(dialog(f), undefined);
      const reopened = await open();
      first.onClose(); await f.settle(); assert.ok(dialog(f), "old close cannot dismiss a reopened dialog");
      await first.confirm.onClick(); assert.equal(calls.del.length, 0, "old confirmation is stale");
      h.items = [item];
      await reopened.confirm.onClick(); await f.settle();
      assert.deepEqual(calls.del.map(([id]) => id), [182]);
      assert.equal(calls.history.length, 0); assert.equal(h.feed.length, 2);
      assert.equal(notice(f), a("Отклик отозван", "Яуап кире алынды"));
      assert.equal(button(f.tree, withdrawLabel), undefined);
    } finally { f.unmount(); }
  });
  await t.test(`${lang}: двойное подтверждение даёт один DELETE, окно и активный фильтр переживают ожидание`, async () => {
    const { f, open } = await withdrawalFeed();
    try {
      button(f.tree, a("По пути", "Юл ыңғайында")).props.onClick(); await f.settle();
      let release; const sends = [];
      h.withdraw = (...args) => { sends.push(args); return new Promise(r => { release = r; }); };
      const d = await open(); const first = d.confirm.onClick();
      await d.confirm.onClick(); d.onClose(); d.dismiss.onClick(); await f.settle();
      assert.equal(dialog(f).props.dismiss.disabled, true);
      assert.equal(dialog(f).props.confirm.disabled, true);
      assert.equal(dialog(f).props.confirm.label, a("Отзываем…", "Кире алабыҙ…"));
      assert.equal(sends.length, 1); assert.equal(sends[0][0], 82);
      h.items = [item]; release({ ok:true }); await first; await f.settle();
      assert.equal(dialog(f), undefined); assert.equal(h.feed.at(-1).onRoute, true);
    } finally { f.unmount(); }
  });
  await t.test(`${lang}: 409 различает принятие и изменение условий; отказ 403 оставляет диалог`, async () => {
    const accepted = a("Пассажир уже принял отклик — отозвать нельзя.", "Пассажир яуапты ҡабул иткән — кире алып булмай.");
    const changed = a("Предложение уже изменилось.", "Тәҡдим үҙгәргән инде.");
    for (const [error, message] of [[new FeedError(409, "server", "response_already_accepted"), accepted],
      [new FeedError(409, changed, "response_terms_changed"), changed], [new FeedError(409, changed), changed],
      [new FeedError(409, ""), a("Состояние изменилось — обнови экран.", "Хәл үҙгәргән — экранды яңырт.")],
      [new FeedError(403, "denied"), "denied"]]) {
      const { f, calls, open } = await withdrawalFeed();
      try {
        h.withdraw = async () => { throw error; };
        await (await open()).confirm.onClick(); await f.settle();
        assert.equal(calls.history.length, 0);
        if (error.status === 409) {
          assert.equal(dialog(f), undefined); assert.equal(notice(f), message); assert.equal(h.feed.length, 2);
        } else {
          assert.equal(text(dialog(f)), message); assert.equal(dialog(f).props.confirm.disabled, false); assert.equal(h.feed.length, 1);
        }
      } finally { f.unmount(); }
    }
  });
  await t.test(`${lang}: при неизвестном исходе сверяется только точный отклик, без второго DELETE`, async () => {
    const unclear = a("Не удалось подтвердить отзыв. Проверь сеть и повтори.", "Яуаптың кире алыныуын раҫлап булманы. Сетте тикшереп ҡабатла.");
    for (const [result, rows, expected] of [
      [new TypeError("interrupted"), [historyRow], a("Отклик отозван", "Яуап кире алынды")],
      [{ ok:"true" }, [{ ...historyRow, status:"accepted" }], a("Пассажир уже принял отклик — отозвать нельзя.", "Пассажир яуапты ҡабул иткән — кире алып булмай.")],
      [new FeedError(408), [], ""], [new FeedError(503), new Error("offline"), ""],
      [null, [{ ...historyRow, request_id:undefined }], ""], [{ ok: false }, [{ ...historyRow, request_id:99 }], ""],
      [new FeedError(0), [{ ...historyRow, id: "82" }], ""], [undefined, [{ ...historyRow, status:"offered" }], ""],
      [{}, [historyRow, historyRow], ""], [{}, [null, historyRow], ""],
    ]) {
      const { f, open } = await withdrawalFeed(); const calls = [];
      h.withdraw = async (id, signal) => { calls.push(["delete", id, signal]); if (result instanceof Error) throw result; return result; };
      h.history = async signal => { calls.push(["history", signal]); if (rows instanceof Error) throw rows; return rows; };
      try {
        await (await open()).confirm.onClick(); await f.settle();
        assert.deepEqual(calls.map(([kind]) => kind), ["delete", "history"]);
        assert.equal(calls[0][1], 82); assert.equal(calls[0][2], calls[1][1]);
        assert.equal(notice(f), expected);
        if (expected) { assert.equal(dialog(f), undefined); assert.equal(h.feed.length, 2); }
        else {
          assert.equal(h.feed.length, 1); assert.equal(text(dialog(f)), unclear);
          const d = dialog(f).props; assert.equal(d.confirm.disabled, false);
          h.withdraw = async () => ({ ok:true }); await d.confirm.onClick(); await f.settle();
          assert.equal(dialog(f), undefined); assert.equal(h.feed.length, 2);
        }
      } finally { f.unmount(); }
    }
  });
  await t.test(`${lang}: поздний DELETE/GET после смены роли, аккаунта или ухода не трогает новую ленту`, async () => {
    for (const phase of ["delete", "history"]) for (const change of ["unmount", "account", "role"]) {
      const { f, open } = await withdrawalFeed();
      let release, signal; let reads = 0;
      const held = s => { signal = s; return new Promise(r => { release = r; }); };
      h.withdraw = async (_id, s) => phase === "delete" ? held(s) : null;
      h.history = async s => { reads++; return held(s); };
      try {
        const d = await open(); const p = d.confirm.onClick(); await f.settle();
        if (change === "unmount") f.unmount();
        else { if (change === "role") h.role = "passenger"; else h.generation = "new-account"; h.items=[]; f.render(); await f.settle(); }
        assert.equal(signal.aborted, true);
        const loads = h.feed.length; release(phase === "delete" ? null : [historyRow]); await p; await f.settle();
        assert.equal(reads, phase === "delete" ? 0 : 1);
        assert.equal(h.feed.length, loads); assert.equal(notice(f), "");
        if (change !== "unmount") assert.equal(dialog(f), undefined);
      } finally { f.unmount(); }
    }
    h.role = "driver";
  });
  await t.test(`${lang}: без выбора рейса POST закрыт; свой рейс и отдельная поездка отправляют разные тела`, async () => {
    for (const choice of [0, 1]) {
      h.generation = "a"; h.sent = []; h.send = undefined; h.closed = 0; h.done = [];
      const s = mount(Respond, { item, onClose() {}, onDone: id => h.done.push(id) }); s.render();
      const cta = () => all(s.tree).find(n => n.type === "button" && n.props.className?.includes("sheet__cta"));
      assert.equal(cta().props.disabled, true); await cta().props.onClick(); assert.equal(h.sent.length, 0);
      assert.ok(text(s.tree).includes("Сибай")); assert.ok(text(s.tree).includes("Акъяр")); assert.ok(text(s.tree).includes("2030-01-02T10:00:00Z"));
      assert.ok(text(s.tree).includes("Ургаза")); assert.ok(text(s.tree).includes("Бурибай"));
      all(s.tree).filter(n => n.type === "input" && n.props.type === "radio")[choice].props.onChange(); await s.settle();
      await cta().props.onClick(); assert.equal(h.sent.length, 1); assert.equal(h.sent[0][3], choice === 0 ? 7 : undefined);
      assert.deepEqual(h.done, [82]); assert.equal(h.closed, 1); s.unmount();
    }
  });
  await t.test(`${lang}: выключенная Попутка блокирует открытый отклик даже при включённых посылках`, async () => {
    h.sent = [];
    const previousFlags = h.flags;
    const s = mount(Respond, { item: { ...item, category: "regular", matched_ride_id: null }, onClose() {}, onDone() {} });
    try {
      s.render();
      const submit = all(s.tree).find(n => n.type === "button" && n.props.className?.includes("sheet__cta")).props.onClick;
      h.flags = { rides: false, parcels: true };
      await submit();
      assert.deepEqual(h.sent, []);
    } finally {
      h.flags = previousFlags;
      s.unmount();
    }
  });
  await t.test(`${lang}: старый отклик без match остаётся отдельным; два быстрых нажатия дают один POST`, async () => {
    h.sent = []; let resolve; h.send = () => new Promise(r => { resolve = r; });
    const s = mount(Respond, { item: { ...item, matched_ride_id: null }, onClose() {}, onDone() {} }); s.render();
    const submit = all(s.tree).find(n => n.type === "button" && n.props.className?.includes("sheet__cta")).props.onClick;
    const first = submit(); await submit(); assert.equal(h.sent.length, 1); assert.equal(h.sent[0][3], undefined);
    resolve({ id: 83 }); await first; s.unmount(); h.send = undefined;
  });
  await t.test(`${lang}: уход/смена аккаунта отменяют POST; новый запрос сбрасывает старый выбор`, async () => {
    h.generation = "a"; h.sent = []; h.done = []; let resolve; h.send = () => new Promise(r => { resolve = r; });
    const s = mount(Respond, { item, onClose() {}, onDone: id => h.done.push(id) }); s.render();
    all(s.tree).find(n => n.type === "input" && n.props.type === "radio").props.onChange(); await s.settle();
    const p = all(s.tree).find(n => n.type === "button" && n.props.className?.includes("sheet__cta")).props.onClick();
    s.unmount(); assert.equal(h.sent[0][4].aborted, true); h.generation = "b"; resolve({ id: 90 }); await p; assert.equal(h.done.length, 0);
    h.send = undefined;
    const fresh = mount(Respond, { item, onClose() {}, onDone() {} }); fresh.render();
    all(fresh.tree).find(n => n.type === "input" && n.props.type === "radio").props.onChange(); await fresh.settle();
    fresh.props = { ...fresh.props, item: { ...item, id: 23 } }; fresh.render(); await fresh.settle();
    assert.ok(all(fresh.tree).filter(n => n.type === "input" && n.props.type === "radio").every(n => !n.props.checked)); fresh.unmount();
  });
  await t.test(`${lang}: «Как повезёшь пассажира?» и «По пути» — цвета бренда и выбранный вариант`, async () => {
    h.generation = "a"; h.items = [{ ...item, matched_ride_id: null }]; h.feed = []; h.fetch = undefined;
    const f = mount(Feed); await f.settle();
    const rowOf = (tree, input) => all(tree).find(n => n.type === "label" && all(n).includes(input));
    const along = () => button(f.tree, lang === "ru" ? "По пути" : "Юл ыңғайында");
    assert.equal(along().props["aria-pressed"], false);
    assert.equal(along().props.className, "afilter");
    along().props.onClick(); h.items = []; await f.settle();
    assert.equal(along().props["aria-pressed"], true);
    assert.ok(along().props.className.includes("is-on")); f.unmount();
    const s = mount(Respond, { item, onClose() {}, onDone() {} }); s.render();
    const radios = () => all(s.tree).filter(n => n.type === "input" && n.props.type === "radio");
    assert.ok(radios().every(r => r.props.className === "checkbox" && !rowOf(s.tree, r).props.className.includes("list-row--on")));
    radios()[1].props.onChange(); await s.settle();
    assert.deepEqual(radios().map(r => rowOf(s.tree, r).props.className.includes("list-row--on")), [false, true]);
    s.unmount();
  });
  // Любой 409 раньше подменялся «Рейс изменился…» и навсегда запирал «Мой рейс». 409 бывает и про закрытую заявку,
  // и про паузу пассажира, и про «отклик уже ушёл с другим рейсом» — человеку нужно слово сервера.
  const own409 = lang === "ru" ? "Рейс изменился" : "Сәфәр үҙгәргән";
  const closed409 = lang === "ru" ? "Заявка уже закрыта или её время прошло" : "Заявка ябылған йәки уның ваҡыты үткән инде";
  const rideRadio = tree => all(tree).find(n => n.type === "input" && n.props.type === "radio");
  const sheetCta = tree => all(tree).find(n => n.type === "button" && n.props.className?.includes("sheet__cta"));
  async function respondWith(error, choice = 0) {
    h.generation = "a"; h.sent = []; let refreshed = 0;
    h.send = () => Promise.reject(error);
    const s = mount(Respond, { item, onClose() {}, onDone() {}, onRefresh() { refreshed++; } }); s.render();
    all(s.tree).filter(n => n.type === "input" && n.props.type === "radio")[choice].props.onChange(); await s.settle();
    await sheetCta(s.tree).props.onClick(); await s.settle();
    return { s, refreshed: () => refreshed, done() { s.unmount(); h.send = undefined; } };
  }
  await t.test(`${lang}: машинный отказ по коляске закрывает отправку из устаревшей формы`, async () => {
    const r = await respondWith(new h.ApiError(409, "fixture", "request_wheelchair_vehicle_unconfirmed"), 1);
    try {
      assert.equal(h.sent.length, 1);
      assert.ok(all(r.s.tree).some(n => n.type === "RequestWheelchairNotice"));
      assert.equal(sheetCta(r.s.tree), undefined);
      button(r.s.tree, a("Обновить заявки", "Заявкаларҙы яңыртыу")).props.onClick();
      assert.equal(r.refreshed(), 1);
    } finally { r.done(); }
  });
  await t.test(`${lang}: отклик, 409 — показано слово сервера, а не «рейс изменился»; «Мой рейс» не заперт, есть «Обновить заявки»`, async () => {
    const r = await respondWith(new h.ApiError(409, closed409));
    try {
      assert.ok(text(r.s.tree).includes(closed409), "слова сервера должны дойти до человека");
      assert.ok(!text(r.s.tree).includes(own409), "наша догадка не должна подменять сервер");
      assert.equal(rideRadio(r.s.tree).props.disabled, undefined, "выбор рейса не запирается навсегда");
      assert.equal(sheetCta(r.s.tree).props.disabled, true, "после отказа выбрать рейс надо осознанно заново");
      button(r.s.tree, lang === "ru" ? "Обновить заявки" : "Заявкаларҙы яңыртыу").props.onClick(); assert.equal(r.refreshed(), 1);
      rideRadio(r.s.tree).props.onChange(); await r.s.settle();
      assert.equal(sheetCta(r.s.tree).props.disabled, false, "после нового выбора отправить можно");
    } finally { r.done(); }
  });
  await t.test(`${lang}: отклик, 409 без слов сервера — наша фраза; другой отказ (429) не запирает и не просит обновить`, async () => {
    let r = await respondWith(new h.ApiError(409, ""));
    try { assert.ok(text(r.s.tree).includes(own409)); assert.ok(button(r.s.tree, lang === "ru" ? "Обновить заявки" : "Заявкаларҙы яңыртыу")); } finally { r.done(); }
    const slow = lang === "ru" ? "Слишком часто. Подожди немного." : "Артыҡ йыш. Бер аҙ көт.";
    r = await respondWith(new h.ApiError(429, slow));
    try {
      assert.ok(text(r.s.tree).includes(slow)); assert.ok(!text(r.s.tree).includes(own409));
      assert.equal(button(r.s.tree, lang === "ru" ? "Обновить заявки" : "Заявкаларҙы яңыртыу"), undefined);
      assert.equal(rideRadio(r.s.tree).props.checked, true, "рейс остаётся выбранным");
    } finally { r.done(); }
  });
  await t.test(`${lang}: пассажир до приёма видит общий рейс, выезд и свой участок; legacy NULL не превращается в конечную`, () => {
    const response = { ride_id: 7, ride_from_city: "Сибай", ride_to_city: "Акъяр", ride_depart_at: "2030-01-02T10:00:00Z", pickup_stop: "Ургаза", dropoff_stop: "Бурибай" };
    const s = mount(Note, { response }); s.render();
    assert.ok(text(s.tree).includes("Сибай")); assert.ok(text(s.tree).includes("Акъяр")); assert.ok(text(s.tree).includes(response.ride_depart_at));
    const segment = all(s.tree).find(n => n.type === "BookingSegmentNote"); assert.equal(segment.props.pickupStop, "Ургаза"); assert.equal(segment.props.dropoffStop, "Бурибай"); s.unmount();
  });
  await t.test(`${lang}: ответ ленты после ухода не обновляет экран; смена аккаунта не принимает прошлые данные`, async () => {
    h.generation = "a"; h.feed = []; let deliver; h.fetch = () => new Promise(r => { deliver = r; });
    const s = mount(Feed); s.render(); s.unmount(); deliver([item]); await new Promise(setImmediate);
    assert.equal(h.feed[0].signal.aborted, true);
    const f = mount(Feed); f.render(); h.generation = "b"; deliver([item]); await f.settle();
    assert.ok(!text(f.tree).includes("Ургаза")); f.unmount(); h.fetch = undefined;
  });
  await t.test(`${lang}: экран откликов показывает участок до приёма; поздний accept не уводит новый аккаунт в поездку`, async () => {
    const response = { id: 31, driver_id: 8, driver_name: "Тест", status: "offered", price: 500, current_price: 500,
      can_accept: true, can_counter: false, bargain_rounds: 0, bargain_history: "", ride_id: 7, ride_from_city: "Сибай", ride_to_city: "Акъяр", ride_depart_at: item.matched_ride_depart_at,
      pickup_stop: "Ургаза", dropoff_stop: "Бурибай" };
    h.responses = [response]; h.generation = "a"; h.routes = []; let resolve; h.accept = () => new Promise(r => { resolve = r; });
    const Responses = await bundleComponent("src/screens/RequestResponsesScreen.tsx", { mocks: { ...mocks(lang), "/api/requests": `
      export const isResponseBookingId=v=>Number.isInteger(v)&&v>0&&v<=2147483647; export const fetchRequestResponses=(id,signal)=>{globalThis.__requestRoute.responsesSignal=signal;return Promise.resolve(globalThis.__requestRoute.responses)};
      export const fetchMyRequests=async()=>[],fetchMatchRides=()=>Promise.resolve({items:[],partial:false}),parseBargainHistory=()=>[];
      export const acceptResponse=(id,offerVersion,signal)=>{globalThis.__requestRoute.acceptSignal=signal;return globalThis.__requestRoute.accept()};
      export const counterOffer=()=>{},declineResponse=()=>{};` } });
    const s = mount(Responses); await s.settle();
    assert.deepEqual(all(s.tree).find(n => n.type === "ResponseRouteNote").props.response, response);
    const p = button(s.tree, lang === "ru" ? "Поехать с ним" : "Уның менән барырға").props.onClick();
    s.unmount(); assert.equal(h.acceptSignal.aborted, true); assert.equal(h.responsesSignal.aborted, true);
    h.generation = "b"; resolve({ booking_id: 88 }); await p; assert.equal(h.routes.length, 0);
  });
  const responsesApi = `
    export const isResponseBookingId=v=>Number.isInteger(v)&&v>0&&v<=2147483647; export const fetchRequestResponses=()=>{const h=globalThis.__requestRoute;h.responseLoads=(h.responseLoads??0)+1;return h.responseRead?.()??Promise.resolve(h.responses)};
    export const fetchMyRequests=(signal)=>{const h=globalThis.__requestRoute;return h.readOwn?.(signal)??Promise.resolve([{id:22,status:'active',category:'regular'}])};
    export const fetchMatchRides=()=>Promise.resolve({items:[],partial:false}),parseBargainHistory=raw=>globalThis.__requestRoute.parseHistory(raw);
    export const acceptResponse=()=>{globalThis.__requestRoute.responseActions.push('accept');return globalThis.__requestRoute.acceptResult?.()??Promise.resolve({booking_id:88})};
    export const counterOffer=()=>{globalThis.__requestRoute.responseActions.push('counter');return globalThis.__requestRoute.counter()};
    export const declineResponse=()=>{const h=globalThis.__requestRoute;h.responseActions.push('decline');return h.decline ? h.decline() : Promise.resolve({ok:true})};`;
  const Responses = await bundleComponent("src/screens/RequestResponsesScreen.tsx", { real: ["/utils/requestWheelchair"], mocks: { ...mocks(lang), "/api/requests": responsesApi } });
  await t.test(`${lang}: прямой вход без откликов сверяет свою заявку, при сбое предлагает повтор`, async () => {
    h.generation = "a"; h.routes = []; h.responses = [];
    let reads = 0;
    h.readOwn = async () => {
      if (++reads === 1) throw new Error("fixture: offline");
      return [{ id: 21, wheelchair: false }, { id: 22, category: "regular", wheelchair: true, wheelchair_type: null }];
    };
    const s = mount(Responses);
    const assertNoPromise = () => {
      assert.ok(!text(s.tree).includes(a("Водители ещё думают", "Йөрөтөүселәр уйлай әле")));
      assert.ok(!text(s.tree).includes(a("Подходящие поездки", "Тап килгән сәфәрҙәр")));
    };
    try {
      await s.settle();
      assertNoPromise();
      const error = all(s.tree).find(n => n.type === "ErrorState");
      assert.ok(error);
      assert.equal(reads, 1);
      error.props.onRetry(); await s.settle();
      assert.equal(reads, 2);
      assert.equal(all(s.tree).some(n => n.type === "ErrorState"), false);
      assert.ok(all(s.tree).some(n => n.type === "RequestWheelchairNotice"));
      assertNoPromise();
    } finally { s.unmount(); delete h.readOwn; }
  });
  h.parseHistory = await bundleComponent("src/api/requests.ts", { exportName: "parseBargainHistory",
    mocks: { "./client": "export const apiGet=()=>{},apiPost=()=>{},apiDelete=()=>{},apiCommand=()=>{};" } });
  const Trail = await bundleComponent("src/components/BargainTrail.tsx", { mocks: { "/i18n/lang": langMock(lang) } });
  const offer = { id: 32, driver_id: 8, driver_name: "Тест", status: "offered", price: 700, current_price: 600,
    can_accept: true, can_counter: true, bargain_rounds: 1, bargain_history: "d:700,p:600" };
  await t.test(`${lang}: старый отклик с коляской сохраняет отказ; прежняя бронь открывается`, async () => {
    h.generation = "a"; h.routes = []; h.responseActions = [];
    h.responses = [
      { ...offer, wheelchair_vehicle_unconfirmed: true, can_confirm_traveler: true },
      { ...offer, id: 33, status: "accepted", accepted_booking_id: 88 },
    ];
    const s = mount(Responses);
    try {
      await s.settle();
      assert.ok(all(s.tree).some(n => n.type === "RequestWheelchairNotice"));
      assert.equal(button(s.tree, a("Поехать с ним", "Уның менән барырға")), undefined);
      assert.equal(button(s.tree, a("Своя цена", "Үҙ хаҡым")), undefined);
      assert.ok(button(s.tree, a("Отказаться", "Баш тартыу")));
      button(s.tree, a("Открыть бронь", "Бронде асыу")).props.onClick();
      assert.deepEqual(h.routes, [["/trip/88"]]);
      assert.deepEqual(h.responseActions, []);
    } finally { s.unmount(); }
  });
  const labels = {
    accepted: lang === "ru" ? "Принят" : "Ҡабул ителгән",
    declined: lang === "ru" ? "Торг закрыт: по цене не сошлись" : "Һатыулашыу ябыҡ: хаҡ буйынса килешмәнек",
    withdrawn: lang === "ru" ? "Отклик отозван" : "Яуап кире алынды",
    expired: lang === "ru" ? "Заявка закрылась — человек уже уехал" : "Заявка ябылған — кеше киткән инде",
  };
  const assertNoResponseActions = tree => {
    for (const label of ["Поехать с ним", "Уның менән барырға", "Своя цена", "Үҙ хаҡым", "Отказаться", "Баш тартыу", "Предложить", "Тәҡдим итеү"])
      assert.equal(button(tree, label), undefined, `closed response must not offer: ${label}`);
    assert.equal(all(tree).some(n => n.type === "input"), false, "closed response must not keep the counter form");
    assert.equal(all(tree).some(n => String(n.props.className ?? "").includes("bargain-turn--mine")), false);
  };
  for (const status of ["declined", "withdrawn", "expired", "accepted"]) await t.test(`${lang}: закрытый отклик ${status} показывает итог и не предлагает принять или торговаться`, async () => {
    // withdrawn is normally excluded by GET; a cached/late item must still fail closed.
    for (const staleCapabilities of [false, true]) {
      h.generation = "a"; h.responseActions = [];
      h.responses = [{ ...offer, status, can_accept: staleCapabilities, can_counter: staleCapabilities }];
      const s = mount(Responses); await s.settle();
      try {
        assert.ok(text(s.tree).includes(labels[status]), `missing terminal result for ${status}`);
        assertNoResponseActions(s.tree);
        assert.deepEqual(h.responseActions, []);
      } finally { s.unmount(); }
    }
  });
  await t.test(`${lang}: история торга остаётся после закрытия, подсказка оставшихся ходов видна только для offered`, async () => {
    for (const status of ["offered", "declined", "withdrawn", "expired", "accepted"]) {
      h.generation = "a"; h.responseActions = []; h.responses = [{ ...offer, status }];
      const s = mount(Responses); await s.settle();
      const trailProps = all(s.tree).find(n => n.type === "BargainTrail").props;
      s.unmount();
      assert.equal(trailProps.rounds, status === "offered" ? 1 : undefined, `round hint for ${status}`);
      assert.deepEqual(trailProps.history, [{ by: "driver", price: 700 }, { by: "passenger", price: 600 }]);
      const trail = mount(Trail, trailProps); trail.render();
      try {
        assert.ok(text(trail.tree).includes(lang === "ru" ? "Как шёл торг" : "Һатыулашыу нисек барҙы"));
        assert.ok(text(trail.tree).includes("700")); assert.ok(text(trail.tree).includes("600"));
        const hints = all(trail.tree).filter(n => String(n.props.className ?? "").includes("bargain__left"));
        assert.equal(hints.length, status === "offered" ? 1 : 0, `live bargain hint for ${status}`);
        if (status === "offered") assert.ok(text(hints[0]).includes(lang === "ru"
          ? "Осталось ходов: 5. Торгуемся по очереди." : "Ҡалған сират: 5. Сиратлап һатыулашабыҙ."));
      } finally { trail.unmount(); }
    }
  });
  // «Принять» отклик: 409 бывает «водитель отозвал», «торг закрыт», «ход другой стороны» — раньше все три
  // читались как «Рейс изменился…». Слова сервера доходят; список при 409 перечитывается.
  async function acceptWith(error, saved) {
    h.generation = "a"; h.responseActions = []; h.responseLoads = 0; h.routes = []; h.responses = [offer];
    h.acceptResult = () => {
      if (saved) h.responses = [saved];
      return Promise.reject(error);
    };
    const s = mount(Responses); await s.settle();
    await button(s.tree, lang === "ru" ? "Поехать с ним" : "Уның менән барырға").props.onClick(); await s.settle();
    return { s, done() { s.unmount(); h.acceptResult = undefined; } };
  }
  const alertText = tree => text(all(tree).find(n => n.props?.role === "alert"));
  await t.test(`${lang}: потерянный ответ восстанавливается по карточке без второго запроса`, async () => {
    const saved = { ...offer, status: "accepted", accepted_booking_id: 88, can_accept: false, can_counter: false };
    const label = lang === "ru" ? "Открыть бронь" : "Бронде асыу";
    const result = await acceptWith(new h.ApiError(0, "Synthetic response lost"), saved);
    try {
      assert.equal(h.responseLoads, 2);
      assert.deepEqual(h.responseActions, ["accept"]);
      assert.ok(button(result.s.tree, label));
      assert.equal(alertText(result.s.tree), "");
    } finally { result.done(); }

    // New page after a lost response loads the already accepted row.
    h.responses = [saved]; h.routes = [];
    const owner = mount(Responses);
    try {
      await owner.settle();
      button(owner.tree, label).props.onClick();
      assert.deepEqual(h.routes, [["/trip/88"]]);
      assert.deepEqual(h.responseActions, ["accept"]);
      h.generation = "b";
      button(owner.tree, label).props.onClick();
      assert.equal(h.routes.length, 1);
    } finally { owner.unmount(); }

    h.generation = "a"; h.routes = [];
    const passengerApiError = h.ApiError;
    const Driver = await bundleComponent("src/screens/DriverResponsesScreen.tsx", { mocks: { ...mocks(lang),
      "/api/requests": responsesApi + "export const fetchMyResponses=fetchRequestResponses,withdrawResponse=()=>{},consentToRequestTraveler=()=>{},getRequestTravelerOffer=()=>{};" } });
    h.ApiError = passengerApiError;
    const oldDocument = globalThis.document;
    globalThis.document = { visibilityState: "visible", addEventListener() {}, removeEventListener() {} };
    const driver = mount(Driver);
    try {
      await driver.settle();
      button(driver.tree, label).props.onClick();
      assert.deepEqual(h.routes, [["/trip/88"]]);
      assert.deepEqual(h.responseActions, ["accept"]);
    } finally { driver.unmount(); globalThis.document = oldDocument; }
  });
  await t.test(`${lang}: потерянный ответ и неудачная сверка восстанавливаются ручным GET без второго POST`, async () => {
    h.generation = "a"; h.responseActions = []; h.responseLoads = 0; h.routes = []; h.responses = [offer];
    const saved = { ...offer, status: "accepted", accepted_booking_id: 88, can_accept: false, can_counter: false };
    h.responseRead = () => h.responseLoads === 2
      ? Promise.reject(new TypeError("GET offline")) : Promise.resolve(h.responses);
    h.acceptResult = () => {
      h.responses = [saved];
      return Promise.reject(new TypeError("POST response lost"));
    };
    const s = mount(Responses);
    try {
      await s.settle();
      await button(s.tree, lang === "ru" ? "Поехать с ним" : "Уның менән барырға").props.onClick();
      await s.settle();
      assert.equal(h.responseLoads, 2);
      assert.ok(alertText(s.tree));
      assert.deepEqual(h.responseActions, ["accept"]);
      assert.deepEqual(h.routes, []);
      const retry = all(s.tree).find(n => n.type === "ErrorState");
      assert.ok(retry, "failed verification must offer a manual retry");
      retry.props.onRetry();
      await s.settle();
      assert.equal(h.responseLoads, 3);
      assert.equal(alertText(s.tree), "", "confirmed booking must clear the old acceptance error");
      button(s.tree, lang === "ru" ? "Открыть бронь" : "Бронде асыу").props.onClick();
      assert.deepEqual(h.routes, [["/trip/88"]]);
      assert.deepEqual(h.responseActions, ["accept"], "retry and opening a booking must only read or navigate");
    } finally { s.unmount(); h.responseRead = undefined; h.acceptResult = undefined; }
  });
  await t.test(`${lang}: «Принять», 409 — слова сервера, не «рейс изменился»; список перечитан; в поездку не уходим`, async () => {
    const withdrawn = lang === "ru" ? "Водитель отозвал это предложение" : "Водитель был тәҡдимен кире алды";
    const r = await acceptWith(new h.ApiError(409, withdrawn));
    try {
      assert.equal(alertText(r.s.tree), withdrawn);
      assert.ok(!text(r.s.tree).includes(lang === "ru" ? "Рейс изменился" : "Сәфәр үҙгәргән"));
      assert.equal(h.responseLoads, 2, "после 409 отклики перечитываются");
      assert.deepEqual(h.routes, []);
    } finally { r.done(); }
  });
  await t.test(`${lang}: «Принять», 409 без слов сервера — наша фраза; другая ошибка — её слова; сеть — общая фраза`, async () => {
    let r = await acceptWith(new h.ApiError(409, ""));
    try { assert.equal(alertText(r.s.tree), lang === "ru" ? "Рейс изменился или больше не подходит. Обнови отклики и выбери снова." : "Сәфәр үҙгәргән йәки бүтән тап килмәй. Яуаптарҙы яңыртып ҡабат һайла."); assert.equal(h.responseLoads, 2); } finally { r.done(); }
    const moved = lang === "ru" ? "Сейчас ход другой стороны — свою же цену принять нельзя" : "Хәҙер икенсе яҡ сираты — үҙ хаҡыңды ҡабул итеп булмай";
    r = await acceptWith(new h.ApiError(409, moved));
    try { assert.equal(alertText(r.s.tree), moved); } finally { r.done(); }
    r = await acceptWith(new h.ApiError(500, lang === "ru" ? "Ошибка на сервере. Попробуй чуть позже." : "Серверҙа хата. Аҙыраҡтан ҡабатла."));
    try { assert.ok(alertText(r.s.tree).length > 0); assert.equal(h.responseLoads, 2, "неизвестный исход после 500 требует сверки списка"); } finally { r.done(); }
    r = await acceptWith(new TypeError("Failed to fetch"));
    try { assert.equal(alertText(r.s.tree), lang === "ru" ? "Не получилось принять. Попробуй снова." : "Ҡабул итеп булманы. Ҡабат ҡара."); } finally { r.done(); }
  });
  await t.test(`${lang}: пассажир может отказаться в чужой ход и видит подтверждённый итог`, async () => {
    const waiting = { ...offer, can_accept: false, can_counter: false };
    h.generation = "a"; h.responses = [waiting]; h.responseActions = [];
    h.decline = async () => { h.responses = [{ ...waiting, status: "declined" }]; return { ok: true }; };
    const screen = mount(Responses);
    try {
      await screen.settle();
      assert.equal(button(screen.tree, lang === "ru" ? "Поехать с ним" : "Уның менән барырға").props.disabled, true);
      await button(screen.tree, lang === "ru" ? "Отказаться" : "Баш тартыу").props.onClick();
      await screen.settle();
      assert.ok(text(screen.tree).includes(labels.declined));
      assertNoResponseActions(screen.tree);
      assert.deepEqual(h.responseActions, ["decline"]);
    } finally { screen.unmount(); h.decline = undefined; }
  });
  await t.test(`${lang}: после отказа от последнего отклика по коляске видны история и помощь, повтор только читает`, async () => {
    h.generation = "a"; h.responses = [{ ...offer, wheelchair_vehicle_unconfirmed: true }]; h.responseActions = [];
    let ownReads = 0;
    h.readOwn = async () => {
      if (++ownReads === 1) throw new Error("fixture: offline");
      return [{ id: 22, status: "active", category: "regular", wheelchair_type: "folded" }];
    };
    h.decline = async () => {
      h.responses = [{ ...offer, status: "declined", can_accept: false, can_counter: false }];
      return { ok: true };
    };
    const s = mount(Responses);
    const assertHistoryWithoutMatching = () => {
      assert.ok(text(s.tree).includes(labels.declined));
      assert.ok(!text(s.tree).includes(a("Подходящие поездки", "Тап килгән сәфәрҙәр")));
      assertNoResponseActions(s.tree);
    };
    try {
      await s.settle();
      assert.equal(ownReads, 0);
      await button(s.tree, a("Отказаться", "Баш тартыу")).props.onClick(); await s.settle();
      assertHistoryWithoutMatching();
      assert.equal(ownReads, 1);
      const failure = all(s.tree).find(n => n.type === "ErrorState");
      assert.ok(failure);
      failure.props.onRetry(); await s.settle();
      assertHistoryWithoutMatching();
      assert.equal(ownReads, 2);
      assert.equal(all(s.tree).some(n => n.type === "ErrorState"), false);
      assert.ok(all(s.tree).some(n => n.type === "RequestWheelchairNotice"));
      assert.deepEqual(h.responseActions, ["decline"]);
    } finally { s.unmount(); delete h.readOwn; h.decline = undefined; }
  });
  await t.test(`${lang}: живой отклик сохраняет принятие и свою цену; отказ при обновлении закрывает уже открытую форму`, async () => {
    h.generation = "a"; h.responseActions = []; h.responses = [offer];
    h.counter = () => {
      h.responses = [{ ...offer, status: "declined", can_accept: false, can_counter: false }];
      return Promise.reject(new h.ApiError(409));
    };
    const s = mount(Responses); await s.settle();
    try {
      assert.equal(button(s.tree, lang === "ru" ? "Поехать с ним" : "Уның менән барырға").props.disabled, false);
      assert.ok(button(s.tree, lang === "ru" ? "Отказаться" : "Баш тартыу"));
      button(s.tree, lang === "ru" ? "Своя цена" : "Үҙ хаҡым").props.onClick(); await s.settle();
      assert.equal(all(s.tree).find(n => n.type === "input").props.value, "600");
      await button(s.tree, lang === "ru" ? "Предложить" : "Тәҡдим итеү").props.onClick(); await s.settle();
      assert.ok(text(s.tree).includes(labels.declined));
      assertNoResponseActions(s.tree);
      assert.deepEqual(h.responseActions, ["counter"]);
    } finally { s.unmount(); h.counter = undefined; }
  });
}

await t.test("смена фото сохраняет ключ карточки и меняет ключ изображения на новый адрес", async () => {
  const Feed = await bundleComponent("src/screens/RequestsFeedScreen.tsx", { real: ["/featureRules"], mocks: mocks("ru") });
  const row = { ...item, passenger_avatar: "/media/old.png" };
  h.generation = "a"; h.role = "driver"; h.fetch = undefined; h.items = [row];
  const screen = mount(Feed);
  try {
    await screen.settle();
    const checkKeys = expected => {
      const card = all(screen.tree).find(node => node.type === "article");
      const avatar = all(card).find(node => node.type === "RequestFeedPassengerAvatar");
      assert.equal(card.key, row.id);
      assert.equal(avatar.props.src, expected);
      assert.equal(avatar.key, expected);
    };
    checkKeys("https://api.example.test/media/old.png");
    row.passenger_avatar = "/media/new.png";
    screen.render();
    checkKeys("https://api.example.test/media/new.png");
  } finally { screen.unmount(); }
});

await t.test("аватар карточки использует собственный API или сайт, включая раздельные origin", async () => {
  const url = await bundleComponent("src/utils/requestPassengerAvatar.ts", { exportName: "requestPassengerAvatar" });
  const web = "https://pwa.example.test/requests-feed", api = "https://api.example.test";
  assert.equal(url("/media/p.jpg", api, web), api + "/media/p.jpg");
  assert.equal(url("/media/p.jpg", "/api", web), "https://pwa.example.test/media/p.jpg");
  for (const absolute of [api + "/media/p.jpg", "https://pwa.example.test/media/p.jpg"]) assert.equal(url(absolute, api, web), absolute);
  for (const invalid of [null, "", "https://third.example.test/p.jpg", "//third.example.test/p.jpg", "data:image/png;base64,AA",
    "https://person@api.example.test/p.jpg", "https://api.example.test:8443/p.jpg", "http://api.example.test/p.jpg"]) {
    assert.equal(url(invalid, api, web), undefined);
  }
});
await t.test("API: on_route=true идёт на сервер; ride_id присутствует только при явной привязке, AbortSignal передаётся", async () => {
  h.api = [];
  const opts = { mocks: { "./client": `export const apiGet=(...a)=>{globalThis.__requestRoute.api.push(a);return Promise.resolve([])};export const apiPost=(...a)=>{globalThis.__requestRoute.api.push(a);return Promise.resolve({})};export const apiDelete=()=>{},apiCommand=(...a)=>{globalThis.__requestRoute.api.push(a);return Promise.resolve([])};` } };
  const feed = await bundleComponent("src/api/requests.ts", { ...opts, exportName: "fetchRequestsFeed" });
  const respond = await bundleComponent("src/api/requests.ts", { ...opts, exportName: "respondToRequest" });
  const ac = new AbortController(); await feed(ac.signal, true); assert.equal(h.api[0][0], "/requests/feed?on_route=true"); assert.equal(h.api[0][1].signal, ac.signal);
  await respond(22, 500, "", 7, ac.signal); assert.deepEqual(h.api[1][1], { price: 500, comment: "", ride_id: 7 }); assert.equal(h.api[1][2].signal, ac.signal);
  await respond(22, 500, ""); assert.deepEqual(h.api[2][1], { price: 500, comment: "" }); assert.ok(!("ride_id" in h.api[2][1]));
  const del = await bundleComponent("src/api/requests.ts", { ...opts, exportName: "withdrawResponse" });
  const history = await bundleComponent("src/api/requests.ts", { ...opts, exportName: "fetchMyResponses" });
  let allowed = true;
  const owner = { generation: "driver-session", userId: 8, isCurrent: () => allowed };
  await del(82, ac.signal, owner); await history(ac.signal, owner);
  assert.deepEqual(h.api.slice(3).map(([path, account, options]) => [path, account, options.method, options.signal, options.oneShot]), [
    ["/responses/82", owner, "DELETE", ac.signal, true], ["/responses/mine", owner, "GET", ac.signal, true],
  ]);
  assert.equal(await h.api[3][2].allowAttempt(), true); allowed = false;
  assert.equal(await h.api[3][2].allowAttempt(), false); assert.equal(await h.api[4][2].allowAttempt(), false);
});
t.done();
