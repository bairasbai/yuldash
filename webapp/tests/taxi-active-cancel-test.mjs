import assert from "node:assert/strict";
import { all, bundleComponent, checker, mount, text } from "./shallow-harness.mjs";

const t = checker();
const h = globalThis.__taxiCancel = { generation: "A" };
const entry = "src/screens/InstantOrderScreen.tsx";
const opts = (lang) => ({
  mocks: {
    "/i18n/lang": `const appText=(ru,ba)=>${JSON.stringify(lang)}==="ba"?ba:ru;
      export const useLang=()=>({lang:${JSON.stringify(lang)},appText});`,
    "/features": "export const useFeatures=()=>({taxi:true,ready:true});",
    "react-router-dom": "export const useNavigate=()=>()=>{};",
    "/api/client": `export class ApiError extends Error{constructor(status){super(String(status));this.status=status;}};globalThis.__taxiCancel.ApiError=ApiError;
      export const getSessionGeneration=()=>globalThis.__taxiCancel.generation;`,
    "/api/instant": `const h=globalThis.__taxiCancel;
      export const ACTIVE_PASSENGER_STATUSES=["created","searching","offered","accepted","arriving","onboard"];
      export const fetchMyOrders=async()=>[h.server];
      export const fetchInstantOrder=id=>h.read(id);
      export const cancelInstantOrder=(id,reason)=>h.cancel(id,reason);
      export const isUnlocked=s=>s==="accepted"||s==="arriving"||s==="onboard";
      export const fetchAlternatives=async()=>({options:[]});
      export const fetchTaxiAvailability=async()=>({enabled:true});
      const unexpected=()=>{throw Error("Unexpected taxi operation");};
      export {unexpected as instantEstimate,unexpected as createInstantOrder,unexpected as createScheduledOrder,
        unexpected as fetchNearbyDrivers,unexpected as addAlternative};`,
    "/utils/format": "export const priceLabel=v=>String(v); export const kopExactLabel=v=>String(v/100)+' ₽';",
  },
});
const pending = () => {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve=a; reject=b; });
  return { promise, resolve, reject };
};
const testOrder = (id, status="accepted") => ({
  id, role:"passenger", status, eta_min:32, cancel_fee_now_kop:0,
  from_text:"А", to_text:"Б", driver_name:"Тест", price_estimate:300,
});
function reset(status) {
  Object.defineProperty(globalThis,"navigator",{configurable:true,value:{}});
  globalThis.window={setInterval: fn => {h.poll=fn;return 1;},clearInterval:()=>{},
    setTimeout:()=>1,clearTimeout:()=>{}};
  Object.assign(h,{server:testOrder(71,status),generation:"A",mutations:[],reads:[],poll:null,req:pending()});
  h.cancel=(id,reason)=>{h.mutations.push([id,reason]);return h.req.promise;};
  h.read=id=>{h.reads.push(id);return Promise.resolve(h.server);};
}
function render(harness) {
  globalThis.__sh=harness.state;
  return harness.render();
}
const track = (screen) => all(screen.tree).find(n=>typeof n.type==="function" && n.type.name==="TrackingView");
function propsNodes(tree) {
  return all(tree).flatMap(n=>[n,...all(n.props?.header),...all(n.props?.body),...all(n.props?.extra),...all(n.props?.footer)]);
}
function open(trip, label) {
  const button=propsNodes(trip.tree).find(n=>n.type==="button" && text(n)===label);
  assert.ok(button,"Cancellation entry is present");
  button.props.onClick();
  render(trip);
  const sheet=all(trip.tree).find(n=>n.type.name==="CancelSheet");
  assert.ok(sheet,"Confirmation dialog is present");
  return sheet.props.onConfirm;
}
async function boot(Screen) {
  const screen=mount(Screen);
  render(screen);
  await screen.settle();
  assert.equal(track(screen)?.props.order.id,71);
  return screen;
}
async function setup(Screen, status) {
  reset(status);
  const screen=await boot(Screen);
  const child=track(screen);
  const trip=mount(child.type,child.props);
  render(trip);
  return {screen,trip};
}
async function settle(screen,trip) {
  globalThis.__sh=screen.state;
  await screen.settle();
  const child=track(screen);
  if (child && trip) {
    Object.assign(trip.props,child.props);
    render(trip);
  }
  return child?.props.order;
}

