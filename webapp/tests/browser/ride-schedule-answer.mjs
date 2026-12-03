// Build with VITE_API_BASE=/__v52_pricing npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
console.log("Schedule preview", origin, "PID", process.pid);

async function verify(browser, lang, theme, accept) {
  const ru = lang === "ru";
  const booking = {
    booking_id: 47, ride_id: 84, role: "passenger", status: "confirmed", from_city: "Сибай", to_city: "Уфа",
    depart_at: "2030-04-10T08:00:00", seats: 1, price: 500, pay_method: "cash",
    driver_name: "Тест", driver_phone: "", contact_unlocked: false,
    schedule_offer: {
      version: 7, agreed_depart_at: "2030-04-10T07:00:00", new_depart_at: "2030-04-10T08:00:00",
      new_pickup_at: "2030-04-10T08:25:00", reply_until: "2030-04-10T08:25:00", holds_seat: true,
    },
  };
  const sent = [];
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 },
  });
  try {
    await context.addInitScript(({ lang, theme }) => {
      const token = "e30." + btoa(JSON.stringify({ sub: "11" })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-reschedule-passenger");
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
        json: { id: 11, role: "passenger", verified: true, created_at: "2026-10-01T08:00:00" },
      });
      if (path === "/bookings/47/details") return route.fulfill({ json: booking });
      if (path === "/bookings/47/reschedule-answer" && request.method() === "POST") {
        sent.push(request.postDataJSON());
        booking.schedule_offer = null;
        booking.status = accept ? "confirmed" : "cancelled";
        return route.fulfill({ json: { state: accept ? "accepted" : "declined", booking_status: booking.status } });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    await page.goto(origin + "/booking/47");
    const card = page.getByText(ru ? "Водитель перенёс выезд" : "Йөрөтөүсе сығыу ваҡытын үҙгәртте");
    await card.waitFor();
    await page.getByText(/13:25/).waitFor();
    const action = accept ? (ru ? "Согласен" : "Ризамын") : (ru ? "Отменить бесплатно" : "Бушлай кире алыу");
    await page.getByRole("button", { name: action }).click();
    await card.waitFor({ state: "detached" });
    assert.deepEqual(sent, [{ version: 7, accept }]);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    console.log(lang, theme, accept ? "новое время принято" : "бесплатная отмена передана в API");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      await verify(browser, lang, theme, (lang === "ru") === (theme === "light"));
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
