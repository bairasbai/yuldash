import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const tests = checker();
const fixture = () => globalThis.reportContextFixture;
const labels = {
  ru: { reason: "Грубость", submit: "Отправить жалобу", success: "Жалоба отправлена" },
  ba: { reason: "Ҡупаллыҡ", submit: "Зарланыуҙы ебәрергә", success: "Зарланыу ебәрелде" },
};

globalThis.fetch = async () => { throw new Error("Native network forbidden"); };

function held() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function receipt(body) {
  return { id: 21, category: body.category, status: "new", created_at: "2030-09-01T00:00:00+00:00" };
}

function setup(search, extra = {}) {
  globalThis.reportContextFixture = {
    search, key: "first-opening", userId: 29107, generation: "account-a", status: "authed",
    reports: [], blocks: [], tracks: [], routes: [], lookups: [],
    people: async () => [{ id: 41, name: "Учебный участник" }],
    send: async body => receipt(body),
    block: async id => ({ user_id: fixture().userId, blocked_user_id: id }),
    ...extra,
  };
}

const modules = new Map();
function screen(language) {
  if (!modules.has(language)) modules.set(language, bundleComponent("src/screens/ReportScreen.tsx", {
    mocks: {
      "react-router-dom": "const f=()=>globalThis.reportContextFixture;" +
        "export const useSearchParams=()=>[new URLSearchParams(f().search)];" +
        "export const useNavigate=()=>path=>f().routes.push(path);" +
        "export const useLocation=()=>({key:f().key,search:f().search});",
      "/i18n/lang": langMock(language),
      "/auth/AuthProvider": "const f=()=>globalThis.reportContextFixture;export const useAuth=()=>({status:f().status,user:{id:f().userId}});",
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/api/client": "const f=()=>globalThis.reportContextFixture;export class ApiError extends Error {constructor(status){super('Synthetic failure');this.status=status;}}" +
        "(globalThis.reportContextErrors??={})[" + JSON.stringify(language) + "]=ApiError;" +
        "export const getSessionGeneration=()=>f().generation;" +
        "export const isAccountSession=o=>o.userId===f().userId && o.generation===f().generation;",
      "/api/driver": "const f=()=>globalThis.reportContextFixture;export async function fetchDriverPublic(id) { f().lookups.push(id);return f().lookup?f().lookup(id):{id,name:'Учебный водитель '+id}; }",
      "/api/safety": "const f=()=>globalThis.reportContextFixture;export const fetchReportableUsers=signal=>f().people(signal);" +
        "export async function sendReport(body,scope) { const s=f();if(s.beforeWire)await s.beforeWire();scope?.beforePost?.();s.reports.push({body,scope});return s.send(body); }" +
        "export async function blockUser(id,scope) { const s=f();scope?.beforePost?.();s.blocks.push({id,scope});return s.block(id); }",
      "/analytics": "export const track=event=>globalThis.reportContextFixture.tracks.push(event);",
    },
  }));
  return modules.get(language);
}

async function open(language = "ru") {
  const outer = mount(await screen(language));
  let inside;
  let key;
  const current = () => inside ?? outer;
  async function sync() {
    globalThis.__sh = outer.state;
    const node = outer.render();
    if (typeof node?.type === "function") {
      if (!inside || key !== node.key) {
        inside?.unmount();
        inside = mount(node.type, node.props);
        key = node.key;
      }
    } else {
      inside?.unmount();
      inside = undefined;
    }
    globalThis.__sh = current().state;
    await current().settle();
  }
  await sync();
  return { language, get tree() { return current().tree; }, sync, close() { inside?.unmount(); outer.unmount(); } };
}

const field = view => ofType(view.tree, "textarea")[0]?.props;
const checkbox = view => all(view.tree).find(node => node.type === "input" && node.props.type === "checkbox")?.props;
const sendButton = view => button(view.tree, labels[view.language].submit)?.props;

async function fill(view, reason = "Учебный комментарий") {
  button(view.tree, labels[view.language].reason).props.onClick();
  field(view).onChange({ target: { value: reason } });
  await view.sync();
}

await tests.test("changing the recipient in the same page retires the old draft and untrusted label", async () => {
  setup("?user=41&name=Непроверенная");
  const view = await open();
  await fill(view);
  fixture().search = "?user=42&name=Другая подпись";
  fixture().key = "next-opening";
  await view.sync();
  assert.doesNotMatch(text(view.tree), /Непроверенная|Другая подпись/);
  assert.equal(field(view).value, "");
  assert.equal(sendButton(view).disabled, true);
  view.close();
});

await tests.test("same context under a new authenticated account does not retain the draft", async () => {
  setup("?order=11");
  const view = await open("ba");
  await fill(view, "Һынау");
  fixture().userId = 29108;
  fixture().generation = "account-b";
  await view.sync();
  assert.equal(field(view).value, "");
  assert.equal(sendButton(view).disabled, true);
  view.close();
});