for (const lang of ["ru","ba"]) {
  const Screen=await bundleComponent(entry,opts(lang));
  const label=lang==="ru"?"Отменить заказ":"Заказды кире алыу";
  const searchingLabel=lang==="ru"?"Отменить поиск":"Эҙләүҙе туҡтатыу";
  const statusText=lang==="ru"?"Отмена пока не подтверждена":"Кире алыу әлегә раҫланманы";

  await t.test(`${lang}: 503 keeps the same accepted order and rechecks without another POST`,async()=>{
    const {screen,trip}=await setup(Screen);
    const confirm=open(trip,label);
    confirm();
    confirm(); // Two calls before the next render must not send twice.
    h.req.reject(new h.ApiError(503));
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.id,71);
    assert.deepEqual(h.mutations,[[71,""]]);
    assert.deepEqual(h.reads,[71]);
    assert.ok(propsNodes(trip.tree).some(n=>n.props?.role==="status" && text(n).includes(statusText)));
    assert.ok(await boot(Screen),"An active order is restored from the same server after reopening");
  });

  await t.test(`${lang}: lost response after server cancellation renders confirmed fee from the same order`,async()=>{
    const {screen,trip}=await setup(Screen);
    open(trip,label)();
    h.server={...testOrder(71,"cancelled"),cancel_by:"passenger",cancel_fee_kop:7500};
    h.req.reject(new h.ApiError(0));
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.status,"cancelled");
    assert.match(text(trip.tree),/75 ₽/);
    assert.deepEqual(h.reads,[71]);
    assert.deepEqual(h.mutations,[[71,""]]);
  });

  await t.test(`${lang}: success shows cancellation, and stale poll cannot undo it`,async()=>{
    const {screen,trip}=await setup(Screen);
    const older=pending();
    h.read=()=>older.promise;
    h.poll();
    open(trip,label)();
    h.req.resolve({...testOrder(71,"cancelled"),cancel_by:"passenger",cancel_fee_kop:7500});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.status,"cancelled");
    older.resolve(testOrder(71));
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.status,"cancelled");
    assert.match(text(trip.tree),/75 ₽/);
  });

  await t.test(`${lang}: a refusal after boarding preserves the newly boarded trip`,async()=>{
    const {screen,trip}=await setup(Screen);
    open(trip,label)();
    h.server=testOrder(71,"onboard");
    h.req.reject(new h.ApiError(409));
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.status,"onboard");
    assert.ok(!propsNodes(trip.tree).some(n=>n.type==="button" && text(n)===label));
    assert.ok(!all(trip.tree).some(n=>n.type.name==="CancelSheet"));
    assert.deepEqual(h.reads,[71]);
  });

  await t.test(`${lang}: driver cancellation can still reassign the same order`,async()=>{
    const {screen,trip}=await setup(Screen);
    h.server={...testOrder(71,"cancelled"),cancel_by:"driver"};
    h.poll();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.status,"cancelled");
    h.server={...testOrder(71,"searching"),reassigns:1};
    h.poll();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.status,"searching");
  });

  await t.test(`${lang}: a response for a different order is not accepted as proof`,async()=>{
    const {screen,trip}=await setup(Screen);
    open(trip,label)();
    h.req.resolve(testOrder(72,"cancelled"));
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.id,71);
    assert.deepEqual(h.reads,[71]);
  });

  await t.test(`${lang}: an old session result does not start a reread in the new session`,async()=>{
    const {screen,trip}=await setup(Screen);
    open(trip,label)();
    h.generation="B";
    h.req.reject(new h.ApiError(0));
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(h.reads,[]);
    assert.ok(!propsNodes(trip.tree).some(n=>n.props?.role==="status" && text(n).includes(statusText)));
    screen.unmount();
    trip.unmount();
  });

  await t.test(`${lang}: search 503 cannot hide the current order if reread also fails`,async()=>{
    const {screen,trip}=await setup(Screen,"searching");
    h.read=id=>{h.reads.push(id);return Promise.reject(new h.ApiError(503));};
    open(trip,searchingLabel)();
    h.req.reject(new h.ApiError(503));
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal((await settle(screen,trip))?.status,"searching");
    assert.ok(propsNodes(trip.tree).some(n=>n.props?.role==="status" && text(n).includes(statusText)));
    assert.deepEqual(h.mutations,[[71,""]]);
    assert.deepEqual(h.reads,[71]);
  });
}
t.done();
