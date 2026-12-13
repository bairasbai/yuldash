// From webapp: VITE_API_BASE=/__taxi_done_guest npm run build
// With Playwright available: CHROMIUM_PATH=... node tests/browser/taxi-driver-completed-guest.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_done_guest";
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const labels = {
  ru: ["Завершить поездку", "Поездка завершена", "Заказ для другого человека", "4,9 · 48 поездок", "Чек и детали", "Вернуться на линию"],
  ba: ["Сәфәрҙе тамамлау", "Сәфәр тамамланды", "Икенсе кеше өсөн заказ", "4,9 · 48 сәфәр", "Чек һәм ентеклектәр", "Линияға ҡайтыу"],
};
const reads = {
  "/me": { id: 19, role: "driver", verified: true },
  "/taxi/application": { status: "approved" },
  "/driver/status": { online: true },
  "/taxi/pretrip": { confirmed: true },
  "/driver/debt": { pay_now_kop: 0 },
  "/instant/workday": { net_today_kop: 0, seconds_online: 120, remaining_sec: 3600, orders_today: 0 },
  "/instant/zone": { work_city: "Уфа" },
  "/instant/demand": { zones: [] },
  "/instant/driver/offer": { offer: null },
};

const money = {
  ru: ["Сумма для пассажира", "Сумма поездки", "Чистыми за поездку"],
  ba: ["Пассажир өсөн сумма", "Сәфәр хаҡы", "Сәфәрҙән таҙа килем"],
};

async function run(browser, lang, theme, forOther, hasBreakdown) {
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 320, height: 750 } });
  const page = await context.newPage();
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  const writes = [];
  let order = {
    id: 701, status: "onboard", role: "driver", category: "standard", payment_method: "cash",
    from_text: "Точка теста А", to_text: "Точка теста Б", distance_km: 7, eta_min: 20, price_estimate: 300,
    passenger_name: forOther ? "Тестовый гость" : "Тестовый пассажир", passenger_phone: "",
    for_other: forOther, passenger_rating: 4.9, passenger_trips: 48,
    driver_gross_kop: hasBreakdown ? 30000 : 0, driver_fee_kop: 4500, driver_net_kop: 25500, passenger_price_kop: 30000,
    can_rate: true, my_stars: 0, paid: false, promo_discount_kop: 0,
  };
  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-taxi-done-guest");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
      localStorage.setItem("yuldash.taxi.activeOrder", "701");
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
      if (method === "GET" && path === "/instant/orders/701") return route.fulfill({ json: order });
      if (method === "POST" && path === "/instant/presence") return route.fulfill({ json: { ok: true } });
      if (method === "GET") return route.fulfill({ json: [] });
      writes.push(path);
      if (method === "POST" && path === "/instant/orders/701/done") {
        order = { ...order, status: "done", price_final: 300 };
        return route.fulfill({ json: order });
      }
      return route.abort();
    });
    page.setDefaultTimeout(9000);
    await page.goto(origin + "/taxi-drive");
    await page.locator("html").evaluate(node => { node.style.fontSize = "130%"; });
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const [finish, completed, other, direct, receipt, back] = labels[lang];
    await page.getByRole("button", { name: finish, exact: true }).click();
    await page.getByRole("heading", { name: completed, exact: true }).waitFor();
    const who = page.locator(".tdc-rate__who");
    assert.equal(await who.locator("strong").innerText(), order.passenger_name);
    assert.equal(await who.locator("small").innerText(), forOther ? other : direct);
    const [riderAmount, totalLabel, netLabel] = money[lang];
    assert.equal(await page.locator(".tdc-hero__amount").innerText(), hasBreakdown ? "255 ₽" : "300 ₽");
    assert.equal(await page.locator(".tdc-hero__label").innerText(), hasBreakdown ? netLabel : totalLabel);
    const cells = page.locator(".tdc-money__cell");
    assert.equal(await cells.nth(0).locator("small").innerText(), riderAmount);
    assert.equal(await cells.nth(0).locator("strong").innerText(), "300 ₽");
    assert.equal(await cells.nth(1).locator("strong").innerText(), hasBreakdown ? "45 ₽" : "—");
    assert.equal(await cells.evaluateAll(items => items.every(el => el.scrollWidth <= el.clientWidth + 1)), true);
    assert.equal(await page.getByRole("button", { name: back, exact: true }).isEnabled(), true);
    assert.equal(await page.getByRole("button", { name: new RegExp(receipt) }).isEnabled(), true);
    await who.scrollIntoViewIfNeeded();
    assert.equal(await who.evaluate(el => el.scrollWidth <= el.clientWidth + 1), true);
    assert.deepEqual(writes, ["/instant/orders/701/done"]);
    console.log(lang, theme, forOther ? "guest" : "direct", hasBreakdown ? "net+fee" : "fare only", "completed card passed");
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
      for (const other of [false, true])
        for (const hasBreakdown of [true, false]) await run(browser, lang, theme, other, hasBreakdown);
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
