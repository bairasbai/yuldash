// Build with VITE_API_BASE=/__v52_replacement npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const api = "/__v52_replacement";
const userId = 11;
const token = "e30." + Buffer.from(JSON.stringify({ sub: String(userId) })).toString("base64url") + ".fixture";
const candidate = {
  ride_id: 81, from_city: "Баймак", to_city: "Уфа", pickup_at: "2030-04-10T08:30:00Z",
  pickup_stop: "Баймак", dropoff_stop: "",
};
const ride = {
  id: candidate.ride_id, driver_id: 19, status: "active", category: "regular", from_city: "Сибай", to_city: "Уфа",
  waypoints: "Баймак", depart_at: "2030-04-10T08:00:00Z", seats_total: 4, seats_left: 1, seats_by_leg: [1, 3],
  price: 500, stop_prices: [{ stop: "Баймак", price: 100 }], terms_version: 0,
  driver_name: "Тест", driver_rating: 5, driver_verified: true,
};
console.log("Replacement preview", origin, "PID", process.pid, new Date().toISOString(), process.cwd());

async function verify(browser, lang, theme) {
  const ru = lang === "ru";
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, timezoneId: "Europe/Moscow", viewport: { width: 360, height: 800 },
  });
  const requests = [];
  const bookingWrites = [];
  const posted = [];
  const supportPosts = [];
  const linkedTickets = new Map();
  const subject = ru ? "Помощь при срыве поездки" : "Сәфәр өҙөлгәндә ярҙам";
  let replacementAppeared = false;
  let activeStatus = "confirmed";
  let changedRoute = false;
  let fail = true;
  let failReply;
  let staleReply;
  let dropSupportReply;
  let staleSupportReply;
  const failureGate = new Promise(resolve => { failReply = resolve; });
  const staleGate = new Promise(resolve => { staleReply = resolve; });
  const dropSupportGate = new Promise(resolve => { dropSupportReply = resolve; });
  const staleSupportGate = new Promise(resolve => { staleSupportReply = resolve; });

  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-replacement-passenger");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) {
        return request.method() === "GET" ? route.continue() : route.abort();
      }
      const path = url.pathname.slice(api.length);
      if (path === "/config/features") return route.fulfill({ json: { rides: true } });
      // The already open trip runs its own safety check, independent of replacement.
      if (path === "/bookings/51/winter-check" && request.method() === "POST") return route.fulfill({ json: { state: "ok" } });
      if (/^\/bookings(?:\/|$)/.test(path) && request.method() !== "GET") {
        bookingWrites.push([request.method(), path]);
      }
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: {
        id: userId, name: "Тестовый пассажир", phone: "", role: "passenger", verified: true,
        rating: null, rating_count: 0, created_at: "2026-10-01T08:00:00",
      } });
      const booking = path.match(/^\/bookings\/(\d+)\/(details|role)$/);
      if (booking) {
        const id = Number(booking[1]);
        const state = { role: "passenger", status: id === 51 ? activeStatus : id === 90 ? "pending" : "cancelled",
          cancelled_in_transit: id === 54, driver_phase: "", peer_id: 19 };
        return route.fulfill({ json: booking[2] === "role" ? state : {
          ...state, booking_id: id, ride_id: id === 90 ? ride.id : 74, contact_unlocked: false, driver_name: "Тест",
          from_city: ride.from_city, to_city: ride.to_city, depart_at: ride.depart_at, seats: 2, price: 800,
          ride_has_stops: true, pickup_stop: candidate.pickup_stop, dropoff_stop: "",
        } });
      }
      const replacement = path.match(/^\/bookings\/(\d+)\/replacement-rides$/);
      if (replacement) {
        const id = Number(replacement[1]);
        requests.push({ id, method: request.method(), authorization: request.headers().authorization });
        if (request.method() !== "GET" || request.headers().authorization !== "Bearer " + token) {
          return route.fulfill({ status: 401, json: {} });
        }
        if (id === 47 && fail) {
          await failureGate;
          fail = false;
          return route.fulfill({ status: 503, json: {} }).catch(() => {});
        }
        if (id === 52) await staleGate;
        const state = [50, 54, 55].includes(id) ? "unavailable" : [49, 62].includes(id) ? "unknown_pickup" : "ready";
        const supportEnabled = [53, 55, 57, 58, 61, 62].includes(id);
        const empty = [48, 56, 58, 61].includes(id) || ([53, 57].includes(id) && !replacementAppeared);
        const items = state !== "ready" || empty ? [] : [id === 51 ? { ...candidate, ride_id: 82 } : candidate];
        const ticketId = id === 55 ? 755 : linkedTickets.get(id);
        const support = supportEnabled ? {
          support_ticket_id: ticketId ?? null,
          can_create_support_ticket: state !== "unavailable" && !ticketId && items.length === 0,
        } : id === 56 ? { can_create_support_ticket: false } : {};
        return route.fulfill({ json: { state, seats: 2, items, ...support } }).catch(error => { if (id !== 52) throw error; });
      }
      const replacementSupport = path.match(/^\/bookings\/(\d+)\/replacement-support$/);
      if (replacementSupport && request.method() === "POST") {
        const id = Number(replacementSupport[1]);
        supportPosts.push(id);
        assert.equal(request.headers().authorization, "Bearer " + token);
        assert.equal(request.postData(), null);
        if (id === 57) {
          replacementAppeared = true;
          return route.fulfill({ status: 409, json: { detail: { code: "replacement_support_unavailable" } } });
        }
        const ticketId = 700 + id;
        const existed = linkedTickets.has(id);
        linkedTickets.set(id, ticketId);
        if (id === 53 && !existed) {
          await dropSupportGate;
          return route.abort("connectionreset");
        }
        if (id === 61) return route.abort("connectionreset");
        if (id === 58) await staleSupportGate;
        return route.fulfill({ json: { ticket_id: ticketId } }).catch(error => { if (id !== 58) throw error; });
      }
      if (path === "/rides/81" || path === "/rides/82" || path === "/rides/81/tips" || path === "/rides/82/tips") {
        const details = changedRoute ? { ...ride, id: 82, waypoints: "Янаул", terms_version: 1 } : ride;
        return route.fulfill({ json: path.endsWith("/tips") ? { all_good: true, tips: [] } : details });
      }
      if (path === "/support/tickets") return route.fulfill({ json: { items: [] } });
      if (path === "/support/tickets/753") return route.fulfill({ json: {
        id: 753, subject, status: "open", messages: [],
      } });
      if (path === "/bookings/commands/v1" && request.method() === "POST") {
        posted.push(request.postDataJSON());
        return route.fulfill({ json: { id: 90, ride_id: ride.id, passenger_id: userId, status: "pending", seats: 2, price: 800 } });
      }
      if (request.method() !== "GET") return route.abort();
      return route.fulfill({ json: [] });
    });

    const page = await context.newPage();
    page.setDefaultTimeout(12500);
    const search = page.getByRole("region", { name: ru ? "Поиск замены" : "Алмаш сәфәр эҙләү" });
    const candidateLink = search.getByRole("link", { name: /Баймак → Уфа/ });
    const candidateButton = page.getByRole("button", { name: ru ? "Забронировать 2 места" : "2 урын бронларға", exact: true });
    const createName = ru ? "Создать обращение" : "Мөрәжәғәт булдырыу";
    const createButton = search.getByRole("button", { name: createName, exact: true });
    const retrySupport = search.getByRole("button", { name: ru ? "Повторить отправку" : "Ебәреүҙе ҡабатларға", exact: true });
    const openTicket = id => search.getByRole("button", { name: ru ? `Открыть обращение №${id}` : `№${id} мөрәжәғәтте асыу`, exact: true });
    const supportLink = search.getByRole("link", { name: ru ? "Написать в поддержку" : "Ярҙәм хеҙмәтенә яҙырға" });

    await Promise.all([
      page.waitForRequest(request => request.url().endsWith("/bookings/47/replacement-rides")),
      page.goto(origin + "/booking/47"),
    ]);
    await search.getByText(ru ? "Ищем подходящие поездки…" : "Уңайлы сәфәрҙәр эҙләйбеҙ…", { exact: true }).waitFor();
    failReply();
    await search.getByText(ru ? "Не удалось загрузить варианты" : "Варианттарҙы йөкләп булманы", { exact: true }).waitFor();
    await search.getByRole("button").click();
    await candidateLink.waitFor();
    assert.equal(await candidateLink.locator("time").getAttribute("datetime"), candidate.pickup_at);
    assert.match(await candidateLink.locator("time").innerText(), /13:30/);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    assert.deepEqual(bookingWrites, []);
    await candidateLink.click();
    await page.waitForURL("**/rides/81");
    await candidateButton.waitFor();
    assert.equal(await page.locator('input[name="pickup-stop-81"]:checked').inputValue(), "Баймак");
    assert.equal(await page.locator('input[name="dropoff-stop-81"]:checked').inputValue(), "Уфа");
    const seatField = page.locator(".sheet__seats");
    assert.equal(await seatField.locator(".field__label").textContent(), ru ? "Количество мест" : "Урындар һаны");
    assert.equal(await seatField.locator("select").inputValue(), "2");
    assert.deepEqual(bookingWrites, []);
    await candidateButton.click();
    await page.waitForURL("**/booking/90");
    assert.equal(posted.length, 1);
    assert.equal(posted[0].ride_id, ride.id);
    assert.equal(posted[0].seats, 2);
    assert.equal(posted[0].pickup_stop, candidate.pickup_stop);
    assert.ok([candidate.dropoff_stop, ride.to_city].includes(posted[0].dropoff_stop));
    assert.equal("meeting" in posted[0] || "alighting" in posted[0] || "traveler_name" in posted[0], false);

    await page.goto(origin + "/booking/48");
    await search.getByText(ru ? "Подходящих машин сейчас нет" : "Әле уңайлы машиналар юҡ", { exact: true }).waitFor();
    await search.getByRole("link", { name: ru ? "Написать в поддержку" : "Ярҙәм хеҙмәтенә яҙырға" }).click();
    await page.waitForURL("**/support");
    await page.getByRole("button", { name: ru ? "Новое обращение" : "Яңы мөрәжәғәт", exact: true }).waitFor();

    await page.goto(origin + "/booking/53");
    await createButton.waitFor();
    assert.equal(await supportLink.count(), 0);
    assert.deepEqual(supportPosts, []);
    await Promise.all([
      page.waitForRequest(request => request.url().endsWith("/bookings/53/replacement-support")),
      createButton.evaluate(button => { button.click(); button.click(); }),
    ]);
    const creating = search.getByRole("button", { name: ru ? "Создаём обращение…" : "Мөрәжәғәт булдырабыҙ…", exact: true });
    await creating.waitFor();
    assert.equal(await creating.isDisabled(), true);
    assert.deepEqual(supportPosts, [53]);
    dropSupportReply();
    await retrySupport.waitFor();
    assert.equal(await openTicket(753).count(), 0);
    await retrySupport.click();
    await openTicket(753).waitFor();
    assert.deepEqual(supportPosts, [53, 53]);
    await openTicket(753).click();
    await page.waitForURL("**/support/753");
    await page.getByText(subject, { exact: true }).waitFor();

    // A fresh load must recover the original ticket even when replacement rides appeared.
    replacementAppeared = true;
    await page.goto(origin + "/booking/53");
    await openTicket(753).waitFor();
    await candidateLink.waitFor();
    assert.equal(await createButton.count(), 0);
    await page.goto(origin + "/booking/55");
    await openTicket(755).waitFor();
    assert.equal(await candidateLink.count(), 0);
    await page.goto(origin + "/booking/56");
    await supportLink.waitFor();
    assert.equal(await supportLink.getAttribute("href"), "/support");
    assert.equal(await createButton.count(), 0);

    // A rejected first command refreshes an offer that disappeared meanwhile.
    replacementAppeared = false;
    await page.goto(origin + "/booking/57");
    await createButton.click();
    await candidateLink.waitFor();
    assert.equal(await createButton.count(), 0);
    assert.equal(await retrySupport.count(), 0);

    // Reconnecting recovers a saved result without sending another command.
    await page.goto(origin + "/booking/61");
    await createButton.click();
    await retrySupport.waitFor();
    await context.setOffline(true);
    await Promise.all([
      page.waitForRequest(request => request.url().endsWith("/bookings/61/replacement-rides")),
      context.setOffline(false),
    ]);
    await openTicket(761).waitFor();
    assert.deepEqual(supportPosts, [53, 53, 57, 61]);

    await page.goto(origin + "/booking/62");
    await search.getByRole("link", { name: ru ? "К поиску поездок" : "Сәфәрҙәр эҙләүгә" }).waitFor();
    await createButton.click();
    await openTicket(762).waitFor();

    await page.goto(origin + "/booking/49");
    await search.getByText(ru ? /^Не удалось определить время посадки/ : /^Ултырыу ваҡытын билдәләп булманы/).waitFor();
    assert.equal(await search.getByRole("link", { name: ru ? "Написать в поддержку" : "Ярҙәм хеҙмәтенә яҙырға" }).getAttribute("href"), "/support");
    await search.getByRole("link", { name: ru ? "К поиску поездок" : "Сәфәрҙәр эҙләүгә" }).click();
    await page.waitForURL("**/rides/feed");

    await Promise.all([
      page.waitForResponse(response => response.url().endsWith("/bookings/50/replacement-rides")),
      page.goto(origin + "/booking/50"),
    ]);
    await search.waitFor({ state: "hidden" });

    await Promise.all([
      page.waitForResponse(response => response.url().endsWith("/bookings/51/role")),
      page.goto(origin + "/trip/51"),
    ]);
    assert.equal(requests.some(request => request.id === 51), false);
    activeStatus = "cancelled";
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await candidateLink.waitFor();
    changedRoute = true;
    await candidateLink.click();
    await page.getByRole("button", { name: ru ? "Подтвердить новый маршрут" : "Яңы маршрутты раҫлау", exact: true }).waitFor();
    await candidateButton.waitFor();
    assert.equal(await candidateButton.isDisabled(), true);
    assert.equal(posted.length, 1);

    await page.goto(origin + "/trip/54");
    await page.getByText(ru ? "Поездку отменили в пути" : "Сәфәр юлда кире алынды", { exact: true }).waitFor();
    assert.equal(requests.some(request => request.id === 54), false);
    assert.equal(await search.count(), 0);

    await Promise.all([
      page.waitForRequest(request => request.url().endsWith("/bookings/52/replacement-rides")),
      page.goto(origin + "/booking/52"),
    ]);
    const delayed = await context.newPage();
    delayed.setDefaultTimeout(12500);
    await delayed.goto(origin + "/booking/58");
    await Promise.all([
      delayed.waitForRequest(request => request.url().endsWith("/bookings/58/replacement-support")),
      delayed.getByRole("button", { name: createName, exact: true }).click(),
    ]);
    const otherPage = await context.newPage();
    otherPage.setDefaultTimeout(12500);
    await otherPage.goto(origin + "/profile");
    await otherPage.getByRole("button", { name: ru ? "Выйти" : "Сығырға", exact: true }).click();
    await page.waitForURL("**/login**");
    await delayed.waitForURL("**/login**");
    staleReply();
    staleSupportReply();
    assert.equal(await candidateLink.count(), 0);
    assert.equal(await delayed.getByText(/758/).count(), 0);
    assert.deepEqual(supportPosts, [53, 53, 57, 61, 62, 58]);
    assert.deepEqual(bookingWrites, [["POST", "/bookings/commands/v1"],
      ...supportPosts.map(id => ["POST", `/bookings/${id}/replacement-support`])]);
    assert.ok(requests.length >= 7 && requests.every(request => request.method === "GET" && request.authorization === "Bearer " + token));
    console.log(lang, theme, "replacement and booking; support opt-in, replay, recovery, fallback, stale account");
  } finally {
    failReply();
    staleReply();
    dropSupportReply();
    staleSupportReply();
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      await verify(browser, lang, theme);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
