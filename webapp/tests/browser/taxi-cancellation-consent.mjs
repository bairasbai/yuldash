// Run from webapp: VITE_API_BASE=/__taxi_cancel_consent npm run build
// Then: CHROMIUM_PATH=... node tests/browser/taxi-cancellation-consent.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || "playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_cancel_consent";
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const COPY = {
  ru: { expand: "Развернуть панель", search: "Отменить поиск", cancel: "Отменить заказ", recheck: "Сверить условия",
    confirmPaid: "Всё равно отменить", again: "подтверди заново", changed: "Условия отмены изменились", free: "Отмена бесплатна",
    unknown: "Отмена не подтверждена", noFee: "Не получилось сверить плату",
    waiting: "Не ждать машину" },
  ba: { expand: "Панелде йәйеү", search: "Эҙләүҙе туҡтатыу", cancel: "Заказды кире алыу", recheck: "Шарттарҙы тикшерергә",
    confirmPaid: "Барыбер кире алыу", again: "яңынан раҫла", changed: "Кире алыу шарттары үҙгәрҙе", free: "Кире алыу бушлай",
    unknown: "Кире алыу раҫланманы", noFee: "Түләүҙе тикшереп булманы",
    waiting: "Машинаны көтмәҫкә" },
};
const now = new Date("2026-12-14T08:00:00Z");
const open = {
  id: 701, role: "passenger", using_online_payment: false,
  status: "accepted", driver_id: 22, driver_name: "Тест", driver_phone: "",
  from_text: "Точка теста А", to_text: "Точка теста Б", distance_km: 7, eta_min: 20,
  from_lat: 54.7, from_lng: 55.9, to_lat: 54.8, to_lng: 55.9,
  category: "standard", payment_method: "cash", price_estimate: 300, created_at: now.toISOString(),
  cancel_fee_now_kop: 0, cancel_fee_kop: 0, cancel_by: "",
  wait_free_min: 5, wait_fee_rub_per_min: 5,
  payment_methods: [], price_factors: [], waypoints: [], options: [], flags: {},
};

