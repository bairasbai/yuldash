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
    { current: true }, { current: false }, { current: null }, update => { offer = typeof update === "function" ? update(offer) : update; },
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


// Simulate committed offers and a replay of their effects, not audio hardware.
const offerAlert = screen.match(/  const offerAlertKey = [^\n]+\n  useEffect\(\(\) => \{[\s\S]+?\n  }, \[offerAlertKey, offerSound\]\);/)?.[0];
if (!offerAlert) {
  check(false, "сигнал привязан к показанному предложению, а не к обновлению React state");
} else {
  const { code: alertCode } = await transform(keySource + "\n" + offerAlert, { loader: "ts", target: "node22" });
  const render = new Function("offer", "online", "active", "recovery", "alertedOffer", "useEffect", "offerSound", alertCode);
  const alerted = { current: null };
  let rings = 0;
  const commit = (offer, online = true) => render(offer, online, null, { state: "none" }, alerted,
    effect => { effect(); effect(); }, { ring: () => ++rings });
  commit(offerA.offer);
  commit({ ...offerA.offer });
  check(rings === 1, "первая карточка сигналит один раз, повторный poll и replay эффекта молчат");
  commit(offerB.offer);
  commit({ ...offerB.offer });
  check(rings === 2, "новые условия того же заказа с прежним сроком сигналят ровно один раз");
  commit(null);
  commit(offerB.offer, false);
  check(rings === 2, "исчезновение карточки и выход с линии не сигналят");
  commit({ ...offerB.offer, offer_expires_at: "2026-11-29T13:13:13.999001" });
  check(rings === 3, "повторно выданный заказ с новым сроком сигналит");
}
check(!polling?.includes("ringOffer("), "опрос не запускает звук изнутри функции обновления React");


const { code: soundCode } = await transform(
  readFileSync(join(HERE, "../src/utils/taxiOfferSound.ts"), "utf8").replace("export class", "class"), { loader: "ts", target: "node22" });
const contexts = [];
let vibrations = 0;
class SuspendedAudio {
  state = "suspended";
  destination = {};
  currentTime = 1;
  starts = 0;
  resumes = 0;
  closes = 0;
  disconnected = 0;
  constructor() { contexts.push(this); }
  resume() {
    this.resumes++;
    return new Promise(resolve => { this.finishResume = () => {
      if (this.state !== "closed") this.state = "running";
      resolve();
    }; });
  }
  close() { this.closes++; this.state = "closed"; return Promise.resolve(); }
  createOscillator() {
    const node = { connect() {}, frequency: {}, start: () => this.starts++,
      stop: () => node.onended(), disconnect: () => ++this.disconnected };
    return node;
  }
  createGain() {
    return { connect() {}, disconnect: () => ++this.disconnected,
      gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} } };
  }
}
const browser = { AudioContext: SuspendedAudio };
const makeSound = new Function("window", "navigator", soundCode + "\nreturn new TaxiOfferSound();");
const sound = makeSound(browser, { vibrate: () => ++vibrations });
sound.ring();
sound.ring();
check(contexts.length === 1 && contexts[0].starts === 0 && vibrations === 2,
  "холодное открытие не копит беззвучные сигналы и не создаёт отдельный аудиоконтекст на оффер");
sound.unlock();
sound.unlock();
check(contexts[0].resumes === 1, "пока разблокировка выполняется, повторный клик не дублирует её");
contexts[0].finishResume();
await Promise.resolve();
check(contexts[0].starts === 0, "разблокировка не проигрывает просроченные сигналы");
sound.ring();
sound.ring();
check(contexts.length === 1 && contexts[0].starts === 2 && contexts[0].disconnected === 4,
  "после жеста два разных предложения используют один работающий контекст, узлы освобождаются");
sound.close();
sound.close();
check(contexts[0].closes === 1, "выход с линии или размонтирование закрывают аудиоконтекст один раз");
sound.unlock();
const previousShift = contexts[1];
sound.close();
sound.unlock();
const nextShift = contexts[2];
previousShift.finishResume();
await Promise.resolve();
await Promise.resolve();
await Promise.resolve();
sound.unlock();
check(previousShift.closes === 1 && nextShift.resumes === 1,
  "позднее возобновление закрытой смены не меняет звук новой смены");
nextShift.finishResume();
sound.close();
check(/if \(next\) offerSound\.unlock\(\);[\s\S]*?await setDriverOnline\(next\)/.test(screen) &&
  screen.includes('if (event.isTrusted) offerSound.unlock()') &&
  screen.includes('return () => window.removeEventListener("click", unlockAfterReopen, true)'),
  "обычная кнопка разблокирует звук до сетевого ожидания, после возврата работает настоящий клик");

