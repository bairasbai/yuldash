// Execute the unchanged production component with controlled API/GPS and hooks.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
import {load} from './fake-react.mjs';
const {isPassengerOrderSnapshot}=await load('export {isPassengerOrderSnapshot} from "./src/api/instant";',[
  [/\/client$/,'export const apiGet=()=>null, apiPost=()=>null, apiCommand=()=>null, getAccountSession=()=>null, isAccountSession=()=>false;'],
]);
async function loadTaxiScreen(file){
const entry=fileURLToPath(new URL('../src/screens/'+file,import.meta.url));
const source=await readFile(entry,'utf8'), mocks={};
for(const [,clause,path] of source.matchAll(/import\s+([\s\S]*?)\s+from\s+"([^"]+)";/g)){
 const names=(clause.match(/\{([\s\S]*?)\}/)?.[1]??'').split(',').map(x=>x.trim()).filter(x=>x&&!x.startsWith('type '));
 mocks[path]='export default function Stub(){return null;}\n'+names.map(n=>`export const ${n}=()=>null;`).join('\n');
}
mocks.react=`const h=()=>globalThis.__taxiBoot;
export const useState=initial=>{const s=h(),i=s.cursor++;if(!(i in s.slots))s.slots[i]=typeof initial==='function'?initial():initial;return[s.slots[i],v=>{s.slots[i]=typeof v==='function'?v(s.slots[i]):v;s.dirty=true;}];};
export const useRef=v=>{const s=h(),i=s.cursor++;return s.slots[i]??={current:v};};
const same=(a,b)=>a&&b&&a.length===b.length&&a.every((v,i)=>Object.is(v,b[i]));
export const useId=()=> 'fixture-id';
export const useMemo=(fn,deps)=>{const s=h(),i=s.cursor++,old=s.slots[i];if(!old||!same(old.deps,deps))s.slots[i]={value:fn(),deps};return s.slots[i].value;};
export const useCallback=(fn,deps)=>{const s=h(),i=s.cursor++,old=s.slots[i];if(!old||!same(old.deps,deps))s.slots[i]={fn,deps};return s.slots[i].fn;};
export const useEffect=(fn,deps)=>{const s=h(),i=s.cursor++,old=s.slots[i];if(!old||!same(old.deps,deps)){s.effects.push(()=>{old?.cleanup?.();s.slots[i]={deps,cleanup:fn()};});}};
export const useLayoutEffect=useEffect;`;
mocks['react/jsx-runtime']=`export const Fragment='fragment';export const jsx=(type,props)=>({type,props});export const jsxs=jsx;`;
mocks['../i18n/lang']=`export const useLang=()=>({lang:'ru',appText:globalThis.__taxiBoot.appText});`;
mocks['../features']=`export const useFeatures=()=>({taxi:globalThis.__taxiBoot.taxi!==false,ready:true});`;
mocks['react-router-dom']=`export const useNavigate=()=>(path,opts)=>globalThis.__taxiBoot.nav.push([path,opts?.state??null]);
export const useLocation=()=>({state:globalThis.__taxiBoot.route});`;
mocks['../api/client']=`export const getSessionGeneration=()=>globalThis.__taxiBoot.generation;
export const getAccountSession=()=>({userId:globalThis.__taxiBoot.userId??7,generation:getSessionGeneration()});
export const isAccountSession=owner=>owner.generation===getSessionGeneration()&&owner.userId===getAccountSession().userId;
export class ApiError extends Error{constructor(status,message){super(message);this.status=status;}}`;
delete mocks['../utils/sosLink'];
delete mocks['../utils/driverActiveOrder'];
delete mocks['../utils/privacy'];
delete mocks['../utils/taxiRequest'];
delete mocks['../utils/taxiPoints'];
delete mocks['../utils/serverTime'];
delete mocks['../utils/taxiCancellation'];
delete mocks['../components/TaxiBoardingDispute'];
delete mocks['../components/TaxiEarlyExit'];
mocks['../api/instant']+="\nexport const openBoardingDispute=(...args)=>globalThis.__taxiBoot.openBoarding(...args);";
mocks['../api/instant']+="\nexport function changeTaxiEarlyExit() { throw new Error('Unexpected early exit'); }";
mocks['../api/instant']=mocks['../api/instant'].replace('export const isUnlocked=()=>null;',
  "export const isUnlocked=status=>['accepted','arriving','onboard'].includes(status);");
