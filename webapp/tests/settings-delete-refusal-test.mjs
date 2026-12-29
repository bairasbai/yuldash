// ================================================================
//  «Удалить аккаунт» на сайте: отказ сервера 409 — его текст, а не «проверь связь» (решение 24.10.2026).
//
//  Было: любой отказ удаления прятался за «Не получилось удалить аккаунт. Проверь связь и попробуй ещё
//  раз». Водитель после отмены в пути (удаление держится 6 ч, а при открытом разборе — до его закрытия),
//  должник по комиссии, пассажир с живой бронью — все видели «проверь связь» и жали снова. Сервер же
//  объясняет, что закрыть и когда можно: этот текст человеку и нужен. Сбой сети — как раньше.
//
//  Исполняем настоящий экран на стенде shallow-harness.mjs.
// ================================================================
import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
globalThis.localStorage ??= { getItem: () => null, setItem() {}, removeItem() {} };

const HOLD = "Удалить аккаунт можно будет не раньше 24.10 18:40 по времени Уфы. Недавно поездку отменили, " +
  "когда пассажир был в машине: 6 часов после отмены он может сообщить о проблеме, и данные поездки нужны для разбора.";

async function openSettings(failure, options = {}) {
  const bashkir = options.lang === "ba";
  const Screen = await bundleComponent("src/screens/SettingsScreen.tsx", {
    define: { "import.meta.env": "{}" },
    mocks: {
      "react-router-dom": `export const useNavigate=()=>p=>{globalThis.__set.nav.push(p);};`,
      "/i18n/lang": langMock(options.lang ?? "ru"),
      "/auth/AuthProvider": `export const useAuth=()=>({user:globalThis.__set.user,logout:async()=>{
        const s=globalThis.__set;s.loggedOut++;
        if(s.logoutHook)return await s.logoutHook();
        if(s.logoutFailure)throw new Error("synthetic logout failure");
        s.token=null;s.generation="settings-guest";}});`,
      "/theme": `export const useTheme=()=>["system",()=>{}];`,
      "/fontScale": `export const useFontScale=()=>["normal",()=>{}];`,
      "/uiPrefs": `export const getUiPref=()=>true;export const setUiPref=()=>{};`,
      "/api/client": `export class ApiError extends Error{constructor(status,message){super(message);this.status=status;}}
        export const getSessionGeneration=()=>globalThis.__set.generation,getToken=()=>globalThis.__set.token;`,
      "/utils/bookingCommandStore": `export const bookingCommandOwner=(user,generation)=>({userId:user.id,generation,namespace:"owner:"+user.id}),
        rememberDeletedAccountCleanup=owner=>{globalThis.__set.pendingCleanup.set(owner.generation,owner);},
        pendingDeletedAccountCleanup=async()=>{const s=globalThis.__set;if(s.pendingHook)await s.pendingHook();return [...s.pendingCleanup.values()];},
        purgeBookingCommands=async owner=>{const s=globalThis.__set;s.purged.push({...owner});
          if(s.purgeHook)await s.purgeHook();if(s.purgeFailure)throw new Error("synthetic purge failure");},
        finishDeletedAccountCleanup=async (owner,{retainTask=false}={})=>{
          const s=globalThis.__set;
          if(s.journalFailure)throw new Error(s.journalFailure);
          await purgeBookingCommands(owner);
          if(!retainTask)s.pendingCleanup.delete(owner.generation);
        },
        retryDeletedAccountCleanup=async()=>{};`,
      "/utils/storageHealth": `export const reportStorageFailure=()=>{globalThis.__set.storageReports++;};export const storageFenced=()=>false;`,
      "/api/auth": `import {ApiError} from "/api/client";
        export const deleteAccount=async()=>{const s=globalThis.__set;s.deleteCalls++;const f=s.failure;
          if(s.deleteHook)return await s.deleteHook();
          if(!f) return s.deleteResult??{ok:true};
          if(f.status) throw new ApiError(f.status,f.message);
          throw new TypeError("Failed to fetch");};`,
    },
  });
  globalThis.__set = { nav: [], loggedOut: 0, failure, generation: "settings-session", token: "owner-token",
    user: { id: 1 }, deleteCalls: 0, purged: [], pendingCleanup: new Map(), storageReports: 0, ...options };
  const h = mount(Screen);
  h.render();
  await h.settle();
  if (options.skipDelete) return h;
  button(h.tree, bashkir ? "Аккаунтты бөтөрөргә" : "Удалить аккаунт").props.onClick();
  await h.settle();
  button(h.tree, bashkir ? "Эйе, мәңгегә бөтөр" : "Да, удалить навсегда").props.onClick();
  await h.settle();
  return h;
}

