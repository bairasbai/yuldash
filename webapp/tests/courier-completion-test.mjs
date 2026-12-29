import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';
import {all, bundleComponent, button, langMock, mount, ofType, text} from './shallow-harness.mjs';
const root=fileURLToPath(new URL('../',import.meta.url));
const h=globalThis.__completion={};
const hooks=`const h=globalThis.__completion;
export const useState=v=>{const i=h.cursor++;if(!(i in h.slots))h.slots[i]=typeof v==='function'?v():v;return[h.slots[i],n=>h.slots[i]=typeof n==='function'?n(h.slots[i]):n];};
export const useCallback=fn=>fn;
export const useEffect=fn=>{const i=h.cursor++;if(!(i in h.slots)){h.slots[i]=true;h.effects.push(fn);}};
export const useLayoutEffect=useEffect;
export const useSyncExternalStore=(_subscribe,snapshot)=>snapshot();
export const useRef=v=>{const i=h.cursor++;return h.slots[i]??={current:v};};`;
function fixture(name){return `function ${name}(props){return {type:'fixture',props:{...props,fixture:'${name}'}}}`;}
async function loadScreen(file,name){
 const source=await readFile(root+'src/screens/'+file,'utf8'),mocks={};
 for(const [,clause,path] of source.matchAll(/import\s+([\s\S]*?)\s+from\s+"([^"]+)";/g)){
  const names=(clause.match(/\{([\s\S]*?)\}/)?.[1]??'').split(',').map(x=>x.trim()).filter(x=>x&&!x.startsWith('type '));
  const def=path.split('/').at(-1).replace(/\W/g,'');mocks[path]=`export default ${fixture(def)}\n`+names.map(n=>'export '+fixture(n)).join('\n');
 }
 if(!mocks['../components/parcelUi'].includes('function StatusPillParcel'))mocks['../components/parcelUi']+='\nexport '+fixture('StatusPillParcel');
 mocks.react=hooks;mocks['react/jsx-runtime']=`export const Fragment='fragment';export const jsx=(type,props,key)=>({type,props,key}),jsxs=jsx;`;
 mocks['../i18n/lang']=`export const useLang=()=>({lang:'ru',appText:ru=>ru});`;
 mocks['react-router-dom']=`export const useNavigate=()=>()=>{};export const Link='a';`;
 mocks['../auth/AuthProvider']=`export const useAuth=()=>({status:'authed',user:{id:9}});`;
 mocks['../utils/sessionCredentials']=`export const subscribeSessionChanges=()=>()=>{};`;
 mocks['../api/parcels']+=`\nexport const fetchCarrying=(signal,recent)=>{globalThis.__completion.requests.push(recent);return Promise.resolve(globalThis.__completion.rows);};
 export const setParcelStatus=async(id,status,code)=>{const h=globalThis.__completion;h.calls.push({id,status,code});if(h.reject)throw Error('wrong code');const next={...h.rows[0],status};h.rows=[next];return next;};`;
 mocks['../api/parcels']=mocks['../api/parcels'].replace('export '+fixture('fetchMyParcels'),'')+'\nexport const fetchMyParcels=async()=>globalThis.__completion.rows;';
 mocks['../api/parcels']=mocks['../api/parcels'].replace('export '+fixture('fetchCarrying'),'').replace('export '+fixture('setParcelStatus'),'').replace('export '+fixture('isCarrying'),`export const isCarrying=s=>['accepted','in_transit','returning'].includes(s);`);
 mocks['../api/client']=`export class ApiError extends Error {};
 export const getSessionGeneration=()=> 'fixture';
 export const getAccountSession=()=>({userId:9,generation:getSessionGeneration()});
 export const isAccountSession=owner=>owner?.userId===9&&owner.generation===getSessionGeneration();`;
 for(const name of ['parcelAttemptFailed','parcelDispute','parcelReturnDone','parcelReturnStart','releaseParcel'])if(!mocks['../api/parcels'].includes('function '+name))mocks['../api/parcels']+='\nexport '+fixture(name);
 for(const name of ['IconArrow','IconFlag','IconWarn'])if(!mocks['../components/Icons'].includes('function '+name))mocks['../components/Icons']+='\nexport '+fixture(name);
 if(mocks['../components/parcelForm']?.includes('function isParcelTerminal'))mocks['../components/parcelForm']=mocks['../components/parcelForm'].replace('export '+fixture('isParcelTerminal'),"export const isParcelTerminal=s=>['delivered','returned','canceled','cancelled'].includes(s);");
 const exposed=new RegExp(`\\bexport\\s+(?:async\\s+)?function\\s+${name}\\b`).test(source)?source:source+`\nexport {${name}};`;
 const result=await build({stdin:{contents:exposed,resolveDir:root+'src/screens',loader:'tsx'},bundle:true,write:false,platform:'node',format:'esm',jsx:'automatic',plugins:[{name:'fixtures',setup(b){b.onResolve({filter:/.*/},a=>{
  if(['/CompletedParcelCard','/ParcelProblemActions','/parcelDispute.js'].some(end=>a.path.endsWith(end)))return undefined;
  const shared=Object.keys(mocks).find(k=>a.path.startsWith('./')&&k.split('/').at(-1)===a.path.split('/').at(-1));if(shared)return{path:shared,namespace:'fixture'};
  if(a.path in mocks)return{path:a.path,namespace:'fixture'};
  if(a.path.startsWith('.')){const n=a.path.split('/').at(-1);mocks[a.path]=`export default ${fixture(n)};`;return{path:a.path,namespace:'fixture'};}
 });b.onLoad({filter:/.*/,namespace:'fixture'},a=>({contents:mocks[a.path],loader:'js'}));}}]});
 return (await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64')))[name];
}
const MineTab=await loadScreen('ParcelsScreen.tsx','MineTab');
const screens=[['professional',await loadScreen('CourierScreen.tsx','CarryOrders')],['rideshare',await loadScreen('ParcelsScreen.tsx','CarryingList')]];
function render(Screen){h.cursor=0;h.effects=[];function visit(n){if(Array.isArray(n))return n.map(visit);if(!n||typeof n!=='object')return n;if(typeof n.type==='function')return visit(n.type(n.props));return{...n,props:{...n.props,children:visit(n.props?.children)}};}const tree=visit({type:Screen,props:{onGoAvailable(){}}});for(const fn of h.effects)fn();return tree;}
function nodes(n){return Array.isArray(n)?n.flatMap(nodes):!n||typeof n!=='object'?[]:[n,...nodes(n.props?.children)];}
const find=(tree,name)=>nodes(tree).find(n=>n.props.fixture===name);
async function reset(Screen,status='in_transit'){Object.assign(h,{slots:[],cursor:0,effects:[],requests:[],calls:[],reject:false,rows:[{id:31,status,sender_id:101,courier_id:9,from_city:'Уфа',to_city:'Бирск',price_kop:30000,delivery_type:'standard'}]});render(Screen);await Promise.resolve();return render(Screen);}
let total=0,failed=0;async function test(name,fn){total++;try{await fn();console.log('PASS '+name);}catch(e){failed++;console.error('FAIL '+name+': '+e.message);}}
for(const [label,Screen] of screens){
 await test(label+' requests recent completed orders',async()=>{await reset(Screen);assert.equal(h.requests[0],true);});
 await test(label+' delivery keeps receipt and sender rating, without active actions',async()=>{let t=await reset(Screen);find(t,'CarryParcelCard').props.onDeliver();t=render(Screen);await find(t,'CodeDialog').props.onSubmit(' 1234 ');t=render(Screen);assert.equal(h.calls[0].code,'1234');assert.equal(find(t,'ParcelReceiptCard')?.props.parcelId,31);assert.equal(find(t,'ParcelRate')?.props.role,'sender');assert.equal(find(t,'CarryParcelCard'),undefined);assert.equal(find(t,'ParcelPhoto'),undefined);});
 for(const status of ['delivered','returned','canceled'])await test(label+' reopens '+status,async()=>{const t=await reset(Screen,status);assert.equal(!!find(t,'ParcelReceiptCard'),status!=='canceled');assert.equal(!!find(t,'ParcelRate'),status==='delivered');assert.ok(nodes(t).some(n=>n.type==='button'&&JSON.stringify(n.props.children).includes('Открыть спор')),'Completed courier must have a dispute action');assert.equal(find(t,'CarryParcelCard'),undefined);});
 await test(label+' correct code answers true and the dialog stays until its exit ends (onClose); wrong code answers false',async()=>{let t=await reset(Screen);find(t,'CarryParcelCard').props.onDeliver();t=render(Screen);const ok=await find(t,'CodeDialog').props.onSubmit('1234');t=render(Screen);assert.equal(ok,true);assert.ok(find(t,'CodeDialog'),'dialog is not cut off at once: it leaves with its own motion');assert.equal(find(t,'CarryParcelCard'),undefined,'the card behind is already updated');find(t,'CodeDialog').props.onClose();t=render(Screen);assert.equal(find(t,'CodeDialog'),undefined,'onClose at the end of the exit removes it');t=await reset(Screen);find(t,'CarryParcelCard').props.onDeliver();h.reject=true;t=render(Screen);assert.equal(await find(t,'CodeDialog').props.onSubmit('bad'),false);});
 await test(label+' wrong delivery code keeps active order and retry dialog',async()=>{let t=await reset(Screen);find(t,'CarryParcelCard').props.onDeliver();h.reject=true;t=render(Screen);await find(t,'CodeDialog').props.onSubmit('bad');t=render(Screen);assert.ok(find(t,'CarryParcelCard'));assert.ok(find(t,'CodeDialog')?.props.error);assert.equal(find(t,'ParcelReceiptCard'),undefined);});
}
await test('sender can cancel an accepted parcel but not one being returned or already returned', async () => {
 for (const status of ['accepted','returning','returned','cancelled']) {
  const tree=await reset(MineTab,status);
  const cancel=nodes(tree).find(n=>n.type==='button'&&JSON.stringify(n.props.children).includes('Отменить'));
  assert.equal(Boolean(cancel),status==='accepted',status);
  if(status==='returned')assert.ok(find(tree,'ParcelReceiptCard'),'returns still have a receipt');
 }
});
for (const lang of ['ru', 'ba']) {
  const AvailableParcels = await bundleComponent('src/components/AvailableParcels.tsx', {
    mocks: {
      '/api/client': 'export const getSessionGeneration = () => globalThis.__sh.available.generation; export class ApiError extends Error { constructor(status, message, code) { super(message); this.status = status; this.code = code; } }',
      '/api/parcels': `import { ApiError } from '../api/client';
        export const fetchAvailableParcels = async () => {
          const fixture = globalThis.__sh.available;
          fixture.reads++;
          if (fixture.reads > 1 && fixture.readError) throw new Error('offline');
          return fixture.rows;
        };
        export const acceptParcel = async (id) => {
          const fixture = globalThis.__sh.available;
          fixture.takes.push(id);
          await fixture.pending;
          if (fixture.status) throw new ApiError(fixture.status, fixture.message, fixture.code);
        };`,
      '/i18n/lang': langMock(lang),
    },
  });

  async function ready(status, message = '') {
    const view = mount(AvailableParcels);
    const fixture = { status, message, generation: "A", reads: 0, takes: [], rows: [{ id: 31 }, { id: 32 }] };
    view.state.available = fixture;
    view.render();
    await view.settle();
    return { view, fixture };
  }

  const cards = (tree) => all(tree).filter(node => node.type === 'AvailableParcelCard');
  const ids = (tree) => cards(tree).map(node => node.props.p.id);
  const feedback = (tree) => all(tree).find(node => node.props.role === 'status');
  const carrying = lang === 'ba' ? '«Йөрөтәм»' : '«Везу»';

  await test(lang + ': a temporary failure preserves the offer and a manual retry can take it', async () => {
    const { view, fixture } = await ready(503);
    await cards(view.tree)[0].props.onTake();
    await view.settle();
    assert.deepEqual(ids(view.tree), [31, 32]);
    assert.ok(text(feedback(view.tree)).includes(carrying));
    assert.equal(fixture.reads, 1);
    assert.deepEqual(fixture.takes, [31]);

    fixture.status = 0;
    await cards(view.tree)[0].props.onTake();
    await view.settle();
    assert.deepEqual(ids(view.tree), [32]);
    assert.equal(feedback(view.tree), undefined);
    assert.deepEqual(fixture.takes, [31, 31]);
  });

  await test(lang + ': a conflict checks availability and removes only an offer missing from the response', async () => {
    const { view, fixture } = await ready(409);
    fixture.rows = [];
    await cards(view.tree)[0].props.onTake();
    await view.settle();
    assert.equal(fixture.reads, 2);
    assert.deepEqual(ids(view.tree), [32]);
    assert.ok(text(feedback(view.tree)).includes(carrying));
    assert.deepEqual(fixture.takes, [31]);
  });

  await test(lang + ': a conflict preserves an offer still listed or when the follow-up read fails', async () => {
    for (const readError of [false, true]) {
      const { view, fixture } = await ready(409);
      fixture.readError = readError;
      await cards(view.tree)[0].props.onTake();
      await view.settle();
      assert.equal(fixture.reads, 2);
      assert.deepEqual(ids(view.tree), [31, 32]);
      assert.ok(text(feedback(view.tree)).includes(carrying));
      assert.deepEqual(fixture.takes, [31]);
    }
    const superseded = await ready(409);
    superseded.fixture.code = 'command_scope_changed';
    await cards(superseded.view.tree)[0].props.onTake();
    await superseded.view.settle();
    assert.deepEqual(ids(superseded.view.tree), [31, 32]);
    assert.equal(superseded.fixture.reads, 1);
  });

  await test(lang + ': a missing delivery is removed and a limit rejection keeps the card', async () => {
    const unavailable = await ready(404);
    await cards(unavailable.view.tree)[0].props.onTake();
    await unavailable.view.settle();
    assert.deepEqual(ids(unavailable.view.tree), [32]);
    const label = lang === 'ba' ? 'Был бандероль инде юҡ.' : 'Посылка больше недоступна.';
    assert.equal(text(feedback(unavailable.view.tree)), label);

    const reason = lang === 'ba' ? 'Лимит тулды.' : 'Лимит исчерпан.';
    const limited = await ready(429, reason);
    await cards(limited.view.tree)[0].props.onTake();
    await limited.view.settle();
    assert.deepEqual(ids(limited.view.tree), [31, 32]);
    assert.equal(text(feedback(limited.view.tree)), reason);
  });

  await test(lang + ': a stale take cannot start a conflict read or act for the next session', async () => {
    const { view, fixture } = await ready(409);
    let finish;
    fixture.pending = new Promise(resolve => { finish = resolve; });
    const first = cards(view.tree)[0];
    const request = first.props.onTake();
    fixture.generation = "B";
    finish();
    await request;
    await first.props.onTake();
    assert.deepEqual(fixture.takes, [31]);
    assert.equal(fixture.reads, 1);
    assert.equal(feedback(await view.settle()), undefined);
    view.unmount();
  });

  await test(lang + ': a pending take blocks a second request for the same delivery', async () => {
    const { view, fixture } = await ready(0);
    let finish;
    fixture.pending = new Promise(resolve => { finish = resolve; });
    const [first, second] = cards(view.tree);
    const requests = [first.props.onTake(), first.props.onTake(), second.props.onTake()];
    await view.settle();
    try {
      assert.deepEqual(fixture.takes, [31, 32]);
      assert.deepEqual(ids(view.tree), [31, 32]);
      assert.ok(cards(view.tree).every(node => node.props.busy));
    } finally {
      finish();
      await Promise.all(requests);
    }
    assert.deepEqual(ids(await view.settle()), []);
  });
}