mocks['../components/usePassengerCancellation']='export const usePassengerCancellation=()=>({});';
if(file==='InstantDriverTripScreen.tsx'){
  mocks['../api/driver']='export const fetchDriverStatus=async()=>({online:!!globalThis.__taxiBoot.online}),setDriverOnline=()=>null;';
  mocks['../api/instant']+="\nimport {ApiError} from '../api/client';";
  mocks['../api/instant']+="\nexport const isPassengerOrderSnapshot=(...args)=>globalThis.__taxiBoot.isPassengerOrderSnapshot(...args);";
  const responses={fetchTaxiDriverAssignment:'globalThis.__taxiBoot.assignment ? globalThis.__taxiBoot.assignment() : 51',fetchTaxiApplication:'null',
    fetchInstantOrder:'globalThis.__taxiBoot.detail ? globalThis.__taxiBoot.detail(ApiError,...args) : globalThis.__taxiBoot.order',
    cancelInstantOrder:'globalThis.__taxiBoot.cancel(...args)',
    fetchDriverOffer:'globalThis.__taxiBoot.offer()',fetchDemand:'({zones:[]})',
    fetchPretrip:'null',fetchWorkday:'null',fetchWorkZone:'null'};
  for(const [name,value] of Object.entries(responses)){
    mocks['../api/instant']=mocks['../api/instant'].replace(`export const ${name}=()=>null;`,`export const ${name}=async(...args)=>${value};`);
  }
}else{
mocks['../api/instant']+=`
export const fetchMyOrders=(...args)=>{const h=globalThis.__taxiBoot;h.orderCalls++;h.activeFirst=args[2];h.signal=args[1];return h.orders();};
export const fetchTaxiAvailability=()=>{const h=globalThis.__taxiBoot;h.availabilityCalls++;return h.availability();};`;
// Replace the placeholder exports for controlled APIs, leaving other imports as fixtures.
mocks['../api/instant']=mocks['../api/instant'].replace('export const fetchMyOrders=()=>null;','').replace('export const fetchTaxiAvailability=()=>null;','').replace('export const ACTIVE_PASSENGER_STATUSES=()=>null;',`export const ACTIVE_PASSENGER_STATUSES=['searching','accepted','arriving','onboard'];`);
mocks['../api/instant']=mocks['../api/instant'].replace('export const fetchInstantOrder=()=>null;', `export const fetchInstantOrder=(id,signal,generation)=>{
  const h=globalThis.__taxiBoot;
  h.reads.push([id,generation,signal]);
  return h.pending.promise;
};`);
mocks['../api/instant']=mocks['../api/instant'].replace('export const isPassengerOrderSnapshot=()=>null;',
  'export const isPassengerOrderSnapshot=(...args)=>globalThis.__taxiBoot.isPassengerOrderSnapshot(...args);');
mocks['../api/discovery']=`export const reverseGeocode=()=>globalThis.__taxiBoot.address.promise;export const geocode=()=>null;`;
}
const result=await build({entryPoints:[entry],bundle:true,write:false,platform:'node',format:'esm',jsx:'automatic',plugins:[{name:'taxi-fixtures',setup(b){b.onResolve({filter:/.*/},a=>a.path in mocks?{path:a.path,namespace:'fixture'}:undefined);b.onLoad({filter:/.*/,namespace:'fixture'},a=>({contents:mocks[a.path],loader:'js'}));}}]});
return (await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'))).default;
}
const Passenger=await loadTaxiScreen('InstantOrderScreen.tsx');
const Driver=await loadTaxiScreen('InstantDriverTripScreen.tsx');
function deferred(){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return{promise,resolve,reject};}
function nodes(n){return !n||typeof n!=='object'?[]:[n,...[n.props?.children].flat(Infinity).flatMap(nodes)];}
function screen(h,name){return nodes(h.tree).find(n=>typeof n.type==='function'&&n.type.name===name);}
function text(n){return typeof n==='string'?n:!n||typeof n!=='object'?'':[n.props?.children].flat(Infinity).map(text).join(' ');}
async function settle(h,Screen=Passenger){for(let i=0;i<25;i++){if(h.dirty){h.dirty=false;h.cursor=0;h.effects=[];h.tree=Screen();for(const effect of h.effects)effect();}await Promise.resolve();}assert.equal(h.dirty,false);}
let total=0,failed=0;
async function check(name,fn){total++;const h=globalThis.__taxiBoot={slots:[],cursor:0,effects:[],dirty:true,appText:ru=>ru,address:deferred(),orderCalls:0,availabilityCalls:0,orders:async()=>[],availability:async()=>({enabled:true}),gps:null};
 h.generation='owner';h.nav=[];h.reads=[];h.isPassengerOrderSnapshot=isPassengerOrderSnapshot;
 globalThis.localStorage={getItem:()=>null};
 Object.defineProperty(globalThis,'navigator',{configurable:true,value:{geolocation:{getCurrentPosition:(yes,no)=>{h.gps={yes,no};}}}});globalThis.window={setInterval:()=>1,clearInterval:()=>{}};
 try{await fn(h);console.log('PASS '+name);}catch(e){failed++;console.error('FAIL '+name+'\n'+e.stack);}
 finally{for(const slot of h.slots)slot?.cleanup?.();}}
