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
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const writes = [];
  try {
    await ctx.addInitScript(({ lang, theme, token }) => {
      Object.defineProperty(navigator, "geolocation", { configurable: true, value: undefined });
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-passenger-quote");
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
      if (path === "/config/features") return route.fulfill({ json: { taxi: true } });
      if (path === "/me/update") return route.fulfill({ json: { ok: true, language: lang } });
      if (path === "/me") return route.fulfill({ json: { id: 19, role: "passenger", verified: true } });
      if (path === "/instant/availability") return route.fulfill({ json: { enabled: true } });
      if (path === "/instant/nearby-drivers") return route.fulfill({ json: { drivers: [] } });
      if (path === "/places/recent") return route.fulfill({ json: [
        { address: "Тест А", lat: 52.61, lng: 58.31 }, { address: "Тест Б", lat: 52.72, lng: 58.33 },
      ] });
      if (path === "/instant/estimate" && req.method() === "POST") {
        const { category } = req.postDataJSON();
        return route.fulfill({ json: {
          price: 420, price_locked_sec: 180, ride_price: 300, distance_km: 12, eta_min: 18,
          pickup_enroute: true, pickup_fee: 70, pickup_full_fee: 100, weather_fee: 50,
          pickup_wait_hint: { ru: "Проверка прогноза", ba: "Фаразды тикшереү" },
          options: [{ category, price: 420, open: true, pickup_eta_min: 3 }],
          price_factors: [], available_options: [],
        } });
      }
      if (req.method() !== "GET") { writes.push(path); return route.abort(); }
      return route.fulfill({ json: [] });
    });
    page.setDefaultTimeout(15000);
    await page.clock.install({ time: new Date(now) });
    await page.goto(origin + "/taxi");
    for (const address of ["Тест А", "Тест Б"]) {
      await page.locator(".taxi-route__input").first().focus();
      await page.getByText(address, { exact: true }).first().click();
    }
    const button = page.getByRole("button", { name: /до.*420|420.*тиклем/ });
    await button.waitFor();
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const breakdown = await page.locator(".taxi-pickup").filter({ hasText: /300.*70.*50/ }).first().innerText();
    assert.ok(breakdown.includes(ru ? "зимняя дорога" : "ҡышҡы юл"));
    assert.doesNotMatch(await page.locator("body").innerText(), /не вырастет|артмай|вдвое|ике тапҡыр/i);
    const hint = page.getByText(ru ? "Проверка прогноза" : "Фаразды тикшереү");
    await hint.waitFor();
    await page.clock.fastForward(125000);
    await hint.waitFor({ state: "hidden" });
    assert.deepEqual(writes, []);
    assert.deepEqual(errors, []);
    console.log(lang, theme, "approximate quote, breakdown and forecast expiry passed");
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
