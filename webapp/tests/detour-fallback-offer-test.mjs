import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
const owner = { generation: "first-session", userId: 7 };
const target = { kind: "pickup", agreement_id: "agreed-pickup", agreement_version: 2, fallback: "Остановка «Парк»" };
const pending = { ...target, offer_id: "selected-offer", revision: 3 };
const choices = { revision: 2, targets: [target], pending: null, can_propose: true, can_accept: false };
const waiting = { revision: 3, targets: [], pending, can_propose: false, can_accept: true };
const closed = { ...waiting, pending: null, can_accept: false };
const path = "/bookings/21/detour/fallback-offer";
const answerPath = path + "/answer";
const send = `Предложить запасную остановку · Посадка · ${target.fallback}`;
const accept = "Перейти на запасную остановку";
const decline = "Оставить прежнюю точку";
const withdraw = "Отозвать предложение";

const client = `
export class ApiError extends Error {
  constructor(status, message, code) { super(message); Object.assign(this, { status, code }); }
}
const session = () => globalThis.__fallbackOffer;
export const getAccountSession = () => session().owner;
export const isAccountSession = owner => owner === session().owner;
export async function apiCommand(path, owner, init) {
  if (init.allowAttempt) assert(await init.allowAttempt());
  assert(isAccountSession(owner));
  session().calls.push({ path, init });
  return session().route(path, init, ApiError);
}
const assert = cond => { if (!cond) throw new Error("Invalid command scope"); };
`;

const component = await bundleComponent("src/components/DetourFallbackOffer.tsx", {
  exportName: "DetourFallbackOffer",
  real: ["bookingFallbackOffer", "bookingDetour"],
  mocks: { "/lang": langMock(), "/client": client },
});

function setup(role, route) {
  const fake = globalThis.__fallbackOffer = { route, owner, calls: [], changes: [] };
  const boundary = mount(component, { bookingId: 21, role, onChanged: kind => fake.changes.push(kind) });
  const card = boundary.render();
  boundary.unmount();
  const h = mount(card.type, card.props);
  const pick = label => {
    const node = button(h.tree, label);
    assert(node, `Кнопка «${label}» не найдена`);
    assert(!node.props.disabled, `Кнопка «${label}» отключена`);
    return node.props.onClick;
  };
  const posts = () => fake.calls.filter(({ init }) => init.method === "POST");
  return { h, fake, pick, posts };
}

await t.test("После холодного запуска водитель только читает, старый сервер не показывает действий", async () => {
  const { h, fake } = setup("driver", (_url, _init, ApiError) => { throw new ApiError(404, "Not Found"); });
  await h.settle();
  assert.equal(h.tree, null);
  assert.deepEqual(fake.calls.map(call => [call.path, call.init.method]), [[path, "GET"]]);
  h.unmount();
});

await t.test("Потеря запроса до записи: два нажатия сливаются, ручной повтор отправляет те же байты", async () => {
  let sent;
  let state = choices;
  const { h, fake, pick, posts } = setup("driver", (url, init, ApiError) => {
    if (init.method === "POST") {
      if (!sent) {
        sent = init.body;
        throw new ApiError(0, "Нет сети");
      }
      assert.equal(sent, init.body);
      const body = JSON.parse(init.body);
      state = { ...waiting, pending: { ...pending, offer_id: body.offer_id } };
      return { offer_id: body.offer_id, revision: body.expected_revision + 1 };
    }
    assert.equal(url, url.includes("?") ? path + "?offer_id=" + JSON.parse(sent).offer_id : path);
    return url.includes("?") ? { receipt: null } : state;
  });
  await h.settle();
  const click = pick(send);
  click();
  click();
  await h.settle();
  const exact = path + "?offer_id=" + JSON.parse(sent).offer_id;
  assert.deepEqual(fake.calls.map(call => [call.path, call.init.method]), [[path, "GET"], [path, "POST"], [exact, "GET"], [path, "GET"]]);
  pick("Повторить")();
  await h.settle();
  assert.deepEqual(fake.calls.slice(4).map(call => [call.path, call.init.method]), [[exact, "GET"], [path, "GET"], [path, "POST"], [path, "GET"]]);
  assert(posts().every(call => call.init.oneShot));
  assert.match(text(h.tree), /Ждём ответа пассажира/);
  h.unmount();
});