async function start(h,geo=false){
  await settle(h);
  const gps=h.gps;
  h.gps=null;
  if(gps){
    if(geo)gps.yes({coords:{latitude:54,longitude:55}});
    else gps.no();
  }
  await settle(h);
}
function safetyButton(trip){
  const tree=trip.type(trip.props);
  const sheet=nodes(tree).find(n=>n.props?.overlay);
  const button=nodes(sheet?.props.overlay??tree).find(n=>
    n.props?.label==='Экстренная помощь'||n.props?.className==='ttrip-sos'||n.props?.onSafety);
  return button.props.onSafety??button.props.onClick;
}
for(const [role,status] of [['passenger','accepted'],['passenger','arriving'],['passenger','onboard'],['driver','accepted'],['driver','arriving'],['driver','onboard']]){
  await check(`SOS from ${role} ${status} uses only the active trip in the original session`,async h=>{
    h.order={id:51,status,role,driver_id:7,passenger_name:'',from_text:'',to_text:'',driver_gross_kop:1};
    h.orders=async()=>[h.order];
    const driver=role==='driver';
    if(driver)await settle(h,Driver);else await start(h);
    const trip=screen(h,driver?'DriverTrip':'TrackingView');
    const sos=safetyButton(trip);
    sos();
    assert.deepEqual(h.nav.pop(),['/sos',{orderId:51,generation:'owner'}]);
    h.generation='other';
    sos();
    assert.deepEqual(h.nav,[]);
    h.generation='owner';
    if(driver){
      globalThis.localStorage={getItem:()=>null};
      trip.props.onReturnToLine();
    }else{
      trip.props.onClosed({...h.order,status:'done'});
      await settle(h);
    }
    sos();
    assert.deepEqual(h.nav,[]);
  });
}
const driverOrder={id:51,role:'driver',driver_id:7,status:'accepted',from_text:'A',to_text:'B'};
const released={id:51,role:'driver',status:'cancelled',driver_released:true,from_text:'',to_text:''};
async function enterDriver(h){
  h.order=driverOrder;
  h.stored='51';
  const key='yuldash.taxi.activeOrder';
  globalThis.localStorage={getItem:k=>k===key?h.stored:null,removeItem:k=>{if(k===key)h.stored=null;}};
  window.setInterval=(fn,ms)=>{if(ms===3000)h.poll=fn;return 1;};
  await settle(h,Driver);
  assert.equal(h.stored,'51');
  return ()=>screen(h,'DriverTrip')?.props;
}
await check('released driver returns to line without rendering the private trip',async h=>{
  h.online=true;
  navigator.geolocation=null;
  let offers=0;
  h.offer=()=>{offers++;return {offer:null};};
  const trip=await enterDriver(h);
  assert.equal(offers,0);
  h.cancel=(...args)=>{h.sent=args;return released;};
  trip().onCancel();
  await settle(h,Driver);
  assert.equal(trip(),undefined);
  assert.ok(nodes(h.tree).some(n=>typeof n.props?.onGoOffline==='function'));
  assert.equal(offers,1);
  assert.equal(h.stored,null);
  assert.deepEqual(h.sent.slice(0,3),[51,'driver_cancel','owner']);
  assert.ok(h.sent[3] instanceof AbortSignal);
});
for(const next of [null,51,52]){
  await check('lost driver cancellation verifies current assignment: '+next,async h=>{
    const trip=await enterDriver(h);
    let posts=0,reads=0;
    h.cancel=()=>{posts++;throw Error('lost');};
    h.assignment=()=>{reads++;return next;};
    h.detail=(ApiError,id)=>{
      if(next===null)throw new ApiError(403,'No longer assigned');
      return {...driverOrder,id};
    };
    const cancel=trip().onCancel;
    cancel();cancel();
    await settle(h,Driver);
    assert.equal(posts,1);
    assert.ok(reads>=1);
    assert.equal(trip()?.order.id,next??undefined);
    assert.equal(h.stored,next===51?'51':null);
  });
}
for(const status of [403,404]){
  await check('late driver release after a lost POST and an active first read: '+status,async h=>{
    h.online=true;
    navigator.geolocation=null;
    h.offer=()=>({offer:null});
    const trip=await enterDriver(h);
    let posts=0,reads=0;
    h.cancel=()=>{posts++;throw Error('lost');};
    h.assignment=()=>++reads===1?51:null;
    trip().onCancel();
    await settle(h,Driver);
    assert.equal(trip().order.id,51);
    assert.equal(h.stored,'51');
    assert.equal(reads,1);
    h.detail=ApiError=>{throw new ApiError(status,'released');};
    h.poll();
    await settle(h,Driver);
    assert.equal(trip(),undefined);
    assert.ok(nodes(h.tree).some(n=>typeof n.props?.onGoOffline==='function'));
    assert.equal(h.stored,null);
    assert.deepEqual([posts,reads],[1,2]);
  });
}
await check('driver poll: 503 or unconfirmed 403 keeps the trip, a new assignment restores its own details',async h=>{
  const trip=await enterDriver(h);
  let status=503,reads=0;
  h.assignment=()=>{reads++;throw Error('offline');};
  h.detail=(ApiError,id)=>{
    if(id===52)return {...driverOrder,id};
    throw new ApiError(status,'unavailable');
  };
  h.poll();
  await settle(h,Driver);
  assert.equal(reads,0);
  status=403;
  h.poll();
  await settle(h,Driver);
  assert.equal(reads,1);
  assert.equal(trip().order.id,51);
  assert.equal(h.stored,'51');
  h.assignment=()=>52;
  h.poll();
  await settle(h,Driver);
  assert.equal(trip()?.order.id,52);
});
await check('403 and empty assignment still require details: retain on 503 and show a confirmed no-show',async h=>{
  const trip=await enterDriver(h);
  let reads=0;
  h.assignment=()=>null;
  h.detail=ApiError=>{
    if(++reads===1)throw new ApiError(403,'unavailable');
    if(reads===2)throw new ApiError(503,'offline');
    return {...driverOrder,status:'cancelled',no_show:true};
  };
  h.poll();
  await settle(h,Driver);
  assert.equal(reads,2);
  assert.equal(trip().order.id,51);
  assert.equal(h.stored,'51');
  h.poll();
  await settle(h,Driver);
  assert.equal(trip()?.order.no_show,true);
  assert.equal(h.stored,null);
});
await check('stale 403 cannot invalidate a newer driver poll',async h=>{
  const trip=await enterDriver(h);
  const late=deferred();
  let reads=0;
  h.assignment=()=>{reads++;return null;};
  h.detail=async ApiError=>{await late.promise;throw new ApiError(403,'old');};
  h.poll();
  h.detail=()=>({...driverOrder,passenger_name:'new'});
  h.poll();
  await settle(h,Driver);
  late.resolve();
  await settle(h,Driver);
  assert.equal(reads,0);
  assert.equal(trip().order.passenger_name,'new');
  assert.equal(h.stored,'51');
});
for(const change of [{generation:'other'},{userId:8}]){
  await check('late 403 assignment cannot release after '+JSON.stringify(change),async h=>{
    const trip=await enterDriver(h);
    const late=deferred();
    let reads=0;
    h.assignment=()=>{reads++;return late.promise;};
    h.detail=ApiError=>{throw new ApiError(403,'released');};
    h.poll();
    await settle(h,Driver);
    assert.equal(reads,1);
    Object.assign(h,change);
    late.resolve(null);
    await settle(h,Driver);
    assert.equal(trip().order.id,51);
    assert.equal(h.stored,'51');
  });
}
await check('lost cancellation and failed read resume through polling; 403 alone cannot release',async h=>{
  const trip=await enterDriver(h);
  let posts=0;
  h.cancel=()=>{posts++;throw Error('lost');};
  h.assignment=()=>{throw Error('offline');};
  h.detail=ApiError=>{throw new ApiError(403,'Unavailable');};
  trip().onCancel();
  await settle(h,Driver);
  assert.equal(trip().order.id,51);
  h.assignment=()=>51;
  h.poll();
  await settle(h,Driver);
  assert.equal(h.stored,'51');
  assert.equal(trip().order.id,51);
  h.assignment=()=>null;
  h.poll();
  await settle(h,Driver);
  assert.equal(trip(),undefined);
  assert.equal(h.stored,null);
  assert.equal(posts,1);
});
await check('retry after unknown no-show reads own final result without resubmission',async h=>{
  const trip=await enterDriver(h);
  let posts=0;
  h.cancel=()=>{posts++;throw Error('lost');};
  h.assignment=()=>{throw Error('offline');};
  trip().onNoShow();
  await settle(h,Driver);
  assert.equal(h.stored,'51');
  h.assignment=()=>null;
  h.detail=()=>({...driverOrder,status:'cancelled',no_show:true});
  trip().onNoShow();
  await settle(h,Driver);
  assert.equal(posts,1);
  assert.equal(trip().order.no_show,true);
  assert.equal(h.stored,null);
});
await check('wrong id, role or coordinates cannot release current driver',async h=>{
  const trip=await enterDriver(h);
  for(const wrong of [{...released,id:52},{...released,role:'passenger'},
    {...driverOrder,status:'cancelled',from_lat:54,from_lng:null}]){
    h.cancel=()=>wrong;
    trip().onCancel();
    await settle(h,Driver);
    assert.equal(trip().order.status,'accepted');
    assert.equal(h.stored,'51');
  }
});
await check('null details after lost response are not proof of release',async h=>{
  const trip=await enterDriver(h);
  h.cancel=()=>{throw Error('lost');};
  h.assignment=()=>null;
  h.detail=()=>null;
  trip().onCancel();
  await settle(h,Driver);
  assert.equal(h.stored,'51');
  assert.equal(trip()?.order.id,51);
});
await check('late cancellation never clears a newer order in storage',async h=>{
  const trip=await enterDriver(h);
  const late=deferred();
  h.cancel=()=>late.promise;
  trip().onCancel();
  h.stored='52';
  late.resolve(released);
  await settle(h,Driver);
  assert.equal(h.stored,'52');
});
await check('stale GET cannot revive a trip after no-show',async h=>{
  const trip=await enterDriver(h);
  const late=deferred();
  h.detail=()=>late.promise;
  trip().onRefresh();
  h.cancel=()=>({...driverOrder,status:'cancelled',no_show:true});
  trip().onNoShow();
  await settle(h,Driver);
  late.resolve(driverOrder);
  await settle(h,Driver);
  assert.equal(trip()?.order.status,'cancelled');
});
await check('late cancellation after session change cannot clear storage or replace trip',async h=>{
  const trip=await enterDriver(h);
  const late=deferred();
  h.cancel=()=>late.promise;
  trip().onCancel();
  h.generation='other';
  late.resolve(released);
  await settle(h,Driver);
  assert.equal(h.stored,'51');
  assert.equal(trip().order.status,'accepted');
});
const route={scheduledOrderId:21,generation:'owner'};
const reservation={id:21,role:'passenger',passenger_id:7,status:'expired',scheduled_at:'2026-12-20T05:00:00Z',wait_until:null};
for(const status of ['expired','cancelled','done','accepted']){
  await check('selected scheduled result outside mine opens '+status,async h=>{
    h.route=route;h.pending=deferred();
    await start(h);
    assert.equal(h.reads.length,1);
    assert.deepEqual(h.reads[0].slice(0,2),[21,'owner']);
    assert.ok(h.reads[0][2] instanceof AbortSignal);
    const result={...reservation,status};
    h.pending.resolve(result);
    await settle(h);
    assert.deepEqual(screen(h,'TrackingView')?.props.order,result);
    assert.equal(h.availabilityCalls,0);
  });
}
for(const live of [{...reservation,id:42,status:'accepted'},{...reservation,id:43,wait_until:'2099-01-01T00:00:00Z'}]){
  await check('current trip or queue wins over previous scheduled result '+live.id,async h=>{
    h.route=route;h.orders=async()=>[reservation,live];
    await start(h);
    assert.deepEqual(screen(h,'TrackingView')?.props.order,live);
    assert.equal(h.reads.length,0);
  });
}
for(const wrong of [{id:12},{passenger_id:9},{role:'driver'},{scheduled_at:'bad'},{status:'scheduled'},{from_lat:54,from_lng:null}]){
  await check('wrong scheduled result cannot open a new order: '+JSON.stringify(wrong),async h=>{
    h.route=route;h.pending=deferred();h.pending.resolve({...reservation,...wrong});
    await start(h);
    assert.match(text(h.tree),/Не получилось/);
    assert.equal(screen(h,'TrackingView'),undefined);
    assert.equal(screen(h,'ComposeView'),undefined);
  });
}
for(const changed of [{generation:'other'},{userId:9}]){
  await check('late scheduled result ignored after account switch '+JSON.stringify(changed),async h=>{
    h.route=route;h.pending=deferred();
    await start(h);
    assert.equal(h.reads.length,1);
    Object.assign(h,changed);
    h.pending.resolve(reservation);
    await settle(h);
    assert.equal(screen(h,'TrackingView'),undefined);
    assert.equal(screen(h,'ComposeView'),undefined);
  });
}
await check('old account link does not request its scheduled order',async h=>{
  h.route={...route,generation:'previous'};
  await start(h);
  assert.deepEqual(h.reads,[]);
});
await check('retry after scheduled read error first restores the live trip',async h=>{
  h.route=route;h.pending=deferred();
  await start(h);
  h.pending.reject(Error('offline'));
  await settle(h);
  assert.equal(screen(h,'ComposeView'),undefined);
  const live={...reservation,id:52,status:'accepted'};
  h.orders=async()=>[live];
  nodes(h.tree).find(n=>n.type==='button'&&text(n)==='Повторить').props.onClick();
  await settle(h);
  assert.equal(h.gps,null);
  assert.equal(h.reads.length,1);
  assert.deepEqual(screen(h,'TrackingView')?.props.order,live);
});
await check('older scheduled read cannot replace a later active trip',async h=>{
  h.route=route;h.pending=deferred();
  await start(h);
  const live={...reservation,id:52,status:'accepted'};
  h.orders=async()=>[live];
  h.route={...route,scheduledOrderId:53};
  h.dirty=true;
  await start(h);
  assert.equal(h.reads[0][2].aborted,true);
  h.pending.resolve(reservation);
  await settle(h);
  assert.deepEqual(screen(h,'TrackingView')?.props.order,live);
});
await check('restoring the passenger trip after an account switch cannot bind it to the new session',async h=>{
  const held=deferred();
  h.orders=()=>held.promise;
  await settle(h);
  h.generation='other';
  held.resolve([{id:51,status:'accepted',role:'passenger'}]);
  await settle(h);
  assert.equal(screen(h,'TrackingView'),undefined,'previous account trip must never mount');
  assert.deepEqual(h.nav,[]);
});
await check('current trip can open generic SOS when an older response omits the role',async h=>{
  h.orders=async()=>[{id:51,status:'onboard'}];
  await start(h);
  safetyButton(screen(h,'TrackingView'))();
  assert.deepEqual(h.nav,[['/sos',null]]);
});
await check('orders outage does not offer a duplicate new order',async h=>{h.orders=async()=>{throw Error('offline');};await start(h);assert.equal(screen(h,'ComposeView'),undefined);assert.match(text(h.tree),/Не получилось/);assert.equal(h.availabilityCalls,0);});
await check('availability outage is a retryable error, not a closed city',async h=>{h.availability=async()=>{throw Error('offline');};await start(h);assert.doesNotMatch(text(h.tree),/Такси скоро/);assert.match(text(h.tree),/Не получилось/);});
await check('retry restores the existing trip instead of creating another',async h=>{h.orders=async()=>{throw Error('offline');};await start(h);h.orders=async()=>[{id:42,status:'accepted'}];const retry=nodes(h.tree).find(n=>n.type==='button'&&text(n)==='Повторить');assert.ok(retry);retry.props.onClick();await settle(h);assert.equal(h.gps,null);assert.equal(screen(h,'TrackingView')?.props.order.id,42);assert.equal(h.availabilityCalls,0);});
await check('an active order is restored without waiting for geolocation or availability',async h=>{
  h.orders=async()=>[{id:42,status:'onboard'}];
  await settle(h);
  assert.equal(h.gps,null,'active trip must not wait for browser permission');
  assert.equal(h.activeFirst,true);
  assert.equal(screen(h,'TrackingView')?.props.order.id,42);
  assert.equal(h.availabilityCalls,0);
});
await check('the next order offers an automatic pickup only while there is no manual address',async h=>{
  const trip={id:42,role:'passenger',status:'onboard'};
  h.orders=async()=>[trip];
  await settle(h);
  assert.equal(h.gps,null);
  screen(h,'TrackingView').props.onClosed({...trip,status:'done'});
  await settle(h);
  screen(h,'TrackingView').props.onNewOrder();
  await settle(h);
  const form=screen(h,'ComposeView');
  assert.ok(form);
  assert.ok(h.gps);
  form.props.onPickupInteraction();
  h.gps.yes({coords:{latitude:54,longitude:55}});
  await settle(h);
  assert.equal(screen(h,'ComposeView').props.from,null,'late GPS must not close the pickup input');
  const manual={lat:54.8,lng:56,text:'Выбранный адрес'};
  form.props.setFrom(manual);
  await settle(h);
  assert.deepEqual(screen(h,'ComposeView').props.from,manual);
});
await check('silent mine permits retry and late empty result cannot replace the recovered trip',async h=>{
  const held=deferred(), timers=new Set();
  const original=[globalThis.setTimeout,globalThis.clearTimeout];
  globalThis.setTimeout=fn=>{timers.add(fn);return fn;};
  globalThis.clearTimeout=fn=>timers.delete(fn);
  try {
    h.orders=()=>held.promise;
    await start(h);
    const signal=h.signal;
    assert.equal(timers.size,1);
    [...timers][0]();
    await settle(h);
    assert.equal(signal.aborted,true);
    assert.equal(screen(h,'ComposeView'),undefined);
    const trip={id:91,role:'passenger',status:'onboard',from_lat:54,from_lng:55};
    h.orders=async()=>[trip];
    nodes(h.tree).find(n=>n.type==='button'&&text(n)==='Повторить').props.onClick();
    await settle(h);
    assert.equal(h.gps,null);
    held.resolve([]);await settle(h);
    assert.deepEqual(screen(h,'TrackingView').props.order,trip);
    assert.equal(h.availabilityCalls,0);
    assert.equal(timers.size,0);
  } finally { [globalThis.setTimeout,globalThis.clearTimeout]=original; }
});

