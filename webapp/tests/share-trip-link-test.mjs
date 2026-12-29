// ================================================================
//  «Поделиться поездкой с близким» — честно: ссылка на экране, отправляет человек сам.
//
//  Было: после «Поделиться» экран писал «Ссылка отправлена близкому», а после отметки статуса —
//  «Близкие получили сообщение». SMS на проде выключены, самой ссылки на экране не было:
//  человек считал, что мама всё знает, а она не знала ничего. Теперь (как Android: TripLiveLink.kt,
//  BookingActiveTripScreen.kt): после «Поделиться» показываем ссылку `{сервер}/t/{token}`,
//  кнопки «Скопировать» и «Отправить» (системное окно, если браузер его умеет) и пишем
//  «Ссылка готова — отправь её близкому сам». Слов «отправлена» и «получили» нет.
//
//  Исполняем настоящий ShareTripCard и настоящий api/family.ts; сеть и React подменены.
// ================================================================
import assert from "node:assert/strict";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const h = (globalThis.__shareLink = {});
const mocks = {
  react: `const h=globalThis.__shareLink;
 const same=(a,b)=>a&&b&&a.length===b.length&&a.every((v,i)=>Object.is(v,b[i]));
 export function useState(v){const x=h.inst,i=x.i++;if(!(i in x.values))x.values[i]=typeof v==='function'?v():v;return[x.values[i],v=>{if(x.mounted===false){h.ignoredUpdates.push(i);return;}x.values[i]=typeof v==='function'?v(x.values[i]):v}];}
 export function useRef(v){const x=h.inst,i=x.i++;return x.values[i]??=( {current:v} );}
 export function useCallback(fn,deps){const x=h.inst,i=x.i++,old=x.values[i];if(!old||!same(old.deps,deps))x.values[i]={fn,deps};return x.values[i].fn;}
 export function useEffect(fn,deps){const x=h.inst,i=x.i++,old=x.values[i];if(old&&same(old.deps,deps))return;const next={deps,effect:fn,cleanup:undefined};x.values[i]=next;h.effects.push(()=>{old?.cleanup?.();if(x.mounted!==false)next.cleanup=fn();});}
 export const useLayoutEffect=useEffect;export const useSyncExternalStore=(_,get)=>get();`,
  "react/jsx-runtime": `export const Fragment='fragment';export const jsx=(type,props,key)=>({type,key,props:props??{}});export const jsxs=jsx;`,
  "react-router-dom": `export const Link='Link',Navigate='Navigate';export const useLocation=()=>({pathname:'/trip/42'});`,
  lang: `export const useLang=()=>({lang:'ru',appText:(ru,ba)=>globalThis.__shareLink.ba?ba:ru});`,
  session: `export const subscribeSessionChanges=()=>()=>{};`,
  auth: `export const useAuth=()=>({status:globalThis.__shareLink.authStatus,retrySession:()=>{}});`,
  client: `export const API_BASE='https://yulbash.ru'; export class ApiError extends Error{constructor(status,message){super(message);this.status=status;}} globalThis.__shareLink.ApiError=ApiError; export const getAccountSession=()=>null,isAccountSession=()=>false;export const getSessionGeneration=()=>globalThis.__shareLink.generation;
 export const apiCommand=()=>{throw new Error("Unexpected owner-scoped contact command");}; export const apiGet=(p,opts)=>globalThis.__shareLink.api('GET',p,undefined,opts); export const apiPost=(p,b)=>globalThis.__shareLink.api('POST',p,b); export const apiDelete=(p)=>globalThis.__shareLink.api('DELETE',p);`,
  outbox: `export const enqueue=async()=>{};`,
  refusal: `export const useBookingRefusal=(id,fn)=>{globalThis.__shareLink.refusal={id,fn};};`,
  icons: `export const IconCheck='i',IconCopy='i',IconShare='i',IconTrash='i',IconUsers='i';`,
  analytics: `export const track=()=>{};`,
};
async function compileComponent(path) {
const result = await build({
  entryPoints: [root + path], bundle: true, write: false, format: "esm", platform: "node", jsx: "automatic",
  plugins: [{ name: "share-link", setup(b) {
    b.onResolve({ filter: /.*/ }, (a) => {
      const p = a.path;
      const k = Object.hasOwn(mocks, p) ? p : p.endsWith("/i18n/lang") ? "lang" : p.endsWith("/auth/AuthProvider") ? "auth" : p.endsWith("/utils/sessionCredentials") ? "session" : p.endsWith("/api/client") || p === "./client" ? "client" : p.endsWith("/utils/outbox") ? "outbox" : p.endsWith("/utils/useBookingRefusal") ? "refusal" : p.endsWith("/components/Icons") || p === "./Icons" ? "icons" : p.endsWith("/analytics") ? "analytics" : null;
      return k ? { path: k, namespace: "mock" } : null;
    });
    b.onLoad({ filter: /.*/, namespace: "mock" }, (a) => ({ contents: mocks[a.path], loader: "js" }));
  } }],
});
return (await import("data:text/javascript;base64," + Buffer.from(result.outputFiles[0].text).toString("base64"))).default;
}
const Card = await compileComponent("src/components/ShareTripCard.tsx");
const RequireAuth = await compileComponent("src/components/RequireAuth.tsx");

