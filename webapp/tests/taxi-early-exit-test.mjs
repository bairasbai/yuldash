import assert from "node:assert/strict";
import { all, JSX, LANG, load, mount, one, REACT, settle, text } from "./fake-react.mjs";

const { isOlderEarlyExitSnapshot, useTaxiEarlyExit } = await load(
  'export { isOlderEarlyExitSnapshot, useTaxiEarlyExit } from "./src/components/TaxiEarlyExit";',
  [
    [/^react$/, REACT],
    [/^react\/jsx-runtime$/, JSX],
    [/\/i18n\/lang$/, LANG],
    [/^\.\/AlertDialog$/, 'export default function AlertDialog() { return null; }'],
    [/\/client$/, `
      const fixture = () => globalThis.__earlyExit;
      export const getAccountSession = () => fixture().owner;
      export const isAccountSession = owner => owner.userId === fixture().owner.userId &&
        owner.generation === fixture().owner.generation;
      export const apiPost = (...args) => { args[2].beforePost(); return fixture().post(...args); };
      export const apiGet = (...args) => fixture().get(...args);
      export const apiCommand = () => { throw new Error("Unexpected command"); };
    `],
  ],
);

function start(role, state = null, version = 0) {
  const order = {
    id: 91, role, driver_id: 7, status: "onboard", boarding_revision: 2, reassigns: 1,
    early_exit: { version, state },
  };
  const fixture = globalThis.__earlyExit = {
    owner: { userId: role === "driver" ? 7 : 8, generation: "current" },
    posts: [], reads: [], snapshots: [], allowed: true,
    post(...args) { this.posts.push(args); return this.reply(); },
    get(...args) { this.reads.push(args); return this.read(); },
    reply: async () => { throw new Error("lost POST response"); },
    read: async () => { throw new Error("offline"); },
  };
  const view = mount(props => useTaxiEarlyExit(props.order, "current", () => fixture.allowed, fresh => {
    fixture.snapshots.push(fresh);
    props.order = fresh;
  }), { order });
  const component = view.tree.card;
  const ui = mount(component.type, component.props);
  const card = () => ui.render(view.tree.card.props);
  const button = label => all(card(), "button").find(node => text(node) === label);
  return { order, fixture, view, card, button };
}

{
  const { order, fixture, view, card, button } = start("passenger");
  const pending = { ...order, early_exit: { version: 1, state: "pending" } };
  fixture.read = async () => pending;
  const ask = button("Попросить закончить поездку");
  ask.props.onClick();
  ask.props.onClick();
  await settle(view);
  assert.equal(fixture.posts.length, 1);
  const [path, body, options] = fixture.posts[0];
  assert.equal(path, "/instant/orders/91/early-exit");
  assert.deepEqual(body, { action: "request", version: 0, boarding_revision: 2, reassigns: 1 });
  assert.deepEqual([options.oneShot, options._generation], [true, "current"]);
  assert.equal(fixture.reads.length, 1);
  assert.equal(fixture.reads[0][1].cache, "no-store");
  assert.match(text(card()), /Ждём подтверждения водителя/);
  assert.equal(view.tree.canFinishNormally(), false);
  const withdrawn = { ...order, early_exit: { version: 2, state: "withdrawn" } };
  fixture.reply = async () => withdrawn;
  button("Отозвать просьбу").props.onClick();
  await settle(view);
  assert.deepEqual(fixture.posts[1][1], { action: "withdraw", version: 1, boarding_revision: 2, reassigns: 1 });
  assert.equal(fixture.reads.length, 1);
  assert.deepEqual(fixture.snapshots, [pending, withdrawn]);
  assert.equal(view.tree.canFinishNormally(), true);
  assert.equal(isOlderEarlyExitSnapshot(pending, withdrawn), true);
  assert.equal(isOlderEarlyExitSnapshot({ ...withdrawn, early_exit: undefined }, withdrawn), true);
  assert.equal(isOlderEarlyExitSnapshot({ ...withdrawn, status: "cancelled", early_exit: undefined }, withdrawn), false);
  view.unmount();
  console.log("✓ пассажир: один запрос при двух нажатиях, сверка и отзыв без нового поллинга");
}

