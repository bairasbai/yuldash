import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';
import {all, bundleComponent, langMock, mount, text} from './shallow-harness.mjs';
const root=fileURLToPath(new URL('../',import.meta.url));
const h=globalThis.__completion={};
const hooks=`const h=globalThis.__completion;
export const useState=v=>{const i=h.cursor++;if(!(i in h.slots))h.slots[i]=typeof v==='function'?v():v;return[h.slots[i],n=>h.slots[i]=typeof n==='function'?n(h.slots[i]):n];};
export const useCallback=fn=>fn;
export const useEffect=fn=>{const i=h.cursor++;if(!(i in h.slots)){h.slots[i]=true;h.effects.push(fn);}};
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
 mocks['../auth/AuthProvider']=`export const useAuth=()=>({user:{id:9}});`;
 mocks['../api/parcels']+=`\nexport const fetchCarrying=(signal,recent)=>{globalThis.__completion.requests.push(recent);return Promise.resolve(globalThis.__completion.rows);};
 export const setParcelStatus=async(id,status,code)=>{const h=globalThis.__completion;h.calls.push({id,status,code});if(h.reject)throw Error('wrong code');const next={...h.rows[0],status};h.rows=[next];return next;};`;
 mocks['../api/parcels']=mocks['../api/parcels'].replace('export '+fixture('fetchCarrying'),'').replace('export '+fixture('setParcelStatus'),'').replace('export '+fixture('isCarrying'),`export const isCarrying=s=>['accepted','in_transit','returning'].includes(s);`);
 mocks['../api/client']=`export class ApiError extends Error {}; export const getSessionGeneration=()=> 'fixture';`;
 for(const name of ['parcelAttemptFailed','parcelDispute','parcelReturnDone','parcelReturnStart','releaseParcel'])if(!mocks['../api/parcels'].includes('function '+name))mocks['../api/parcels']+='\nexport '+fixture(name);
 for(const name of ['IconArrow','IconFlag','IconWarn'])if(!mocks['../components/Icons'].includes('function '+name))mocks['../components/Icons']+='\nexport '+fixture(name);
 const exposed=new RegExp(`\\bexport\\s+(?:async\\s+)?function\\s+${name}\\b`).test(source)?source:source+`\nexport {${name}};`;
 const result=await build({stdin:{contents:exposed,resolveDir:root+'src/screens',loader:'tsx'},bundle:true,write:false,platform:'node',format:'esm',jsx:'automatic',plugins:[{name:'fixtures',setup(b){b.onResolve({filter:/.*/},a=>{
  if(['/CompletedParcelCard','/ParcelProblemActions','/parcelDispute.js'].some(end=>a.path.endsWith(end)))return undefined;
  const shared=Object.keys(mocks).find(k=>a.path.startsWith('./')&&k.split('/').at(-1)===a.path.split('/').at(-1));if(shared)return{path:shared,namespace:'fixture'};
  if(a.path in mocks)return{path:a.path,namespace:'fixture'};
  if(a.path.startsWith('.')){const n=a.path.split('/').at(-1);mocks[a.path]=`export default ${fixture(n)};`;return{path:a.path,namespace:'fixture'};}
 });b.onLoad({filter:/.*/,namespace:'fixture'},a=>({contents:mocks[a.path],loader:'js'}));}}]});
 return (await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64')))[name];
}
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

console.log(`Courier completion: ${total-failed}/${total} passed`);if(failed)process.exitCode=1;
