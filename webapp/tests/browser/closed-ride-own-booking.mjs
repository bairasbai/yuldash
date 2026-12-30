// Build with VITE_API_BASE=/__v52_manual npm run build, then run under local Chromium.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const api = "/__v52_manual";
console.log("L37: " + origin + ", PID " + process.pid);

const departAt = "2030-04-10T12:00+05:00";
const ride = {
  id: 81, driver_id: 19, status: "active", category: "regular", from_city: "Сибай", to_city: "Уфа",
  depart_at: departAt, seats_total: 1, seats_left: 0, seats_by_leg: [0], price: 500,
  driver_name: "Тест", driver_rating: 5, driver_verified: true, boarding_closed: true,
};
const booking = {
  id: 90, ride_id: 81, passenger_id: 31, status: "pending", seats: 1, price: 500,
  depart_at: departAt, pickup_stop: "Сибай", dropoff_stop: "Уфа",
};

async function scenario(browser, lang, theme, seatsLeft, guest = false) {
  const ru = lang === "ru";
  const requests = { privateReads: 0, bookingWrites: 0 };
  let hold = !guest;
  let returnBooking = true;
  let releaseLookup;
  const pending = new Promise(resolve => { releaseLookup = resolve; });
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme,
    viewport: { width: 390, height: 844 } });
  try {
    await context.addInitScript(({ lang, theme, guest }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      if (guest) return;
      const token = "e30." + btoa(JSON.stringify({ sub: "31" })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.session", "synthetic-l37");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, guest });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      const path = url.pathname.slice(api.length);
      if (path === "/config/features") return route.fulfill({ json: { rides: true } });
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: {
        id: 31, role: "passenger", verified: true, created_at: "2026-10-01T08:00:00",
      } });
      if (path === "/rides/81") return route.fulfill({ json: { ...ride, seats_left: seatsLeft, seats_by_leg: [seatsLeft] } });
      if (path === "/rides/81/tips") return route.fulfill({ json: { all_good: true, tips: [] } });
      if (path === "/bookings/mine") {
        requests.privateReads++;
        if (hold) {
          hold = false;
          await pending;
          // Let the timed-out request finish late with a contradictory result.
          return route.fulfill({ json: [] }).catch(() => {});
        }
        return route.fulfill({ json: returnBooking ? [booking] : [{ ...booking, status: "cancelled" }] });
      }
      if (path === "/bookings/90/details") return route.fulfill({ json: {
        booking_id: 90, ride_id: 81, role: "passenger", status: "pending", contact_unlocked: false,
        created_at: departAt, from_city: ride.from_city, to_city: ride.to_city, depart_at: departAt,
        driver_name: "Тест", seats: 1, price: 500, manual_request_expires_at: departAt,
      } });
      if (path.startsWith("/bookings") && request.method() === "POST") {
        requests.bookingWrites++;
        return route.abort();
      }
      return route.fulfill({ json: [] });
    });

    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const unavailable = page.getByText(ru ? "Поездка больше недоступна для бронирования." :
      "Сәфәрҙе бүтән бронлап булмай.", { exact: true });
    const open = page.getByRole("button", { name: ru ? "Открыть поездку" : "Сәфәрҙе асыу", exact: true });
    if (guest) {
      await page.goto(origin + "/rides/81");
      await unavailable.waitFor();
      assert.equal(await open.count(), 0);
      assert.equal(requests.privateReads, 0);
    } else {
      await page.clock.install();
      const isLookup = request => request.url().endsWith("/bookings/mine");
      const requested = page.waitForRequest(isLookup);
      const cancelled = page.waitForEvent("requestfailed", { predicate: isLookup }).catch(() => null);
      await page.goto(origin + "/rides/81");
      await requested;
      const retry = page.getByRole("main").getByRole("button", { name: ru ? "Повторить" : "Ҡабатларға", exact: true });
      assert.equal(await retry.count(), 0);
      await page.clock.fastForward(11_000);
      console.log("Проверка повтора чтения, " + lang + " " + theme);
      await retry.waitFor();
      assert.match((await cancelled)?.failure()?.errorText ?? "", /ABORTED/);
      await retry.click();
      await open.waitFor();
      releaseLookup();
      await open.click();
      await page.waitForURL("**/booking/90");
      await page.getByText(ru ? "Место будет за тобой после подтверждения водителя." :
        "Урын йөрөтөүсе раҫлағандан һуң һиңә ҡала.", { exact: false }).waitFor();

      returnBooking = false;
      await page.goto(origin + "/rides/81");
      if (seatsLeft === 0) {
        await unavailable.waitFor();
      } else {
        const closed = page.getByRole("button", { name: ru ? "Посадка закрыта" : "Ултыртыу ябылған", exact: true });
        await closed.waitFor();
        assert.equal(await closed.isEnabled(), false);
      }
      assert.equal(await open.count(), 0);
      assert.ok(requests.privateReads >= 3);
    }
    assert.equal(requests.bookingWrites, 0);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    console.log("L37 PASS " + (guest ? "гость" : "пассажир") + " " + lang + " " + theme + ", мест: " + seatsLeft);
  } finally {
    releaseLookup();
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"]) {
    for (const theme of ["light", "dark"]) {
      for (const seatsLeft of [0, 1]) await scenario(browser, lang, theme, seatsLeft);
    }
    await scenario(browser, lang, "light", 0, true);
  }
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