const Photo = await bundleComponent("src/components/ParcelPhoto.tsx", {
  mocks: {
    "/i18n/lang": langMock(),
    "/api/parcels": `
      export const uploadEvidence = (file, signal) => new Promise((resolve, reject) => {
        (globalThis.__sh.calls.upload ??= []).push({ file, signal, resolve, reject });
      });
    `,
  },
});
const Strip = await bundleComponent("src/components/ParcelPhotoStrip.tsx", {
  mocks: {
    "/i18n/lang": langMock(),
    "/api/admin": `
      export const fetchSecureDoc = (url, signal) => new Promise((resolve) => {
        (globalThis.__sh.calls.read ??= []).push({ url, signal, resolve });
      });
    `,
  },
});

const image = { name: "fixture.png", type: "image/png" };
const source = "/fixture/photo.png";
const objectUrl = "blob:fixture-photo";

function mountUpload() {
  const attached = [];
  const view = mount(Photo, { kind: "pickup", url: null, onReady: (url) => attached.push(url) });
  view.render();
  const { ref, onChange } = ofType(view.tree, "input")[0].props;
  const input = { files: [image], value: "" };
  ref.current = input;
  return {
    view,
    attached,
    input,
    select: () => {
      input.value = image.name;
      onChange({ target: input });
    },
  };
}

