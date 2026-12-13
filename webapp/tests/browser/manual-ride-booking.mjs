// Build with VITE_API_BASE=/__v52_manual npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const api = "/__v52_manual";
const ride = {
  id: 81, driver_id: 19, status: "active", category: "regular", from_city: "Сибай", to_city: "Уфа",
  depart_at: "2030-04-10T12:00+05:00", seats_total: 1, seats_left: 1, price: 500,
  driver_name: "Тест", driver_rating: 5, driver_verified: true, direct_booking_policy_v52: true, terms_version: 0,
};
const expiry = "2030-04-10T10:00+05:00";

async function scenario(browser, lang, theme, driver) {
  const ru = lang === "ru";
  const userId = driver ? 19 : 31;
  const posted = [];
  let departed = false;
  let departureAttempts = 0;
  let closureAttempts = 0;
  let closed = false;
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 } });
  try {
    await context.addInitScript(({ lang, theme, userId }) => {
      const token = "e30." + btoa(JSON.stringify({ sub: String(userId) })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-manual-booking");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, userId });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: {
        id: userId, role: driver ? "driver" : "passenger", verified: true, created_at: "2026-10-01T08:00:00",
      } });
      if (path === "/rides/81") return route.fulfill({ json: { ...ride, boarding_closed: closed } });
      if (path === "/rides/81/tips") return route.fulfill({ json: { all_good: true, tips: [] } });
      if (path === "/driver/rides") return route.fulfill({ json: [{
        ...ride, boarding_closed: closed, has_departed: departed, waypoints: "Баймак", stop_boarding_minutes: [30],
        seats_booked: 0, can_edit_stop_timetable: false,
      }] });
      if (path === "/driver/pay-settings") return route.fulfill({ json: { methods: ["cash"], updated_at: null } });
      if (path === "/rides/81/close-boarding" && request.method() === "POST") {
        closureAttempts++;
        closed = true;
        if (closureAttempts === 1) return route.abort("failed");
        return route.fulfill({ json: { ...ride, boarding_closed: true } });
      }
      if (path === "/rides/81/detour/departure-preparation" && request.method() === "GET") {
        return route.fulfill({ status: 404, json: { detail: "Not Found" } });
      }
      if (path === "/rides/81/depart" && request.method() === "POST") {
        departureAttempts++;
        if (departureAttempts === 1) return route.fulfill({ status: 409, json: { detail: {
          ru: "Проверь связь и повтори.", ba: "Бәйләнеште тикшер ҙә ҡабатла.",
        } } });
        departed = true;
        return route.fulfill({ json: { id: 81, actual_departed_at: "2030-04-10T12:03+05:00" } });
      }
      if (path === "/bookings/commands/v1" && request.method() === "POST") {
        posted.push(request.postDataJSON());
        return route.fulfill({ json: { id: 90, ride_id: 81, passenger_id: 31, status: "pending", seats: 1,
          price: 500, manual_request_expires_at: expiry, large_baggage: true, route_detour: true } });
      }
      if (path === "/bookings/90/details") return route.fulfill({ json: {
        booking_id: 90, ride_id: 81, role: "passenger", status: "pending", contact_unlocked: false, created_at: expiry,
        from_city: ride.from_city, to_city: ride.to_city, depart_at: ride.depart_at, driver_name: "Тест",
        seats: 1, price: 500, manual_request_expires_at: expiry, large_baggage: true, route_detour: true,
      } });
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    if (driver) {
      await page.goto(origin + "/driver");
      const close = page.getByRole("button", { name: ru ? "Закрыть посадку" : "Ултыртыуҙы ябыу", exact: true });
      await Promise.all([
        page.waitForRequest(request => request.method() === "POST" && request.url().endsWith("/rides/81/close-boarding")),
        close.click(),
      ]);
      await page.getByRole("alert").filter({ hasText: ru ? "Нет связи." : "Бәйләнеш юҡ." }).waitFor();
      assert.equal(closureAttempts, 1);
      await close.click();
      await page.getByText(ru ? "Посадка закрыта" : "Ултыртыу ябылған", { exact: true }).waitFor();
      assert.equal(closureAttempts, 2);
      await page.reload();
      await page.getByText(ru ? "Посадка закрыта" : "Ултыртыу ябылған", { exact: true }).waitFor();
      await page.getByRole("button", { name: ru ? "Изменить цену и комментарий" : "Хаҡ һәм аңлатма үҙгәртеү" }).click();
      await page.getByText(ru ? "Время посадки сейчас изменить нельзя." : "Ултырыу ваҡытын хәҙер үҙгәртеп булмай.").waitFor();
      assert.equal(await page.getByLabel("Баймак", { exact: true }).count(), 0);
      await page.getByRole("button", { name: ru ? "Отмена" : "Кире алыу", exact: true }).click();
      await page.getByRole("button", { name: ru ? "Отметить выезд" : "Юлға сығыуҙы билдәләү" }).click();
      const confirm = page.getByRole("button", { name: ru ? "Подтвердить выезд" : "Юлға сығыуҙы раҫлау" });
      await confirm.click();
      await page.getByRole("alert").filter({ hasText: ru ? "Проверь связь и повтори." : "Бәйләнеште тикшер ҙә ҡабатла." }).waitFor();
      await confirm.click();
      await page.getByText(ru ? "Рейс выехал" : "Рейс юлға сыҡты", { exact: true }).waitFor();
      assert.equal(departureAttempts, 2);
      await page.goto(origin + "/rides/81");
      await page.getByText(ru ? "Посадка закрыта" : "Ултыртыу ябылған", { exact: true }).waitFor();
      assert.equal(closureAttempts, 2);
    } else {
      closed = true;
      await page.goto(origin + "/rides/81");
      const closedButton = page.getByRole("button", { name: ru ? "Посадка закрыта" : "Ултыртыу ябылған", exact: true });
      await closedButton.waitFor();
      assert.equal(await closedButton.isEnabled(), false);
      assert.equal(posted.length, 0);
      // Reopen the fixture only to keep the existing manual booking control.
      closed = false;
      await page.reload();
      await page.getByRole("checkbox", { name: ru ? "Крупный багаж" : "Ҙур багаж" }).check();
      await page.getByRole("checkbox", { name: ru ? "Нужен заезд с маршрута" : "Юлдан ситкә инеү кәрәк" }).check();
      await page.getByRole("button", { name: ru ? "Забронировать место" : "Урын бронларға" }).click();
      await page.waitForURL("**/booking/90");
      assert.equal(posted.length, 1);
      assert.equal(posted[0].large_baggage, true);
      assert.equal(posted[0].route_detour, true);
      const pending = page.getByText(ru ? "Место будет за тобой после подтверждения водителя." : "Урын йөрөтөүсе раҫлағандан һуң һиңә ҡала.",
        { exact: false });
      await pending.waitFor();
      closed = true;
      await page.reload();
      await pending.waitFor();
      assert.equal(posted.length, 1);
    }
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    console.log(driver ? "водитель" : "пассажир", lang, theme, "прошёл");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const driver of [false, true])
    for (const lang of ["ru", "ba"])
      for (const theme of ["light", "dark"])
        await scenario(browser, lang, theme, driver);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
