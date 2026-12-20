// ================================================================
//  Посадку отмечает ВОДИТЕЛЬ (решение Александра 17.10.2026). Зеркало Android RideshareBoarding.kt.
//
//  Было: пассажир сам жал «Я сел» (на сайте — «Села в машину») — можно было нажать из дома,
//  чтобы водитель уже не отметил «Не пришёл», а нажатое по ошибке было не вернуть.
//  Стало:
//   • водитель: «Сел» у подтверждённого пассажира → «Пассажир в машине» и «Исправить посадку · 4:59»
//     в первые 5 минут; дальше — то, что передал кабинет (разбор);
//   • пассажир: «Водитель отметит посадку» и «Сообщить о проблеме» (разбор по брони с водителем).
//
//  Исполняем настоящие DriverBoarding и BoardingWait; сеть и язык подменены (shallow-harness.mjs).
// ================================================================
import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

// Один класс ошибки на все сборки: одинаковый исходник импортируется из кеша, и класс из другой
// сборки не прошёл бы `instanceof` внутри компонента.
const ApiError = (globalThis.__dmbApiError = class ApiError extends Error {
  constructor(s, m) { super(m); this.status = s; }
});
const CLIENT = `export const ApiError=globalThis.__dmbApiError;`;
const BOOKINGS = `const h=()=>globalThis.__dmb;
export const markBoarded=async(id)=>{h().calls.push(["mark",id]);return h().reply("mark");};
export const undoBoarded=async(id)=>{h().calls.push(["undo",id]);return h().reply("undo");};`;

async function boarding(lang, props) {
  const Component = await bundleComponent("src/components/DriverBoarding.tsx", {
    mocks: { "/i18n/lang": langMock(lang), "/api/client": CLIENT, "/api/bookings": BOOKINGS },
  });
  const h = (globalThis.__dmb = {
    calls: [], changed: [], errors: [],
    reply: (what) => what === "mark" ? { ok: true, status: "onboard", boarding_undo_sec: 300 } : { ok: true, status: "onboard", boarding_undo_sec: 0, boarding_undo_pending: true },
  });
  const view = mount(Component, {
    bookingId: 42,
    onChanged: (r) => { h.changed.push(r ?? null); },
    onError: (t) => { h.errors.push(t); },
    ...props,
  });
  view.render();
  await view.settle(3);
  return { view, h };
}

const boardingDocument = new EventTarget();
globalThis.document = boardingDocument;

async function withBoardingClock(run) {
  const original = Object.getOwnPropertyDescriptor(performance, "now");
  const realTimers = { setTimeout, clearTimeout, setInterval, clearInterval };
  const callbacks = new Map();
  const schedule = (callback) => {
    const handle = Symbol();
    callbacks.set(handle, callback);
    return handle;
  };
  const clear = (handle) => callbacks.delete(handle);
  let current = 1000;
  Object.defineProperty(performance, "now", { configurable: true, value: () => current });
  Object.assign(globalThis, { setTimeout: schedule, clearTimeout: clear, setInterval: schedule, clearInterval: clear });
  try {
    await run({
      advance: (ms) => { current += ms; },
      tick: () => [...callbacks.values()].forEach(callback => callback()),
    });
  } finally {
    Object.assign(globalThis, realTimers);
    if (original) Object.defineProperty(performance, "now", original);
    else Reflect.deleteProperty(performance, "now");
  }
}

const t = checker();

