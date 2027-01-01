import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {transform} from 'esbuild';
import {JSX, LANG, load, REACT} from './fake-react.mjs';
const actions=readFileSync(new URL('../src/components/TaxiTripActions.tsx',import.meta.url),'utf8');
const screen=readFileSync(new URL('../src/screens/InstantOrderScreen.tsx',import.meta.url),'utf8');
const card=actions.slice(actions.indexOf('export function isQueueSnapshot('),actions.indexOf('// ----------------------------- Зимняя проверка: когда спрашивать'));
const h=globalThis.__waitCard={states:[],refs:[],effects:[],si:0,ri:0,cancels:[],waits:[],closed:0,retried:0,refreshes:0};
Object.assign(h,await load(`
  export { waitForDriver, cancelPassengerOrder, isPassengerOrderSnapshot } from "./src/api/instant";
  export { taxiRequest } from "./src/utils/taxiRequest";
  export { validTaxiPoints } from "./src/utils/taxiPoints";
  export { isOlderBoardingSnapshot } from "./src/components/TaxiBoardingDispute";
  export { isOlderEarlyExitSnapshot } from "./src/components/TaxiEarlyExit";
`,[[/^react$/,REACT], [/^react\/jsx-runtime$/,JSX], [/\/i18n\/lang$/,LANG], [/\/client$/, `
  export const apiPost = (path,body,opts) => ({path,body,opts});
  export const getSessionGeneration = () => globalThis.__waitCard.generation;
  export const apiGet = () => null, getAccountSession = () => null, isAccountSession = () => false, apiCommand = () => null;
`]]));
const signal=new AbortController().signal;
for(const call of [h.waitForDriver(19,'owner',signal),h.cancelPassengerOrder(19,'changed_mind',0,'owner',signal)]){
  assert.deepEqual(call.opts,{_generation:'owner',signal,oneShot:true},call.path+' binds one write to its session');
}
h.generation='owner';
const prelude=`const h=globalThis.__waitCard;const __jsx=(type,props,...children)=>({type,props:{...props,children}}),__fragment='fragment';
const useState=v=>{const i=h.si++;if(!(i in h.states))h.states[i]=typeof v==='function'?v():v;return[h.states[i],x=>h.states[i]=x]};
const useRef=v=>{const i=h.ri++;return h.refs[i]??={current:v}};const useEffect=fn=>h.effects.push(fn);const useBusy=()=>useState(false);
const useLang=()=>({appText:(ru,ba)=>ru});const IconCar='icon';const serverMs=v=>v?new Date(v.endsWith('Z')?v:v+'Z').getTime():NaN;
const {taxiRequest,isPassengerOrderSnapshot}=h;
const getAccountSession=()=>({generation:h.generation,userId:7}),getSessionGeneration=()=>h.generation;
const waitForDriver=(id,generation,signal)=>{h.waits.push(id);return h.wait(id,generation,signal)};
const cancelPassengerOrder=(id,reason,fee,generation,signal)=>{h.cancels.push([id,reason,fee,generation]);return h.cancel(id,signal)};
`;
const compiled=await transform(prelude+card,{loader:'tsx',format:'esm',jsx:'transform',jsxFactory:'__jsx',jsxFragment:'__fragment'});
const {WaitForCarCard,isQueueSnapshot}=await import('data:text/javascript;base64,'+Buffer.from(compiled.code).toString('base64'));
h.isQueueSnapshot=isQueueSnapshot;
const all=n=>!n||typeof n!=='object'?[]:[n,...[n.props?.children].flat(Infinity).flatMap(all)];
const text=n=>[n.props?.children].flat(Infinity).filter(v=>typeof v==='string').join('');
const find=(tree,label)=>all(tree).find(n=>n.type==='button'&&text(n).includes(label));
const queued={id:18,status:'expired',role:'passenger',wait_until:new Date(Date.now()+1200000).toISOString()};
const cancelled={...queued,status:'cancelled',wait_until:null,cancel_fee_kop:0,cancel_by:'passenger',no_show:false};
const props={order:queued,onWaiting:async()=>{h.refreshes++;return true;},onCancelled:()=>h.closed++,onNewOrder:()=>h.retried++};
const render=()=>{h.si=h.ri=0;h.effects=[];return WaitForCarCard({...props,waiting:Date.parse(props.order.wait_until)>Date.now()})};
let tree=render();
assert.ok(find(tree,'Не ждать машину'),'У активной очереди есть отмена');
let resolve;h.cancel=()=>new Promise(r=>resolve=r);
const stopping=find(tree,'Не ждать машину').props.onClick();
find(tree,'Попробовать снова').props.onClick();
assert.deepEqual(h.cancels,[[18,"changed_mind",0,"owner"]],'Одновременно идёт только одна отмена');
assert.equal(h.closed,0,'До подтверждения сервера очередь не скрывается');
resolve(cancelled);await stopping;
assert.equal(h.closed,1);
h.states=[];h.refs=[];h.cancels=[];h.closed=0;h.retried=0;
h.cancel=async()=>{throw new Error('503')};
await find(render(),'Попробовать снова').props.onClick();
assert.equal(h.retried,0,'При HTTP/сетевой ошибке старый поиск остаётся виден');
assert.equal(h.refreshes,1,'После потери ответа обновляем заказ без автоматической отмены');
assert.equal(h.cancels.length,1);
tree=render();assert.ok(find(tree,'Не ждать машину'));assert.ok(all(tree).some(n=>n.props.role==='status'));
h.cancel=async()=>cancelled;
await find(tree,'Попробовать снова').props.onClick();assert.deepEqual(h.cancels,[[18,"changed_mind",0,"owner"],[18,"changed_mind",0,"owner"]]);assert.equal(h.retried,1,'Новый заказ только после остановки старой очереди');
h.states=[];h.refs=[];h.cancels=[];h.retried=0;
h.cancel=async()=>{throw Error('lost');};
let checks=0;
props.onWaiting=async()=>{checks++;return false;};
await find(render(),'Попробовать снова').props.onClick();
assert.equal(checks,1);
assert.equal(find(render(),'Попробовать снова').props.disabled,true,'неизвестный исход не разрешает новый заказ');
await find(render(),'Проверить заказ').props.onClick();
assert.deepEqual([checks,h.cancels.length,h.retried],[2,1,0],'после двух ошибок проверки отправлена лишь одна отмена');
h.states=[];h.refs=[];h.cancels=[];h.waits=[];props.order={id:19,status:'expired',wait_until:null,role:'passenger'};
h.wait=async()=>({ok:true,wait_until:queued.wait_until,wait_minutes:20});
// Exercise the parent's POST handler while the follow-up GET remains in flight.
const refreshSource = screen.match(/const refreshOrder = useCallback\([\s\S]*?\}, \[order, applyRefresh, ownerGeneration\]\);/)[0];
const refreshCode = await transform(`
const {taxiRequest,validTaxiPoints,isQueueSnapshot,isOlderBoardingSnapshot,isOlderEarlyExitSnapshot}=globalThis.__waitCard;
${screen.match(/function canRefreshOrder\([\s\S]*?\n}/)[0]}
export function parent(initial,fetchInstantOrder) {
  let order=initial;
  const setOrder=fn=>{order=fn(order);};
  const useCallback=fn=>fn,requested={current:1},applied={current:0};
  const ownerGeneration="owner",getSessionGeneration=()=>globalThis.__waitCard.generation;
  ${screen.match(/const applyRefresh = useCallback\([\s\S]*?\}, \[ownerGeneration\]\);/)[0]}
  ${refreshSource}
  return {refreshOrder,applyRefresh,current:()=>order};
}
export function connect(order,setOrder,fetchInstantOrder,applyRefresh) {
  const useCallback=fn=>fn, requested={current:1}, applied={current:0};
  const ownerGeneration=1, getSessionGeneration=()=>1;
  ${refreshSource}
  return refreshOrder;
}`, {loader:'ts',format:'esm'});
const { connect,parent } = await import('data:text/javascript;base64,'+Buffer.from(refreshCode.code).toString('base64'));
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
await new Promise(setImmediate);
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

