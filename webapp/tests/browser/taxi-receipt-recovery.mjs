// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
// With Playwright available: node tests/browser/taxi-receipt-recovery.mjs [missing|pending|network]
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_wait_phase";
const orderId = 901;
const fixture = {
  order_id: orderId, from_text: "Пункт А", to_text: "Пункт Б", done_at: "2026-12-28T10:00:00Z",
  distance_km: 4, paid: true, payment_method: "cash", driver_name: "Тестовый водитель",
  driver_verified: true, promo_discount_kop: 0, waiting_fee_kop: 0, can_rate: false,
};
const valid = { amount: 350, amount_kop: 35050, price_kop: 35050 };
const cases = {
  missing: { status: 200, json: {} },
  pending: { status: 409, json: {} },
  network: { status: 503, json: {} },
};
const labels = {
  ru: { retry: "Повторить", pending: "Чек ещё не готов", share: "Поделиться чеком" },
  ba: { retry: "Ҡабатларға", pending: "Чек әҙер түгел", share: "Чек менән бүлешеү" },
};

async function verify(browser, origin, role, lang, theme, scenario) {
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 360, height: 740 } });
  const page = await context.newPage();
  const text = labels[lang];
  const token = "e30." + Buffer.from('{"sub":"19"}').toString("base64url") + ".fixture";
  let receiptReads = 0;
  let explicitZero = false;
  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-receipt-recovery");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return request.method() === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") {
        return route.fulfill({ json: { id: 19, role, verified: true } });
      }
      if (request.method() !== "GET") return route.abort();
      if (path !== `/instant/orders/${orderId}/receipt`) return route.fulfill({ json: [] });
      receiptReads++;
      if (explicitZero) {
        return route.fulfill({ json: { ...fixture, role, amount: 0, amount_kop: 0, price_kop: 0 } });
      }
      if (receiptReads > 1) return route.fulfill({ json: { ...fixture, role, ...valid } });
      const first = cases[scenario];
      return route.fulfill(first.status === 200 ? { json: { ...fixture, role } } : first);
    });
    page.setDefaultTimeout(7500);
    await page.goto(`${origin}/taxi-receipt/${orderId}`);
    const retry = page.locator(".alist").getByRole("button", { name: text.retry, exact: true });
    const amount = page.locator(".rcpt__amount");
    const share = page.getByRole("button", { name: text.share, exact: true });
    try {
      await retry.waitFor({ timeout: 4500 });
    } catch (error) {
      throw new Error(`${role} ${lang} ${theme} ${scenario}: no retry, amount=${JSON.stringify(await amount.allTextContents())}`, { cause: error });
    }
    if (scenario === "pending") await page.getByText(text.pending, { exact: true }).waitFor();
    assert.deepEqual(await amount.allTextContents(), [], "an unavailable total must not be displayed");
    assert.equal(await share.isDisabled(), true, "an unavailable receipt must not be shareable");
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    await retry.click();
    await amount.filter({ hasText: /^350,50 ₽$/ }).waitFor();
    assert.equal(await share.isEnabled(), true);
    assert.equal(receiptReads, 2, "retry must perform one fresh GET");
    if (scenario === "missing") {
      explicitZero = true;
      await page.reload();
      await amount.filter({ hasText: /^0 ₽$/ }).waitFor();
      assert.equal(await share.isEnabled(), true, "a valid zero-price receipt is available");
    }
    console.log(role, lang, theme, scenario, "passed");
  } finally {
    await context.close();
  }
}

const requested = process.argv[2];
assert.ok(!requested || Object.hasOwn(cases, requested), "unknown receipt scenario");
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
let browser;
try {
  browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || undefined,
    headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });
  for (const scenario of requested ? [requested] : Object.keys(cases)) {
    for (const role of ["passenger", "driver"]) {
      for (const lang of ["ru", "ba"]) {
        for (const theme of ["light", "dark"]) await verify(browser, origin, role, lang, theme, scenario);
      }
    }
  }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