for (const lang of ["ru", "ba"]) {
  const L = (ru, ba) => (lang === "ba" ? ba : ru);

  await t.test(`${lang}: подтверждённый пассажир — у водителя «Сел», отметка уходит на сервер`, async () => {
    const { view, h } = await boarding(lang, { status: "confirmed" });
    const sat = button(view.tree, L("Сел", "Ултырҙы"));
    assert.ok(sat, "нет кнопки «Сел»");
    await sat.props.onClick();
    await view.settle(3);
    assert.deepEqual(h.calls, [["mark", 42]]);
    assert.deepEqual(h.changed, [{ ok: true, status: "onboard", boarding_undo_sec: 300 }], "ответ отметки ушёл родителю");
    view.unmount();
  });

  await t.test(`${lang}: на экране поездки та же отметка — «Пассажир сел» в ряду статусов`, async () => {
    const { view } = await boarding(lang, { status: "confirmed", variant: "chip" });
    const chip = button(view.tree, L("Пассажир сел", "Пассажир ултырҙы"));
    assert.ok(chip && chip.props.className === "chip", "чип «Пассажир сел»");
    view.unmount();
  });

  await t.test(`${lang}: «в пути» в первые минуты — «Пассажир в машине» и «Исправить посадку · 2:00»`, async () => {
    const { view, h } = await boarding(lang, { status: "onboard", undoSec: 120, children: { type: "div", props: { children: "РАЗБОР" } } });
    assert.ok(text(view.tree).includes(L("Пассажир в машине", "Пассажир машинала")));
    const undo = button(view.tree, L("Исправить посадку · 2:00", "Ултырыуҙы төҙәтергә · 2:00"));
    assert.ok(undo, "нет «Исправить посадку» с обратным отсчётом: " + text(view.tree));
    assert.ok(!text(view.tree).includes("РАЗБОР"), "пока можно отменить, разбор не нужен");
    await undo.props.onClick();
    await view.settle(3);
    assert.deepEqual(h.calls, [["undo", 42]]);
    assert.equal(undo.props["aria-label"] ?? text(undo), text(undo));
    assert.deepEqual(h.changed, [{ ok: true, status: "onboard", boarding_undo_sec: 0, boarding_undo_pending: true }]);
    assert.ok(text(view.tree).includes(L("Ждём подтверждения пассажира", "Пассажирҙың раҫлауын көтәбеҙ")));
    view.unmount();
  });

  await t.test(`${lang}: окно отмены прошло — «Отменить» нет, вместо него разбор от кабинета`, async () => {
    const { view } = await boarding(lang, { status: "onboard", undoSec: 0, children: { type: "div", props: { children: "РАЗБОР" } } });
    assert.ok(text(view.tree).includes(L("Пассажир в машине", "Пассажир машинала")));
    assert.equal(button(view.tree, L("Отменить", "Кире алырға")), undefined);
    assert.ok(text(view.tree).includes("РАЗБОР"));
    view.unmount();
  });
}

await t.test("поздний таймер после фоновой паузы сразу закрывает истёкшее окно", () => withBoardingClock(async ({ advance, tick }) => {
  const { view } = await boarding("ru", { status: "onboard", undoSec: 5, children: "РАЗБОР" });
  try {
    assert.ok(button(view.tree, "Исправить посадку · 0:05"));
    advance(6100);
    tick();
    await view.settle(3);
    assert.equal(button(view.tree, "Исправить посадку"), undefined);
    assert.ok(text(view.tree).includes("РАЗБОР"));
  } finally { view.unmount(); }
}));

await t.test("смена видимости пересчитывает срок, а новая бронь получает отдельный отсчёт", () => withBoardingClock(async ({ advance }) => {
  const { view } = await boarding("ba", { status: "onboard", undoSec: 5 });
  try {
    advance(2100);
    boardingDocument.dispatchEvent(new Event("visibilitychange"));
    await view.settle(3);
    assert.ok(button(view.tree, "Ултырыуҙы төҙәтергә · 0:03"));
    view.props.bookingId = 43;
    view.render();
    await view.settle(3);
    assert.ok(button(view.tree, "Ултырыуҙы төҙәтергә · 0:05"));
  } finally { view.unmount(); }
}));

await t.test("клик по ещё видимой просроченной кнопке не отправляет запрос", () => withBoardingClock(async ({ advance }) => {
  const { view, h } = await boarding("ru", { status: "onboard", undoSec: 2, children: "РАЗБОР" });
  try {
    const undo = button(view.tree, "Исправить посадку · 0:02");
    advance(2000);
    await undo.props.onClick();
    await view.settle(3);
    assert.deepEqual(h.calls, []);
    assert.equal(button(view.tree, "Исправить посадку"), undefined);
    assert.ok(text(view.tree).includes("РАЗБОР"));
  } finally { view.unmount(); }
}));

