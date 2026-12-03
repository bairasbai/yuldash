// Build webapp with VITE_API_BASE=/__v52_disruption_rank before running this local fixture.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__v52_disruption_rank";
const previewServer = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + previewServer.httpServer.address().port;
console.log("Feed preview", origin, "PID", process.pid, new Date().toISOString(), process.cwd());

const early = {
  id: 402, driver_id: 402, driver_name: "Ранний рейс QA", depart_at: "2030-05-20T08:00:00Z",
  from_city: "Сибай", to_city: "Акъяр", category: "regular", driver_verified: true,
  seats_total: 3, seats_left: 3, price: 450,
};
const late = { ...early, id: 401, driver_id: 401, driver_name: "Поздний рейс QA", depart_at: "2030-05-20T09:00:00Z" };

async function check(browser, lang, theme) {
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 820 } });
  let response = [early, late];
  try {
    await context.addInitScript(({ lang, theme }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-rank-session");
      localStorage.setItem("yuldash.token", "synthetic-rank-passenger");
    }, { lang, theme });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      if (url.pathname === api + "/rides") return route.fulfill({ json: response });
      if (url.pathname === api + "/me") return route.fulfill({ json: { id: 300, name: "QA", role: "passenger" } });
      if (route.request().method() !== "GET") return route.abort();
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const drivers = page.locator(".ride-card__driver-name");
    const driverNames = () => drivers.evaluateAll(cards => cards.map(card => card.firstChild?.textContent.trim()));
    await page.goto(origin + "/rides/feed");
    await drivers.last().waitFor();
    assert.deepEqual(await driverNames(), [early.driver_name, late.driver_name]);
    response = [late, early];
    await page.reload();
    await drivers.last().waitFor();
    assert.deepEqual(await driverNames(), [late.driver_name, early.driver_name]);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    console.log(lang, theme, "серверный порядок сохранён до и после обновления");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"]) for (const theme of ["light", "dark"]) await check(browser, lang, theme);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => previewServer.httpServer.close(error => error ? reject(error) : resolve()));
}