const LINK = "https://yulbash.ru/t/abcDEF123_-xyzQWERT";
const share = { id: 9, booking_id: 42, order_id: null, parcel_id: null, contact_id: 1, token: "abcDEF123_-xyzQWERT", last_status: "shared", created_at: "", expires_at: null };
const taxiShare = { ...share, booking_id: null, order_id: 5, expires_at: new Date(Date.now() + 60 * 60_000).toISOString() };
const mama = { id: 1, user_id: 1, name: "Мама", relation: "мама", phone: "+79990000000", notify_by_default: true };

function render(props = { bookingId: 42 }) {
  const owner = Card(props);
  if (h.inst.ownerKey !== undefined && h.inst.ownerKey !== owner.key) {
    unmount();
    h.inst = { values: [], i: 0, mounted: true };
  }
  h.inst.ownerKey = owner.key;
  h.inst.i = 0; h.effects = [];
  return owner.type(owner.props);
}
const all = (n) => (n && typeof n === "object" ? [n, ...[n.props?.children].flat(Infinity).flatMap(all)] : []);
const text = (tree) => JSON.stringify(tree);
const byText = (tree, str) => all(tree).find((n) => n.type === "button" && JSON.stringify(n.props.children).includes(str));
const tick = () => new Promise(setImmediate);
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
function unmount() {
  if (!h.inst || h.inst.mounted === false) return;
  h.inst.mounted = false;
  for (const slot of h.inst.values) slot?.cleanup?.();
}
async function flushEffects() { for (const effect of h.effects.splice(0)) effect(); await tick(); await tick(); }
async function replayStrictEffects() {
  const effects = h.inst.values.filter(slot => typeof slot?.effect === "function");
  for (const slot of effects) slot.cleanup?.();
  for (const slot of effects) slot.cleanup = slot.effect();
  await tick(); await tick();
}
/** Настоящий RequireAuth убирает Card на loading/guest, как текущий /trip/:id. */
function renderThroughAuth(props = { bookingId: 42 }) {
  const gate = RequireAuth({ children: { type: Card, props } });
  if (!all(gate).some(node => node.type === Card)) { unmount(); return gate; }
  if (!h.inst || h.inst.mounted === false) h.inst = { values: [], i: 0, mounted: true };
  return render(props);
}

/** Открыть карточку: сервер знает контакты и уже выданные ссылки. */
async function open({ shares = [], contacts = [mama], props = { bookingId: 42 }, ba = false, shareFails = null, statusFails = null, createdShare = props.orderId ? taxiShare : share } = {}) {
  Object.assign(h, { inst: { values: [], i: 0, mounted: true }, effects: [], ba, calls: [], clip: [], sys: [], ignoredUpdates: [], generation: "A", authStatus: "authed" });
  h.api = async (method, path, body) => {
    h.calls.push([method, path, body]);
    if (method === "GET" && /shares$/.test(path)) return shares;
    if (method === "GET" && path === "/trusted-contacts") return contacts;
    if (method === "POST" && /\/share$/.test(path)) {
      if (shareFails) throw shareFails;
      shares = [...shares, createdShare];
      return createdShare;
    }
    if (method === "DELETE") { shares = shares.filter((s) => !path.endsWith("/" + s.id)); return { ok: true }; }
    if (method === "POST" && /trip-status$/.test(path)) {
      if (statusFails) throw statusFails;
      return shares;
    }
    throw new Error("unexpected " + method + " " + path);
  };
  render(props);
  for (const fn of h.effects) fn();
  await tick(); await tick();
  return render(props);
}
function setNavigator({ clipboard = true, systemShare = true, clipboardFails = false, shareError = null } = {}) {
  const nav = {};
  if (clipboard) nav.clipboard = { writeText: async (t) => { if (clipboardFails) throw new Error("denied"); h.clip.push(t); } };
  if (systemShare) nav.share = async (data) => { if (shareError) throw shareError; h.sys.push(data); };
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: nav });
}
/** «Поделиться» → выбрать контакт → ссылка готова. */
async function shareWithMama(opts) {
  let tree = await open(opts);
  byText(tree, opts?.ba ? "Яҡын кешегә ебәреү" : "Поделиться поездкой с близким").props.onClick();
  tree = render(opts?.props);
  const contact = all(tree).find((n) => n.type === "button" && n.props.className?.includes("list-row--link"));
  await contact.props.onClick();
  await tick();
  return render(opts?.props);
}

