import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { all, bundleComponent, langMock, mount, text } from "./shallow-harness.mjs";
import { load } from "./fake-react.mjs";
import {
  canRestoreDriverOrder,
  driverOrderState,
  clearStoredDriverOrder,
  isCurrentDriverOrderPoll,
  isReleasedDriverOrderStatus,
} from "../src/utils/driverActiveOrder.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const screen = readFileSync(join(HERE, "../src/screens/InstantDriverTripScreen.tsx"), "utf8");

let bad = 0;
const check = (ok, label) => {
  if (!ok) bad++;
  console.log(`${ok ? "✓" : "✗"} ${label}`);
};

check(
  screen.includes('isReleasedDriverOrderStatus(o.status)'),
  "cancelled/expired распознаются отдельной проверкой терминального статуса"
);
check(
  screen.includes("setCurrentActive(null)"),
  "ответ cancelled/expired действительно закрывает активную поездку"
);
check(
  screen.includes("clearStoredDriverOrder(localStorage, ACTIVE_KEY, orderId)"),
  "очищается только запись завершившегося заказа, а не возможного нового"
);
check(
  screen.includes("isCurrentDriverOrderPoll(activeIdRef.current, orderId)"),
  "запоздалый poll старого заказа не меняет новый active"
);
check(
  screen.includes("canRestoreDriverOrder(activeIdRef.current, saved)"),
  "запоздалое восстановление сохранённого заказа не меняет новый active"
);
check(
  screen.includes('"Пассажир отменил заказ. Ищем следующий."') &&
    screen.includes('"Пассажир заказды кире алды. Киләһе заказды эҙләйбеҙ."'),
  "после отмены водитель получает понятное уведомление на двух языках"
);
check(
  screen.includes("{endedNote &&") && screen.includes('role="status"'),
  "уведомление видно уже на экране ожидания новых предложений"
);
check(
  // После освобождения возобновляем поиск только при известном результате принятия.
  /if \(!online \|\| active \|\| needsCheck\) \{\s*setOfferBlocked\(null\);\s*return;\s*\}[\s\S]*?fetchDriverOffer\(\)[\s\S]*?\}, \[online, active, needsCheck\]\);/.test(screen) &&
    screen.includes("setCurrentActive(null)"),
  "после сброса active существующий poll снова запрашивает предложения"
);

check(isReleasedDriverOrderStatus("cancelled"), "cancelled освобождает водителя");
check(isReleasedDriverOrderStatus("expired"), "expired освобождает водителя");
check(!isReleasedDriverOrderStatus("accepted"), "активный accepted не закрывается");
check(!isReleasedDriverOrderStatus("done"), "done остаётся на экране чека поездки");
check(isCurrentDriverOrderPoll(17, 17), "ответ текущего заказа принимается");
check(!isCurrentDriverOrderPoll(18, 17), "ответ старого заказа после смены active отбрасывается");
check(!isCurrentDriverOrderPoll(null, 17), "ответ старого заказа после сброса active отбрасывается");
check(canRestoreDriverOrder(null, 17), "сохранённый заказ восстанавливается на пустом экране");
check(canRestoreDriverOrder(17, 17), "повторный ответ того же заказа допустим");
check(!canRestoreDriverOrder(18, 17), "поздний restore заказа 17 не заменяет новый заказ 18");