await t.test("повтор срока того же запроса не продлевает ожидание в кабинете", () => withBoardingClock(async ({ advance, tick }) => {
  const terms = { boarding_undo_pending: true, boarding_undo_request_id: "first-request",
    boarding_undo_wait_sec: 5, onboard_at: "2026-12-17T04:00:00Z" };
  const { view, h } = await boarding("ru", { status: "onboard", undoPending: true, undoTerms: terms, children: "РАЗБОР" });
  try {
    assert.ok(text(view.tree).includes("Ждём подтверждения пассажира"));
    assert.ok(!text(view.tree).includes("РАЗБОР"), "разбор скрыт, пока пассажир может ответить");
    advance(3000);
    view.props.undoTerms = { ...terms, boarding_undo_wait_sec: 7 };
    view.render();
    await view.settle(3);
    advance(2000);
    tick();
    await view.settle(3);
    assert.ok(!text(view.tree).includes("Ждём подтверждения пассажира"));
    assert.equal(button(view.tree, "Исправить посадку"), undefined);
    assert.ok(text(view.tree).includes("РАЗБОР"));
    assert.deepEqual(h.calls, []);

    view.props.undoTerms = { ...terms, onboard_at: "2026-12-17T04:05:00Z" };
    view.render();
    await view.settle(3);
    assert.ok(text(view.tree).includes("Ждём подтверждения пассажира"), "новая посадка получает свой срок");
    view.props.undoTerms = { ...view.props.undoTerms, boarding_undo_wait_sec: 0 };
    view.render();
    await view.settle(3);
    assert.ok(!text(view.tree).includes("Ждём подтверждения пассажира"), "нулевой срок сразу закрывает ожидание");
  } finally { view.unmount(); }
}));

for (const [lang, variant, waiting] of [
  ["ru", "card", "Ждём подтверждения пассажира"],
  ["ba", "chip", "Пассажирҙың раҫлауын көтәбеҙ"],
]) {
  await t.test(`${lang}: новый серверный запрос сразу скрывает разбор`, () => withBoardingClock(async ({ advance, tick }) => {
    const { view } = await boarding(lang, { status: "onboard", undoSec: 5, variant, children: "РАЗБОР" });
    const pending = { boarding_undo_pending: true, boarding_undo_request_id: "first",
      boarding_undo_wait_sec: 3, onboard_at: "2026-12-17T04:00:00Z" };
    try {
      view.props.undoSec = 0;
      view.props.undoTerms = pending;
      view.render();
      assert.ok(text(view.tree).includes(waiting));
      assert.ok(!text(view.tree).includes("РАЗБОР"));
      await view.settle(3);
      advance(3000);
      tick();
      await view.settle(3);
      assert.ok(!text(view.tree).includes(waiting));
      assert.ok(text(view.tree).includes("РАЗБОР"));

      view.props.undoTerms = { ...pending, boarding_undo_request_id: "second" };
      view.render();
      assert.ok(text(view.tree).includes(waiting));
      assert.ok(!text(view.tree).includes("РАЗБОР"));
    } finally { view.unmount(); }
  }));
}

await t.test("отсчёт начинается с локального ответа и не ждёт обновления родителя", () => withBoardingClock(async ({ advance }) => {
  const { view, h } = await boarding("ba", { status: "onboard", undoSec: 30, children: "РАЗБОР" });
  try {
    h.reply = () => ({ ok: true, status: "onboard", boarding_undo_sec: 0, boarding_undo_pending: true,
      boarding_undo_request_id: "accepted-locally", boarding_undo_wait_sec: 2, onboard_at: "2026-12-17T04:00:00Z" });
    button(view.tree, "Ултырыуҙы төҙәтергә").props.onClick();
    await view.settle(3);
    assert.ok(text(view.tree).includes("Пассажирҙың раҫлауын көтәбеҙ"));
    advance(2000);
    boardingDocument.dispatchEvent(new Event("visibilitychange"));
    await view.settle(3);
    assert.ok(!text(view.tree).includes("Пассажирҙың раҫлауын көтәбеҙ"));
    assert.equal(button(view.tree, "Ултырыуҙы төҙәтергә"), undefined, "старый снимок не возвращает кнопку");
    assert.ok(text(view.tree).includes("РАЗБОР"));
    assert.deepEqual(h.calls, [["undo", 42]]);
  } finally { view.unmount(); }
}));

for (const outcome of ["accepted", "conflict"]) {
  await t.test(`поздний ответ по старой брони (${outcome}) не завершает действие новой`, async () => {
    const { view, h } = await boarding("ru", { status: "onboard", undoSec: 20 });
    try {
      let finishOld;
      h.reply = () => new Promise((resolve, reject) => {
        finishOld = () => outcome === "accepted"
          ? resolve({ ok: true, status: "onboard", boarding_undo_pending: true })
          : reject(new ApiError(409, "старый ответ"));
      });
      button(view.tree, "Исправить посадку").props.onClick();
      await view.settle(3);
      view.props.bookingId = 43;
      view.render();
      await view.settle(3);
      let finishNew;
      const newReply = { ok: true, status: "onboard", boarding_undo_pending: true };
      h.reply = () => new Promise(resolve => { finishNew = () => resolve(newReply); });
      button(view.tree, "Исправить посадку").props.onClick();
      await view.settle(3);
      finishOld();
      await view.settle(3);
      assert.deepEqual(h.calls, [["undo", 42], ["undo", 43]]);
      assert.deepEqual(h.changed, []);
      assert.deepEqual(h.errors, []);
      assert.equal(button(view.tree, "Исправить посадку").props.disabled, true);
      finishNew();
      await view.settle(3);
      assert.deepEqual(h.changed, [newReply]);
    } finally { view.unmount(); }
  });
}