let bad = 0, total = 0;
async function test(name, run) {
  total++;
  try { setNavigator(); await run(); console.log("✓ " + name); }
  catch (e) { bad++; console.log("✗ " + name + "\n    " + e.message); }
  finally { unmount(); }
}

await test("после «Поделиться»: ссылка видна, сообщение «Ссылка готова — отправь её близкому сам»", async () => {
  const t = text(await shareWithMama());
  assert.ok(t.includes(LINK), "ссылка вида {сервер}/t/{token} должна быть на экране");
  assert.ok(t.includes("Ссылка готова — отправь её близкому сам"));
  assert.ok(t.includes("Ссылка для близкого"), "заголовок как в Android");
  assert.ok(!/отправлена|получили|китте|ебәрелде/.test(t), "никаких «отправлена» и «получили»");
});
await test("на башкирском — тот же порядок, без обещаний", async () => {
  const t = text(await shareWithMama({ ba: true }));
  assert.ok(t.includes(LINK));
  assert.ok(t.includes("Һылтанма әҙер — яҡын кешегә үҙең ебәр"));
  assert.ok(!/ебәрелде|хәбәр китте/.test(t));
});
await test("ссылка уже была выдана раньше — показывается сразу при открытии, без нового «Поделиться»", async () => {
  const tree = await open({ shares: [share] });
  assert.ok(text(tree).includes(LINK));
  assert.ok(byText(tree, "Скопировать"));
});
await test("нет токена у строки — ссылки нет, выдумывать нечего", async () => {
  const tree = await open({ shares: [{ ...share, token: null }] });
  assert.ok(!text(tree).includes("/t/"));
  assert.ok(!byText(tree, "Скопировать"));
});
await test("«Скопировать» кладёт в буфер именно ссылку и говорит «Ссылка скопирована»", async () => {
  const tree = await shareWithMama();
  await byText(tree, "Скопировать").props.onClick();
  assert.deepEqual(h.clip, [LINK]);
  assert.ok(text(render()).includes("Ссылка скопирована"));
});
await test("буфер недоступен — честно просим скопировать руками, а не молчим", async () => {
  setNavigator({ clipboardFails: true });
  const tree = await shareWithMama();
  await byText(tree, "Скопировать").props.onClick();
  assert.ok(text(render()).includes("Не получилось скопировать"));
});
await test("«Отправить» открывает системное окно с текстом «Следи за моей поездкой в Юлдаш: <ссылка>»", async () => {
  const tree = await shareWithMama();
  await byText(tree, "Отправить").props.onClick();
  assert.equal(h.sys.length, 1);
  assert.equal(h.sys[0].text, "Следи за моей поездкой в Юлдаш: " + LINK);
});
await test("браузер не умеет navigator.share — кнопки «Отправить» нет, «Скопировать» есть", async () => {
  setNavigator({ systemShare: false });
  const tree = await shareWithMama();
  assert.ok(byText(tree, "Скопировать"));
  assert.equal(byText(tree, "Отправить"), undefined);
});
await test("закрыл системное окно сам (AbortError) — это не ошибка, ничего не копируем", async () => {
  setNavigator({ shareError: new DOMException("closed", "AbortError") });
  const tree = await shareWithMama();
  await byText(tree, "Отправить").props.onClick();
  assert.deepEqual(h.clip, []);
  assert.ok(!text(render()).includes("Ссылка скопирована"));
});
await test("системное окно не открылось по другой причине — хотя бы копируем ссылку", async () => {
  setNavigator({ shareError: new Error("not allowed") });
  const tree = await shareWithMama();
  await byText(tree, "Отправить").props.onClick();
  assert.deepEqual(h.clip, [LINK]);
});
await test("сервер отказал (429: слишком много сообщений близким) — показываем его слова, ссылки нет", async () => {
  Object.assign(h, { inst: { values: [], i: 0 } });
  const err = (m) => new h.ApiError(429, m);
  let tree = await open({ shareFails: err("Слишком много сообщений близким за сутки. Попробуй завтра.") });
  byText(tree, "Поделиться поездкой с близким").props.onClick();
  tree = render();
  const contact = all(tree).find((n) => n.type === "button" && n.props.className?.includes("list-row--link"));
  await contact.props.onClick();
  await tick();
  const t = text(render());
  assert.ok(t.includes("Слишком много сообщений близким"));
  assert.ok(!t.includes("Ссылка готова") && !t.includes("/t/"));
});
await test("отозвали ссылку — она пропадает с экрана", async () => {
  const tree = await shareWithMama();
  const revoke = all(tree).find((n) => n.type === "button" && n.props["aria-label"] === "Отозвать доступ");
  await revoke.props.onClick();
  await tick();
  assert.ok(!text(render()).includes(LINK));
});
// Реальный Card + family.ts; управляемая сеть повторяет контракт DELETE, отдельно
// проверенный FastAPI/БД в test_share_revoke_network_retry.py: уже удалённая своя
// ссылка подтверждается повтором. Любой чужой/необъяснённый 404 успехом не становится.
for (const ba of [false, true]) {
  const language = ba ? "BA" : "RU";
  const revokeLabel = ba ? "Рөхсәтте кире алыу" : "Отозвать доступ";
  const failure = ba ? "Рөхсәтте кире алып булманы." : "Не получилось отозвать доступ.";
  const revokeButton = () => all(render()).find(n => n.type === "button" && n.props["aria-label"] === revokeLabel);

  await test(`${language}: ответ успешного отзыва потерян — повтор убирает ссылку и прежнюю ошибку`, async () => {
    await open({ shares: [share], ba });
    const api = h.api;
    let deletes = 0;
    h.api = async (method, path, body) => {
      const response = await api(method, path, body);
      if (method === "DELETE" && ++deletes === 1) throw new Error("successful DELETE response lost");
      return response;
    };

    await revokeButton().props.onClick();
    await tick();
    assert.ok(text(render()).includes(LINK), "пока исход неизвестен, ошибка не выдаётся за подтверждённый отзыв");
    assert.ok(text(render()).includes(failure));
    assert.deepEqual(await api("GET", "/bookings/42/shares"), [], "серверная запись уже удалена до повтора");

    await revokeButton().props.onClick();
    await tick();
    assert.equal(deletes, 2, "повтор действительно отправлен через family.ts");
    assert.ok(!text(render()).includes(LINK), "подтверждённо отозванная ссылка не восстанавливается");
    assert.ok(!text(render()).includes(failure), "после подтверждения старое сообщение об ошибке убирается");
    assert.deepEqual(await api("GET", "/bookings/42/shares"), []);
  });

  await test(`${language}: произвольный 404 при отзыве не скрывает действующую ссылку как успех`, async () => {
    await open({ shares: [share], ba });
    const api = h.api;
    h.api = async (method, path, body) => {
      if (method === "DELETE") throw new h.ApiError(404, "Share not found");
      return api(method, path, body);
    };
    await revokeButton().props.onClick();
    await tick();
    assert.ok(text(render()).includes(LINK));
    assert.ok(text(render()).includes(failure));
    assert.deepEqual(await api("GET", "/bookings/42/shares"), [share]);
  });
}
await test("такси-заказ: та же ссылка (shareOrder)", async () => {
  const props = { orderId: 5 };
  let tree = await open({ props });
  byText(tree, "Поделиться поездкой с близким").props.onClick();
  tree = render(props);
  await all(tree).find((n) => n.type === "button" && n.props.className?.includes("list-row--link")).props.onClick();
  await tick();
  assert.ok(h.calls.some(([m, p]) => m === "POST" && p === "/instant/orders/5/share"));
  assert.ok(text(render(props)).includes(LINK));
});

