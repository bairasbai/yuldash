// ================================================================
//  Фильтры по умолчанию и «Сбросить фильтры» в ленте.
//
//  1. «Только проверенные» — настройка раздела «Безопасность», а не чип ленты (в приложении в ряду
//     фильтров её нет). «Сбросить фильтры» в пустой ленте снимает условия и города, а её оставляет:
//     иначе одно нажатие молча выключило бы защиту, которую человек включил сам.
//  2. Условия — семь ключей приложения (women, child, pets, baggage, ac, nosmoke, quiet). «Город» и
//     «Цена до» из прежней версии сайта убраны: в приложении их нет, город заменён чипом «Откуда»,
//     а цену сервер не фильтрует — потолок в браузере давал бы ложное «поездок нет».
//     Сохранённое прежней версией не ломает загрузку: старые имена условий переезжают на новые
//     ключи, «город» и «цена» отбрасываются.
//
//  Исполняем настоящий filterPrefs.ts; localStorage подменён.
// ================================================================
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { build } from "esbuild";
import { all, bundleComponent, langMock, mount } from "./shallow-harness.mjs";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const { outputFiles } = await build({
  entryPoints: [root + "src/filterPrefs.ts"],
  bundle: true,
  write: false,
  platform: "node",
  format: "esm",
});
let serial = 0;
let bad = 0;

async function env() {
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  const fp = await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].text + `\n// ${serial++}`).toString("base64"));
  return { fp, store };
}
async function test(name, run) {
  try {
    await run(await env());
    console.log("✓ " + name);
  } catch (e) {
    bad++;
    console.log("✗ " + name + "\n    " + e.message);
  }
}

const KEY = "yuldash.filterPrefs";

// ---------------------------------------------------------------- хранение

// Решение Александра 17.10.2026: «Только проверенные» включены у всех, кто не выбирал. Кто сам выключил
// в «Безопасности» — так и остаётся. В хранилище поэтому лежит ВЫБОР человека (`verifiedOnly`), а не флаг.

await test("пусто → никаких условий, «проверенные» включены (никто не выбирал)", async ({ fp }) => {
  assert.deepEqual(fp.loadFilters(), { conditions: [], onlyTrusted: true, seats: 1 });
  assert.equal(fp.TRUSTED_BY_DEFAULT, true);
});

await test("сохранили условия → загрузили те же; «проверенные» экран «Фильтры» не записывает", async ({ fp, store }) => {
  fp.saveFilters({ conditions: ["quiet", "women"], onlyTrusted: true, seats: 1 });
  assert.deepEqual(fp.loadFilters(), { conditions: ["women", "quiet"], onlyTrusted: true, seats: 1 }, "порядок — как в шторке");
  assert.deepEqual(Object.keys(JSON.parse(store.get(KEY))), ["conditions", "seats"], "значение по умолчанию не стало «выбором человека»");
  fp.saveFilters({ conditions: ["pets"], onlyTrusted: false, seats: 1 });
  assert.equal(fp.loadFilters().onlyTrusted, true, "экран «Фильтры» не умеет выключать «проверенных»");
});

await test("выключил сам в «Безопасности» — так и остаётся, и после сохранения условий тоже", async ({ fp, store }) => {
  fp.saveVerifiedOnly(false);
  assert.deepEqual(fp.loadFilters(), { conditions: [], onlyTrusted: false, seats: 1 });
  fp.saveFilters({ conditions: ["child"], onlyTrusted: false, seats: 1 });
  assert.deepEqual(fp.loadFilters(), { conditions: ["child"], onlyTrusted: false, seats: 1 }, "условия не стёрли выбор");
  assert.deepEqual(JSON.parse(store.get(KEY)), { conditions: ["child"], seats: 1, verifiedOnly: false });
  fp.saveVerifiedOnly(true);
  assert.deepEqual(fp.loadFilters(), { conditions: ["child"], onlyTrusted: true, seats: 1 });
});

