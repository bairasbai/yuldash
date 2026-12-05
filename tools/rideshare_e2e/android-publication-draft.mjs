import { A, AF, ACC, androidAs, fault, q, q1, sleep, standHealthy, ufaClock, userIdOf, wireFrom, wireSince } from "./lib/stand.mjs";
import { Scenario, runScenario } from "./lib/scenario.mjs";

const stamp = process.argv[2];
const scope = process.argv[3] ?? "all";
if (!["all", "refusal"].includes(scope)) throw new Error("Unknown Android publication proof scope");
if (!/^[A-Za-z][A-Za-z0-9]{0,29}$/.test(stamp ?? "")) throw new Error("An isolated run stamp is required");
A.setSerial(process.env.ANDROID_SERIAL);
const sc = new Scenario("W1-E2E-04-Android-publication-" + stamp, {
  requirement: "W1-E2E-04", android: true,
  coverage: scope === "refusal" ? "Android cold recovery of a refused draft and explicit cancel" :
    "Android publication draft and same-command recovery after process death",
});
const path = "/rides/commands/v1";
const route = { from: "Сибай", to: "Кусеево", stops: ["Мукасово 1-е (Баймакский р-н)"], seats: 2 };
// A held response can add a disposition record with the original request's wire number.
const writes = async offset => (await wireSince(offset)).filter(row =>
  row.client === "android" && row.method === "POST" && row.path === path && row.held == null);
const restoreCalls = async (offset, key) => (await wireSince(offset)).filter(row =>
  row.client === "android" && row.method === "GET" && row.path === "/command-intents/" + key);

async function until(get, description) {
  const deadline = Date.now() + 22000;
  while (Date.now() < deadline) {
    const result = await get();
    if (result) return result;
    await sleep(350);
  }
  throw new Error("Missing evidence: " + description);
}

const published = "Поездка опубликована";

async function openPublication({ restart = false, expectSuccess = false } = {}) {
  if (restart) {
    const previous = A.pid();
    A.forceStop();
    A.launch();
    await A.waitFor(/^(Профиль|Создать поездку|Поездка опубликована)$/, { timeout: 45000 });
    sc.check(Boolean(previous && A.pid() && previous !== A.pid()), "Android starts a different process");
  }
  const target = expectSuccess ? /^(Создать поездку|Поездка опубликована)$/ : /^Создать поездку$/;
  if (await A.has(target)) return;
  await AF.goHome();
  await A.scrollTap("Я водитель");
  await A.waitFor(target);
}

async function visibleEditor(details, matches) {
  const destination = details.to === "Кусеево" ? "Кусеево (Баймакский р-н)" : details.to;
  if (!matches) {
    await A.scrollTo("Куда", { swipeFrom: 0.58 });
  }
  for (const city of [details.from, destination]) {
    if (matches) await A.scrollTo(city, { swipeFrom: 0.58 });
    sc.check(A.dump().some(node => node.class === "android.widget.EditText" && node.text === city) === matches,
      matches ? "the cold editor restores the typed route field" : "the new editor has no old route field", { city });
  }
  if (!matches) return;
  await A.scrollTo(String(details.price), { swipeFrom: 0.58 });
  const fields = A.dump().filter(node => node.class === "android.widget.EditText");
  sc.check(fields.some(node => node.text === String(details.price)),
    "the cold editor restores the entered price", { price: details.price });
  sc.check(fields.some(node => node.text === String(details.seats)),
    "the cold editor restores the entered number of seats", { seats: details.seats });
  for (const stop of details.stops ?? []) {
    await A.scrollTo(stop, { swipeFrom: 0.58 });
    sc.check(A.dump().some(node => node.class === "android.widget.EditText" && node.text === stop),
      "the cold editor restores the selected stop", { stop });
  }
}

