// ================================================================
//  Ряд фильтров и строки шторок — НАСТОЯЩАЯ разметка настоящих компонентов (react-dom/server).
//
//  Исходники читает nearby-filters-ui-test; здесь — что компоненты реально рисуют: сколько строк,
//  какие роли и aria-checked у читалки экрана, какие подписи на чипах на обоих языках, есть ли у
//  каждого из семи условий иконка. Открытые шторки (портал в body) сюда не попадают — их состав
//  проверяют те же компоненты внутри (NearbyConditionsList, NearbyDayOptions).
//  Язык подменён заглушкой useLang; сеть не нужна.
// ================================================================
import assert from "node:assert/strict";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const result = await build({
  stdin: {
    contents: `
      import { renderToStaticMarkup } from "react-dom/server";
      import { createElement as h } from "react";
      export { renderToStaticMarkup, h };
      export { localDayIso } from "./src/nearbyFeed";
      export { NearbyCheckRow, NearbyConditionsList, NearbyDayOptions, NearbyWhenChip, NearbyConditionsChip, NearbyCityChips } from "./src/components/NearbyFilters";
      export { default as NearbyRideCard, NearbyUnverifiedCard } from "./src/components/NearbyRideCard";
      export { moveRadioFocus } from "./src/components/useSheetExit";
      export { AdminFilterChips, AdminStatusBadge, ListedLoading } from "./src/components/adminUi";
    `,
    resolveDir: root,
    loader: "ts",
  },
  bundle: true,
  write: false,
  platform: "node",
  format: "esm",
  jsx: "automatic",
  define: { "import.meta.env": "{}" },
  alias: { "react-dom/server": "react-dom/server.browser" },
  plugins: [
    {
      name: "lang-stub",
      setup(b) {
        b.onResolve({ filter: /\/i18n\/lang$/ }, () => ({ path: "lang-stub", namespace: "stub" }));
        b.onLoad({ filter: /.*/, namespace: "stub" }, () => ({
          contents: `export const useLang = () => ({
            lang: globalThis.__lang,
            appText: (ru, ba) => (globalThis.__lang === "ba" ? ba : ru),
            t: (k) => k, pick: (p) => p[0], setLang() {}, toggle() {},
          });`,
          loader: "js",
        }));
      },
    },
  ],
});
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
const m = await import("data:text/javascript;base64," + Buffer.from(result.outputFiles[0].text).toString("base64"));

let bad = 0;
async function test(name, run) {
  try {
    await run();
    console.log("✓ " + name);
  } catch (e) {
    bad++;
    console.log("✗ " + name + "\n    " + e.message);
  }
}
/** Разметка на нужном языке. */
function html(lang, element) {
  globalThis.__lang = lang;
  return m.renderToStaticMarkup(element);
}
const noop = () => {};
const count = (s, re) => (s.match(re) ?? []).length;
const labels = (s) => [...s.matchAll(/<span class="nbs-row__label">(.*?)<\/span>/g)].map((x) => x[1]);

const RU = ["Только женщины", "Детское кресло", "С животным", "Багаж", "Кондиционер", "Некурящий", "Тихая поездка"];
const BA = ["Тик ҡатын-ҡыҙ", "Балалар ултырғысы", "Хайуан менән", "Йөк", "Кондиционер", "Тартмаусы", "Тыныс сәфәр"];

// ---------------------------------------------------------------- условия

await test("шторка условий: семь строк-флажков в порядке приложения, на двух языках", async () => {
  const el = m.h(m.NearbyConditionsList, { chosen: [], onChange: noop, verifiedOnly: false });
  assert.deepEqual(labels(html("ru", el)), RU);
  assert.deepEqual(labels(html("ba", el)), BA);
  const ru = html("ru", el);
  assert.equal(count(ru, /role="checkbox"/g), 7);
  assert.equal(count(ru, /aria-checked="false"/g), 7, "ничего не выбрано");
});

await test("у каждого из семи условий есть иконка", async () => {
  const ru = html("ru", m.h(m.NearbyConditionsList, { chosen: [], onChange: noop, verifiedOnly: false }));
  assert.equal(count(ru, /<span class="nbs-row__icon"[^>]*><svg/g), 7);
});