await check('incomplete coordinates cannot replace a known passenger trip',async h=>{
  const trip={id:91,role:'passenger',status:'arriving',from_lat:54,from_lng:55};
  h.orders=async()=>[trip];await start(h);
  h.pending=deferred();
  screen(h,'TrackingView').props.onRefresh();
  h.pending.resolve({...trip,status:'onboard',from_lng:null});await settle(h);
  assert.deepEqual(screen(h,'TrackingView').props.order,trip);
});

await check('passenger rejects an older onboard snapshot after restoration to pickup',async h=>{
  const trip={id:91,role:'passenger',status:'arriving',boarding_revision:3,from_lat:54,from_lng:55};
  h.orders=async()=>[trip];await start(h);
  h.pending=deferred();
  const refresh=screen(h,'TrackingView').props.onRefresh();
  h.pending.resolve({...trip,status:'onboard',boarding_revision:2,boarding_dispute_id:45});
  assert.equal(await refresh,false);
  await settle(h);
  assert.deepEqual(screen(h,'TrackingView').props.order,trip);
});

await check('driver rejects an older GET even when it was requested after restoration to pickup',async h=>{
  const trip=await enterDriver(h);
  const restored={...driverOrder,status:'arriving',boarding_revision:3};
  h.detail=()=>restored;
  h.poll();
  await settle(h,Driver);
  h.detail=()=>({...restored,status:'onboard',boarding_revision:2,boarding_dispute_id:45});
  h.poll();
  await settle(h,Driver);
  assert.deepEqual(trip().order,restored);
});