function mountShot() {
  const strip = mount(Strip, { pickupUrl: source });
  strip.render();
  const thumb = all(strip.tree).find((node) => typeof node.type === "function" && node.props.url === source);
  const view = mount(thumb.type, thumb.props);
  view.render();
  return view;
}

async function trackRevokes(run) {
  const revoke = URL.revokeObjectURL;
  const revoked = [];
  URL.revokeObjectURL = (url) => revoked.push(url);
  try {
    await run(revoked);
  } finally {
    URL.revokeObjectURL = revoke;
  }
}

await test("два выбора до перерисовки запускают одну загрузку", async () => {
  const { view, attached, select } = mountUpload();
  select();
  select();
  const uploads = view.calls("upload");
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].file, image);
  uploads[0].resolve({ url: source });
  await view.settle();
  assert.deepEqual(attached, [source]);
  view.unmount();
});

await test("выход из формы отменяет загрузку и игнорирует поздний ответ", async () => {
  const { view, attached, select } = mountUpload();
  select();
  const upload = view.calls("upload")[0];
  view.unmount();
  upload.resolve({ url: source });
  await view.settle();
  assert.deepEqual(attached, []);
  assert.equal(upload.signal?.aborted, true);
});

await test("после отказа загрузки можно повторить тот же выбор", async () => {
  const { view, attached, input, select } = mountUpload();
  select();
  view.calls("upload")[0].reject(new Error("fixture upload failed"));
  await view.settle();
  assert.match(text(view.tree), /Фото не загрузилось/u);
  assert.equal(input.value, "");
  select();
  const uploads = view.calls("upload");
  assert.equal(uploads.length, 2);
  uploads[1].resolve({ url: source });
  await view.settle();
  assert.deepEqual(attached, [source]);
  view.unmount();
});