await test("выбранные условия отмечены для читалки (aria-checked) и подсвечены", async () => {
  const ru = html("ru", m.h(m.NearbyConditionsList, { chosen: ["women", "quiet"], onChange: noop, verifiedOnly: false }));
  assert.equal(count(ru, /aria-checked="true"/g), 2);
  assert.equal(count(ru, /aria-checked="false"/g), 5);
  assert.equal(count(ru, /class="nbs-row is-on"/g), 2);
});

await test("«Только женщины» включено — под ним пояснение про женщин за рулём; выключено — нет", async () => {
  const on = html("ru", m.h(m.NearbyConditionsList, { chosen: ["women"], onChange: noop, verifiedOnly: false }));
  assert.ok(on.includes("Женщины за рулём и поездки «только для женщин»."));
  const ba = html("ba", m.h(m.NearbyConditionsList, { chosen: ["women"], onChange: noop, verifiedOnly: false }));
  assert.ok(ba.includes("Рулдә ҡатын-ҡыҙҙар һәм «тик ҡатын-ҡыҙ өсөн» сәфәрҙәр."));
  const off = html("ru", m.h(m.NearbyConditionsList, { chosen: ["pets"], onChange: noop, verifiedOnly: false }));
  assert.ok(!off.includes("Женщины за рулём"));
});

await test("включено «Только проверенные» — в шторке строка про это; выключено — строки нет", async () => {
  const on = html("ru", m.h(m.NearbyConditionsList, { chosen: [], onChange: noop, verifiedOnly: true }));
  assert.ok(on.includes("Показываем только проверенных водителей — так включено в «Безопасности»."));
  assert.ok(html("ba", m.h(m.NearbyConditionsList, { chosen: [], onChange: noop, verifiedOnly: true })).includes("Тик тикшерелгән йөрөтөүселәрҙе күрһәтәбеҙ — «Хәүефһеҙлек» бүлегендә шулай ҡабыҙылған."));
  const off = html("ru", m.h(m.NearbyConditionsList, { chosen: [], onChange: noop, verifiedOnly: false }));
  assert.ok(!off.includes("проверенных водителей"));
});

await test("чип «Фильтры · N»: число выбранных условий, «Фильтры» без выбора", async () => {
  const props = (chosen) => ({ chosen, onChange: noop, verifiedOnly: false, total: 3 });
  const none = html("ru", m.h(m.NearbyConditionsChip, props([])));
  assert.match(none, />Фильтры<\/button>/);
  assert.ok(!none.includes("is-on"));
  const two = html("ru", m.h(m.NearbyConditionsChip, props(["pets", "quiet"])));
  assert.match(two, /Фильтры · 2<\/button>/);
  assert.ok(two.includes("fchip is-on"));
  assert.ok(two.includes('aria-haspopup="dialog" aria-expanded="false"'));
  assert.match(html("ba", m.h(m.NearbyConditionsChip, props(["pets"]))), /Фильтрҙар · 1<\/button>/);
});

// ---------------------------------------------------------------- когда

await test("«Когда едем»: четыре переключателя, выбран ровно один", async () => {
  const el = (day) => m.h(m.NearbyDayOptions, { day, onPick: noop });
  const all = html("ru", el(null));
  assert.equal(count(all, /role="radio"/g), 4);
  assert.equal(count(all, /role="radiogroup"/g), 1);
  assert.deepEqual(labels(all), ["Все дни", "Сегодня", "Завтра", "Другая дата…"]);
  assert.equal(count(all, /aria-checked="true"/g), 1);
  assert.match(all, /role="radio" aria-checked="true" tabindex="0" class="nbs-row is-on"><span class="nbs-row__label">Все дни/);
  assert.equal(count(all, /tabindex="0"/g), 1);
  assert.equal(count(all, /tabindex="-1"/g), 3);
  assert.deepEqual(labels(html("ba", el(null))), ["Бөтә көндәр", "Бөгөн", "Иртәгә", "Башҡа көн…"]);
});

