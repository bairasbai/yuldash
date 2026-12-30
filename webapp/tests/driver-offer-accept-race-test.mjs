import { readFileSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { dirname, join } from "node:path";
import { build } from "esbuild";

const HERE = dirname(fileURLToPath(import.meta.url));
const screen = readFileSync(join(HERE, "../src/screens/InstantDriverTripScreen.tsx"), "utf8");

let DriverOfferExpiry = null;
try {
  ({ DriverOfferExpiry } = await import(
    pathToFileURL(join(HERE, "../src/utils/driverOfferExpiry.js")).href
  ));
} catch {
  // Red до исправления: production-координатора ещё нет.
}

let bad = 0;
const check = (ok, label) => {
  if (!ok) bad++;
  console.log(`${ok ? "✓" : "✗"} ${label}`);
};

check(Boolean(DriverOfferExpiry), "таймер и принятие используют общий исполняемый координатор");

if (DriverOfferExpiry) {
  // Водитель нажал «Взять» до дедлайна, а сеть отвечает медленно.
  const slow = new DriverOfferExpiry(7);
  let slowOfferVisible = true;
  check(slow.beginAccept(7), "accept текущего предложения начинается один раз");
  if (slow.expire(7)) slowOfferVisible = false;
  check(slowOfferVisible, "дедлайн во время accept не отправляет decline и не скрывает offer");
  check(!slow.expire(7), "повторный тик во время принятия тоже сохраняет карточку");

  // Пассивно истёкшая карточка должна закрыться ровно один раз.
  const ordinary = new DriverOfferExpiry(8);
  const ordinaryClosures = [ordinary.expire(8), ordinary.expire(8)].filter(Boolean).length;
  check(ordinaryClosures === 1, "обычное истечение разрешает закрытие ровно один раз");

  // Ошибка медленного accept после дедлайна: только теперь можно выполнить отложенное закрытие.
  const failedLate = new DriverOfferExpiry(9);
  failedLate.beginAccept(9);
  const prematureClose = failedLate.expire(9);
  const afterFailure = failedLate.finishAccept(9, false);
  check(!prematureClose && afterFailure, "ошибка accept выпускает отложенный таймер без параллельного запроса");
  check(!failedLate.finishAccept(9, false), "после ошибки отложенное закрытие не дублируется");

  // Ошибка до дедлайна возвращает обычную работу таймера.
  const failedEarly = new DriverOfferExpiry(10);
  failedEarly.beginAccept(10);
  check(!failedEarly.finishAccept(10, false), "ошибка до дедлайна сохраняет предложение");
  check(failedEarly.expire(10), "после ранней ошибки обычный дедлайн снова работает");

  // Старый таймер не имеет права трогать следующее предложение.
  const current = new DriverOfferExpiry(12);
  check(!current.expire(11), "поздний таймер старого order id игнорируется");
  check(current.expire(12), "таймер текущего order id продолжает работать");
}

check(
  screen.includes("expiryRef.current.beginAccept(order.id)") &&
    screen.includes("expiryRef.current.expire(order.id)"),
  "настоящие кнопка accept и таймер подключены к координатору"
);
check(
  screen.includes('expiryRef.current.finishAccept(order.id, result !== "retry")') &&
    screen.includes("onExpireRef.current()") && !screen.includes("onSkipRef.current(true)"),
  "истечение закрывает карточку без запроса отказа, в том числе после ошибки accept"
);
check(
  screen.includes("driverOfferRemaining(expiresAt, now)") &&
    screen.includes("driverOfferRemaining(expiresAt, Date.now()) <= 0") &&
    !screen.includes("Date.now() + 20000"),
  "таймер и нажатие используют один серверный дедлайн без продления"
);
check(
  screen.includes("pendingAccept.current && !incoming") && screen.includes("driverOfferDeadline(r.offer.offer_expires_at)"),
  "устаревший ответ опроса не возвращает карточку и не прерывает текущее принятие"
);

let timing;
try {
  // Read the real production helper with its server-time dependency.
  const result = await build({
    entryPoints: [join(HERE, "../src/utils/driverOfferDeadline.ts")], bundle: true, write: false,
    format: "esm", logLevel: "silent",
  });
  timing = await import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString("base64")}`);
} catch (error) {
  console.log(error.code ?? error.name);
}
check(Boolean(timing), "строгий разбор времени используется из production-модуля");
if (timing) {
  const { driverOfferDeadline, driverOfferRemaining } = timing;
  const now = Date.UTC(2026, 10, 25, 10);
  for (const invalid of [
    undefined, null, "", "in 20 seconds", "2026-11-25", "2026-02-30T10:00:00",
    "2026-11-25T24:00:00", "2025-02-29T10:00:00Z", "2026-11-25T10:00:00+19:30",
  ]) {
    const deadline = driverOfferDeadline(invalid);
    check(deadline === null && driverOfferRemaining(deadline, now + 2000) === 0,
      `некорректный дедлайн не открывает заказ: ${String(invalid)}`);
  }
  for (const valid of ["2026-11-25T10:00:20", "2026-11-25T10:00:20Z", "2026-11-25T13:00:20+03:00"]) {
    const deadline = driverOfferDeadline(valid);
    check(driverOfferRemaining(deadline, now) === 20000 && driverOfferRemaining(deadline, now + 19999) === 1 &&
      driverOfferRemaining(deadline, now + 20000) === 0, `точный отсчёт для ${valid}`);
  }
  check(driverOfferDeadline("2024-02-29T10:11:12.123456") === Date.UTC(2024, 1, 29, 10, 11, 12, 123),
    "поддерживаются високосный день и микросекунды от сервера");
}

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