await test("временный URL позднего ответа отзывается после закрытия", async () => {
  await trackRevokes(async (revoked) => {
    const view = mountShot();
    const read = view.calls("read")[0];
    view.unmount();
    assert.equal(read.signal.aborted, true);
    read.resolve(objectUrl);
    await view.settle();
    assert.deepEqual(revoked, [objectUrl]);
  });
});

await test("открытый снимок держит временный URL до размонтирования", async () => {
  await trackRevokes(async (revoked) => {
    const view = mountShot();
    view.calls("read")[0].resolve(objectUrl);
    await view.settle();
    assert.equal(ofType(view.tree, "img")[0].props.src, objectUrl);
    assert.deepEqual(revoked, []);
    view.unmount();
    assert.deepEqual(revoked, [objectUrl]);
  });
});

await test("замена открытого снимка закрывает просмотр даже при возврате того же URL", async () => {
  const view = mount(Strip, { pickupUrl: source, deliveryUrl: "/fixture/other.png" });
  view.render();
  const thumb = all(view.tree).find((node) => typeof node.type === "function" && node.props.url === source);
  const hasDialog = () => all(view.tree).some((node) => node.props?.role === "dialog");
  thumb.props.onOpen(objectUrl);
  await view.settle();
  assert.equal(hasDialog(), true);

  view.props = { ...view.props, pickupUrl: null };
  view.render();
  assert.equal(hasDialog(), false);
  view.props = { ...view.props, pickupUrl: source };
  view.render();
  assert.equal(hasDialog(), false);
  view.unmount();
});

