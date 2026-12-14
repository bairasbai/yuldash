import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import {
  canRestoreDriverOrder,
  clearStoredDriverOrder,
  driverOrderRestoreState,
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
  // Ранний выход из эффекта опроса: одной строкой или блоком со сбросом причины блокировки —
  // важно, что при сбросе active тот же эффект перезапускается и снова опрашивает предложения.
  /if \(!online \|\| active\) \{?\s*(setOfferBlocked\(null\);\s*)?return;/.test(screen) &&
    screen.includes("setCurrentActive(null)"),
  "после сброса active существующий poll снова запрашивает предложения"
);

check(
  screen.includes('const online = boot === "ready" && !!driver?.online') &&
    screen.includes('setDriver(gate === "ready" ? st : null)'),
  "восстановление поездки без допуска не возвращает водителя на линию"
);
check(
  screen.includes('gate === "ready" || o.status === "onboard"') &&
    screen.includes('state !== "active" || o.status !== "onboard"'),
  "без допуска продолжаем показывать только подтверждённую поездку после посадки"
);
check(
  screen.includes('generation === getSessionGeneration()') &&
    screen.includes('Number(localStorage.getItem(ACTIVE_KEY) || 0) === saved'),
  "поздний ответ восстановления сверяет поколение входа и сохранённый заказ"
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

const savedResponse = {
  id: 17, role: "driver", status: "accepted", passenger_name: "", from_text: "", to_text: "",
};
for (const status of ["accepted", "arriving", "onboard"]) {
  check(driverOrderRestoreState({ ...savedResponse, status }, 17) === "active", `восстановление: ${status}`);
}
for (const status of ["scheduled", "created", "searching", "offered", "cancelled", "expired", "done"]) {
  check(driverOrderRestoreState({ ...savedResponse, status }, 17) === "released", `не активен: ${status}`);
}
check(driverOrderRestoreState({ ...savedResponse, role: "passenger" }, 17) === "released",
  "заказ, в котором пользователь пассажир, не открывается водителю");
check(driverOrderRestoreState({ ...savedResponse, id: 18 }, 17) === "unknown",
  "не тот заказ не закрывает сохранённый и не становится активным");
check(driverOrderRestoreState({ ...savedResponse, status: "unknown" }, 17) === "unknown",
  "новый статус не означает, что поездка закончилась");
check(driverOrderRestoreState({ ...savedResponse, from_text: null }, 17) === "unknown",
  "активный ответ без данных карточки можно перечитать");
check(driverOrderRestoreState({ id: 17, status: "done" }, 17) === "unknown",
  "неполный ответ не стирает сохранённый заказ");
check(driverOrderRestoreState(undefined, 17) === "unknown", "пустой ответ не стирает сохранённый заказ");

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

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
