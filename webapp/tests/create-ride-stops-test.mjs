import assert from "node:assert/strict";
import { all, button, bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const t = checker();
globalThis.window ??= { setTimeout, clearTimeout };
globalThis.document ??= { addEventListener() {}, removeEventListener() {} };
const towns = [
  { id: 1, name_ru: "Берёзовка", name_ba: "Ҡайынлыҡ", district: "Иглинский р-н", kind: "village", region: "РБ" },
  { id: 2, name_ru: "Берёзовка", name_ba: "Ҡайынлыҡ", district: "Уфимский р-н", kind: "village", region: "РБ" },
  { id: 3, name_ru: "Акъяр", name_ba: "Аҡъяр", district: "Хайбуллинский р-н", kind: "district_center", region: "РБ" },
  { id: 4, name_ru: "Темясово", name_ba: "Темәс", district: "Баймакский р-н", kind: "village", region: "РБ" },
  { id: 5, name_ru: "Зилаир", name_ba: "Йылайыр", district: "Зилаирский р-н", kind: "district_center", region: "РБ" },
  { id: 6, name_ru: "Исянгулово", name_ba: "Иҫәнғол", district: "Зианчуринский р-н", kind: "district_center", region: "РБ" },
  { id: 7, name_ru: "Абзаково", name_ba: "Абҙаҡ", district: "Белорецкий р-н", kind: "village", region: "РБ" },
  { id: 8, name_ru: "Абзаково", name_ba: "Абҙаҡ", district: "Учалинский р-н", kind: "village", region: "РБ" },
  { id: 9, name_ru: "Мукасово 1-е", name_ba: "", district: "Баймакский р-н", kind: "village", region: "РБ" },
  { id: 10, name_ru: "1-е Туркменево", name_ba: "", district: "Баймакский р-н", kind: "village", region: "РБ" },
  { id: 11, name_ru: "2-е Туркменево", name_ba: "", district: "Баймакский р-н", kind: "village", region: "РБ" },
];
const stop = "Берёзовка (Иглинский р-н)";
const fixture = globalThis.__createRideStops = { queries: [], published: [], owner: "A", hydrated: false, cleared: 0 };
function fresh() {
  Object.assign(fixture, { queries: [], published: [], seriesPublished: [], owner: "A", hydrated: false, cleared: 0, reject: false,
    draft: { from: "Уфа", to: "Сибай", when: "2030-01-02T10:00", waypoints: [stop] } });
  fixture.search = async (q) => {
    fixture.queries.push(q);
    return towns.filter((town) => [town.name_ru, town.name_ba].some((name) => name.toLowerCase().split(/[ -]+/).some(word => word.startsWith(q.toLowerCase())) || name.toLowerCase().startsWith(q.toLowerCase())));
  };
}
const geoMock = "export const searchSettlements=(...args)=>globalThis.__createRideStops.search(...args);";
const clientMock = `export class ApiError extends Error{};globalThis.__stopApiError=ApiError;export const getSessionGeneration=()=>globalThis.__createRideStops.owner;`;
const resolve = await bundleComponent("src/components/StopSuggestField.tsx", { exportName: "resolveRideStops", real: ["/settlementNames"], mocks: { "/api/geo": geoMock } });

await t.test("название и район берутся из справочника; черновик не меняется", async () => {
  fresh(); const values = [stop, "Акъяр"];
  assert.deepEqual(await resolve(values, "Уфа", "Сибай", false), [stop, "Акъяр (Хайбуллинский р-н)"]);
  assert.deepEqual(values, [stop, "Акъяр"]);
  assert.deepEqual(await resolve(["Ҡайынлыҡ (Иглинский р-н)"], "Өфө", "Сибай", true), ["Ҡайынлыҡ (Иглинский р-н)"]);
});
await t.test("номер остаётся в названии из справочника, запрос подсказки идёт без цифр", async () => {
  const selected = ["Мукасово 1-е (Баймакский р-н)", "1-е Туркменево (Баймакский р-н)"];
  for (const ba of [false, true]) {
    fresh();
    assert.deepEqual(await resolve(selected, "Сибай", "Кусеево", ba), selected);
    assert.deepEqual(fixture.queries, ["Мукасово", "Туркменево"]);
    await assert.rejects(() => resolve(["3-е Туркменево"], "Сибай", "Кусеево", ba), e => e.problem === "invalid");
    await assert.rejects(() => resolve(["1-е Туркменево (Чужой район)"], "Сибай", "Кусеево", ba), e => e.problem === "invalid");
  }
});

await t.test("телефон, адрес с номером и длинный ввод не уходят даже в поиск", async () => {
  for (const value of ["+7 900 111-22-33", "ул. Ленина 5", "123", "Д".repeat(61), "дом_у_реки", "Мукасово 1-е 12", "Мукасово 1-е (Баймакский 4)", "Мукасово ①-е"]) {
    fresh(); await assert.rejects(() => resolve([value], "Уфа", "Сибай", false), (e) => e.problem === "invalid");
    assert.deepEqual(fixture.queries, []);
  }
});
await t.test("неизвестное имя и тёзки без района требуют выбора", async () => {
  fresh();
  for (const value of ["Вымышленное", "Берёзовка"]) await assert.rejects(() => resolve([value], "Уфа", "Сибай", false), (e) => e.problem === "invalid");
});
await t.test("начало и конец исключаются на обоих языках и с приставкой села", async () => {
  fresh();
  await assert.rejects(() => resolve(["Акъяр"], "с. Аҡъяр", "Сибай", false), (e) => e.problem === "endpoint");
  await assert.rejects(() => resolve(["Аҡъяр"], "Уфа", "Акъяр", true), (e) => e.problem === "endpoint");
});
await t.test("одну остановку нельзя повторить под русским и башкирским именем", async () => {
  fresh(); await assert.rejects(() => resolve([stop, "Ҡайынлыҡ (Иглинский р-н)"], "Уфа", "Сибай", false), (e) => e.problem === "duplicate");
});
await t.test("четыре остановки допустимы, пятая не отбрасывается молча", async () => {
  fresh(); const four = ["Акъяр", "Темясово", "Зилаир", "Исянгулово"];
  assert.equal((await resolve(four, "Уфа", "Сибай", false)).length, 4);
  fixture.queries = [];
  await assert.rejects(() => resolve([...four, stop], "Уфа", "Сибай", false), (e) => e.problem === "tooMany");
  assert.deepEqual(fixture.queries, []);
});
await t.test("два Абзаково разных районов не дубли", async () => {
  fresh(); const values = ["Абзаково (Белорецкий р-н)", "Абзаково (Учалинский р-н)"];
  assert.deepEqual(await resolve(values, "Уфа", "Сибай", false), values);
});
await t.test("тёзка начала в другом районе допустима, та же запись RU/BA — начало", async () => {
  fresh();
  assert.deepEqual(await resolve(["Абзаково (Учалинский р-н)"], "с. Абҙаҡ (Белорецкий р-н)", "Уфа", false), ["Абзаково (Учалинский р-н)"]);
  await assert.rejects(() => resolve(["Абҙаҡ (Белорецкий р-н)"], "Абзаково (Белорецкий р-н)", "Уфа", true), (e) => e.problem === "endpoint");
});
await t.test("неуточнённый конец с тёзками не разрешает угадать район", async () => {
  fresh(); await assert.rejects(() => resolve(["Абзаково (Учалинский р-н)"], "Уфа", "Абзаково", false), (e) => e.problem === "endpoint");
});
await t.test("русское и башкирское имя той же записи остаются дублем", async () => {
  fresh(); await assert.rejects(() => resolve(["Абзаково (Белорецкий р-н)", "Абҙаҡ (Белорецкий р-н)"], "Уфа", "Сибай", false), (e) => e.problem === "duplicate");
});

for (const lang of ["ru", "ba"]) {
  const City = await bundleComponent("src/components/CityField.tsx", {
    mocks: { "/api/geo": geoMock, "/i18n/lang": langMock(lang) },
  });
  await t.test(`${lang}: публикация сохраняет район выбранного села, остальные формы сохраняют прежнее название`, async () => {
    for (const keepVillageDistrict of [false, true]) {
      fresh();
      const picked = [];
      const h = mount(City, { label: "Куда", value: lang === "ru" ? "Бер" : "Ҡай", keepVillageDistrict,
        onChange: value => picked.push(value) });
      try {
        h.render(); await h.settle();
        await new Promise(resolve => setTimeout(resolve, 280)); await h.settle();
        const options = all(h.tree).filter(node => node.type === "button" && node.props.className === "city-field__item");
        assert.equal(options.length, 2);
        options.find(node => text(node).includes("Уфимский р-н")).props.onClick();
        const name = lang === "ru" ? "Берёзовка" : "Ҡайынлыҡ";
        assert.deepEqual(picked, [keepVillageDistrict ? `${name} (Уфимский р-н)` : name]);
      } finally { h.unmount(); }
    }
  });

  const L = (ru, ba) => lang === "ba" ? ba : ru;
  const Field = await bundleComponent("src/components/StopSuggestField.tsx", {
    real: ["/settlementNames"],
    mocks: { "/api/geo": geoMock, "/api/client": clientMock, "/i18n/lang": langMock(lang) },
  });
  await t.test(`${lang}: справочная подсказка различает районы; выбор записывает район`, async () => {
    fresh();
    const h = mount(Field, { value: "", endpoints: ["Уфа", "Сибай"], onChange(value) { h.props = { ...h.props, value }; } });
    try {
      h.render(); ofType(h.tree, "input")[0].props.onChange({ target: { value: L("Бер", "Ҡай") } });
      await h.settle(); await new Promise((r) => setTimeout(r, 280)); await h.settle();
      assert.ok(button(h.tree, L("Берёзовка (Уфимский р-н)", "Ҡайынлыҡ (Уфимский р-н)")));
      const picked = L(stop, "Ҡайынлыҡ (Иглинский р-н)");
      const row = button(h.tree, picked);
      assert.ok(row); assert.equal(row.props.className, "city-field__item");
      row.props.onClick(); await h.settle();
      assert.equal(ofType(h.tree, "input")[0].props.value, picked);
      assert.equal(ofType(h.tree, "ul").length, 0);
    } finally { h.unmount(); }
  });
  await t.test(`${lang}: из подсказки выбирается нужное Туркменево`, async () => {
    fresh();
    const h = mount(Field, { value: "", endpoints: ["Сибай", "Кусеево"], onChange(value) { h.props = { ...h.props, value }; } });
    try {
      h.render(); ofType(h.tree, "input")[0].props.onChange({ target: { value: "Турк" } });
      await h.settle(); await new Promise(resolve => setTimeout(resolve, 280)); await h.settle();
      const chosen = "1-е Туркменево (Баймакский р-н)";
      assert.ok(button(h.tree, "2-е Туркменево (Баймакский р-н)"));
      button(h.tree, chosen).props.onClick(); await h.settle();
      assert.equal(ofType(h.tree, "input")[0].props.value, chosen);
      assert.deepEqual(fixture.queries, ["Турк"]);
    } finally { h.unmount(); }
  });
  await t.test(`${lang}: разметка списка для диктора — listbox владеет только option, <li> между ними прозрачны`, async () => {
    fresh();
    const h = mount(Field, { value: "", endpoints: ["Уфа", "Сибай"], onChange(value) { h.props = { ...h.props, value }; } });
    try {
      h.render(); ofType(h.tree, "input")[0].props.onChange({ target: { value: L("Бер", "Ҡай") } });
      await h.settle(); await new Promise((r) => setTimeout(r, 280)); await h.settle();
      const lists = ofType(h.tree, "ul"); assert.equal(lists.length, 1);
      assert.equal(lists[0].props.role, "listbox"); assert.ok(lists[0].props["aria-label"], "у списка есть название");
      const rows = [lists[0].props.children].flat(Infinity).filter(Boolean);
      assert.ok(rows.length >= 2, "в списке несколько вариантов");
      for (const row of rows) {
        assert.equal(row.type, "li"); assert.equal(row.props.role, "presentation", "<li> без роли станет listitem внутри listbox — это ошибка разметки");
        const options = ofType(row, "button"); assert.equal(options.length, 1);
        assert.equal(options[0].props.role, "option"); assert.equal(typeof options[0].props["aria-selected"], "boolean");
      }
      assert.equal(ofType(lists[0], "button").length, rows.length, "кнопок-вариантов ровно столько же, сколько строк");
    } finally { h.unmount(); }
  });
  await t.test(`${lang}: поле передаёт описание диктору (aria-describedby)`, async () => {
    fresh();
    const h = mount(Field, { value: "", endpoints: [], onChange() {}, describedBy: "stops-rule" });
    try {
      h.render();
      assert.equal(ofType(h.tree, "input")[0].props["aria-describedby"], "stops-rule");
    } finally { h.unmount(); }
  });
  await t.test(`${lang}: ошибка подсказок сохраняет ввод, повтор восстанавливает список`, async () => {
    fresh(); const search = fixture.search;
    fixture.search = async () => { throw new globalThis.__stopApiError("Справочник временно закрыт"); };
    const h = mount(Field, { value: "Берёзовка", endpoints: [], onChange() {} });
    try {
      h.render(); ofType(h.tree, "input")[0].props.onFocus();
      await h.settle(); await new Promise((r) => setTimeout(r, 280)); await h.settle();
      assert.ok(text(h.tree).includes("Справочник временно закрыт"));
      assert.equal(ofType(h.tree, "input")[0].props.value, "Берёзовка");
      fixture.search = search;
      button(h.tree, L("Повторить", "Ҡабатлау")).props.onClick();
      await h.settle(); await new Promise((r) => setTimeout(r, 280)); await h.settle();
      assert.equal(ofType(h.tree, "ul").length, 1);
    } finally { h.unmount(); }
  });

  const Form = await bundleComponent("src/screens/CreateRideScreen.tsx", {
    real: ["/StopSuggestField", "/settlementNames", "/seatOptions", "/components/RideSeriesFields", "/utils/rideTimetable", "/featureRules"], mocks: {
      "/api/geo": geoMock, "/api/client": clientMock, "/i18n/lang": langMock(lang),
      "/features": "export const useFeatures=()=>({rides:true,parcels:true,ready:true});export const getFeatures=useFeatures;",
      "/WeatherWarningCard": "export default 'Weather';export const useRouteWeather=()=>null;",
      "/api/driver": "export const fetchPriceHint=async()=>({});",
      "/auth/AuthProvider": "export const useAuth=()=>({status:'authed',user:{id:7,created_at:'fixture'}});",
      "/utils/bookingCommandStore": "export const bookingCommandOwner=(user,generation)=>({generation});export const isCurrentBookingOwner=owner=>owner.generation===globalThis.__createRideStops.owner;export const releaseRidePublication=async()=>true;export const releaseRideSeries=async()=>{throw Error('unexpected series release')};",
      "/utils/useSavedPublication": "export const useSavedPublication=owner=>({publication:{owner},setSavedPublication(){},reloadPublication(){}});",
      "/api/ridePublication": `export class PublicationProblem extends Error{};export const publicationDraftHash=async()=>'draft';export const checkRidePublication=async()=>({state:'unseen'});export const publishRide=async body=>{const f=globalThis.__createRideStops;f.published.push(body);if(f.reject)throw new globalThis.__stopApiError('Остановка временно недоступна');return{command:{key:'fixture',draftHash:'draft'},result:{state:'applied',ride:{id:42,status:'active'}}};};`,
      "/api/rideSeries": "export const canRepeatRideSeries=()=>false;const unexpected=()=>{throw Error('unexpected series API')};export const checkRideSeries=unexpected,closeRideSeriesDate=unexpected,publishRejectedRideSeriesDates=unexpected,sendRideSeries=unexpected;export const publishRideSeries=async(draft,departures)=>{globalThis.__createRideStops.seriesPublished.push({draft,departures});return{key:'series',items:[]};};",
      "/utils/formDraft": `export const useDraftSync=(key,value,apply)=>{const f=globalThis.__createRideStops;if(!f.hydrated){f.hydrated=true;apply(f.draft);}};export const readDraft=()=>null;export const clearDraft=()=>globalThis.__createRideStops.cleared++;`,
    },
  });
  const stops = (tree) => all(tree).filter((node) => typeof node.type === "function" && node.type.name === "StopSuggestField");
  const publish = (tree) => button(tree, L("Опубликовать", "Баҫтырырға"));
  await t.test(`${lang}: время остановки из черновика переживает полночь, прошлое время не уходит в сеть`, async () => {
    for (const [pickup, expected] of [["2030-01-03T00:10", [30]], ["2030-01-02T23:30", null]]) {
      fresh();
      Object.assign(fixture.draft, { when: "2030-01-02T23:40", boardingTimes: [pickup] });
      const h = mount(Form);
      try {
        h.render(); await h.settle();
        await publish(h.tree).props.onClick(); await h.settle();
        if (expected) assert.deepEqual(fixture.published[0]?.stop_boarding_minutes, expected);
        else assert.deepEqual(fixture.published, []);
      } finally { h.unmount(); }
    }
  });
  await t.test(`${lang}: несколько дат из черновика используют одну публикацию серии`, async () => {
    for (const days of [["2030-01-02"], ["2030-01-02", "2030-01-04"]]) {
      fresh();
      Object.assign(fixture.draft, { seriesMode: true, seriesDays: days, seriesTime: "10:30", price: "0" });
      const h = mount(Form);
      try {
        h.render(); await h.settle();
        const submit = publish(h.tree);
        assert.equal(submit.props.disabled, false);
        await submit.props.onClick(); await h.settle();
        if (days.length === 1) {
          assert.deepEqual(fixture.seriesPublished, []);
          assert.equal(fixture.published.length, 1);
          assert.equal(fixture.published[0].depart_at, new Date(days[0] + "T10:30").toISOString());
          assert.equal(fixture.published[0].recurrence, "none");
        } else {
          assert.deepEqual(fixture.published, []);
          const [batch] = fixture.seriesPublished;
          assert.equal(fixture.seriesPublished.length, 1);
          assert.deepEqual(batch.departures, days.map(day => new Date(day + "T10:30").toISOString()));
          assert.equal(batch.draft.recurrence, "none");
          assert.equal(batch.draft.price, 0);
          assert.equal("depart_at" in batch.draft, false);
        }
      } finally { h.unmount(); }
    }
  });
  await t.test(`${lang}: отказ сервера показан дословно; остановка и черновик остаются, повтор успешен`, async () => {
    fresh(); fixture.reject = true;
    const h = mount(Form);
    try {
      h.render(); await h.settle(); await publish(h.tree).props.onClick(); await h.settle();
      assert.ok(text(h.tree).includes("Остановка временно недоступна"));
      assert.equal(stops(h.tree)[0].props.value, stop);
      assert.equal(fixture.cleared, 0);
      fixture.reject = false;
      await publish(h.tree).props.onClick(); await h.settle();
      assert.equal(fixture.published.length, 2);
      const expected = L(stop, "Ҡайынлыҡ (Иглинский р-н)");
      fixture.published.forEach((body) => assert.equal(body.waypoints, expected));
      assert.equal(fixture.cleared, 1);
    } finally { h.unmount(); }
  });
  await t.test(`${lang}: старый черновик с адресом не публикуется и не стирается`, async () => {
    fresh(); const raw = "ул. Ленина 5, +7 900 111-22-33"; fixture.draft.waypoints = [raw];
    const h = mount(Form);
    try {
      h.render(); await h.settle(); await publish(h.tree).props.onClick(); await h.settle();
      assert.equal(stops(h.tree)[0].props.value, raw);
      assert.deepEqual(fixture.published, []); assert.deepEqual(fixture.queries, []); assert.equal(fixture.cleared, 0);
    } finally { h.unmount(); }
  });
  await t.test(`${lang}: повторный быстрый тап и новый вход во время проверки не публикуют лишнего`, async () => {
    fresh(); let release; const search = fixture.search;
    fixture.search = (q) => new Promise((resolve) => { release = async () => resolve(await search(q)); });
    const h = mount(Form);
    try {
      h.render(); await h.settle(); const submit = publish(h.tree).props.onClick;
      const first = submit(); const second = submit();
      fixture.owner = "B"; await release(); await Promise.all([first, second]); await h.settle();
      assert.deepEqual(fixture.published, []); assert.equal(fixture.queries.length, 1);
      assert.equal(stops(h.tree)[0].props.value, stop); assert.equal(fixture.cleared, 0);
    } finally { h.unmount(); }
  });
  await t.test(`${lang}: правило остановок видно с первой остановкой — до ввода, а не ошибкой после публикации`, async () => {
    fresh(); fixture.draft.waypoints = [];
    const rule = L("Выбери село или город из подсказок. Точное место договоритесь в чате. До четырёх остановок.",
      "Тәҡдимдәрҙән ауыл йәки ҡала һайла. Теүәл урынды чатта килешегеҙ. Иң күбе — дүрт туҡталыш.");
    const h = mount(Form);
    try {
      h.render(); await h.settle();
      assert.ok(!text(h.tree).includes(rule), "без остановок лишней строки нет");
      button(h.tree, L("Добавить остановку", "Туҡталыш өҫтәү")).props.onClick(); await h.settle();
      assert.equal(stops(h.tree).length, 1);
      assert.ok(text(h.tree).includes(rule));
      const ruleNode = all(h.tree).find((node) => node.type === "p" && text(node).includes(rule));
      assert.ok(ruleNode?.props.id, "у строки правила есть id");
      assert.equal(stops(h.tree)[0].props.describedBy, ruleNode.props.id,
        "поле остановки ссылается на правило — диктор зачитает его при переходе в поле");
      button(h.tree, L("Убрать", "Алып ташлау")).props.onClick(); await h.settle();
      assert.ok(!text(h.tree).includes(rule));
    } finally { h.unmount(); }
  });
}
t.done();