await check('passenger cold restore places an open boarding dispute only in the sheet header',async h=>{
  const trip={id:91,role:'passenger',status:'onboard',boarding_revision:1,boarding_dispute_id:45,from_lat:54,from_lng:55};
  h.orders=async()=>[trip];await start(h);
  const tracking=screen(h,'TrackingView');
  const sheet=nodes(tracking.type(tracking.props)).find(node=>node.props?.header);
  assert.equal(sheet.props.header.props.disputeId,45);
  assert.equal([...nodes(sheet.props.body),...nodes(sheet.props.extra)].some(node=>node.props?.disputeId===45),false);
});

await check('passenger sees the no-trip outcome without a payment instruction or receipt',async h=>{
  const trip={id:91,role:'passenger',status:'onboard',boarding_revision:1,from_lat:54,from_lng:55};
  h.orders=async()=>[trip];await start(h);
  screen(h,'TrackingView').props.onClosed({...trip,status:'cancelled',boarding_revision:2,
    cancel_by:'support',cancel_reason:'boarding_dispute_no_trip',cancel_fee_kop:0,contact_then_cancel:true});
  await settle(h);
  const tracking=screen(h,'TrackingView');
  const final=tracking.type(tracking.props);
  assert.match(text(final),/Поездка не состоялась\. За отмену не начислено\./);
  assert.doesNotMatch(text(final),/Договорились ехать|Переведи|Чек/);
});