await tests.test("late report response never starts the previous recipient block", async () => {
  const result = held();
  setup("?user=41", { send: () => result.promise });
  const view = await open();
  await fill(view);
  checkbox(view).onChange({ target: { checked: true } });
  await view.sync();
  sendButton(view).onClick();
  await view.sync();
  assert.equal(fixture().reports.length, 1);
  fixture().search = "?user=42";
  fixture().key = "second-opening";
  await view.sync();
  result.resolve(receipt(fixture().reports[0].body));
  await view.sync();
  assert.deepEqual(fixture().blocks, []);
  assert.deepEqual(fixture().tracks, []);
  assert.equal(field(view).value, "");
  view.close();
});

await tests.test("a retained report before its wire check cannot post from the next opening", async () => {
  const wire = held();
  setup("?user=41", { beforeWire: () => wire.promise });
  const view = await open();
  await fill(view);
  sendButton(view).onClick();
  fixture().search = "?user=42";
  fixture().key = "second-opening";
  await view.sync();
  wire.resolve();
  await view.sync();
  assert.deepEqual(fixture().reports, []);
  view.close();
});

await tests.test("duplicate callbacks from one opening submit only one report", async () => {
  const result = held();
  setup("?booking=11", { send: () => result.promise });
  const view = await open();
  await fill(view);
  const onclick = sendButton(view).onClick;
  onclick();
  onclick();
  await view.sync();
  assert.equal(fixture().reports.length, 1);
  result.resolve(receipt(fixture().reports[0].body));
  await view.sync();
  view.close();
});

await tests.test("malformed success response leaves the draft and performs no optional block", async () => {
  setup("?user=41", { send: async () => ({ id: 21, category: "late", status: "new", created_at: "2030-09-01T00:00:00+00:00" }) });
  const view = await open();
  await fill(view);
  checkbox(view).onChange({ target: { checked: true } });
  await view.sync();
  sendButton(view).onClick();
  await view.sync();
  assert.deepEqual(fixture().blocks, []);
  assert.deepEqual(fixture().tracks, []);
  assert.equal(field(view).value, "Учебный комментарий");
  assert.equal(sendButton(view).disabled, true);
  view.close();
});

await tests.test("known booking keeps a single context and never blocks a query target", async () => {
  setup("?booking=11&user=41");
  const view = await open();
  await fill(view);
  assert.equal(checkbox(view), undefined);
  sendButton(view).onClick();
  await view.sync();
  assert.deepEqual(fixture().reports.map(item => item.body), [{
    target_user_id: null, category: "rude", reason: "Учебный комментарий", booking_id: 11, order_id: null,
  }]);
  assert.deepEqual(fixture().blocks, []);
  view.close();
});

await tests.test("ambiguous report parameters do not open a command", async () => {
  setup("?booking=11&order=12");
  const view = await open();
  assert.equal(field(view), undefined);
  assert.equal(sendButton(view), undefined);
  assert.equal(fixture().reports.length, 0);
  view.close();
});


await tests.test("a list failure leaves the form recoverable for the same owner", async () => {
  let attempts = 0;
  setup("", { people: async () => {
    if (++attempts === 1) return { items: [] };
    return [{ id: 41, name: "Учебный участник" }];
  } });
  const view = await open();
  assert.equal(ofType(view.tree, "ErrorState").length, 1);
  ofType(view.tree, "ErrorState")[0].props.onRetry();
  await view.sync();
  const select = ofType(view.tree, "select")[0].props;
  select.onChange({ target: { value: "41" } });
  await view.sync();
  await fill(view);
  assert.equal(sendButton(view).disabled, false);
  assert.equal(attempts, 2);
  view.close();
});

await tests.test("a failed name lookup leaves reporting ready without unverified block consent", async () => {
  setup("?user=41&name=Непроверенное имя", { lookup: async () => { throw new Error("Synthetic lookup failure"); } });
  const view = await open();
  await fill(view);
  assert.equal(checkbox(view), undefined);
  sendButton(view).onClick();
  await view.sync();
  assert.equal(fixture().reports[0].body.target_user_id, 41);
  assert.deepEqual(fixture().blocks, []);
  view.close();
});

await tests.test("valid explicit block follows one report and an uncertain block never repeats it", async () => {
  setup("?user=41", { block: async id => ({ user_id: 99, blocked_user_id: id }) });
  const view = await open();
  await fill(view);
  checkbox(view).onChange({ target: { checked: true } });
  await view.sync();
  const click = sendButton(view).onClick;
  click();
  await view.sync();
  assert.equal(fixture().reports.length, 1);
  assert.deepEqual(fixture().blocks.map(item => item.id), [41]);
  assert.deepEqual(fixture().tracks, ["report_create"]);
  assert.match(text(view.tree), /Не удалось подтвердить блокировку/);
  click();
  await view.sync();
  assert.equal(fixture().reports.length, 1);
  assert.equal(fixture().blocks.length, 1);
  view.close();
});

await tests.test("an uncertain report keeps a draft and neither retries nor blocks", async () => {
  setup("?user=41", { send: async () => { throw new Error("Synthetic disconnected response"); } });
  const view = await open();
  await fill(view);
  checkbox(view).onChange({ target: { checked: true } });
  await view.sync();
  const click = sendButton(view).onClick;
  click();
  await view.sync();
  assert.equal(field(view).value, "Учебный комментарий");
  assert.equal(sendButton(view).disabled, true);
  assert.equal(fixture().reports.length, 1);
  assert.deepEqual(fixture().blocks, []);
  click();
  await view.sync();
  assert.equal(fixture().reports.length, 1);
  view.close();
});