await t.test("отказ сервера: его слова родителю и перечитать (409 — бронь ушла вперёд)", async () => {
  const { view, h } = await boarding("ru", { status: "onboard", undoSec: 30 });
  h.reply = () => { throw new ApiError(409, "Отменить посадку можно в первые 5 минут."); };
  await button(view.tree, "Исправить посадку").props.onClick();
  await view.settle(3);
  assert.deepEqual(h.errors, ["Отменить посадку можно в первые 5 минут."]);
  assert.deepEqual(h.changed, [null], "после 409 родитель перечитывает правду");
  view.unmount();
});

await t.test("нет сети: понятная фраза на двух языках, без перечитывания", async () => {
  for (const [lang, expected] of [["ru", "Не получилось отметить. Проверь сеть."], ["ba", "Билдәләп булманы. Селтәрҙе тикшер."]]) {
    const { view, h } = await boarding(lang, { status: "confirmed" });
    h.reply = () => { throw new ApiError(0, ""); };
    await button(view.tree, lang === "ba" ? "Ултырҙы" : "Сел").props.onClick();
    await view.settle(3);
    assert.deepEqual(h.errors, [expected]);
    assert.deepEqual(h.changed, []);
    view.unmount();
  }
});

await t.test("обратный отсчёт: секунды с сервера → «м:сс», не уходит в минус", async () => {
  const undoClock = await bundleComponent("src/components/DriverBoarding.tsx", {
    mocks: { "/i18n/lang": langMock("ru"), "/api/client": CLIENT, "/api/bookings": BOOKINGS },
    exportName: "undoClock",
  });
  assert.equal(undoClock(300), "5:00");
  assert.equal(undoClock(299), "4:59");
  assert.equal(undoClock(61), "1:01");
  assert.equal(undoClock(0), "0:00");
  assert.equal(undoClock(-4), "0:00");
});

await t.test("завершённая или отменённая бронь — отметки нет вовсе", async () => {
  for (const status of ["done", "cancelled", "pending"]) {
    const { view } = await boarding("ru", { status });
    assert.equal(view.tree, null, status);
    view.unmount();
  }
});

// ---------------- Пассажир: «Водитель отметит посадку» ----------------
async function wait(lang, props) {
  const Component = await bundleComponent("src/components/BoardingWait.tsx", { mocks: { "/i18n/lang": langMock(lang) } });
  const view = mount(Component, { bookingId: 42, driverName: "Ринат", ...props });
  view.render();
  await view.settle(3);
  return view;
}

for (const lang of ["ru", "ba"]) {
  const L = (ru, ba) => (lang === "ba" ? ba : ru);
  await t.test(`${lang}: пассажир видит «Водитель отметит посадку» и «Сообщить о проблеме», «Я сел» нет`, async () => {
    const view = await wait(lang, { driverId: 7 });
    assert.ok(text(view.tree).includes(L("Водитель отметит посадку", "Йөрөтөүсе ултырыуҙы билдәләр")));
    assert.equal(button(view.tree, L("Я сел", "Ултырҙым")), undefined);
    assert.equal(button(view.tree, L("Села в машину", "Машинаға ултырҙым")), undefined);
    const report = button(view.tree, L("Сообщить о проблеме", "Проблема тураһында хәбәр итергә"));
    assert.ok(report);
    report.props.onClick();
    await view.settle(3);
    const card = ofType(view.tree, "FileIncidentCard")[0];
    assert.ok(card, "разбор не открылся");
    assert.equal(card.props.respondentId, 7);
    assert.equal(card.props.bookingId, 42);
    assert.equal(card.props.respondentName, "Ринат");
    card.props.onFiled();
    await view.settle(3);
    assert.ok(text(view.tree).includes(L("Разбор открыт", "Ҡарау асылды")));
    assert.equal(ofType(view.tree, "FileIncidentCard").length, 0);
  });
}

