// ================================================================
//  Остальные нижние шторки сайта уходят вниз, как шторки ленты и поездки (useSheetExit, 17.10.2026):
//  такси (причина отмены заказа, «почему не сможешь» у водителя, жалоба на цену), посылки (код
//  вручения), оплата (способ расчёта), заявки (отклик водителя, отмена заявки). Тап по затемнению и
//  кнопка «закрыть» — шторка уезжает, затемнение гаснет, и только потом её убирают; без движения —
//  сразу; во время ухода отправить из шторки ничего нельзя (она inert, а кнопки заперты).
//
//  Исполняем настоящие компоненты шторок и настоящий useSheetExit; React — крошечная заглушка
//  (fake-react.mjs), всё соседнее (сеть, иконки, экраны) подменено.
//  Сторож в начале набора: шторку с голым className="sheet-backdrop" (мгновенное закрытие) в сайт
//  больше не добавить — исключения названы поимённо и с причиной.
// ================================================================
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { browser, FakeEl, finish, flat, JSX, load, mount, PORTAL, portals, REACT, root, settle, test, text } from "./fake-react.mjs";

const h = (globalThis.__restExit = { calls: [], reply: null, lang: "ru", feed: null });

/** Язык переключается в проверке: `h.lang = "ba"` — appText отдаёт башкирский. */
const LANG_SWITCH = `export const useLang = () => { const ba = globalThis.__restExit.lang === "ba"; return { lang: ba ? "ba" : "ru", appText: (ru, b) => (ba ? b : ru), t: (k) => k }; };`;

// ---------------------------------------------------------------- сторож: шторка без ухода

/** Файлы сайта, где `sheet-backdrop` можно назвать напрямую, — и почему. */
const NOT_A_BOTTOM_SHEET = {
  "screens/MyDataScreen.tsx":
    "«Удалить документы?» — окно по центру (.my-data-dialog, свой fadeUp), а не нижняя шторка: sheetDown ему не к лицу",
};
/** Сам хук: класс затемнения для всех шторок отдаёт он (`backdropClass`). */
const HOOK_FILE = "components/useSheetExit.ts";

function sourceFiles(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = dir + "/" + name;
    return statSync(path).isDirectory() ? sourceFiles(path) : /\.tsx?$/.test(path) ? [path] : [];
  });
}

/** Код без комментариев: слово в пояснении («так уходит .sheet-backdrop») — не шторка. */
const withoutComments = (src) => src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:\w"'`])\/\/.*$/gm, "$1");

/** Какие из файлов называют `sheet-backdrop` сами — в любом виде className: строкой, в {}, шаблоном, склейкой, через cx(). */
function namesBackdropDirectly(files) {
  return Object.keys(files).filter((name) => name !== HOOK_FILE && !(name in NOT_A_BOTTOM_SHEET) && /sheet-backdrop/.test(withoutComments(files[name])));
}

await test("сторож: любая запись sheet-backdrop вне хука ловится — строка, {}, шаблон, склейка, cx(); пояснения и backdropClass — нет", async () => {
  const bad = {
    "a.tsx": '<div className="sheet-backdrop" onClick={x}>',
    "b.tsx": '<div className="sheet-backdrop extra">',
    "c.tsx": '<div className={"sheet-backdrop"}>',
    "d.tsx": "<div className={'sheet-backdrop'}>",
    "e.tsx": "<div className={`sheet-backdrop ${on ? 'is-on' : ''}`}>",
    "f.tsx": '<div className={"sheet-backdrop" + (on ? " is-on" : "")}>',
    "g.tsx": '<div className={cx("a", "sheet-backdrop")}>',
    "h.ts": 'export const BACKDROP = "sheet-backdrop";',
    "i.tsx": '<div className="x"> {/* ok */} <div className={"sheet-backdrop"}></div></div> // sheet-backdrop',
  };
  assert.deepEqual(namesBackdropDirectly(bad), Object.keys(bad), "каждая запись поймана");
  const fine = {
    "p.tsx": "<div className={exit.backdropClass} onClick={exit.close}>",
    "q.tsx": "// так уходит .sheet-backdrop\nconst a = 1;",
    "r.tsx": "/* .sheet-backdrop.is-leaving */\nconst a = 1; // и sheet-backdrop тут\nconst url = 'https://x.y/z';",
    "components/useSheetExit.ts": 'backdropClass: "sheet-backdrop" + (mode === "down" ? " is-leaving" : "")',
    "screens/MyDataScreen.tsx": '<div className="sheet-backdrop" onMouseDown={close}>',
  };
  assert.deepEqual(namesBackdropDirectly(fine), [], "пояснения, хук и названное исключение — не нарушение");
});

await test("сторож: каждая нижняя шторка сайта уходит через useSheetExit, sheet-backdrop никто не называет сам", async () => {
  const files = Object.fromEntries(sourceFiles(root + "src").map((f) => [f.slice((root + "src/").length), readFileSync(f, "utf8")]));
  assert.deepEqual(namesBackdropDirectly(files), [], "шторка закрывается мгновенно — подключи useSheetExit (backdropClass, onAnimationEnd, ref)");
  for (const [file, why] of Object.entries(NOT_A_BOTTOM_SHEET)) {
    assert.ok(/sheet-backdrop/.test(files[file]), `исключение ${file} устарело (${why}) — убери из списка`);
  }
});

const CONVERTED = [
  "components/PayMethodPicker.tsx",
  "components/PriceComplaint.tsx",
  "components/TaxiDriverTripActions.tsx",
  "components/parcelUi.tsx",
  "screens/InstantOrderScreen.tsx",
  "screens/MyRequestsScreen.tsx",
  "screens/RequestsFeedScreen.tsx",
];

await test("сторож: у каждой из семи шторок затемнение, движение и ref — от хука", async () => {
  for (const file of CONVERTED) {
    const src = readFileSync(root + "src/" + file, "utf8");
    assert.match(src, /import \{ useSheetExit \} from "[./]+(components\/)?useSheetExit"/, `${file}: хук подключён`);
    assert.match(src, /className=\{exit\.backdropClass\}/, `${file}: затемнение — exit.backdropClass`);
    assert.match(src, /onAnimationEnd=\{exit\.onAnimationEnd\}/, `${file}: конец движения слышит сама шторка`);
    assert.match(src, /ref=\{(sheetRef|dialogRef)\}/, `${file}: хук держит шторку по ref`);
    assert.match(src, /exit\.leaving/, `${file}: уходящая шторка ничего не отправляет`);
  }
});

// ---------------------------------------------------------------- сторож: шторка — в <body>
//
// Живая проверка 17.10.2026: «Почему не сможешь?» у водителя такси открывалась внутри карточки, которая
// после своего появления (fadeUp … both) так и держит transform. А position: fixed внутри предка с
// transform отсчитывается от этого предка: затемнение 356×158 вместо 390×844, заголовок и первая причина —
// под картой, кнопки поездки торчат снизу. «Жалоба на цену» и «Способ оплаты» — то же внутри панели такси.
// Поэтому каждая нижняя шторка рисуется через exit.portal — в <body>, где предков с transform нет.

/** Все нижние шторки сайта: семь выше, шторка поездки и шторки ленты. */
const ALL_SHEETS = [...CONVERTED, "components/RideSheet.tsx", "components/NearbyFilters.tsx"];

