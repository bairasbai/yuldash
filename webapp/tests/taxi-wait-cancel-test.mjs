import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {transform} from 'esbuild';
const actions=readFileSync(new URL('../src/components/TaxiTripActions.tsx',import.meta.url),'utf8');
const screen=readFileSync(new URL('../src/screens/InstantOrderScreen.tsx',import.meta.url),'utf8');
const card=actions.slice(actions.indexOf('export function WaitForCarCard('),actions.indexOf('// ----------------------------- Зимняя проверка: когда спрашивать'));
const h=globalThis.__waitCard={states:[],refs:[],effects:[],si:0,ri:0,cancels:[],waits:[],closed:0,retried:0,refreshes:0};
const prelude=`const h=globalThis.__waitCard;const __jsx=(type,props,...children)=>({type,props:{...props,children}}),__fragment='fragment';
const useState=v=>{const i=h.si++;if(!(i in h.states))h.states[i]=typeof v==='function'?v():v;return[h.states[i],x=>h.states[i]=x]};
const useRef=v=>{const i=h.ri++;return h.refs[i]??={current:v}};const useEffect=fn=>h.effects.push(fn);const useBusy=()=>useState(false);
const useLang=()=>({appText:(ru,ba)=>ru});const IconCar='icon';const serverMs=v=>v?new Date(v.endsWith('Z')?v:v+'Z').getTime():NaN;
const waitForDriver=id=>{h.waits.push(id);return h.wait(id)};const getSessionGeneration=()=>"owner";const cancelPassengerOrder=(id,reason,fee,generation)=>{h.cancels.push([id,reason,fee,generation]);return h.cancel(id)};
`;
const compiled=await transform(prelude+card,{loader:'tsx',format:'esm',jsx:'transform',jsxFactory:'__jsx',jsxFragment:'__fragment'});
const {WaitForCarCard}=await import('data:text/javascript;base64,'+Buffer.from(compiled.code).toString('base64'));
const all=n=>!n||typeof n!=='object'?[]:[n,...[n.props?.children].flat(Infinity).flatMap(all)];
const text=n=>[n.props?.children].flat(Infinity).filter(v=>typeof v==='string').join('');
const find=(tree,label)=>all(tree).find(n=>n.type==='button'&&text(n).includes(label));
const queued={id:18,status:'expired',wait_until:new Date(Date.now()+1200000).toISOString()};
const props={order:queued,onWaiting:()=>h.refreshes++,onCancelled:()=>h.closed++,onNewOrder:()=>h.retried++};
const render=()=>{h.si=h.ri=0;h.effects=[];return WaitForCarCard({...props,waiting:Date.parse(props.order.wait_until)>Date.now()})};
let tree=render();
assert.ok(find(tree,'Не ждать машину'),'У активной очереди есть отмена');
let resolve;h.cancel=()=>new Promise(r=>resolve=r);
const stopping=find(tree,'Не ждать машину').props.onClick();
find(tree,'Попробовать снова').props.onClick();
assert.deepEqual(h.cancels,[[18,"changed_mind",0,"owner"]],'Одновременно идёт только одна отмена');
assert.equal(h.closed,0,'До подтверждения сервера очередь не скрывается');
resolve({id:18,role:'passenger',status:'cancelled',wait_until:null,cancel_fee_kop:0});await stopping;
assert.equal(h.closed,1);
h.states=[];h.refs=[];h.cancels=[];h.closed=0;h.retried=0;
h.cancel=async()=>{throw new Error('503')};
await find(render(),'Попробовать снова').props.onClick();
assert.equal(h.retried,0,'При HTTP/сетевой ошибке старый поиск остаётся виден');
assert.equal(h.refreshes,1,'После потери ответа обновляем заказ без автоматической отмены');
assert.equal(h.cancels.length,1);
tree=render();assert.ok(find(tree,'Не ждать машину'));assert.ok(all(tree).some(n=>n.props.role==='status'));
h.cancel=async()=>({id:18,role:'passenger',status:'cancelled',wait_until:null,cancel_fee_kop:0});
await find(tree,'Попробовать снова').props.onClick();assert.deepEqual(h.cancels,[[18,"changed_mind",0,"owner"],[18,"changed_mind",0,"owner"]]);assert.equal(h.retried,1,'Новый заказ только после остановки старой очереди');
h.states=[];h.refs=[];h.cancels=[];h.waits=[];props.order={id:19,status:'expired',wait_until:null};
h.wait=async()=>({wait_until:queued.wait_until,wait_minutes:20});
// Exercise the parent's POST handler while the follow-up GET remains in flight.
const refreshSource = screen.match(/const refreshOrder = useCallback\([\s\S]*?\}, \[order, applyRefresh, ownerGeneration\]\);/)[0];
const refreshCode = await transform(`
export function connect(order,setOrder,fetchInstantOrder,applyRefresh) {
  const useCallback=fn=>fn, requested={current:1}, applied={current:0};
  const ownerGeneration=1, getSessionGeneration=()=>1;
  ${refreshSource}
  return refreshOrder;
}`, {loader:'ts',format:'esm'});
const { connect } = await import('data:text/javascript;base64,'+Buffer.from(refreshCode.code).toString('base64'));
let finishRead;
props.onWaiting=connect(props.order, update=>{props.order=update(props.order)},
  ()=>new Promise(resolve=>{finishRead=resolve}), next=>{props.order=next});
