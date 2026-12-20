// From webapp: VITE_API_BASE=/__taxi_offer_keyboard npm run build
// Then, with Playwright available: CHROMIUM_PATH=... node tests/browser/taxi-offer-keyboard.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_offer_keyboard";
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const labels = {
  ru: ["Уйти с линии", "Входящий заказ", "Пропустить", "Принять"],
  ba: ["Линиянан сығыу", "Яңы заказ", "Үткәреп ебәреү", "Ҡабул итеү"],
};
const reads = {
  "/me": { id: 19, role: "driver", verified: true, created_at: "2026-01-01T00:00:00Z" },
  "/taxi/application": { status: "approved" },
  "/driver/status": { online: true },
  "/taxi/pretrip": { confirmed: true },
  "/driver/debt": { pay_now_kop: 0 },
  "/instant/workday": { net_today_kop: 0, seconds_online: 120, remaining_sec: 3600, orders_today: 0 },
  "/instant/zone": { work_city: "Уфа" },
  "/instant/demand": { zones: [] },
};

async function run(browser, lang, theme, resolution) {
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 320, height: 750 } });
  const changes = [];
  let offer = null;
  const page = await context.newPage();
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-taxi-keyboard");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const method = request.method();
      if (!url.pathname.startsWith(api + "/")) return method === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: reads["/me"] });
      if (method === "GET" && Object.hasOwn(reads, path)) return route.fulfill({ json: reads[path] });
      if (method === "GET" && path === "/instant/driver/offer") return route.fulfill({ json: { offer } });
      if (method === "POST" && path === "/instant/presence") return route.fulfill({ json: { ok: true } });
      if (method === "POST" && (/^\/instant\/orders\/701\/(accept|decline)$/.test(path) || path === "/driver/online")) {
        changes.push(path);
        offer = null;
        return path.endsWith("/accept")
          ? route.fulfill({ status: 409, json: { detail: "Fixture: another driver took it" } })
          : route.fulfill({ json: path === "/driver/online" ? { online: false } : {} });
      }
      return method === "GET" ? route.fulfill({ json: [] }) : route.abort();
    });
    page.setDefaultTimeout(9000);
    await page.clock.install({ time: new Date("2026-12-12T23:00:00Z") });
    await page.goto(origin + "/taxi-drive");
    await page.locator("html").evaluate(node => { node.style.fontSize = "130%"; });
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const [offlineText, title, skipText, acceptText] = labels[lang];
    const offline = page.getByRole("button", { name: offlineText, exact: true });
    await offline.waitFor();
    await offline.focus();
    assert.equal(await offline.evaluate(button => button === document.activeElement), true);
    const now = await page.evaluate(() => Date.now());
    await page.clock.pauseAt(now + 100);
    offer = {
      id: 701, offer_expires_at: new Date(now + 22500).toISOString(), status: "searching",
      from_text: "Точка теста А", to_text: "Точка теста Б", distance_km: 52, eta_min: 49,
      category: "standard", payment_method: "cash", price_estimate: 2940, passenger_trips: 0, promo_discount_kop: 0,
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

    assert.equal(await dialog.locator(".toffer__map").evaluate(map => map.inert), true);
    const scroll = dialog.locator(".toffer__scroll");
    const skip = dialog.getByRole("button", { name: skipText, exact: true });
    const accept = dialog.getByRole("button", { name: acceptText, exact: true });
    const assertFocus = async locator => assert.equal(await locator.evaluate(el => el === document.activeElement), true);
    const bounds = await dialog.boundingBox();
    assert.deepEqual(bounds, { x: 0, y: 0, width: 320, height: 750 });
    assert.equal(await dialog.getByText("2940 ₽", { exact: true }).isVisible(), true);
    for (const [key, expected] of [
      ["Shift+Tab", accept], ["Tab", scroll], ["Tab", skip], ["Tab", accept], ["Tab", scroll],
      ["Shift+Tab", accept], ["Shift+Tab", skip],
    ]) {
      await page.keyboard.press(key);
      await assertFocus(expected);
    }
    assert.deepEqual(changes, []);
    if (resolution === "accept") {
      await page.keyboard.press("Tab");
      await assertFocus(accept);
      await page.keyboard.press("Enter");
    } else {
      // Jump past the mock deadline without a real 22-second wait.
      await page.clock.fastForward(23000);
    }
    await dialog.waitFor({ state: "detached" });
    const path = "/instant/orders/701/" + (resolution === "accept" ? "accept" : "decline");
    await page.waitForFunction(() => document.activeElement?.classList.contains("tdw__off"));
    assert.deepEqual(changes, [path]);
    await assertFocus(offline);
    console.log(lang, theme, resolution, "focus and intended action verified");
  } finally {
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
      for (const resolution of ["expiry", "accept"]) await run(browser, lang, theme, resolution);
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