await test("сторож: каждая нижняя шторка рисуется в <body> (exit.portal) — затемнение на весь экран, где бы её ни открыли", async () => {
  const users = sourceFiles(root + "src")
    .map((f) => f.slice((root + "src/").length))
    .filter((f) => f !== HOOK_FILE && /exit\.backdropClass/.test(readFileSync(root + "src/" + f, "utf8")));
  assert.deepEqual(users.sort(), [...ALL_SHEETS].sort(), "список шторок сверен: новую шторку допиши в ALL_SHEETS");
  for (const file of ALL_SHEETS) {
    const src = withoutComments(readFileSync(root + "src/" + file, "utf8"));
    assert.match(src, /return exit\.portal\(\s*<div className=\{exit\.backdropClass\}/, `${file}: затемнение со шторкой — через exit.portal`);
    assert.ok(!/createPortal/.test(src), `${file}: свой createPortal не нужен — портал один, в хуке`);
    assert.match(src, /\{\.\.\.exit\.dialogProps\}/, `${file}: шторка — диалог из хука (role, aria-modal, фокус, Esc, Tab)`);
    assert.match(src, /aria-label(ledby)?=\{/, `${file}: у диалога есть имя для читалки`);
    const rest = src.slice(src.indexOf("useSheetExit("));
    const next = rest.search(/\n(export )?(default )?function /); // шторка кончается, где начинается следующий компонент
    const sheetBody = next > 0 ? rest.slice(0, next) : rest;
    assert.ok(!/role="dialog"|onKeyDown=|\.focus\(\)/.test(sheetBody), `${file}: своей клавиатуры и фокуса у шторки нет — всё в хуке`);
  }
  assert.match(readFileSync(root + "src/" + HOOK_FILE, "utf8"), /createPortal\(node, document\.body\)/, "хук выносит в <body>");
});

await test("стили: затемнение — position: fixed с inset: 0; из <body> оно отсчитывается от окна, то есть на весь экран", async () => {
  const rule = readFileSync(root + "src/ui.css", "utf8").match(/\.sheet-backdrop \{([^}]*)\}/)?.[1] ?? "";
  assert.match(rule, /position:\s*fixed/);
  assert.match(rule, /inset:\s*0/);
});

// ---------------------------------------------------------------- подмена соседей

/** Подмена всего, что файл импортирует, кроме `real`: компонент — строка-имя, функция — свой ответ из over. */
function autoStubs(file, over = [], real = []) {
  const src = readFileSync(root + "src/" + file, "utf8");
  const list = [[/^react$/, REACT], [/^react\/jsx-runtime$/, JSX], [/^react-dom$/, PORTAL], [/\/i18n\/lang$/, LANG_SWITCH], ...over];
  const escape = (x) => x.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
  const seen = new Set();
  for (const m of src.matchAll(/(?:^|\n)\s*(?:import|export)\s+(type\s+)?([^;]*?)\s+from\s+"([^"]+)"/g)) {
    const [, isType, clause, path] = m;
    if (isType || seen.has(path) || list.some(([re]) => re.test(path)) || real.some((re) => re.test(path))) continue;
    seen.add(path);
    const named = (clause.match(/\{([\s\S]*?)\}/)?.[1] ?? "")
      .split(",")
      .map((x) => x.trim())
      .filter((x) => x && !x.startsWith("type "))
      .map((x) => x.split(/\s+as\s+/)[0].trim());
    const def = clause.replace(/\{[\s\S]*?\}/, "").replace(/,/g, "").trim();
    list.push([
      new RegExp("^" + escape(path) + "$"),
      (def && !def.startsWith("*") && !m[0].includes("export") ? `export default "${def}";` : "") +
        (named.length ? `export const ${named.map((n) => `${n} = "${n}"`).join(", ")};` : ""),
    ]);
  }
  return list;
}
const SHEET_EXIT = [/useSheetExit$/];

// ---------------------------------------------------------------- стенд шторки

const ESC = { key: "Escape", stopPropagation() {}, preventDefault() {} };
const ended = (el) => el.props.onAnimationEnd({ target: el, currentTarget: el, animationName: "sheetDown" });
const hasClass = (n, cls) => (n.props?.className ?? "").split(" ").includes(cls);

/** Открытая шторка: рисуем настоящий компонент; закрытия считаем; события — как от пальца. */
function open(Sheet, props) {
  const closes = [];
  const s = mount(Sheet, { ...props, onClose: () => (closes.push(1), props.onClose?.()) });
  const x = {
    s,
    closes,
    backdrop: () => s.tree,
    sheet: () => flat(s.tree).find((n) => n.props?.onAnimationEnd),
    leaving: () => /\bis-leaving\b/.test(s.tree.props.className),
    button: (match) =>
      flat(s.tree).find((n) => n.type === "button" && (typeof match === "string" ? text(n).includes(match) || hasClass(n, match) : match(n))),
    /** Тап по затемнению. */
    tapBackdrop: () => s.tree.props.onClick({ stopPropagation() {} }),
    finish: () => ended(x.sheet()),
    node: () => x.sheet().props.ref?.current,
  };
  return x;
}

// ---------------------------------------------------------------- 1. способ расчёта (оплата)

const Pay = await load("src/components/PayMethodPicker.tsx", autoStubs("components/PayMethodPicker.tsx", [[/\/analytics$/, `export const track = (n) => globalThis.__restExit.calls.push(["track", n]);`]], SHEET_EXIT));

// ---------------------------------------------------------------- 2. жалоба на цену (такси)

const Complaint = await load(
  "src/components/PriceComplaint.tsx",
  autoStubs("components/PriceComplaint.tsx", [[/\/api\/instant$/, `export const sendPriceComplaint = (body) => globalThis.__restExit.send(body);`]], SHEET_EXIT)
);

// ---------------------------------------------------------------- 3. «почему не сможешь» (такси, водитель)

const Driver = await load(
  "src/components/TaxiDriverTripActions.tsx",
  autoStubs(
    "components/TaxiDriverTripActions.tsx",
    [
      [/\/api\/client$/, `export class ApiError extends Error {}
        export const getAccountSession = () => globalThis.__restExit.owner;
        export const isAccountSession = (owner) => owner === globalThis.__restExit.owner;`],
      [/\/api\/instant$/, `const call = (n) => (...a) => globalThis.__restExit.api(n, ...a); export const acceptDestination = call("accept"), ackPaymentMethod = call("ackPay"), ackDestination = call("ack"), declineDestination = call("decline"), setStop = (...args) => globalThis.__restExit.setStop(...args);`],
      [/\/PayMethodPicker$/, `export const PAY_METHODS_OPEN = [{ code: "cash", ru: "Наличные", ba: "Наличный" }, { code: "sbp", ru: "СБП", ba: "СБП" }, { code: "negotiate", ru: "Договоримся", ba: "Килешәбеҙ" }];`],
    ],
    SHEET_EXIT
  )
);

const Instant = await load('export * from "./src/api/instant";', [
  [/^\.\/client$/, `const call = (name) => (...args) => globalThis.__restExit.api(name, ...args);
    export const apiCommand = call("command"), apiPost = call("post"), apiGet = call("get");
    export const getAccountSession = () => globalThis.__restExit.owner;
    export const isAccountSession = (owner) => owner === globalThis.__restExit.owner;`],
]);
h.setStop = Instant.setStop;

// ---------------------------------------------------------------- 4. причина отмены заказа (такси)

const Taxi = await load(
  "src/screens/InstantOrderScreen.tsx",
  autoStubs("screens/InstantOrderScreen.tsx", [[/\/api\/client$/, `export class ApiError extends Error {} export const getSessionGeneration=()=>"owner", getAccountSession=()=>null;`]], [...SHEET_EXIT, /\/utils\/format$/])
);

// ---------------------------------------------------------------- 5. код вручения (посылки)

const Parcel = await load("src/components/parcelUi.tsx", autoStubs("components/parcelUi.tsx", [], SHEET_EXIT));

// ---------------------------------------------------------------- 6. отклик на заявку · 7. отмена заявки

const Respond = await load(
  "src/screens/RequestsFeedScreen.tsx",
  autoStubs(
    "screens/RequestsFeedScreen.tsx",
    [
      [/\/RequestChildRestraint$/, `export const useRestraintOfferCapability=()=>({state:'off'});export const RestraintOfferStatus='RestraintOfferStatus';`],
      [/\/api\/client$/, `export class ApiError extends Error { constructor(m) { super(m); } } export const getSessionGeneration=()=>"test-owner",isAccountSession=()=>true,API_BASE="https://api.example.test";`],
      [/\/auth\/AuthProvider$/, `export const useAuth=()=>({user:{id:8,role:'driver'}});`],
      [/\/features$/, `export const getFeatures = () => ({ rides: true, parcels: true }); export const useFeatures = getFeatures;`],
      [/\/featureRules$/, `export const isRideCategoryOpen = () => true;`],
      [/\/api\/requests$/, `export const fetchChildRestraintOffer=()=>{};export const withdrawResponse=async()=>({ok:true}),fetchMyResponses=async()=>[];export const fetchRequestsFeed = () => (globalThis.__restExit.feed ? Promise.resolve({items:globalThis.__restExit.feed,partial:false}) : new Promise(() => {})); export const respondToRequest = (...a) => globalThis.__restExit.api("respond", ...a);`],
      [/\/analytics$/, `export const track = (n) => globalThis.__restExit.calls.push(["track", n]);`],
      [/^react-router-dom$/, `export const useNavigate = () => () => {};`],
      [/\/useScrollMemory$/, `export const useScrollMemory = () => {};`],
    ],
    // format.ts настоящий: проверяем, как заявка склоняет «место», настоящим pluralRu.
    [...SHEET_EXIT, /\/utils\/format$/, /\/utils\/requestWheelchair$/]
  )
);
const MyRequests = await load(
  "src/screens/MyRequestsScreen.tsx",
  autoStubs("screens/MyRequestsScreen.tsx", [[/\/api\/requests$/, `export const cancelRequest = (...a) => globalThis.__restExit.api("cancelRequest", ...a); export const fetchMatchRides = () => new Promise(() => {}); export const fetchMyRequests = () => new Promise(() => {});`]], [...SHEET_EXIT, /\/utils\/requestWheelchair$/])
);

