// Build with VITE_API_BASE=/__v52_offer npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const api = "/__v52_offer";
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const versions = ["a".repeat(32), "b".repeat(32)];
const staleMessage = {
  ru: "Условия изменились. Проверь их и подтверди снова.",
  ba: "Шарттар үҙгәрҙе. Уларҙы тикшер ҙә яңынан раҫла.",
};

async function run(browser, role, lang, theme, newPrice) {
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 } });
  const driver = role === "driver";
  const cardPath = driver ? "/responses/mine" : "/requests/9/responses";
  const postPath = "/responses/7/accept";
  const requests = [];
  const sent = [];
  const label = price => driver
    ? (lang === "ru" ? "Согласиться на " + price + " ₽" : price + " һ менән килешеү")
    : (lang === "ru" ? "Поехать с ним" : "Уның менән барырға");
  try {
    await context.addInitScript(({ lang, theme }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-offer-consent");
      localStorage.setItem("yuldash.token", "synthetic-user");
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      const path = url.pathname.slice(api.length);
      if (path === "/me") return route.fulfill({ json: { id: 19, role, verified: true } });
      if (path === cardPath) {
        requests.push("GET");
        const newer = sent.length > 0;
        return route.fulfill({ json: [{
          id: 7, request_id: 9, driver_id: 42, driver_name: "Тест", status: "offered", price: 450,
          current_price: newer ? newPrice : 450, last_offer_by: driver ? "passenger" : "driver",
          can_accept: true, can_counter: true, bargain_rounds: newer ? 3 : 1,
          offer_version: versions[Number(newer)],
        }] });
      }
      if (path === postPath && request.method() === "POST") {
        requests.push("POST");
        sent.push(request.postDataJSON());
        if (sent.length === 1) return route.fulfill({ status: 409, json: { detail: {
          ...staleMessage, code: "response_terms_changed",
        } } });
        return route.fulfill({ json: { booking_id: 81 } });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    await page.goto(origin + (driver ? "/my-responses" : "/requests/9/responses"));
    const main = page.getByRole("main");
    const button = price => main.getByRole("button", { name: label(price), exact: true });
    await button(450).click();
    await main.getByText(staleMessage[lang], { exact: true }).waitFor();
    await button(newPrice).waitFor();
    assert.deepEqual(requests, ["GET", "POST", "GET"]);
    assert.deepEqual(sent, [{ offer_version: versions[0] }]);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    await button(newPrice).click();
    await page.waitForURL("**/trip/81");
    assert.deepEqual(sent, versions.map(offer_version => ({ offer_version })));
    assert.deepEqual(requests, ["GET", "POST", "GET", "POST"]);
    console.log(role, lang, theme, "450 →", newPrice, "прошёл");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const role of ["passenger", "driver"])
    for (const lang of ["ru", "ba"])
      for (const theme of ["light", "dark"])
        for (const price of [450, 500]) await run(browser, role, lang, theme, price);
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
