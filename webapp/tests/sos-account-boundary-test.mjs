// Real SosScreen, controlled component/hooks runtime; no DOM, network, SMS or geolocation service.
import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
const root=fileURLToPath(new URL('../',import.meta.url));
const h=globalThis.__sosBoundary={};
const realNow=Date.now;
Date.now=()=>h.now;
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return{promise,resolve,reject}};
const mocks={
 react:`const h=globalThis.__sosBoundary;
 export function useState(v){const x=h.current,i=x.i++;if(!(i in x.values))x.values[i]=typeof v==='function'?v():v;return[x.values[i],v=>{if(x.live)x.values[i]=typeof v==='function'?v(x.values[i]):v}];}
 export function useRef(v){const x=h.current,i=x.i++;return x.values[i]??={current:v};}
 export function useCallback(fn,deps){const x=h.current,i=x.i++,p=x.values[i];if(!p||deps.some((v,j)=>v!==p.deps[j]))x.values[i]={fn,deps};return x.values[i].fn;}
 export function useEffect(fn,deps){const x=h.current,i=x.i++,p=x.values[i];if(!p||!deps||deps.some((v,j)=>v!==p.deps[j])){x.values[i]={deps};h.effects.push(()=>{x.cleanups[i]?.();x.cleanups[i]=fn()});}}
 export const useMemo=fn=>fn(),useLayoutEffect=useEffect;`,
 'react/jsx-runtime':`export const Fragment='fragment';export const jsx=(type,props,key)=>({type,props,key}),jsxs=jsx;`,
 'react-router-dom':`const h=globalThis.__sosBoundary;
 export const useNavigate=()=> (...args)=>h.nav.push(args),useSearchParams=()=>[new URLSearchParams(h.search)];
 export const useLocation=()=>h.location,useNavigationType=()=>'PUSH';`,
 lang:`export const useLang=()=>({appText:(ru,ba)=>globalThis.__sosBoundary.lang==='ba'?ba:ru,lang:globalThis.__sosBoundary.lang??'ru'});`,
 auth:`export const useAuth=()=>globalThis.__sosBoundary.auth;`,
 client:`export class ApiError extends Error {constructor(status){super('fixture');this.status=status;}} export const getSessionGeneration=()=>globalThis.__sosBoundary.generation;`,
 safety:`export const sendSos=(body,{readBody})=>{const h=globalThis.__sosBoundary,r=h.deferred();h.sends.push({body,readBody,user:h.auth.user.id,...r});return r.promise;};`,
 header:`export const SubHeader=()=>null;`,
 icons:`export const IconPhone=()=>null,IconShield=()=>null,IconCheck=()=>null,IconWarn=()=>null,IconHospital=()=>null,IconHeart=()=>null,IconCar=()=>null,IconPin=()=>null,IconCopy=()=>null;`,
 analytics:`export const track=(...args)=>globalThis.__sosBoundary.tracks.push(args);`,
};
const result=await build({entryPoints:[root+'src/screens/SosScreen.tsx'],bundle:true,write:false,format:'esm',platform:'node',jsx:'automatic',plugins:[{name:'boundary',setup(b){b.onResolve({filter:/.*/},a=>{const p=a.path,k=Object.hasOwn(mocks,p)?p:p.endsWith('/i18n/lang')?'lang':p.endsWith('/auth/AuthProvider')?'auth':p.endsWith('/api/client')?'client':p.endsWith('/api/safety')?'safety':p.endsWith('/ConsentsScreen')?'header':p.endsWith('/components/Icons')?'icons':p.endsWith('/analytics')?'analytics':null;return k?{path:k,namespace:'mock'}:null});b.onLoad({filter:/.*/,namespace:'mock'},a=>({contents:mocks[a.path],loader:'js'}));}}]});
const {default:Screen}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
function render(){
 const seen=new Set();h.effects=[];
 function visit(n,path){if(Array.isArray(n))return n.map((v,i)=>visit(v,path+'.'+i));if(n==null||typeof n!=='object')return n;
 if(typeof n.type==='function'){const id=path+':'+(n.key??'');seen.add(id);let x=h.instances.get(id);if(!x||x.type!==n.type){x={type:n.type,values:[],cleanups:[],live:true};h.instances.set(id,x);}x.i=0;h.current=x;return visit(n.type(n.props),id+'.child');}
 return{...n,props:{...n.props,children:visit(n.props?.children,path+'.children')}};}
 const tree=visit({type:Screen,props:{}},'root');
 for(const [id,x]of h.instances)if(!seen.has(id)){x.live=false;x.cleanups.forEach(fn=>fn?.());h.instances.delete(id);}
 for(const fn of h.effects)fn();return tree;
}
function nodes(tree,predicate){if(Array.isArray(tree))return tree.flatMap(t=>nodes(t,predicate));if(!tree||typeof tree!=='object')return[];return [...(predicate(tree)?[tree]:[]),...nodes(tree.props?.children,predicate)];}
const byClass=(tree,c)=>nodes(tree,n=>n.props?.className?.split(' ').includes(c))[0];
const textarea=tree=>nodes(tree,n=>n.type==='textarea')[0];
const geoButton=tree=>nodes(byClass(tree,'sos-dictate__row'),n=>n.type==='button')[0];
const copyButton=tree=>nodes(tree,n=>n.type==='button'&&JSON.stringify(n.props.children).includes('Скопировать'))[0];
const point=(lat=54,lng=55,timestamp=h.now)=>({coords:{latitude:lat,longitude:lng},timestamp});
function unmount(){for(const x of h.instances?.values()??[]){x.live=false;x.cleanups.forEach(fn=>fn?.());}}
function reset({permissionState}={}){
 h.location={key:'first',state:null};
 unmount();Object.assign(h,{instances:new Map(),effects:[],auth:{isAuthed:true,status:'authed',user:{id:101}},generation:'A',lang:'ru',search:'',nav:[],tracks:[],sends:[],geo:[],deferred,now:1800000000000,timers:new Map(),nextTimer:0,permission:null});
 globalThis.window={setTimeout:(fn,delay)=>{const id=++h.nextTimer;h.timers.set(id,{fn,at:h.now+delay});return id},clearTimeout:id=>h.timers.delete(id)};
 const navigator={geolocation:{getCurrentPosition:(ok,error)=>h.geo.push({ok,error})}};
 if(permissionState!==undefined){h.permission=new EventTarget();h.permission.state=permissionState;navigator.permissions={query:async()=>h.permission};}
 Object.defineProperty(globalThis,'navigator',{configurable:true,value:navigator});render();
}
function advance(ms,{runTimers=true}={}){h.now+=ms;if(runTimers)for(const [id,timer]of [...h.timers])if(timer.at<=h.now){h.timers.delete(id);timer.fn();}}
function changePermission(state){h.permission.state=state;h.permission.dispatchEvent(new Event('change'));}
async function sendWithoutLocation(tree){assert.equal(nodes(tree,n=>n.props?.href==='tel:112').length,1,'112 stays available');const pending=byClass(tree,'btn-danger').props.onClick(),request=h.sends.at(-1);assert.ok(request,'SOS must send without waiting for GPS');request.resolve({});await pending;assert.equal(request.body.lat,undefined,'Unconfirmed location must not be sent');assert.equal(request.body.lng,undefined);}
function loginB(){h.auth={isAuthed:true,status:'authed',user:{id:202}};h.generation='B';return render();}
function enterA(){textarea(render()).props.onChange({target:{value:'Личный текст A'}});nodes(render(),n=>n.type==='button'&&n.key==='medical')[0].props.onClick();h.geo[0].ok(point());return render();}
let total=0,failed=0;
async function test(label,fn){total++;try{reset();await fn();console.log('PASS '+label)}catch(e){failed++;console.error('FAIL '+label+': '+e.message)}finally{unmount();}}
for(const change of ['route','order','account'])await test(`SOS resets the draft and invalidates retained send/retry on ${change} change`,async()=>{
 h.location.state={orderId:51,generation:'A'};
 render();
 textarea(render()).props.onChange({target:{value:'Только для этой поездки'}});
 const send=byClass(render(),'btn-danger').props.onClick;
 const pending=send(),request=h.sends[0];
 if(change==='route')h.location={...h.location,key:'next'};
 if(change==='order')h.location.state={orderId:52,generation:'A'};
 const next=change==='account'?loginB():render();
 assert.equal(textarea(next).props.value,'');
 assert.throws(request.readBody,error=>error.status===409);
 request.resolve({});
 await pending;
 await send();
 assert.equal(h.sends.length,1);
 await sendWithoutLocation(next);
 assert.equal(h.sends[1].body.order_id??null,change==='account'?null:change==='order'?52:51);
});
await test('account B cannot see or send A draft and coordinates',async()=>{enterA();const tree=loginB();assert.equal(textarea(tree)?.props.value,'','B must not inherit A note');const pending=byClass(tree,'btn-danger').props.onClick();const r=h.sends.at(-1);assert.equal(r.user,202);assert.equal(r.body.note,'');assert.equal(r.body.category,'other');assert.equal(r.body.lat,undefined);assert.equal(r.body.lng,undefined);r.resolve({});await pending;});
await test('late A success must not show sent screen or analytics for B',async()=>{enterA();const pending=byClass(render(),'btn-danger').props.onClick();const r=h.sends[0];loginB();r.resolve({});await pending;assert.ok(textarea(render()),'B must retain its own editable form');assert.deepEqual(h.tracks,[],'Old A continuation must not emit B analytics');});
await test('late A location callback must not supply coordinates to B',async()=>{const oldGeo=h.geo[0];loginB();oldGeo.ok(point());const pending=byClass(render(),'btn-danger').props.onClick();const request=h.sends.at(-1);assert.equal(request.body.lat,undefined,'Old GPS must not populate B');assert.equal(request.body.lng,undefined);request.resolve({});await pending;});
await test('same-session rerender preserves draft and ordinary send',async()=>{enterA();const tree=render();assert.equal(textarea(tree).props.value,'Личный текст A');const pending=byClass(tree,'btn-danger').props.onClick();const r=h.sends[0];assert.equal(r.body.category,'medical');assert.equal(r.body.lat,54);r.resolve({});await pending;assert.ok(JSON.stringify(render()).includes('Сигнал отправлен'),'Successful send must show confirmation');assert.equal(h.tracks.length,1);});
await test('merged SOS copies note and coordinates and rejects stale account callback',async()=>{
 const tree=enterA(),writes=[];globalThis.navigator.clipboard={writeText:async text=>writes.push(text)};
 const copy=nodes(tree,n=>n.type==='button'&&JSON.stringify(n.props.children).includes('Скопировать'))[0];assert.ok(copy);
 await copy.props.onClick();assert.deepEqual(writes,['Личный текст A\n54.00000, 55.00000']);
 loginB();await copy.props.onClick();assert.equal(writes.length,1,'Stale A must not copy after B login');
});
for(const lang of ['ru','ba'])for(const location of ['denied','unavailable'])await test(`${lang}: ${location} geolocation never promises transmitted coordinates`,async()=>{
 reset();h.lang=lang;h.search='?booking=73';
 if(location==='unavailable')delete globalThis.navigator.geolocation;
 render();if(location==='denied')h.geo.at(-1).error({code:1});
 const tree=render(),before=JSON.stringify(tree);
 assert.ok(!before.includes('с твоим местом и машиной')&&!before.includes('урыныңды һәм барған машинаңды'),'Missing location must not be promised before sending');
 const pending=byClass(tree,'btn-danger').props.onClick(),request=h.sends.at(-1);
 assert.equal(request.body.lat,undefined);assert.equal(request.body.lng,undefined);assert.equal(request.body.booking_id,73);
 request.resolve({hint_ru:'Сервер принял сигнал',hint_ba:'Сервер сигналды ҡабул итте'});await pending;
 const confirmation=JSON.stringify(byClass(render(),'sos-info--ok'));
 assert.ok(confirmation.includes(lang==='ba'?'Сигнал Юлдашта һаҡланды':'Сигнал сохранён в Юлдаш'));
 assert.ok(!confirmation.includes('координат'),'A successful signal without GPS must not claim coordinates were received');
 assert.ok(confirmation.includes(lang==='ba'?'Сервер сигналды ҡабул итте':'Сервер принял сигнал'),'Authoritative server hint stays visible');
 h.lang='ru';h.search='';
});
for(const outcome of ['denied','unavailable'])await test(`fresh location is removed on retry and ${outcome}, including retained handlers`,async()=>{
 const previous=enterA(),writes=[];globalThis.navigator.clipboard={writeText:async text=>writes.push(text)};
 if(outcome==='unavailable')delete globalThis.navigator.geolocation;
 geoButton(previous).props.onClick();
 const whileRetrying=byClass(render(),'sos-dictate__coords');
 if(outcome==='denied')h.geo.at(-1).error({code:1});
 const afterRetry=byClass(render(),'sos-dictate__coords');await copyButton(previous).props.onClick();
 const pending=byClass(previous,'btn-danger').props.onClick(),request=h.sends.at(-1);request.resolve({});await pending;
 assert.deepEqual({whileRetrying,afterRetry,writes,lat:request.body.lat,lng:request.body.lng},{whileRetrying:undefined,afterRetry:undefined,writes:['Личный текст A'],lat:undefined,lng:undefined},'Retry/rejection must remove old location from UI, clipboard and SOS');
});
await test('location expires from the UI at sixty seconds',async()=>{
 enterA();advance(59999);assert.ok(byClass(render(),'sos-dictate__coords'),'Confirmed fix stays available during its lifetime');
 advance(1);assert.equal(byClass(render(),'sos-dictate__coords'),undefined,'Timer must remove the expired fix');
});
for(const action of ['copy','send'])await test(`${action} rechecks age without a render or timer callback`,async()=>{
 const previous=enterA(),writes=[];globalThis.navigator.clipboard={writeText:async text=>writes.push(text)};
 advance(60000,{runTimers:false});
 if(action==='copy'){await copyButton(previous).props.onClick();assert.deepEqual(writes,['Личный текст A'],'Expired coordinates must not enter the clipboard');}
 else await sendWithoutLocation(previous);
});
await test('late callbacks from an earlier location request cannot replace a new fix',async()=>{
 const old=h.geo[0];old.error({code:2});geoButton(render()).props.onClick();h.geo.at(-1).ok(point(56,57));
 old.ok(point());old.error({code:1});
 assert.ok(JSON.stringify(byClass(render(),'sos-dictate__coords')).includes('56.00000, 57.00000'),'Newest request owns the fix');
 const pending=byClass(render(),'btn-danger').props.onClick(),request=h.sends.at(-1);assert.equal(request.body.lat,56);assert.equal(request.body.lng,57);request.resolve({});await pending;
});
for(const timestamp of ['expired','future','missing'])await test(`${timestamp} provider timestamp is rejected`,async()=>{
 const fix=point(54,55,timestamp==='expired'?h.now-60000:h.now+1);if(timestamp==='missing')delete fix.timestamp;h.geo[0].ok(fix);
 assert.equal(byClass(render(),'sos-dictate__coords'),undefined,'Only a provider fix with a fresh timestamp can be shown');await sendWithoutLocation(render());
});
for(const state of ['denied','prompt'])await test(`permission changes to ${state} clear UI and retained copy/send handlers`,async()=>{
 reset({permissionState:'granted'});await Promise.resolve();const previous=enterA(),writes=[];globalThis.navigator.clipboard={writeText:async text=>writes.push(text)};
 changePermission(state);await copyButton(previous).props.onClick();
 assert.deepEqual(writes,['Личный текст A'],'Revoked permission must clear the clipboard snapshot');
 assert.equal(byClass(render(),'sos-dictate__coords'),undefined,'Permission revocation must clear displayed location');
 await sendWithoutLocation(previous);
});
await test('permission revocation invalidates an in-flight fix; a later granted request works',async()=>{
 reset({permissionState:'granted'});await Promise.resolve();const old=h.geo[0];changePermission('denied');old.ok(point());
 assert.equal(byClass(render(),'sos-dictate__coords'),undefined,'Late fix cannot survive revocation');
 changePermission('granted');geoButton(render()).props.onClick();h.geo.at(-1).ok(point(56,57));
 assert.ok(JSON.stringify(byClass(render(),'sos-dictate__coords')).includes('56.00000, 57.00000'),'Newly permitted request must recover');
});
await test('initial permission prompt can grant the original location request',async()=>{
 reset({permissionState:'prompt'});await Promise.resolve();changePermission('granted');h.geo[0].ok(point());
 assert.ok(JSON.stringify(byClass(render(),'sos-dictate__coords')).includes('54.00000, 55.00000'),'First consent must not require another request');
});
await test('an unsupported Permissions query does not block confirmed Geolocation',async()=>{
 unmount();h.instances=new Map();globalThis.navigator.permissions={query:async()=>{throw new Error('unsupported')}};render();await Promise.resolve();await Promise.resolve();h.geo.at(-1).ok(point());
 assert.ok(JSON.stringify(byClass(render(),'sos-dictate__coords')).includes('54.00000, 55.00000'),'Successful GPS works when Permissions API cannot answer');
});
await test('unmounted form ignores pending location callbacks and removes its expiry timer',async()=>{
 const old=h.geo[0];enterA();unmount();assert.equal(h.timers.size,0,'Unmount must clear its location expiry timer');
 const before=[...h.instances.values()].map(x=>JSON.stringify(x.values));old.ok(point(56,57));old.error({code:1});
 assert.deepEqual([...h.instances.values()].map(x=>JSON.stringify(x.values)),before,'Unmounted callbacks must not mutate refs or state');
});
const copyControl = tree => nodes(tree, node =>
  node.type === 'button' && [node.props.children].flat(Infinity)
    .some(text => ['Скопировать', 'Скопировано', 'Күсереү', 'Күсерелде'].includes(text)),
)[0];
const copyAlert = tree => nodes(byClass(tree, 'sos-dictate'), node => node.props?.role === 'alert')[0];
const copySucceeded = tree => [copyControl(tree)?.props.children].flat(Infinity)
  .some(text => text === 'Скопировано' || text === 'Күсерелде');