function resetQueue(order=queued){
  h.states=[];h.refs=[];h.waits=[];h.cancels=[];h.retried=0;h.closed=0;
  props.order=order;
  props.onWaiting=async()=>false;
}
const exitActions=['Попробовать снова','Не ждать машину'];
for(const action of exitActions) for(const invalid of [{id:37},{passenger_id:8},{role:'driver'},{from_lat:54,from_lng:null},
  {cancel_fee_kop:null},{cancel_fee_kop:-1},{cancel_fee_kop:0.5},{wait_until:queued.wait_until},
  {no_show:undefined},{no_show:null},{no_show:1},{no_show:'false'}]){
  resetQueue();
  const broken={...cancelled,...invalid};
  if(broken.no_show===undefined)delete broken.no_show;
  let reads=0;
  const owner=parent(queued,async()=>{reads++;return broken;});
  h.cancel=async()=>broken;
  props.onWaiting=owner.refreshOrder;
  props.onClosed=()=>assert.fail('Неполная отмена не должна закрывать очередь');
  await find(render(),action).props.onClick();
  assert.equal(find(render(),'Попробовать снова').props.disabled,true,action+' требует сверки '+JSON.stringify(broken));
  owner.applyRefresh(broken);
  assert.equal(owner.current(),queued);
  await find(render(),'Проверить заказ').props.onClick();
  assert.deepEqual([reads,h.cancels.length,h.closed,h.retried],[2,1,0,0]);
  owner.applyRefresh(cancelled);
  assert.equal(owner.current(),cancelled);
}
for(const action of exitActions) for(const outcome of [
  {cancel_by:'driver'},{cancel_by:null},{no_show:true},{cancel_fee_kop:1259}
]){
  resetQueue();
  const final={...cancelled,...outcome};
  h.cancel=async()=>final;
  let receipt;
  props.onClosed=o=>{receipt=o;};
  await find(render(),action).props.onClick();
  assert.equal(receipt,final,action+' сохраняет итог '+JSON.stringify(outcome));
  assert.deepEqual([h.cancels.length,h.retried,h.closed],[1,0,0]);
}
for (const action of [...exitActions,'Подождать машину']){
  const stop=action!=='Подождать машину';
  const original=stop?queued:{...queued,wait_until:null};
  resetQueue(original);
  h.cancel=h.wait=async()=>{throw Error('lost');};
  let reads=0;
  const owner=parent(original,async(id,signal,generation)=>{
    assert.equal(id,18);assert.equal(generation,'owner');assert.ok(signal instanceof AbortSignal);
    if(++reads===1)throw Error('503');
    return stop?cancelled:queued;
  });
  props.onWaiting=owner.refreshOrder;
  await find(render(),action).props.onClick();
  assert.equal(reads,1);
  assert.equal(owner.current(),original);
  find(render(),'Попробовать снова').props.onClick();
  await find(render(),'Проверить заказ').props.onClick();
  assert.equal(owner.current(),stop?cancelled:queued);
  assert.deepEqual([reads,h.cancels.length,h.waits.length,h.retried,h.closed],[2,+stop,+!stop,0,0]);
}
resetQueue();
h.cancel=()=>new Promise(r=>resolve=r);
const late=find(render(),'Попробовать снова').props.onClick();
h.generation='other';
resolve(cancelled);
await late;
assert.deepEqual([h.retried,h.closed],[0,0],'ответ старого сеанса не открывает форму');
h.generation='owner';
console.log('✓ После потери ответа только GET, повреждённый итог не снимает очередь, чужой сеанс не открывает форму');