const ParcelProblemActions = await bundleComponent('src/components/ParcelProblemActions.tsx', {
  mocks: {
    '/auth/AuthProvider': 'export const useAuth = () => ({ user: { id: 9 } });',
    '/i18n/lang': langMock('ru'),
    '/api/parcels': [
      'const call = (name, args) => { (globalThis.__sh.calls[name] ??= []).push(args); };',
      'export const parcelAttemptFailed = (...args) => call("parcelAttemptFailed", args);',
      'export const parcelReturnDone = (...args) => call("parcelReturnDone", args);',
      'export const parcelReturnStart = (...args) => call("parcelReturnStart", args);',
      'export const parcelDispute = (...args) => { call("parcelDispute", args); return { id: 19 }; };',
      'export const releaseParcel = (...args) => { call("releaseParcel", args); return globalThis.__completion.releaseResult; };',
    ].join('\n'),
  },
  real: ['/utils/parcelDispute.js'],
});
const attemptTitle = 'Никого нет дома';
const parcelInTransit = { id: 31, status: 'in_transit', courier_id: 9, sender_id: 101 };

await test('failed attempt is available only to the assigned courier after pickup', () => {
  const view = mount(ParcelProblemActions, {
    parcel: { ...parcelInTransit, status: 'accepted' }, role: 'courier', onChanged() {},
  });
  try {
    let tree = view.render();
    assert.equal(button(tree, attemptTitle), undefined);
    assert.ok(button(tree, 'Не смогу везти'));

    view.props.parcel = { ...parcelInTransit, courier_id: 10 };
    assert.equal(button(view.render(), attemptTitle), undefined);
    view.props.parcel = parcelInTransit;
    view.props.role = 'sender';
    assert.equal(button(view.render(), attemptTitle), undefined);
  } finally { view.unmount(); }
});