for (const [lang, hint] of [
  ['ru', 'Не получилось скопировать. Продиктуй данные с экрана.'],
  ['ba', 'Күсереп булманы. Экрандағы мәғлүмәтте әйт.'],
]) {
  await test(lang + ': unavailable clipboard leaves the note and shows a visible fallback', async () => {
    h.lang = lang;
    const before = enterA();
    await copyControl(before).props.onClick();
    const after = render();
    assert.equal(copyAlert(after)?.props.children, hint);
    assert.equal(textarea(after).props.value, 'Личный текст A');
    assert.ok(byClass(after, 'sos-dictate__coords'));
    assert.equal(nodes(after, node => node.props?.href === 'tel:112').length, 1);
    assert.equal(h.sends.length, 0);
  });
}

await test('clipboard rejection is visible and a successful retry times out', async () => {
  const initial = enterA();
  navigator.clipboard = { writeText: async () => { throw new Error('synthetic denial'); } };
  await copyControl(initial).props.onClick();
  assert.ok(copyAlert(render()));
  const writes = [];
  navigator.clipboard = { writeText: async text => { writes.push(text); } };
  await copyControl(render()).props.onClick();
  assert.deepEqual(writes, ['Личный текст A\n54.00000, 55.00000']);
  assert.equal(copyAlert(render()), undefined);
  assert.equal(copySucceeded(render()), true);
  advance(1999);
  assert.equal(copySucceeded(render()), true);
  advance(1);
  assert.equal(copySucceeded(render()), false);
});