await test("«Когда едем»: выбрано «Завтра» — отмечено оно; выбрана своя дата — «Дата · 05.01» отмечена", async () => {
  const el = (day) => m.h(m.NearbyDayOptions, { day, onPick: noop });
  const tomorrow = m.localDayIso(new Date(), 1);
  const t = html("ru", el(tomorrow));
  assert.match(t, /aria-checked="true" tabindex="0" class="nbs-row is-on"><span class="nbs-row__label">Завтра/);
  assert.equal(count(t, /aria-checked="true"/g), 1);

  const custom = html("ru", el("2099-01-05"));
  assert.deepEqual(labels(custom), ["Все дни", "Сегодня", "Завтра", "Дата · 05.01"]);
  assert.match(custom, /aria-checked="true" tabindex="0" class="nbs-row is-on"><span class="nbs-row__label">Дата · 05\.01/);
  assert.equal(labels(html("ba", el("2099-01-05")))[3], "Көн · 05.01");
});

await test("чип «Когда»: «Когда», «Когда · 05.01», «Когда · Сегодня» — и на башкирском", async () => {
  const chip = (day) => m.h(m.NearbyWhenChip, { day, onChange: noop });
  assert.match(html("ru", chip(null)), />Когда<\/button>/);
  assert.ok(!html("ru", chip(null)).includes("is-on"));
  const custom = html("ru", chip("2099-01-05"));
  assert.match(custom, /Когда · 05\.01<\/button>/);
  assert.ok(custom.includes("fchip is-on") && custom.includes('aria-haspopup="dialog" aria-expanded="false"'));
  assert.match(html("ru", chip(m.localDayIso(new Date()))), /Когда · Сегодня<\/button>/);
  assert.match(html("ba", chip(m.localDayIso(new Date(), 1))), /Ҡасан · Иртәгә<\/button>/);
  assert.match(html("ba", chip(null)), />Ҡасан<\/button>/);
});

// ---------------------------------------------------------------- откуда и куда

const noopFn = noop;
const baseFilter = {
  from: [], to: [], fromOptions: [], toOptions: [], found: [], active: false, offered: false,
  setFrom: noopFn, setTo: noopFn, addFound: noopFn, clear: noopFn,
};
const options = [{ ru: "Баймак", ba: "Баймаҡ" }, { ru: "Сибай", ba: "Сибай" }, { ru: "Уфа", ba: "Өфө" }];

await test("нет городов с поездками (старый сервер, пустая база) — чипов нет совсем", async () => {
  assert.equal(html("ru", m.h(m.NearbyCityChips, { filter: baseFilter })), "");
});

await test("есть города — два чипа «Откуда» и «Куда»", async () => {
  const f = { ...baseFilter, fromOptions: options, toOptions: options, offered: true };
  const s = html("ru", m.h(m.NearbyCityChips, { filter: f }));
  assert.match(s, />Откуда<\/button>/);
  assert.match(s, />Куда<\/button>/);
  assert.ok(!s.includes("is-on"));
  const ba = html("ba", m.h(m.NearbyCityChips, { filter: f }));
  assert.match(ba, />Ҡайҙан<\/button>/);
  assert.match(ba, />Ҡайҙа<\/button>/);
});

await test("чип «Откуда · Баймак +1» — на языке человека", async () => {
  const f = { ...baseFilter, from: ["Баймак", "Сибай"], to: ["Уфа"], fromOptions: options, toOptions: options, offered: true, active: true };
  const ru = html("ru", m.h(m.NearbyCityChips, { filter: f }));
  assert.match(ru, /Откуда · Баймак \+1<\/button>/);
  assert.match(ru, /Куда · Уфа<\/button>/);
  assert.equal(count(ru, /fchip is-on/g), 2);
  assert.equal(count(ru, /aria-expanded="false"/g), 2);
  const ba = html("ba", m.h(m.NearbyCityChips, { filter: f }));
  assert.match(ba, /Ҡайҙан · Баймаҡ \+1<\/button>/);
  assert.match(ba, /Ҡайҙа · Өфө<\/button>/);
});

await test("выбран город, список сервера опустел — чипы остаются: снять выбор должно быть чем", async () => {
  const f = { ...baseFilter, from: ["Мелеуз"], offered: true, active: true };
  const s = html("ru", m.h(m.NearbyCityChips, { filter: f }));
  assert.match(s, /Откуда · Мелеуз<\/button>/);
});

