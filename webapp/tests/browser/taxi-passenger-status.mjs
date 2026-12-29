// Build with VITE_API_BASE=/__taxi_wait_phase. Local synthetic passenger only.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { preview } from "vite";
const { chromium } = createRequire(import.meta.url)("playwright");
const server = await preview({ configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const api = "/__taxi_wait_phase";
const now = Date.parse("2026-12-12T12:00:00Z");
async function run(browser, lang, theme) {
  const ru = lang === "ru";
  const ctx = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 360, height: 740 } });
  const page = await ctx.newPage();
  const writes = [];
  let offline = false;
  let order = {
    id: 42, role: "passenger", status: "searching", category: "standard", created_at: new Date(now).toISOString(),
    from_text: "Тест А", to_text: "Тест Б", price_estimate: 300, distance_km: 7, eta_min: 20,
    payment_method: "cash", cancel_fee_kop: 0, promo_discount_kop: 0, driver_name: "", driver_phone: "",
  };
  try {
    await ctx.addInitScript(({ lang, theme, token }) => {
      Object.defineProperty(navigator, "geolocation", { configurable: true, value: undefined });
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-passenger-status");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token: "e30." + Buffer.from('{"sub":"19"}').toString("base64url") + ".fixture" });
    await ctx.routeWebSocket("**/*", socket => socket.close());
    await ctx.route("**/*", async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return req.method() === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me/update") return route.fulfill({ json: { ok: true, language: lang } });
      if (path === "/me") return route.fulfill({ json: { id: 19, role: "passenger", verified: true } });
      if (req.method() !== "GET") {
        writes.push(path);
        if (req.method() === "POST" && path === "/instant/orders/42/wait") {
          const wait_until = new Date(await page.evaluate(() => Date.now()) + 60000).toISOString();
          offline = true;
          return route.fulfill({ json: { ok: true, wait_until, wait_minutes: 1, order: { ...order, wait_until } } });
        }
        return route.abort();
      }
      if (offline && path === "/instant/orders/42") return route.fulfill({ status: 503, json: {} });
      if (path === "/instant/orders/mine") return route.fulfill({ json: [order] });
      if (path === "/instant/orders/42") return route.fulfill({ json: order });
      return route.fulfill({ json: [] });
    });
    page.setDefaultTimeout(12000);
    await page.clock.install({ time: new Date(now) });
    await page.goto(origin + "/taxi");
    const visible = text => page.getByText(text, { exact: true }).first().waitFor();
    await visible(ru ? "Подбираем водителя" : "Йөрөтөүсе эҙләйбеҙ");
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    await page.clock.fastForward(65000);
    await visible(ru ? "Подбираем водителя" : "Йөрөтөүсе эҙләйбеҙ");
    order = { ...order, status: "cancelled", cancel_by: "system", cancel_reason: "stuck_timeout" };
    await page.clock.fastForward(6000);
    await visible(ru ? "Заказ закрыт автоматически." : "Заказ автоматик ябылды.");
    order = { ...order, status: "expired", wait_until: new Date(await page.evaluate(() => Date.now()) + 60000).toISOString() };
    await page.goto(origin + "/my-taxi");
    await visible(ru ? "Ожидание машины" : "Машина көтөү");
    await page.clock.fastForward(65000);
    await visible(ru ? "Поиск завершён" : "Эҙләү тамамланды");
    assert.deepEqual(writes, []);
    order = { ...order, status: "searching", wait_until: null, cancel_by: "", cancel_reason: "" };
    await page.goto(origin + "/taxi");
    await visible(ru ? "Подбираем водителя" : "Йөрөтөүсе эҙләйбеҙ");
    order = { ...order, status: "expired", cancel_by: "system", cancel_reason: "stuck_timeout" };
    await page.clock.fastForward(6000);
    const ended = ru ? "Поиск завершён" : "Эҙләү тамамланды";
    await visible(ended);
    const ack = ru ? "Ожидание подтверждено." : "Көтөү раҫланды.";
    const failure = page.waitForResponse(r => r.url().endsWith("/instant/orders/42") && r.status() === 503);
    await page.getByRole("button", { name: ru ? "Подождать машину" : "Машинаны көтөү", exact: true }).click();
    await failure;
    await visible(ack);
    await visible(ru ? "Ищем машину дальше" : "Машинаны эҙләүҙе дауам итәбеҙ");
    assert.equal(await page.getByText(ended, { exact: true }).count(), 0);
    await page.clock.fastForward(65000);
    await visible(ended);
    assert.equal(await page.getByText(ack, { exact: true }).count(), 0);
    assert.deepEqual(writes, ["/instant/orders/42/wait"]);
    console.log(lang, theme, "search, system cancellation and queue expiry passed");
  } finally { await ctx.close(); }
}
let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] });
  for (const lang of ["ru", "ba"]) for (const theme of ["light", "dark"]) await run(browser, lang, theme);
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
