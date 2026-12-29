// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
// Then, with Playwright available: CHROMIUM_PATH=... node tests/browser/taxi-pickup-wait-phase.mjs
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
  ru: ["Развернуть панель", "Бесплатное ожидание", "Платное ожидание", "В пути", "Ожидание", "За поездку без ожидания"],
  ba: ["Панелде йәйеү", "Бушлай көтөү", "Түләүле көтөү", "Юлда", "Көтөү", "Сәфәр өсөн (көтөүһеҙ)"],
};
const sample = {
  id: 42, role: "passenger", category: "standard", from_text: "Точка теста А", to_text: "Точка теста Б",
  price_estimate: 300, eta_min: 20, distance_km: 7, driver_name: "Тестовый водитель", driver_car: "Тестовая машина",
  driver_rating: 0, driver_phone: "", payment_method: "cash", promo_discount_kop: 0,
  waiting_started_at: "2026-12-12T23:00:00", wait_free_min: 5, wait_fee_rub_per_min: 5,
};

async function run(browser, lang, theme, scene) {
  const cold = scene !== "warm";
  const hasFee = scene !== "zero";
  const promo = scene === "promo";
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 320, height: 750 }, timezoneId: "Asia/Yekaterinburg",
  });
  const page = await context.newPage();
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  let order = {
    ...sample, status: cold ? "onboard" : "arriving", waiting_fee_kop: cold && hasFee ? 500 : 0,
    promo_discount_kop: promo ? 4000 : 0, passenger_price_kop: promo ? 26000 : 30000,
  };
  const writes = [];
  const polls = [];
  const key = "c33cdd10-6ec9-4679-8b9d-34e3dee6ea22";
  const recovery = [];
  try {
    if (scene === "cold") await context.addInitScript(k => {
      localStorage.setItem("yuldash.taxi.attempt.v1.19", k);
    }, key);
    await context.addInitScript(({ lang, theme, token }) => {
      Object.defineProperty(navigator, "geolocation", { configurable: true, value: undefined });
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-taxi-wait-phase");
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
      if (method === "GET" && path === "/config/features") return route.fulfill({ json: { taxi: true } });
      if (method === "GET" && path === "/instant/availability") return route.fulfill({ json: { enabled: true } });
      if (path === "/me/update") return route.fulfill({ json: { ok: true, language: lang } });
      if (method === "POST" && path === "/instant/orders/close-attempt/v1") {
        recovery.push(request.postDataJSON());
        return route.fulfill({ json: { status: "committed", order_id: 42 } });
      }
      if (path === "/me") return route.fulfill({ json: { id: 19, role: "passenger", verified: true } });
      if (method === "GET" && path === "/instant/orders/mine") return route.fulfill({ json: [order] });
      if (method === "GET" && path === "/instant/orders/42") {
        polls.push(order.status);
        return route.fulfill({ json: order });
      }
      if (method !== "GET") {
        writes.push(path);
        return route.abort();
      }
      return route.fulfill({ json: [] });
    });
    page.setDefaultTimeout(9000);
    await page.clock.install({ time: new Date(cold ? "2026-12-12T23:07:00Z" : "2026-12-12T23:04:50Z") });
    await page.goto(origin + "/taxi");
    await page.locator("html").evaluate(node => { node.style.fontSize = "130%"; });
    const [expand, free, paid, aboard, fixedWait, rideOnly] = labels[lang];
    const grip = page.getByRole("button", { name: expand, exact: true });
    await grip.waitFor();
    if (scene === "cold") {
      assert.deepEqual(recovery, [{ request_key: key }]);
      assert.equal(await page.evaluate(() => localStorage.getItem("yuldash.taxi.attempt.v1.19")), null);
      assert.equal(polls[0], "onboard");
    }
    await grip.press("Enter");
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    assert.equal(await page.locator(".taxi-sheet-scaffold").getAttribute("data-stop"), "full");
    const timer = page.locator(".wait-counter");
    const waitingLine = page.locator(".info-row").filter({ has: page.getByText(fixedWait, { exact: true }) });
    const rideLine = page.locator(".info-row").filter({ has: page.getByText(rideOnly, { exact: true }) });
    if (!cold) {
      assert.equal(await waitingLine.count(), 0);
      assert.match(await timer.innerText(), new RegExp(free));
      await page.clock.fastForward(90000);
      assert.match(await timer.innerText(), new RegExp(paid));
      assert.match(await timer.innerText(), /\+5 ₽/);
      order = { ...order, status: "onboard", waiting_fee_kop: 500 };
      await page.clock.fastForward(4000);
    }
    const progress = page.getByRole("progressbar");
    await page.waitForFunction(name =>
      document.querySelector(".progress-rail")?.getAttribute("aria-valuetext") === name, aboard);
    assert.equal(await progress.getAttribute("aria-valuetext"), aboard);
    if (!cold) assert.ok(polls.includes("onboard"));
    assert.equal(await timer.count(), 0, "Переданный сервером старт ожидания не включает счётчик после посадки");
    if (hasFee) {
      assert.equal(await waitingLine.count(), 1, "Фиксированное ожидание видно до чека");
      assert.equal(await waitingLine.locator(".info-row__v").innerText(), "5 ₽");
      assert.equal(await rideLine.locator(".info-row__v").innerText(), promo ? "260 ₽" : "300 ₽");
      await page.clock.fastForward(120000);
      assert.equal(await waitingLine.locator(".info-row__v").innerText(), "5 ₽");
      if (!cold) {
        // После отдельной остановки API присылает накопленное ожидание, не новое ожидание у подъезда.
        order = { ...order, waiting_fee_kop: 1500 };
        await page.clock.fastForward(4000);
        await waitingLine.getByText("15 ₽", { exact: true }).waitFor();
        assert.equal(await rideLine.locator(".info-row__v").innerText(), promo ? "260 ₽" : "300 ₽");
      }
    } else {
      assert.equal(await waitingLine.count(), 0);
      assert.equal(await rideLine.count(), 0);
    }
    assert.equal(await timer.count(), 0);
    assert.deepEqual(writes, []);
    console.log(lang, theme, scene, "passed");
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
      for (const scene of ["warm", "cold", "zero", "promo"]) await run(browser, lang, theme, scene);
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