await test('a late success cannot overwrite a newer clipboard error', async () => {
  const initial = enterA();
  const old = deferred();
  navigator.clipboard = { writeText: () => old.promise };
  const pending = copyControl(initial).props.onClick();
  navigator.clipboard = { writeText: async () => { throw new Error('synthetic denial'); } };
  await copyControl(render()).props.onClick();
  old.resolve();
  await pending;
  const after = render();
  assert.equal(copySucceeded(after), false);
  assert.ok(copyAlert(after));
  assert.equal(h.timers.size, 1, 'Only the location expiry timer may remain');
});

await test('changing the note invalidates an outstanding clipboard acknowledgement', async () => {
  const initial = enterA();
  const delayed = deferred();
  navigator.clipboard = { writeText: () => delayed.promise };
  const pending = copyControl(initial).props.onClick();
  textarea(render()).props.onChange({ target: { value: 'Новый учебный текст' } });
  delayed.resolve();
  await pending;
  const after = render();
  assert.equal(copySucceeded(after), false);
  assert.equal(copyAlert(after), undefined);
  assert.equal(textarea(after).props.value, 'Новый учебный текст');
  assert.equal(h.timers.size, 1, 'Only the location expiry timer may remain');
});

await test('permission revocation cancels an outstanding clipboard acknowledgement', async () => {
  reset({ permissionState: 'granted' });
  await Promise.resolve();
  const initial = enterA();
  const delayed = deferred();
  navigator.clipboard = { writeText: () => delayed.promise };
  const pending = copyControl(initial).props.onClick();
  changePermission('denied');
  delayed.resolve();
  await pending;
  const after = render();
  assert.equal(copySucceeded(after), false);
  assert.equal(byClass(after, 'sos-dictate__coords'), undefined);
  assert.equal(h.timers.size, 0);
});