await t.test("старый сервер без peer_id — подпись есть, разбора нет (не с кем)", async () => {
  const view = await wait("ru", { driverId: undefined });
  assert.ok(text(view.tree).includes("Водитель отметит посадку"));
  assert.equal(button(view.tree, "Сообщить о проблеме"), undefined);
  assert.equal(all(view.tree).filter((n) => n.type === "FileIncidentCard").length, 0);
});

// ---------------- Приёмка PR174: разбор не пропадает тогда, когда нужнее всего ----------------
async function openReport(view) {
  button(view.tree, view.lang === "ba" ? "Проблема тураһында хәбәр итергә" : "Сообщить о проблеме").props.onClick();
  await view.settle(3);
  return ofType(view.tree, "FileIncidentCard")[0];
}

for (const lang of ["ru", "ba"]) {
  const L = (ru, ba) => (lang === "ba" ? ba : ru);
  await t.test(`${lang}: водитель отметил «Сел» — у пассажира «в пути» разбор остаётся, тип «Водитель не приехал»`, async () => {
    const view = await wait(lang, { driverId: 7, stage: "marked" });
    view.lang = lang;
    assert.ok(text(view.tree).includes(L("Водитель отметил посадку", "Йөрөтөүсе ултырыуҙы билдәләне")));
    assert.ok(text(view.tree).includes(L("Не садился — сообщи о проблеме.", "Ултырмаған булһаң — проблема тураһында хәбәр ит.")));
    const card = await openReport(view);
    assert.ok(card, "разбор не открылся");
    assert.equal(card.props.initialType, "driver_no_show");
    assert.equal(card.props.respondentId, 7);
  });

  await t.test(`${lang}: после поездки — «Не садился в машину?» и тот же разбор`, async () => {
    const view = await wait(lang, { driverId: 7, stage: "after" });
    view.lang = lang;
    assert.ok(text(view.tree).includes(L("Не садился в машину?", "Машинаға ултырманыңмы?")));
    const card = await openReport(view);
    assert.equal(card.props.initialType, "driver_no_show");
  });
}

await t.test("до посадки разбор тоже сразу с типом «Водитель не приехал»; без имени — «водителя»", async () => {
  const view = await wait("ru", { driverId: 7, driverName: " " });
  view.lang = "ru";
  const card = await openReport(view);
  assert.equal(card.props.initialType, "driver_no_show");
  assert.equal(card.props.respondentName, "водителя");
});

// ---------------- Водитель на экране поездки: разбор после окна «Отменить» (Q4) ----------------
async function dispute(lang, props) {
  const Component = await bundleComponent("src/components/DriverBoardedDispute.tsx", { mocks: { "/i18n/lang": langMock(lang) } });
  const errors = [];
  const view = mount(Component, { bookingId: 42, onError: (e) => errors.push(e), ...props });
  view.render();
  await view.settle(3);
  return { view, errors };
}

for (const lang of ["ru", "ba"]) {
  const L = (ru, ba) => (lang === "ba" ? ba : ru);
  await t.test(`${lang}: водитель после окна — «Если пассажир на самом деле не садился», разбор «Пассажир не вышел»`, async () => {
    const { view } = await dispute(lang, { passengerId: 3 });
    assert.ok(text(view.tree).includes(L("Если пассажир на самом деле не садился", "Пассажир ысынлап ултырмаған булһа")));
    button(view.tree, L("Сообщить о проблеме", "Проблема тураһында хәбәр итергә")).props.onClick();
    await view.settle(3);
    const card = ofType(view.tree, "FileIncidentCard")[0];
    assert.ok(card, "разбор не открылся");
    assert.equal(card.props.initialType, "passenger_no_show");
    assert.equal(card.props.respondentId, 3);
    assert.equal(card.props.respondentName, L("пассажира", "юлсыны"), "имени нет — «пассажира», а не пустое место");
    card.props.onFiled();
    await view.settle(3);
    assert.ok(text(view.tree).includes(L("Разбор открыт", "Ҡарау асылды")));
  });
}

await t.test("водитель: старый сервер без peer_id — подпись есть, кнопки нет", async () => {
  const { view } = await dispute("ru", { passengerId: undefined });
  assert.ok(text(view.tree).includes("Если пассажир на самом деле не садился"));
  assert.equal(button(view.tree, "Сообщить о проблеме"), undefined);
});

t.done();