await t.test("Потеря ответа после принятия: точная квитанция завершает операцию и обновляет посадку", async () => {
  let committed = false;
  const { h, fake, pick, posts } = setup("passenger", (url, init, ApiError) => {
    if (init.method === "POST") {
      assert.equal(url, answerPath);
      assert.equal(JSON.parse(init.body).decision, "accept");
      committed = true;
      throw new ApiError(503, "Ответ потерян");
    }
    if (url.includes("?")) {
      assert.equal(url, path + "?offer_id=" + pending.offer_id);
      return { receipt: { offer_id: pending.offer_id, revision: 3, decision: "accept" } };
    }
    return committed ? closed : waiting;
  });
  await h.settle();
  assert.equal(button(h.tree, send), undefined);
  pick(accept)();
  await h.settle();
  assert.equal(h.tree, null);
  assert.deepEqual(fake.changes, ["pickup"]);
  assert.equal(posts().length, 1);
  h.unmount();
});

await t.test("Если согласие завершилось между чтениями, сверяется та же квитанция", async () => {
  let committed = false;
  let exactReads = 0;
  const { h, fake, pick, posts } = setup("passenger", (url, init, ApiError) => {
    if (init.method === "POST") {
      committed = true;
      throw new ApiError(503, "Ответ потерян");
    }
    if (url.includes("?")) {
      assert.equal(url, path + "?offer_id=" + pending.offer_id);
      return { receipt: { offer_id: pending.offer_id, revision: 3, ...(++exactReads === 2 && { decision: "accept" }) } };
    }
    return committed ? closed : waiting;
  });
  await h.settle();
  pick(accept)();
  await h.settle();
  assert.equal(exactReads, 2);
  assert.equal(posts().length, 1);
  assert.deepEqual(fake.changes, ["pickup"]);
  assert.equal(h.tree, null);
  h.unmount();
});

await t.test("После ошибки сверки отдельная кнопка делает только GET; отказ доступен при can_accept: false", async () => {
  let receiptReads = 0;
  const { h, pick, posts } = setup("passenger", (url, init, ApiError) => {
    if (init.method === "POST") throw new ApiError(0, "Нет сети");
    if (url.includes("?")) {
      if (++receiptReads === 1) throw new ApiError(0, "Нет сети");
      return { receipt: { offer_id: pending.offer_id, revision: 3 } };
    }
    return { ...waiting, can_accept: false };
  });
  await h.settle();
  assert.equal(button(h.tree, accept), undefined);
  pick(decline)();
  await h.settle();
  pick("Проверить ещё раз")();
  await h.settle();
  assert.equal(posts().length, 1);
  assert.equal(receiptReads, 2);
  pick("Повторить");
  h.unmount();
});

await t.test("Конкурирующее согласие оставляет один отзыв и скрывает прежнюю точку водителя", async () => {
  let accepted = false;
  const { h, fake, pick, posts } = setup("driver", (url, init, ApiError) => {
    if (init.method === "POST") {
      assert.equal(JSON.parse(init.body).decision, "withdraw");
      accepted = true;
      throw new ApiError(409, "Предложение изменилось");
    }
    if (url.includes("?")) return { receipt: { offer_id: pending.offer_id, revision: 3, decision: "accept" } };
    return accepted ? closed : waiting;
  });
  await h.settle();
  pick(withdraw)();
  await h.settle();
  assert.deepEqual(fake.changes, ["pickup"]);
  assert.equal(posts().length, 1);
  assert.match(text(h.tree), /Действие больше недоступно/);
  assert.equal(button(h.tree, withdraw), undefined);
  assert.equal(button(h.tree, "Повторить"), undefined);
  h.unmount();
});