await test("прежняя версия: «onlyTrusted: false» неотличим от «не трогал» → включено; «true» — выбор, остаётся", async ({ fp, store }) => {
  // Прежний сайт писал onlyTrusted при каждом сохранении, в том числе с экрана «Фильтры»: false там значит
  // и «выключил сам», и «не трогал». Различить нельзя — безопасное значение по умолчанию.
  store.set(KEY, JSON.stringify({ conditions: ["pets"], onlyTrusted: false, seats: 1 }));
  assert.deepEqual(fp.loadFilters(), { conditions: ["pets"], onlyTrusted: true, seats: 1 });
  fp.saveFilters(fp.loadFilters());
  assert.deepEqual(JSON.parse(store.get(KEY)), { conditions: ["pets"], seats: 1 }, "двусмысленный флаг не переехал в «выбор»");
  // true прежде мог поставить только сам человек (по умолчанию было выключено) — это выбор.
  store.set(KEY, JSON.stringify({ conditions: [], onlyTrusted: true, seats: 1 }));
  fp.saveFilters(fp.loadFilters());
  assert.deepEqual(JSON.parse(store.get(KEY)), { conditions: [], seats: 1, verifiedOnly: true });
});

await test("прежнее сохранение (город, цена, старые имена условий) не ломает загрузку", async ({ fp, store }) => {
  store.set(KEY, JSON.stringify({
    city: "Сибай", maxPrice: 700, onlyTrusted: true,
    amenities: ["women_only", "child_seat", "pets", "baggage", "air_conditioner", "non_smoking", "quiet"],
  }));
  assert.deepEqual(fp.loadFilters(), {
    conditions: ["women", "child", "pets", "baggage", "ac", "nosmoke", "quiet"],
    onlyTrusted: true, seats: 1,
  });
});

await test("прежнее: город и цена просто отбрасываются", async ({ fp, store }) => {
  store.set(KEY, JSON.stringify({ city: "Уфа", maxPrice: 300, amenities: [], onlyTrusted: false, seats: 1 }));
  assert.deepEqual(fp.loadFilters(), { conditions: [], onlyTrusted: true, seats: 1 });
  fp.saveFilters(fp.loadFilters());
  const saved = JSON.parse(store.get(KEY));
  assert.ok(!("city" in saved) && !("maxPrice" in saved), "после первого сохранения прежних полей в хранилище нет");
});

await test("незнакомые ключи условий отбрасываются, остальные остаются", async ({ fp, store }) => {
  store.set(KEY, JSON.stringify({ conditions: ["pets", "teleport", 7, null, "quiet", "pets"], onlyTrusted: false, seats: 1 }));
  assert.deepEqual(fp.loadFilters().conditions, ["pets", "quiet"]);
});

await test("битое хранилище не роняет экран", async ({ fp, store }) => {
  for (const raw of ["{oops", "null", "[]", '"x"', '{"conditions":"women"}', '{"amenities":{"a":1}}']) {
    store.set(KEY, raw);
    assert.deepEqual(fp.loadFilters(), { conditions: [], onlyTrusted: true, seats: 1 }, raw);
  }
});

await test("хранилище недоступно — загрузка и сохранение не падают", async ({ fp }) => {
  globalThis.localStorage = {
    getItem: () => { throw new Error("blocked"); },
    setItem: () => { throw new Error("blocked"); },
    removeItem: () => { throw new Error("blocked"); },
  };
  assert.deepEqual(fp.loadFilters(), { conditions: [], onlyTrusted: true, seats: 1 }, "без хранилища — безопасное значение по умолчанию");
  assert.doesNotThrow(() => fp.saveFilters({ conditions: ["pets"], onlyTrusted: false, seats: 1 }));
  assert.doesNotThrow(() => fp.saveVerifiedOnly(false));
});

await test("«Безопасность» меняет только «проверенные»: условия по умолчанию остаются", async ({ fp }) => {
  fp.saveFilters({ conditions: ["pets"], onlyTrusted: true, seats: 1 });
  fp.saveVerifiedOnly(false);
  assert.deepEqual(fp.loadFilters(), { conditions: ["pets"], onlyTrusted: false, seats: 1 });
});