await runScenario(sc, async () => {
  await standHealthy(sc);
  await androidAs(ACC.andDriver);
  const driver = userIdOf(ACC.andDriver);
  const timezone = A.sh("getprop persist.sys.timezone", { quiet: true }).trim();
  if (!driver || !timezone) throw new Error("The synthetic driver or device zone is unavailable");
  const rides = () => q("SELECT id, price, seats_total, from_city, to_city, status FROM ride WHERE driver_id = ? ORDER BY id", driver);
  const receipt = key => q1("SELECT request_key, state, ref_id, result_code FROM commandreceipt " +
    "WHERE user_id = ? AND scope = 'ride.create' AND request_key = ?", driver, key);
  const publish = async (details, minutes) => {
    const local = ufaClock(minutes, timezone);
    await AF.publishRide({ ...details, hh: local.hh, mm: local.mm, day: local.day });
  };
  async function knownSuccess() {
    await A.waitFor(published, { timeout: 25000 });
    await A.waitFor("Готово", { timeout: 25000 });
    await A.tapText("Готово");
  }

  if (scope === "all") await sc.step("cut before the write and repeat the same prepared request after a restart", async () => {
    const details = { ...route, price: 553 };
    const previous = rides();
    const offset = await wireFrom();
    const tag = "draft-before-write";
    const armed = await fault({ mode: "before-forward", method: "POST", path: "^" + path + "$", untilClear: true, tag });
    sc.check(armed.ok, "the proxy cuts the publication before the isolated API");
    let first;
    try {
      await publish(details, 35);
      first = await until(async () => (await writes(offset)).find(row => row.fault === tag && row.outcome === "held_before_forward"), tag);
      sc.check(Boolean(first.publicationKey && first.publicationSha256), "the first write is recorded with its exact digest");
      sc.check(!receipt(first.publicationKey) && JSON.stringify(rides()) === JSON.stringify(previous),
        "the independent database read shows no ride and no receipt before the restart");
      await openPublication({ restart: true });
      await visibleEditor(details, true);
      sc.check((await restoreCalls(offset, first.publicationKey)).some(row => row.status === 200),
        "the reopened form checks the original idempotency key");
    } finally {
      await fault({ mode: "clear" });
    }
    const repeatAt = await wireFrom();
    await A.scrollTap("Повторить тот же запрос", { swipeFrom: 0.58 });
    await knownSuccess();
    const repeats = await writes(repeatAt);
    const saved = receipt(first.publicationKey);
    const after = rides();
    sc.check(repeats.length === 1 && repeats[0].publicationKey === first.publicationKey &&
      repeats[0].publicationSha256 === first.publicationSha256 && saved?.state === "applied" &&
      after.length === previous.length + 1 && after.at(-1)?.id === saved.ref_id && after.at(-1)?.price === details.price,
    "the manual repeat sends the original bytes and creates exactly one ride and receipt");
    await openPublication({ restart: true });
    await visibleEditor(details, false);
  });

  if (scope === "all") await sc.step("kill Android after the server commits while the response is held", async () => {
    const details = { ...route, price: 559 };
    const previous = rides();
    const offset = await wireFrom();
    const tag = "draft-after-commit";
    const armed = await fault({ mode: "hold-response", method: "POST", path: "^" + path + "$", count: 1, tag });
    sc.check(armed.ok, "the response can be held after the isolated API replies");
    try {
      await publish(details, 88);
      const held = await until(async () => (await writes(offset)).find(row => row.fault === tag && row.outcome === "response_held"), tag);
      const committed = receipt(held.publicationKey);
      const afterWrite = rides();
      sc.check(committed?.state === "applied" && afterWrite.length === previous.length + 1 &&
        afterWrite.at(-1)?.id === committed.ref_id && afterWrite.at(-1)?.price === details.price,
      "a separate database read proves the commit before process death");
      const readAt = await wireFrom();
      await openPublication({ restart: true, expectSuccess: true });
      await knownSuccess();
      sc.check((await restoreCalls(readAt, held.publicationKey)).some(row => row.status === 200),
        "the new process reads the successful receipt for the original command");
      sc.check((await wireSince(readAt)).some(row => row.outcome === "response_hold_abandoned" && row.held === held.n),
        "closing the original connection abandons the held response");
      sc.check(!(await writes(readAt)).length && JSON.stringify(rides()) === JSON.stringify(afterWrite),
        "recovery does not submit a new publication or create another ride");
      await openPublication({ restart: true });
      await visibleEditor(details, false);
    } finally {
      await fault({ mode: "clear" });
    }
  });

  await sc.step("preserve a refused form across process death and clear it on explicit cancel", async () => {
    const details = { from: "Сибай", to: "Баймак", seats: 2, price: 563 };
    const previous = rides();
    const offset = await wireFrom();
    const issue = /Этот маршрут пока не открыт в Попутке/;
    await publish(details, 120);
    await A.scrollTo(issue);
    const attempts = await writes(offset);
    sc.check(attempts.length === 1 && attempts[0].status === 403 &&
      receipt(attempts[0].publicationKey)?.result_code === "pilot_route_unavailable",
    "the closed pilot route has one refused command and a saved localized reason");
    await openPublication({ restart: true });
    await A.scrollTo(issue);
    await visibleEditor(details, true);
    // The form footer is above the system bar and below the regular scrolling cutoff.
    await A.scrollTap("Отмена", { bottom: 0.96, swipeFrom: 0.68, accepts: node => A.actionNode(node)?.enabled === "true" });
    await A.waitFor("Создать поездку", { gone: true, timeout: 15000 });
    await openPublication({ restart: true });
    await visibleEditor(details, false);
    sc.check((await writes(offset)).length === 1 && JSON.stringify(rides()) === JSON.stringify(previous),
      "explicit cancel clears the editor while the existing refusal creates no ride or new command");
  });
}, async () => { await fault({ mode: "clear" }); });
