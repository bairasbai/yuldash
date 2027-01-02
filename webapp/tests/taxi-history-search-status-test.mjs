import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const check=checker();
const fallback={ id:76, status:"expired", role:"passenger", created_at:null,
  from_text:"Test start",to_text:"Test end",passenger_price_kop:0 };
const future=new Date(Date.now()+600_000).toISOString();
const past=new Date(Date.now()-600_000).toISOString();
const timeout={cancel_by:"system",cancel_reason:"stuck_timeout"};
const activeStatuses = ["scheduled", "created", "searching", "offered", "accepted", "arriving", "onboard"];
const originalOwner = { generation: "taxi-history-first", userId: 27401 };
class HistoryApiError extends Error {
  constructor(status) {
    super("Mock history error " + status);
    this.status = status;
  }
}
const fixture = { owner: originalOwner, errorClass: HistoryApiError, calls: [], navigate: [] };
globalThis.__taxiHistoryFixture = fixture;

function hold() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function mockLoads(...responses) {
  fixture.owner = originalOwner;
  fixture.calls = [];
  fixture.navigate = [];
  fixture.fetch = async () => {
    assert.ok(responses.length, "no unexpected history GET");
    return responses.shift()();
  };
}

const cardsOf = tree => all(tree).filter(n => n.props?.className === "money-row");
const labelOf = card => text(all(card).find(n => n.props?.className === "money-row__date"));