// Сеть/React — управляемые зависимости; исполняются неизменённые Card, family.ts и
// RequireAuth. Начатое share ещё относится A; после настоящей parent-ветки loading
// старый экземпляр размонтирован. Поздний отказ не должен писать linkA в буфер B.
for (const ba of [false, true]) {
  const language = ba ? "BA" : "RU";
  const sendLabel = ba ? "Ебәреү" : "Отправить";
  const copiedLabel = ba ? "Һылтанма күсерелде" : "Ссылка скопирована";
  await test(`${language}: late system-share rejection after A→B cannot copy A private link`, async () => {
    const tree = await open({ shares: [share], ba });
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    assert.equal(h.sys.length, 1);
    assert.ok(h.sys[0].text.endsWith(LINK), "The original authorized share must actually start");
    const original = h.inst;
    h.generation = "B";
    h.authStatus = "loading";
    assert.ok(!text(renderThroughAuth()).includes(LINK), "Real RequireAuth loading must remove the old card");
    assert.equal(original.mounted, false, "The scenario must unmount A rather than reusing its state as B");
    h.api = async (_method, path) => { if (/shares$/.test(path) || path === "/trusted-contacts") return []; throw Error("Unexpected B API: " + path); };
    h.authStatus = "authed";
    renderThroughAuth(); await flushEffects();
    assert.notEqual(h.inst, original, "B must have a fresh component instance");
    held.reject(new DOMException("share target unavailable", "NotAllowedError"));
    await pending;
    assert.deepEqual(h.clip, [], "A private capability link was copied into B clipboard after A unmounted");
    assert.ok(!text(renderThroughAuth()).includes(copiedLabel));
  });
  await test(`${language}: late system-share rejection after leaving the trip cannot copy its link`, async () => {
    const tree = await open({ shares: [share], ba });
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    assert.equal(h.sys.length, 1);
    unmount();
    held.reject(new DOMException("share target unavailable", "NotAllowedError"));
    await pending;
    assert.deepEqual(h.clip, [], "Leaving a private trip must prevent a later clipboard fallback");
  });
  await test(`${language}: a late clipboard reply after A→B cannot publish success into B`, async () => {
    const tree = await open({ shares: [share], ba });
    const held = deferred();
    navigator.clipboard.writeText = text => { h.clip.push(text); return held.promise; };
    const pending = byText(tree, ba ? "Күсереү" : "Скопировать").props.onClick();
    assert.deepEqual(h.clip, [LINK], "The clipboard operation is authorized while A is still active");
    const original = h.inst;
    h.generation = "B"; h.authStatus = "loading"; renderThroughAuth();
    h.api = async () => [];
    h.authStatus = "authed"; renderThroughAuth(); await flushEffects();
    assert.notEqual(h.inst, original);
    held.resolve(); await pending;
    assert.ok(!text(renderThroughAuth()).includes(copiedLabel), "A completion must not paint B success");
    assert.deepEqual(h.clip, [LINK], "Already-started clipboard writes cannot be retroactively undone");
  });
  // Внешняя карточка остаётся на том же месте. Внутренний экземпляр сменяется
  // по ключу цели, поэтому старая ссылка исчезает до загрузки нового списка.
  for (const [kind, initial, changed] of [
    ["booking", { bookingId: 42 }, { bookingId: 99 }],
    ["order", { orderId: 5 }, { orderId: 6 }],
  ]) await test(`${language}: changing ${kind} replaces the private card before loading`, async () => {
    const tree = await open({ shares: [initial.orderId ? taxiShare : share], props: initial, ba });
    const instance = h.inst;
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    const next = render(changed); // before any new network effect
    assert.notEqual(h.inst, instance, "The component key must bind state to the current target");
    assert.equal(instance.mounted, false);
    assert.ok(!text(next).includes(LINK), "The old link must disappear before a fresh read");
    held.reject(new DOMException("share target unavailable", "NotAllowedError"));
    await pending;
    assert.deepEqual(h.clip, [], "An old request must not use clipboard before the new card loads");
  });
  await test(`${language}: target A→B→A cannot revive an operation started before the switch`, async () => {
    const tree = await open({ shares: [share], ba });
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    render({ bookingId: 99 }); render({ bookingId: 42 });
    held.reject(new DOMException("share target unavailable", "NotAllowedError")); await pending;
    assert.deepEqual(h.clip, [], "Returning to the original target must not restore its previous operation epoch");
  });
  await test(`${language}: revoke invalidates held share before its rerender`, async () => {
    const tree = await open({ shares: [share], ba });
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    const revoke = all(tree).find(node => node.type === "button" && node.props["aria-label"] === (ba ? "Рөхсәтте кире алыу" : "Отозвать доступ"));
    await revoke.props.onClick();
    held.reject(new DOMException("share target unavailable", "NotAllowedError"));
    await pending;
    assert.deepEqual(h.clip, [], "Revoked private link must not be copied by an earlier operation");
  });
  await test(`${language}: a newly focused share invalidates the old held share before rerender`, async () => {
    const replacement = { ...share, id: 10, contact_id: 2, token: "newTokenDEF123_-xyzQWERT" };
    const contact = { ...mama, id: 2, name: "Сестра" };
    let tree = await open({ shares: [share], contacts: [contact], createdShare: replacement, ba });
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    byText(tree, ba ? "Тағы кемгәлер ебәреү" : "Поделиться ещё с кем-то").props.onClick();
    tree = render();
    await all(tree).find(node => node.type === "button" && node.props.className?.includes("list-row--link")).props.onClick();
    held.reject(new DOMException("share target unavailable", "NotAllowedError"));
    await pending;
    assert.deepEqual(h.clip, [], "The previous focus link must not be copied after creating the next share");
    assert.ok(text(render()).includes(replacement.token), "The new share must remain normally usable");
  });
  await test(`${language}: StrictMode cleanup/setup cannot revive a held old operation`, async () => {
    const tree = await open({ shares: [share], ba });
    const instance = h.inst;
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    await replayStrictEffects();
    assert.equal(h.inst, instance, "StrictMode replays effects on the same instance");
    assert.equal(instance.mounted, true, "A mounted boolean alone cannot distinguish the old operation");
    held.reject(new DOMException("share target unavailable", "NotAllowedError"));
    await pending;
    assert.deepEqual(h.clip, [], "Old effect epoch must stay invalid after setup marks the component active again");
  });
  await test(`${language}: a fresh share after StrictMode replay retains ordinary clipboard fallback`, async () => {
    await open({ shares: [share], ba });
    await replayStrictEffects();
    navigator.share = async data => { h.sys.push(data); throw new DOMException("share target unavailable", "NotAllowedError"); };
    await byText(render(), sendLabel).props.onClick();
    assert.equal(h.sys.length, 1);
    assert.deepEqual(h.clip, [LINK], "New operations in the current effect epoch must still work");
    assert.ok(text(render()).includes(copiedLabel));
  });
  await test(`${language}: current-owner delayed NotAllowedError copies exactly once`, async () => {
    const tree = await open({ shares: [share], ba });
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    held.reject(new DOMException("share target unavailable", "NotAllowedError")); await pending;
    assert.equal(h.sys.length, 1);
    assert.deepEqual(h.clip, [LINK]);
  });
  await test(`${language}: current-owner AbortError never invokes clipboard fallback`, async () => {
    const tree = await open({ shares: [share], ba });
    const held = deferred();
    navigator.share = data => { h.sys.push(data); return held.promise; };
    const pending = byText(tree, sendLabel).props.onClick();
    held.reject(new DOMException("closed", "AbortError")); await pending;
    assert.equal(h.sys.length, 1);
    assert.deepEqual(h.clip, []);
  });
}