async function run(browser, lang, scenario) {
  const label = COPY[lang];
  const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 360, height: 780 },
    geolocation: { latitude: 54.7, longitude: 55.9 }, permissions: ["geolocation"] });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", error => pageErrors.push(String(error)));
  let latest = {
    ...open,
    ...(scenario === "search" ? { status: "searching", driver_id: null } : {}),
    ...(scenario === "queue" ? { status: "expired", driver_id: null, wait_until: new Date(+now + 600000).toISOString() } : {}),
  };
  const posted = [];
  let blockReads = false;
  let releaseFirst;
  let sawFirst;
  const pendingFirst = new Promise(resolve => { sawFirst = resolve; });
  const pausedFirst = new Promise(resolve => { releaseFirst = resolve; });
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  try {
    await context.addInitScript(({ lang, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.session", "synthetic-taxi-cancel-consent");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const method = request.method();
      if (!url.pathname.startsWith(api + "/")) return method === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: { id: 19, role: "passenger", verified: true } });
      if (path === "/config/features") return route.fulfill({ json: { taxi: true } });
      if (path === "/instant/orders/mine") return route.fulfill({ json: [latest] });
      if (path === "/instant/orders/701" && method === "GET") {
        if (scenario === "lost" && posted.length) await pausedFirst;
        return blockReads ? route.fulfill({ status: 503, json: {} }) : route.fulfill({ json: latest });
      }
      if (method === "POST" && path.startsWith("/instant/orders/701/cancel")) {
        const body = request.postDataJSON() ?? {};
        posted.push({ path, amount: body.expected_cancel_fee_kop });
        if (path !== "/instant/orders/701/cancel-confirmed" || scenario === "rollback") {
          return route.fulfill({ status: 404, json: {} });
        }
        if (posted.length === 1) {
          sawFirst();
          if (scenario === "accepted") await pausedFirst;
          if (scenario === "timeout") {
            await pausedFirst;
            return route.abort().catch(() => {}); // the client already aborted by its own deadline
          }
          if (scenario === "lost") {
            latest = { ...latest, status: "cancelled", cancel_by: "passenger", cancel_fee_kop: 0 };
            return route.abort();
          }
          latest = { ...latest, status: "arriving", driver_id: 22, cancel_fee_now_kop: 17050 };
          blockReads = scenario === "recheck";
          return route.fulfill({ status: 409, json: { detail: { code: "taxi_cancel_fee_changed", cancel_fee_now_kop: 17050 } } });
        }
        latest = { ...latest, status: "cancelled", cancel_by: "passenger", cancel_fee_kop: 17050 };
        return route.fulfill({ json: latest });
      }
      if (method === "GET") return route.fulfill({ json: [] });
      return route.abort();
    });
    page.setDefaultTimeout(8000);
    await page.clock.install({ time: now });
    await page.goto(origin + "/taxi");
    if (scenario === "queue") {
      await page.getByRole("button", { name: label.waiting, exact: true }).click();
      await page.getByRole("button", { name: label.expand, exact: true }).click();
      await page.getByRole("button", { name: /^(Отменить|Кире алыу) \(/ }).waitFor();
      assert.deepEqual(posted, [{ path: "/instant/orders/701/cancel-confirmed", amount: 0 }]);
      return;
    }
    if (scenario !== "search") await page.getByRole("button", { name: label.expand, exact: true }).click();
    await page.getByRole("button", { name: scenario === "search" ? label.search : label.cancel, exact: true }).click();
    const dialog = page.getByRole("dialog").filter({ has: page.getByRole("button", { name: label.cancel, exact: true }) });
    await dialog.getByText(label.free, { exact: true }).waitFor();
    await dialog.getByRole("button", { name: label.cancel, exact: true }).click();
    if (scenario === "accepted" || scenario === "lost" || scenario === "timeout") {
      await pendingFirst;
      const pending = page.getByRole("dialog");
      assert(await pending.locator(".sheet__dismiss").isDisabled());
      await page.keyboard.press("Escape");
      await page.mouse.click(1, 1);
      assert(await pending.isVisible(), "the sheet was dismissed before the request was resolved");
      assert.equal(posted.length, 1);
      if (scenario === "timeout") {
        await page.clock.fastForward(10500);
        await pending.getByText(label.again, { exact: false }).waitFor();
        assert.equal(posted.length, 1);
        assert(!await pending.locator(".sheet__dismiss").isDisabled());
        return;
      }
      releaseFirst();
      if (scenario === "lost") {
        await pending.waitFor({ state: "detached" });
        await page.getByText(lang === "ru" ? "Ты отменил заказ — бесплатно." : "Һин заказды кире алдың — бушлай.", { exact: true }).waitFor();
        assert.deepEqual(posted, [{ path: "/instant/orders/701/cancel-confirmed", amount: 0 }]);
        return;
      }
    }
    if (scenario === "rollback") {
      const unavailable = page.getByRole("dialog");
      await unavailable.getByText(label.unknown, { exact: false }).waitFor();
      assert(await unavailable.getByRole("button", { name: label.cancel, exact: true }).isDisabled());
      assert.deepEqual(posted, [{ path: "/instant/orders/701/cancel-confirmed", amount: 0 }]);
      return;
    }
    if (scenario === "recheck") {
      const modal = page.getByRole("dialog");
      await modal.getByText(label.noFee, { exact: false }).waitFor();
      assert(await modal.getByRole("button", { name: label.cancel, exact: true }).isDisabled());
      assert.equal(posted.length, 1);
      blockReads = false;
      await modal.getByRole("button", { name: label.recheck, exact: true }).click();
    }
    const modal = page.getByRole("dialog");
    await modal.getByText(scenario === "recheck" ? label.again : label.changed, { exact: false }).waitFor();
    const numbers = (await modal.innerText()).replace(/\s/g, "");
    assert.match(numbers, /170[,.]50/);
    assert.equal(posted.length, 1, "new amount was submitted automatically");
    await page.keyboard.press("Enter");
    assert.equal(posted.length, 1, "keyboard repeated the old confirmation on new terms");
    await modal.getByRole("button", { name: label.confirmPaid, exact: true }).click();
    await modal.waitFor({ state: "detached" });
    const receipt = page.locator(".ifinal");
    await receipt.waitFor();
    assert.match((await receipt.innerText()).replace(/\s/g, ""), /170[,.]50/);
    assert.deepEqual(posted, [
      { path: "/instant/orders/701/cancel-confirmed", amount: 0 },
      { path: "/instant/orders/701/cancel-confirmed", amount: 17050 },
    ]);
  } catch (error) {
    console.error(lang, scenario, pageErrors, (await page.locator("body").innerText()).slice(0, 650));
    throw error;
  } finally {
    releaseFirst();
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({
    headless: true, executablePath: process.env.CHROMIUM_PATH,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });
  for (const lang of ["ru", "ba"]) {
    for (const scenario of ["accepted", "search", "recheck", "rollback", "queue", "lost", "timeout"]) {
      await run(browser, lang, scenario);
      console.log(lang, scenario, "passed");
    }
  }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
