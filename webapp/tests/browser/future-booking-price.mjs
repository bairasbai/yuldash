// Build with VITE_API_BASE=/__v52_pricing npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
console.log("Booking price preview", origin, "PID", process.pid);

async function verify(browser, lang, theme, enabled) {
  const ru = lang === "ru";
  const ride = {
    id: 84, driver_id: 19, status: "active", category: "regular", from_city: "Сибай", to_city: "Уфа",
    depart_at: "2030-04-10T12:00:00+05:00", seats_total: 3, seats_left: 2, seats_booked: 1,
    terms_version: 7, price: 500, driver_name: "Тест", driver_rating: 5, driver_verified: true,
    can_edit_stop_timetable: false, can_price_new_bookings_only: enabled,
    can_reschedule: enabled,
  };
  const posted = [];
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 },
  });
  try {
    await context.addInitScript(({ lang, theme }) => {
      const token = "e30." + btoa(JSON.stringify({ sub: "19" })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-price-editor");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith("/__v52_pricing/")) return route.continue();
      const path = url.pathname.slice("/__v52_pricing".length);
      if (path === "/me" || path === "/me/update") return route.fulfill({
        json: { id: 19, role: "driver", verified: true, created_at: "2026-10-01T08:00:00" },
      });
      if (path === "/driver/rides") return route.fulfill({ json: [ride] });
      if (path === "/driver/status") return route.fulfill({ json: { docs_status: "approved", online: true } });
      if (path === "/driver/pay-settings") return route.fulfill({ json: { methods: ["cash"], updated_at: null } });
      if (path === "/driver/bank-recipient") return route.fulfill({ status: 404, json: { detail: "Fixture" } });
      if (path === "/rides/84/edit" && request.method() === "POST") {
        posted.push(request.postDataJSON());
        if (!enabled) return route.fulfill({
          status: 409,
          json: { detail: { code: "price_up_with_bookings", ru: "Цена по защищённой брони.", ba: "Раҫланған бронь хаҡы." } },
        });
        ride.price = 630;
        ride.terms_version = 8;
        return route.fulfill({ json: ride });
      }
      if (path === "/rides/84/reschedule" && request.method() === "POST") {
        posted.push(request.postDataJSON());
        ride.depart_at = "2030-04-10T08:00:00";
        ride.terms_version = 9;
        return route.fulfill({ json: ride });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.on("pageerror", error => console.error(error.message));
    page.setDefaultTimeout(12000);
    const editor = page.getByRole("button", { name: ru ? "Изменить цену и комментарий" : "Хаҡ һәм аңлатма үҙгәртеү" });
    await page.goto(origin + "/driver");
    await editor.click();
    const hint = ru ? /Повышенная цена действует только для новых броней/ : /Юғарыраҡ хаҡ яңы броньдарға ғына ҡағыла/;
    const money = page.getByRole("textbox", { name: ru ? "Цена, ₽" : "Хаҡ, һум" });
    await money.waitFor();
    assert.equal(await page.getByText(hint).count(), enabled ? 1 : 0);
    await money.fill("630");
    const form = page.locator(".act-card").filter({ has: money });
    const [response] = await Promise.all([
      page.waitForResponse(res => res.url().endsWith("/rides/84/edit")),
      form.getByRole("button", { name: ru ? "Сохранить" : "Һаҡлау", exact: true }).click(),
    ]);
    assert.equal(response.status(), enabled ? 200 : 409);
    if (enabled) await editor.waitFor();
    else await page.getByText("Цена по защищённой брони.").waitFor();
    assert.deepEqual(posted, [{ price: 630, expected_terms_version: 7, ...(enabled ? { price_new_bookings_only: true } : {}) }]);
    if (enabled) {
      await page.getByRole("button", { name: ru ? "Перенести выезд" : "Сығыу ваҡытын үҙгәртеү" }).click();
      await page.getByLabel(ru ? "Новый выезд по Уфе" : "Өфө буйынса яңы сығыу ваҡыты").fill("2030-04-10T13:00");
      const [change] = await Promise.all([
        page.waitForResponse(res => res.url().endsWith("/rides/84/reschedule")),
        page.getByRole("button", { name: ru ? "Сохранить новое время" : "Яңы ваҡытты һаҡлау", exact: true }).click(),
      ]);
      assert.equal(change.status(), 200);
      assert.deepEqual(posted[1], { depart_at: "2030-04-10T13:00", expected_terms_version: 8 });
    }
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    console.log(lang, theme, enabled ? "новая цена и перенос переданы в API" : "прежняя защита при выключенном флаге");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      await verify(browser, lang, theme, true);
  await verify(browser, "ru", "light", false);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