await test('unmount clears an armed clipboard feedback timer', async () => {
  const initial = enterA();
  navigator.clipboard = { writeText: async () => {} };
  await copyControl(initial).props.onClick();
  assert.equal(copySucceeded(render()), true);
  assert.equal(h.timers.size, 2);
  unmount();
  assert.equal(h.timers.size, 0);
});

await test('an in-flight clipboard result from A cannot update B', async () => {
  const initial = enterA();
  const delayed = deferred();
  navigator.clipboard = { writeText: () => delayed.promise };
  const pending = copyControl(initial).props.onClick();
  loginB();
  textarea(render()).props.onChange({ target: { value: 'Учебный текст B' } });
  delayed.reject(new Error('synthetic denial'));
  await pending;
  const after = render();
  assert.equal(copyAlert(after), undefined);
  assert.equal(copySucceeded(after), false);
  assert.equal(textarea(after).props.value, 'Учебный текст B');
  assert.equal(h.timers.size, 0);
});


await test('location expiry before the clipboard resolves suppresses success', async () => {
  const initial = enterA();
  const delayed = deferred();
  navigator.clipboard = { writeText: () => delayed.promise };
  advance(59999, { runTimers: false });
  const pending = copyControl(initial).props.onClick();
  advance(1, { runTimers: false });
  delayed.resolve();
  await pending;
  const after = render();
  assert.equal(byClass(after, 'sos-dictate__coords'), undefined);
  assert.equal(copySucceeded(after), false);
  assert.equal(copyAlert(after), undefined);
});

