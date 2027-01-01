// Run against the built bundle with VITE_API_BASE=/__v52_control.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
console.log("Control call preview", origin, "PID", process.pid, new Date().toISOString(), process.cwd());

async function verify(browser, lang, theme, guardian = "ordinary") {
  const ru = lang === "ru";
  const booking = {
    booking_id: 47, ride_id: 84, role: "driver", status: "confirmed", contact_unlocked: true,
    passenger_name: "Тест", passenger_phone: "+7 (999) 000-11-22", from_city: "Сибай", to_city: "Уфа",
    depart_at: "2030-04-10T07:00:00", seats: 1, price: 500, pay_method: "cash",
  };
  if (guardian !== "ordinary") {
    booking.minor_passenger = true;
    booking.minor_guardian_phone = guardian === "visible" ? "+7 (999) 000-33-44" : "";
  }
  let terms = { control_call_required: true, control_call_epoch: 3, control_call_wait_sec: 0 };
  const calls = [];
  const noShows = [];
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 },
  });
  try {
    await context.addInitScript(({ lang, theme }) => {
      const token = "e30." + btoa(JSON.stringify({ sub: "11" })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-control-call-driver");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
      document.addEventListener("click", event => {
        if (event.target.closest?.("a[href^='tel:']")) event.preventDefault();
      });
    }, { lang, theme });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith("/__v52_control/")) return route.continue();
      const path = url.pathname.slice("/__v52_control".length);
      if (path === "/me" || path === "/me/update") return route.fulfill({
        json: { id: 11, role: "driver", verified: true, created_at: "2026-10-01T08:00:00" },
      });
      if (path === "/bookings/47/details") return route.fulfill({ json: booking });
      if (path === "/bookings/47/role") return route.fulfill({
        json: { role: "driver", status: booking.status, driver_phase: "", peer_id: 12, ...terms },
      });
      if (path === "/bookings/47/control-call" && request.method() === "POST") {
        calls.push(request.postDataJSON());
        terms = { control_call_started: true, no_show_at: "2030-04-10T07:10:00", no_show_wait_sec: 600 };
        return route.fulfill({ json: terms });
      }
      if (path === "/bookings/47/commands/v1/no-show" && request.method() === "POST") {
        noShows.push(request.headers()["idempotency-key"]);
        booking.status = "cancelled";
        return route.fulfill({ json: { id: 47, status: booking.status, no_show: true } });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12500);
    await page.goto(origin + "/trip/47");
    const control = page.getByRole("button", { name: ru ? "Контрольный звонок" : "Тикшереү шылтыратыуы", exact: true });
    const confirm = page.getByRole("button", { name: ru ? "Подтвердить попытку звонка" : "Шылтыратырға тырышыуҙы раҫлау" });
    const absent = page.getByRole("button", { name: ru ? "Не пришёл" : "Килмәне", exact: true });
    await control.waitFor();
    assert.equal(await confirm.count(), 0);
    assert.equal(await absent.count(), 0);
    await control.click();
    const passenger = page.getByRole("link", { name: ru ? "Позвонить пассажиру" : "Юлсыға шылтыратыу", exact: true });
    const adult = page.getByRole("link", { name: ru ? "Позвонить взрослому" : "Оло кешегә шылтыратырға", exact: true });
    if (guardian === "hidden") {
      await page.getByText(ru ? "Связь по этой брони сейчас недоступна."
        : "Был бронь буйынса бәйләнеш хәҙер мөмкин түгел.", { exact: true }).waitFor();
      assert.equal(await passenger.count(), 0);
      assert.equal(await adult.count(), 0);
      assert.equal(await confirm.count(), 0);
      assert.deepEqual(calls, []);
      console.log(lang, theme, "hidden guardian; no passenger fallback or confirmation");
      return;
    }
    const link = guardian === "visible" ? adult : passenger;
    await link.waitFor();
    assert.equal(await link.getAttribute("href"), guardian === "visible" ? "tel:+79990003344" : "tel:+79990001122");
    await link.click();
    assert.deepEqual(calls, []);
    await confirm.click();
    await absent.waitFor();
    assert.equal(await absent.isDisabled(), true);
    assert.deepEqual(calls, [{ epoch: 3 }]);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    terms.no_show_wait_sec = 0;
    await page.reload();
    await absent.click();
    await page.getByRole("button", { name: ru ? "Да, не пришёл" : "Эйе, килмәне", exact: true }).click();
    await absent.waitFor({ state: "detached" });
    assert.equal(noShows.length, 1);
    assert.ok(noShows[0]);
    console.log(lang, theme, guardian, "dialer link, manual confirmation, server wait and no-show");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      for (const guardian of ["ordinary", "visible", "hidden"])
        await verify(browser, lang, theme, guardian);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