await t.test("409 сервера (отмена в пути) — его текст, без «проверь связь»; аккаунт на месте", async () => {
  const h = await openSettings({ status: 409, message: HOLD });
  const s = text(h.tree);
  assert.ok(s.includes(HOLD), s);
  assert.ok(!s.includes("Проверь связь"), "отказ сервера выдан за сбой сети");
  assert.equal(globalThis.__set.loggedOut, 0, "отказ — а сессию стёрли");
  assert.deepEqual(globalThis.__set.nav, []);
  assert.ok(all(h.tree).some(n => n.props?.role === "alert" && text(n).includes(HOLD)));
});

await t.test("сбой сети — как раньше: «Проверь связь»", async () => {
  const h = await openSettings({ message: "" });
  assert.ok(text(h.tree).includes("Не получилось удалить аккаунт. Проверь связь и попробуй ещё раз."));
});

await t.test("удаление прошло — выход и экран старта", async () => {
  await openSettings(null);
  assert.equal(globalThis.__set.loggedOut, 1);
  assert.deepEqual(globalThis.__set.nav, ["/splash"]);
});

for (const journalFailure of ["backup unreadable", "conflicting owners"]) {
  await t.test(`подтверждённое удаление при отказе выхода ждёт проверки журнала (${journalFailure})`, async () => {
    const h = await openSettings(null, { logoutFailure: true, journalFailure });
    const state = globalThis.__set;
    const owner = { userId: 1, generation: "settings-session", namespace: "owner:1" };
    assert.deepEqual(state.purged, []);
    assert.deepEqual([...state.pendingCleanup.values()], [owner]);
    assert.equal(state.storageReports, 1, "the confirmed deleted session must be fenced");
    assert.equal(state.deleteCalls, 1);
    assert.ok(text(h.tree).includes("Аккаунт удалён на сервере"));
    assert.deepEqual(state.nav, []);
  });
}

await t.test("подтверждённое удаление: ошибка logout не пропускает адресную очистку и не предлагает DELETE снова", async () => {
  const h = await openSettings(null, { logoutFailure: true });
  assert.equal(globalThis.__set.deleteCalls, 1);
  assert.deepEqual(globalThis.__set.purged, [{ userId: 1, generation: "settings-session", namespace: "owner:1" }]);
  assert.ok(text(h.tree).includes("Аккаунт удалён на сервере"));
  assert.ok(!text(h.tree).includes("Не получилось удалить аккаунт"));
  assert.equal(button(h.tree, "Да, удалить навсегда"), undefined);
  assert.equal(button(h.tree, "Удалить аккаунт").props.disabled, true);
  assert.deepEqual(globalThis.__set.nav, []);
  globalThis.__set.logoutFailure = false;
  all(h.tree).find(n => n.type === "SettingsNavRow" && n.props.title === "Выйти из аккаунта").props.onClick();
  await h.settle();
  button(h.tree, "Выйти").props.onClick();
  await h.settle();
  assert.equal(globalThis.__set.loggedOut, 2);
  assert.equal(globalThis.__set.deleteCalls, 1);
  assert.equal(globalThis.__set.token, null);
  assert.deepEqual(globalThis.__set.purged.map(owner => owner.namespace), ["owner:1", "owner:1"]);
  assert.equal(globalThis.__set.pendingCleanup.size, 0);
});

await t.test("после ошибки очистки повтор выхода повторяет адресную очистку без удаления на сервере", async () => {
  const h = await openSettings(null, { logoutFailure: true, purgeFailure: true });
  assert.equal(globalThis.__set.pendingCleanup.size, 1);
  globalThis.__set.logoutFailure = false;
  globalThis.__set.purgeFailure = false;
  all(h.tree).find(n => n.type === "SettingsNavRow" && n.props.title === "Выйти из аккаунта").props.onClick();
  await h.settle();
  button(h.tree, "Выйти").props.onClick();
  await h.settle();
  assert.deepEqual(globalThis.__set.purged.map(owner => owner.generation), ["settings-session", "settings-session"]);
  assert.equal(globalThis.__set.deleteCalls, 1);
  assert.equal(globalThis.__set.pendingCleanup.size, 0);
});