await test("радиогруппа: четыре стрелки ходят по кругу, Tab и старые сочетания пропускаются", () => {
  const focus = [];
  const radios = [0, 1, 2].map((index) => ({ focus: () => focus.push(index) }));
  const currentTarget = { querySelectorAll: () => radios };
  let prevented = 0;
  const key = (value, index, modifiers = {}) => m.moveRadioFocus({
    key: value, target: radios[index], currentTarget, preventDefault: () => prevented++, ...modifiers,
  });
  assert.equal(key("ArrowRight", 2), 0);
  assert.equal(key("ArrowDown", 0), 1);
  assert.equal(key("ArrowLeft", 0), 2);
  assert.equal(key("ArrowUp", 2), 1);
  assert.equal(key("Tab", 0), undefined);
  assert.equal(key("ArrowLeft", 0, { altKey: true }), undefined);
  assert.equal(key("ArrowRight", 9), undefined);
  assert.equal(prevented, 4);
  assert.deepEqual(focus, [0, 1, 2, 1]);
});

await test("админ-фильтры: одна Tab-цель и стрелка вызывает ожидаемый фильтр", () => {
  const changes = [];
  const props = {
    options: [{ key: "all", label: "Все" }, { key: "pending", label: "На проверке" }],
    value: "pending", label: "Заявки", onChange: (key) => changes.push(key),
  };
  const choice = html("ru", m.h(m.AdminFilterChips, props));
  assert.match(choice, /aria-checked="false" tabindex="-1"/);
  assert.match(choice, /aria-checked="true" tabindex="0"/);
  const unknownChoice = html("ru", m.h(m.AdminFilterChips, { ...props, value: "unknown" }));
  assert.match(unknownChoice, /aria-checked="false" tabindex="0"/);

  const radios = [{ focus() {} }, { focus() {} }];
  m.AdminFilterChips(props).props.onKeyDown({
    key: "ArrowRight", target: radios[1], currentTarget: { querySelectorAll: () => radios }, preventDefault() {},
  });
  assert.deepEqual(changes, ["all"]);
});