const taxiTarget = { orderId: 5 };
const taxiList = "/instant/orders/5/shares";
const revokeTaxi = tree => all(tree).find(n => n.type === "button" && n.props["aria-label"]?.match(/Отозвать|кире алыу/));
async function lostReply(method, ba, read) {
  let tree = await open({ props: taxiTarget, ba, shares: method === "DELETE" ? [taxiShare] : [] });
  const api = h.api, calls = [];
  h.api = async (verb, path, body, opts) => {
    calls.push([verb, path, opts?.cache]);
    const result = await api(verb, path, body);
    if (verb === method) throw new h.ApiError(0, "Ответ потерян после записи");
    if (verb === "GET" && path === taxiList) return read(result);
    throw new Error("Лишний запрос");
  };
  if (method === "POST") {
    byText(tree, ba ? "Яҡын кешегә ебәреү" : "Поделиться поездкой с близким").props.onClick();
    tree = render(taxiTarget);
  }
  const action = method === "DELETE" ? revokeTaxi(tree)
    : all(tree).find(n => n.type === "button" && n.props.className?.includes("list-row--link"));
  return { action, calls, pending: action.props.onClick() };
}

for (const method of ["POST", "DELETE"]) {
  await test(`такси ${method}: ответ потерян после записи, результат показывает только свежий GET`, async () => {
    const { calls, pending } = await lostReply(method, false, rows => rows);
    await pending; await tick();
    const tree = render(taxiTarget);
    assert.equal(text(tree).includes(LINK), method === "POST");
    assert.equal(!!revokeTaxi(tree), method === "POST");
    assert.deepEqual(calls.map(c => c[0]), [method, "GET"]);
    assert.deepEqual(calls[1], ["GET", taxiList, "no-store"]);
  });

  for (const ba of [false, true]) await test(`такси ${method} ${ba ? "BA" : "RU"}: отказ сверки блокирует действия, повторяет только GET`, async () => {
    let reads = 0;
    const { action, calls, pending } = await lostReply(method, ba, rows => {
      if (++reads === 1) throw new h.ApiError(404, "Список пока недоступен");
      return rows;
    });
    await pending; await tick();
    const tree = render(taxiTarget);
    assert.ok(text(tree).includes(ba ? "Һылтанманы тикшереп булманы" : "Не удалось проверить ссылку"));
    assert.ok(!text(tree).includes(LINK));
    assert.equal(all(tree).filter(n => n.type === "button").length, 1);
    await action.props.onClick();
    const retry = byText(tree, ba ? "Ҡабатлау" : "Повторить");
    await Promise.all([retry.props.onClick(), retry.props.onClick()]);
    await tick();
    assert.deepEqual(calls.map(c => c[0]), [method, "GET", "GET"]);
    assert.equal(text(render(taxiTarget)).includes(LINK), method === "POST");
    assert.equal(!!revokeTaxi(render(taxiTarget)), method === "POST");
  });
}

