// Исполняем реальные компоненты; заменены только браузерные hooks, навигация и сеть.
import assert from "node:assert/strict";
import { bookingCommandStub } from "./booking-command-stub.mjs";
import { readFileSync, existsSync } from "node:fs";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
const root = fileURLToPath(new URL("../", import.meta.url));
// Шторка выносится в document.body (useSheetExit → exit.portal): браузера нет — хватит пустого body.
globalThis.document ??= { body: {} };
const guestStorage = new Map();
globalThis.sessionStorage = {getItem:k=>guestStorage.get(k)??null,setItem:(k,v)=>guestStorage.set(k,String(v)),removeItem:k=>guestStorage.delete(k)};
const h = globalThis.__ridePath = {
  states: [], refs: [], effects: [], si: 0, ri: 0, authed: true, routes: [], calls: [],
  reset() { this.states = []; this.refs = []; this.effects = []; this.si = this.ri = 0; this.routes = []; this.calls = []; guestStorage.clear(); },
};
const modules = {
  react: `const h=globalThis.__ridePath; export function useState(value){const i=h.si++; if(!(i in h.states))h.states[i]=typeof value==='function'?value():value; return [h.states[i],v=>h.states[i]=typeof v==='function'?v(h.states[i]):v]}; export function useRef(value){const i=h.ri++; return h.refs[i]??=( {current:value} )}; export const useEffect=(fn)=>{h.effects.push(fn)}; export const useCallback=fn=>fn;`,
  "react/jsx-runtime": `export const Fragment='fragment'; export const jsx=(type,props)=>({type,props:props??{}}); export const jsxs=jsx;`,
  // Шторка рисуется в <body> через портал (useSheetExit): в наборе портал отдаёт разметку как есть.
  "react-dom": `export const createPortal=(node)=>node;`,
  "react-router-dom": `export const Link='a'; export const useNavigate=()=> (...args)=>globalThis.__ridePath.routes.push(args); export const useParams=()=>({id:globalThis.__ridePath.routeId??'42'}); export const useLocation=()=>({state:globalThis.__ridePath.locationState});`,
  lang: `export const useLang=()=>({lang:'ru',appText:(ru,ba)=>ru,t:k=>k});`,
  auth: `export const useAuth=()=>({isAuthed:globalThis.__ridePath.authed,status:globalThis.__ridePath.authed?"authed":"guest"});`,
  commands: bookingCommandStub(`export const createBooking=(body,signal)=>{globalThis.__ridePath.calls.push(body);return globalThis.__ridePath.booking(body,signal)};`),
  rides: `export const confirmRideSeatReview=()=>{throw new Error("unexpected seat review")}; export const closeRideBoarding=()=>{throw new Error("unexpected driver action")}; export const fetchRide=(id,signal)=>globalThis.__ridePath.fetchRide(id,signal);`,
  client: `export class ApiError extends Error {} export const getSessionGeneration=()=>globalThis.__ridePath.generation??"same-session";
    export const isAccountSession=()=>false,apiGet=async()=>({});`,
  ownBookings: `export const useOwnBooking=()=>null,useRefreshOwnBookings=()=>()=>{},useOwnBookingQuery=()=>({booking:null,status:"idle",retry:()=>{}});`,
  features: `const flags={rides:true,taxi:true,courier:true,parcels:true,ads:true,business:true,ready:true};export const useFeatures=()=>flags,getFeatures=()=>flags;`,
  soon: `export default ()=>null;`,
  analytics: `export const track=()=>{};`,
  states: `export const LoadingList='loading'; export const ErrorState='retry';`,
  recovery: `export const BookingCommandRecovery='recovery';`,
  // RS-03 А: карта и справочник ориентиров — вне сети, пикер работает и без них.
  ymap: `export default 'ymap';`,
  geo: `export const fetchPickupPoints=async()=>[]; export const fetchDistricts=async()=>[]; export const fetchPopularRoutes=async()=>[]; export const fetchSettlements=async()=>[];`,
  header: `export default 'header';`,
};
async function component(path) {
  const result = await build({entryPoints:[root+path], bundle:true, write:false, format:"esm", platform:"node", jsx:"automatic",
    define:{"import.meta.env":JSON.stringify({VITE_API_BASE:"https://api.example.test",DEV:false})},
    plugins:[{name:"local-ui",setup(b){
      b.onResolve({filter:/.*/}, args=>{
        const p=args.path;
        const key=Object.hasOwn(modules,p)?p:p.endsWith('/i18n/lang')?'lang':p.endsWith('/auth/AuthProvider')?'auth':p.endsWith('/api/bookingCommands')?'commands':p.endsWith('/api/rides')?'rides':p.endsWith('/api/geo')?'geo':p.endsWith('/api/client')?'client':p.endsWith('/booking/OwnBookingsProvider')?'ownBookings':p.endsWith('/features')?'features':p.endsWith('/ComingSoon')?'soon':p.endsWith('/analytics')?'analytics':p.endsWith('/components/States')?'states':p.endsWith('/components/BookingCommandRecovery')?'recovery':p.endsWith('YandexMap')?'ymap':p.endsWith('/components/ScreenHeader')?'header':null;
        return key?{path:key,namespace:'mock'}:null;
      });
      b.onLoad({filter:/.*/,namespace:'mock'},args=>({contents:modules[args.path],loader:'js'}));
    }}]});
  return (await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'))).default;
}
const render=(Component,props)=>{h.si=h.ri=0;h.effects=[];return Component(props)};
const runEffects=()=>{const cleanups=h.effects.map(fn=>fn());return ()=>cleanups.forEach(fn=>fn?.());};
function all(node){if(!node||typeof node!=='object')return [];return [node,...[node.props?.children].flat(Infinity).flatMap(all)]}
const button=tree=>all(tree).find(n=>n.type==='button'&&n.props.className?.includes('sheet__cta'));
const ride={id:42,driver_id:7,from_city:'Уфа',to_city:'Сибай',depart_at:'2030-01-01T10:00:00',seats_left:2,seats_total:3,price:500,driver_name:'Ринат',driver_rating:5,driver_car:'Lada',category:'regular'};
const Card=await component('src/components/RideCard.tsx');
assert.equal(render(Card,{ride,index:0,to:'/rides/42'}).props.to,'/rides/42','Карточка должна быть доступной ссылкой к поездке');
assert.match(readFileSync(root+'src/screens/RidesScreen.tsx','utf8'),/to=\{`\/rides\/\$\{ride.id\}`\}/,'Лента должна подключать переход');
assert.ok(existsSync(root+'src/screens/RideDetailScreen.tsx'),'Есть экран прямой ссылки');
assert.match(readFileSync(root+'src/App.tsx','utf8'),/path="\/rides\/:id"/,'Маршрут зарегистрирован');
const Sheet=await component('src/components/RideSheet.tsx');
h.reset(); h.authed=false;
await button(render(Sheet,{ride,onClose(){}})).props.onClick();
assert.equal(h.routes[0][0], '/login');
assert.equal(h.routes[0][1].state.from, '/rides/42');
assert.equal(h.routes[0][1].state.guestBooking, true);
assert.equal(h.routes[0][1].state.returnState, undefined, 'Остановки гостя не копируются отдельно в историю');
assert.equal(JSON.parse(guestStorage.get('yuldash.guestBooking.pending')).pickupStop, 'Уфа');
assert.equal(JSON.parse(guestStorage.get('yuldash.guestBooking.pending')).dropoffStop, 'Сибай', 'Прямой рейс сохраняет обе точки в одноразовом черновике');
assert.equal(h.calls.length,0);
h.reset(); h.authed=true; let resolve;h.booking=()=>new Promise(r=>resolve=r);
let closed=0;let tree=render(Sheet,{ride,onClose(){closed++}});
const first=button(tree).props.onClick(); const second=button(tree).props.onClick();
assert.equal(h.calls.length,1,'Два быстрых тапа отправляют одну бронь');
assert.equal(button(render(Sheet,{ride,onClose(){closed++}})).props.disabled,true);
resolve({id:73});await Promise.all([first,second]);
// RS-02 А/Б: бронь шлёт цену участка и версию условий, которые человек видел на экране.
assert.deepEqual(h.calls,[{ride_id:42,seats:1,minor_passenger:undefined,minor_guardian_name:undefined,minor_guardian_phone:undefined,pickup_stop:"Уфа",dropoff_stop:"Сибай",expected_price:500,expected_terms_version:undefined}]);
assert.equal(closed,1);assert.equal(h.routes[0][0],'/trip/73');
h.reset();h.booking=async()=>{throw new Error('offline')};
await button(render(Sheet,{ride,onClose(){}})).props.onClick();
assert.equal(h.routes.length,0,'При ошибке не открываем несуществующую бронь');
tree=render(Sheet,{ride,onClose(){}});
assert.ok(all(tree).some(n=>n.props.className==='auth__error'),'Ошибка видна');
assert.equal(button(tree).props.disabled,false,'После ошибки можно повторить');
h.booking=async()=>({id:74});await button(tree).props.onClick();assert.equal(h.routes[0][0],'/trip/74');
// Переднее место (2026-10-14): просьба из шторки уходит в бронь; без неё тело брони прежнее (выше).
const byName=(tree,name)=>all(tree).find(n=>n.type?.name===name);
assert.ok(byName(render(Card,{ride,index:0}),'SeatBadges'),'Карточка в ленте показывает места: переднее, «сзади двое»');
h.reset();h.booking=async()=>({id:75});
const choice=byName(render(Sheet,{ride,onClose(){}}),'FrontSeatChoice');
assert.ok(choice&&choice.props.checked===false,'Шторка предлагает переднее место, по умолчанию выключено');
choice.props.onChange(true);
tree=render(Sheet,{ride,onClose(){}});assert.equal(byName(tree,'FrontSeatChoice').props.checked,true);
await button(tree).props.onClick();
assert.equal(h.calls[0].front_seat,true,'Просьба о переднем месте доходит до сервера');
const Detail=await component('src/screens/RideDetailScreen.tsx');
h.reset();h.fetchRide=async id=>{assert.equal(id,42);return ride};
tree=render(Detail);assert.ok(all(tree).some(n=>n.type==='loading'));
runEffects();await new Promise(setImmediate);
tree=render(Detail);assert.ok(all(tree).some(n=>n.props.ride?.id===42),'Прямая ссылка загружает выбранную поездку');
h.reset();h.fetchRide=async()=>{throw new Error('offline')};
render(Detail);runEffects();await new Promise(setImmediate);tree=render(Detail);
const retry=all(tree).find(n=>n.type==='retry');assert.ok(retry,'Загрузка имеет видимую ошибку');
assert.equal(all(tree).find(n=>n.type==='recovery')?.props.rideId,42,'Проверка относится к этой поездке даже при ошибке загрузки');
h.fetchRide=async()=>ride;retry.props.onRetry();await new Promise(setImmediate);
assert.ok(all(render(Detail)).some(n=>n.props.ride?.id===42),'Повтор восстанавливает детали');
for(const unavailable of [{...ride,seats_left:0},{...ride,status:'cancelled'}]){
  h.reset();h.fetchRide=async()=>unavailable;render(Detail);runEffects();await new Promise(setImmediate);
  tree=render(Detail);assert.ok(!all(tree).some(n=>n.props.ride),'Закрытая/полная поездка не предлагает бронь');
  assert.ok(all(tree).some(n=>n.props.role==='status'));
  assert.equal(all(tree).find(n=>n.type==='recovery')?.props.rideId,42,'Закрытая поездка оставляет проверку исходного запроса');
}
h.routeId='43';
tree=render(Detail);
assert.ok(all(tree).some(n=>n.type==='loading'));
assert.ok(!all(tree).some(n=>n.type==='recovery'),'При смене адреса старая проверка скрывается до загрузки другой поездки');
h.routeId=undefined;
h.reset();let deliver;h.fetchRide=()=>new Promise(r=>deliver=r);
render(Detail);const cleanup=runEffects();cleanup();deliver(ride);await new Promise(setImmediate);
assert.equal(h.states[0],null,'Ответ после ухода со страницы не меняет выбор');
h.reset();h.fetchRide=async()=>{throw new Error('offline')};
render(Detail);const leave=runEffects();await new Promise(setImmediate);
h.fetchRide=()=>new Promise(r=>deliver=r);
all(render(Detail)).find(n=>n.type==='retry').props.onRetry();leave();deliver(ride);await new Promise(setImmediate);
assert.equal(h.states[0],null,'Повтор без AbortSignal тоже не оживляет закрытый экран');
console.log('✓ Ссылка и маршрут; возврат после входа; одна бронь при двойном тапе; успех, ошибка и повтор; загрузка деталей и повтор; закрытые/полные поездки; уход до ответа');

// Место посадки: найденная остановка сохраняется при открытии подробностей; отсутствие подсказки
// не означает начало маршрута. На остановке начало можно выбрать только явно, по названию.
const withStops = { ...ride, waypoints: 'Акъяр | Сибай', to_city: 'Баймак' };
h.reset(); h.booking = async () => ({ id: 80 });
tree = render(Sheet, { ride: withStops, onClose() {} });
assert.equal(button(tree).props.disabled, true, 'Без явного выбора бронирование недоступно');
await button(tree).props.onClick();
assert.equal(h.calls.length, 0, 'Сохранённая кнопка тоже не отправит неопределённую посадку');
const pickupChoice = byName(tree, 'PickupStopChoice');
assert.equal(pickupChoice.props.picked, null);
const choices = all(pickupChoice.type(pickupChoice.props)).filter(n => n.type === 'input');
assert.deepEqual(choices.map(n => n.props.value), ['Уфа', 'Акъяр', 'Сибай']);
assert.ok(choices.every(n => !n.props.checked), 'Первый пункт не выбран автоматически');
choices[1].props.onChange();
tree = render(Sheet, { ride: withStops, onClose() {} });
assert.equal(button(tree).props.disabled, true, 'Одна посадка не разрешает бронь');
await button(tree).props.onClick(); assert.equal(h.calls.length, 0);
byName(tree, 'DropoffStopChoice').props.onPick('Сибай');
tree = render(Sheet, { ride: withStops, onClose() {} });
assert.equal(button(tree).props.disabled, false);
await button(tree).props.onClick();
assert.equal(h.calls[0].pickup_stop, 'Акъяр');
assert.equal(h.calls[0].dropoff_stop, 'Сибай');
h.reset(); h.booking = async () => ({ id: 81 });
tree = render(Sheet, { ride: withStops, onClose() {} });
byName(tree, 'PickupStopChoice').props.onPick('Уфа');
byName(tree, 'DropoffStopChoice').props.onPick('Баймак');
await button(render(Sheet, { ride: withStops, onClose() {} })).props.onClick();
assert.equal(h.calls[0].pickup_stop, 'Уфа', 'Начало отправляется названием, не пустой строкой');
const matchedRide = { ...withStops, matched_stop: 'Акъяр', matched_from_start: false, matched_dropoff_stop: 'Сибай', matched_to_end: false };
h.reset(); h.booking = async () => ({ id: 82 });
tree = render(Sheet, { ride: matchedRide, onClose() {} });
assert.equal(byName(tree, 'PickupStopChoice').props.picked, 'Акъяр');
await button(tree).props.onClick();
assert.equal(h.calls[0].pickup_stop, 'Акъяр');
assert.equal(h.calls[0].dropoff_stop, 'Сибай');
const state = render(Card, { ride: matchedRide, index: 0, to: '/rides/42' }).props.state;
h.reset(); h.locationState = state; h.fetchRide = async () => withStops;
render(Detail); runEffects(); await new Promise(setImmediate);
tree = render(Detail);
assert.equal(all(tree).find(n => n.props.ride)?.props.ride.matched_stop, 'Акъяр', 'GET без фильтра сохраняет найденную подсказку');
assert.equal(all(tree).find(n => n.props.ride)?.props.ride.matched_dropoff_stop, 'Сибай', 'GET без фильтра сохраняет высадку');
h.reset(); h.locationState = { rideMatch: { rideId: 999, matched_stop: 'Акъяр', matched_from_start: false } };
h.fetchRide = async () => withStops; render(Detail); runEffects(); await new Promise(setImmediate);
tree = render(Detail);
assert.equal(all(tree).find(n => n.props.ride)?.props.ride.matched_stop, undefined, 'Подсказка другой поездки не переносится');
h.reset(); h.authed = false; h.locationState = undefined;
await button(render(Sheet, { ride: matchedRide, onClose() {} })).props.onClick();
assert.equal(h.routes[0][1].state.returnState, undefined, 'Гостевой выбор нельзя независимо повторять через историю');
assert.equal(JSON.parse(guestStorage.get('yuldash.guestBooking.pending')).pickupStop, 'Акъяр');
assert.equal(JSON.parse(guestStorage.get('yuldash.guestBooking.pending')).dropoffStop, 'Сибай', 'Обе найденные остановки входят в один черновик');
console.log('✓ Посадка: нет умолчания, явные начало/остановка, защита отправки, найденная подсказка и переход на вход');

// Выбор посадки в истории вкладки принадлежит входу (23.10.2026): история переживает выход из аккаунта,
// а выбор — след человека. Свой вход читает, после выхода и входа другого — нет.
{
  const readBack = async (state, generation) => {
    h.reset(); h.generation = generation; h.locationState = state; h.fetchRide = async () => withStops;
    render(Detail); runEffects(); await new Promise(setImmediate);
    return all(render(Detail)).find(n => n.props.ride)?.props.ride;
  };
  h.reset(); h.generation = 'A';
  const stateA = render(Card, { ride: matchedRide, index: 0, to: '/rides/42' }).props.state;
  assert.equal(stateA.rideMatch.owner, 'A', 'Карточка кладёт в историю метку владельца');
  assert.equal((await readBack(stateA, 'A')).matched_stop, 'Акъяр', 'Свой вход читает выбор');
  assert.equal((await readBack(stateA, 'B')).matched_stop, undefined, 'После выхода и входа другого выбор не подставляется');
  assert.equal((await readBack(stateA, '')).matched_dropoff_stop, undefined, 'Гость после выхода тоже не видит чужую высадку');
  const legacy = { rideMatch: { rideId: 42, matched_stop: 'Акъяр', matched_from_start: false } };
  assert.equal((await readBack(legacy, 'A')).matched_stop, undefined, 'Запись старой версии без метки не читается');
  h.reset(); h.authed = false; h.generation = 'guest';
  await button(render(Sheet, { ride: matchedRide, onClose() {} })).props.onClick();
  const savedGuest = JSON.parse(guestStorage.get('yuldash.guestBooking.pending'));
assert.equal(savedGuest.sourceGeneration, 'guest', 'Весь выбор привязан к исходному входу');
assert.equal(savedGuest.nonce, h.routes[0][1].state.guestBookingNonce, 'История несёт только разрешение на однократный перенос');
}
console.log('✓ Выбор посадки в истории принадлежит входу: чужой после выхода не читается');


// GUEST10: restoring user input never creates a booking; fresh availability still rules.
h.reset();h.authed=true;h.generation="restored-owner";h.booking=async()=>({id:901});
const guestSelection={seats:2,pickupStop:"Уфа",dropoffStop:"Сибай",meeting:{note:"QA Gate A"},alighting:{note:"QA Gate B"}};
tree=render(Sheet,{ride,onClose(){},initialSelection:guestSelection});
assert.equal(h.calls.length,0,"restoration itself must not book");
const restoredPoints=all(tree).filter(n=>n.type?.name==="MeetingPointPicker");
assert.deepEqual(restoredPoints.map(n=>n.props.value),[guestSelection.meeting,guestSelection.alighting]);
await button(tree).props.onClick();
assert.equal(h.calls.length,1);assert.equal(h.calls[0].seats,2);
assert.deepEqual(h.calls[0].meeting,guestSelection.meeting);assert.deepEqual(h.calls[0].alighting,guestSelection.alighting);
console.log("PASS GUEST10 restore qty and points; manual booking only");
h.reset();tree=render(Sheet,{ride:{...ride,seats_left:1},onClose(){},initialSelection:guestSelection});
assert.equal(button(tree).props.disabled,true,"fresh availability must block the old two-seat selection");
assert.equal(h.calls.length,0);
h.generation="another-owner";render(Sheet,{ride,onClose(){},initialSelection:guestSelection});
h.effects.forEach(fn=>fn());tree=render(Sheet,{ride,onClose(){},initialSelection:guestSelection});
assert(all(tree).filter(n=>n.type?.name==="MeetingPointPicker").every(n=>n.props.value===null),"another login cannot inherit exact points");
assert.equal(h.calls.length,0);
console.log("PASS GUEST10 stale availability and owner boundary");

// V5.5 §03: choosing stops explicitly is the only way to convert a detour for another traveler.
{
  const props = {
    ride: { ...ride, direct_booking_policy_v52: true }, onClose() {}, initialSelection: guestSelection,
    initialGuestOptions: { forAnother: true, routeDetour: true },
  };
  const nameInput = current => all(all(current).find(n => n.type === "label" &&
    all(n).some(item => item.type === "span" && item.props.children === "Имя пассажира")))
    .find(n => n.type === "input");
  h.reset(); h.authed = true; h.booking = async () => ({ id: 904, status: "pending" });
  nameInput(render(Sheet, props)).props.onChange({ target: { value: "Тестовый пассажир" } });
  tree = render(Sheet, props);
  assert.equal(button(tree).props.disabled, true);
  await button(tree).props.onClick();
  assert.equal(h.calls.length, 0);
  tree = render(Sheet, props);
  assert.deepEqual(all(tree).filter(n => n.type?.name === "MeetingPointPicker").map(n => n.props.value),
    [guestSelection.meeting, guestSelection.alighting]);

  const chooseStops = all(tree).find(n => n.type === "button" &&
    n.props.children === "Продолжить с остановками по маршруту");
  assert.ok(chooseStops);
  chooseStops.props.onClick();
  assert.equal(h.calls.length, 0);
  tree = render(Sheet, props);
  const cleanupRestraintCheck = runEffects();
  await Promise.resolve();
  tree = render(Sheet, props);
  assert.equal(nameInput(tree).props.value, "Тестовый пассажир");
  assert.equal(button(tree).props.disabled, false);
  await button(tree).props.onClick();
  assert.equal(h.calls.length, 1);
  assert.equal(h.calls[0].traveler_name, "Тестовый пассажир");
  assert.equal(h.calls[0].pickup_stop, guestSelection.pickupStop);
  assert.equal(h.calls[0].dropoff_stop, guestSelection.dropoffStop);
  assert.equal(h.calls[0].route_detour, undefined);
  assert.equal(h.calls[0].meeting, undefined);
  assert.equal(h.calls[0].alighting, undefined);
  cleanupRestraintCheck();

  h.reset(); h.authed = true;
  const ownProps = { ...props, initialGuestOptions: { routeDetour: true } };
  render(Sheet, ownProps);
  const cleanupOwnRestraintCheck = runEffects();
  await Promise.resolve();
  tree = render(Sheet, ownProps);
  assert.equal(button(tree).props.disabled, false);
  await button(tree).props.onClick();
  assert.equal(h.calls[0].route_detour, true);
  assert.equal(h.calls[0].traveler_name, undefined);
  assert.deepEqual(h.calls[0].meeting, guestSelection.meeting);
  cleanupOwnRestraintCheck();

  for (const policyEnabled of [true, false]) {
    h.reset(); h.authed = false;
    tree = render(Sheet, { ...props, ride: { ...ride, direct_booking_policy_v52: policyEnabled } });
    assert.equal(button(tree).props.disabled, true);
    await button(tree).props.onClick();
    assert.equal(h.routes.length, 0);
    assert.equal(guestStorage.size, 0);
  }
}
console.log("PASS V5.5 §03 detour for another blocked; explicit stops and own detour remain available");

// A mounted sheet cannot seed B from A's already enriched ride prop.
h.reset();h.authed=true;h.generation="account-A";
tree=render(Sheet,{ride:matchedRide,onClose(){},initialSelection:{...guestSelection,pickupStop:"Акъяр",dropoffStop:"Сибай"}});runEffects();
assert.equal(byName(tree,"PickupStopChoice").props.picked,"Акъяр");
assert.equal(byName(tree,"DropoffStopChoice").props.picked,"Сибай");
h.generation="account-B";render(Sheet,{ride:matchedRide,onClose(){}});runEffects();
tree=render(Sheet,{ride:matchedRide,onClose(){}});
assert.equal(byName(tree,"PickupStopChoice").props.picked,null,"B must choose a new pickup even with A's enriched ride prop");
assert.equal(byName(tree,"DropoffStopChoice").props.picked,null,"B must choose a new dropoff");
assert(all(tree).filter(n=>n.type?.name==="MeetingPointPicker").every(n=>n.props.value===null));
assert.equal(h.calls.length,0);assert.equal(button(tree).props.disabled,true);
console.log("PASS GUEST10 mounted sheet clears both stops and precise points at the account boundary");

// Новая бронь: ждём фактический ответ сервера, затем открываем экран по его статусу.
for (const [status, destination] of [["pending", "/booking/92"], ["confirmed", "/trip/92"], ["onboard", "/trip/92"]]) {
  h.reset(); h.authed = true; h.generation = "booking-owner";
  let reply; let closed = 0;
  h.booking = () => new Promise(resolve => { reply = resolve; });
  tree = render(Sheet, { ride, onClose() { closed++; } });
  const cleanup = runEffects();
  const request = button(tree).props.onClick();
  assert.equal(h.calls.length, 1, `${status}: нажатие отправляет одну бронь`);
  assert.equal(h.routes.length, 0, `${status}: до ответа нет перехода`);
  assert.equal(closed, 0, `${status}: до ответа шторка остаётся открытой`);
  reply({ id: 92, status }); await request;
  assert.deepEqual(h.routes, [[destination]], `${status}: открывается экран фактического статуса брони`);
  assert.equal(closed, 1, `${status}: успех закрывает шторку один раз`);
  cleanup();
}
console.log('✓ Новая бронь: pending открывает детали с отменой; confirmed/onboard открывают поездку после ответа');

// Ответ старого входа или уже закрытой шторки не должен открывать ожидающую бронь.
for (const boundary of ["account", "unmount"]) {
  h.reset(); h.authed = true; h.generation = "booking-owner";
  let reply; let signal; let closed = 0;
  h.booking = (_body, requestSignal) => {
    signal = requestSignal;
    return new Promise(resolve => { reply = resolve; });
  };
  tree = render(Sheet, { ride, onClose() { closed++; } });
  const cleanup = runEffects();
  const request = button(tree).props.onClick();
  assert.equal(h.calls.length, 1);
  assert.equal(signal.aborted, false);
  if (boundary === "account") h.generation = "another-owner";
  else { cleanup(); assert.equal(signal.aborted, true, 'Уход со страницы прерывает запрос'); }
  reply({ id: 93, status: "pending" }); await request;
  assert.equal(h.routes.length, 0, `${boundary}: поздний ответ не открывает чужую/закрытую бронь`);
  assert.equal(closed, 0, `${boundary}: поздний ответ не вызывает закрытие шторки`);
  if (boundary === "account") cleanup();
}
console.log('✓ Поздняя pending-бронь: смена входа и прерванный запрос не вызывают переход');
