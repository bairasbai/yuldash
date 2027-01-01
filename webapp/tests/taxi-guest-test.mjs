import assert from "node:assert/strict";
import { indexedDB } from "fake-indexeddb";
import { load, mount, settle, all, text, REACT, JSX, LANG } from "./fake-react.mjs";

const h = globalThis.__taxiGuest = { generation: "one", posts: [], calls: [] };
globalThis.indexedDB = indexedDB;
globalThis.window = { location: { origin: "https://app.yulbash.ru", hash: "" }, setTimeout, setInterval, addEventListener() {}, removeEventListener() {} };
globalThis.document = { addEventListener() {}, removeEventListener() {} };
const api = await load(
  'export * from "./src/api/taxiGuest";export {default as Guest} from "./src/screens/TaxiGuestScreen";export {default as Card} from "./src/components/TaxiGuestAccessCard";',
  [
    [/^react$/, REACT + "export const useSyncExternalStore=(_,read)=>read();"],
    [/^react\/jsx-runtime$/, JSX],
    [/\/i18n\/lang$/, LANG],
    [/\/i18n\/languagePreference$/, "export const getLanguage=()=>'ru';"],
    [/\/utils\/sessionCredentials$/, "export const subscribeSessionChanges=()=>()=>{};"],
    [/\/client$/, `
      const h=globalThis.__taxiGuest;
      export class ApiError extends Error {}
      export const getSessionGeneration=()=>h.generation;
      export const getAccountSession=()=>({generation:h.generation,userId:1});
      export const isAccountSession=o=>o.generation===h.generation;
      export const apiCommand=(path,owner,options)=>{ h.calls.push({path,owner,options});return h.send(options); };
      export const apiPost=(path,body,options)=>{ h.posts.push({path,body,options});h.onPost?.();return h.view; };
    `],
  ],
);
const key = "a".repeat(64);
const link = window.location.origin + "/taxi-guest#" + key;
assert.equal(api.checkGuestUrl(link, window.location.origin), link);
for (const url of [link.replace("app.", "another."), link.replace("#", "?key="), link + "0", link.replace("taxi-guest", "help")]) {
  assert.throws(() => api.checkGuestUrl(url, window.location.origin));
}
const invalid = mount(api.Guest, {});
assert.match(text(invalid.tree), /Ссылка неполная/);
assert.equal(h.posts.length, 0);
invalid.unmount();
console.log("PASS Guest rejects malformed links before the first request");

const [first, second] = await Promise.all([api.guestSession(key), api.guestSession(key)]);
assert.match(first, /^[a-f0-9]{64}$/);
assert.equal(first, second);
assert.notEqual(first, key);
assert.notEqual(first, await api.guestSession("b".repeat(64)));
console.log("PASS Concurrent tabs share the guest session only within one link");

const initial = { revision: 1, active: false, issue_allowed: true, revoke_allowed: false, confirm_allowed: false, confirmed: false };
h.send = async () => initial;
const root = mount(api.Card, { orderId: 5 });
const card = mount(root.tree.type, root.tree.props);
const click = async (view, label) => {
  const button = all(view.tree, "button").find(b => text(b) === label);
  assert.ok(button && !button.props.disabled, label);
  button.props.onClick();
  await settle(view);
};
await settle(card);
h.send = async () => { throw new Error("lost"); };
await click(card, "Создать ссылку");
h.send = async () => ({ ...initial, revision: 2, active: true, revoke_allowed: true, url: link });
await click(card, "Повторить");
assert.equal(h.calls[1].options.body, h.calls[2].options.body);
assert.match(JSON.parse(h.calls[1].options.body).key, /^[a-f0-9]{64}$/);
assert.ok(text(card.tree).includes(link));
h.send = async () => ({ ...initial, revision: 3 });
await click(card, "Отозвать доступ");
assert.equal(h.calls.at(-1).path, "/instant/orders/5/guest-access?revision=2");
assert.equal(h.calls.at(-1).options.method, "DELETE");
assert.ok(!text(card.tree).includes(link));
console.log("PASS Retry reuses the issuance key and revoke targets its revision");

h.send = async () => ({ ...initial, revision: 4, active: true, revoke_allowed: true });
await click(card, "Обновить доступ");
assert.match(text(card.tree), /Отозвать доступ/);
h.send = async () => ({ ...initial, revision: 5 });
await click(card, "Отозвать доступ");
assert.match(h.calls.at(-1).path, /revision=4$/);
console.log("PASS Customer can refresh and revoke a link issued elsewhere");

let finish;
h.send = () => new Promise(resolve => { finish = resolve; });
await click(card, "Создать ссылку");
h.generation = "two";
finish({ ...initial, revision: 6, active: true, url: link });
await settle(card);
assert.ok(!text(card.tree).includes(link));
assert.notEqual(root.render().key, "one:1:5:false:false");
card.unmount();
root.unmount();
console.log("PASS Late link cannot appear in a different account session");

window.location.hash = "#" + key;
h.view = { status: "waiting", reference: 5, from_text: "", to_text: "", plate: "", driver_phone: "", vehicle: "",
  can_claim: false, rating: "unavailable", price_consent_waiting: true };
const guest = mount(api.Guest, {});
const child = guest.tree.props.children.find(n => typeof n.type === "function");
let requestTimeout;
const viewRequested = new Promise((resolve, reject) => {
  h.onPost = resolve;
  requestTimeout = setTimeout(() => reject(new Error("Guest did not request the trip view")), 5000);
});
const trip = mount(child.type, child.props);
try {
  await viewRequested;
  await settle(trip);
  assert.equal(h.posts[0].path, "/instant/guest/view");
  assert.equal(h.posts[0].options.auth, false);
  assert.deepEqual(h.posts[0].body, { key, session_key: first, stars: undefined });
  assert.match(text(trip.tree), /Ждём подтверждения цены/);
  assert.equal(all(trip.tree, "button").length, 1);
  console.log("PASS Anonymous view has no payment, rating or trip commands while waiting");
} finally {
  clearTimeout(requestTimeout);
  delete h.onPost;
  trip.unmount();
  guest.unmount();
}