await t.test("удержанное чтение задач выхода не закрывает вошедший позже аккаунт", async () => {
  const h = await openSettings(null, { skipDelete: true });
  let resume;
  let reads = 0;
  globalThis.__set.pendingHook = () => { reads++; return new Promise(resolve => { resume = resolve; }); };
  all(h.tree).find(n => n.type === "SettingsNavRow" && n.props.title === "Выйти из аккаунта").props.onClick();
  await h.settle();
  const confirm = button(h.tree, "Выйти").props.onClick;
  confirm(); confirm();
  assert.equal(reads, 1);
  globalThis.__set.generation = "new-owner";
  globalThis.__set.token = "new-owner-token";
  resume();
  await h.settle();
  assert.equal(globalThis.__set.loggedOut, 0);
  assert.equal(globalThis.__set.token, "new-owner-token");
});

await t.test("после подтверждённого удаления сообщение о сбое очистки остаётся на башкирском", async () => {
  const h = await openSettings(null, { lang: "ba", logoutFailure: true });
  assert.equal(globalThis.__set.deleteCalls, 1);
  assert.ok(all(h.tree).some(n => n.props?.role === "alert" && text(n).includes("Был ҡоролмала таҙартыуҙы тамамлап булманы.")));
  assert.equal(button(h.tree, "Эйе, мәңгегә бөтөр"), undefined);
});

await t.test("повтор старого callback не отправляет второй DELETE после подтверждения", async () => {
  const h = await openSettings(null, { skipDelete: true, logoutFailure: true });
  button(h.tree, "Удалить аккаунт").props.onClick();
  await h.settle();
  const confirm = button(h.tree, "Да, удалить навсегда").props.onClick;
  confirm();
  confirm();
  await h.settle();
  confirm();
  await h.settle();
  assert.equal(globalThis.__set.deleteCalls, 1);
  assert.equal(globalThis.__set.purged.length, 1);
});

await t.test("без ok:true локальная сессия и очередь остаются нетронутыми", async () => {
  await openSettings(null, { deleteResult: { ok: false } });
  assert.equal(globalThis.__set.loggedOut, 0);
  assert.deepEqual(globalThis.__set.purged, []);
});

await t.test("после подтверждения удаления чужая сессия не выходит и не получает ошибку/переход", async () => {
  const h = await openSettings(null, { deleteHook: async () => {
    globalThis.__set.generation = "other-session";
    globalThis.__set.token = "other-token";
    globalThis.__set.user = { id: 2 };
    return { ok: true };
  }, purgeFailure: true });
  assert.equal(globalThis.__set.loggedOut, 0);
  assert.equal(globalThis.__set.storageReports, 0);
  assert.deepEqual(globalThis.__set.nav, []);
  assert.deepEqual(globalThis.__set.purged.map(owner => owner.namespace), ["owner:1"]);
  assert.ok(!text(h.tree).includes("Не удалось завершить очистку"));
});

await t.test("смена сессии во время logout не затрагивает очередь/ошибку нового владельца", async () => {
  await openSettings(null, { logoutHook: async () => {
    globalThis.__set.generation = "other-session";
    globalThis.__set.token = "other-token";
    globalThis.__set.user = { id: 2 };
    throw new Error("synthetic logout failure after replacement");
  }, purgeFailure: true });
  assert.deepEqual(globalThis.__set.purged.map(owner => owner.namespace), ["owner:1"]);
  assert.equal(globalThis.__set.storageReports, 0);
  assert.deepEqual(globalThis.__set.nav, []);
});

await t.test("обычный выход показывает ожидание, исключает второй запуск и сообщает ошибку", async () => {
  let reject;
  const waiting = new Promise((_, fail) => { reject = fail; });
  const h = await openSettings(null, { skipDelete: true, logoutHook: () => waiting });
  all(h.tree).find(n => n.type === "SettingsNavRow" && n.props.title === "Выйти из аккаунта").props.onClick();
  await h.settle();
  const confirm = button(h.tree, "Выйти");
  confirm.props.onClick();
  confirm.props.onClick();
  await h.settle();
  assert.equal(globalThis.__set.loggedOut, 1);
  assert.equal(button(h.tree, "Выходим…").props.disabled, true);
  reject(new Error("synthetic logout failure"));
  await h.settle();
  assert.ok(all(h.tree).some(n => n.props?.role === "alert" && text(n).includes("Не получилось выйти")));
  assert.equal(button(h.tree, "Выйти").props.disabled, false);
  assert.equal(globalThis.__set.deleteCalls, 0);
});

t.done();
