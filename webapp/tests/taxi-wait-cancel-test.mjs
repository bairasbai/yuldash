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
const waitForDriver=id=>{h.waits.push(id);return h.wait(id)};const cancelInstantOrder=(id,reason)=>{h.cancels.push(id);return h.cancel(id)};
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
assert.deepEqual(h.cancels,[18],'Одновременно идёт только одна отмена');
assert.equal(h.closed,0,'До подтверждения сервера очередь не скрывается');
resolve({status:'cancelled',wait_until:null});await stopping;
assert.equal(h.closed,1);
h.states=[];h.refs=[];h.cancels=[];h.closed=0;h.retried=0;
h.cancel=async()=>{throw new Error('503')};
await find(render(),'Попробовать снова').props.onClick();
assert.equal(h.retried,0,'При HTTP/сетевой ошибке старый поиск остаётся виден');
tree=render();assert.ok(find(tree,'Не ждать машину'));assert.ok(all(tree).some(n=>n.props.role==='status'));
h.cancel=async()=>({status:'cancelled',wait_until:null});
await find(tree,'Попробовать снова').props.onClick();assert.equal(h.retried,1,'Новый заказ только после остановки старой очереди');
h.states=[];h.refs=[];h.cancels=[];h.waits=[];props.order={id:19,status:'expired',wait_until:null};
h.wait=async()=>({wait_until:queued.wait_until,wait_minutes:20});
await find(render(),'Подождать машину').props.onClick();
assert.deepEqual(h.waits,[19]);assert.ok(find(render(),'Не ждать машину'),'Отмена доступна сразу после wait, не только после poll');
const successNotice='Ждём машину ещё 20 минут.';
assert.ok(all(render()).some(n=>n.props.role==='status'&&text(n)===successNotice),'Успешный ответ показывает новое ожидание');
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
    [{...ordinary,women_only:true},noCar],
    [ambiguous,ended],
    [{...ambiguous,women_only:true},ended],
    [{...ambiguous,wait_until:queued.wait_until},waitingLabel],
  ]){
    const branch=all(renderExpired(order,appText));
    assert.equal(text(branch.find(n=>n.type==='h2')),expected);
    assert.equal(branch.find(n=>n.type==='wait-controls')?.props.order,order);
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