{
  const { order, fixture, view, card, button } = start("driver", "pending", 3);
  const confirm = button("Подтвердить высадку");
  confirm.props.onClick();
  assert.equal(fixture.posts.length, 0);
  const dialog = one(card(), "AlertDialog");
  assert.equal(dialog.props.title, "Пассажир уже вышел?");
  fixture.read = async () => ({
    ...order, status: "done", early_finish_reason: "passenger_request",
    early_exit: { version: 4, state: "confirmed" },
  });
  dialog.props.confirm.onClick();
  await settle(view);
  assert.deepEqual(fixture.posts[0][1], { action: "confirm", version: 3, boarding_revision: 2, reassigns: 1 });
  assert.equal(fixture.reads.length, 1);
  assert.equal(fixture.snapshots[0].status, "done");
  assert.equal(view.tree.card, null);
  view.unmount();
  console.log("✓ водитель: явная высадка перед подтверждением, потерянный ответ сверяется по факту завершения");
}

{
  const { order, fixture, view, card, button } = start("driver", "pending", 3);
  button("Отклонить просьбу").props.onClick();
  await settle(view);
  assert.equal(fixture.posts.length, 1);
  assert.equal(view.tree.canFinishNormally(), false);
  assert.match(text(card()), /Уточняем состояние поездки/);
  assert.equal(button("Подтвердить высадку"), undefined);
  fixture.read = async () => ({ ...order, early_exit: { version: 2, state: null } });
  button("Проверить статус поездки").props.onClick();
  await settle(view);
  assert.equal(fixture.snapshots.length, 0);
  assert.equal(fixture.posts.length, 1);
  fixture.read = async () => order;
  button("Проверить статус поездки").props.onClick();
  await settle(view);
  assert.match(text(card()), /Не получилось подтвердить действие/);
  assert.deepEqual(fixture.snapshots, [order]);
  assert.equal(fixture.posts.length, 1);
  const declined = { ...order, early_exit: { version: 4, state: "declined" } };
  fixture.reply = async () => declined;
  button("Отклонить просьбу").props.onClick();
  await settle(view);
  assert.equal(fixture.posts.length, 2);
  assert.deepEqual(fixture.snapshots, [order, declined]);
  assert.equal(view.tree.canFinishNormally(), true);
  view.unmount();
  console.log("✓ отказ: сначала только свежие чтения, явный повтор после подтверждённого неизменного состояния");
}

{
  const { order, fixture, view, card, button } = start("passenger", "route_changed", 2);
  assert.match(text(card()), /Маршрут изменился/);
  let answer;
  fixture.reply = () => new Promise(resolve => { answer = resolve; });
  button("Попросить закончить поездку").props.onClick();
  fixture.owner = { userId: 9, generation: "next" };
  answer({ ...order, early_exit: { version: 3, state: "pending" } });
  await settle(view);
  assert.deepEqual(fixture.snapshots, []);
  assert.deepEqual(fixture.reads, []);
  assert.equal(fixture.posts.length, 1);
  view.unmount();
  console.log("✓ после смены аккаунта поздний ответ не меняет экран и не вызывает чтение");
}

{
  const { order, fixture, view, button } = start("passenger", "declined", 2);
  fixture.allowed = false;
  // Even a retained click handler must respect the current block before sending.
  const retained = button("Попросить закончить поездку").props.onClick;
  retained();
  assert.equal(fixture.posts.length, 0);
  view.render({ order: { ...order, early_exit: undefined } });
  assert.equal(view.tree.card, null);
  assert.equal(view.tree.canFinishNormally(), true);
  view.unmount();
  console.log("✓ старый сервер скрывает действие, блокировка посадки проверяется до отправки");
}

{
  const { order, fixture, view, button } = start("passenger");
  const stale = button("Попросить закончить поездку").props.onClick;
  view.render({ order: { ...order, id: order.id + 1, driver_id: 11, reassigns: 2 } });
  stale();
  await settle(view);
  assert.equal(fixture.posts.length, 0);
  assert.equal(fixture.reads.length, 0);
  view.unmount();
  console.log("✓ кнопка прежнего назначения не отправляет команду в новый заказ с той же версией");
}
