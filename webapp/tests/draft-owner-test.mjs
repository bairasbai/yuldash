import { IDBFactory } from 'fake-indexeddb';
// Production draft helpers and session owner; hook effects can be deferred like a stale mount.
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

const react = `const h=()=>globalThis.__draftHooks;
  const eq=(a,b)=>a&&b&&a.length===b.length&&a.every((v,i)=>Object.is(v,b[i]));
  export function useState(v){const s=h(),i=s.cursor++;if(!(i in s.slots))s.slots[i]=typeof v==='function'?v():v;return[s.slots[i],n=>{s.slots[i]=typeof n==='function'?n(s.slots[i]):n}];}
  export function useRef(v){const s=h(),i=s.cursor++;return s.slots[i]??={current:v};}
  export function useEffect(fn,deps){const s=h(),i=s.cursor++;if(!eq(s.deps[i],deps)){s.deps[i]=deps;s.effects.push(fn);}}
  export function useMemo(fn,deps){const s=h(),i=s.cursor++;if(!eq(s.deps[i],deps)){s.deps[i]=deps;s.slots[i]=fn();}return s.slots[i];}
  export const useCallback=(fn,deps)=>useMemo(()=>fn,deps);`;
const bundle = await build({
  stdin: { contents: "export * from './src/api/client'; export * from './src/utils/formDraft';",
    resolveDir: fileURLToPath(new URL('../', import.meta.url)), loader: 'ts' },
  bundle: true, write: false, platform: 'node', format: 'esm', define: { 'import.meta.env': '{}' },
  plugins: [{ name: 'draft-hook-boundary', setup(b) {
    b.onResolve({ filter: /^react$/ }, () => ({ path: 'react', namespace: 'fixture' }));
    b.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: react, loader: 'js' }));
  } }],
});
let serial = 0, failed = 0;
async function environment() {
  globalThis.indexedDB = new IDBFactory();
  const store = new Map();
  globalThis.localStorage = { get length() { return store.size; }, key: i => [...store.keys()][i] ?? null,
    getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k) };
  globalThis.__draftHooks = { cursor: 0, slots: [], deps: [], effects: [] };
  const source = bundle.outputFiles[0].text + `\n// draft owner case ${serial++}`;
  const api = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
  return { api, store };
}
function render(fn) { const h = globalThis.__draftHooks; h.cursor = 0; h.effects = []; return fn(); }
function flushEffects() { const h = globalThis.__draftHooks; const effects = h.effects; h.effects = []; effects.forEach(fn => fn()); }
async function check(name, test) {
  try { await test(await environment()); console.log(`PASS ${name}`); }
  catch (error) { failed++; console.error(`FAIL ${name}\n${error.stack}`); }
}
const key = 'taxi-application';
const draftA = { carYear: '2020' }, draftB = { carYear: '2022' };

await check('direct account change cannot read a previous accounts draft', async ({ api }) => {
  await api.setSession('A', 'refresh-A');
  api.writeDraft(key, draftA);
  assert.deepEqual(api.readDraft(key), draftA);
  await api.setSession('B', 'refresh-B');
  assert.equal(api.readDraft(key), null);
});

await check('ownerless legacy draft is not assigned to the current account', async ({ api, store }) => {
  await api.setSession('B', 'refresh-B');
  store.set('yuldash.draft.' + key, JSON.stringify({ at: Date.now(), data: draftA }));
  assert.equal(api.readDraft(key), null);
});

await check('ordinary refresh preserves the same sessions draft', async ({ api }) => {
  await api.setSession('A', 'refresh-A');
  api.writeDraft(key, draftA);
  assert.equal(await api.rotateSession('A-new', 'refresh-A-new', api.getSessionGeneration()), true);
  assert.deepEqual(api.readDraft(key), draftA);
});

await check('old useDraftSync effect cannot overwrite B draft', async ({ api }) => {
  await api.setSession('A', 'refresh-A');
  render(() => api.useDraftSync(key, { carYear: '' }, () => {}));
  flushEffects();
  render(() => api.useDraftSync(key, draftA, () => {}));
  await api.setSession('B', 'refresh-B');
  api.writeDraft(key, draftB);
  flushEffects();
  assert.deepEqual(api.readDraft(key), draftB);
});

