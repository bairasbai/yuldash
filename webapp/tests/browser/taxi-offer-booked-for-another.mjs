// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
// Then, with Playwright available: CHROMIUM_PATH=... node tests/browser/taxi-offer-booked-for-another.mjs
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
  ru: ["Входящий заказ", "Принять", "Заказ для другого человека", "48 завершённых поездок", "Рейтинг пассажира"],
  ba: ["Яңы заказ", "Ҡабул итеү", "Икенсе кеше өсөн заказ", "48 тамамланған сәфәр", "Пассажир рейтингы"],
};
const reads = {
  "/me": { id: 19, role: "driver", verified: true },
  "/instant/driver/assignment": { order_id: null },
  "/taxi/application": {
    id: 1, status: "approved", docs_expired: false, osago_photo_required: false,
    osago_url: null, created_at: "2026-01-01", inn: "", permit_number: "", birth_date: "1990-01-01",
    license_since_year: 2010, osago_until: null, permit_until: null, inspection_until: null,
  },
  "/driver/status": { online: true, verified: true, docs_status: "verified" },
  "/taxi/pretrip": { confirmed: true },
  "/driver/debt": { pay_now_kop: 0 },
  "/instant/workday": { net_today_kop: 0, seconds_online: 120, remaining_sec: 3600, orders_today: 0 },
  "/instant/zone": { work_city: "Уфа" },
  "/instant/demand": { zones: [] },
};

async function run(browser, lang, theme, other, gps = false) {
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 320, height: 750 } });
  const writes = [];
  const positions = [];
  const page = await context.newPage();
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-taxi-booked-for-another");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token });
    if (gps) await context.addInitScript(() => {
      Object.defineProperty(navigator, "geolocation", { value: {
        watchPosition(ok, fail) {
          window.fix = age => ok({ timestamp: Date.now() - age, coords: { latitude: 53, longitude: 58 } });
          window.lost = () => fail({ code: 2 });
          window.fix(0);
          return 1;
        },
        clearWatch() {},
        getCurrentPosition(ok) {
          ok({ timestamp: Date.now() - 70000, coords: { latitude: 54, longitude: 59 } });
        },
      } });
    });
    const instant = new Date("2026-12-13T01:31:00Z");
    const offer = {
      id: 701, offer_expires_at: new Date(+instant + (gps ? 100000 : 22500)).toISOString(), status: "searching",
      from_text: "Точка теста А", to_text: "Точка теста Б", distance_km: 7, eta_min: 20,
      category: "standard", payment_method: "cash", price_estimate: 300, for_other: other,
      passenger_rating: 4.9, passenger_trips: 48, passenger_name: "", passenger_phone: "",
      promo_discount_kop: 0,
    };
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
      if (method === "POST" && path === "/instant/presence") {
        positions.push(request.postDataJSON().lat);
        return route.fulfill({ json: { ok: true } });
      }
      if (gps && method === "POST" && path === "/instant/orders/701/accept") {
        writes.push(path);
        return route.fulfill({ status: 503, json: { detail: { code: "pickup_position_unavailable" } } });
      }
      if (method === "GET") return route.fulfill({ json: [] });
      writes.push(path);
      return route.abort();
    });
    page.setDefaultTimeout(9000);
    await page.clock.install({ time: instant });
    await page.goto(origin + "/taxi-drive");
    await page.locator("html").evaluate(node => { node.style.fontSize = "130%"; });
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const [title, acceptLabel, otherLabel, tripsLabel, starLabel] = labels[lang];
    const dialog = page.getByRole("dialog", { name: title, exact: true });
    const trust = dialog.locator(".toffer-trust");
    const headline = await trust.locator("strong").innerText();
    assert.equal(headline, other ? otherLabel : "Пассажир ★ 4,9");
    assert.equal(await trust.getByText(tripsLabel, { exact: true }).count(), other ? 0 : 1);
    assert.equal(await trust.getByLabel(starLabel, { exact: true }).count(), other ? 0 : 1);
    assert.equal(await dialog.getByRole("button", { name: acceptLabel, exact: true }).isEnabled(), true);
    await trust.scrollIntoViewIfNeeded();
    assert.equal(await trust.evaluate(el => el.scrollWidth <= el.clientWidth + 1), true);
    assert.deepEqual(writes, []);
    if (gps) {
      assert.deepEqual(positions, [53]);
      await page.evaluate(() => { window.lost(); window.fix(70000); });
      await page.clock.fastForward(31000);
      const accept = dialog.getByRole("button", { name: acceptLabel, exact: true });
      await accept.click();
      await dialog.getByText(lang === "ru" ? /Обнови геопозицию/ : /Урыныңды яңырт/).waitFor();
      assert.equal(await accept.isEnabled(), true);
      assert.deepEqual(writes, ["/instant/orders/701/accept"]);
      assert.deepEqual(positions, [53]);
      const restored = page.waitForResponse(r => r.url().endsWith("/instant/presence"));
      await page.evaluate(() => window.fix(0));
      await restored;
      assert.deepEqual(positions, [53, 53]);
      console.log(lang, theme, "GPS loss, stale fix, retry and recovery passed");
      return;
    }
    console.log(lang, theme, other ? "booked for another" : "direct passenger", "passed");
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
    for (const theme of ["light", "dark"]) {
      for (const other of [false, true]) await run(browser, lang, theme, other);
      await run(browser, lang, theme, false, true);
    }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
