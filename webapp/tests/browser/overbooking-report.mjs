// Build with VITE_API_BASE=/__v52_overbooking npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
console.log("Overbooking preview", origin, "PID", process.pid);
const api = "/__v52_overbooking";
const booking = {
  booking_id: 47, ride_id: 84, role: "passenger", status: "cancelled",
  from_city: "Сибай", to_city: "Уфа", depart_at: "2030-04-10T12:00:00+05:00",
  seats: 1, price: 500, pay_method: "cash", driver_name: "Тест",
  driver_phone: "", contact_unlocked: false, overbooking_report_driver_id: 19,
};

async function scenario(browser, lang, theme) {
  const ru = lang === "ru";
  const submitted = [];
  const description = ru ? "По моей брони в машине не было места." : "Броным буйынса машинала урын булманы.";
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 },
  });
  try {
    await context.addInitScript(({ lang, theme }) => {
      const token = "e30." + btoa(JSON.stringify({ sub: "11" })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-overbooking");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") return route.fulfill({
        json: { id: 11, role: "passenger", verified: true, created_at: "2026-10-01T08:00:00" },
      });
      if (path === "/bookings/47/details") return route.fulfill({ json: booking });
      if (path === "/bookings/48/details") return route.fulfill({
        json: { ...booking, booking_id: 48, overbooking_report_driver_id: null },
      });
      if (path === "/incidents" && request.method() === "POST") {
        submitted.push(request.postDataJSON());
        return route.fulfill({ json: { id: 12 } });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    const report = page.getByRole("button", { name: ru ? "Сообщить о проблеме" : "Проблема тураһында хәбәр итергә" });
    await page.goto(origin + "/booking/47");
    await report.click();
    const reason = page.getByRole("radio", {
      name: ru ? "Не хватило места по подтверждённой брони" : "Раҫланған бронь буйынса урын етмәне",
    });
    assert.equal(await reason.getAttribute("aria-checked"), "true");
    await page.getByRole("textbox", { name: ru ? "Как было" : "Нисек булды" }).fill(description);
    await page.getByRole("button", { name: ru ? "Открыть разбор" : "Ҡарауҙы асыу" }).click();
    await page.getByText(ru ? /^Разбор открыт\./ : /^Ҡарау асылды\./).waitFor();
    assert.deepEqual(submitted, [{ respondent_id: 19, booking_id: 47, type: "rideshare_overbooking", description }]);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);

    const unavailable = page.waitForResponse(response => response.url().endsWith("/bookings/48/details"));
    await page.goto(origin + "/booking/48");
    await unavailable;
    await page.getByText(booking.driver_name, { exact: true }).first().waitFor();
    assert.equal(await report.count(), 0);
    console.log(lang, theme, "жалоба после отмены отправлена, без разрешения кнопки нет");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      await scenario(browser, lang, theme);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
