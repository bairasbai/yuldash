// RS-03 А: точное место встречи/высадки на сайте — проводка от пикеров до тела брони
// (зеркало backend/tests/test_meeting_points.py и Android MeetingPointTest).
// Пусто — тела брони прежние; ориентир/булавка — meeting/alighting уходят; clear — не шлём.
import assert from "node:assert/strict";
import { bookingCommandStub } from "./booking-command-stub.mjs";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
globalThis.document ??= { body: {} };
const h = globalThis.__meetPoint = {
  states: [], refs: [], effects: [], si: 0, ri: 0, calls: [],
  reset() { this.states = []; this.refs = []; this.effects = []; this.si = this.ri = 0; this.calls = [];
    this.lang = 'ru'; this.accountCurrent = true; this.lookup = async city => [{id: city === 'Уфа' ? 7 : 8,city,title_ru:'у мечети '+city,title_ba:'мәсет янында '+city}];
    this.propose = async () => ({}); this.answer = async () => ({}); this.details = async () => ({});
    this.detour = async () => { throw new Error('unexpected detour request'); };
    this.departurePreparation = async () => null; },
};
const modules = {
  react: `const h=globalThis.__meetPoint; export function useState(value){const i=h.si++, states=h.states; if(!(i in states))states[i]=typeof value==='function'?value():value; return [states[i],v=>states[i]=typeof v==='function'?v(states[i]):v]}; export function useRef(value){const i=h.ri++; return h.refs[i]??=( {current:value} )}; export const useEffect=(fn)=>{h.effects.push(fn)}; export const useCallback=fn=>fn;`,
  "react/jsx-runtime": `export const Fragment='fragment'; export const jsx=(type,props)=>({type,props:props??{}}); export const jsxs=jsx;`,
  "react-dom": `export const createPortal=(node)=>node;`,
  "react-router-dom": `export const Link='a'; export const useNavigate=()=> ()=>{}; export const useParams=()=>({id:'42'});`,
  lang: `export const useLang=()=>({lang:globalThis.__meetPoint.lang??'ru',appText:(ru,ba)=>globalThis.__meetPoint.lang==='ba'?ba:ru,t:k=>k});`,
  auth: `export const useAuth=()=>({isAuthed:true});`,
  stageRecovery: `export const DriverStageRecovery=()=>null;`,
  stageHook: `export const useDriverStages=()=>({ready:true,busy:false,pending:[]});`,
  commands: bookingCommandStub(`export const createBooking=body=>{globalThis.__meetPoint.calls.push(body);return Promise.resolve({id:73,status:'pending'})};`),
  bookings: `    export const proposeMeetingPoint=(...args)=>{globalThis.__meetPoint.calls.push(args);return globalThis.__meetPoint.propose(...args)};
     export const withdrawMeetingPoint=async()=>({});
     export const answerMeetingPoint=(...args)=>{globalThis.__meetPoint.calls.push(args);return globalThis.__meetPoint.answer(...args)};
     export const fetchBookingDetails=(...args)=>globalThis.__meetPoint.details(...args);
    export const fetchDriverBookings=async()=>[]; export const markArriving=async()=>({}); export const markNoShow=async()=>({}); export const rateBooking=async()=>({});`,
  rides: `export const confirmRideSeatReview=()=>{throw new Error("unexpected seat review")}; export const closeRideBoarding=()=>{throw new Error("unexpected driver action")}; export const fetchRide=async(id)=>null;`,
  client: `export const ApiError=globalThis.__meetPoint.ApiError??=class extends Error { constructor(status,message,code=""){super(message);this.status=status;this.code=code;} }; export const getSessionGeneration=()=>"same-session";
    export const API_BASE="https://fixture.test",authSessionId=()=>undefined;
    export const getAccountSession=()=>({generation:getSessionGeneration(),userId:1});
    export const isAccountSession=()=>globalThis.__meetPoint.accountCurrent,apiGet=async()=>({});
    export const apiCommand=(...args)=>globalThis.__meetPoint.detour(...args);`,
  ownBookings: `export const useOwnBooking=()=>null,useRefreshOwnBookings=()=>()=>{};`,
  ownerAnswer: `export const DetourOwnerAnswer=()=>null;`,
  shortfallCoverConsent: `export const ShortfallCoverConsent="shortfall-cover-consent";`,
  departurePreparation: `export const readBookingDeparturePreparation=(...args)=>globalThis.__meetPoint.departurePreparation(...args)`,
  features: `const flags={rides:true,taxi:true,courier:true,parcels:true,ads:true,business:true,ready:true};export const useFeatures=()=>flags,getFeatures=()=>flags;`,
  soon: `export default ()=>null;`,
  analytics: `export const track=()=>{};`,
  states: `export const LoadingList='loading'; export const ErrorState='retry';`,
  header: `export default 'header';`,
  ymap: `export default 'ymap';`,
  rowIcons: `export const IconProfile='i',IconStar='i';`,
  cabinetUi: `export const SectionHeader='section';`,
  bookingSegment: `export const BookingSegmentNote='span';`,
  visible: `export const useVisibleInterval=(ms,callback)=>{globalThis.__meetPoint.interval=callback};`,
  rowStub: `export default 'row-stub';`,
  geo: `export const fetchPickupPoints=async(city)=>globalThis.__meetPoint.lookup(city); export const fetchDistricts=async()=>[]; export const fetchPopularRoutes=async()=>[]; export const fetchSettlements=async()=>[];`,
};
const root = fileURLToPath(new URL("../", import.meta.url));
async function component(path, name = "default") {
  const result = await build({entryPoints:[root+path], bundle:true, write:false, format:"esm", platform:"node", jsx:"automatic", logLevel:"silent",
    define:{"import.meta.env":JSON.stringify({VITE_API_BASE:"https://api.example.test",DEV:false})},
    plugins:[{name:"local-ui",setup(b){
      b.onResolve({filter:/.*/}, args=>{
        const p=args.path;
        if (p.endsWith("/DetourOwnerAnswer")) return {path:"ownerAnswer",namespace:"mock"};
        if (p.endsWith("/ShortfallCoverConsent")) return {path:"shortfallCoverConsent",namespace:"mock"};
        if (p.endsWith("/detourDeparturePreparation")) return {path:"departurePreparation",namespace:"mock"};
        const rowKey=args.importer.endsWith('DriverPassengers.tsx')?(p.endsWith('/DriverBoarding')||p.endsWith('/DriverNoShow')||p.endsWith('/FileIncidentCard')?'rowStub':p.endsWith('/cabinetUi')?'cabinetUi':p.endsWith('/Icons')?'rowIcons':p.endsWith('/PickupStopChoice')?'bookingSegment':null):null;
        const key=p.endsWith('/utils/useVisibleInterval')?'visible':p.endsWith('/utils/useDriverStages')?'stageHook':p.endsWith('/DriverStageRecovery')?'stageRecovery':rowKey??(Object.hasOwn(modules,p)?p:p.endsWith('/i18n/lang')?'lang':p.endsWith('/auth/AuthProvider')?'auth':p.endsWith('/api/bookings')?'bookings':p.endsWith('/api/bookingCommands')?'commands':p.endsWith('/api/rides')?'rides':p.endsWith('/api/geo')?'geo':(p.endsWith('/api/client')||(p==='./client'&&args.importer.endsWith('bookingDetour.ts')))?'client':p.endsWith('/booking/OwnBookingsProvider')?'ownBookings':p.endsWith('/features')?'features':p.endsWith('/ComingSoon')?'soon':p.endsWith('/analytics')?'analytics':p.endsWith('/components/States')?'states':p.endsWith('YandexMap')?'ymap':p.endsWith('/components/ScreenHeader')?'header':null);
        return key?{path:key,namespace:'mock'}:null;
      });
      b.onLoad({filter:/.*/,namespace:'mock'},args=>({contents:modules[args.path],loader:'js'}));
    }}]});
  return (await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64')))[name];
}
const render=(Component,props)=>{h.si=h.ri=0;h.effects=[];return Component(props)};
function all(node){if(!node||typeof node!=='object')return [];return [node,...[node.props?.children].flat(Infinity).flatMap(all)]}
const byName=(tree,name)=>all(tree).filter(n=>n.type?.name===name);
const button=tree=>all(tree).find(n=>n.type==='button'&&n.props.className?.includes('sheet__cta'));

const Sheet=await component('src/components/RideSheet.tsx');
const ride={id:42,driver_id:7,from_city:'Уфа',to_city:'Сибай',depart_at:'2030-01-01T10:00:00',seats_left:3,seats_total:3,price:500,driver_name:'Ринат',driver_rating:5,driver_car:'Lada',category:'regular'};
const book=async()=>{ await button(render(Sheet,{ride,onClose(){}})).props.onClick(); };

let failures=0;
const test=async(name,fn)=>{ try{ await fn(); console.log('✓',name); }catch(e){ failures++; console.log('✗',name,'\n ',e.message); } };

await test('без точек тело брони прежнее — meeting/alighting нет', async () => {
  h.reset();
  await book();
  assert.ok(!('meeting' in h.calls[0]) && !('alighting' in h.calls[0]), JSON.stringify(h.calls[0]));
});

await test('ориентир + пояснение уходят как meeting, высадка не задана — alighting нет', async () => {
  h.reset();
  const tree=render(Sheet,{ride,onClose(){}});
  const pickers=byName(tree,'MeetingPointPicker');
  assert.equal(pickers.length,2,'два пикера: посадка и высадка');
  pickers[0].props.onChange({landmark_id:7,note:'синие ворота'});
  await button(render(Sheet,{ride,onClose(){}})).props.onClick();
  assert.deepEqual(h.calls[0].meeting,{landmark_id:7,note:'синие ворота'});
  assert.ok(!('alighting' in h.calls[0]));
});

await test('булавка уходит как alighting с координатами', async () => {
  h.reset();
  const tree=render(Sheet,{ride,onClose(){}});
  const pickers=byName(tree,'MeetingPointPicker');
  pickers[1].props.onChange({lat:54.7,lng:55.9,note:'у школы'});
  await button(render(Sheet,{ride,onClose(){}})).props.onClick();
  assert.deepEqual(h.calls[0].alighting,{lat:54.7,lng:55.9,note:'у школы'});
  assert.ok(!('meeting' in h.calls[0]));
});

await test('clear — ключ не шлём вовсе', async () => {
  h.reset();
  const tree=render(Sheet,{ride,onClose(){}});
  byName(tree,'MeetingPointPicker')[0].props.onChange({clear:true});
  await button(render(Sheet,{ride,onClose(){}})).props.onClick();
  assert.ok(!('meeting' in h.calls[0]));
});


const Picker = await component('src/components/MeetingPointPicker.tsx', 'MeetingPointPicker');
const Actions = await component('src/components/MeetingActions.tsx', 'MeetingActions');
const textOf = node => {
  if (typeof node === 'string') return node;
  return !node || typeof node !== 'object' ? '' : [node.props?.children].flat(Infinity).map(textOf).join(' ');
};
const click = (tree, label) => {
  const node = all(tree).find(n => n.type === 'button' && textOf(n).includes(label));
  assert.ok(node, 'нет кнопки '+label); return node.props.onClick();
};
const flush = async () => { for (let i=0;i<8;i++) await Promise.resolve(); };
const effects = async () => { const cleanups = h.effects.map(fn => fn()); await flush(); return () => cleanups.forEach(fn => typeof fn === 'function' && fn()); };

await test('ориентиры: загрузка, башкирские чипы и новый город заменяет старые', async () => {
  h.reset(); h.lang='ba'; let value=null;
  const onChange=v=>{value=v};
  let props={city:'Уфа',title:'Место',value,onChange};
  click(render(Picker,props),'Место');
  let tree=render(Picker,props);
  assert.ok(textOf(tree).includes('тейәйбеҙ'));
  const cleanup=await effects();
  tree=render(Picker,props);
  assert.ok(textOf(tree).includes('мәсет янында Уфа'));
  click(tree,'мәсет янында Уфа');
  assert.equal(value.landmark_id,7);
  cleanup();
  props={...props,city:'Сибай',value};
  render(Picker,props); await effects();
  tree=render(Picker,{...props,value});
  assert.equal(value,null,'точка прежней остановки очищена');
  assert.ok(textOf(tree).includes('мәсет янында Сибай'));
  assert.ok(!textOf(tree).includes('мәсет янында Уфа'));
});

await test('ошибка ориентиров дает повтор, пустой ответ дает понятный путь на карту', async () => {
  h.reset(); h.lookup=async()=>{throw new Error('offline')};
  const props={city:'Уфа',title:'Место',value:null,onChange(){}};
  click(render(Picker,props),'Место'); render(Picker,props); await effects();
  let tree=render(Picker,props);
  assert.ok(all(tree).some(n=>n.props.role==='alert'));
  click(tree,'Повторить');
  h.lookup=async()=>[]; render(Picker,props); await effects();
  tree=render(Picker,props);
  assert.ok(textOf(tree).includes('Ориентиров пока нет'));
  assert.ok(textOf(tree).includes('На карте'));
});

await test('пояснение без ориентира сохраняется сразу; движение карты сохраняет свежий текст', async () => {
  h.reset(); let value=null;
  const props=()=>({city:'Уфа',title:'Место',value,onChange:v=>{value=v}});
  click(render(Picker,props()),'Место');
  let tree=render(Picker,props());
  all(tree).find(n=>n.type==='input').props.onChange({target:{value:'синие ворота'}});
  assert.equal(value.note,'синие ворота');
  tree=render(Picker,props()); click(tree,'На карте');
  tree=render(Picker,props());
  const move=all(tree).find(n=>n.type==='ymap'||n.type?.name==='YandexMap')?.props.onCenterChange;
  assert.ok(move);
  all(tree).find(n=>n.type==='input').props.onChange({target:{value:'новые ворота'}});
  render(Picker,props());
  move({lat:52.7,lng:58.6});
  assert.deepEqual(value,{lat:52.7,lng:58.6,note:'новые ворота'});
});

await test('старая карта не меняет выбранное место после закрытия, очистки, смены города или выбора ориентира', async () => {
  const coordinate = { lat: 52.7, lng: 58.6 };
  const map = tree => all(tree).find(n => n.type === 'ymap');
  for (const action of ['hide-map', 'close-picker', 'done', 'clear', 'city', 'landmark']) {
    h.reset();
    let value = { ...coordinate, note: 'у ворот' };
    let changes = 0;
    const onChange = next => { value = next; changes++; };
    const props = (city = 'Уфа') => ({ city, title: 'Место', value, onChange });
    click(render(Picker, props()), 'Место');
    render(Picker, props());
    const cleanup = await effects();
    click(render(Picker, props()), 'На карте');
    const tree = render(Picker, props());
    const moveOldMap = map(tree).props.onCenterChange;
    switch (action) {
      case 'hide-map': click(tree, 'На карте'); break;
      case 'close-picker': click(tree, 'Место'); break;
      case 'done': click(tree, 'Готово'); break;
      case 'clear': click(tree, 'Убрать место'); break;
      case 'city': render(Picker, props('Сибай')); break;
      case 'landmark': click(tree, 'у мечети Уфа'); break;
    }
    const expectedChanges = changes;
    moveOldMap({ lat: 54.7, lng: 55.9 });
    assert.equal(changes, expectedChanges, action);
    if (action === 'clear') assert.deepEqual(value, { clear: true });
    if (action === 'landmark') assert.deepEqual(value, { landmark_id: 7, note: 'у ворот' });
    const nextCity = action === 'city' ? 'Сибай' : 'Уфа';
    if (action === 'city') {
      cleanup();
      render(Picker, props(nextCity));
      await effects();
      assert.equal(value, null);
    }
    let nextTree = render(Picker, props(nextCity));
    assert.equal(map(nextTree), undefined, action);
    if (['close-picker', 'done', 'clear'].includes(action)) {
      click(nextTree, 'Место');
      nextTree = render(Picker, props(nextCity));
      assert.equal(map(nextTree), undefined, action);
    }
    click(nextTree, 'На карте');
    const moveNewMap = map(render(Picker, props(nextCity))).props.onCenterChange;
    const changesAfterReopen = changes;
    moveOldMap({ lat: 54.7, lng: 55.9 });
    assert.equal(changes, changesAfterReopen, action);
    moveNewMap(coordinate);
    assert.equal(changes, changesAfterReopen + 1, action);
    assert.equal(value.lat, coordinate.lat);
    assert.equal(value.lng, coordinate.lng);
  }
});

await test('режим заезда требует точку и не предлагает убрать место; обычный пикер прежний', async () => {
  for (const lang of ['ru','ba']) for (const detourMode of [true,false]) {
    h.reset(); h.lang=lang;
    const props={city:'Уфа',title:'Место',value:null,detourMode,onChange(){}};
    let tree=render(Picker,props);
    const optional=lang==='ru'?'По желанию':'Телһәләгең буйынса';
    assert.equal(textOf(tree).includes(optional),!detourMode);
    if (detourMode) assert.ok(textOf(tree).includes(lang==='ru'?'Выбери ориентир или поставь точку на карте':'Билгеле урын һайла йәки картаға нөктә ҡуй'));
    click(tree,'Место');
    tree=render(Picker,{...props,value:{note:'у ворот'}});
    assert.equal(all(tree).find(n=>n.type==='button'&&n.props.className==='btn-primary').props.disabled,detourMode,'пояснение без точки не завершает выбор заезда');
    tree=render(Picker,{...props,value:{landmark_id:7}});
    assert.equal(all(tree).find(n=>n.type==='button'&&n.props.className==='btn-primary').props.disabled,false);
    assert.equal(all(tree).some(n=>n.type==='button'&&textOf(n).includes(lang==='ru'?'Убрать место':'Урынды алып ташлау')),!detourMode);
  }
});

const details={role:'passenger',status:'confirmed',booking_id:73,meeting_version:4,from_city:'Уфа',to_city:'Сибай',meet_lat:54.7,meet_lng:55.9};
await test('до посадки меняются обе точки, в машине только высадка', async () => {
  for (const status of ['pending','confirmed','onboard']) {
    h.reset(); const tree=render(Actions,{details:{...details,status},onChanged(){}});
    assert.equal(textOf(tree).includes('Изменить место посадки'),status!=='onboard');
    assert.ok(textOf(tree).includes('Изменить место высадки'));
  }
});

await test('отказ сохраняет редактор с черновиком, повтор не дублируется, успех закрывает', async () => {
  h.reset(); let changes=0;
  const props={details,onChanged(){changes++}};
  render(Actions,props); await effects();
  click(render(Actions,props),'Изменить место высадки');
  let tree=render(Actions,props);
  byName(tree,'MeetingPointPicker')[0].props.onChange({lat:52.7,lng:58.6,note:'у ворот'});
  let reject;
  h.propose=()=>new Promise((_,no)=>{reject=no});
  tree=render(Actions,props);
  click(tree,'Предложить водителю'); click(tree,'Предложить водителю');
  assert.equal(h.calls.length,1);
  assert.ok(all(render(Actions,props)).find(n=>n.type==='button'&&textOf(n).includes('Предложить водителю')).props.disabled);
  reject(new Error('offline')); await flush();
  tree=render(Actions,props);
  assert.deepEqual(byName(tree,'MeetingPointPicker')[0].props.value,{lat:52.7,lng:58.6,note:'у ворот'});
  assert.ok(all(tree).some(n=>n.props.role==='alert'));
  assert.equal(changes,0);
  h.propose=async()=>({});
  click(tree,'Предложить водителю'); await flush();
  assert.equal(byName(render(Actions,props),'MeetingPointPicker').length,0);
  assert.equal(changes,1);
  assert.deepEqual(h.calls[1].slice(0,4),[73,'dropoff',{lat:52.7,lng:58.6,note:'у ворот'},4]);
  assert.ok(h.calls[1][5].signal instanceof AbortSignal);
});

await test('из деталей через редактор пояснения ориентир сохраняет свой id при отправке', async () => {
  for (const kind of ['pickup','dropoff']) {
    h.reset();
    const props={details:{...details,meet_landmark_id:17,alight_landmark_id:18},onChanged(){}};
    render(Actions,props); await effects();
    click(render(Actions,props),kind==='pickup'?'Изменить место посадки':'Изменить место высадки');
    const pickerProps=byName(render(Actions,props),'MeetingPointPicker')[0].props;
    assert.equal(pickerProps.value.landmark_id,kind==='pickup'?17:18);
    const actionState=h.states, actionRefs=h.refs;
    h.states=[];h.refs=[];
    click(render(Picker,pickerProps),pickerProps.title);
    const picker=render(Picker,pickerProps);
    all(picker).find(n=>n.type==='input').props.onChange({target:{value:'новое пояснение'}});
    h.states=actionState;h.refs=actionRefs;
    click(render(Actions,props),'Предложить водителю');await flush();
    assert.equal(h.calls[0][1],kind);
    assert.equal(h.calls[0][2].landmark_id,kind==='pickup'?17:18);
    assert.equal(h.calls[0][2].note,'новое пояснение');
  }
});

const DriverAnswer=await component('src/components/DriverProposalAnswer.tsx','DriverProposalAnswer');
const PassengerCap=await component('src/components/PassengerDetourCap.tsx','PassengerDetourCap');
await test('ответ водителя: удержанный запрос не дублируется; ошибка видна и повторяет тот же выбор RU/BA', async () => {
  for (const lang of ['ru','ba']) {
    h.reset();h.lang=lang;let changes=0, reject;
    const b={booking_id:42,status:'confirmed',meeting_version:3,meeting_proposal:{proposal_id:'p42',kind:'pickup'}};
    const props={b,onDone(){changes++}};
    h.answer=()=>new Promise((_,no)=>{reject=no});
    const leave=lang==='ru'?'Оставить прежнее':'Иҫкене ҡалдырыу';
    const tree=render(DriverAnswer,props); await effects();
    click(tree,leave);click(tree,leave);
    assert.equal(h.calls.length,1);
    assert.ok(all(render(DriverAnswer,props)).filter(n=>n.type==='button').every(n=>n.props.disabled));
    reject(new Error('offline'));await flush();
    let failed=render(DriverAnswer,props);
    assert.ok(all(failed).some(n=>n.props.role==='alert'));
    assert.ok(textOf(failed).includes(lang==='ru'?'Не получилось отправить ответ':'Яуапты ебәреп булманы'));
    assert.equal(changes,0);
    h.answer=async()=>({});
    click(failed,lang==='ru'?'Повторить':'Ҡабатлау');await flush();
    assert.equal(h.calls.length,2);
    assert.deepEqual(h.calls[1].slice(0,4),[42,'p42',3,false]);
    assert.ok(h.calls[1][4].signal instanceof AbortSignal);
    assert.equal(changes,1);
  }
});
await test('старое предложение водителю показывает отказ и перечитывает кабинет', async () => {
  h.reset();let changes=0;
  const stale=new h.ApiError(409,'Место изменилось','meeting_point_stale');
  h.answer=async()=>{throw stale};
  const tree=render(DriverAnswer,{b:{booking_id:42,status:'confirmed',meeting_version:3,meeting_proposal:{proposal_id:'p42',kind:'pickup'}},onDone(){changes++}});
  await effects();
  click(tree,'Согласиться');await flush();
  assert.equal(changes,1);
});

await test('clear и обычное предложение показывают разные последствия: RU/BA, посадка/высадка', async () => {
  for (const lang of ['ru','ba']) for (const kind of ['pickup','dropoff']) for (const clear of [true,false]) {
    h.reset();h.lang=lang;
    const props={b:{booking_id:42,status:'confirmed',meeting_version:3,meeting_proposal:{proposal_id:'p42',kind,point:{clear,lat:52.7,lng:58.6,note:'Пояснение'}}},onDone(){}};
    const tree=render(DriverAnswer,props); await effects();
    const title=clear
      ? kind==='pickup' ? (lang==='ru'?'Пассажир просит убрать точное место посадки':'Пассажир ултырыуҙың теүәл урынын алып ташлауҙы һорай') : (lang==='ru'?'Пассажир просит убрать точное место высадки':'Пассажир төшөүҙең теүәл урынын алып ташлауҙы һорай')
      : kind==='pickup' ? (lang==='ru'?'Пассажир просит встретиться в другом месте':'Пассажир башҡа урында осрашыуҙы һорай') : (lang==='ru'?'Пассажир просит высадить в другом месте':'Пассажир башҡа урында төшөрөүҙе һорай');
    const explanation=kind==='pickup' ? (lang==='ru'?'Точную точку и пояснение уберём. Место посадки по маршруту останется прежним; детали можно уточнить в чате.':'Теүәл нөктәне һәм аңлатманы алып ташлаясаҡбыҙ. Маршрут буйынса ултырыу урыны үҙгәрмәй; ентеклектәрҙе чатта асыҡларға мөмкин.') : (lang==='ru'?'Точную точку и пояснение уберём. Место высадки по маршруту останется прежним; детали можно уточнить в чате.':'Теүәл нөктәне һәм аңлатманы алып ташлаясаҡбыҙ. Маршрут буйынса төшөү урыны үҙгәрмәй; ентеклектәрҙе чатта асыҡларға мөмкин.');
    assert.ok(textOf(tree).includes(title));
    assert.equal(textOf(tree).includes(explanation),clear);
    assert.equal(textOf(tree).includes('Пояснение'),!clear);
     assert.equal(byName(tree, 'MeetingMapButton').length, clear ? 0 : 1);
    if (clear) {
      click(tree,lang==='ru'?'Согласиться':'Ризалашыу');await flush();
      assert.deepEqual(h.calls[0].slice(0,4),[42,'p42',3,true]);
    }
  }
});

const MeetingMap = await component('src/components/MeetingMapButton.tsx', 'MeetingMapButton');
await test('навигатор открывается только для свежего места участника; пауза, смена и обрыв оставляют на экране', async () => {
  const opened = [];
  const originalWindow = globalThis.window;
  globalThis.window = { location: { assign: value => opened.push(value) } };
  try {
    for (const role of ['driver', 'passenger']) {
      for (const change of ['open', 'paused', 'changed', 'offline']) {
        h.reset(); opened.length = 0;
        const props = { bookingId: 42, role, version: 3, kind: 'pickup', lat: 52.7, lng: 58.6,
          label: 'На карте →', onChanged() {} };
        h.details = async (id, signal) => {
          assert.equal(id, 42);
          assert.ok(signal instanceof AbortSignal);
          if (change === 'offline') throw new Error('offline');
          return { booking_id: id, role, status: 'confirmed', meeting_version: change === 'changed' ? 4 : 3,
            meet_lat: 52.7, meet_lng: 58.6, paused_points: change === 'paused' ? ['pickup'] : [] };
        };
        const tree = render(MeetingMap, props); await effects();
        click(tree, props.label); await flush();
        assert.equal(opened.length, change === 'open' ? 1 : 0);
        if (change !== 'open') assert.ok(all(render(MeetingMap, props)).some(n => n.props.role === 'alert'));
      }
    }
  } finally {
    globalThis.window = originalWindow;
  }
});

const PassengerDetour = await component('src/components/PassengerDetourActions.tsx', 'PassengerDetourActions');

await test('пассажир видит проверенную долю на двух языках и теряет её при новом состоянии', async () => {
  for (const lang of ['ru', 'ba']) {
    h.reset(); h.lang = lang;
    const confirmed_at = '2030-01-02T03:04:05Z';
    const confirmedAgreements = {
      pickup: { proposal_id: 'pickup', proposal_version: 2, fallback: 'Alpha', confirmed_at },
      dropoff: { proposal_id: 'dropoff', proposal_version: 3, fallback: 'Beta', confirmed_at },
    };
    let agreements = confirmedAgreements;
    const fixed = { minimum_status: 'met', split_available: true, maximum_rubles: 74 };
    let contributions = [
      { ...fixed, sides: ['pickup'], share_rubles: 0 },
      { ...fixed, sides: ['dropoff'], share_rubles: 74 },
    ];
    let reads = 0;
    h.detour = async (path, owner, opts) => {
      assert.equal(path, '/bookings/' + details.booking_id + '/detour');
      assert.equal(opts.method, 'GET');
      reads++;
      return { agreements, fallbacks: {}, contributions };
    };
    const props = { details, status: 'confirmed', onChanged() {} };
    const lines = tree => byName(tree, 'FixedDetourShares').flatMap(node =>
      node.type(node.props).map(line => textOf(line).replace(/\s+/g, ' ')));
    render(PassengerDetour, props);
    const cleanup = await effects();
    const labels = lang === 'ru' ? ['Доля заезда · Посадка', 'Доля заезда · Высадка'] :
      ['Өҫтәмә инеү өлөшө · Ултырыу', 'Өҫтәмә инеү өлөшө · Төшөү'];
    assert.deepEqual(lines(render(PassengerDetour, props)), [labels[0] + ' · 0 ₽', labels[1] + ' · 74 ₽']);
    assert.equal(reads, 1);
    assert.equal(h.calls.length, 0);

    contributions = [{ ...fixed, sides: ['dropoff', 'pickup'], share_rubles: 28 }];
    h.interval(); await flush();
    const joint = lang === 'ru' ? 'Доля заезда · Обе точки' : 'Өҫтәмә инеү өлөшө · Ике урын';
    assert.deepEqual(lines(render(PassengerDetour, props)), [joint + ' · 28 ₽']);
    assert.deepEqual(lines(render(PassengerDetour, { ...props, status: 'onboard' })), []);
    const changed = { ...details, meeting_version: details.meeting_version + 1 };
    assert.deepEqual(lines(render(PassengerDetour, { ...props, details: changed })), []);
    for (const phase of ['departed', 'arriving']) {
      const inProgress = { ...props, phase };
      const before = reads;
      assert.deepEqual(lines(render(PassengerDetour, inProgress)), []);
      const cleanupPhase = await effects();
      assert.equal(reads, before + 1);
      assert.deepEqual(lines(render(PassengerDetour, inProgress)), []);
      cleanupPhase();
    }

    render(PassengerDetour, props);
    contributions = [];
    h.interval(); await flush();
    assert.deepEqual(lines(render(PassengerDetour, props)), []);

    contributions = [{ ...fixed, sides: ['dropoff', 'pickup'], share_rubles: 28 }];
    h.interval(); await flush();
    assert.deepEqual(lines(render(PassengerDetour, props)), [joint + ' · 28 ₽']);

    agreements = { ...agreements, pickup: {} };
    h.interval(); await flush();
    assert.deepEqual(lines(render(PassengerDetour, props)), []);
    agreements = confirmedAgreements;
    h.interval(); await flush();
    assert.deepEqual(lines(render(PassengerDetour, props)), [joint + ' · 28 ₽']);
    h.detour = async () => { throw new Error('offline'); };
    h.interval(); await flush();
    assert.deepEqual(lines(render(PassengerDetour, props)), []);
    cleanup();
  }
});

await test('при подготовке к раннему выезду показывается выбор по своей брони, после согласия статус перечитан: RU/BA', async () => {
  for (const lang of ['ru', 'ba']) {
    h.reset(); h.lang = lang;
    const previews = [];
    let pending = true;
    let unavailable = false;
    h.detour = async () => ({ agreements: {}, fallbacks: {}, shortfall_cancel_available: pending,
      shortfall_cover_consent_enabled: pending, shortfall_junction_sides: pending ? ['pickup'] : [] });
    h.departurePreparation = async (id, owner, signal) => {
      assert.equal(id, details.booking_id);
      assert.equal(owner.userId, 1);
      assert.ok(signal instanceof AbortSignal);
      if (unavailable) throw new Error("offline");
      return { preparation_id: 4, choice_pending: pending, shortfalls: [
        { sides: ['pickup'], confirmed_travelers: 1, minimum_travelers: 2 },
      ] };
    };
    let cancellations = 0;
    const props = { details, status: 'confirmed', onChanged() {}, onCancelShortfall() { cancellations++; },
      onShortfallJunction() {}, readJunctionPreview: async (id, signal, side) => {
        previews.push(side);
        return { bookingId: id, side, sideExplicit: true, meetingVersion: details.meeting_version, stop: 'Alpha' };
      } };
    render(PassengerDetour, props);
    const cleanup = await effects();
    const tree = render(PassengerDetour, props);
    const message = lang === 'ru' ? 'Водитель готовит ранний выезд' : 'Йөрөтөүсе иртә юлға сығырға әҙерләнә';
    assert.ok(textOf(tree).includes(message));
    assert.deepEqual(previews, ['pickup']);
    click(tree, lang === 'ru' ? 'Отменить бронь без штрафа' : 'Бронде штрафһыҙ кире алырға');
    assert.equal(cancellations, 1);
    const cover = all(tree).find(node => node.type === 'shortfall-cover-consent');
    assert.equal(cover.props.advertised, true);
    unavailable = true;
    await h.interval();
    const unverified = render(PassengerDetour, props);
    assert.ok(textOf(unverified).includes(message));
    assert.equal(all(unverified).find(node => node.type === 'shortfall-cover-consent').props.disabled, true);
    assert.ok(all(unverified).some(node => node.props?.role === 'alert'));
    unavailable = false;
    pending = false;
    cover.props.onAccepted();
    await flush();
    const settled = render(PassengerDetour, props);
    assert.ok(!textOf(settled).includes(message));
    assert.equal(all(settled).find(node => node.type === 'shortfall-cover-consent').props.advertised, false);
    assert.deepEqual(previews, ['pickup', 'pickup']);
    cleanup();
  }
});

await test('при недоборе посадка и высадка выбираются отдельно по свежим условиям: RU/BA', async () => {
  for (const lang of ['ru', 'ba']) {
    h.reset(); h.lang = lang;
    const reads = [], opened = [];
    let meetingVersion = details.meeting_version;
    let sides = ['dropoff', 'pickup'];
    h.detour = async () => ({ agreements: {}, fallbacks: {}, shortfall_junction_sides: sides });
    const props = {
      details, status: 'confirmed', onChanged() {},
      onShortfallJunction: terms => opened.push([terms.side, terms.meetingVersion]),
      readJunctionPreview: async (id, signal, side) => {
        assert.equal(id, details.booking_id);
        reads.push(side);
        return { bookingId: id, side, sideExplicit: true, meetingVersion, stop: side === 'pickup' ? 'Alpha' : 'Beta' };
      },
    };
    const junctionButtons = tree => all(tree).filter(node => node.props?.['data-shortfall-junction-side']);
    render(PassengerDetour, props); const cleanup = await effects();
    let tree = render(PassengerDetour, props);
    const pickupLabel = lang === 'ru' ? 'Запасная остановка для посадки' : 'Ултырыу өсөн запас туҡталыш';
    const dropoffLabel = lang === 'ru' ? 'Запасная остановка для высадки' : 'Төшөү өсөн запас туҡталыш';
    assert.deepEqual(reads, ['pickup', 'dropoff']);
    assert.deepEqual(junctionButtons(tree).map(textOf), [pickupLabel, dropoffLabel]);
    click(tree, pickupLabel);
    cleanup();

    sides = ['dropoff'];
    const nextProps = { ...props, details: { ...details, meeting_version: ++meetingVersion } };
    assert.equal(junctionButtons(render(PassengerDetour, nextProps)).length, 0);
    const cleanupNext = await effects();
    tree = render(PassengerDetour, nextProps);
    assert.deepEqual(reads, ['pickup', 'dropoff', 'dropoff']);
    assert.deepEqual(junctionButtons(tree).map(textOf), [dropoffLabel]);
    click(tree, dropoffLabel);
    assert.deepEqual(opened, [['pickup', details.meeting_version], ['dropoff', meetingVersion]]);
    cleanupNext();
  }
});

await test('полный вклад требует точный признак и текущую подтверждённую бронь', async () => {
  for (const [available, phase, status, expected] of [
    [undefined, undefined, 'confirmed', false],
    ['true', undefined, 'confirmed', false],
    [true, 'departed', 'confirmed', false],
    [true, 'arriving', 'confirmed', false],
    [true, undefined, 'onboard', false],
    [true, undefined, 'confirmed', true],
  ]) {
    h.reset();
    h.detour = async () => ({ agreements: {}, fallbacks: {}, shortfall_cover_consent_enabled: available });
    const props = { details, status, phase, onChanged() {} };
    render(PassengerDetour, props);
    const cleanup = await effects();
    const control = all(render(PassengerDetour, props)).find(node => node.type === 'shortfall-cover-consent');
    assert.equal(control.props.advertised, expected);
    assert.equal(control.props.version, details.meeting_version);
    cleanup();
  }
});

await test('отмена при недоборе видна только по строгому true и вызывает штатный диалог: RU/BA', async () => {
  for (const lang of ['ru', 'ba']) for (const available of [undefined, false, 1, 'true', true]) {
    h.reset(); h.lang = lang; let opened = 0;
    h.detour = async () => ({ agreements: {}, fallbacks: {}, shortfall_cancel_available: available });
    const props = { details, status: 'confirmed', onChanged() {}, onCancelShortfall() { opened++; } };
    render(PassengerDetour, props); const cleanup = await effects();
    const tree = render(PassengerDetour, props);
    const label = lang === 'ru' ? 'Отменить бронь без штрафа' : 'Бронде штрафһыҙ кире алырға';
    const buttons = all(tree).filter(node => node.type === 'button' && textOf(node) === label);
    assert.equal(buttons.length, available === true ? 1 : 0);
    if (available === true) { click(tree, label); assert.equal(opened, 1); }
    assert.equal(h.calls.length, 0, 'открытие не отправляет команду заезда');
    cleanup();
  }
  h.reset();
  h.detour = async () => ({ agreements: {}, fallbacks: {}, shortfall_cancel_available: true });
  const props = { details, status: 'onboard', onChanged() {}, onCancelShortfall() {} };
  render(PassengerDetour, props); const cleanup = await effects();
  assert.ok(!textOf(render(PassengerDetour, props)).includes('Отменить бронь без штрафа'));
  cleanup();
});

await test('пустой заезд показывает недоступность, обновление и загрузку на двух языках', async () => {
  for (const lang of ['ru','ba']) {
    h.reset(); h.lang=lang;
    let reads=0, finish;
    h.detour=async(path,owner,opts)=>{
      assert.equal(opts.method,'GET'); reads++;
      if (reads===1) return {agreements:{},fallbacks:{}};
      return new Promise(resolve=>{finish=resolve});
    };
    const props={details,status:'confirmed',onChanged(){}};
    render(PassengerDetour,props); const cleanup=await effects();
    let tree=render(PassengerDetour,props);
    assert.ok(textOf(tree).includes(lang==='ru'?'Сейчас заезд недоступен':'Әле өҫтәмә инеү мөмкин түгел'));
    click(tree,lang==='ru'?'Обновить заезд':'Өҫтәмә инеүҙе яңыртыу');
    tree=render(PassengerDetour,props);
    assert.ok(textOf(tree).includes(lang==='ru'?'Обновляем заезд…':'Өҫтәмә инеүҙе яңыртабыҙ…'));
    assert.ok(all(tree).filter(n=>n.type==='button').every(n=>n.props.disabled));
    finish({agreements:{},fallbacks:{pickup:'Уфа'},request_fallbacks:{pickup:'Уфа'}}); await flush();
    tree=render(PassengerDetour,props);
    assert.equal(reads,2);
    assert.ok(textOf(tree).includes(lang==='ru'?'Предложить заезд':'Өҫтәмә инеү тәҡдим итеү'));
    cleanup();
  }
});

await test('фоновое чтение не мигает и не блокирует форму; ошибка заменяет пустое состояние', async () => {
  for (const empty of [true,false]) {
    h.reset(); let reject;
    h.detour=async()=>({agreements:{},request_fallbacks:empty?{}:{pickup:'Уфа'}});
    const props={details,status:'confirmed',onChanged(){}};
    render(PassengerDetour,props);const cleanup=await effects();
    render(PassengerDetour,props);
    h.detour=()=>new Promise((resolve,fail)=>{reject=fail});
    void h.interval();
    let tree=render(PassengerDetour,props);
    assert.ok(!textOf(tree).includes('Обновляем заезд'));
    assert.ok(all(tree).filter(n=>n.type==='button').every(n=>!n.props.disabled));
    reject(new Error('offline')); await flush();
    tree=render(PassengerDetour,props);
    assert.ok(textOf(tree).includes('Не получилось загрузить заезд'));
    assert.ok(!textOf(tree).includes('Сейчас заезд недоступен'));
    assert.ok(!textOf(tree).includes('Обновить заезд'));
    assert.equal(all(tree).filter(n=>n.type==='button'&&textOf(n).includes('Повторить')).length,1);
    cleanup();
  }
});

await test('404 старого сервера скрывает заезд, ошибка чтения показывает общий текст и повтор', async () => {
  for (const status of [404,503]) {
    h.reset();
    h.detour=async()=>{throw new h.ApiError(status,'server read detail')};
    const props={details,status:'confirmed',onChanged(){}};
    render(PassengerDetour,props); const cleanup=await effects();
    let tree=render(PassengerDetour,props);
    if (status===404) {
      assert.equal(textOf(tree).trim(),"");
      assert.equal(all(tree).filter(node=>node.type==="button").length,0);
      assert.equal(byName(tree, 'JointDetourCapActions')[0].props.expectedScope, null);
      assert.equal(all(tree).find(node => node.type === 'shortfall-cover-consent').props.advertised, false);
    }
    else {
      assert.ok(textOf(tree).includes('Не получилось загрузить заезд'));
      assert.ok(!textOf(tree).includes('server read detail'));
      h.detour=async()=>({agreements:{},fallbacks:{}});
      click(tree,'Повторить'); await flush();
      tree=render(PassengerDetour,props);
      assert.ok(textOf(tree).includes('Сейчас заезд недоступен'));
    }
    cleanup();
  }
});

await test('закрытие потерянной команды очищает черновик и ошибку без новых записей', async () => {
  for (const kind of ['proposal','fulfillment']) {
    h.reset();
    let writes=0, changed=0, readbacks=0;
    const term={proposal_id:'agreed',proposal_version:3,fallback:'Уфа',confirmed_at:'2030-01-01'};
    const data=kind==='proposal'
      ? {agreements:{},fallbacks:{pickup:'Уфа'},request_fallbacks:{pickup:'Уфа'}}
      : {agreements:{pickup:term},fallbacks:{},fulfillable:['pickup'],boarding_at:'2030-01-01T10:00:00'};
    h.detour=async(path,owner,opts)=>{
      if (opts.method==='POST') {writes++;throw new h.ApiError(408,'Точный ответ сервера')}
      if (path.endsWith('/details')) {readbacks++;throw new Error('readback offline')}
      return data;
    };
    const props={details,status:kind==='proposal'?'confirmed':'onboard',onChanged(){changed++}};
    render(PassengerDetour,props); const cleanup=await effects();
    if (kind==='proposal') {
      click(render(PassengerDetour,props),'Предложить заезд');
      const picker=byName(render(PassengerDetour,props),'MeetingPointPicker')[0];
      assert.equal(picker.props.detourMode,true);
      picker.props.onChange({landmark_id:17});
      click(render(PassengerDetour,props),'Предложить заезд');
    } else click(render(PassengerDetour,props),'Подтвердить выполнение');
    await flush();
    let tree=render(PassengerDetour,props);
    assert.ok(textOf(tree).includes('Точный ответ сервера'));
    assert.ok(textOf(tree).includes('Повторить'));
    const before=changed;
    click(tree,'Закрыть'); await flush();
    tree=render(PassengerDetour,props);
    assert.equal(writes,1,'закрытие не повторяет запись');
    assert.equal(changed,before+1,'запрашиваем актуальную бронь');
    assert.equal(readbacks,kind==='proposal'?1:0);
    assert.ok(!textOf(tree).includes('Точный ответ сервера'));
    assert.ok(!textOf(tree).includes('Закрыть'));
    assert.ok(!textOf(tree).includes('Повторить'));
    assert.equal(byName(tree,'MeetingPointPicker').length,0,'черновик закрыт');
    if (kind==='proposal') {
      const pending={...props,details:{...details,meeting_version:5,meeting_proposal:{proposal_id:'saved',detour_fallback:'Уфа'}}};
      tree=render(PassengerDetour,pending);
      assert.ok(!textOf(tree).includes('Предложить заезд'),'активное предложение запрещает новый черновик');
    }
    cleanup();
  }
});

await test('устаревшее чтение после обновления не возвращает прежние действия', async () => {
  h.reset(); let finish;
  h.detour=()=>new Promise(resolve=>{finish=resolve});
  const props={details,status:'confirmed',onChanged(){}};
  render(PassengerDetour,props); const cleanup=await effects();
  render(PassengerDetour,{...props,details:{...details,meeting_version:5}});
  finish({agreements:{},request_fallbacks:{pickup:'old'}}); await flush();
  const tree=render(PassengerDetour,{...props,details:{...details,meeting_version:5}});
  assert.ok(!textOf(tree).includes('Предложить заезд'));
  cleanup();
});

await test('пассажир видит запасную остановку и повторяет запрос с прежним ID после 408', async () => {
  h.reset();
  const fallback = 'Уфа';
  const writes = [];
  const props = { details: { ...details, route_detour:true }, status: 'confirmed', onChanged(){} };
  h.detour = async (path, owner, opts) => {
    assert.deepEqual(owner,{generation:'same-session',userId:1});
    assert.ok(opts.signal instanceof AbortSignal);
    if (path.endsWith('/detour')) return { fallbacks: { pickup: fallback }, agreements: {}, request_fallbacks: { pickup: fallback }, fulfillable: [] };
    if (path.endsWith('/details')) {
      if (writes.length === 1) throw new Error('readback offline');
      return props.details;
    }
    assert.ok(path.endsWith('/meeting-point') && opts.oneShot);
    writes.push(opts.body);
    if (writes.length === 1) throw new h.ApiError(408,'timeout');
    return {};
  };
  render(PassengerDetour,props); const cleanup=await effects();
  click(render(PassengerDetour,props),'Предложить заезд');
  let tree=render(PassengerDetour,props);
  assert.ok(all(tree).find(n=>n.type==='button'&&textOf(n).includes('Предложить заезд')).props.disabled);
  assert.ok(textOf(tree).includes('Запасная остановка'));
  assert.ok(textOf(tree).includes(fallback));
  assert.ok(!all(tree).some(n=>n.type==='select'));
  byName(render(PassengerDetour,props),'MeetingPointPicker')[0].props.onChange({landmark_id:17});
  tree=render(PassengerDetour,props);
  click(tree,'Предложить заезд'); await flush();
  assert.equal(writes.length,1);
  const body=JSON.parse(writes[0]);
  assert.deepEqual(body,{kind:'pickup',point:{landmark_id:17},proposal_id:body.proposal_id,base_version:4,detour_fallback:fallback});
  assert.match(body.proposal_id,/^[0-9a-f-]{36}$/);
  click(render(PassengerDetour,props),'Повторить'); await flush();
  assert.deepEqual(writes,[writes[0],writes[0]]);
  cleanup();
});

await test('башкирское явное согласие водителя и отказ отправляют разные условия', async () => {
  for (const accept of [true,false]) {
    h.reset();h.lang='ba';
    const posts=[];
    h.detour=async(path,owner,opts)=>{
      if(opts.method==='GET') return {agreements:{},fallbacks:{}};
      posts.push({path,body:JSON.parse(opts.body),once:opts.oneShot});return {};
    };
    const b={booking_id:42,status:'confirmed',meeting_version:3,meeting_proposal:{proposal_id:'p42',kind:'pickup',detour_fallback:'Өфө'}};
    const props={b,onDone(){}};
    render(DriverAnswer,props);const cleanup=await effects();
    const tree=render(DriverAnswer,props);
    assert.ok(textOf(tree).includes('Запас туҡталыш'));
    assert.ok(textOf(tree).includes('Ултырыу өсөн өҫтәмә инеү'));
    click(tree,accept?'Өҫтәмә инеүҙе раҫлау':'Иҫкене ҡалдырыу');await flush();
    assert.deepEqual(posts,[{path:'/bookings/42/meeting-point/answer',body:{proposal_id:'p42',base_version:3,accept,...(accept?{confirm_detour:true}:{})},once:true}]);
    cleanup();
  }
});

await test('выполнение отправляет версию и посадку, после потерянного ответа показывает сохранённое', async () => {
  h.reset(); h.lang='ba';
  const term={proposal_id:'p42',proposal_version:3,fallback:'Өфө',confirmed_at:'2030-01-01T09:00:00'};
  const boarding='2030-01-01T10:00:00';
  const posts=[];
  h.detour=async(path,owner,opts)=>{
    if (opts.method==='GET') return { agreements:{ pickup:posts.length?{...term,fulfilled_at:boarding}:term },
      fallbacks:{}, fulfillable:posts.length?[]:['pickup'], boarding_at:boarding };
    assert.equal(path,'/bookings/73/detour/fulfilled');
    assert.equal(opts.oneShot,true);
    posts.push(JSON.parse(opts.body));
    throw new Error('answer lost');
  };
  const props={details:{...details,status:'onboard'},status:'onboard',onChanged(){}};
  render(PassengerDetour,props); const cleanup=await effects();
  click(render(PassengerDetour,props),'Үтәлеүен раҫлау'); await flush();
  assert.deepEqual(posts,[{kind:'pickup',boarding_at:boarding,proposal_id:'p42',proposal_version:3}]);
  const tree=render(PassengerDetour,props);
  assert.ok(textOf(tree).includes('Үтәлеүе раҫланды'));
  assert.ok(!textOf(tree).includes('Ҡабатлау'));
  cleanup();
});

await test('потеря ответа водителю перечитывает тот же заезд и не отправляет согласие снова', async () => {
  h.reset();
  let reloads=0;
  const paths=[];
  h.detour=async(path,owner,opts)=>{
    paths.push(path);
    if (opts.method==='POST') throw new Error('answer lost');
    if (path.endsWith('/details')) return {role:'driver',meeting_version:4,meeting_proposal:null};
    return {agreements:{pickup:{proposal_id:'p42',proposal_version:3,fallback:'Уфа'}}};
  };
  const b={booking_id:42,status:'confirmed',meeting_version:3,meeting_proposal:{proposal_id:'p42',kind:'pickup',detour_fallback:'Уфа'}};
  const props={b,onDone(){reloads++}};
  render(DriverAnswer,props);const cleanup=await effects();
  click(render(DriverAnswer,props),'Подтвердить заезд');await flush();
  assert.equal(render(DriverAnswer,props),null);
  assert.deepEqual(paths,['/bookings/42/detour','/bookings/42/meeting-point/answer','/bookings/42/details','/bookings/42/detour']);
  assert.equal(reloads,1);
  cleanup();
});

const paidBooking = {
  booking_id: 42, status: 'confirmed', meeting_version: 3,
  meeting_proposal: {proposal_id: 'p42', kind: 'pickup', detour_fallback: 'Уфа'},
};
const paidScope = {proposal_id: 'p42', base_version: 3};
const paidOffer = {
  offer_id: 'x'.repeat(24), maximum_rubles: 0, proposal_version: 3,
  expires_at: '2030-01-01T09:00:00.120000', passenger_confirmed: false,
};
const paidPath = '/bookings/42/meeting-point/detour-cap';
const paidReceipt = {
  offer_id: paidOffer.offer_id, maximum_rubles: paidOffer.maximum_rubles,
  proposal_version: paidOffer.proposal_version, kind: 'pickup',
};
const passengerProps = {
  bookingId: 42, proposalId: 'p42', version: 3, kind: 'pickup',
  owner: {generation: 'same-session', userId: 1},
};
const absentCap = () => new h.ApiError(409,'unavailable','detour_cap_unavailable');
const action = (tree,label) => all(tree).find(n => n.type === 'button' && textOf(n) === label);

await test('пассажир восстанавливает нулевую оферту и проверяет квитанцию при двух потерянных ответах', async () => {
  h.reset();
  let complete = 0;
  let offered = false;
  let accepted = false;
  const posts = [];
  h.detour = async (path,owner,opts) => {
    assert.equal(owner.userId,1);
    if (path === '/bookings/42/detour') return {cap_mode:'required'};
    if (path.startsWith(paidPath+'?')) {
      assert.equal(path,paidPath+'?proposal_id=p42&base_version=3');
      if (accepted) throw new Error('pending read also lost');
      if (offered) return paidOffer;
      throw absentCap();
    }
    if (path === paidPath+'/receipts/'+paidOffer.offer_id) return paidReceipt;
    assert.equal(opts.method,'POST');
    assert.equal(opts.oneShot,true);
    posts.push({path, body:JSON.parse(opts.body)});
    if (path.endsWith('/quote')) offered = true;
    if (path.endsWith('/accept')) accepted = true;
    throw new Error('answer lost');
  };
  const props = {...passengerProps,onChanged(){ complete++; }};
  render(PassengerCap,props); const cleanup = await effects();
  click(render(PassengerCap,props),'Узнать максимум за заезд'); await flush(); await flush();
  const shown = render(PassengerCap,props);
  assert.ok(textOf(shown).includes('0 ₽'));
  click(shown,'Согласиться с максимумом'); await flush(); await flush();
  assert.equal(render(PassengerCap,props),null);
  assert.equal(complete,1);
  assert.deepEqual(posts,[
    { path:paidPath+'/quote',body:paidScope },
    { path:paidPath+'/accept',body:{...paidScope,offer_id:paidOffer.offer_id,maximum_rubles:0} },
  ]);
  cleanup();
});

await test('водитель сохраняет исходный максимум при ручном повторе и проверяет точную квитанцию', async () => {
  h.reset();
  let saved = 0;
  const posts = [];
  h.detour = async (path,owner,opts) => {
    if (path === '/bookings/42/detour') return {cap_mode:'required'};
    if (path.startsWith(paidPath+'?')) return {...paidOffer,passenger_confirmed:true};
    if (path.endsWith('/details')) return {
      role:'driver',meeting_version:3,meeting_proposal:paidBooking.meeting_proposal,
    };
    if (path === paidPath+'/receipts/'+paidOffer.offer_id) {
      if (posts.length === 2) return paidReceipt;
      throw new h.ApiError(404,'unavailable','detour_cap_unavailable');
    }
    assert.equal(path,'/bookings/42/meeting-point/answer');
    assert.equal(opts.oneShot,true);
    posts.push(opts.body);
    throw new Error('answer lost');
  };
  const props={b:paidBooking,onDone(){saved++;}};
  render(DriverAnswer,props);const cleanup=await effects();
  const loaded=render(DriverAnswer,props);
  assert.ok(textOf(loaded).includes('0 ₽'));
  click(loaded,'Подтвердить заезд');await flush();await flush();
  assert.equal(saved,0);
  click(render(DriverAnswer,props),'Повторить');await flush();await flush();
  assert.equal(saved,1);
  assert.equal(render(DriverAnswer,props),null);
  assert.deepEqual(posts,[posts[0],posts[0]]);
  assert.deepEqual(JSON.parse(posts[0]),{...paidScope, accept:true, confirm_detour:true,
    cap_offer_id:paidOffer.offer_id,cap_maximum_rubles:0});
  cleanup();
});

await test('неизвестный режим блокирует согласие, а согласованная сумма исчезает после смены аккаунта', async () => {
  h.reset();
  const props={b:paidBooking,onDone(){}};
  h.detour=async(path)=> {
    assert.equal(path,'/bookings/42/detour');
    return {cap_mode:'unexpected'};
  };
  render(DriverAnswer,props);const cleanup=await effects();
  assert.equal(action(render(DriverAnswer,props),'Подтвердить заезд')?.props.disabled,true);
  assert.equal(action(render(DriverAnswer,props),'Оставить прежнее')?.props.disabled,false);
  h.detour=async(path)=> path.startsWith(paidPath+'?')
    ? {...paidOffer,passenger_confirmed:true,maximum_rubles:154} : {cap_mode:'required'};
  click(render(DriverAnswer,props),'Проверить ещё раз');await flush();await flush();
  const ready=render(DriverAnswer,props);
  assert.ok(textOf(ready).includes('154 ₽'));
  h.accountCurrent=false;
  click(ready,'Подтвердить заезд');await flush();
  assert.equal(render(DriverAnswer,props),null);
  cleanup();
});

await test('в текущей одиночной оферте условие снижения показывается рядом с максимумом на двух языках', async () => {
  for (const driver of [false,true]) {
    for (const lang of ['ru','ba']) {
      const copy=lang==='ba'
        ? 'Өҫтәмә инеү сығымдарын бүлешеп булһа, сумма кәмеүе мөмкин.'
        : 'Сумма может уменьшиться, если расходы на заезд получится разделить.';
      for (const sample of [
        {maximum_rubles:154,may_decrease:true,visible:true},
        {maximum_rubles:154},
        {maximum_rubles:154,may_decrease:false},
        {maximum_rubles:154,may_decrease:'true'},
        {maximum_rubles:0,may_decrease:true},
      ]) {
        h.reset(); h.lang=lang;
        const {visible,...offer}=sample;
        h.detour=async(path,owner,opts)=> {
          assert.equal(opts.method,'GET');
          return path.startsWith(paidPath+'?')
            ? {...paidOffer,...offer,passenger_confirmed:driver}
            : {cap_mode:'required'};
        };
        const ui=driver?DriverAnswer:PassengerCap;
        const props=driver?{b:paidBooking,onDone(){}}:{...passengerProps,onChanged(){}};
        render(ui,props);const cleanup=await effects();
        const shown=textOf(render(ui,props));
        assert.ok(shown.includes(sample.maximum_rubles+' ₽'));
        assert.equal(shown.includes(copy),Boolean(visible));
        cleanup();
      }
    }
  }
});

await test('пауза сохраняет согласованный максимум для обоих участников и блокирует новое согласие', async () => {
  for (const driver of [false, true]) {
    h.reset();
    h.detour = async (path, _owner, options) => {
      assert.equal(options.method, 'GET');
      return path.startsWith(paidPath + '?') ? { ...paidOffer, maximum_rubles: 154, passenger_confirmed: true }
        : { cap_mode: 'required' };
    };
    const ui = driver ? DriverAnswer : PassengerCap;
    const props = driver ? { b: { ...paidBooking, meeting_proposal: { ...paidBooking.meeting_proposal, branch_paused: true } }, onDone() {} }
      : { ...passengerProps, paused: true, onChanged() {} };
    render(ui, props);
    const cleanup = await effects();
    const tree = render(ui, props);
    assert.ok(textOf(tree).includes('154 ₽'));
    assert.ok(!action(tree, 'Согласиться с максимумом'));
    if (driver) assert.equal(action(tree, 'Подтвердить заезд')?.props.disabled, true);
    cleanup();
  }
});

await test('пауза предложения не повторяет предупреждение для той же стороны', () => {
  const proposal = { ...paidBooking.meeting_proposal, kind: 'pickup', branch_paused: true };
  for (const paused_points of [['pickup'], ['dropoff']]) {
    h.reset();
    const passenger = render(Actions, {
      details: { ...details, paused_points, meeting_proposal: proposal },
      onChanged() {},
    });
    const passengerKinds = byName(passenger, 'SeasonalDetourNotice').map(node => node.props.kind);
    assert.deepEqual(passengerKinds, paused_points.includes('pickup') ? ['pickup'] : ['dropoff', 'pickup']);

    h.reset();
    const driver = render(DriverAnswer, {
      b: { ...paidBooking, paused_points, meeting_proposal: proposal },
      onDone() {},
    });
    const driverKinds = byName(driver, 'SeasonalDetourNotice').map(node => node.props.kind);
    assert.deepEqual(driverKinds, paused_points.includes('pickup') ? [] : ['pickup']);
  }
});

await test('истёкшая оферта выключает согласие в обеих ролях без отправки', async () => {
  for (const driver of [false,true]) {
    h.reset();
    const posts = [];
    h.detour = async (path,owner,opts) => {
      if (opts.method === 'POST') { posts.push(path); throw new Error('unexpected write'); }
      if (path.startsWith(paidPath+'?')) {
        return {...paidOffer,maximum_rubles:154,may_decrease:true,passenger_confirmed:driver,expires_at:'2000-01-01T00:00:00'};
      }
      return {cap_mode:'required'};
    };
    const ui = driver ? DriverAnswer : PassengerCap;
    const props = driver ? {b:paidBooking,onDone(){}} : {...passengerProps,onChanged(){}};
    render(ui,props); const cleanup = await effects();
    const tree = render(ui,props);
    assert.ok(textOf(tree).includes('Действие больше недоступно'));
    assert.ok(!textOf(tree).includes('Сумма может уменьшиться'));
    assert.ok(action(tree,'Проверить ещё раз'));
    if (driver) {
      const agree = action(tree,'Подтвердить заезд');
      assert.equal(agree?.props.disabled,true);
      agree.props.onClick();
      assert.equal(action(tree,'Оставить прежнее')?.props.disabled,false);
    } else {
      assert.equal(action(tree,'Согласиться с максимумом'),undefined);
    }
    assert.deepEqual(posts,[]);
    cleanup();
  }
});

if (failures) { console.log(`\nПРОВАЛЕНО: ${failures}`); process.exit(1); }
console.log('\nВСЁ СОШЛОСЬ');