/** Ответы «сети» подменяются в каждой проверке; вызовы пишем. */
h.api = (name, ...args) => (h.calls.push([name, ...args]), h.reply(name, ...args));
h.send = (body) => (h.calls.push(["complaint", body]), h.reply("complaint", body));
const reset = (reply = async () => ({ id: 1 })) => {
  h.calls = [];
  h.reply = reply;
  h.lang = "ru";
  h.feed = null;
  h.owner = { generation: "driver-session", userId: 8 };
  browser.reduced = false;
};
const called = (name) => h.calls.filter((c) => c[0] === name);

// ---------------------------------------------------------------- общие проверки всех семи

const reqRow = { id: 5, from_city: "Уфа", to_city: "Сибай", desired_at: "2030-01-01T10:00:00", seats: 1, status: "active", comment: "", max_price: 0 };
const feedItem = { id: 9, from_city: "Уфа", to_city: "Сибай", desired_at: "2030-01-01T10:00:00", seats: 1, prefs: [], passenger_name: "Айгуль", responded: false };

/**
 * Что нужно знать о каждой шторке: как открыть, чем закрыть без отправки, чем «отправить» и что
 * при этом считается вызовом (сколько раз ушло на сервер / было выбрано).
 */
const SHEETS = [
  {
    name: "способ расчёта (оплата)",
    open: () => open(Pay.PayMethodSheet, { value: "cash", onPick: (m) => h.calls.push(["pick", m]) }),
    dismiss: (x) => x.button("Закрыть").props.onClick(),
    submit: (x) => x.button("СБП").props.onClick(),
    sent: () => called("pick").length,
  },
  {
    name: "жалоба на цену (такси)",
    open: () => open(Complaint.PriceComplaintSheet, { busy: false, comment: "", onComment() {}, onSend: async (r) => (h.calls.push(["complaint", r]), true) }),
    dismiss: (x) => x.button("Закрыть").props.onClick(),
    submit: (x) => x.button("Дорого для такого расстояния").props.onClick(),
    sent: () => called("complaint").length,
    submitDisabled: (x) => x.button("Дорого для такого расстояния").props.disabled,
  },
  {
    name: "«почему не сможешь» (такси, водитель)",
    open: () => open(Driver.DeclineWhySheet, { busy: false, onDecline: async (c) => (h.calls.push(["decline", c]), true) }),
    dismiss: (x) => x.button("Всё-таки поеду").props.onClick(),
    submit: (x) => x.button("Смена заканчивается").props.onClick(),
    sent: () => called("decline").length,
    submitDisabled: (x) => x.button("Смена заканчивается").props.disabled,
  },
  {
    name: "причина отмены заказа (такси)",
    open: () => open(Taxi.CancelSheet, { feeKop: 0, busy: false, reason: null, onPick() {}, onConfirm: () => h.calls.push(["confirm"]) }),
    dismiss: (x) => x.button("Не отменять").props.onClick(),
    submit: (x) => x.button("btn-danger").props.onClick(),
    sent: () => called("confirm").length,
    submitDisabled: (x) => x.button("btn-danger").props.disabled,
  },
  {
    name: "код вручения (посылки)",
    open: () => {
      const x = open(Parcel.CodeDialog, { busy: false, error: null, onSubmit: (code) => h.calls.push(["code", code]) });
      flat(x.s.tree).find((n) => n.type === "input").props.onChange({ target: { value: "abc123" } });
      x.s.render();
      return x;
    },
    dismiss: (x) => x.button("Отмена").props.onClick(),
    submit: (x) => x.button("submit-btn").props.onClick(),
    sent: () => called("code").length,
    submitDisabled: (x) => x.button("submit-btn").props.disabled,
  },
  {
    name: "отклик на заявку (заявки)",
    open: () => open(Respond.RespondSheet, { item: feedItem, onDone: (id) => h.calls.push(["done", id]) }),
    dismiss: null,
    submit: (x) => x.button("sheet__cta").props.onClick(),
    sent: () => called("respond").length,
    submitDisabled: (x) => x.button("sheet__cta").props.disabled,
  },
  {
    name: "отмена заявки (заявки)",
    open: () => open(MyRequests.CancelRequestSheet, { request: reqRow, onCancelled: (u) => h.calls.push(["cancelled", u.id]) }),
    dismiss: (x) => x.button("Оставить").props.onClick(),
    submit: (x) => x.button("btn-danger").props.onClick(),
    sent: () => called("cancelRequest").length,
    submitDisabled: (x) => x.button("btn-danger").props.disabled,
  },
];

/**
 * Второе действие внизу шторки — одно на все: текстовая кнопка во всю ширину (.btn-ghost.sheet__dismiss).
 * «Не отменять» была узкой рамочной кнопкой слева под красной во всю ширину (живая проверка 17.10.2026).
 * «Отмена заявки» — не здесь: там «Оставить» и «Отменить» стоят рядом (.sheet__actions).
 */
const BOTTOM_DISMISS = {
  "способ расчёта (оплата)": "Закрыть",
  "жалоба на цену (такси)": "Закрыть",
  "«почему не сможешь» (такси, водитель)": "Всё-таки поеду",
  "причина отмены заказа (такси)": "Не отменять",
  "код вручения (посылки)": "Отмена",
};

await test("стили: .sheet__dismiss — во всю ширину, отступ со шкалы", async () => {
  const rule = readFileSync(root + "src/ui.css", "utf8").match(/\.sheet__dismiss \{([^}]*)\}/)?.[1] ?? "";
  assert.match(rule, /width:\s*100%/);
  assert.match(rule, /margin-top:\s*var\(--space-sm\)/);
  assert.match(rule, /font-size:\s*var\(--font-button\)/, "16, как кнопка: «Я выхожу» не мельче «Всё равно отменить»");
  assert.match(rule, /font-weight:\s*var\(--weight-bold\)/);
});