await find(render(),'Подождать машину').props.onClick();
assert.deepEqual(h.waits,[19]);assert.ok(find(render(),'Не ждать машину'),'Отмена доступна сразу после wait, не только после poll');
const successNotice='Ожидание подтверждено.';
assert.ok(all(render()).some(n=>n.props.role==='status'&&text(n)===successNotice),'Успешный ответ показывает новое ожидание');
const pendingOrder = props.order;
assert.equal(pendingOrder.wait_until,queued.wait_until);
finishRead({...pendingOrder,wait_until:null});
await Promise.resolve();
assert.ok(find(render(),'Подождать машину'),'Повторный null на сервере прекращает подтверждённое ожидание');
props.order={...props.order,wait_until:queued.wait_until};
render();h.effects.forEach(fn=>fn());
props.order={...props.order,wait_until:new Date(Date.parse(queued.wait_until)+300000).toISOString()};
render();h.effects.forEach(fn=>fn());
tree=render();
assert.ok(find(tree,'Не ждать машину'),'Продлённый серверный срок оставляет очередь активной');
assert.ok(!all(tree).some(n=>n.props.role==='status'&&text(n)===successNotice),'Подтверждение старого срока не относится к продлённой очереди');
props.order={...props.order,wait_until:null};
render();h.effects.forEach(fn=>fn());
tree=render();
assert.ok(find(tree,'Подождать машину'),'Сервер завершил ожидание, пользователь может начать новое');
assert.ok(!all(tree).some(n=>n.props.role==='status'&&text(n)===successNotice),'Старое подтверждение не оставляем после окончания ожидания');
assert.deepEqual(h.waits,[19],'Перечитывание не создаёт новое ожидание само');

