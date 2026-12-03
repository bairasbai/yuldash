// Build with VITE_API_BASE=/__v52_review npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
console.log("V52 seat-review preview", origin, "PID", process.pid);
const api = "/__v52_review";
const note = {
  id: 9, type: "ride_seat_review", title_ru: "Проверь свободные места", title_ba: "Буш урындарҙы тикшер",
  body_ru: "Подтверди число свободных мест в рейсе перед выездом.",
  body_ba: "Юлға сығыр алдынан рейстағы буш урындарҙың һанын раҫла.",
  ref_kind: "ride", ref_id: 84, read_at: null, created_at: new Date().toISOString(),
};
const ride = {
  id: 84, driver_id: 19, status: "active", category: "regular", from_city: "Сибай", to_city: "Уфа",
  depart_at: "2030-04-10T12:00+05:00", seats_total: 2, seats_left: 0, price: 500,
  driver_name: "Тест", driver_rating: 5, driver_verified: true,
};

async function scenario(browser, lang, theme) {
  const ru = lang === "ru";
  const posted = [];
  let review = { seats: 0, terms_version: 4, confirmed: false };
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 } });
  try {
    await context.addInitScript(({ lang, theme }) => {
      const token = "e30." + btoa(JSON.stringify({ sub: "19" })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-seat-review");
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
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: {
        id: 19, role: "driver", verified: true, created_at: "2026-10-01T08:00:00",
      } });
      if (path === "/notifications") return route.fulfill({ json: { items: [note], unread: 1 } });
      if (path === "/notifications/read") return route.fulfill({ json: { ok: true, unread: 0 } });
      if (path === "/rides/84") return route.fulfill({ json: { ...ride, seat_review: review } });
      if (path === "/rides/84/tips") return route.fulfill({ json: { all_good: true, tips: [] } });
      if (path === "/driver/rides") return route.fulfill({ json: [{ ...ride, seat_review: review }] });
      if (path === "/rides/84/seat-review" && request.method() === "POST") {
        const version = request.postDataJSON().terms_version;
        posted.push(version);
        if (version === 4) {
          review = { seats: 1, terms_version: 5, confirmed: false };
          return route.fulfill({ status: 409, json: { detail: {
            ru: "Число мест изменилось. Проверь ещё раз.", ba: "Урындар һаны үҙгәрҙе. Ҡабат тикшер.",
            code: "ride_seat_review_stale",
          } } });
        }
        assert.equal(version, 5);
        review = { ...review, confirmed: true };
        return route.fulfill({ json: review });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    await page.goto(origin + "/notifications");
    await page.getByRole("tab", { name: ru ? "Поездки" : "Сәфәрҙәр" }).click();
    await page.getByText(ru ? note.title_ru : note.title_ba, { exact: true }).click();
    await page.waitForURL("**/rides/84");
    const action = page.getByRole("button", { name: ru ? "Подтвердить число мест" : "Урындар һанын раҫлау" });
    const refreshed = page.getByText(ru ? "Свободных мест на всём маршруте — 1" : "Бөтә маршрут буйынса буш урындар — 1");
    const done = page.getByText(ru ? "Число мест подтверждено" : "Урындар һаны раҫланды", { exact: true });
    await page.getByText(ru ? "Свободных мест на всём маршруте — 0" : "Бөтә маршрут буйынса буш урындар — 0").waitFor();
    await action.click();
    await refreshed.waitFor();
    assert.deepEqual(posted, [4]);
    assert.equal(await done.count(), 0);
    await action.click();
    await done.waitFor();
    assert.deepEqual(posted, [4, 5]);
    await page.goto(origin + "/driver");
    await done.waitFor();
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    console.log(lang, theme, "напоминание и подтверждение прошли");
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