for (const sheet of SHEETS) {
  const t = (what) => `${sheet.name}: ${what}`;

  await test(t("рисуется в <body>, а не там, где её открыли, — затемнение на весь экран"), async () => {
    reset();
    const before = portals().length;
    const x = sheet.open();
    const call = portals().at(-1);
    assert.ok(portals().length > before, "через портал");
    assert.equal(call.container, globalThis.document.body, "в <body>");
    assert.equal(call.node, x.s.tree, "вынесено затемнение целиком, вместе со шторкой");
    assert.match(call.node.props.className, /\bsheet-backdrop\b/);
  });

  await test(t("диалог для читалки: role=dialog, aria-modal, заголовок; фокус внутрь, Esc уводит, фокус обратно"), async () => {
    reset();
    const opener = new FakeEl("кнопка, которой открыли");
    opener.focus();
    const x = sheet.open();
    const el = x.sheet();
    assert.equal(el.props.role, "dialog", "role=dialog — на самой шторке");
    assert.equal(el.props["aria-modal"], true, "aria-modal");
    const title = flat(el).find((n) => n.props?.id && n.props.id === el.props["aria-labelledby"]);
    assert.ok(title && text(title).trim(), "aria-labelledby ведёт на заголовок с текстом");
    const active = globalThis.document.activeElement;
    assert.ok(active === x.node() || flat(el).some((n) => n.props?.ref?.current === active), "фокус перенесён в шторку");
    el.props.onKeyDown(ESC);
    x.s.render();
    assert.ok(x.leaving(), "Esc уводит шторку вниз");
    x.finish();
    x.s.unmount();
    assert.equal(globalThis.document.activeElement, opener, "убрали — фокус вернулся туда, откуда открыли");
  });

  if (sheet.name in BOTTOM_DISMISS) {
    await test(t(`«${BOTTOM_DISMISS[sheet.name]}» — внизу, текстовая кнопка во всю ширину, как во всех шторках`), async () => {
      reset();
      const x = sheet.open();
      const btn = x.button(BOTTOM_DISMISS[sheet.name]);
      assert.ok(hasClass(btn, "btn-ghost") && hasClass(btn, "sheet__dismiss"), `класс: ${btn.props.className}`);
      assert.equal(flat(x.sheet()).filter((n) => n.type === "button").at(-1), btn, "последнее действие шторки");
      assert.equal(btn.props.style, undefined, "отступы — из .sheet__dismiss, без своих чисел");
    });
  }

  await test(t("тап по затемнению — уезжает вниз, затемнение гаснет, потом пропадает"), async () => {
    reset();
    const x = sheet.open();
    assert.equal(x.backdrop().props.className, "sheet-backdrop", "открытая шторка — без ухода");
    x.tapBackdrop();
    x.s.render();
    assert.equal(x.closes.length, 0, "не пропала в тот же кадр");
    assert.ok(x.leaving(), "включилось движение ухода (is-leaving)");
    assert.equal(x.node().inert, true, "уходящая шторка inert: ни нажать, ни Tab");
    x.finish();
    assert.equal(x.closes.length, 1, "доехала — убрана");
    x.tapBackdrop();
    x.finish();
    assert.equal(x.closes.length, 1, "повторное нажатие во время ухода не закрывает второй раз");
  });

  if (sheet.dismiss) {
    await test(t("кнопка «закрыть» уводит шторку так же"), async () => {
      reset();
      const x = sheet.open();
      sheet.dismiss(x);
      x.s.render();
      assert.ok(x.leaving());
      assert.equal(x.closes.length, 0);
      x.finish();
      assert.equal(x.closes.length, 1);
    });
  }

  await test(t("«Уменьшить движение» — закрывается сразу"), async () => {
    reset();
    browser.reduced = true;
    try {
      const x = sheet.open();
      x.tapBackdrop();
      x.s.render();
      assert.equal(x.closes.length, 1);
      assert.ok(!x.leaving());
    } finally {
      browser.reduced = false;
    }
  });

  await test(t("пока шторка уходит, отправить из неё нельзя"), async () => {
    reset();
    const control = sheet.open();
    sheet.submit(control);
    await settle(control.s);
    assert.equal(sheet.sent(), 1, "до ухода отправка работает");

    reset();
    const x = sheet.open();
    x.tapBackdrop();
    x.s.render();
    assert.ok(x.leaving());
    if (sheet.submitDisabled) assert.equal(sheet.submitDisabled(x), true, "кнопка заперта");
    sheet.submit(x); // даже если нажатие дошло
    await settle(x.s);
    assert.equal(sheet.sent(), 0, "из уходящей шторки ничего не ушло");
  });

  await test(t("в разметке: ref на шторке, конец движения слушает сама шторка"), async () => {
    reset();
    const x = sheet.open();
    assert.ok(x.sheet().props.ref, "хук держит шторку по ref");
    x.tapBackdrop();
    x.s.render();
    // всплывшее движение чего-то внутри шторки её не закрывает
    x.sheet().props.onAnimationEnd({ target: {}, currentTarget: x.sheet(), animationName: "sheetDown" });
    x.sheet().props.onAnimationEnd({ target: x.sheet(), currentTarget: x.sheet(), animationName: "other" });
    assert.equal(x.closes.length, 0);
  });
}

// ---------------------------------------------------------------- свои пути каждой шторки

await test("оплата: выбор запоминается сразу и шторка уходит; повторный выбор во время ухода не принимается", async () => {
  reset();
  const x = open(Pay.PayMethodSheet, { value: "cash", onPick: (m) => h.calls.push(["pick", m]) });
  x.button("СБП").props.onClick();
  x.s.render();
  assert.deepEqual(called("pick"), [["pick", "sbp"]]);
  assert.ok(x.leaving(), "выбрал — шторка уезжает");
  assert.equal(x.closes.length, 0);
  x.button("Договоримся").props.onClick();
  assert.equal(called("pick").length, 1, "второй тап по пути вниз ничего не меняет");
  x.finish();
  assert.equal(x.closes.length, 1);
});

await test("оплата: «Скоро» — не выбор, шторка остаётся", async () => {
  reset();
  const x = open(Pay.PayMethodSheet, { value: "cash", onPick: (m) => h.calls.push(["pick", m]) });
  x.button("Картой в приложении").props.onClick();
  x.s.render();
  assert.deepEqual(called("track"), [["track", "pay_wanted_card"]], "интерес к карте записан");
  assert.ok(!x.leaving());
  assert.equal(called("pick").length, 0);
});

await test("оплата: PayMethodPicker — кнопка → шторка → выбор → шторка ушла; кнопка всё время на месте (туда вернётся фокус)", async () => {
  reset();
  const picks = [];
  const picker = mount(Pay.default, { value: "cash", onChange: (m) => picks.push(m) });
  const cta = () => flat(picker.tree).find((n) => n.type === "button");
  const sheetIn = () => flat(picker.tree).find((n) => /^PayMethodSheet\d*$/.test(n.type?.name ?? ""));
  assert.ok(!sheetIn(), "закрыта");
  cta().props.onClick();
  picker.render();
  const sheetEl = sheetIn();
  assert.ok(sheetEl, "открыта отдельным компонентом");
  assert.ok(cta(), "кнопка под шторкой не пропадает: шторка уйдёт — фокус вернётся на неё (приёмка PR181)");
  const x = open(sheetEl.type, sheetEl.props);
  x.button("СБП").props.onClick();
  assert.deepEqual(picks, ["sbp"], "выбор дошёл до заказа");
  x.s.render();
  assert.ok(x.leaving(), "шторка уезжает");
  picker.render();
  assert.ok(sheetIn(), "пока едет — ещё на странице");
  x.finish();
  picker.render();
  assert.ok(!sheetIn() && cta(), "шторка убрана, кнопка на месте");
});

await test("жалоба: сервер принял — «Спасибо» стоит под уходящей шторкой, шторка уезжает и пропадает", async () => {
  reset(async () => ({ ok: true }));
  const c = mount(Complaint.default, { price: 500 });
  flat(c.tree).find((n) => n.type === "button").props.onClick();
  c.render();
  const sheetEl = flat(c.tree).find((n) => /^PriceComplaintSheet\d*$/.test(n.type?.name ?? ""));
  assert.ok(sheetEl, "шторка открыта");
  assert.ok(flat(c.tree).some((n) => n.type === "button" && /Что-то не так/.test(text(n))), "кнопка жалобы под шторкой остаётся — туда вернётся фокус (приёмка PR181)");
  const x = open(sheetEl.type, sheetEl.props);
  x.button("Дорого для такого расстояния").props.onClick();
  await settle(c, x.s);
  assert.equal(called("complaint").length, 1);
  assert.ok(x.leaving(), "после ответа сервера шторка уходит");
  assert.match(text(c.tree), /Спасибо/, "благодарность на месте");
  assert.equal(x.closes.length, 0, "ещё не доехала");
  x.finish();
  sheetEl.props.onClose();
  c.render();
  assert.ok(!flat(c.tree).some((n) => /^PriceComplaintSheet\d*$/.test(n.type?.name ?? "")), "шторка убрана");
  assert.match(text(c.tree), /Спасибо/);
});

for (const [label, reply] of [
  ["отказ сети", async () => { throw new Error("нет связи"); }],
  ["ответ без подтверждения", async () => ({ ok: false })],
]) {
  await test(`жалоба: ${label} сохраняет черновик для повторной отправки`, async () => {
    reset(reply);
    const c = mount(Complaint.default, { price: 500 });
    const sheet = () => flat(c.tree).find((n) => /^PriceComplaintSheet\d*$/.test(n.type?.name ?? ""));
    flat(c.tree).find((n) => n.type === "button").props.onClick();
    c.render();
    sheet().props.onComment("Тестовый комментарий");
    c.render();
    const x = open(sheet().type, sheet().props);
    x.button("Другое").props.onClick();
    await settle(c, x.s);
    assert.ok(!x.leaving(), "при неподтверждённой жалобе форма остаётся");
    assert.ok(!/Спасибо/.test(text(c.tree)));
    assert.equal(sheet().props.comment, "Тестовый комментарий");
    const after = open(sheet().type, sheet().props);
    assert.ok(flat(after.s.tree).some((node) => node.props?.role === "alert"));
    reset(async () => ({ ok: true }));
    after.button("Другое").props.onClick();
    await settle(c, after.s);
    assert.equal(called("complaint")[0][1].comment, "Тестовый комментарий");
    assert.ok(after.leaving());
    assert.match(text(c.tree), /Спасибо/);
  });
}

await test("жалоба: во время отправки вторая жалоба не уходит", async () => {
  let release;
  reset(() => new Promise((r) => (release = r)));
  const c = mount(Complaint.default, { price: 500 });
  flat(c.tree).find((n) => n.type === "button").props.onClick();
  c.render();
  const sheetEl = flat(c.tree).find((n) => /^PriceComplaintSheet\d*$/.test(n.type?.name ?? ""));
  const x = open(sheetEl.type, sheetEl.props);
  x.button("Другое").props.onClick();
  x.button("Другое").props.onClick();
  c.render();
  const again = flat(c.tree).find((n) => /^PriceComplaintSheet\d*$/.test(n.type?.name ?? ""));
  again.props.onSend("other");
  assert.equal(called("complaint").length, 1);
  release({ ok: true });
  await settle(c, x.s);
});