await tests.test("actual safety adapters preserve payloads and one scoped attempt", async () => {
  const transport = "export const apiPost=async(path,body,options)=>{options?.beforePost?.();globalThis.reportWire.push({path,body,options});};" +
    "export const apiGet=async(path,options)=>{globalThis.reportWire.push({path,options});return [];};" +
    "export const apiDelete=async()=>{throw new Error('Unexpected delete');};export const getSessionGeneration=()=> 'account-a';";
  const mocks = { "./client": transport };
  const send = await bundleComponent("src/api/safety.ts", { exportName: "sendReport", mocks });
  const block = await bundleComponent("src/api/safety.ts", { exportName: "blockUser", mocks });
  const list = await bundleComponent("src/api/safety.ts", { exportName: "fetchReportableUsers", mocks });
  globalThis.reportWire = [];
  const ctrl = new AbortController();
  let before = 0;
  const scope = { generation: "account-a", signal: ctrl.signal, beforePost: () => { before++; } };
  await send({ category: "rude", target_user_id: 41, reason: "Synthetic" }, scope);
  await block(41, scope);
  await list(ctrl.signal, "account-a");
  await block(42);

  assert.equal(before, 2);
  const [report, blocked, users, legacy] = globalThis.reportWire;
  assert.equal(report.path, "/reports");
  assert.deepEqual(report.body, { target_user_id: 41, category: "rude", reason: "Synthetic", order_id: null, booking_id: null });
  assert.equal(blocked.path, "/blocks");
  assert.deepEqual(blocked.body, { blocked_user_id: 41 });
  for (const call of [report, blocked]) {
    assert.equal(call.options.oneShot, true);
    assert.equal(call.options._generation, "account-a");
    assert.equal(call.options.signal, ctrl.signal);
  }
  assert.deepEqual(users, { path: "/reportable-users", options: { signal: ctrl.signal, _generation: "account-a", cache: "no-store" } });
  assert.deepEqual(legacy, { path: "/blocks", body: { blocked_user_id: 42 }, options: undefined });
});

await tests.test("an old submit cannot report or block the previous list selection", async () => {
  setup("", { people: async () => [{ id: 41, name: "Первый участник" }, { id: 42, name: "Второй участник" }] });
  const view = await open();
  ofType(view.tree, "select")[0].props.onChange({ target: { value: "41" } });
  await view.sync();
  await fill(view);
  checkbox(view).onChange({ target: { checked: true } });
  await view.sync();
  const savedSubmit = sendButton(view).onClick;
  ofType(view.tree, "select")[0].props.onChange({ target: { value: "42" } });
  await view.sync();
  assert.equal(checkbox(view).checked, false);
  savedSubmit();
  await view.sync();
  assert.equal(fixture().reports.length, 0);
  assert.equal(fixture().blocks.length, 0);

  sendButton(view).onClick();
  await view.sync();
  assert.deepEqual(fixture().reports.map(item => item.body.target_user_id), [42]);
  assert.deepEqual(fixture().blocks, []);
  view.close();
});

await tests.test("an explicit rejection retires the old action and keeps a fresh retry", async () => {
  let attempt = 0;
  setup("?booking=11", { send: async body => {
    if (++attempt === 1) throw new globalThis.reportContextErrors.ru(422);
    return receipt(body);
  } });
  const view = await open();
  await fill(view);
  const previous = sendButton(view).onClick;
  previous();
  await view.sync();
  assert.equal(fixture().reports.length, 1);
  assert.equal(field(view).value, "Учебный комментарий");
  const fresh = sendButton(view).onClick;
  previous();
  await view.sync();
  assert.equal(fixture().reports.length, 1);
  fresh();
  await view.sync();
  assert.equal(fixture().reports.length, 2);
  view.close();
});

await tests.test("a retired list retry cannot replace the confirmation of a running report", async () => {
  let reads = 0;
  const reply = held();
  const staleList = held();
  setup("", { people: async () => {
    if (++reads === 1) throw new Error("Synthetic list failure");
    if (reads === 2) return [{ id: 41, name: "Учебный участник" }];
    return staleList.promise;
  }, send: () => reply.promise });
  const view = await open();
  const retry = ofType(view.tree, "ErrorState")[0].props.onRetry;
  retry();
  await view.sync();
  ofType(view.tree, "select")[0].props.onChange({ target: { value: "41" } });
  await view.sync();
  await fill(view);
  sendButton(view).onClick();
  await view.sync();
  retry();
  await view.sync();
  reply.resolve(receipt(fixture().reports[0].body));
  await view.sync();
  staleList.resolve([{ id: 41, name: "Учебный участник" }]);
  await view.sync();
  assert.equal(reads, 2);
  assert.equal(field(view), undefined);
  assert.match(text(view.tree), /Спасибо/);
  view.close();
});

tests.done();