for (const [language,waiting,closed,none,done,cancel,active,unknown,retry] of [
  ["ru","Ожидание машины","Поиск завершён","Машину не нашли","Поездка завершена","Отменена","В работе","Статус неизвестен","Повторить"],
  ["ba","Машина көтөү","Эҙләү тамамланды","Машина табылманы","Сәфәр тамамланды","Кире алынған","Эштә","Статус билдәһеҙ","Ҡабатлау"],
]) {
  const History=await bundleComponent("src/screens/MyTaxiTripsScreen.tsx",{real:["/utils/format","/utils/serverTime","/utils/taxiPreorder"],mocks:{
    "/i18n/lang":langMock(language),
    "react-router-dom":"export const useNavigate = () => (path) => globalThis.__taxiHistoryFixture.navigate.push(path);",
    "/api/instant": `export const fetchMyOrders = async (limit, signal) => {
      const fixture = globalThis.__taxiHistoryFixture;
      fixture.calls.push({ limit, signal });
      return fixture.fetch ? fixture.fetch() : globalThis.__taxiHistoryStatusRows;
    };`,
    "/api/client": `const fixture = globalThis.__taxiHistoryFixture;
      export const ApiError = fixture.errorClass;
      export const getAccountSession = () => fixture.owner;
      export const getSessionGeneration = () => fixture.owner?.generation ?? "signed-out";
      export const isAccountSession = owner => owner?.userId === fixture.owner?.userId && owner?.generation === fixture.owner?.generation;
    `,
    "/utils/sessionCredentials":"export const subscribeSessionChanges = () => () => {};",
  }});
  for (const [fields,label] of [
    [timeout,closed],
    [{...timeout,wait_until:future},waiting],
    [{wait_until:future},waiting],
    [{wait_until:past},none],
    [{},none],
    [{status:"cancelled"},cancel],
    [{status:"done",passenger_price_kop:17500},done],
  ]) {
    await check.test(`${language}: history shows ${label} for ${JSON.stringify(fields)}`,async()=>{
      mockLoads(() => [{...fallback,...fields}]);
      const rendered=mount(History);
      rendered.render();
      await rendered.settle();
      const cards=all(rendered.tree).filter(n=>n.props?.className==="money-row");
      assert.equal(cards.length,1);
      const badge=all(cards[0]).find(n=>n.props?.className==="money-row__date");
      assert.equal(text(badge),label);
      assert.equal(cards[0].type,fields.status==="done"?"button":"div");
      rendered.unmount();
    });
  }
  await check.test(language + ": только сумма досрочного завершения по просьбе остаётся в чеке", async () => {
    const regular = { ...fallback, status: "done", created_at: "2026-12-20T10:00:00Z", passenger_price_kop: 17500 };
    const early = { ...regular, id: 77, from_text: "Альфа", to_text: "Бета",
      passenger_price_kop: 13700, early_finish_reason: "passenger_request" };
    const breakdown = { ...regular, id: 78, early_finish_reason: "breakdown" };
    mockLoads(() => [regular, early, breakdown]);
    const view = mount(History);
    try {
      view.render();
      await view.settle();
      const cards = cardsOf(view.tree);
      const amount = card => all(card).find(n => n.props?.className === "money-row__net");
      assert.equal(text(amount(cards[0])), "175 ₽");
      assert.equal(amount(cards[1]), undefined);
      assert.equal(text(amount(cards[2])), "175 ₽");
      assert.match(text(cards[1]), /Альфа/);
      assert.match(text(cards[1]), /Бета/);
      assert.match(text(all(cards[1]).find(n => n.props?.className === "money-row__route")), /20/);
      assert.match(text(cards[1]), /Чек/);
      cards[1].props.onClick();
      assert.deepEqual(fixture.navigate, ["/taxi-receipt/77"]);
    } finally {
      view.unmount();
    }
  });
  await check.test(`${language}: open history updates at the queue deadline`, async () => {
    const originalNow = Date.now;
    const schedule = globalThis.setTimeout;
    let time = originalNow(), expire;
    const rendered = mount(History);
    try {
      Date.now = () => time;
      globalThis.setTimeout = (fn, delay, ...args) => {
        if (delay !== 60000) return schedule(fn, delay, ...args);
        expire = fn;
      };
      mockLoads(() => [{ ...fallback, ...timeout, wait_until: new Date(time + 60000).toISOString() }]);
      rendered.render();
      await rendered.settle();
      const badge = () => text(all(rendered.tree).find(n => n.props?.className === "money-row__date"));
      assert.equal(badge(), waiting);
      time += 60000;
      expire();
      await rendered.settle();
      assert.equal(badge(), closed);
    } finally {
      rendered.unmount();
      Date.now = originalNow;
      globalThis.setTimeout = schedule;
    }
  });
  await check.test(language + ": 404 и 403 остаются ошибками чтения с ручным повтором", async () => {
    mockLoads(() => { throw new HistoryApiError(404); }, () => { throw new HistoryApiError(403); }, () => []);
    const view = mount(History);
    try {
      view.render();
      await view.settle();
      for (const expectedCount of [1, 2]) {
        assert.equal(fixture.calls.length, expectedCount);
        const retryButton = button(view.tree, retry);
        assert.ok(retryButton, "history offers a retry after " + [404, 403][expectedCount - 1]);
        await retryButton.props.onClick();
        await view.settle();
      }
      assert.equal(fixture.calls.length, 3);
      assert.ok(fixture.calls.every(call => call.limit === 50 && call.signal instanceof AbortSignal));
      assert.ok(text(view.tree).includes(language === "ru" ? "Поездок пока нет" : "Сәфәрҙәр әлегә юҡ"));
    } finally {
      view.unmount();
    }
  });

  await check.test(language + ": известные активные статусы остаются прежними, неизвестный нейтрален", async () => {
    mockLoads(() => [...activeStatuses, "future_status"].map((status, index) => ({ ...fallback, id: 27410 + index, status })));
    const view = mount(History);
    try {
      view.render();
      await view.settle();
      const cards = cardsOf(view.tree);
      assert.deepEqual(cards.map(labelOf), [...activeStatuses.map(() => active), unknown]);
      assert.ok(cards.every(card => card.type === "div"));
    } finally {
      view.unmount();
    }
  });

  if (language === "ru") {
    await check.test("запоздалый ответ отменённого чтения не затирает результат последнего повтора", async () => {
      const older = hold();
      const latest = hold();
      mockLoads(() => { throw new HistoryApiError(503); }, () => older.promise, () => latest.promise);
      const view = mount(History);
      try {
        view.render();
        await view.settle();
        const repeat = button(view.tree, retry).props.onClick;
        repeat();
        repeat();
        await view.settle();
        latest.resolve([{ ...fallback, status: "done", from_text: "Синтетический свежий маршрут" }]);
        await view.settle();
        older.resolve([{ ...fallback, status: "cancelled", from_text: "Синтетический прежний маршрут" }]);
        await view.settle();
        const signal = fixture.calls[1].signal;
        assert.equal(fixture.calls.length, 3);
        assert.ok(signal?.aborted, "older manual retry has an aborted signal");
        assert.ok(text(view.tree).includes("Синтетический свежий маршрут"));
        assert.ok(!text(view.tree).includes("Синтетический прежний маршрут"));
      } finally {
        view.unmount();
      }
    });

    await check.test("смена владельца отменяет историю и отзывает старую кнопку повтора", async () => {
      const pending = hold();
      mockLoads(() => { throw new HistoryApiError(503); }, () => pending.promise);
      const view = mount(History);
      try {
        view.render();
        await view.settle();
        const repeat = button(view.tree, retry).props.onClick;
        repeat();
        await view.settle();
        fixture.owner = { generation: "taxi-history-second", userId: 27402 };
        view.render();
        pending.resolve([{ ...fallback, status: "done", from_text: "Синтетическая карточка прежнего владельца" }]);
        await view.settle();
        repeat();
        await view.settle();
        assert.equal(view.tree, null);
        assert.ok(fixture.calls[1].signal?.aborted);
        assert.equal(fixture.calls.length, 2);
        assert.deepEqual(fixture.navigate, []);
      } finally {
        view.unmount();
      }
    });

    await check.test("чек открывается только до смены владельца", async () => {
      mockLoads(() => [{ ...fallback, status: "done", id: 27430 }]);
      const view = mount(History);
      try {
        view.render();
        await view.settle();
        const openReceipt = cardsOf(view.tree)[0].props.onClick;
        openReceipt();
        fixture.owner = { generation: "taxi-history-second", userId: 27402 };
        openReceipt();
        assert.deepEqual(fixture.navigate, ["/taxi-receipt/27430"]);
      } finally {
        view.unmount();
      }
    });
  }
}
delete globalThis.__taxiHistoryFixture;
check.done();