await test("«почему не сможешь»: сервер принял — шторка уходит; отказал — остаётся, можно выбрать другую причину", async () => {
  reset();
  let ok = false;
  const x = open(Driver.DeclineWhySheet, { busy: false, onDecline: async (c) => (h.calls.push(["decline", c]), ok) });
  x.button("Смена заканчивается").props.onClick();
  await settle(x.s);
  assert.ok(!x.leaving(), "отказ сервера — шторка на месте");
  ok = true;
  x.s.render();
  x.button("Не хватит топлива").props.onClick();
  await settle(x.s);
  assert.deepEqual(called("decline").map((c) => c[1]), ["shift_end", "no_fuel"]);
  assert.ok(x.leaving(), "принял — шторка уходит");
  assert.equal(x.closes.length, 0);
  x.finish();
  assert.equal(x.closes.length, 1);
});

await test("«почему не сможешь»: в экране водителя шторка настоящая — отказ идёт через declineDestination с причиной", async () => {
  reset(async () => ({}));
  const order = { id: 77, status: "onboard", boarding_revision: 3, destination_changes: 1, destination_ack: false, to_text: "Сибай", payment_method: "cash" };
  const dest = mount(Driver.default, { order, onChanged: () => h.calls.push(["changed"]) });
  const card = dest.tree.props.children;
  const host = flat(dest.tree).find((n) => /^DestinationChanged\d*$/.test(n.type?.name ?? ""));
  const d = mount(host.type, host.props);
  flat(d.tree).find((n) => n.type === "button" && /Не смогу ехать/.test(text(n))).props.onClick();
  d.render();
  const sheetEl = flat(d.tree).find((n) => /^DeclineWhySheet\d*$/.test(n.type?.name ?? ""));
  assert.ok(sheetEl && card, "по «Не смогу ехать» открылась шторка");
  const x = open(sheetEl.type, sheetEl.props);
  x.button("Смена заканчивается").props.onClick();
  await settle(d, x.s);
  assert.deepEqual(called("decline"), [["decline", 77, "shift_end", "", 3]]);
  assert.deepEqual(called("changed"), [["changed"]], "экран водителя обновлён");
  assert.ok(x.leaving());
});

await test("Подтверждение обычной смены адреса отправляет версию показанного адреса один раз", async () => {
  reset(async () => ({}));
  const order = { id: 77, status: "onboard", boarding_revision: 4, destination_changes: 3, destination_ack: false, to_text: "Сибай" };
  const dest = mount(Driver.default, { order, onChanged: () => h.calls.push(["changed"]) });
  const host = flat(dest.tree).find(n => /^DestinationChanged\d*$/.test(n.type?.name ?? ""));
  const card = mount(host.type, host.props);
  const ack = flat(card.tree).find(n => n.type === "button" && /Понял, вижу/.test(text(n)));
  ack.props.onClick();
  ack.props.onClick();
  await settle(card);
  assert.deepEqual(called("ack"), [["ack", 77, 3, 4]]);
  assert.deepEqual(called("changed"), [["changed"]]);
});

await test("Оба ответа на новый адрес привязаны к предложению, без времени доступно обновление", async () => {
  reset(async () => ({}));
  const pending = { to_text: "Сибай", asked_at: "2026-12-16T12:01:00", price: 400 };
  const order = { id: 77, status: "onboard", boarding_revision: 7, pending_destination: pending };
  const dest = mount(Driver.default, { order, onChanged() { h.calls.push(["changed"]); } });
  const host = flat(dest.tree).find(n => /^DestinationChanged\d*$/.test(n.type?.name ?? ""));
  const d = mount(host.type, host.props);
  const reject = () => flat(d.tree).find(n => n.type === "button" && /Не поеду туда/.test(text(n)));
  const accept = () => flat(d.tree).find(n => n.type === "button" && /Согласен, едем/.test(text(n)));
  reject().props.onClick();
  await settle(d);
  assert.deepEqual(called("decline"), [["decline", 77, "out_of_zone", pending.asked_at, 7]]);
  const next = { ...pending, asked_at: "2026-12-16T12:02:01.234567" };
  d.render({ ...host.props, order: { ...order, pending_destination: next } });
  accept().props.onClick();
  accept().props.onClick();
  await settle(d);
  assert.deepEqual(called("accept"), [["accept", 77, next.asked_at, 7]]);
  d.render({ ...host.props, order: { ...order, pending_destination: { ...pending, asked_at: null } } });
  assert.equal(reject().props.disabled, true);
  assert.equal(accept().props.disabled, true);
  accept().props.onClick();
  reject().props.onClick();
  assert.equal(called("decline").length, 1);
  assert.equal(called("accept").length, 1);
  const previous = called("changed").length;
  flat(d.tree).find(n => n.type === "button" && /Обновить предложение/.test(text(n))).props.onClick();
  assert.equal(called("changed").length, previous + 1);
});

function stopButton(orderPatch = {}, onChanged = () => h.calls.push(["changed"])) {
  const order = { id: 77, status: "onboard", driver_id: 8, standing: false, stop_revision: 0, ...orderPatch };
  const parent = mount(Driver.default, { order, onChanged });
  const node = flat(parent.tree).find((n) => n.type?.name === "StandingToggle");
  const view = mount(node.type, node.props);
  return { view, node, order };
}

await test("Остановка: явный PUT с видимой ревизией, два быстрых нажатия дают один запрос", async () => {
  let complete;
  reset(() => new Promise((resolve) => { complete = resolve; }));
  const { view, node, order } = stopButton();
  const tap = view.tree.props.onClick;
  assert.match(text(view.tree), /Стоим на остановке/);
  tap();
  tap();
  view.render();
  assert.equal(view.tree.props.disabled, true);
  const [[, path, owner, options]] = called("command");
  assert.equal(called("command").length, 1);
  assert.equal(path, "/instant/orders/77/stop");
  assert.equal(owner, h.owner);
  assert.equal(options.method, "PUT");
  assert.deepEqual(JSON.parse(options.body), { standing: true, expected_stop_revision: 0 });
  assert.deepEqual(called("post"), []);
  const confirmed = { ...order, standing: true, stop_revision: 1 };
  complete({ ok: true, standing: true, order: confirmed });
  await settle(view);
  assert.deepEqual(called("changed"), [["changed"]]);
  h.lang = "ba";
  view.render({ ...node.props, order: confirmed });
  assert.match(text(view.tree), /Киттек/);
  view.tree.props.onClick();
  assert.deepEqual(JSON.parse(called("command")[1][3].body), { standing: false, expected_stop_revision: 1 });
  view.unmount();
});

await test("Остановка: подтверждённый PUT позволяет поехать при потере обновления и старом снимке", async () => {
  let complete;
  reset((name) => name === "refresh"
    ? Promise.reject(new Error("lost GET"))
    : new Promise((resolve) => { complete = resolve; }));
  const { view, node, order } = stopButton({}, () => { void h.api("refresh").catch(() => {}); });

  try {
    view.tree.props.onClick();
    const stopped = { ...order, standing: true, stop_revision: 1 };
    complete({ ok: true, standing: true, order: stopped });
    await settle(view);
    assert.equal(called("refresh").length, 1);
    assert.match(text(view.tree), /Поехали/);
    assert.equal(view.tree.props.disabled, false);

    view.render({ ...node.props, order: { ...order } });
    assert.match(text(view.tree), /Поехали/);
    assert.equal(view.tree.props.disabled, false);
    view.tree.props.onClick();
    assert.deepEqual(JSON.parse(called("command")[1][3].body), { standing: false, expected_stop_revision: 1 });
    const resumed = { ...order, standing: false, stop_revision: 2 };
    complete({ ok: true, standing: false, order: resumed });
    await settle(view);
    assert.equal(called("refresh").length, 2);
    assert.match(text(view.tree), /Стоим на остановке/);

    view.render({ ...node.props, order: { ...stopped, stop_revision: 3 } });
    assert.match(text(view.tree), /Поехали/);
    view.render({ ...node.props, order: resumed });
    assert.match(text(view.tree), /Поехали/);
    assert.equal(view.tree.props.disabled, false);
  } finally {
    view.unmount();
  }
});

