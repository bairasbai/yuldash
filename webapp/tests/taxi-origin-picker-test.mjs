// Настоящие ComposeView и PlacePicker; заменены только hooks, карта и API.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { transform } from "esbuild";
import { all as sheetNodes, bundleComponent, checker, langMock, mount } from "./shallow-harness.mjs";

const source = readFileSync(new URL("../src/screens/InstantOrderScreen.tsx", import.meta.url), "utf8");
const timing = readFileSync(new URL("../src/utils/taxiPickupTiming.ts", import.meta.url), "utf8");
const views = source.slice(source.indexOf("function ComposeView("), source.indexOf("export function TrackingView("));
assert.ok(views.includes("function PlacePicker("));
const h = globalThis.__taxiOriginTest = {
  bucket: null, lang: "ru", now: 100, estimates: [], orders: [], used: [], recent: [],
  places: [{id:1,label:"Дом",address:"Уфа, дом",kind:"home",lat:54.73,lng:55.95},
    {id:2,label:"Работа",address:"Уфа, работа",kind:"work",lat:54.75,lng:55.99}],
};
const prelude = `
const h=globalThis.__taxiOriginTest;
const __jsx=(type,props,...children)=>({type,props:{...props,children}}), __fragment='fragment';
const useState=initial=>{const b=h.bucket,i=b.si++;if(!(i in b.states))b.states[i]=typeof initial==='function'?initial():initial;return [b.states[i],v=>b.states[i]=typeof v==='function'?v(b.states[i]):v]};
const useRef=initial=>{const b=h.bucket,i=b.ri++;return b.refs[i]??={current:initial}};
const useMemo=(make,deps)=>{const b=h.bucket,i=b.ri++,old=b.refs[i];
  if(!old||!deps.every((v,n)=>Object.is(v,old.deps[n]))) b.refs[i]={value:make(),deps};
  return b.refs[i].value;};
const useEffect=fn=>h.bucket.effects.push(fn);
const useLayoutEffect=fn=>h.bucket.layoutEffects.push(fn);
const useLang=()=>({lang:h.lang,appText:(ru,ba)=>h.lang==='ru'?ru:ba}), useNavigate=()=>()=>{};
const rememberedPayMethod=()=>'cash',useRouteWeather=()=>null,track=()=>{};
const PAY_METHODS_OPEN=[{code:'cash',shortRu:'Наличные',shortBa:'Наличный'}];
class ApiError extends Error{};
const kopExactLabel=k=>(k/100)+" ₽",priceLabel=p=>p+' ₽',categoryLabel=cat=>cat,minDateTimeNow=()=>'',maxDateTimeInDays=()=>'',SCHEDULE_MAX_DAYS=7;
const performance={now:()=>h.now};
const useTaxiNearbyMap=()=>[];
const instantEstimate=async body=>{h.estimates.push(body);return {price:300,eta_min:10,distance_km:5,price_locked_sec:120,pickup_eta_min:9,options:[{category:"standard",price:300,open:true,pickup_eta_min:2},{category:"comfort",price:400,open:true,pickup_eta_min:7}]}};
const createInstantOrder=async (body,beforePost)=>{beforePost();h.orders.push(body);return {id:81,status:'searching'}};
const createScheduledOrder=async()=>({id:82});
const fetchSavedPlaces=async()=>h.places,fetchRecentPlaces=async()=>[];
const markSavedPlaceUsed=async id=>h.used.push(id),addRecentPlace=async p=>h.recent.push(p),geocode=(q,signal)=>h.geocode ? h.geocode(q,signal) : Promise.resolve({items:[]});
`;
const tags = [...new Set([...views.matchAll(/<([A-Z][A-Za-z0-9]*)\b/g)].map(m=>m[1]))]
  .filter(name=>!["PlacePicker","Point","EstimateResult","NearbyDriver","TaxiCategory","OrderStop","PaymentMethod"].includes(name));