await test("такси: сверка прежнего входа не публикует ссылку в новом аккаунте", async () => {
  const held = deferred();
  const { pending, calls } = await lostReply("POST", false, () => held.promise);
  await tick();
  assert.deepEqual(calls.map(c => c[0]), ["POST", "GET"]);
  h.generation = "B";
  h.api = async () => [];
  render(taxiTarget); await flushEffects();
  held.resolve([taxiShare]); await pending; await tick();
  assert.ok(!text(render(taxiTarget)).includes(LINK));
  assert.deepEqual(h.ignoredUpdates, []);
});

await test("такси: чужая строка и неверная схема сверки не разрешают действия", async () => {
  for (const badRows of [[{ ...taxiShare, order_id: 6 }], { items: [] }, [{ ...taxiShare, expires_at: null }]]) {
    const { pending } = await lostReply("POST", false, () => badRows);
    await pending; await tick();
    assert.ok(byText(render(taxiTarget), "Повторить"));
    assert.ok(!text(render(taxiTarget)).includes(LINK));
    unmount();
  }
});

await test("такси: поздний GET и отказ системной отправки не возвращают отозванную ссылку после утери ответа", async () => {
  const stale = deferred(), system = deferred();
  let tree = await open({ props: taxiTarget });
  const api = h.api;
  let reads = 0;
  h.api = async (method, path, body) => {
    const result = await api(method, path, body);
    if (method === "GET" && path === taxiList && ++reads === 1) return stale.promise;
    if (method === "DELETE") throw new h.ApiError(404, "Нет подтверждения");
    return result;
  };
  byText(tree, "Поделиться поездкой с близким").props.onClick();
  await all(render(taxiTarget)).find(n => n.props.className?.includes("list-row--link")).props.onClick();
  tree = render(taxiTarget);
  navigator.share = () => system.promise;
  const sending = byText(tree, "Отправить").props.onClick();
  const copy = byText(tree, "Скопировать");
  await revokeTaxi(tree).props.onClick(); await tick();
  stale.resolve([taxiShare]); system.reject(new Error("Нет системного доступа"));
  await sending; await tick(); await copy.props.onClick();
  assert.equal(reads, 2);
  assert.deepEqual(h.clip, []);
  assert.ok(!text(render(taxiTarget)).includes(LINK));
});

