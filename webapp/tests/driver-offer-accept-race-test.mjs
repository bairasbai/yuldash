import { transform } from "esbuild";
import { readFileSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { dirname, join } from "node:path";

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
  check(!slow.expire(7), "повторный тик во время accept тоже не разрешает decline");

  // Без accept обычный дедлайн скрывает карточку один раз.
  const ordinary = new DriverOfferExpiry(8);
  const ordinaryDismissals = [ordinary.expire(8), ordinary.expire(8)].filter(Boolean).length;
  check(ordinaryDismissals === 1, "обычное истечение скрывает карточку ровно один раз");

  // Ошибка медленного accept после дедлайна: только теперь можно скрыть карточку.
  const failedLate = new DriverOfferExpiry(9);
  failedLate.beginAccept(9);
  const parallelDecline = failedLate.expire(9);
  const afterFailure = failedLate.finishAccept(9, false);
  check(!parallelDecline && afterFailure, "ошибка accept выпускает отложенный таймер без параллельного запроса");
  check(!failedLate.finishAccept(9, false), "после ошибки скрытие не дублируется");

  // Ошибка до дедлайна возвращает обычную работу таймера.
  const failedEarly = new DriverOfferExpiry(10);
  failedEarly.beginAccept(10);
  check(!failedEarly.finishAccept(10, false), "ошибка до дедлайна не отклоняет предложение сама");
  check(failedEarly.expire(10), "после ранней ошибки обычный дедлайн снова работает");

  check(!ordinary.manualDecline(8), "после истечения явный отказ больше недоступен");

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
    screen.includes("onExpireRef.current(offerKey)") &&
    !screen.includes("onSkipRef.current(true)"),
  "таймер и повторяемая ошибка закрывают карточку без отправки Decline"
);

const removeSource = screen.match(/  (function dismissExpiredOffer[^\n]+\n[\s\S]*?\n  \})/)?.[1];
const keySource = screen.match(/^(function driverOfferCardKey[^\n]+\n[\s\S]*?\n\})/m)?.[1];
const { code } = await transform((keySource ?? "") + "\n" + removeSource + "\nreturn { dismissExpiredOffer, key };\n" +
  "function key(order) { return typeof driverOfferCardKey === 'function' ? driverOfferCardKey(order) : order.id; }",
  { loader: "ts", target: "node22" });
const a = { id: 7, offer_expires_at: "2026-11-29T13:13:12.999001", accept_offer_revision: "a".repeat(64) };
for (const newer of [
  { ...a, accept_offer_revision: "b".repeat(64) },
  { ...a, offer_expires_at: "2026-11-29T13:13:12.999002" },
]) {
  let shown = newer;
  const { dismissExpiredOffer, key } = new Function("setOffer", code)(apply => { shown = apply(shown); });
  dismissExpiredOffer(key(a));
  check(shown === newer, "позднее закрытие A сохраняет новую карточку с тем же номером");
  dismissExpiredOffer(key(newer));
  check(shown === null, "текущую карточку её собственный таймер закрывает");
}
check(/<OfferOverlay\s+key=\{driverOfferCardKey\(offer\)\}/.test(screen),
  "новое предложение с тем же номером получает свой полный таймер");


const polling = screen.match(/  \/\/ ---------------- Опрос оффера[\s\S]+?\n  }, \[online, active, recovery\?\.state\]\);/)?.[0];
async function pollPair(oldResponse, newResponse) {
  let tick, cleanup, offer = null, blocked = null;
  const requests = [];
  new Function("useEffect", "online", "active", "recovery", "setOfferBlocked", "fetchDriverOffer", "offerReady",
    "acceptInFlight", "activeIdRef", "setOffer", "serverMs", "ringOffer", "window", "OFFER_POLL_MS",
    "driverOfferCardKey", "lastSkipped", polling)(
    run => { cleanup = run(); }, true, null, { state: "none" }, value => { blocked = value; },
    () => new Promise((resolve, reject) => requests.push({ resolve, reject })),
    { current: true }, { current: false }, { current: null }, update => { offer = update(offer); },
    () => Date.now() + 60_000, () => {}, { setInterval: cb => { tick = cb; return 1; }, clearInterval: () => {} }, 4_000, JSON.stringify, { current: null });
  tick();
  for (const [slot, response] of [[requests[1], newResponse], [requests[0], oldResponse]]) {
    if (response instanceof Error) slot.reject(response);
    else slot.resolve(response);
    await Promise.resolve();
    await Promise.resolve();
  }
  cleanup();
  return { offer, blocked };
}
const offerA = { offer: a, blocked: "older" };
const offerB = { offer: { ...a, accept_offer_revision: "b".repeat(64) }, blocked: null };
const noOffer = { offer: null, blocked: "none" };
for (const [oldResponse, newResponse, expected, label] of [
  [offerA, offerB, offerB, "старый маршрут не заменяет новое предложение с тем же номером"],
  [noOffer, offerB, offerB, "поздний пустой ответ не скрывает новую карточку и не меняет причину"],
  [offerA, noOffer, noOffer, "позднее предложение не открывает карточку после нового пустого ответа"],
  [offerA, new Error("offline"), offerA, "новая сетевая ошибка не вытесняет предыдущий полезный ответ"],
]) {
  const result = await pollPair(oldResponse, newResponse);
  check(result.offer === expected.offer && result.blocked === expected.blocked, label);
}

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
