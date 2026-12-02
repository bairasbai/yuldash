// Build with VITE_API_BASE=/__rs01_api npm run build, then run this script from webapp.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const api = "/__rs01_api";
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const offer = {
  id: 7, driver_id: 42, driver_name: "Тест", price: 450, current_price: 450,
  status: "offered", last_offer_by: "driver", can_accept: true, can_counter: true, bargain_rounds: 1,
};
const copy = {
  ru: { decline: "Отказаться", declined: "Торг закрыт: по цене не сошлись", error: "Не получилось отказаться." },
  ba: { decline: "Баш тартыу", declined: "Һатыулашыу ябыҡ: хаҡ буйынса килешмәнек", error: "Баш тартып булманы." },
};

async function run(browser, lang, theme, committed) {
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 } });
  const labels = copy[lang];
  const calls = [];
  let declined = false;
  try {
    await context.addInitScript(({ lang, theme }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-decline-session");
      localStorage.setItem("yuldash.token", "synthetic-decline-user");
      localStorage.setItem("yuldash.refresh", "synthetic-decline-refresh");
    }, { lang, theme });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      const path = url.pathname.slice(api.length);
      if (path === "/me") return route.fulfill({ json: { id: 19, role: "passenger", verified: true } });
      if (path === "/requests/9/responses" && request.method() === "GET") {
        calls.push("GET");
        return route.fulfill({ json: [
          declined ? { ...offer, status: "declined", can_accept: false, can_counter: false } : offer,
          { ...offer, id: 8, status: "declined", can_accept: false, can_counter: false },
        ] });
      }
      if (path === "/responses/7/decline" && request.method() === "POST") {
        calls.push("POST");
        declined = committed;
        return route.abort("failed");
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(origin + "/requests/9/responses");
    const main = page.getByRole("main");
    const button = main.getByRole("button", { name: labels.decline, exact: true });
    await button.waitFor();
    assert.deepEqual(await page.locator("html").evaluate(el => [el.lang, el.dataset.theme]), [lang, theme]);
    const readBack = page.waitForResponse(res => new URL(res.url()).pathname === api + "/requests/9/responses");
    await button.click();
    await readBack;
    if (committed) {
      await main.getByText(labels.declined, { exact: true }).nth(1).waitFor();
      assert.equal(await main.getByText(labels.error, { exact: true }).count(), 0);
      assert.equal(await button.count(), 0);
    } else {
      await main.getByText(labels.error, { exact: true }).waitFor();
      await button.waitFor();
    }
    assert.deepEqual(calls, ["GET", "POST", "GET"]);
    assert.deepEqual(errors, []);
    console.log(lang, theme, committed ? "committed" : "unchanged", calls.join(" "));
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"]) {
    for (const theme of ["light", "dark"]) {
      for (const committed of [true, false]) await run(browser, lang, theme, committed);
    }
  }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