for (const [reason, fields, standing = true] of [
  ["другой заказ", { id: 99 }],
  ["другой водитель", { driver_id: 9 }],
  ["завершённый заказ", { status: "done" }],
  ["старая ревизия", { stop_revision: 1 }],
  ["та же ревизия", { stop_revision: 2 }],
  ["пропуск ревизии", { stop_revision: 4 }],
  ["некорректная ревизия", { stop_revision: NaN }],
  ["разное состояние", { standing: false }],
  ["состояние не совпадает с командой", { standing: false }, false],
]) {
  await test(`Остановка: противоречивый ответ PUT (${reason}) не меняет кнопку`, async () => {
    const order = { id: 77, driver_id: 8, status: "onboard", standing: true, stop_revision: 3, ...fields };
    reset(async () => ({ ok: true, standing, order }));
    const { view } = stopButton({ stop_revision: 2 });
    view.tree.props.onClick();
    await settle(view);
    assert.deepEqual(called("changed"), [["changed"]]);
    assert.match(text(view.tree), /Стоим на остановке/);
    assert.equal(view.tree.props.disabled, false);
    view.unmount();
  });
}

await test("Остановка: без версии кнопка выключена и прежний POST не вызывается", async () => {
  reset();
  for (const revision of [undefined, -1, 1.5]) {
    const { view } = stopButton({ stop_revision: revision });
    assert.equal(view.tree.props.disabled, true);
    view.tree.props.onClick();
    view.unmount();
  }
  assert.deepEqual(h.calls, []);
});

for (const status of [409, 0, 405]) {
  await test(`Остановка: после ошибки ${status} перечитывается заказ, без повторной мутации`, async () => {
    reset(async () => { throw Object.assign(new Error("stop rejected"), { status }); });
    const { view } = stopButton();
    view.tree.props.onClick();
    await settle(view);
    assert.deepEqual(h.calls.map(([name]) => name), ["command", "changed"]);
    assert.match(text(view.tree), /Стоим на остановке/);
    view.unmount();
  });
}

for (const boundary of ["owner", "unmount"]) {
  await test(`Остановка: поздний ответ за границей ${boundary} не обновляет заказ`, async () => {
    let complete;
    reset(() => new Promise((resolve) => { complete = resolve; }));
    const { view, order } = stopButton();
    view.tree.props.onClick();
    const [[, , , { signal }]] = called("command");
    if (boundary === "owner") h.owner = { generation: "next-session", userId: 9 };
    else {
      view.unmount();
      assert.equal(signal.aborted, true);
    }
    complete({ ok: true, standing: true, order: { ...order, standing: true, stop_revision: 1 } });
    await settle();
    assert.deepEqual(called("changed"), []);
    if (boundary === "owner") view.unmount();
  });
}

await test("причина отмены заказа: «Не отменять» уводит шторку, а «Отменить» зовёт отмену один раз", async () => {
  reset();
  const x = open(Taxi.CancelSheet, { feeKop: 12043, busy: false, reason: "plans", onPick() {}, onConfirm: () => h.calls.push(["confirm"]) });
  assert.match(text(x.s.tree), /120,43 ₽/);
  assert.ok(x.button("Я выхожу"), "при платной отмене кнопка выхода — «Я выхожу»");
  x.button("Всё равно отменить").props.onClick();
  assert.equal(called("confirm").length, 1);
  assert.ok(!x.leaving(), "отмена не ждёт движения: экран меняется сам");
});

for (const lang of ["ru", "ba"]) {
  await test(`такси ${lang}: у причин отмены известно выбранное состояние`, async () => {
    reset();
    h.lang = lang;
    const x = open(Taxi.CancelSheet, { feeKop: 0, busy: false, reason: "plans", onPick() {}, onConfirm() {} });
    const reasons = flat(x.s.tree).filter(n => n.type === "button" && n.props?.className?.startsWith("reason-chip"));
    const selected = reasons.find(n => n.props.className.includes("is-active"));
    assert.ok(selected);
    assert.equal(selected.props["aria-pressed"], true);
    assert.equal(reasons.filter(n => n.props["aria-pressed"] === false).length, reasons.length - 1);
  });

  await test(`такси ${lang}: при неизвестном исходе отмены старая плата и причины скрыты`, async () => {
    reset();
    h.lang = lang;
    const x = open(Taxi.CancelSheet, {
      retryRead: true, feeKop: 12043, details: "OLD FEE DETAILS",
      busy: false, reason: "plans", onPick() {}, onConfirm: () => h.calls.push(["check"]),
    });
    assert.doesNotMatch(text(x.s.tree), /120,43|OLD FEE DETAILS|Переведи|күсер/);
    assert.ok(!flat(x.s.tree).some(n => n.props?.className === "reason-list"));
    assert.ok(x.button(lang === "ru" ? "Закрыть" : "Ябыу"));
    x.button(lang === "ru" ? "Проверить заказ" : "Заказды тикшереү").props.onClick();
    assert.equal(called("check").length, 1);
  });
}

await test("код вручения: верный код уходит один раз; «Отмена» уводит шторку, не отправляя код", async () => {
  reset();
  const x = open(Parcel.CodeDialog, { busy: false, error: null, onSubmit: (code) => h.calls.push(["code", code]) });
  flat(x.s.tree).find((n) => n.type === "input").props.onChange({ target: { value: "ab-12 cd" } });
  x.s.render();
  assert.equal(x.button("submit-btn").props.disabled, false, "из «AB12CD» уже можно отправить");
  x.button("submit-btn").props.onClick();
  assert.deepEqual(called("code"), [["code", "AB12CD"]], "код очищен до букв и цифр");
  x.button("Отмена").props.onClick();
  x.s.render();
  assert.ok(x.leaving());
  assert.equal(called("code").length, 1);
});

await test("отклик: сервер принял — лента обновлена, кнопка остаётся «Отправляем…», шторка уходит и пропадает", async () => {
  reset(async () => ({ id: 31 }));
  const x = open(Respond.RespondSheet, { item: feedItem, onDone: (id) => h.calls.push(["done", id]) });
  flat(x.s.tree).find((n) => n.type === "input").props.onChange({ target: { value: "450" } });
  x.s.render();
  x.button("sheet__cta").props.onClick();
  await settle(x.s);
  assert.deepEqual(called("respond").map(row=>row.slice(0,4)), [["respond", 9, 450, ""]], "цена и пустой комментарий ушли в заявку 9");
  assert.equal(called("respond")[0][4], undefined, "Старый отклик не привязывается к рейсу");
  assert.ok(called("respond")[0][5] instanceof AbortSignal, "Уход отменяет сетевой запрос");
  assert.deepEqual(called("done"), [["done", 31]]);
  assert.ok(x.leaving(), "шторка уходит");
  assert.equal(x.closes.length, 0, "а не пропала в тот же кадр");
  assert.equal(text(x.button("sheet__cta")), "Отправляем…", "кнопка не мигает обратно в «Отправить»");
  assert.equal(x.button("sheet__cta").props.disabled, true);
  x.finish();
  assert.equal(x.closes.length, 1);
});

await test("отклик: сервер отказал — шторка на месте с понятной ошибкой, можно отправить ещё раз", async () => {
  reset(async () => {
    throw new Error("500");
  });
  const x = open(Respond.RespondSheet, { item: feedItem, onDone: (id) => h.calls.push(["done", id]) });
  x.button("sheet__cta").props.onClick();
  await settle(x.s);
  assert.ok(!x.leaving());
  assert.equal(called("done").length, 0);
  assert.match(text(x.s.tree), /Не получилось\. Попробуй снова\./);
  assert.equal(x.button("sheet__cta").props.disabled, false);
});

await test("отклик: закрыли во время отправки — отклик всё равно дошёл до ленты, шторка один раз убрана", async () => {
  let release;
  reset(() => new Promise((r) => (release = r)));
  const x = open(Respond.RespondSheet, { item: feedItem, onDone: (id) => h.calls.push(["done", id]) });
  x.button("sheet__cta").props.onClick();
  x.tapBackdrop();
  x.s.render();
  assert.ok(x.leaving());
  release({ id: 8 });
  await settle(x.s);
  assert.deepEqual(called("done"), [["done", 8]]);
  x.finish();
  assert.equal(x.closes.length, 1);
});

await test("отмена заявки: сервер принял — список обновлён, кнопка остаётся «Отменяем…», шторка уходит и пропадает", async () => {
  reset(async (n, id) => ({ ...reqRow, id, status: "cancelled" }));
  const x = open(MyRequests.CancelRequestSheet, { request: reqRow, onCancelled: (u) => h.calls.push(["cancelled", u.id, u.status]) });
  x.button("btn-danger").props.onClick();
  await settle(x.s);
  assert.deepEqual(called("cancelRequest"), [["cancelRequest", 5]]);
  assert.deepEqual(called("cancelled"), [["cancelled", 5, "cancelled"]]);
  assert.ok(x.leaving());
  assert.equal(x.closes.length, 0);
  assert.equal(text(x.button("btn-danger")), "Отменяем…");
  assert.equal(x.button("btn-danger").props.disabled, true);
  x.finish();
  assert.equal(x.closes.length, 1);
});