// ---------------------------------------------------------------- вкладка «Поездки»: те же правила

await test("число мест переживает смену настройки безопасности, старые значения проверяются", async ({ fp, store }) => {
  fp.saveFilters({ conditions: ["child"], seats: 4, onlyTrusted: true });
  fp.saveVerifiedOnly(false);
  assert.deepEqual(fp.loadFilters(), { conditions: ["child"], seats: 4, onlyTrusted: false });
  for (const seats of [0, 9, 1.5, "4", null]) {
    store.set(KEY, JSON.stringify({ seats }));
    assert.equal(fp.loadFilters().seats, 1);
  }
});

// «Проверенные водители на карте», как в приложении, режут только «Ближайшие». Раньше они резали и
// вкладку «Поездки», а её кнопка «Изменить фильтры» вела на экран без этого переключателя (приёмка PR151).
await test("вкладка «Поездки» режет только по условиям, «проверенные» её не касаются", async ({ fp }) => {
  const rides = [
    { id: 1, driver_verified: true, pets_allowed: true },
    { id: 2, driver_verified: false, pets_allowed: true },
    { id: 3, driver_verified: true },
  ];
  assert.deepEqual(fp.applyRideFilters(rides, { conditions: [], onlyTrusted: false, seats: 1 }).map((r) => r.id), [1, 2, 3]);
  assert.deepEqual(fp.applyRideFilters(rides, { conditions: ["pets"], onlyTrusted: false, seats: 1 }).map((r) => r.id), [1, 2]);
  assert.deepEqual(fp.applyRideFilters(rides, { conditions: ["pets"], onlyTrusted: true, seats: 1 }).map((r) => r.id), [1, 2]);
  assert.deepEqual(fp.applyRideFilters(rides, { conditions: [], onlyTrusted: true, seats: 1 }).map((r) => r.id), [1, 2, 3]);
  assert.equal(fp.isFilterActive({ conditions: [], onlyTrusted: false, seats: 1 }), false);
  assert.equal(fp.isFilterActive({ conditions: ["quiet"], onlyTrusted: false, seats: 1 }), true);
  assert.equal(fp.isFilterActive({ conditions: [], onlyTrusted: true, seats: 1 }), false, "чип «Фильтры включены» не врёт");
});

// ---------------------------------------------------------------- сброс в ленте (исходник экрана)

const home = readFileSync(root + "src/screens/HomeScreen.tsx", "utf8").replace(/\r\n/g, "\n");
const resetBody = (() => {
  const start = home.indexOf("function resetFeedFilters()");
  return home.slice(start, home.indexOf("\n  }\n", start));
})();

await test("сброс в ленте снимает условия, города и число мест", async () => {
  assert.ok(resetBody.length > 30, "функция сброса найдена");
  assert.match(resetBody, /setConditions\(\[\]\)/, "условия сняты");
  assert.match(resetBody, /cityFilter\.clear\(\)/, "города сняты");
});

await test("сброс не трогает «Только проверенные» и сохранённые настройки, а день снимает", async () => {
  assert.ok(!/verifiedOnly|onlyTrusted/.test(resetBody), "«проверенные» — настройка «Безопасности», сброс её не касается");
  assert.ok(!/saveFilters|localStorage/.test(resetBody), "«по умолчанию» меняют на экране «Фильтры»");
  // Пусто на выбранный день — тоже «Нет поездок с такими условиями», и сброс снимает день (как Android, приёмка PR148).
  assert.match(resetBody, /setDay\(null\)/);
  assert.match(resetBody, /setSeats\(1\)/);
});

await test("кнопка «Сбросить фильтры» в ленте подключена к этому сбросу", async () => {
  assert.match(home, /onClick=\{resetFeedFilters\}/);
});

await test("лента читает «проверенные» из настроек, а переключать (и сохранять) её не умеет", async () => {
  assert.match(home, /const \[storedVerifiedOnly\] = useState\(\(\) => loadFilters\(\)\.onlyTrusted\)/);
  assert.ok(!/setVerifiedOnly|setStoredVerifiedOnly|saveVerifiedOnly|saveFilters/.test(home), "«Показать» не меняет настройку «Безопасности»");
});