const helper=screen.match(/function passengerOrderIsActive\([\s\S]*?\n}/)?.[0];
assert.ok(helper,'Восстановление включает живую очередь');
const helperCode=await transform(prelude+`const ACTIVE_PASSENGER_STATUSES=['created','searching','offered','accepted','arriving','onboard'];`+helper+'\nexport {passengerOrderIsActive};',{loader:'ts',format:'esm'});
const {passengerOrderIsActive}=await import('data:text/javascript;base64,'+Buffer.from(helperCode.code).toString('base64'));
// Both the stale auto-close and a later wait deadline can have exactly the same
// status, old cancel reason and dates. Do not claim either reason for that row.
const expiredView=screen.slice(screen.indexOf('if (s === "expired") {'),screen.indexOf('// --- Отменён: InstantFinalCard'));
assert.ok(expiredView.startsWith('if (s === "expired") {'));
const expiredCode=await transform(prelude+`
const SubHeader='header',YuMoon='moon',WaitForCarCard='wait-controls';
const ACTIVE_PASSENGER_STATUSES=['created','searching','offered','accepted','arriving','onboard'];
${helper}
export function renderExpired(order,appText){
  const s=order.status,navigate=()=>{},onRefresh=()=>{},onCancelled=()=>{},onNewOrder=()=>{};
  ${expiredView}
}
`,{loader:'tsx',format:'esm',jsx:'transform',jsxFactory:'__jsx',jsxFragment:'__fragment'});
const {renderExpired}=await import('data:text/javascript;base64,'+Buffer.from(expiredCode.code).toString('base64'));
for(const [appText,noCar,ended,waitingLabel] of [
  [(ru,ba)=>ru,'Рядом пока никого','Поиск завершён','Ищем машину дальше'],
  [(ru,ba)=>ba,'Яҡында әлегә бер кем юҡ','Эҙләү тамамланды','Машинаны эҙләүҙе дауам итәбеҙ'],
]){
  const ordinary={id:68,status:'expired',wait_until:null};
  const ambiguous={...ordinary,cancel_by:'system',cancel_reason:'stuck_timeout'};
  for(const [order,expected] of [
    [ordinary,noCar],
    [{...ordinary,wait_until:queued.wait_until},waitingLabel],
    [{...pendingOrder,cancel_by:"system",cancel_reason:"stuck_timeout"},waitingLabel],
    [{...ordinary,women_only:true},noCar],
    [ambiguous,ended],
    [{...ambiguous,women_only:true},ended],
    [{...ambiguous,wait_until:queued.wait_until},waitingLabel],
  ]){
    const branch=all(renderExpired(order,appText));
    assert.equal(text(branch.find(n=>n.type==='h2')),expected);
    assert.equal(branch.find(n=>n.type==='wait-controls')?.props.order,order);
    assert.equal(branch.find(n=>n.type==='wait-controls')?.props.waiting,expected===waitingLabel);
  }
}
console.log('✓ Неоднозначное закрытие поиска: честный текст RU/BA, активное ожидание и обычный результат не перепутаны');

assert.equal(passengerOrderIsActive(queued),true);
assert.equal(passengerOrderIsActive({...queued,wait_until:'2020-01-01T00:00:00'}),false);
assert.equal(passengerOrderIsActive({...queued,wait_until:null}),false);
assert.equal(passengerOrderIsActive({status:'accepted'}),true);
assert.ok(screen.includes('list.find(passengerOrderIsActive)'));
assert.ok(screen.includes('onCancelled={onCancelled} onNewOrder={onNewOrder}'));
console.log('✓ wait → отмена; отмена до нового заказа; двойной тап; ошибка сохраняет очередь; восстановление активной очереди и истечение срока');
delete globalThis.__waitCard;
{

// Предзаказ остаётся доступен для отмены, но наступление времени не доказывает поиск.
const scheduledScreen = readFileSync(new URL("../src/screens/ScheduledOrdersScreen.tsx", import.meta.url), "utf8");
const clock = scheduledScreen.match(/function minutesUntil\([\s\S]*?\n\}/)?.[0];
assert.ok(clock);
const { code } = await transform(
  "const serverMs = iso => iso == null ? NaN : Date.parse(iso);\n" + clock + "\nexport { minutesUntil };",
  { loader: "ts", format: "esm" },
);
const { minutesUntil } = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));
const now = Date.parse("2026-12-14T12:00:00Z");
for (const [timestamp, minutes] of [
  ["2026-12-14T12:00:00.001Z", 1],
  ["2026-12-14T12:05:00Z", 5],
  ["2026-12-14T12:05:00.001Z", 6],
  ["2026-12-14T12:00:00Z", 0],
  ["2026-12-14T11:59:59Z", 0],
  ["invalid", null],
  [null, null],
]) assert.equal(minutesUntil(timestamp, now), minutes, String(timestamp));
assert.doesNotMatch(scheduledScreen, /Поиск запустится автоматически ко времени подачи/);
assert.match(scheduledScreen, /minutes === 0 &&[\s\S]{0,220}appText\("Поиск машины пока не подтверждён\.", "Машина эҙләү әлегә раҫланмаған\."\)/);
console.log("✓ предзаказ: граница времени, нет обещания поиска до подтверждения, RU/BA");
}