const tagStubs = tags.map(name=>`const ${name}='${name}';`).join('\n');
async function compile(text) {
  const result=await transform(timing+prelude+tagStubs+'\n'+text+'\nexport {ComposeView,PlacePicker};',{
    loader:'tsx',format:'esm',jsx:'transform',jsxFactory:'__jsx',jsxFragment:'__fragment',target:'es2022',
  });
  return import('data:text/javascript;base64,'+Buffer.from(result.code).toString('base64'));
}
const {ComposeView,PlacePicker}=await compile(views);
const bucket=()=>({states:[],refs:[],si:0,ri:0,effects:[],layoutEffects:[]});
const render=(fn,props,b)=>{
  h.bucket=b;
  b.si=b.ri=0;
  b.effects=[];
  b.layoutEffects=[];
  const tree=fn(props);
  for(const effect of b.layoutEffects) effect();
  return tree;
};
// Дерево обходим и по слотам шторки (header/body/extra/footer/overlay/map) — форма заказа живёт
// в TaxiSheet, а не в children.
const SLOTS=['children','header','body','extra','footer','overlay','map'];
const all=node=>!node||typeof node!=='object'?[]:[node,...SLOTS.flatMap(k=>[node.props?.[k]].flat(Infinity)).flatMap(all)];
const picker=(tree,origin)=>all(tree).find(n=>n.type===PlacePicker&&!!n.props.origin===origin);
const submit=tree=>all(tree).find(n=>n.type==='button'&&n.props.className?.includes('submit-btn'));
async function verifyPickerGuards(pickerProps) {
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const previousPlaces = h.places;
  const requests = [];
  const timers = new Map();
  let nextTimer = 0;
  h.places = [];
  h.geocode = (query, signal) => new Promise((resolve, reject) => {
    requests.push({ query, signal, resolve, reject });
  });
  Object.defineProperty(globalThis, "window", { configurable: true, value: {
    setTimeout(fn) { const id = ++nextTimer; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
  } });
  try {
    const state = bucket();
    let located = 0;
    const props = { ...pickerProps, value: null, onUseMyLocation: () => { located++; } };
    const view = () => render(PlacePicker, props, state);
    const input = () => all(view()).find(n => n.type === "input");
    const rows = () => all(view()).filter(n => n.props?.className === "taxi-suggest__row");
    const labels = () => rows().flatMap(all).filter(n => n.type === "span").map(n => n.props.children.join(""));
    let cleanup;
    function search(query) {
      input().props.onChange({ target: { value: query } });
      cleanup?.();
      view();
      cleanup = state.effects.at(-1)();
      const scheduled = [...timers.entries()].at(-1);
      assert.ok(scheduled, "Запрос ждёт дебаунс");
      timers.delete(scheduled[0]);
      scheduled[1]();
      assert.equal(requests.at(-1).query, query);
      return requests.at(-1);
    }

    view();
    const cancelSaved = state.effects[0]();
    await new Promise(setImmediate);
    input().props.onFocus();
    const older = search("Первая");
    const recent = search("Новая");
    assert.equal(older.signal.aborted, true);
    recent.resolve({ items: [{ title: "Новый адрес", lat: 54, lon: 55 }] });
    await new Promise(setImmediate);
    older.resolve({ items: [{ title: "Старый адрес", lat: 53, lon: 55 }] });
    await new Promise(setImmediate);
    assert.ok(labels().includes("Новый адрес"));
    assert.ok(!labels().includes("Старый адрес"));

    const previous = search("Ошибка");
    const latest = search("Текущая");
    latest.resolve({ items: [{ title: "Текущий адрес", lat: 54, lon: 55 }] });
    await new Promise(setImmediate);
    previous.reject(new Error("Cancelled search completed late"));
    await new Promise(setImmediate);
    assert.ok(labels().includes("Текущий адрес"));

    const blur = view().props.onBlur;
    const item = {};
    blur({ currentTarget: { contains: (target) => target === item }, relatedTarget: item });
    assert.ok(labels().includes("Текущий адрес"), "Клавиатура может перейти на подсказку");
    blur({ currentTarget: { contains: () => false }, relatedTarget: {} });
    assert.deepEqual(rows(), [], "Фокус вне поля закрывает список");

    input().props.onFocus();
    cleanup?.();
    input().props.onChange({ target: { value: "" } });
    view();
    state.effects.at(-1)();
    for (const [lang, label] of [["ru", "Определить моё место"], ["ba", "Урынымды билдәләү"]]) {
      h.lang = lang;
      const location = rows().find(row => all(row).some(n => n.type === "span" && n.props.children.join("") === label));
      assert.ok(location, "Геолокация доступна при пустых списках");
      location.props.onClick();
    }
    assert.equal(located, 2);
    cancelSaved();
  } finally {
    h.lang = "ru";
    h.places = previousPlaces;
    delete h.geocode;
    if (previousWindow) Object.defineProperty(globalThis, "window", previousWindow);
    else delete globalThis.window;
  }
}

let from=null,to=null,ordered=null;
const compose=bucket();
const props=()=>({from,to,setFrom:p=>from=p,setTo:p=>to=p,onOrdered:o=>ordered=o,onScheduled(){}});
let tree=render(ComposeView,props(),compose);
assert.ok(picker(tree,true),'При from=null доступен выбор подачи');
// Без назначения кнопки «Заказать» нет вовсе — как в Android (hasFooter = toPoint != null):
// заказать нельзя ни так, ни так.
assert.ok(!submit(tree)||submit(tree).props.disabled===true,'Без назначения заказать нельзя');
const previousNavigator=Object.getOwnPropertyDescriptor(globalThis,'navigator');
Object.defineProperty(globalThis,'navigator',{configurable:true,value:{geolocation:{getCurrentPosition(ok,fail){fail({code:1})}}}});
try {
  picker(tree,true).props.onUseMyLocation();
  tree=render(ComposeView,props(),compose);
  assert.equal(from,null);
  const pickupWithWarning = render(PlacePicker, picker(tree, true).props, bucket());
  const warning = all(pickupWithWarning).find(node => node.props?.role === 'status');
  assert.match(warning?.props.children.flat(Infinity).join(' ') ?? '', /Введи адрес подачи/, 'Отказ GPS объясняет ручной ввод в поле подачи');
  async function chooseSaved(pickerProps,index) {
    const state=bucket();let view=render(PlacePicker,pickerProps,state);
    const cleanups=state.effects.map(fn=>fn());
    await new Promise(setImmediate);
    all(view).find(n=>n.type==='input').props.onFocus();
    view=render(PlacePicker,pickerProps,state);
    all(view).filter(n=>n.type==='button'&&n.props.className==='taxi-suggest__row')[index].props.onClick();
    for(const fn of cleanups)if(typeof fn==='function')fn();
  }
  await chooseSaved(picker(tree,true).props,0);
  assert.deepEqual(from,{lat:54.73,lng:55.95,text:'Дом'});
  assert.equal(to,null,'Выбор подачи не подменяет назначение');
  tree=render(ComposeView,props(),compose);
  await chooseSaved(picker(tree,false).props,1);
  const destination=to;
  tree=render(ComposeView,props(),compose);
  const originState=bucket();const chosenOrigin=render(PlacePicker,picker(tree,true).props,originState);
  all(chosenOrigin).find(n=>n.type==='button'&&n.props.className==='taxi-route__chosen').props.onClick();
  assert.equal(from,null);assert.equal(to,destination,'Изменить подачу не сбрасывает назначение');
  tree=render(ComposeView,props(),compose);assert.equal(submit(tree).props.disabled,true);
  await chooseSaved(picker(tree,true).props,0);
  tree=render(ComposeView,props(),compose);
  for(const fn of compose.effects)fn();
  await new Promise(setImmediate);
  tree=render(ComposeView,props(),compose);
  assert.equal(submit(tree).props.disabled,false,'После ручного выбора GPS больше не нужен');
  for (const [lang, forbidden] of [["ru", "Цена закреплена"], ["ba", "минутҡа беркетелгән"]]) {
    h.lang = lang;
    const view = render(ComposeView, props(), compose);
    const rendered = all(view).flatMap(n => [n.props.children].flat(Infinity)).filter(v => typeof v === "string").join(" ");
    assert.ok(!rendered.includes(forbidden), lang + ": срок из оценки не гарантирует цену заказа");
    assert.match(submit(view).props.children.flat(Infinity).join(" "), lang === "ru" ? /до\s*300/ : /300 ₽ тиклем/, lang + ": предел цены виден");
  }
  h.lang = "ru";
  const chips=()=>all(tree).filter(n=>n.props?.className==="taxi-class__eta").map(n=>n.props.children.join(""));
  assert.deepEqual(chips(),["2 мин","7 мин"]);
  const count=h.estimates.length;
  h.now+=30000;
  tree=render(ComposeView,props(),compose);
  assert.deepEqual(chips(),[]);
  assert.equal(h.estimates.length,count);
  assert.equal(submit(tree).props.disabled,false);
  await submit(tree).props.onClick();
  assert.equal(h.orders.length,1);
  const expected={from_lat:54.73,from_lng:55.95,to_lat:54.75,to_lng:55.99,from_text:'Дом',to_text:'Работа'};
  for(const [key,value]of Object.entries(expected)){assert.equal(h.orders[0][key],value);assert.equal(h.estimates.at(-1)[key],value)}
  assert.equal(ordered.id,81);assert.ok(h.used.includes(1)&&h.used.includes(2));
  await verifyPickerGuards(picker(render(ComposeView, props(), compose),true).props);

  // Проверка чувствительности: модель прежнего UI без редактируемого поля А.
  const baseline=views.replace(/<PlacePicker\s+origin[\s\S]*?\n        \/>/,'<div className="taxi-route__row">{from?.text}</div>');
  assert.notEqual(baseline,views);
  const old=await compile(baseline);const oldTree=render(old.ComposeView,props(),bucket());
  assert.equal(all(oldTree).filter(n=>n.type===old.PlacePicker&&n.props.origin).length,0,'Прежняя неподвижная подача не проходит проверку доступности');
  console.log('✓ GPS отказ → ручная подача из сохранённых → отдельное назначение → изменение подачи сохраняет назначение → estimate/create с обеими точками → поиск машины; прежний UI не предоставляет выбор подачи');
} finally {
  if(previousNavigator)Object.defineProperty(globalThis,'navigator',previousNavigator);else delete globalThis.navigator;
  delete globalThis.__taxiOriginTest;
}

const Sheet = await bundleComponent("src/components/TaxiSheet.tsx", {
  mocks: { "/i18n/lang": langMock() },
});
const sheetTests = checker();

class SheetFixtureElement {
  constructor(control = null) {
    this.control = control;
    this.isConnected = true;
    this.ownerDocument = { activeElement: null };
    this.focusCalls = 0;
    this.classList = { contains: () => false };
  }

  closest() { return this.control; }
  setPointerCapture() {}
  contains(node) { return node?.parent === this; }
  focus() { this.focusCalls++; }
}

function sheetFixture(props = {}) {
  const changes = [];
  const body = { type: "input", props: { "aria-label": "Body fixture" } };
  const extra = { type: "button", props: { children: "Extra fixture" } };
  const header = { type: "input", props: { "aria-label": "Header fixture" } };
  const view = mount(Sheet, { body, extra, header, onStopChange: (stop) => changes.push(stop), ...props });
  const grip = new SheetFixtureElement();
  grip.classList = { contains: (name) => name === "taxi-sheet__grip" };
  const toggle = new SheetFixtureElement();
  toggle.control = toggle;
  toggle.parent = grip;
  const nested = new SheetFixtureElement();
  nested.control = nested;
  nested.parent = grip;
  const draw = () => {
    const tree = view.render();
    const nodes = sheetNodes(tree);
    const button = nodes.find((node) => node.type === "button" && /панель/.test(node.props["aria-label"] ?? ""));
    if (button?.props.ref) button.props.ref.current = toggle;
    return { tree, nodes, button, grip: nodes.find((node) => node.props.className === "taxi-sheet__grip") };
  };
  const pointer = (clientY, target = grip) => ({ clientY, target, currentTarget: grip, pointerId: 1, button: 0, isPrimary: true });
  const click = (detail, target = toggle) => draw().grip.props.onClick({ detail, target, currentTarget: grip });
  return { view, draw, changes, grip, toggle, nested, pointer, click };
}

const savedElement = Object.getOwnPropertyDescriptor(globalThis, "Element");
Object.defineProperty(globalThis, "Element", { configurable: true, value: SheetFixtureElement });
try {
  await sheetTests.test("TaxiSheet: separate native toggle leaves header controls outside the button", () => {
    const { view, draw } = sheetFixture();
    try {
      const { button, grip } = draw();
      assert.equal(button?.props.type, "button");
      assert.equal(grip.props.role, undefined);
      assert.equal(sheetNodes(button).some((node) => node.type === "input"), false);
      assert.equal(sheetNodes(grip).some((node) => node.props["aria-label"] === "Header fixture"), true);
    } finally { view.unmount(); }
  });

  await sheetTests.test("TaxiSheet: swipe steps once and a subsequent keyboard activation still works", () => {
    const { view, draw, changes, grip, pointer, click } = sheetFixture();
    try {
      const handlers = draw().grip.props;
      handlers.onPointerDown(pointer(100));
      handlers.onPointerMove(pointer(20));
      handlers.onPointerUp(pointer(20));
      click(1, grip);
      assert.deepEqual(changes, ["full"]);
      click(0);
      assert.deepEqual(changes, ["full", "half"]);
    } finally { view.unmount(); }
  });

  await sheetTests.test("TaxiSheet: a cancelled drag cannot move the sheet and the next tap works", () => {
    const { view, draw, changes, pointer, click, toggle } = sheetFixture();
    try {
      const handlers = draw().grip.props;
      handlers.onPointerDown(pointer(100));
      handlers.onPointerMove(pointer(20));
      handlers.onPointerCancel(pointer(20));
      handlers.onPointerUp(pointer(20));
      assert.deepEqual(changes, []);
      handlers.onPointerDown(pointer(100, toggle));
      handlers.onPointerUp(pointer(100, toggle));
      click(1);
      assert.deepEqual(changes, ["full"]);
    } finally { view.unmount(); }
  });

  await sheetTests.test("TaxiSheet: arrows step the controlled sheet and header controls keep their own click", () => {
    const { view, draw, changes, nested, click, toggle } = sheetFixture({ stop: "half" });
    try {
      click(0, nested);
      let prevented = 0;
      const { button, tree } = draw();
      button.props.onKeyDown({ key: "ArrowDown", target: toggle, currentTarget: toggle, preventDefault: () => prevented++ });
      button.props.onKeyDown({ key: "ArrowUp", target: toggle, currentTarget: toggle, preventDefault: () => prevented++ });
      assert.deepEqual(changes, ["peek", "full"]);
      assert.equal(prevented, 2);
      assert.equal(tree.props["data-stop"], "half");
    } finally { view.unmount(); }
  });

  await sheetTests.test("TaxiSheet: dismissing a focused body or extra restores focus to the toggle", () => {
    const { view, draw, toggle } = sheetFixture({ stop: "full" });
    try {
      const refs = draw().nodes.filter((node) => node.props.className === "taxi-sheet__section").map((node) => node.props.ref);
      assert.equal(refs.length, 2);
      for (const ref of refs) {
        const section = new SheetFixtureElement();
        section.ownerDocument.activeElement = { parent: section };
        ref(section);
        ref(null);
      }
      assert.equal(toggle.focusCalls, 2);
    } finally { view.unmount(); }
  });

  await sheetTests.test("TaxiSheet: removing an unfocused section leaves focus alone", () => {
    const { view, draw, toggle } = sheetFixture({ stop: "full" });
    try {
      const ref = draw().nodes.find((node) => node.props.className === "taxi-sheet__section").props.ref;
      const section = new SheetFixtureElement();
      section.ownerDocument.activeElement = new SheetFixtureElement();
      ref(section);
      ref(null);
      assert.equal(toggle.focusCalls, 0);
    } finally { view.unmount(); }
  });
  await sheetTests.test("TaxiSheet: a two-position panel expands to half and collapses to peek", () => {
    const { view, draw, changes, click, toggle } = sheetFixture({ stop: "peek", maxStop: "half" });
    try {
      assert.equal(draw().button.props["aria-label"], "Развернуть панель");
      click(0);
      assert.deepEqual(changes, ["half"]);

      view.props = { ...view.props, stop: "half" };
      const { button } = draw();
      assert.equal(button.props["aria-label"], "Свернуть панель");
      button.props.onKeyDown({ key: "ArrowUp", target: toggle, currentTarget: toggle, preventDefault() {} });
      assert.deepEqual(changes, ["half"]);
      click(0);
      assert.deepEqual(changes, ["half", "peek"]);
    } finally { view.unmount(); }
  });

  await sheetTests.test("TaxiSheet: initial and controlled positions respect the available range", () => {
    for (const props of [{ initialStop: "full" }, { stop: "full" }]) {
      const { view, draw, changes } = sheetFixture({ maxStop: "half", ...props });
      try {
        const { tree, nodes } = draw();
        assert.equal(tree.props["data-stop"], "half");
        assert.equal(nodes.some((node) => node.props.children === "Extra fixture"), false);
        assert.deepEqual(changes, []);
      } finally { view.unmount(); }
    }
  });
} finally {
  if (savedElement) Object.defineProperty(globalThis, "Element", savedElement);
  else delete globalThis.Element;
}
sheetTests.done();