await t.test("После закрытия предложения пассажир видит статус без повтора команды", async () => {
  let expired = false;
  const { h, fake, pick, posts } = setup("passenger", (url, init, ApiError) => {
    if (init.method === "POST") {
      expired = true;
      throw new ApiError(409, "Старая версия предложения");
    }
    if (url.includes("?")) return { receipt: { offer_id: pending.offer_id, revision: 3 } };
    return expired ? closed : waiting;
  });
  await h.settle();
  pick(accept)();
  await h.settle();
  assert.match(text(h.tree), /Действие больше недоступно/);
  assert.equal(button(h.tree, accept), undefined);
  assert.equal(button(h.tree, "Повторить"), undefined);
  assert.equal(posts().length, 1);
  assert.equal(fake.calls.filter(call => call.path.includes("?offer_id=")).length, 2);
  h.unmount();
});

await t.test("Квитанция другой версии оставляет только проверку результата", async () => {
  let writes = 0;
  const { h, pick, posts } = setup("passenger", (url, init, ApiError) => {
    if (init.method === "POST") {
      writes++;
      throw new ApiError(503, "Ответ потерян");
    }
    if (url.includes("?")) return { receipt: { offer_id: pending.offer_id, revision: 2, decision: "accept" } };
    return waiting;
  });
  await h.settle();
  pick(accept)();
  await h.settle();
  assert.match(text(h.tree), /Не получилось проверить/);
  pick("Проверить ещё раз")();
  await h.settle();
  assert.equal(writes, 1);
  assert.equal(posts().length, 1);
  assert.equal(button(h.tree, "Повторить"), undefined);
  h.unmount();
});

await t.test("Смена сеанса игнорирует поздний ответ, закрытие карточки отменяет запрос", async () => {
  let confirm;
  const { h, fake, pick, posts } = setup("passenger", (_url, init) => init.method === "GET" ? waiting :
    new Promise(resolve => { confirm = resolve; }));
  await h.settle();
  pick(accept)();
  await h.settle();
  assert.equal(posts().length, 1);
  const { signal } = posts()[0].init;
  fake.owner = { generation: "second-session", userId: 42 };
  h.render();
  assert.equal(h.tree, null);
  h.unmount();
  assert(signal.aborted);
  confirm({ offer_id: pending.offer_id, revision: 3, decision: "accept" });
  await h.settle();
  assert.deepEqual(fake.changes, []);
  assert.equal(fake.calls.length, 2);
});

await t.test("Ручной повтор при ещё выполняющейся первой записи сохраняется после ошибки чтения", async () => {
  let writes = 0;
  let exactReads = 0;
  const { h, pick, posts } = setup("driver", (url, init, ApiError) => {
    if (init.method === "POST") {
      if (++writes === 1) throw new ApiError(0, "Нет сети");
      throw new ApiError(429, "Подожди");
    }
    if (url.includes("?")) {
      if (++exactReads === 3) throw new ApiError(0, "Нет сети");
      return { receipt: null };
    }
    return choices;
  });
  await h.settle();
  pick(send)();
  await h.settle();
  pick("Повторить")();
  await h.settle();
  assert.equal(posts().length, 2);
  assert.equal(posts()[0].init.body, posts()[1].init.body);
  pick("Проверить ещё раз")();
  await h.settle();
  assert.equal(posts().length, 2);
  pick("Повторить");
  h.unmount();
});

await t.test("При обновлении водитель увидит принятие той же брони и перечитает карточку", async () => {
  let accepted = false;
  const { h, fake } = setup("driver", (url, init) => {
    assert.equal(init.method, "GET");
    if (url.includes("?")) {
      assert.equal(url, path + "?offer_id=" + pending.offer_id);
      return { receipt: { offer_id: pending.offer_id, revision: 3, decision: "accept" } };
    }
    return accepted ? closed : waiting;
  });
  await h.settle();
  assert.match(text(h.tree), /Ждём ответа пассажира/);
  accepted = true;
  await h.calls("useVisibleInterval").at(-1)[1]();
  await h.settle();
  assert.equal(h.tree, null);
  assert.deepEqual(fake.changes, ["pickup"]);
  h.unmount();
});
t.done();