await check('late refresh cannot replace the paid cancellation receipt', async h=>{
  const order={id:42,status:'arriving',role:'passenger'};
  h.orders=async()=>[order];
  h.pending=deferred();
  await start(h);
  const {onClosed,onRefresh}=screen(h,'TrackingView').props;
  onRefresh();
  const receipt={...order,status:'cancelled',cancel_fee_kop:1245};
  onClosed(receipt);
  await settle(h);
  h.pending.resolve(order);
  await settle(h);
  assert.deepEqual(screen(h,'TrackingView').props.order,receipt);
});
await check('late cancellation reads cannot cross passenger role, order or session', async h=>{
  const order={id:42,status:'arriving',role:'passenger'};
  h.orders=async()=>[order];
  await start(h);
  const tracking=()=>screen(h,'TrackingView').props;
  for(const change of [{role:'driver'},{id:43},{owner:'new'}]){
    h.pending=deferred();
    tracking().onRefresh();
    if(change.owner)h.generation=change.owner;
    h.pending.resolve({...order,status:'cancelled',...change});
    await settle(h);
    assert.deepEqual(tracking().order,order);
  }
});

await check('driver cancellation keeps polling for reassignment and rejects late reads', async h=>{
  const order={id:42,status:'arriving',role:'passenger',reassigns:0};
  h.orders=async()=>[order];
  let poll;
  window.setInterval=fn=>{poll=fn;return fn;};
  window.clearInterval=fn=>{if(poll===fn)poll=null;};
  await start(h);
  const tracking=()=>screen(h,'TrackingView').props;
  const stale=h.pending=deferred();
  tracking().onRefresh();
  const cancelled={...order,status:'cancelled',cancel_by:'driver',no_show:false,cancel_fee_kop:0};
  tracking().onClosed(cancelled);
  await settle(h);
  assert.equal(typeof poll,'function');
  stale.resolve(order);
  await settle(h);
  assert.deepEqual(tracking().order,cancelled);
  const late=h.pending=deferred();
  tracking().onRefresh();
  h.pending=deferred();
  poll();
  const searching={...order,status:'searching',reassigns:1};
  h.pending.resolve(searching);
  await settle(h);
  assert.deepEqual(tracking().order,searching);
  late.resolve(cancelled);
  await settle(h);
  assert.deepEqual(tracking().order,searching);
  h.pending=deferred();
  poll();
  h.pending.resolve(order);
  await settle(h);
  assert.deepEqual(tracking().order,searching);
  tracking().onClosed({...cancelled,reassigns:1,no_show:true});
  await settle(h);
  assert.equal(poll,null);
});
await check('explicitly disabled city keeps the waitlist gate',async h=>{h.availability=async()=>({enabled:false,message:{ru:'Город пока не подключён',ba:'test'}});await start(h);assert.match(text(h.tree),/Такси скоро/);});
await check('empty orders and enabled city allow composing',async h=>{await start(h);assert.ok(screen(h,'ComposeView'));});
await check('geocoder updates the unchanged GPS pickup',async h=>{await start(h,true);h.address.resolve({title:'Адрес GPS'});await settle(h);assert.deepEqual(screen(h,'ComposeView').props.from,{lat:54,lng:55,text:'Адрес GPS'});});
await check('late geocoder cannot replace manually chosen pickup',async h=>{await start(h,true);const chosen={lat:56,lng:57,text:'Другой адрес'};screen(h,'ComposeView').props.setFrom(chosen);await settle(h);h.address.resolve({title:'Старый GPS-адрес'});await settle(h);assert.deepEqual(screen(h,'ComposeView').props.from,chosen);});
await check('global off closes a previously enabled city form',async h=>{await start(h);assert.ok(screen(h,'ComposeView'));h.taxi=false;h.dirty=true;await settle(h);assert.equal(screen(h,'ComposeView'),undefined);assert.match(text(h.tree),/Такси скоро/);});
await check('global off keeps the active trip visible',async h=>{h.taxi=false;h.orders=async()=>[{id:42,status:'onboard'}];await start(h);assert.equal(h.activeFirst,true);assert.equal(screen(h,'TrackingView')?.props.order.id,42);});
console.log(`Taxi bootstrap: ${total-failed}/${total} passed`);if(failed)process.exitCode=1;