async function confirmedTaxiShare() {
  const list = deferred();
  const tree = await open({ props: taxiTarget });
  const api = h.api;
  let reads = 0;
  h.api = (method, path, body) => {
    if (method === "GET" && path === taxiList) {
      reads++;
      return list.promise;
    }
    return api(method, path, body);
  };
  byText(tree, "Поделиться поездкой с близким").props.onClick();
  await all(render(taxiTarget)).find(n => n.props.className?.includes("list-row--link")).props.onClick();
  assert.equal(reads, 1);
  assert.deepEqual(await api("GET", taxiList), [taxiShare]);
  const confirmed = render(taxiTarget);
  assert.ok(text(confirmed).includes(LINK));
  assert.ok(text(confirmed).includes("Ссылка готова"));
  return { list, api, copy: byText(confirmed, "Скопировать") };
}

await test("такси: подтверждённую ссылку можно отозвать после временного отказа фонового GET", async () => {
  for (const status of [503, 0, 408, 429]) {
    const { list, api } = await confirmedTaxiShare();
    list.reject(new h.ApiError(status, "Список недоступен"));
    await tick();
    const view = render(taxiTarget);
    assert.ok(text(view).includes(LINK), "Потеряна подтверждённая ссылка после " + status);
    const revoke = revokeTaxi(view);
    assert.equal(revoke.props.disabled, false);
    await revoke.props.onClick();
    assert.deepEqual(await api("GET", taxiList), []);
    assert.deepEqual(h.calls.filter(([method]) => method !== "GET").map(([method]) => method), ["POST", "DELETE"]);
    assert.ok(!text(render(taxiTarget)).includes(LINK));
    unmount();
  }
});

await test("такси: запрет, неверный, пустой или истёкший список убирают выдачу и прежнее копирование", async () => {
  for (const result of [401, 403, 404, [], [{ ...taxiShare, order_id: 6 }], { items: [taxiShare] },
    [{ ...taxiShare, expires_at: "2000-01-01T00:00:00Z" }], [{ ...taxiShare, contact_id: null }]]) {
    const { list, copy } = await confirmedTaxiShare();
    if (typeof result === "number") list.reject(new h.ApiError(result, "Отказ"));
    else list.resolve(result);
    await tick();
    await copy.props.onClick();
    assert.deepEqual(h.clip, []);
    const view = render(taxiTarget);
    assert.ok(!text(view).includes(LINK));
    assert.ok(!text(view).includes("Ссылка готова"));
    assert.equal(revokeTaxi(view), undefined);
    unmount();
  }
});