await test('a rendered success becomes inactive when copied coordinates expire', async () => {
  const initial = enterA();
  navigator.clipboard = { writeText: async () => {} };
  advance(59999, { runTimers: false });
  await copyControl(initial).props.onClick();
  assert.equal(copySucceeded(render()), true);
  advance(1, { runTimers: false });
  const after = render();
  assert.equal(byClass(after, 'sos-dictate__coords'), undefined);
  assert.equal(copySucceeded(after), false);
});

await test('a retired note callback cannot copy old content even after A → B → A', async () => {
  const old = copyControl(enterA()).props.onClick;
  textarea(render()).props.onChange({ target: { value: 'Второй учебный текст' } });
  textarea(render()).props.onChange({ target: { value: 'Личный текст A' } });
  const writes = [];
  navigator.clipboard = { writeText: async value => { writes.push(value); } };
  await old();
  assert.deepEqual(writes, []);
  await copyControl(render()).props.onClick();
  assert.deepEqual(writes, ['Личный текст A\n54.00000, 55.00000']);
});

await test('a retired location callback cannot copy a newly acquired location that the click did not see', async () => {
  const initial = enterA();
  const old = copyControl(initial).props.onClick;
  geoButton(initial).props.onClick();
  h.geo.at(-1).ok(point(56, 57));
  const writes = [];
  navigator.clipboard = { writeText: async value => { writes.push(value); } };
  await old();
  assert.deepEqual(writes, []);
  await copyControl(render()).props.onClick();
  assert.deepEqual(writes, ['Личный текст A\n56.00000, 57.00000']);
});