await test("«проверенные» по умолчанию и у гостя (17.10.2026); «Показать» снимает их только для этого поиска", async () => {
  assert.ok(!/authStatus/.test(home), "гостю безопасный выбор тоже по умолчанию — тупика нет, есть «Показать»");
  assert.match(home, /const verifiedOnly = nearbyVerifiedOnly\(storedVerifiedOnly, revealedFor, revealKey\);/);
  assert.match(home, /onShow=\{\(\) => setRevealedFor\(revealKey\)\}/);
  assert.match(home, /useEffect\(\(\) => setRevealedFor\(\(r\) => nearbyKeepReveal\(r, revealKey\)\), \[revealKey\]\);/, "сменил поиск — нажатие забыто");
});

await test("ссылка «выключить в Безопасности» — только когда больше нечего сбросить", async () => {
  assert.match(home, /!hasResettableFilter && verifiedOnly && \(/);
});

const safety = readFileSync(root + "src/screens/SafetyScreen.tsx", "utf8");
await test("переключатель в «Безопасности» записывает выбор человека (saveVerifiedOnly)", async () => {
  assert.match(safety, /saveVerifiedOnly\(next\)/);
  assert.ok(!/saveFilters/.test(safety), "через saveFilters выбор не сохранился бы");
});

await test("переключатель в «Безопасности» назван, как в приложении, и обещает только карту", async () => {
  assert.ok(safety.includes('appText("Проверенные водители на карте", "Картала раҫланған йөрөтөүселәр")'));
  assert.ok(safety.includes("В списке «Ближайшие» на карте показывать только проверенных водителей."));
  assert.ok(!safety.includes("принимать поездки"), "настройка ничего не «принимает» за человека");
});

for (const language of ["ru", "ba"]) await test("Safety screen reports a rejected filter write in " + language, async ({ fp, store }) => {
  const checkedBefore = language === "ru";
  store.set(KEY, JSON.stringify({ conditions: ["child"], seats: 4, verifiedOnly: checkedBefore }));
  let rejectWrite = true;
  globalThis.localStorage.setItem = (key, value) => {
    if (rejectWrite) throw new Error("fixture storage quota");
    store.set(key, String(value));
  };
  globalThis.__safetyFilterFixture = fp;
  try {
    const Screen = await bundleComponent("src/screens/SafetyScreen.tsx", {
      mocks: {
        "react-router-dom": "export const useNavigate = () => () => {}; export function Link() {return null;}",
        "/i18n/lang": langMock(language),
        "/filterPrefs": "export const loadFilters = (...args) => globalThis.__safetyFilterFixture.loadFilters(...args); export const saveVerifiedOnly = (...args) => globalThis.__safetyFilterFixture.saveVerifiedOnly(...args);",
      },
    });
    const view = mount(Screen);
    view.render();
    const checkbox = () => all(view.tree).find(node => node.type === "input" && node.props.type === "checkbox");
    const warning = () => all(view.tree).find(node => node.props?.role === "alert");

    assert.equal(checkbox().props.checked, checkedBefore);
    checkbox().props.onChange({ target: { checked: !checkedBefore } });
    view.render();
    assert.equal(checkbox().props.checked, checkedBefore, "a failed write keeps the last known selection");
    assert.equal(fp.loadFilters().onlyTrusted, checkedBefore);
    assert.equal(warning()?.props.children, language === "ru"
      ? "Не получилось сохранить фильтр. Попробуй ещё раз."
      : "Фильтрҙы һаҡлап булманы. Ҡабатлап ҡара.");

    rejectWrite = false;
    checkbox().props.onChange({ target: { checked: !checkedBefore } });
    view.render();
    assert.equal(checkbox().props.checked, !checkedBefore);
    assert.equal(warning(), undefined);
    assert.deepEqual(fp.loadFilters(), { conditions: ["child"], seats: 4, onlyTrusted: !checkedBefore });
    view.unmount();
  } finally {
    delete globalThis.__safetyFilterFixture;
  }
});

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
