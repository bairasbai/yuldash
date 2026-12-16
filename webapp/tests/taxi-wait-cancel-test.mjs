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
const render=()=>{h.si=h.ri=0;h.effects=[];return WaitForCarCard(props)};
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
await find(render(),'Подождать машину').props.onClick();
assert.deepEqual(h.waits,[19]);assert.ok(find(render(),'Не ждать машину'),'Отмена доступна сразу после wait, не только после poll');
const helper=screen.match(/function passengerOrderIsActive\([\s\S]*?\n}/)?.[0];
assert.ok(helper,'Восстановление включает живую очередь');
const helperCode=await transform(prelude+`const ACTIVE_PASSENGER_STATUSES=['created','searching','offered','accepted','arriving','onboard'];`+helper+'\nexport {passengerOrderIsActive};',{loader:'ts',format:'esm'});
const {passengerOrderIsActive}=await import('data:text/javascript;base64,'+Buffer.from(helperCode.code).toString('base64'));
assert.equal(passengerOrderIsActive(queued),true);
assert.equal(passengerOrderIsActive({...queued,wait_until:'2020-01-01T00:00:00'}),false);
assert.equal(passengerOrderIsActive({...queued,wait_until:null}),false);
assert.equal(passengerOrderIsActive({status:'accepted'}),true);
assert.ok(screen.includes('list.find(passengerOrderIsActive)'));
assert.ok(screen.includes('onCancelled={onCancelled} onNewOrder={onNewOrder}'));
console.log('✓ wait → отмена; отмена до нового заказа; двойной тап; ошибка сохраняет очередь; восстановление активной очереди и истечение срока');
delete globalThis.__waitCard;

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
    "/api/client": "export class ApiError extends Error {}",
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
historyCheck.done();