const helper=screen.match(/function passengerOrderIsActive\([\s\S]*?\n}/)?.[0];
assert.ok(helper,'Восстановление включает живую очередь');
const preorderSource=readFileSync(new URL("../src/utils/taxiPreorder.ts", import.meta.url), "utf8");
const helperCode=await transform(prelude+preorderSource+`const ACTIVE_PASSENGER_STATUSES=['created','searching','offered','accepted','arriving','onboard'];`+helper+'\nexport {passengerOrderIsActive};',{loader:'ts',format:'esm'});
const {passengerOrderIsActive}=await import('data:text/javascript;base64,'+Buffer.from(helperCode.code).toString('base64'));
// Both the stale auto-close and a later wait deadline can have exactly the same
// status, old cancel reason and dates. Do not claim either reason for that row.
const expiredView=screen.slice(screen.indexOf('if (s === "expired") {'),screen.indexOf('// --- Отменён: InstantFinalCard'));
assert.ok(expiredView.startsWith('if (s === "expired") {'));
const expiredCode=await transform(prelude+`
${preorderSource}
const SubHeader='header',YuMoon='moon',WaitForCarCard='wait-controls';
const ACTIVE_PASSENGER_STATUSES=['created','searching','offered','accepted','arriving','onboard'];
${helper}
export function renderExpired(order,appText){
  const s=order.status,navigate=()=>{},onRefresh=()=>{},onClosed=()=>{},onCancelled=()=>{},onNewOrder=()=>{};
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
  const deadlineClosed={...ordinary,cancel_reason:"scheduled_pickup_timeout",wait_until:queued.wait_until};
  const branch=all(renderExpired(deadlineClosed,appText));
  assert.equal(text(branch.find(n=>n.type==="h2")),appText("Время предзаказа прошло","Алдан заказдың ваҡыты үтте"));
  assert.equal(branch.some(n=>n.type==="wait-controls"),false);
}
console.log('✓ Неоднозначное закрытие поиска: честный текст RU/BA, активное ожидание и обычный результат не перепутаны');

assert.equal(passengerOrderIsActive(queued),true);
assert.equal(passengerOrderIsActive({...queued,cancel_reason:"scheduled_pickup_timeout"}),false);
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
  const MyTaxiTrips = await bundleComponent("src/screens/MyTaxiTripsScreen.tsx", { real: ["/utils/format", "/utils/taxiPreorder"], mocks: {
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
  const listeners = new Map();
  globalThis.window = {
    setInterval(fn, ms) { timers.set(++next, { fn, ms, at: time + ms }); return next; },
    clearInterval(id) { timers.delete(id); },
    addEventListener(name, callback) { listeners.set(name, callback); },
    removeEventListener(name) { listeners.delete(name); },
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
    get(path, opts) {
      this.gets.push(path);
      if (/^\/instant\/orders\/\d+$/.test(path)) {
        this.details.push([path, opts._generation, opts.signal]);
        return this.detail(Number(path.split("/").pop()));
      }
      if (path === "/instant/scheduled" && this.pending) {
        return { scheduled: this.pending, activated: this.activated || [], closed: this.closed };
      }
      if (path === "/instant/scheduled" && this.scheduleReadFailed) throw new Error("scheduled list offline");
      if (path === "/instant/scheduled" && this.cancelled) return { scheduled: [], activated: [] };
      if (path === "/instant/scheduled") return this.active
        ? { scheduled: [], activated: [{ ...row, status: "searching" }] }
        : { scheduled: [row], activated: [] };
      if (this.offline) throw new Error("offline");
      if (this.history) return this.history;
      return [{ ...row, id: 22, status: "accepted" }];
    },
  };
  let view;
  try {
    const Screen = await bundleComponent("src/screens/ScheduledOrdersScreen.tsx", {
      real: ["/api/instant", "/utils/serverTime", "/utils/taxiPreorder"],
      mocks: {
        "/i18n/lang": langMock("ru"),
        "react-router-dom": "export const useNavigate = () => (path,opts) => globalThis.__scheduled.routes.push([path,opts?.state]);",
        "client": `
          const h = globalThis.__scheduled;
          export function apiCommand() { throw new Error("Unexpected command"); }
          export const getAccountSession = () => ({ generation: h.owner, userId: 5 }), isAccountSession = () => false;
          export const getSessionGeneration = () => h.owner;
          export class ApiError extends Error {}
          export const apiGet = async (path,opts) => h.get(path,opts);
          export const apiPost = async (path, body, opts) => {
            h.posts.push(path);
            if (!opts?.oneShot) throw new Error("Automatic retry of activation");
            if (path.endsWith("/cancel")) {
              if (opts._generation !== h.owner) throw new Error("Cancellation from an obsolete session");
              if (h.lateCancel) {
                h.pending = null;
                h.scheduleReadFailed = true;
                return h.lateCancel;
              }
              h.cancelled = true;
              return { id: 21, role: "passenger", status: "cancelled" };
            }
            if (h.posts.length === 1) throw Object.assign(new ApiError("Поиск не начат"), {
              status: 409, code: "scheduled_return_unavailable"
            });
            if (h.late) {
              h.pending = [];
              h.closed = [h.late];
              return h.late;
            }
            return h.proposal || { id:21, role:"passenger", status: h.posts.length === 2 ? "scheduled" : "searching" };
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
    assert.deepEqual(h.routes.pop(),["/taxi",{scheduledOrderId:21,generation:"one"}]);

    const findCancel = () => historyNodes(view.tree).find(n => n.type === "button" && historyText(n) === "Отменить");
    const cancel = findCancel();
    assert.ok(cancel);
    cancel.props.onClick();
    await view.settle();
    const findCancelDialog = () => historyNodes(view.tree).find(n => n.props?.confirm?.label === "Отменить заказ");
    const oldDialog = findCancelDialog();
    assert.ok(oldDialog);
    h.scheduleReadFailed = true;
    advance(30_000);
    await view.settle();
    assert.match(historyText(view.tree), /Статус уточняется/);
    assert.equal(findCancelDialog(), undefined);
    const posts = h.posts.length;
    oldDialog.props.confirm.onClick();
    await view.settle();
    assert.equal(h.posts.length, posts, "an old dialog cannot cancel an unconfirmed reservation");

    h.scheduleReadFailed = false;
    advance(30_000);
    await view.settle();
    findCancel().props.onClick();
    await view.settle();
    findCancelDialog().props.confirm.onClick();
    await view.settle();
    assert.deepEqual(h.posts.slice(posts), ["/instant/scheduled/21/cancel"]);
    assert.equal(findCancel(), undefined);
    const refresh=async()=>{advance(30_000);await view.settle();};
    const cards=()=>historyNodes(view.tree).filter(n=>n.props?.className==="sched-live");
    for (const [status, label] of [["offered","Пора ехать"],["accepted","Водитель едет к тебе"],
      ["cancelled","Заказ отменён"],["expired","Поиск завершён"]]) {
      h.owner="race-"+status;
      const scheduled={...row,id:71,passenger_id:5};
      h.pending=[scheduled,{...row,id:72}];
      h.history=[];
      h.details=[];
      await refresh();
      findCancel().props.onClick();
      await view.settle();
      const oldConfirm=findCancelDialog().props.confirm.onClick;
      const before=h.posts.length;
      // Пока читаются детали 72, /mine уже подтвердил переход 71 из scheduled.
      let finishOther;
      h.pending=[scheduled];
      h.history=[{...scheduled,status,wait_until:null}];
      h.detail=()=>new Promise(resolve=>{finishOther=resolve;});
      await refresh();
      assert.equal(h.details.at(-1)[0],"/instant/orders/72");
      assert.equal(findCancelDialog(),undefined,"не ждём ответа по другому заказу для закрытия диалога");
      oldConfirm();
      await view.settle();
      finishOther({...row,id:72});
      await view.settle();
      assert.equal(h.posts.length,before,status+": старый диалог не отменяет уже активированный заказ");
      assert.equal(findCancelDialog(),undefined);
      assert.equal(cards().length,1);
      assert.match(historyText(cards()[0]),new RegExp(label));
      cards()[0].props.onClick();
      assert.deepEqual(h.routes.pop(),["/taxi",{scheduledOrderId:71,generation:h.owner}]);
      oldConfirm();
      await view.settle();
      assert.equal(h.posts.length,before,status+": после загрузки старое подтверждение не восстанавливается");
    }
    h.owner="owner-check";
    h.pending=[{...row,id:71,passenger_id:5}];
    h.history=[{...row,id:71,status:"accepted",passenger_id:8}];
    await refresh();
    assert.equal(cards().length,0,"чужая строка /mine не заменяет предзаказ");
    assert.match(historyText(view.tree),/Не удалось обновить/);
    h.owner="visible";
    h.details=[];
    h.history=Array.from({length:5},(_,i)=>({...row,id:60+i,status:"done"}));
    h.pending=[{...row,id:31},{...row,id:32}];
    await refresh();
    assert.equal(cards().length,0);
    h.pending=[];
    h.detail=id=>({...row,id,status:id===31?"expired":"cancelled",wait_until:null});
    await refresh();
    assert.deepEqual(h.details.map(([path])=>path).sort(),["/instant/orders/31","/instant/orders/32"],
      "видимые предзаказы за пределами истории нужно дочитать по номеру");
    for(const [,generation,signal] of h.details) {
      assert.equal(generation,"visible");
      assert.ok(signal instanceof AbortSignal);
    }
    await refresh();
    assert.equal(h.details.length,2,"итог сохраняется без повторной загрузки");
    assert.equal(cards().length,2,"не добавляем посторонние завершённые поездки");
    for(const [id,label] of [[31,"Поиск завершён"],[32,"Заказ отменён"]]){
      cards().find(n=>historyText(n).includes(label)).props.onClick();
      assert.deepEqual(h.routes.pop(),["/taxi",{scheduledOrderId:id,generation:h.owner}]);
    }
    const oldLink=cards()[0].props.onClick;
    h.owner="other";
    h.pending=[{...row,id:41}];
    await refresh();
    oldLink();
    assert.deepEqual(h.routes,[]);
    assert.equal(cards().length,0);
    findCancel().props.onClick();
    await view.settle();
    const confirm=findCancelDialog().props.confirm.onClick;
    h.pending=[];
    h.detail=()=>{throw Error("offline");};
    await refresh();
    assert.equal(findCancelDialog(),undefined);
    assert.equal(start(),undefined);
    assert.match(historyText(view.tree),/Проверить заказ/);
    confirm();
    await view.settle();
    h.detail=id=>({...row,id});
    await refresh();
    assert.ok(start(),"подтверждённый действующий предзаказ остаётся доступен");
    let finish;
    h.detail=()=>new Promise(resolve=>{finish=resolve;});
    await refresh();
    h.owner="next";
    finish({...row,id:41,status:"cancelled"});
    await view.settle();
    assert.equal(cards().length,0);
    await refresh();
    h.pending=[{...row,id:51},{...row,id:52}];
    await refresh();
    h.pending=[];
    let timeout;
    window.setTimeout=(fn,ms)=>{assert.equal(ms,12_000);timeout=fn;return 1;};
    window.clearTimeout=()=>{};
    h.detail=id=>id===51?new Promise(()=>{}):{...row,id,status:"done"};
    await refresh();
    timeout();
    await view.settle();
    assert.ok(h.details.at(-1)[2].aborted);
    assert.equal(cards().length,2);
    assert.match(historyText(view.tree),/Поездка завершена/);
    assert.match(historyText(view.tree),/Проверить заказ/);
    for(const wrong of [{passenger_id:9},{id:22},{role:"driver"},{scheduled_at:null},{from_lat:54,from_lng:null}]){
      h.detail=id=>({...row,id,status:"cancelled",...wrong});
      await refresh();
      assert.equal(h.details.at(-1)[0],"/instant/orders/51");
      assert.doesNotMatch(historyText(view.tree),/Заказ отменён/);
    }
    h.detail=id=>({...row,id,status:"expired",wait_until:"2026-01-01T00:00:00Z"});
    await refresh();
    assert.match(historyText(view.tree),/Поиск завершён/);
    assert.equal(cards().length,2);
    assert.deepEqual(h.posts.slice(posts),["/instant/scheduled/21/cancel"],"опрос не повторяет команды");

    h.owner="preorder-deadline";
    h.history=[];
    h.activated=[];
    h.pending=[{...row, scheduled_pickup_deadline:"2030-03-01T14:20:00Z"}];
    await refresh();
    assert.match(historyText(view.tree), /Поиск машины до/);
    const routesBeforeDeadline = h.routes.length;
    h.late={...row,status:"expired",cancel_reason:"scheduled_pickup_timeout",wait_until:null};
    await start().props.onClick();
    await view.settle();
    assert.equal(h.routes.length,routesBeforeDeadline,"поздний ответ не открывает начавшуюся поездку");
    assert.match(historyText(view.tree),/Время предзаказа прошло/);
    assert.ok(!start());

    // Новый сеанс списка подхватывает закрытие, даже если не видел исходный предзаказ.
    view.unmount();
    view = mount(Screen);
    await view.settle();
    assert.match(historyText(view.tree),/Время предзаказа прошло/);

    h.owner="focus-after-deadline";
    h.late=null;
    h.closed=[];
    h.pending=[{...row, scheduled_pickup_deadline:"2030-03-01T14:20:00Z"}];
    await refresh();
    const lateClick = start().props.onClick;
    const clock = Date.now;
    const postsBeforeFocus = h.posts.length;
    try {
      Date.now = () => Date.parse("2030-03-01T14:20:00Z");
      listeners.get("focus")();
      await view.settle();
      assert.ok(!start(),"после возврата в приложение старое действие недоступно");
      assert.match(historyText(view.tree),/Проверить заказ/);
      lateClick();
      await view.settle();
      assert.equal(h.posts.length,postsBeforeFocus);
    } finally {
      Date.now = clock;
    }
    h.owner="late-cancel-reply";
    h.pending=[row];
    await refresh();
    findCancel().props.onClick();
    await view.settle();
    h.lateCancel={...row,status:"expired",cancel_reason:"scheduled_pickup_timeout",passenger_id:5};
    findCancelDialog().props.confirm.onClick();
    await view.settle();
    assert.match(historyText(view.tree),/Время предзаказа прошло/,"подтверждённый итог отмены виден без повторного GET");
    assert.ok(!findCancel());
  } finally {
    view?.unmount();
    delete globalThis.__scheduled;
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});
historyCheck.done();