await test('failed attempt with an empty or trimmed reason is sent once while in transit', async () => {
  for (const [typed, expected] of [['', ''], ['  Никто не открыл  ', 'Никто не открыл']]) {
    let refreshed = 0;
    const view = mount(ParcelProblemActions, {
      parcel: parcelInTransit, role: 'courier', onChanged: () => { refreshed++; },
    });
    try {
      button(view.render(), attemptTitle).props.onClick();
      all(view.render()).find(node => node.type === 'input').props.onChange({ target: { value: typed } });
      const submit = button(view.render(), 'Отметить').props.onClick;
      await Promise.all([submit(), submit()]);
      assert.deepEqual(view.calls('parcelAttemptFailed'), [[31, expected]]);
      assert.equal(refreshed, 1);
      assert.ok(button(view.render(), attemptTitle));
    } finally { view.unmount(); }
  }
});

await test('an open attempt is dismissed on status change and does not restore its draft', async () => {
  const view = mount(ParcelProblemActions, { parcel: parcelInTransit, role: 'courier', onChanged() {} });
  try {
    button(view.render(), attemptTitle).props.onClick();
    all(view.render()).find(node => node.type === 'input').props.onChange({ target: { value: 'Старая причина' } });
    assert.ok(button(view.render(), 'Отметить'));

    view.props.parcel = { ...parcelInTransit, status: 'returning' };
    assert.equal(button(view.render(), 'Отметить'), undefined);
    assert.ok(button(await view.settle(), 'Вернул отправителю'));
    assert.deepEqual(view.calls('parcelAttemptFailed'), []);

    view.props.parcel = parcelInTransit;
    const tree = view.render();
    assert.equal(button(tree, 'Отметить'), undefined);
    button(tree, attemptTitle).props.onClick();
    assert.equal(all(view.render()).find(node => node.type === 'input').props.value, '');
  } finally { view.unmount(); }
});


