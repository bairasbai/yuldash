// Отмена пассажиром из ожидающей брони и подтверждённой поездки.
// Экраны и диалог настоящие, серверные ответы подменены. Байты запроса проверяет driver-booking-decision-test.mjs.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { build } from "esbuild";
import { ROOT, all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";
import { openActiveTrip } from "./active-trip-fixture.mjs";
import { passengerDecisionStoreStub, passengerDecisionStub } from "./booking-command-stub.mjs";

const t = checker();
globalThis.document ??= { visibilityState: "visible", addEventListener() {}, removeEventListener() {} };
const L = (lang, ru, ba) => (lang === "ba" ? ba : ru);

// ---------------------------------------------------------------- api: причина уходит в теле
const api = await build({
  entryPoints: [ROOT + "src/api/bookings.ts"], bundle: true, write: false, format: "esm", platform: "node", logLevel: "silent",
  plugins: [{ name: "client", setup(b) {
    b.onResolve({ filter: /\/client$/ }, () => ({ path: "client", namespace: "c" }));
    b.onLoad({ filter: /.*/, namespace: "c" }, () => ({
      contents: `export const getAccountSession=()=>null,isAccountSession=()=>false;export const getSessionGeneration=()=>"A";export const getToken=()=>"test-token";export const apiGet=async()=>null;export const apiPost=async(p,b)=>{globalThis.__posts.push([p,b]);return{status:"cancelled"}};`,
      loader: "js",
    }));
  } }],
});
const B = await import("data:text/javascript;base64," + Buffer.from(api.outputFiles[0].text).toString("base64"));

await t.test("причины — три кода Android, все из белого списка сервера CANCEL_REASONS", () => {
  const codes = B.CANCEL_REASONS.map((r) => r.code);
  assert.deepEqual(codes, ["plans_changed", "found_other", "driver_no_response"]);
  const py = ROOT + "../backend/app/safety_logic.py";
  if (existsSync(py)) {
    const set = readFileSync(py, "utf8").match(/CANCEL_REASONS[^{]*\{([\s\S]*?)\}/)?.[1] ?? "";
    for (const c of codes) assert.ok(set.includes(`"${c}"`), `сервер не знает код ${c} — свёл бы его к «other»`);
  }
  const kt = ROOT + "../android/app/src/main/java/com/yuldash/app/PassengerCancellation.kt";
  if (existsSync(kt)) {
    const src = readFileSync(kt, "utf8");
    for (const r of B.CANCEL_REASONS) {
      assert.ok(src.includes(`"${r.code}" to appText("${r.ru}", "${r.ba}")`), "подпись причины не как в Android: " + r.code);
    }
  }
});

// ---------------------------------------------------------------- «Бронь»: только ждущая, только пассажир
async function openBooking(lang, role, status) {
  const Screen = await bundleComponent("src/screens/BookingScreen.tsx", {
    real: ["/components/PassengerCancellation"],
    mocks: {
      "react-router-dom": `export const Navigate="Navigate";export const useNavigate=()=>p=>globalThis.__bk.nav.push(p);export const useParams=()=>({id:"42"});`,
      "/i18n/lang": langMock(lang),
      "/api/bookings": `export const fetchBookingDetails=async()=>({...globalThis.__bk.details});export const CANCEL_REASONS=[];export const fetchTripState=async()=>({role:"passenger",status:"cancelled"});`,
      "/components/AgreedDetourReport": `export default "AgreedDetourReport";`,
      "/api/client": `export class ApiError extends Error{};export const getSessionGeneration=()=>"A",getAccountSession=()=>null;`,
      "/auth/AuthProvider": `export const useAuth=()=>({user:{id:7}});`,
      "/AlertDialog": `export default "AlertDialog";`,
      "/utils/bookingCommandStore": passengerDecisionStoreStub,
      "/api/bookingDecisions": passengerDecisionStub('async (id, reason) => {globalThis.__bk.cancels.push([id,reason]);globalThis.__bk.details.status="cancelled";return{id,status:"cancelled"};}'),
      "/analytics": `export const track=(e)=>globalThis.__bk.tracked.push(e);`,
      "/booking/OwnBookingsProvider": `export const useRefreshOwnBookings=()=>()=>{globalThis.__bk.refreshed++;};`,
      "/utils/bookingLink": `export const bookingLinkPath=()=>null;`,
    },
  });
  globalThis.__bk = {
    nav: [], cancels: [], tracked: [], refreshed: 0,
    details: { booking_id: 42, ride_id: 7, role, status, contact_unlocked: status !== "pending", from_city: "Уфа", to_city: "Сибай",
      depart_at: "2030-01-01T10:00:00", seats: 1, price: 500, pay_method: "cash", driver_name: "Ринат", driver_verified: true,
      driver_phone: "", driver_car: "Lada", pickup: "" },
  };
  const h = mount(Screen);
  h.render();
  await h.settle();
  return h;
}

for (const lang of ["ru", "ba"]) {
  const cancelLabel = L(lang, "Отменить бронь", "Бронде кире алырға");
  await t.test(`${lang}: «Бронь», ждёт водителя — «Отменить бронь» открывает своё окно, а не окно браузера`, async () => {
    const realConfirm = globalThis.window;
    let browserConfirms = 0;
    globalThis.window = { confirm: () => { browserConfirms++; return false; } };
    try {
      const h = await openBooking(lang, "passenger", "pending");
      const btn = button(h.tree, cancelLabel);
      assert.ok(btn, "кнопка отмены есть");
      btn.props.onClick();
      await h.settle();
      assert.equal(browserConfirms, 0, "системное окно браузера вместо своего");
      assert.deepEqual(globalThis.__bk.cancels, [], "до подтверждения в окне запрос не уходит");
      const dlg = ofType(h.tree, "AlertDialog")[0];
      assert.ok(dlg, "открылось окно");
      assert.equal(dlg.props.title, L(lang, "Отменить бронь?", "Бронде кире алырғамы?"));
      assert.equal(dlg.props.text, L(lang, "Место освободится, а водитель получит уведомление.", "Урын бушаясаҡ, ә йөрөтөүсе хәбәр аласаҡ."));
      assert.equal(dlg.props.confirm.label, L(lang, "Да, отменить", "Эйе, кире алырға"));
      assert.equal(dlg.props.dismiss.label, L(lang, "Оставить бронь", "Бронде ҡалдырырға"));
      dlg.props.dismiss.onClick();
      await h.settle();
      assert.equal(ofType(h.tree, "AlertDialog").length, 0, "«Оставить бронь» закрывает окно");
      assert.deepEqual(globalThis.__bk.cancels, []);
      button(h.tree, cancelLabel).props.onClick();
      await h.settle();
      ofType(h.tree, "AlertDialog")[0].props.confirm.onClick();
      await h.settle();
      assert.deepEqual(globalThis.__bk.cancels, [[42, ""]], "подтвердил — бронь отменена");
      assert.deepEqual(globalThis.__bk.tracked, ["booking_cancel"]);
      assert.equal(globalThis.__bk.refreshed, 1, "«моя бронь» в ленте перечитана");
    } finally {
      globalThis.window = realConfirm;
    }
  });

  for (const status of ["confirmed", "onboard"]) {
    await t.test(`${lang}: «Бронь», ${status} — кнопки «Отменить бронь» нет (подтверждённую отменяют на экране поездки)`, async () => {
      const h = await openBooking(lang, "passenger", status);
      assert.equal(button(h.tree, cancelLabel), undefined);
      assert.ok(button(h.tree, L(lang, "Открыть поездку", "Сәфәрҙе асырға")), "путь к экрану поездки остаётся");
    });
  }
}

await t.test("«Бронь»: водителю отмены нет, даже если экран открылся у него", async () => {
  const h = await openBooking("ru", "driver", "pending");
  assert.equal(button(h.tree, "Отменить бронь"), undefined);
});

await t.test("«Бронь»: системного окна браузера в коде больше нет", () => {
  const src = readFileSync(ROOT + "src/screens/BookingScreen.tsx", "utf8").replace(/\/\/.*$/gm, "").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.ok(!/window\.confirm\(/.test(src));
});

// ---------------------------------------------------------------- экран поездки: подтверждённая — с причиной
for (const lang of ["ru", "ba"]) {
  const tripCancel = L(lang, "Отменить поездку", "Сәфәрҙе кире алыу");
  await t.test(`${lang}: экран поездки, подтверждена — можно открыть диалог отмены`, async () => {
    const { h } = await openActiveTrip({ lang, role: "passenger", status: "confirmed" });
    assert.ok(button(h.tree, tripCancel), "кнопка есть");
    assert.ok(!text(h.tree).includes("бесплатна"));
  });

  await t.test(`${lang}: окно «Отменить поездку?» — три причины, выбранная уходит на сервер`, async () => {
    const { h, at } = await openActiveTrip({ lang, role: "passenger", status: "confirmed" });
    button(h.tree, tripCancel).props.onClick();
    await h.settle();
    const dlg = () => ofType(h.tree, "AlertDialog").find((d) => d.props.title === L(lang, "Отменить поездку?", "Сәфәрҙе кире аларғамы?"));
    assert.ok(dlg(), "окно открылось");
    assert.equal(dlg().props.text, L(lang, "Место освободится, а водитель получит уведомление.", "Урын бушаясаҡ, ә йөрөтөүсе хәбәр аласаҡ."));
    assert.ok(text(dlg()).includes(L(lang, "Причина (по желанию)", "Сәбәбе (теләгәнсә)")));
    const reasons = all(dlg()).filter((n) => n.type === "button" && String(n.props.className).includes("adlg__reason"));
    assert.deepEqual(reasons.map((r) => text(r)), [
      L(lang, "Планы поменялись", "Пландар үҙгәрҙе"),
      L(lang, "Нашёл другой вариант", "Башҡа юл таптым"),
      L(lang, "Водитель не отвечает", "Йөрөтөүсе яуап бирмәй"),
    ]);
    assert.deepEqual(at.posts, [], "пока не подтвердил — запроса нет");
    reasons[1].props.onClick();
    await h.settle();
    const picked = all(dlg()).filter((n) => n.type === "button" && n.props["aria-pressed"] === true);
    assert.equal(picked.length, 1, "выбрана одна причина");
    assert.equal(text(picked[0]), L(lang, "Нашёл другой вариант", "Башҡа юл таптым"));
    assert.equal(dlg().props.confirm.label, L(lang, "Да, отменить", "Эйе, кире алырға"));
    assert.equal(dlg().props.dismiss.label, L(lang, "Оставить бронь", "Бронде ҡалдырырға"));
    dlg().props.confirm.onClick();
    await h.settle();
    assert.deepEqual(at.posts.filter(([p]) => p.endsWith("/cancel")), [["/bookings/42/commands/v1/cancel", { reason: "found_other", expected_terms_key: "a".repeat(64) }]]);
    assert.equal(dlg(), undefined, "окно закрылось");
    assert.ok(
      text(h.tree).includes(L(lang, "Если договорились ехать, заверши поездку в приложении, чтобы работали защита и SOS.", "Барырға һөйләшкән булһаң, яҡлау һәм SOS эшләһен өсөн сәфәрҙе ҡушымтала тамамла.")),
      "отмена после открытого телефона — мягкое напоминание, как в Android"
    );
    assert.equal(button(h.tree, tripCancel), undefined, "после отмены кнопки нет");
    assert.ok(at.tracked.some(([e]) => e === "booking_cancel"));
    assert.equal(at.refreshed, 1);
  });
}

await t.test("без причины — уходит пустая строка; повторное касание снимает выбор", async () => {
  const { h, at } = await openActiveTrip({ role: "passenger", status: "confirmed",
    cancel: () => ({ id: 42, status: "cancelled", contact_then_cancel: false }) });
  button(h.tree, "Отменить поездку").props.onClick();
  await h.settle();
  const reason = () => all(h.tree).find((n) => n.type === "button" && text(n) === "Планы поменялись");
  reason().props.onClick();
  await h.settle();
  reason().props.onClick();
  await h.settle();
  ofType(h.tree, "AlertDialog")[0].props.confirm.onClick();
  await h.settle();
  assert.deepEqual(at.posts.filter(([p]) => p.endsWith("/cancel")), [["/bookings/42/commands/v1/cancel", { reason: "", expected_terms_key: "a".repeat(64) }]]);
  assert.ok(text(h.tree).includes("Бронь отменена."));
});

await t.test("сервер не отменил (поездку уже завершили) — «уже завершена», а не «отменено»", async () => {
  const { h, at } = await openActiveTrip({ role: "passenger", status: "confirmed", cancel: () => ({ id: 42, status: "done" }) });
  button(h.tree, "Отменить поездку").props.onClick();
  await h.settle();
  ofType(h.tree, "AlertDialog")[0].props.confirm.onClick();
  await h.settle();
  assert.ok(text(h.tree).includes("Поездка уже завершена."));
  assert.ok(!text(h.tree).includes("Бронь отменена."));
  assert.ok(!at.tracked.some(([e]) => e === "booking_cancel"), "несостоявшаяся отмена не считается отменой");
});

await t.test("сеть упала — показывается неизвестный результат отмены", async () => {
  const { h } = await openActiveTrip({ role: "passenger", status: "confirmed", cancel: () => { throw new Error("offline"); } });
  button(h.tree, "Отменить поездку").props.onClick();
  await h.settle();
  ofType(h.tree, "AlertDialog")[0].props.confirm.onClick();
  await h.settle();
  assert.ok(text(h.tree).includes("Результат отмены пока неизвестен."));
  assert.ok(button(h.tree, "Отменить поездку"), "бронь цела — кнопка на месте");
});

for (const [role, status, why] of [
  ["passenger", "onboard", "«в пути» — человек уже в машине"],
  ["passenger", "pending", "ждущую отменяют на «Брони»"],
  ["driver", "confirmed", "причины — пассажирские (у водителя «Не вышел» и «Снять поездку»)"],
]) {
  await t.test(`экран поездки: ${role}, ${status} — «Отменить поездку» нет (${why})`, async () => {
    const { h } = await openActiveTrip({ role, status });
    assert.equal(button(h.tree, "Отменить поездку"), undefined);
  });
}

await t.test("недобор использует тот же диалог без причин; восстановленная команда остаётся доступна после OFF", async () => {
  for (const lang of ["ru", "ba"]) {
    const Hook = await bundleComponent("src/components/PassengerCancellation.tsx", {
      exportName: "usePassengerCancellation",
      mocks: {
        "/lang": langMock(lang),
        "/client": `export class ApiError extends Error{};export const getSessionGeneration=()=>"A";`,
        "/bookings": `export const CANCEL_REASONS=[{code:"found_other",ru:"Другая поездка",ba:"Башҡа сәфәр"}];`,
        "/auth/AuthProvider": `export const useAuth=()=>({user:{id:7}});`,
        "/AlertDialog": `export default "AlertDialog";`,
        "/utils/bookingCommandStore": `
          export const bookingCommandOwner=(user,generation)=>({userId:user.id,generation,namespace:"7"});
          export const isCurrentBookingOwner=()=>true;
          export const readDriverDecisions=async()=>globalThis.__shortUI.pending;
          export const isPassengerBookingDecision=action => ["passenger_cancel", "passenger_cancel_shortfall", "passenger_shortfall_junction"].includes(action);`,
        "/api/bookingDecisions": `
          export class BookingDecisionProblem extends Error{};
          export const chooseShortfallJunction=async()=>{throw new Error("Unexpected junction choice");};
    export const previewShortfallJunction=async()=>null;
          export const preparePassengerCancellation=async(owner,bookingId,status,signal,shortfall)=>{
            globalThis.__shortUI.previews.push(shortfall);
            return {owner,bookingId,status,consequence:shortfall?"no_penalty":"late",termsKey:"a".repeat(64)};
          };
          export const cancelPassengerBooking=async(owner,terms,reason)=>{
            globalThis.__shortUI.posts.push({terms,reason});
            return {state:"applied",booking:{id:21,status:"cancelled",contact_then_cancel:false}};
          };
          export const checkDriverDecision=async()=>({state:"unseen"});
          export const repeatDriverDecision=async(owner,row)=>{
            globalThis.__shortUI.repeats.push(row.action);return {state:"unseen"};
          };`,
        "/analytics": `export const track=()=>{};`,
      },
    });
    const fake = globalThis.__shortUI = { pending: [], previews: [], posts: [], repeats: [] };
    const props = { bookingId: 21, status: "confirmed", onChanged() {} };
    const h = mount(Hook, props); await h.settle();
    h.tree.openShortfall(); await h.settle();
    const dialog = ofType(h.tree.content, "AlertDialog")[0];
    assert.ok(dialog);
    assert.deepEqual(fake.previews, [true]); assert.equal(fake.posts.length, 0);
    assert.equal(text(dialog.props.children).includes(lang === "ru" ? "Причина" : "Сәбәбе"), false);
    assert.equal(dialog.props.title, L(lang, "Отменить бронь?", "Бронде кире алырғамы?"));
    assert.equal(dialog.props.text, L(lang, "Места освободятся. Штрафа не будет.", "Урындар бушаясаҡ. Штраф булмаясаҡ."));
    dialog.props.confirm.onClick(); await h.settle();
    assert.equal(fake.posts.length, 1); assert.equal(fake.posts[0].terms.consequence, "no_penalty");
    assert.equal(fake.posts[0].reason, "");
    h.unmount();
    fake.pending = [{ bookingId: 21, action: "passenger_cancel_shortfall", state: "unknown", key: "saved" }];
    const restored = mount(Hook, props); await restored.settle();
    const retryLabel = L(lang, "Повторить тот же запрос", "Шул уҡ һорауҙы ҡабатлау");
    const retry = button(restored.tree.content, retryLabel);
    assert.ok(retry, "сохранённая отмена восстанавливается без флага доступности нового действия");
    retry.props.onClick(); await restored.settle();
    assert.deepEqual(fake.repeats, ["passenger_cancel_shortfall"]);
    restored.unmount();
  }
});

t.done();