await test("отмена заявки: связь пропала — шторка на месте с ошибкой, кнопки снова нажимаются", async () => {
  reset(async () => {
    throw new Error("offline");
  });
  const x = open(MyRequests.CancelRequestSheet, { request: reqRow, onCancelled: (u) => h.calls.push(["cancelled", u.id]) });
  x.button("btn-danger").props.onClick();
  await settle(x.s);
  assert.ok(!x.leaving());
  assert.equal(called("cancelled").length, 0);
  assert.match(text(x.s.tree), /Не получилось отменить\./);
  assert.equal(x.button("btn-danger").props.disabled, false);
});

await test("отмена заявки: пока идёт отмена, затемнение и Esc шторку не трогают; фокус — на «Оставить», Esc уводит вниз", async () => {
  let release;
  reset(() => new Promise((r) => (release = r)));
  const x = open(MyRequests.CancelRequestSheet, { request: reqRow, onCancelled: () => {} });
  assert.equal(globalThis.document.activeElement, x.button("Оставить").props.ref.current, "открыли — фокус на безопасной кнопке");
  x.button("btn-danger").props.onClick();
  x.s.render(); // кнопка «Отменяем…» перерисована — как после нажатия на экране
  x.tapBackdrop();
  x.sheet().props.onKeyDown(ESC);
  x.s.render();
  assert.ok(!x.leaving(), "отмена не обрывается уходом шторки");
  release({ ...reqRow, status: "cancelled" });
  await settle(x.s);
  assert.ok(x.leaving());

  reset();
  const y = open(MyRequests.CancelRequestSheet, { request: reqRow, onCancelled: () => {} });
  y.sheet().props.onKeyDown(ESC);
  y.s.render();
  assert.ok(y.leaving(), "Esc уводит шторку вниз");
  y.finish();
  assert.equal(y.closes.length, 1);
});

await test("отмена заявки: Tab и Shift+Tab держат фокус в шторке, пока все кнопки отключены", async () => {
  let release;
  reset(() => new Promise((resolve) => { release = resolve; }));
  const x = open(MyRequests.CancelRequestSheet, { request: reqRow, onCancelled: () => {} });
  try {
    x.node().querySelectorAll()[1].focus();
    x.button("btn-danger").props.onClick();
    // Эффект может запуститься до того, как браузер снимет фокус с disabled-кнопки.
    x.s.render();
    assert.equal(x.node().querySelectorAll().length, 0);
    assert.equal(globalThis.document.activeElement, x.node(), "шторка снова получает фокус");
    for (const shiftKey of [false, true]) {
      let prevented = false;
      x.sheet().props.onKeyDown({ key: "Tab", shiftKey, preventDefault: () => { prevented = true; } });
      assert.equal(prevented, true, "без кнопок фокус не уходит на фон");
      assert.equal(globalThis.document.activeElement, x.node());
    }
  } finally {
    release({ ...reqRow, status: "cancelled" });
    await settle(x.s);
    x.s.unmount();
  }
});

// ---------------------------------------------------------------- код вручения: верный код уводит шторку плавно

await test("код вручения: код принят (onSubmit → true) — шторка уходит плавно и пропадает; не принят — остаётся", async () => {
  reset();
  let verdict = false;
  const x = open(Parcel.CodeDialog, { busy: false, error: null, onSubmit: async (code) => (h.calls.push(["code", code]), verdict) });
  const type = () => flat(x.s.tree).find((n) => n.type === "input").props.onChange({ target: { value: "ab12cd" } });
  type();
  x.s.render();
  x.button("submit-btn").props.onClick();
  await settle(x.s);
  assert.ok(!x.leaving(), "код не принят — шторка на месте, можно ввести заново");
  verdict = true;
  x.s.render();
  x.button("submit-btn").props.onClick();
  await settle(x.s);
  assert.deepEqual(called("code").map((c) => c[1]), ["AB12CD", "AB12CD"]);
  assert.ok(x.leaving(), "код принят — шторка уезжает вниз");
  assert.equal(x.closes.length, 0, "а не пропадает в тот же кадр");
  assert.equal(x.button("submit-btn").props.disabled, true, "пока едет вниз, «Доставлено» заперто");
  x.finish();
  assert.equal(x.closes.length, 1, "доехала — родитель убирает её (setCodeFor(null))");
});

await test("код вручения: принят, а шторку уже убирали пальцем, — onClose один раз; «Уменьшить движение» — сразу", async () => {
  reset();
  let release;
  const x = open(Parcel.CodeDialog, { busy: false, error: null, onSubmit: () => new Promise((r) => (release = r)) });
  flat(x.s.tree).find((n) => n.type === "input").props.onChange({ target: { value: "ab12cd" } });
  x.s.render();
  x.button("submit-btn").props.onClick();
  x.tapBackdrop();
  x.s.render();
  assert.ok(x.leaving());
  release(true);
  await settle(x.s);
  x.finish();
  assert.equal(x.closes.length, 1);

  reset();
  browser.reduced = true;
  try {
    const y = open(Parcel.CodeDialog, { busy: false, error: null, onSubmit: async () => true });
    flat(y.s.tree).find((n) => n.type === "input").props.onChange({ target: { value: "ab12cd" } });
    y.s.render();
    y.button("submit-btn").props.onClick();
    await settle(y.s);
    assert.equal(y.closes.length, 1, "без движения — сразу");
  } finally {
    browser.reduced = false;
  }
});

await test("код вручения: оба экрана курьера отвечают шторке true/false и не снимают её сами — только по onClose", async () => {
  for (const file of ["screens/CourierScreen.tsx", "screens/ParcelsScreen.tsx"]) {
    const src = readFileSync(root + "src/" + file, "utf8");
    const from = src.indexOf("async function onDeliver");
    const body = src.slice(from, src.indexOf('if (boot === "loading")', from));
    assert.match(body, /Promise<boolean>/, `${file}: onDeliver отвечает true/false`);
    assert.equal((body.match(/return true;/g) ?? []).length, 1, `${file}: «принят» — один раз`);
    assert.match(body, /return false;/, `${file}: «не принят» — false`);
    assert.ok(!/setCodeFor\(null\)/.test(body), `${file}: шторку снимает её onClose, а не onDeliver`);
    assert.match(src, /<CodeDialog [^>]*onClose=\{\(\) => setCodeFor\(null\)\}/, `${file}: шторка снимается по концу ухода`);
  }
});

// ---------------------------------------------------------------- хук: шторку убрали со страницы, пока она уходила (onClose не зовётся)

const Hook = await load(`export { useSheetExit } from "./src/components/useSheetExit"; export { useRef } from "react";`, [
  [/^react$/, REACT],
  [/^react\/jsx-runtime$/, JSX],
  [/^react-dom$/, PORTAL],
]);
const plainSheet = () => ({ getAnimations: () => [], parentElement: { getAnimations: () => [] }, inert: false, contains: () => false, focus() {} });
function hostWithHook(sheet = plainSheet()) {
  const closes = [];
  const host = mount(() => Hook.useSheetExit(() => closes.push(1), Hook.useRef(sheet)), {});
  return { host, closes, sheet, exit: () => host.tree };
}

for (const initiallyInert of [false, true]) {
  await test(`хук: фон остаётся недоступным до закрытия последней шторки (inert=${initiallyInert})`, async () => {
    reset();
    const app = { inert: initiallyInert, contains: () => false };
    const ownerDocument = Object.assign(new EventTarget(), {
      getElementById: (id) => id === "root" ? app : null,
      querySelector: () => null,
    });
    const outer = hostWithHook({ ...plainSheet(), ownerDocument });
    try {
      const inner = hostWithHook({ ...plainSheet(), ownerDocument });
      try {
        assert.equal(app.inert, true);
        inner.exit().close();
        inner.host.render();
        assert.equal(inner.sheet.inert, true, "действия уходящей шторки уже отключены");
        assert.equal(app.inert, true, "фон остаётся отключённым до размонтирования");
      } finally {
        inner.host.unmount();
      }
      assert.equal(app.inert, true, "под вложенной шторкой ещё открыт внешний диалог");
    } finally {
      outer.host.unmount();
    }
    assert.equal(app.inert, initiallyInert, "после последней шторки восстановлено прежнее значение");
  });
}