await check('old useFormDraft save effect cannot overwrite B draft', async ({ api }) => {
  await api.setSession('A', 'refresh-A');
  render(() => api.useFormDraft(key, draftA));
  await api.setSession('B', 'refresh-B');
  api.writeDraft(key, draftB);
  flushEffects();
  assert.deepEqual(api.readDraft(key), draftB);
});

await check('old form forget callback cannot delete B draft', async ({ api }) => {
  await api.setSession('A', 'refresh-A');
  const [, , forgetA] = render(() => api.useFormDraft(key, draftA));
  flushEffects();
  await api.setSession('B', 'refresh-B');
  api.writeDraft(key, draftB);
  forgetA();
  assert.deepEqual(api.readDraft(key), draftB);
});

await check('mounting a migrated taxi draft does not renew it and an actual edit does', async ({ api, store }) => {
  await api.setSession('A', 'refresh-A');
  const at = Date.now() - 1000;
  const storageKey = 'yuldash.draft.' + key;
  store.set(storageKey, JSON.stringify({
    at, session: api.getSessionGeneration(), data: { carYear: '2020', permit: 'fixture' },
  }));
  let values = { carYear: '' };
  function form() {
    api.useDraftSync(key, values, (saved) => {
      values = { ...values, ...saved };
      return values;
    });
  }
  render(form);
  flushEffects();
  render(form);
  flushEffects();
  assert.deepEqual(values, { carYear: '2020' });
  const restored = JSON.parse(store.get(storageKey));
  assert.equal(restored.at, at);
  assert.deepEqual(restored.data, { carYear: '2020' });
  values = { carYear: '2021' };
  render(form);
  flushEffects();
  const edited = JSON.parse(store.get(storageKey));
  assert.ok(edited.at > at);
  assert.deepEqual(edited.data, { carYear: '2021' });
});

// Приёмка попутки 24.10.2026: после «Опубликовать» экран зовёт clearDraft, но следующая отрисовка
// («Поездка опубликована», снятие «Отправляем…») не должна записать те же поля обратно.
await check('submitted form stays cleared on later renders with unchanged fields', async ({ api }) => {
  await api.setSession('A', 'refresh-A');
  const filled = { from: 'Уфа', to: 'Мелеуз', waypoints: ['Стерлитамак'] };
  render(() => api.useDraftSync('create-ride', { from: '', to: '', waypoints: [] }, () => {}));
  flushEffects();
  render(() => api.useDraftSync('create-ride', filled, () => {}));
  flushEffects();
  assert.deepEqual(api.readDraft('create-ride'), filled);
  api.clearDraft('create-ride');                       // успешная публикация
  render(() => api.useDraftSync('create-ride', filled, () => {}));   // экран «Готово»
  flushEffects();
  render(() => api.useDraftSync('create-ride', filled, () => {}));   // ещё одна отрисовка
  flushEffects();
  assert.equal(api.readDraft('create-ride'), null);
});

await check('first frame does not overwrite a saved draft with empty fields', async ({ api }) => {
  await api.setSession('A', 'refresh-A');
  const saved = { from: 'Уфа', to: 'Сибай', waypoints: [] };
  api.writeDraft('create-ride', saved);
  let applied = null;
  render(() => api.useDraftSync('create-ride', { from: '', to: '', waypoints: [] }, (d) => { applied = d; }));
  flushEffects();
  assert.deepEqual(applied, saved);
  assert.deepEqual(api.readDraft('create-ride'), saved);
});

await check('real edits after restore are still saved, including clearing a field', async ({ api }) => {
  await api.setSession('A', 'refresh-A');
  render(() => api.useDraftSync('create-ride', { from: '' }, () => {}));
  flushEffects();
  render(() => api.useDraftSync('create-ride', { from: 'У' }, () => {}));
  flushEffects();
  assert.deepEqual(api.readDraft('create-ride'), { from: 'У' });
  render(() => api.useDraftSync('create-ride', { from: '' }, () => {}));
  flushEffects();
  assert.deepEqual(api.readDraft('create-ride'), { from: '' });
});

console.log(`Draft owner cases: ${serial - failed} passed, ${failed} failed`);
if (failed) process.exitCode = 1;