const actions = screen.match(/  (async function accept\(\):[\s\S]*?)\n  \/\*\*/) ?? [];
if (!actions[1]?.includes("function checkPreviousAccept(")) {
  check(false, "кнопки экрана используют защищённое принятие и отдельное восстановление");
} else {
  const { code: actionCode } = await transform(actions[1] + "\nreturn { accept, checkPreviousAccept };",
    { loader: "ts", target: "node22" });
  const makeActions = new Function("offer", "offerReady", "acceptInFlight", "needsAcceptCheck", "lastSkipped", "skipInFlight",
    "driverOfferCardKey", "serverMs", "getAccountSession", "skipLifecycle", "bindShownDriverAccept", "appText",
    "setAcceptNote", "setAccepting", "setEndedNote", "evidenceRead", "isAccountSession", "acceptRecordedDriverTap",
    "setCurrentActive", "dismissExpiredOffer", "releaseDriverAccept", "setNeedsAcceptCheck",
    "resolvePreviousDriverAccept", "lookupAssignment", actionCode);
  const owner = { userId: 1, generation: "g" };
  const binding = { attempt: "attempt" };
  async function scenario(result, { malformed, switched, needsCheck, skipped, recovery = "obsolete" } = {}) {
    const seen = [];
    let sameOwner = true;
    const callback = makeActions(a, { current: true }, { current: false }, !!needsCheck,
      { current: skipped ? "offerA" : null }, { current: new Set() }, () => "offerA", () => Date.now() + 10_000,
      () => owner, { current: new AbortController() }, () => malformed ? null : binding, ru => ru,
      text => { if (text) seen.push(["note", text]); }, () => {}, () => {}, { current: null },
      () => sameOwner, async (ownerArg, bindingArg) => {
        seen.push(["tap", ownerArg, bindingArg]);
        if (switched) sameOwner = false;
        return result;
      }, order => seen.push(["open", order]), key => seen.push(["dismiss", key]),
      async (generation, key) => seen.push(["release", generation, key]),
      value => seen.push(["needsCheck", value]), async () => { seen.push(["check"]); return recovery; },
      (...args) => seen.push(["lookup", ...args]));
    return { outcome: await (needsCheck ? callback.checkPreviousAccept() : callback.accept()), seen };
  }
  const lost = await scenario({ outcome: "unknown" });
  check(lost.outcome === "retry" && JSON.stringify(lost.seen) === JSON.stringify([["tap", owner, binding], ["needsCheck", "offerA"]]),
    "неизвестный результат переключает на проверку без второго принятия и не стирает карточку");
  const secondTab = await scenario({ outcome: "already-pending" });
  check(secondTab.outcome === "retry" &&
    JSON.stringify(secondTab.seen) === JSON.stringify([["tap", owner, binding], ["needsCheck", true]]),
    "другая вкладка не запускает повторное принятие и не помечает непроверенную карточку как исходную");
  const notSent = await scenario({ outcome: "not-sent" });
  check(notSent.outcome === "retry" && notSent.seen.map(x => x[0]).join(",") === "tap,note",
    "заведомо неотправленный запрос оставляет карточку и честное объяснение");
  const malformed = await scenario(null, { malformed: true });
  check(malformed.outcome === "retry" && malformed.seen.map(x => x[0]).join(",") === "note",
    "неполная карточка не вызывает незащищённое принятие");
  const changed = await scenario({ outcome: "changed" });
  check(changed.outcome === "closed" && JSON.stringify(changed.seen.at(-1)) === JSON.stringify(["dismiss", "offerA"]),
    "изменившаяся карточка закрывается только по её точному ключу");
  const accepted = await scenario({ outcome: "accepted", order: { id: 7 } });
  check(accepted.outcome === "accepted" && accepted.seen.map(x => x[0]).join(",") === "tap,open,dismiss,release",
    "прямое подтверждение открывает поездку и освобождает только точную попытку");
  const switched = await scenario({ outcome: "accepted", order: { id: 7 } }, { switched: true });
  check(switched.outcome === "retry" && switched.seen.map(x => x[0]).join(",") === "tap",
    "назначение предыдущего входа не меняет экран и хранилище");
  const skipped = await scenario({ outcome: "accepted" }, { skipped: true });
  check(skipped.seen.length === 0, "в этой вкладке принятое решение пропустить закрывает путь принятия старой карточки");
  const restored = await scenario(null, { needsCheck: true });
  check(JSON.stringify(restored.seen) === JSON.stringify([["check"], ["needsCheck", false], ["lookup", undefined, false]]),
    "старый подтверждённый статус не открывает поездку: экран отдельно проверяет текущую");
  const committed = await scenario(null, { needsCheck: true, recovery: "committed" });
  check(JSON.stringify(committed.seen) === JSON.stringify([["check"], ["needsCheck", false], ["lookup", undefined, false]]),
    "подтверждённое принятие требует обязательной проверки текущей поездки до новых решений");
  const unavailable = await scenario(null, { needsCheck: true, recovery: "unavailable" });
  check(unavailable.seen.map(x => x[0]).join(",") === "check,note,lookup",
    "неподтверждённая проверка не разблокирует принятие или пропуск");
  check(screen.includes("onClick={onCheck ?? beginAccept}") && !/\bacceptOrder\b/.test(screen),
    "интерфейс вызывает проверку вместо повторного принятия и не использует старый путь");
}

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