await test("хук: Tab от body ведёт в верхнюю шторку, преждевременное снятие нижней не теряет исходную кнопку", async () => {
  reset();
  const app = { inert: false, contains: () => false };
  const ownerDocument = new class extends EventTarget {
    body = globalThis.document.body;
    get activeElement() { return globalThis.document.activeElement; }
    getElementById(id) { return id === "root" ? app : null; }
    querySelector() { return null; }
  }();
  const makeNode = (name) => {
    const node = new FakeEl(name);
    return Object.assign(node, plainSheet(), { focus: node.focus, isConnected: true, ownerDocument });
  };
  const origin = makeNode("кнопка страницы");
  origin.focus();
  const lower = hostWithHook(makeNode("нижняя шторка"));
  const nestedOpener = makeNode("кнопка нижней шторки");
  nestedOpener.focus();
  const upper = hostWithHook(makeNode("верхняя шторка"));
  let lowerUnmounted = false;
  try {
    globalThis.document.activeElement = globalThis.document.body;
    const tab = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab" });
    ownerDocument.dispatchEvent(tab);
    assert.equal(tab.defaultPrevented, true);
    assert.equal(globalThis.document.activeElement, upper.sheet);
    let lowerPrevented = false;
    lower.exit().dialogProps.onKeyDown({
      key: "Tab",
      preventDefault: () => { lowerPrevented = true; },
    });
    assert.equal(lowerPrevented, false, "нижняя шторка не обрабатывает событие вложенного портала");
    assert.equal(globalThis.document.activeElement, upper.sheet);
    lower.host.unmount();
    lowerUnmounted = true;
    nestedOpener.isConnected = false;
    assert.equal(app.inert, true);
    assert.equal(globalThis.document.activeElement, upper.sheet, "нижняя шторка не забрала фокус");
  } finally {
    if (!lowerUnmounted) lower.host.unmount();
    upper.host.unmount();
  }
  assert.equal(app.inert, false);
  assert.equal(globalThis.document.activeElement, origin);
});

await test("хук: exit.portal выносит разметку в <body> и отдаёт её как есть", async () => {
  const x = hostWithHook();
  const node = { type: "div", props: { className: "sheet-backdrop" } };
  assert.equal(x.exit().portal(node), node);
  assert.deepEqual(portals().at(-1), { node, container: globalThis.document.body });
});

await test("хук: шторку убрали со страницы, пока она уходила, — onClose НЕ зовётся (он может уводить на другой экран и перехватил бы «Назад»)", async () => {
  browser.reduced = false;
  browser.timers.length = 0;
  const x = hostWithHook();
  x.exit().close();
  x.host.render();
  assert.equal(x.closes.length, 0, "ещё едет");
  assert.equal(browser.timers.filter((t) => t.on).length, 1, "страховочный таймер ухода стоит");
  x.host.unmount();
  assert.equal(x.closes.length, 0, "размонтирование во время ухода onClose не зовёт");
  assert.equal(browser.timers.filter((t) => t.on).length, 0, "таймер снят вместе с шторкой: позже onClose тоже не придёт");
});

await test("хук: ушла сама, а потом размонтирована, — onClose ровно один раз; не уходила — не зовётся вовсе", async () => {
  browser.reduced = false;
  const a = hostWithHook();
  a.exit().close();
  a.host.render();
  a.exit().onAnimationEnd({ target: "s", currentTarget: "s", animationName: "sheetDown" });
  assert.equal(a.closes.length, 1);
  a.host.unmount();
  assert.equal(a.closes.length, 1, "размонтирование после ухода ничего не добавляет");

  const b = hostWithHook();
  b.host.unmount();
  assert.equal(b.closes.length, 0, "шторку убрали, не начав уход, — это не «закрыли»");
});

await test("хук: «Уменьшить движение» — onClose сразу, размонтирование его не дублирует", async () => {
  browser.reduced = true;
  try {
    const x = hostWithHook();
    x.exit().close();
    assert.equal(x.closes.length, 1);
    x.host.unmount();
    assert.equal(x.closes.length, 1);
  } finally {
    browser.reduced = false;
  }
});

/** Поддельное CSS-движение: идёт, разворачивается; его конец (finished) выполняется или обрывается вручную. */
function movement(name, currentTime) {
  let settle;
  const a = { animationName: name, playState: "running", currentTime, reversed: 0 };
  a.finished = new Promise((resolve, reject) => (settle = { resolve, reject }));
  a.finished.catch(() => {});
  a.reverse = () => a.reversed++;
  a.end = (how) => settle[how](a);
  return a;
}

for (const how of ["resolve", "reject"]) {
  await test(`хук: закрыли, пока шторка поднималась, и убрали до конца обратного хода — finished (${how}) onClose не зовёт`, async () => {
    browser.reduced = false;
    const rising = movement("sheetUp", 90);
    const sheet = { getAnimations: () => [rising], parentElement: { getAnimations: () => [movement("fadeIn", 90)], animate() {} }, inert: false, contains: () => false, focus() {} };
    const closes = [];
    const host = mount(() => Hook.useSheetExit(() => closes.push(1), Hook.useRef(sheet)), {});
    host.tree.close();
    host.render();
    assert.equal(rising.reversed, 1, "подъём пошёл обратно (разворот)");
    assert.equal(closes.length, 0);
    host.unmount(); // страницу закрыли, пока шторка ехала вниз
    rising.end(how); // отменённое/доигранное движение отвечает уже после ухода шторки со страницы
    await new Promise((r) => setImmediate(r));
    assert.equal(closes.length, 0, "onClose после размонтирования не зовётся ни по выполненному, ни по оборванному движению");
  });
}

await test("хук: после размонтирования молчат и запоздалый таймер, и запоздалый конец движения; до размонтирования всё работает", async () => {
  browser.reduced = false;
  browser.timers.length = 0;
  const x = hostWithHook();
  x.exit().close();
  x.host.render();
  x.host.unmount();
  for (const t of browser.timers) t.fn(); // таймер уже снят, но если бы сработал
  x.exit().onAnimationEnd({ target: "s", currentTarget: "s", animationName: "sheetDown" });
  assert.equal(x.closes.length, 0);
  // положительный контроль: без размонтирования те же два пути закрывают шторку
  browser.timers.length = 0;
  const y = hostWithHook();
  y.exit().close();
  y.host.render();
  browser.timers.find((t) => t.on).fn();
  assert.equal(y.closes.length, 1, "таймер-страховка закрывает живую шторку");
});

await test("хук: очистка и повторный запуск эффектов сразу после монтирования (StrictMode) шторку не ломают", async () => {
  browser.reduced = false;
  const x = hostWithHook();
  x.host.hooks.forEach((slot) => slot && "ran" in slot && (slot.ran = false)); // как StrictMode: cleanup и эффект ещё раз
  x.host.render();
  x.exit().close();
  x.host.render();
  x.exit().onAnimationEnd({ target: "s", currentTarget: "s", animationName: "sheetDown" });
  assert.equal(x.closes.length, 1, "после двойного запуска эффектов onClose работает как обычно");
});

await test("шторка оплаты: убрали со страницы во время ухода — onClose родителя не зовётся (иначе «Назад» уводило бы не туда)", async () => {
  reset();
  const x = open(Pay.PayMethodSheet, { value: "cash", onPick() {} });
  x.tapBackdrop();
  x.s.render();
  assert.equal(x.closes.length, 0);
  x.s.unmount();
  assert.equal(x.closes.length, 0);
});

// ---------------------------------------------------------------- заявка в ленте: «1 место», «2 места», «5 мест»

await test("лента заявок: «место» склоняется по-русски (1 место, 2 места, 5 мест, 11 мест, 21 место), по-башкирски — «N урын»", async () => {
  const seats = [1, 2, 4, 5, 11, 12, 21, 22, 25];
  reset();
  h.feed = seats.map((n, i) => ({ ...feedItem, id: 100 + i, seats: n }));
  const screen = mount(Respond.default, {});
  await settle(screen);
  // На экране число и заголовок отдельны, полная подпись группы сохраняет склонение для чтения.
  const cells = () => flat(screen.tree).filter(n => n.type === "article")
    .map(card => flat(card).find(n => n.props?.className === "request-card__metric"));
  const labels = () => cells().map(cell => cell.props["aria-label"]);
  assert.deepEqual(labels(), ["1 место", "2 места", "4 места", "5 мест", "11 мест", "12 мест", "21 место", "22 места", "25 мест"]);
  assert.deepEqual(cells().map(text), seats.map(n => `${n}Мест`));
  h.lang = "ba";
  screen.render();
  assert.deepEqual(labels(), seats.map(n => `${n} урын`));
  assert.deepEqual(cells().map(text), seats.map(n => `${n}Урын`));
  h.lang = "ru";
});

finish();