function reasonField(tree) {
  return all(tree).find(node => node.type === 'input' || node.type === 'textarea');
}

await test('cancelled courier forms never share a reason with the next operation', () => {
  const parcel = { ...parcelInTransit, status: 'accepted' };
  const view = mount(ParcelProblemActions, { parcel, role: 'courier', onChanged() {} });
  try {
    button(view.render(), 'Не смогу везти').props.onClick();
    reasonField(view.render()).props.onChange({ target: { value: 'Черновик снятия' } });
    button(view.render(), 'Всё-таки повезу').props.onClick();
    button(view.render(), 'Везу обратно').props.onClick();
    assert.equal(reasonField(view.render()).props.value, '');

    reasonField(view.render()).props.onChange({ target: { value: 'Черновик возврата' } });
    button(view.render(), 'Отмена').props.onClick();
    button(view.render(), 'Открыть спор').props.onClick();
    assert.equal(reasonField(view.render()).props.value, '');
    assert.deepEqual(view.calls('releaseParcel'), []);
    assert.deepEqual(view.calls('parcelReturnStart'), []);
  } finally { view.unmount(); }
});

await test('release, return and dispute are dismissed when their delivery status changes', async () => {
  const cases = [
    ['accepted', 'in_transit', 'Не смогу везти', 'Снять с себя', 'releaseParcel'],
    ['accepted', 'in_transit', 'Везу обратно', 'Начать возврат', 'parcelReturnStart'],
    ['in_transit', 'delivered', 'Открыть спор', 'Открыть спор', 'parcelDispute'],
  ];
  for (const [from, to, open, submit, method] of cases) {
    const parcel = { ...parcelInTransit, status: from };
    const view = mount(ParcelProblemActions, { parcel, role: 'courier', onChanged() {} });
    try {
      button(view.render(), open).props.onClick();
      reasonField(view.render()).props.onChange({ target: { value: 'Старая причина' } });
      assert.ok(button(view.render(), submit));

      view.props.parcel = { ...parcel, status: to };
      assert.equal(reasonField(view.render()), undefined, open);
      await view.settle();
      view.props.parcel = parcel;
      const tree = view.render();
      assert.equal(reasonField(tree), undefined);
      button(tree, open).props.onClick();
      assert.equal(reasonField(view.render()).props.value, '');
      assert.deepEqual(view.calls(method), []);
    } finally { view.unmount(); }
  }
});

await test('changing the assigned courier dismisses an open form for the same parcel', async () => {
  const view = mount(ParcelProblemActions, { parcel: parcelInTransit, role: 'courier', onChanged() {} });
  try {
    button(view.render(), 'Везу обратно').props.onClick();
    reasonField(view.render()).props.onChange({ target: { value: 'Сообщение курьера' } });
    view.props.parcel = { ...parcelInTransit, courier_id: 10 };
    const tree = view.render();
    assert.equal(reasonField(tree), undefined);
    assert.equal(button(tree, 'Везу обратно'), undefined);
    await view.settle();
    assert.deepEqual(view.calls('parcelReturnStart'), []);
  } finally { view.unmount(); }
});

await test('a late release result does not update a delivery after its status changes and returns', async () => {
  const parcel = { ...parcelInTransit, status: 'accepted' };
  let finish;
  let refreshed = 0;
  h.releaseResult = new Promise(resolve => { finish = resolve; });
  const view = mount(ParcelProblemActions, { parcel, role: 'courier', onChanged() { refreshed++; } });
  try {
    button(view.render(), 'Не смогу везти').props.onClick();
    reasonField(view.render()).props.onChange({ target: { value: 'Запрос из прежнего состояния' } });
    const submitted = button(view.render(), 'Снять с себя').props.onClick();
    assert.deepEqual(view.calls('releaseParcel'), [[31, 'Запрос из прежнего состояния']]);

    view.props.parcel = { ...parcel, status: 'in_transit' };
    view.render();
    view.props.parcel = parcel;
    view.render();
    finish({ ...parcel, status: 'created' });
    await submitted;
    assert.equal(refreshed, 0);
    assert.ok(!text(view.render()).includes('Сняли с заявки'));
  } finally {
    delete h.releaseResult;
    view.unmount();
  }
});



