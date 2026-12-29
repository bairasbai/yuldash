// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
// Then, with Playwright available: CHROMIUM_PATH=... node tests/browser/taxi-wait-cap-display.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_wait_phase";
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const words = {
  ru: { expand: "Развернуть панель", free: /^Бесплатное ожидание/, fee: "Платное ожидание · +7 ₽/мин", neutral: "Ожидание" },
  ba: { expand: "Панелде йәйеү", free: /^Бушлай көтөү/, fee: "Түләүле көтөү · +7 ₽/мин", neutral: "Көтөү" },
};
const active = {
  id: 42, driver_id: 19, status: "arriving", category: "standard", from_text: "Точка теста А", to_text: "Точка теста Б",
  price_estimate: 300, passenger_price_kop: 30000, eta_min: 20, distance_km: 7,
  driver_name: "Тестовый водитель", driver_car: "", driver_phone: "", passenger_name: "Тестовый пассажир",
  passenger_phone: "", payment_method: "cash", promo_discount_kop: 0, waiting_fee_kop: 0,
  waiting_started_at: "2026-12-13T00:00:00", wait_free_min: 3, wait_fee_rub_per_min: 7,
};
const driverReads = {
  "/instant/driver/assignment": { order_id: 42 },
  "/taxi/application": {
    id: 1, status: "approved", docs_expired: false, osago_photo_required: false,
    osago_url: null, created_at: "2026-01-01", inn: "", permit_number: "", birth_date: "1990-01-01",
    license_since_year: 2010, osago_until: null, permit_until: null, inspection_until: null,
  },
  "/driver/status": { online: true },
  "/driver/debt": { pay_now_kop: 0 },
  "/taxi/pretrip": { confirmed: true },
  "/instant/workday": { net_today_kop: 0, orders_today: 0, seconds_online: 1, remaining_sec: 3600 },
  "/instant/zone": { work_city: "Уфа" },
  "/instant/demand": { zones: [] },
  "/instant/driver/offer": { offer: null },
};

async function run(browser, role, lang, theme) {
  const driver = role === "driver";
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 320, height: 750 }, timezoneId: "Asia/Yekaterinburg",
  });
  const page = await context.newPage();
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  let order = { ...active, role };
  const writes = [];
  try {
    await context.addInitScript(({ lang, theme, token, driver }) => {
      Object.defineProperty(navigator, "geolocation", { configurable: true, value: undefined });
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-taxi-wait-cap");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
      if (driver) localStorage.setItem("yuldash.taxi.activeOrder", "42");
    }, { lang, theme, token, driver });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const method = request.method();
      if (!url.pathname.startsWith(api + "/")) return method === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (method === "GET" && path === "/config/features") return route.fulfill({ json: { taxi: true } });
      if (method === "GET" && path === "/instant/availability") return route.fulfill({ json: { enabled: true } });
      if (path === "/me/update") return route.fulfill({ json: { ok: true, language: lang } });
      if (path === "/me") return route.fulfill({ json: { id: 19, role, verified: true } });
      if (method === "GET" && path === "/instant/orders/mine") return route.fulfill({ json: [order] });
      if (method === "GET" && path === "/instant/orders/42") return route.fulfill({ json: order });
      if (method === "GET" && Object.hasOwn(driverReads, path)) return route.fulfill({ json: driverReads[path] });
      if (method === "POST" && path === "/instant/presence") return route.fulfill({ json: { ok: true } });
      if (method !== "GET") { writes.push(path); return route.abort(); }
      return route.fulfill({ json: [] });
    });
    page.setDefaultTimeout(9000);
    await page.clock.install({ time: new Date("2026-12-13T00:02:48Z") });
    await page.goto(origin + (driver ? "/taxi-drive" : "/taxi"));
    await page.locator("html").evaluate(node => { node.style.fontSize = "130%"; });
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const label = words[lang];
    if (!driver) await page.getByRole("button", { name: label.expand, exact: true }).press("Enter");
    const wait = page.locator(driver ? ".ttrip-wait__row strong" : ".wait-counter__row b");
    assert.match(await wait.innerText(), label.free);

    await page.clock.fastForward(2593000); // Just past 46:00; old local arithmetic shows 301 ₽.
    assert.equal(await wait.innerText(), label.fee);
    await page.clock.fastForward(60000);
    assert.equal(await wait.innerText(), label.fee);

    order = { ...order, wait_fee_rub_per_min: 0 };
    await page.clock.fastForward(4000);
    await wait.getByText(label.neutral, { exact: true }).or(wait.filter({ hasText: new RegExp("^" + label.neutral + "$") })).waitFor();
    assert.equal(await wait.innerText(), label.neutral);
    assert.deepEqual(writes, []);
    console.log(role, lang, theme, "free countdown, honest rate and no guessed amount passed");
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
  for (const role of ["passenger", "driver"])
    for (const lang of ["ru", "ba"])
      for (const theme of ["light", "dark"]) await run(browser, role, lang, theme);
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