await test("админ-статусы: ожидание озвучивается, неизвестный статус нейтрален в RU и BA", () => {
  const badge = (status) => m.h(m.AdminStatusBadge, { status });
  const loader = m.h(m.ListedLoading);
  assert.match(html("ru", loader), /role="status">Загрузка…/);
  assert.match(html("ba", loader), /role="status">Йөкләнә…/);
  assert.match(html("ru", badge("pending")), /abadge--wait">На проверке/);
  assert.match(html("ru", badge("approved")), /abadge--ok">Одобрен/);
  assert.match(html("ba", badge("rejected")), /abadge--bad">Кире ҡағылған/);
  assert.match(html("ru", badge("future")), /abadge--muted">Статус неизвестен/);
  assert.match(html("ba", badge("future")), /abadge--muted">Статус билдәһеҙ/);
});

// ---------------------------------------------------------------- строка-галочка

await test("строка-галочка: роль, aria-checked, подпись, значок выбора", async () => {
  const row = (extra) => m.h(m.NearbyCheckRow, { label: "Все города", selected: true, onToggle: noop, ...extra });
  const checkbox = html("ru", row());
  assert.match(checkbox, /^<button type="button" role="checkbox" aria-checked="true" class="nbs-row is-on">/);
  assert.ok(checkbox.includes('<span class="nbs-row__label">Все города</span>'));
  assert.ok(checkbox.includes('class="nbs-row__check" aria-hidden="true"'));
  assert.match(html("ru", row({ role: "radio", selected: false })), /role="radio" aria-checked="false" class="nbs-row"/);
});

// ---------------------------------------------------------------- «Есть N поездок непроверенных водителей» (17.10.2026)

await test("подсказка о непроверенных: почему пусто, сколько спрятано, «Показать» и что настройка не меняется", async () => {
  const ru = html("ru", m.h(m.NearbyUnverifiedCard, { hidden: 3, onShow: noop }));
  assert.ok(ru.includes("<strong>Проверенных водителей пока нет</strong>"));
  assert.ok(ru.includes('<span role="status">Есть 3 поездки непроверенных водителей — показать?</span>'), "число озвучивается читалкой");
  assert.match(ru, /<button type="button" class="nrc-unverified__show">Показать<\/button>/);
  assert.ok(ru.includes("Только для этого поиска — настройка «Безопасности» не изменится."));
  assert.ok(!ru.includes("Сбросить фильтры"), "без других фильтров сбрасывать нечего");
  const ba = html("ba", m.h(m.NearbyUnverifiedCard, { hidden: 3, onShow: noop, onReset: noop }));
  assert.ok(ba.includes("Тикшерелгән йөрөтөүселәр әлегә юҡ"));
  assert.ok(ba.includes("Тикшерелмәгән йөрөтөүселәрҙең 3 сәфәре бар — күрһәтәйекме?"));
  assert.match(ba, />Күрһәтергә<\/button>/);
  assert.ok(ba.includes("Тик ошо эҙләү өсөн — «Хәүефһеҙлек» көйләүе үҙгәрмәй."));
  assert.match(ba, />Фильтрҙы бушат<\/button>/, "при других фильтрах — путь назад");
});

await test("карточка поиска показывает цену участка, включая ноль, и берёт полную без подсказки сервера", async () => {
  const ride = {
    id: 1, from_city: "Кусеево", to_city: "Сибай", depart_at: "2026-12-11T09:00:00Z",
    driver_name: "Водитель стенда", price: 600, matched_stop: "1-е Туркменево",
    matched_dropoff_stop: "Мукасово 1-е",
  };
  for (const lang of ["ru", "ba"]) {
    for (const [segment, value] of [[250, 250], [0, 0], [undefined, 600], [null, 600]]) {
      const card = m.h(m.NearbyRideCard, { ride: { ...ride, segment_price: segment }, onOpen: noop });
      assert.ok(html(lang, card).includes('<b class="nrc__price">' + value + ' ₽</b>'));
    }
  }
});

await test("в карточке видны оба водителя после согласия, без телефона", () => {
  const ride = {
    id: 1, from_city: "Кусеево", to_city: "Сибай", depart_at: "2026-12-11T09:00:00Z",
    driver_name: "Основной Водитель", price: 600,
  };
  for (const [lang, label] of [["ru", "Второй водитель"], ["ba", "Икенсе йөрөтөүсе"]]) {
    const render = (extra = {}) => html(lang, m.h(m.NearbyRideCard, { ride: { ...ride, ...extra }, onOpen: noop }));
    assert.doesNotMatch(render(), /data-testid="codriver-name"/);
    const crew = render({ codriver: { name: "Второй Водитель", verified: true, phone: "+79000000001" } });
    assert.ok(crew.includes("Основной Водитель"));
    assert.ok(crew.includes(label + " · Второй Водитель"));
    assert.ok(!crew.includes("+79000000001"));
  }
});

await test("карточка на карте различает условие поездки и отметку водителя", () => {
  const ride = {
    id: 1, from_city: "Баймак", to_city: "Сибай", depart_at: "2027-01-02T09:00:00Z",
    driver_name: "Водитель стенда", price: 641,
  };
  for (const [lang, condition, driver] of [
    ["ru", "Только женщины", "За рулём женщина"],
    ["ba", "Тик ҡатын-ҡыҙ", "Рулдә ҡатын-ҡыҙ"],
  ]) {
    const render = (womenOnly, verifiedWoman) => html(lang, m.h(m.NearbyRideCard, {
      ride: { ...ride, women_only: womenOnly, driver_is_woman: verifiedWoman }, onOpen: noop,
    }));
    for (const verifiedWoman of [true, false]) {
      const marked = render(true, verifiedWoman);
      assert.ok(marked.includes(condition), lang + ": на карточке пропало правило посадки");
      assert.ok(!marked.includes(driver), lang + ": условие дублируется соседней плашкой");
      assert.match(marked, /class="nrc nrc--women-only"/);
    }
    const ordinary = render(false, true);
    assert.ok(!ordinary.includes(condition));
    assert.ok(ordinary.includes(driver));
    assert.doesNotMatch(ordinary, /nrc--women-only/);
    const revoked = render(false, false);
    assert.ok(!revoked.includes(condition));
    assert.ok(!revoked.includes(driver));
  }
});

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