// Cold history uses the recorded cancellation fee, never the old quote or the preview.
const { all: historyNodes, bundleComponent, checker, langMock, mount, text: historyText } =
  await import("./shallow-harness.mjs");
const historyCheck = checker();
const historyBase = { role: "passenger", status: "cancelled", created_at: null,
  from_text: "Точка А", to_text: "Точка Б", passenger_price_kop: 91200,
  cancel_fee_now_kop: 12300, paid: false };
globalThis.__cancelHistoryFixture = { rows: [] };
for (const [lang, caption, status] of [
  ["ru", "Плата за отмену", "Отменена"],
  ["ba", "Кире алыу өсөн түләү", "Кире алынған"],
]) {
  const MyTaxiTrips = await bundleComponent("src/screens/MyTaxiTripsScreen.tsx", { real: ["/utils/format"], mocks: {
    "/i18n/lang": langMock(lang),
    "react-router-dom": "export const useNavigate = () => () => {};",
    "/api/instant": "export const fetchMyOrders = async () => globalThis.__cancelHistoryFixture.rows;",
    "/api/client": `export const getAccountSession = () => ({ generation: "cancel-history", userId: 71 });
      export const getSessionGeneration = () => "cancel-history";
      export const isAccountSession = owner => owner?.generation === "cancel-history" && owner?.userId === 71;
    `,
    "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
  } });
  const openHistory = async (order) => {
    globalThis.__cancelHistoryFixture.rows = [{...historyBase, id: 71, ...order}];
    const rendered = mount(MyTaxiTrips);
    rendered.render();
    await rendered.settle();
    const cards = historyNodes(rendered.tree).filter(node => node.props?.className === "money-row");
    assert.equal(cards.length, 1, "one history card from the server");
    rendered.unmount();
    return cards[0];
  };
  await historyCheck.test(`${lang}: re-open cancelled taxi with exact recorded fee`, async () => {
    const card = await openHistory({ cancel_fee_kop: 7550 });
    assert.match(historyText(card), new RegExp(status));
    assert.ok(historyText(card).includes(`${caption}: 75,50 ₽`));
    assert.doesNotMatch(historyText(card), /912|123|Списано|Оплачено/);
    assert.equal(card.type, "div", "no completed trip receipt for a cancellation");
  });
  await historyCheck.test(`${lang}: no speculative cancellation fee in history`, async () => {
    for (const order of [{}, {cancel_fee_kop: 0}, {cancel_fee_kop: -350},
      {status: "expired", cancel_fee_kop: 7550}, {status: "done", cancel_fee_kop: 7550}]) {
      const card = await openHistory(order);
      assert.ok(!historyText(card).includes(caption));
      assert.doesNotMatch(historyText(card), /123|75,50/);
      if (order.status === "done") {
        assert.match(historyText(card), /912 ₽/);
        assert.equal(card.type, "button", "completed trip still opens its receipt");
      }
    }
  });
}
delete globalThis.__cancelHistoryFixture;
await historyCheck.test("Предзаказ остаётся в списке после 409 и ответа scheduled", async () => {
  const previousWindow = globalThis.window;
  let time = 0, next = 0;
  const timers = new Map();
  globalThis.window = {
    setInterval(fn, ms) { timers.set(++next, { fn, ms, at: time + ms }); return next; },
    clearInterval(id) { timers.delete(id); },
    setTimeout, clearTimeout,
  };
  const advance = ms => {
    time += ms;
    for (const timer of timers.values()) if (timer.at <= time) {
      timer.at += timer.ms;
      timer.fn();
    }
  };
  const row = { id: 21, role: "passenger", from_text: "Точка А", to_text: "Точка Б", status: "scheduled", scheduled_at: "2030-03-01T14:00:00Z" };
  const h = globalThis.__scheduled = {
    owner: "one", gets: [], posts: [], routes: [],
    get(path) {
      this.gets.push(path);
      if (path === "/instant/scheduled") return this.active
        ? { scheduled: [], activated: [{ ...row, status: "searching" }] }
        : { scheduled: [row], activated: [] };
      if (this.offline) throw new Error("offline");
      return [{ ...row, id: 22, status: "accepted" }];
    },
  };
  let view;
  try {
    const Screen = await bundleComponent("src/screens/ScheduledOrdersScreen.tsx", {
      real: ["/api/instant", "/utils/serverTime"],
      mocks: {
        "/i18n/lang": langMock("ru"),
        "react-router-dom": "export const useNavigate = () => path => globalThis.__scheduled.routes.push(path);",
        "client": `
          const h = globalThis.__scheduled;
          export function apiCommand() { throw new Error("Unexpected command"); }
          export const getAccountSession = () => ({ generation: h.owner, userId: 5 }), isAccountSession = () => false;
          export const getSessionGeneration = () => h.owner;
          export class ApiError extends Error {}
          export const apiGet = async path => h.get(path);
          export const apiPost = async (path, body, opts) => {
            if (!opts?.oneShot) throw new Error("Automatic retry of activation");
            h.posts.push(path);
            if (h.posts.length === 1) throw Object.assign(new ApiError("Поиск не начат"), {
              status: 409, code: "scheduled_return_unavailable"
            });
            return h.proposal || { status: h.posts.length === 2 ? "scheduled" : "searching" };
          };
        `,
      },
    });
    view = mount(Screen);
    await view.settle();
    assert.deepEqual(h.gets, ["/instant/scheduled", "/instant/orders/mine?limit=5&active_first=true"]);
    const start = () => historyNodes(view.tree).find(n => n.type === "button" && historyText(n) === "Начать поиск сейчас");
    advance(29_999);
    for (const msg of [/Поиск не начат/, /пока не подтверждён/]) {
      start().props.onClick();
      await view.settle();
      advance(29_999);
      await view.settle();
      assert.equal(h.posts.at(-1), "/instant/scheduled/21/activate");
      assert.deepEqual(h.routes, []);
      assert.equal(h.gets.length, 2);
      assert.match(historyText(view.tree), msg);
      assert.ok(start());
    }
    h.offline = true;
    advance(1);
    await view.settle();
    assert.match(historyText(view.tree), /Статус уточняется/);
    h.offline = false;
    h.active = true;
    advance(30_000);
    await view.settle();
    assert.match(historyText(view.tree), /Пора ехать/);
    assert.doesNotMatch(historyText(view.tree), /Поиск не начат|пока не подтверждён/);
    assert.equal(start(), undefined);
    h.active = false;
    advance(30_000);
    await view.settle();
    assert.doesNotMatch(historyText(view.tree), /пока не подтверждён/);
    h.proposal = { ...row, role: "passenger", passenger_id: 5, price_consent: {
      id: "offer", reason: "scheduled", previous_kop: 10000, total_kop: 13000,
    } };
    start().props.onClick();
    await view.settle();
    assert.equal(start(), undefined);
    const consent = historyNodes(view.tree).find(n => n.type === "TaxiPriceConsent");
    assert.equal(consent.props.order.price_consent.total_kop, 13000);
    assert.ok(historyNodes(view.tree).some(n => n.type === "button" && historyText(n) === "Отменить"));
    assert.deepEqual(h.routes, []);
    h.proposal = null;
    advance(30_000);
    await view.settle();
    start().props.onClick();
    await view.settle();
    assert.deepEqual(h.routes, ["/taxi"]);
  } finally {
    view?.unmount();
    delete globalThis.__scheduled;
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});
historyCheck.done();