await test('the sender gets the resolved dispute link only for the current delivery', async () => {
  const parcel = { ...parcelInTransit, sender_id: 9, courier_id: 10, status: 'delivered' };
  const view = mount(ParcelProblemActions, { parcel, role: 'sender', onChanged() {} });
  try {
    assert.equal(button(view.render(), 'Везу обратно'), undefined);
    button(view.render(), 'Открыть спор').props.onClick();
    reasonField(view.render()).props.onChange({ target: { value: 'Данные тестового обращения' } });
    await button(view.render(), 'Открыть спор').props.onClick();
    assert.deepEqual(view.calls('parcelDispute'), [[31, { reason: 'Данные тестового обращения', type: 'parcel_damage' }]]);
    assert.ok(all(view.render()).some(node => node.props?.to === '/incidents/19'));

    view.props.parcel = { ...parcel, id: 32 };
    view.render();
    await view.settle();
    assert.ok(!all(view.render()).some(node => node.props?.to === '/incidents/19'));
    assert.ok(!text(view.render()).includes('Спор открыт'));
  } finally { view.unmount(); }
});


for (const [lang, tripLabel, deliveryLabel, unknown, delivered, returning, returned] of [
  ['ru', 'Этап поездки', 'Этап доставки', 'Статус неизвестен', 'Вручено', 'Возврат', 'Возвращено'],
  ['ba', 'Сәфәр этабы', 'Илтеү этабы', 'Статус билдәһеҙ', 'Тапшырылды', 'Кире илтеү', 'Кире бирелде'],
]) {
  const mocks = { '/i18n/lang': langMock(lang) };
  const TaxiTripProgress = await bundleComponent('src/components/TaxiTripProgress.tsx', { mocks });
  const CourierProgress = await bundleComponent('src/components/TaxiTripProgress.tsx', { exportName: 'CourierDeliveryProgress', mocks });
  function progress(view, status) {
    view.props.status = status;
    const outer = view.render();
    const rail = typeof outer?.type === 'function' ? outer.type(outer.props) : outer;
    return rail?.props?.role === 'progressbar' ? rail : undefined;
  }
  await test(lang + ' taxi progress names the current step and shows a neutral unknown status', () => {
    const ride = mount(TaxiTripProgress, { status: 'onboard' });
    assert.equal(progress(ride, 'onboard').props['aria-label'], tripLabel);
    assert.equal(progress(ride, 'onboard').props['aria-valuenow'], 2);
    assert.equal(progress(ride, 'unexpected'), undefined);
    assert.ok(text(ride.tree).includes(unknown));
  });
  await test(lang + ' courier progress names delivery and return outcomes without guessing a step', () => {
    const parcel = mount(CourierProgress, { status: 'delivered' });
    assert.equal(progress(parcel, 'delivered').props['aria-label'], deliveryLabel);
    assert.equal(progress(parcel, 'delivered').props['aria-valuetext'], delivered);
    assert.equal(progress(parcel, 'returning').props['aria-valuetext'], returning);
    assert.equal(progress(parcel, 'returned').props['aria-valuetext'], returned);
    assert.equal(progress(parcel, 'unexpected'), undefined);
  });
}

for (const [lang, unknown, returned] of [
  ['ru', 'Статус неизвестен', 'Вернулась'],
  ['ba', 'Статус билдәһеҙ', 'Кире ҡайтты'],
]) {
  const StatusPill = await bundleComponent('src/components/parcelUi.tsx', {
    exportName: 'StatusPillParcel', mocks: { '/i18n/lang': langMock(lang) },
  });
  await test(lang + ' parcel keeps the known return label and hides raw unknown status', () => {
    const view = mount(StatusPill, { status: 'returned' });
    assert.equal(text(view.render()), returned);
    view.props.status = 'future_delivery_status';
    assert.equal(text(view.render()), unknown);
  });
}

console.log(`Courier completion: ${total-failed}/${total} passed`);if(failed)process.exitCode=1;