await test('the earlier success timer cannot clear a newer success', async () => {
  const initial = enterA();
  navigator.clipboard = { writeText: async () => {} };
  await copyControl(initial).props.onClick();
  const early = [...h.timers.values()].find(timer => timer.at === h.now + 2_000);
  assert.ok(early);
  advance(1_000);
  await copyControl(render()).props.onClick();
  assert.equal(h.timers.size, 2, 'Only latest clipboard feedback timer and location expiry remain');
  early.fn();
  assert.equal(copySucceeded(render()), true);
  advance(1_999);
  assert.equal(copySucceeded(render()), true);
  advance(1);
  assert.equal(copySucceeded(render()), false);
});

for (const geoFailsFirst of [true, false]) {
  const order = geoFailsFirst ? 'before' : 'after';
  await test(`location failure ${order} clipboard rejection keeps the note fallback`, async () => {
    const note = 'Учебная заметка без координат';
    textarea(render()).props.onChange({ target: { value: note } });
    const clipboard = deferred();
    const writes = [];
    navigator.clipboard = { writeText: value => {
      writes.push(value);
      return clipboard.promise;
    } };
    const pending = copyControl(render()).props.onClick();

    if (geoFailsFirst) h.geo[0].error({ code: 2 });
    clipboard.reject(new Error('synthetic denial'));
    await pending;
    if (!geoFailsFirst) {
      assert.ok(copyAlert(render()), 'The clipboard rejection must already be visible');
      h.geo[0].error({ code: 2 });
    }

    const after = render();
    assert.deepEqual(writes, [note]);
    assert.equal(textarea(after).props.value, note);
    assert.equal(byClass(after, 'sos-dictate__coords'), undefined);
    assert.ok(copyAlert(after), 'The unchanged note keeps its clipboard fallback');
    assert.equal(h.sends.length, 0);
  });
}

await test('a guest can copy only the current note without GPS or SOS dispatch', async () => {
  h.auth = { isAuthed: false, status: 'guest', user: null };
  render();
  textarea(render()).props.onChange({ target: { value: 'Учебная заметка без координат' } });
  const writes = [];
  navigator.clipboard = { writeText: async value => { writes.push(value); } };
  await copyControl(render()).props.onClick();
  assert.deepEqual(writes, ['Учебная заметка без координат']);
  assert.equal(copySucceeded(render()), true);
  assert.equal(h.sends.length, 0);
});

Date.now=realNow;
console.log(`SOS account boundary: ${total-failed} passed, ${failed} failed`);if(failed)process.exitCode=1;