await test("такси: поздний список после успешного отзыва не возвращает ссылку", async () => {
  const props = { orderId: 5 };
  const issued = taxiShare;
  const held = deferred();
  let loading = false;
  let tree = await open({ props, createdShare: issued });
  const api = h.api;
  h.api = async (method, path, body) => {
    if (method === "GET" && /shares$/.test(path)) {
      loading = true;
      return held.promise;
    }
    return api(method, path, body);
  };
  byText(tree, "Поделиться поездкой с близким").props.onClick();
  tree = render(props);
  const contact = all(tree).find(n => n.type === "button" && n.props.className?.includes("list-row--link"));
  await contact.props.onClick();
  assert.ok(loading, "перечитывание после создания действительно началось");
  tree = render(props);
  assert.ok(text(tree).includes(LINK));
  const revoke = all(tree).find(n => n.type === "button" && n.props["aria-label"] === "Отозвать доступ");
  await revoke.props.onClick();
  assert.deepEqual(await api("GET", "/instant/orders/5/shares"), []);
  assert.ok(!text(render(props)).includes(LINK));
  held.resolve([issued]);
  await tick();
  assert.ok(!text(render(props)).includes(LINK), "старый GET не должен восстановить отозванную ссылку");
});

await test("такси: при смене заказа старая ссылка пропадает до следующего GET", async () => {
  const issued = taxiShare;
  assert.ok(text(await open({ props: { orderId: 5 }, shares: [issued] })).includes(LINK));
  assert.ok(!text(render({ orderId: 6 })).includes(LINK), "ссылка заказа 5 не должна отображаться в заказе 6");
});

await test("такси: завершение создания в прежнем аккаунте не показывает его ссылку", async () => {
  const props = { orderId: 5 };
  const created = deferred();
  const issued = taxiShare;
  let tree = await open({ props });
  const api = h.api;
  h.api = (method, path, body) => method === "POST" && /\/share$/.test(path)
    ? created.promise
    : api(method, path, body);
  byText(tree, "Поделиться поездкой с близким").props.onClick();
  const picker = all(render(props)).find(n => n.type === "button" && n.props.className?.includes("list-row--link"));
  const pending = picker.props.onClick();
  h.generation = "B";
  tree = render(props);
  await flushEffects();
  created.resolve(issued);
  await pending;
  await tick();
  assert.ok(!text(render(props)).includes(LINK));
  assert.ok(!text(render(props)).includes("Ссылка готова"));
});

await test("такси: отзыв одной ссылки не откатывает подтверждённый отзыв другой", async () => {
  const props = { orderId: 5 };
  const first = taxiShare;
  const second = { ...first, id: first.id + 1, token: "mnoPQR123_-uvwXYZ" };
  const tree = await open({ props, shares: [first, second] });
  const held = deferred();
  const api = h.api;
  const requested = [];
  h.api = (method, path, body) => {
    if (method === "DELETE") {
      requested.push(path);
      if (path.endsWith("/" + first.id)) return held.promise;
    }
    return api(method, path, body);
  };
  const revokeButtons = (view) => all(view).filter(n => n.type === "button" && n.props["aria-label"] === "Отозвать доступ");
  const pending = revokeButtons(tree)[0].props.onClick();
  const remaining = revokeButtons(render(props))[0];
  assert.equal(remaining.props.disabled, true);
  await remaining.props.onClick();
  assert.equal(requested.length, 1, "одновременно можно изменять только одну ссылку");
  held.reject(new Error("First DELETE failed"));
  await pending;
  await revokeButtons(render(props))[1].props.onClick();
  assert.equal(requested.length, 2);
  assert.equal(revokeButtons(render(props)).length, 1);
  assert.ok(text(render(props)).includes(LINK), "ошибка первого отзыва сохраняет первую ссылку");
  assert.ok(!text(render(props)).includes(second.token), "успех второго отзыва сохраняется");
});

await test("такси: на границе срока ссылка исчезает, старые кнопки не копируют её", async () => {
  const props = { orderId: 5 };
  const deadline = Date.now() + 60_000;
  const issued = { ...taxiShare, expires_at: new Date(deadline).toISOString() };
  const tree = await open({ props, shares: [issued] });
  const copy = byText(tree, "Скопировать");
  assert.ok(copy);
  const now = Date.now;
  Date.now = () => deadline;
  try {
    await copy.props.onClick();
    assert.deepEqual(h.clip, []);
    assert.ok(!text(render(props)).includes(LINK));
    assert.ok(byText(render(props), "Поделиться поездкой с близким"));
  } finally {
    Date.now = now;
  }
});

await test("такси: ответ без срока или с уже истёкшим сроком не даёт готовую ссылку", async () => {
  const props = { orderId: 5 };
  for (const expires_at of [null, "истёкшая-дата", new Date(Date.now() - 60_000).toISOString()]) {
    const tree = await shareWithMama({ props, createdShare: { ...taxiShare, expires_at } });
    assert.ok(!text(tree).includes(LINK));
    assert.ok(!text(tree).includes("Ссылка готова"));
  }
});

console.log(`Share-trip link: ${total - bad}/${total} passed; ${bad} failed`);
console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
