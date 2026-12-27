// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
// Then, with Playwright available: CHROMIUM_PATH=... node tests/browser/taxi-offer-keyboard.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_wait_phase";
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const labels = {
  ru: ["Уйти с линии", "Входящий заказ", "Пропустить", "Принять"],
  ba: ["Линиянан сығыу", "Яңы заказ", "Үткәреп ебәреү", "Ҡабул итеү"],
};
const reads = {
  "/me": { id: 19, role: "driver", verified: true, created_at: "2026-01-01T00:00:00Z" },
  "/taxi/application": {
    id: 1, status: "approved", docs_expired: false, osago_photo_required: false,
    osago_url: null, created_at: "2026-01-01", inn: "", permit_number: "", birth_date: "1990-01-01",
    license_since_year: 2010, osago_until: null, permit_until: null, inspection_until: null,
  },
  "/driver/status": { online: true, verified: true, docs_status: "verified" },
  "/taxi/pretrip": { confirmed: true },
  "/driver/debt": { pay_now_kop: 0, weeks: [] },
  "/instant/workday": { net_today_kop: 0, seconds_online: 120, remaining_sec: 3600, orders_today: 0 },
  "/instant/zone": { work_city: "Уфа" },
  "/instant/demand": { zones: [] },
};

async function run(browser, lang, theme, resolution, height = 750) {
  const constrained = height < 750;
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, reducedMotion: "reduce",
    isMobile: constrained, hasTouch: constrained, viewport: { width: 320, height },
  });
  const changes = [];
  let active = null;
  let offer = null;
  const pending = resolution.startsWith("slow-");
  const expiredAccept = resolution === "slow-503-expired";
  const nextOffer = resolution === "slow-409-next";
  const retry = resolution === "slow-503";
  const accepted = ["accepted", "slow-200", "slow-503", "slow-503-expired"].includes(resolution);
  const acceptGate = Promise.withResolvers();
  let stalePoll = null;
  let expiryPoll = null;
  let releaseExpiryPoll = () => {};
  const page = await context.newPage();
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.fontScale", "xlarge");
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-taxi-keyboard");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const method = request.method();
      if (!url.pathname.startsWith(api + "/")) return method === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: reads["/me"] });
      if (path === "/instant/driver/assignment") return route.fulfill({ json: { order_id: active?.id ?? null } });
      if (method === "GET" && Object.hasOwn(reads, path)) return route.fulfill({ json: reads[path] });
      if (method === "GET" && path === "/instant/driver/offer") {
        if (stalePoll) {
          const gate = stalePoll;
          stalePoll = null;
          await gate.promise;
          return route.fulfill({ json: { offer: retry ? offer : null } });
        }
        if (expiryPoll) await expiryPoll;
        return route.fulfill({ json: { offer } });
      }
      if (method === "GET" && path === "/instant/orders/701" && active) return route.fulfill({ json: active });
      if (method === "POST" && path === "/instant/presence") return route.fulfill({ json: { ok: true } });
      if (method === "POST" && (/^\/instant\/orders\/701\/(accept|decline)$/.test(path) || path === "/driver/online")) {
        changes.push(path);
        if (path.endsWith("/accept") && pending && changes.length === 1) {
          await acceptGate.promise;
          if (resolution === "slow-503" || expiredAccept) {
            if (expiredAccept) offer = null;
            return route.fulfill({ status: 503, json: { detail: expiredAccept ? "Fixture" : {
              code: "pickup_position_unavailable", ru: "Обнови геопозицию", ba: "Урыныңды яңырт",
            } } });
          }
          if (resolution === "slow-403") {
            offer = null;
            return route.fulfill({ status: 403, json: { detail: {
              code: "taxi_offer_driver_offline", ru: "Ты не на линии. Пропусти заказ.",
              ba: "Һин линияла түгел. Заказды үткәреп ебәр.",
            } } });
          }
        }
        if (path.endsWith("/accept") && accepted) {
          active = { ...offer, role: "driver", driver_id: 19, status: "accepted", passenger_name: "Синтетический пассажир", driver_fee_percent: 15 };
          offer = null;
          return route.fulfill({ json: active });
        }
        offer = null;
        releaseExpiryPoll();
        return path.endsWith("/accept")
          ? route.fulfill({ status: 409, json: { detail: { ru: "Условия заказа больше не подходят.", ba: "Заказ шарттары башҡа тура килмәй." } } })
          : route.fulfill({ json: path === "/driver/online" ? { online: false } : {} });
      }
      if (method !== "GET") changes.push(path);
      return method === "GET" ? route.fulfill({ json: [] }) : route.abort();
    });
    page.setDefaultTimeout(9000);
    await page.clock.install({ time: new Date("2026-12-12T23:00:00Z") });
    await page.goto(origin + "/taxi-drive");
    const font = page.locator('html[data-font-scale="xlarge"]');
    await font.waitFor({ state: "attached" });
    assert.equal(await font.evaluate(node => Number(getComputedStyle(node).zoom)), 1.3);
    if (constrained) {
      // Synthetic inset of about 34 rendered pixels, not a physical iPhone run.
      await page.addStyleTag({ content: ".toffer__actions { padding-bottom: calc(var(--space-sm) + 26px); }" });
    }
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const [offlineText, title, skipText, acceptText] = labels[lang];
    const offline = page.getByRole("button", { name: offlineText, exact: true });
    await offline.waitFor();
    await offline.focus();
    assert.equal(await offline.evaluate(button => button === document.activeElement), true);
    const now = await page.evaluate(() => Date.now());
    await page.clock.pauseAt(now + 100);
    offer = {
      id: 701, offer_expires_at: new Date(now + 22500).toISOString(), status: "offered",
      from_text: "Точка теста А", to_text: "Точка теста Б", distance_km: 52, eta_min: 49,
      category: "standard", payment_method: "cash", price_estimate: 2940, passenger_trips: 0, promo_discount_kop: 0,
      ...(constrained ? {
        pickup_pending: true, promo_discount_kop: 3000, passenger_price_kop: 291000,
        stops: [
          { lat: 54.72, lng: 56.06, text: "Скрытая синтетическая остановка один", done: false },
          { lat: 54.75, lng: 56.09, text: "Скрытая синтетическая остановка два", done: false },
        ],
      } : {}),
    };
    await page.clock.runFor(3200);
    const dialog = page.getByRole("dialog", { name: title, exact: true });
    await dialog.waitFor();
    const focused = () => page.locator(":focus");
    assert.equal(await focused().textContent(), title, "Focus must land on a neutral heading, not a background action");
    assert.equal(await focused().evaluate(el => el.tagName), "H1");
    for (const key of ["Enter", "Space", "Escape"]) await page.keyboard.press(key);
    await page.clock.runFor(100);
    assert.deepEqual(changes, []);
    assert.equal(await dialog.isVisible(), true);
    assert.equal(await focused().textContent(), title);

    assert.ok(await dialog.evaluate(node => node.matches(":modal")));
    assert.equal(await dialog.locator(".toffer__map").evaluate(map => map.inert), true);
    const scroll = dialog.locator(".toffer__scroll");
    const skip = dialog.getByRole("button", { name: skipText, exact: true });
    const accept = dialog.getByRole("button", { name: acceptText, exact: true });
    const assertFocus = async locator => assert.equal(await locator.evaluate(el => el === document.activeElement), true);
    const bounds = await dialog.boundingBox();
    assert.ok(bounds && Math.abs(bounds.x) < 1 && Math.abs(bounds.y) < 1 &&
      Math.abs(bounds.width - 320) < 1 && Math.abs(bounds.height - height) < 1,
      "the modal must fit the viewport at the actual font setting");
    assert.equal(await dialog.getByText("2940 ₽", { exact: true }).isVisible(), true);
    if (constrained) {
      const warningId = await accept.getAttribute("aria-describedby");
      const warning = lang === "ru" ? "Доплата за подачу ещё не рассчитана и не входит в сумму."
        : "Килеп алыу өсөн өҫтәмә хаҡ әлегә иҫәпләнмәгән һәм суммаға инмәй.";
      assert.ok(warningId);
      const firstFrame = await dialog.evaluate((node, id) => {
        const control = node.querySelector(".toffer__actions .btn-primary");
        const notice = document.getElementById(id);
        const scroll = node.querySelector(".toffer__scroll");
        const box = notice?.getBoundingClientRect();
        const button = control.getBoundingClientRect();
        return { text: notice?.textContent, visible: !!box && box.height > 0 &&
          box.top >= 0 && box.bottom <= button.top && button.bottom <= innerHeight &&
          !scroll.contains(notice) && scroll.scrollTop === 0 };
      }, warningId);
      assert.deepEqual(firstFrame, { text: warning, visible: true });
      assert.ok(await dialog.getByText(lang === "ru" ? "Остановки по пути: 2" : "Юлдағы туҡталыштар: 2", { exact: true }).isVisible());
      assert.ok(!(await dialog.innerText()).includes("Скрытая синтетическая остановка"));
    }
    for (const [key, expected] of [
      ["Shift+Tab", accept], ["Tab", scroll], ["Tab", skip], ["Tab", accept], ["Tab", scroll],
      ["Shift+Tab", accept], ["Shift+Tab", skip],
    ]) {
      await page.keyboard.press(key);
      await assertFocus(expected);
    }
    assert.deepEqual(changes, []);
    if (constrained) {
      for (const row of await dialog.locator(".route-tl__item").all()) {
        await row.scrollIntoViewIfNeeded();
        assert.ok(await row.evaluate(element => {
          const box = element.getBoundingClientRect(), port = element.closest(".toffer__scroll").getBoundingClientRect();
          return box.top >= port.top - 0.5 && box.bottom <= port.bottom + 0.5;
        }), "a full route row must stay reachable inside the modal");
      }
    }
    const presentedOffer = offer;
    const acceptingOffer = resolution !== "expiry";
    const acceptPath = "/instant/orders/701/accept";
    const declinePath = "/instant/orders/701/decline";
    const path = acceptingOffer ? acceptPath : declinePath;
    if (acceptingOffer) {
      await page.keyboard.press("Tab");
      await assertFocus(accept);
    } else {
      // Hold the next offer read while the client timer expires. The real endpoint would
      // reconcile an expired offer, not send the expired fixture again on the next poll.
      expiryPoll = new Promise(resolve => { releaseExpiryPoll = resolve; });
    }
    const waitForPost = target => page.waitForResponse(result =>
      result.url() === origin + api + target && result.request().method() === "POST");
    if (pending) {
      // A read already on the wire can return null (assignment committed) before the POST returns.
      const poll = Promise.withResolvers();
      stalePoll = poll;
      const [read] = await Promise.all([
        page.waitForRequest(req => req.url() === origin + api + "/instant/driver/offer"),
        page.clock.runFor(3100),
      ]);
      await Promise.all([
        page.waitForRequest(req => req.url() === origin + api + acceptPath),
        page.keyboard.press("Enter"),
      ]);
      poll.resolve();
      assert.deepEqual(await (await read.response()).json(), { offer: retry ? offer : null });
      await page.clock.runFor(250);
      await page.keyboard.press("Enter");
      await page.keyboard.press("Space");
      await page.clock.runFor(250);
      assert.deepEqual(changes, [acceptPath], "Repeated keys must not take the driver offline");
      assert.ok(await dialog.evaluate(node => node.matches(":modal") && node.contains(document.activeElement)));
      assert.equal(await dialog.locator("button:enabled").count(), 0);
      if (resolution === "slow-200" || expiredAccept) {
        await page.clock.fastForward(23000);
        assert.deepEqual(changes, [acceptPath], "Timer must not decline an unresolved acceptance");
      }
      const response = waitForPost(acceptPath);
      acceptGate.resolve();
      assert.equal((await response).status(), Number(resolution.split("-")[1]));
      if (expiredAccept) {
        await dialog.waitFor({ state: "detached" });
        const check = page.getByRole("button", { name: lang === "ru" ? "Проверить ещё раз" : "Ҡабат тикшерергә" });
        await check.waitFor();
        assert.deepEqual(changes, [acceptPath], "Uncertain acceptance cannot trigger an automatic decline");
        await assertFocus(page.getByRole("status").filter({ hasText: lang === "ru" ? "Пока не удалось" : "Заказдың" }));
        active = { ...presentedOffer, role: "driver", driver_id: 19, status: "accepted",
          passenger_name: "Синтетический пассажир", driver_fee_percent: 15 };
        await page.keyboard.press("Tab");
        await assertFocus(check);
        await page.keyboard.press("Enter");
      }
      if (retry) {
        const note = dialog.getByRole("status");
        await note.waitFor();
        await assertFocus(note);
        assert.ok((await note.innerText()).length > 0);
        assert.ok(await note.evaluate(el => {
          const box = el.getBoundingClientRect(), port = el.closest(".toffer__scroll").getBoundingClientRect();
          return box.top >= port.top - 1 && box.bottom <= port.bottom + 1;
        }), "Show the complete error without a manual scroll");
        await page.keyboard.press("Enter");
        assert.deepEqual(changes, [acceptPath]);
        await page.keyboard.press("Tab");
        await assertFocus(skip);
        if (path === acceptPath) {
          await page.keyboard.press("Tab");
          await assertFocus(accept);
        }
      }
    }
    // The card can close optimistically before the isolated request reaches its mock handler.
    if (!pending || retry) {
      const [response] = await Promise.all([
        waitForPost(path),
        acceptingOffer ? page.keyboard.press("Enter") : page.clock.fastForward(23000),
      ]);
      assert.equal(response.status(), resolution === "accept" ? 409 : 200);
    }
    const expectedChanges = retry ? [acceptPath, path] : [path];
    await dialog.waitFor({ state: "detached" });
    if (accepted) {
      const heading = page.getByRole("heading", { name: lang === "ru" ? "Поездка" : "Сәфәр", exact: true, level: 1 });
      const arrive = page.getByRole("button", { name: lang === "ru" ? "Я на месте" : "Мин урында", exact: true });
      await heading.waitFor();
      await arrive.waitFor();
      const focusedTag = await page.evaluate(() => document.activeElement?.tagName);
      assert.equal(await heading.evaluate(el => el === document.activeElement), true,
        "Successful acceptance must focus the trip heading; observed " + focusedTag);
      for (const key of ["Enter", "Space"]) await page.keyboard.press(key);
      assert.deepEqual(changes, expectedChanges, "Heading keys must not mark arrival or mutate the order");
      await page.keyboard.press("Tab");
      assert.ok(await page.locator(".ttrip :focus").count(), "Tab continues into the active trip");
      await arrive.focus();
      await Promise.all([
        page.waitForResponse(result => result.url() === origin + api + "/instant/orders/701" && result.ok()),
        page.clock.runFor(3600),
      ]);
      await assertFocus(arrive); // Polling must not steal focus after the driver moves it.
      await page.reload();
      await heading.waitFor();
      assert.equal(await heading.evaluate(el => el === document.activeElement), false,
        "Restoring an active trip is not a new acceptance and must not move focus");
    } else if (resolution === "accept" || resolution === "slow-409" || resolution === "slow-403" || nextOffer) {
      const lost = resolution === "slow-403"
        ? (lang === "ru" ? "Ты не на линии" : "Һин линияла түгел")
        : (lang === "ru" ? "Условия заказа больше не подходят" : "Заказ шарттары башҡа тура килмәй");
      const note = page.getByRole("status").filter({ hasText: lost });
      // Exercise the old modal's close / return-focus path before pressing Enter again.
      for (const key of ["Enter", "Space"]) await page.keyboard.press(key);
      await page.clock.runFor(250);
      assert.deepEqual(changes, expectedChanges, "Keys after the terminal rejection must not take the driver offline");
      await note.waitFor();
      await assertFocus(note);
      assert.ok(await note.evaluate(el => {
        const box = el.getBoundingClientRect();
        return box.height > 0 && box.top >= 0 && box.bottom <= innerHeight;
      }), "The rejection is fully visible in the collapsed waiting sheet");
      if (nextOffer) {
        await offline.focus();
        offer = { ...presentedOffer, id: 702, offer_expires_at: new Date(now + 30000).toISOString() };
        await page.clock.runFor(3200);
        await dialog.waitFor();
        await assertFocus(dialog.getByRole("heading", { name: title, exact: true }));
        assert.equal(await note.count(), 0, "New offer must not inherit the old error");
        offer = null;
        await page.clock.runFor(3200);
        await dialog.waitFor({ state: "detached" });
        assert.equal(await note.count(), 0, "Old error must not return when the new offer disappears");
        await assertFocus(offline); // Ordinary close still restores the original focus.
      }
      const [exit] = await Promise.all([waitForPost("/driver/online"), offline.click()]);
      assert.equal(exit.ok(), true);
      assert.deepEqual(exit.request().postDataJSON(), { online: false });
      expectedChanges.push("/driver/online");
    } else {
      await page.waitForFunction(() => document.activeElement?.classList.contains("tdw__off"));
      await assertFocus(offline);
    }
    assert.deepEqual(changes, expectedChanges);
    console.log(lang, theme, height, resolution, "focus and intended action verified");
  } finally {
    acceptGate.resolve();
    releaseExpiryPoll();
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({
    headless: true, executablePath: process.env.CHROMIUM_PATH,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      for (const resolution of ["slow-200", "slow-409", "slow-409-next", "slow-403", "slow-503", "slow-503-expired"]) await run(browser, lang, theme, resolution, 480);
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      for (const height of [750, 568, 480])
        for (const resolution of ["expiry", "accept", "accepted"]) await run(browser, lang, theme, resolution, height);
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