const assigned = { id: 17, driver_id: 4, role: "driver", status: "onboard" };
for (const point of [{from_lat:54.735}, {from_lng:55,from_lat:null}, {from_lat:null}, {to_lat:52,to_lng:null}, {to_lng:59}, {to_lng:null}, {to_lat:92,to_lng:10}]) {
  check(driverOrderState({...assigned, ...point}, 17, 4) === "unknown", "повреждённая пара не заменяет маршрут: " + JSON.stringify(point));
}
check(driverOrderState({...assigned, from_lat:0, from_lng:57, to_lat:null, to_lng:null}, 17, 4) === "active", "полная пара и отсутствие второй точки допустимы");
for (const status of ["accepted", "arriving", "onboard", "done", "cancelled", "expired"]) {
  const valid = { ...assigned, status };
  const expected = ["done", "cancelled", "expired"].includes(status) ? "released" : "active";
  check(driverOrderState(valid, 17, 4) === expected, "тот же водитель и заказ: " + status);
  for (const change of [{ id: 18 }, { driver_id: 5 }, { role: "passenger" }]) {
    check(driverOrderState({ ...valid, ...change }, 17, 4) === "unknown",
      "чужой ответ не меняет сохранённую поездку: " + status + " / " + Object.keys(change)[0]);
  }
}
for (const broken of [null, {}, { ...assigned, status: "unexpected" }]) {
  check(driverOrderState(broken, 17, 4) === "unknown", "неполный ответ не подтверждает завершение");
}
check(/fetchInstantOrder\(orderId, undefined, generation\)\s*\.then\(\(o\) => \{\s*if \(!alive \|\| getSessionGeneration\(\) !== generation/.test(screen),
  "запоздалый ответ сверяется с поколением сессии после чтения");

const { cancelInstantOrder } = await load('export { cancelInstantOrder } from "./src/api/instant";', [
  [/\/client$/, `
    export const apiPost = (path, body, options) => ({path, body, options});
    export const getAccountSession = () => null, isAccountSession = () => false, apiGet = () => null, apiCommand = () => null;
  `],
]);
const signal = new AbortController().signal;
const call = await cancelInstantOrder(17, "no_show", "driver-session", signal);
check(call.path === "/instant/orders/17/cancel" && call.body.reason === "no_show" &&
  call.options?.oneShot === true && call.options?._generation === "driver-session" && call.options?.signal === signal,
  "отмена водителя не повторяется при обновлении сессии и ограничена исходным запросом");

const values = new Map([["active", "18"]]);
const storage = {
  getItem: (key) => values.get(key) ?? null,
  removeItem: (key) => values.delete(key),
};
check(
  !clearStoredDriverOrder(storage, "active", 17) && values.get("active") === "18",
  "поздняя отмена заказа 17 не стирает сохранённый новый заказ 18"
);
check(
  clearStoredDriverOrder(storage, "active", 18) && !values.has("active"),
  "завершившийся текущий заказ удаляется из localStorage"
);

for (const [lang, finishName] of [["ru", "Завершить поездку"], ["ba", "Сәфәрҙе тамамлау"]]) {
  const Cancelled = await bundleComponent("src/screens/TaxiDriverCancelledScreen.tsx", {
    mocks: {
      "../i18n/lang": langMock(lang),
      "../utils/serverTime": "export const serverDate = iso => iso ? new Date(iso) : null, serverMs = iso => Date.parse(iso);",
      "../utils/format": "export const hhmm = date => date.toISOString().slice(11,16), kopExactLabel = () => '';",
    },
  });
  for (const [extra, expected] of [
    [{ arriving_at: "2026-12-30T10:00:00Z" }, "10:00"],
    [{}, "10:05"],
  ]) {
    const view = mount(Cancelled, { order: { id: 17, no_show: true, waiting_started_at: "2026-12-30T10:05:00Z",
      no_show_at: "2026-12-30T10:13:00Z", ...extra } });
    try {
      const facts = all(view.render()).filter(node => node.type?.name === "Fact");
      check(facts[0]?.props.label === (lang === "ru" ? "Прибыл" : "Килде") &&
        facts[0]?.props.value === expected && facts[1]?.props.value === "8+ мин",
        lang + ": отметка прибытия " + expected + ", время ожидания считается от подтверждения");
    } finally { view.unmount(); }
  }
  const Navigator = await bundleComponent("src/screens/TaxiDriverNavigationScreen.tsx", {
    mocks: {
      "../i18n/lang": langMock(lang),
      "../utils/format": "export const hhmm = () => ''; export const kopExactLabel = () => 'Учебная подпись';",
    },
  });
  let submitted = 0;
  const onFinish = () => { submitted++; };
  const props = {
    order: { eta_min: 0, passenger_name: "Учебный пассажир", from_text: "Начало", to_text: "Конец" },
    pos: null,
    busy: false,
    actionError: "",
    onFinish,
  };
  const view = mount(Navigator, props);
  try {
    const idle = view.render().props;
    const footer = idle.footer;
    check(footer.type === "button" && footer.props.type === "button" && !footer.props.disabled &&
      text(footer) === finishName && (footer.props["aria-label"] ?? text(footer)) === finishName,
      "кнопка завершения доступна, видима и подписана до ожидания: " + lang);
    footer.props.onClick();
    check(submitted === 1 && !all(idle.body).some(node => node.props?.role === "alert"),
      "штатное нажатие вызывает переданный обработчик один раз без предупреждения: " + lang);

    const phone = "+70000000000";
    for (const [viaCustomer, expected] of [
      [true, lang === "ru" ? "Заказчик" : "Заказсы"],
      [false, lang === "ru" ? "Звонок" : "Шылтыратыу"],
    ]) {
      view.props = { ...props, order: { ...props.order, passenger_phone: phone, contact_is_customer: viaCustomer } };
      const call = all(view.render().props.body).find(node => node.props?.href === `tel:${phone}`);
      check(call?.type === "a" && text(call) === expected, "видно, кому звонит водитель: " + lang);
    }

    view.props = { ...props, busy: true };
    const pending = view.render().props.footer;
    check(pending.type === "button" && pending.props.disabled && pending.props.onClick === onFinish &&
      pending.props.children?.props?.["aria-hidden"] === true &&
      pending.props.children.props.className.includes("spinner") && text(pending) === "",
      "при ожидании остаётся заблокированная кнопка с прежним индикатором: " + lang);
    check(pending.props["aria-label"] === finishName,
      "кнопка сохраняет доступное имя при ожидании: " + lang);

    const boardingStatus = { type: "div", props: { role: "status" } };
    view.props = { ...props, boardingStatus, finishBlocked: true };
    const disputed = view.render().props;
    check(disputed.header === boardingStatus && !all(disputed.body).includes(boardingStatus) && disputed.footer.props.disabled,
      "разбор посадки заменяет шапку без дублирования и блокирует завершение: " + lang);

    const actionError = "Учебный ответ об ошибке";
    view.props = { ...props, actionError };
    const failed = view.render().props;
    const notice = all(failed.body).find(node => node.props?.className === "tdn-err");
    check(notice?.type === "p" && text(notice) === actionError && notice.props.role === "alert",
      "текущая ошибка сохраняет текст и объявляется как alert: " + lang);
  } finally {
    view.unmount();
  }
}

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
