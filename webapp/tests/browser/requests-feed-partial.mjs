// Build with VITE_API_BASE=/__rs01_api npm run build. From webapp, run
// node tests/browser/requests-feed-partial.mjs [dist]. Set CHROMIUM_PATH if needed.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__rs01_api";
const server = await preview({
  root, configFile: false, logLevel: "error", build: { outDir: resolve(root, process.argv[2] ?? "dist") },
  preview: { host: "127.0.0.1", port: 0 },
});
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const labels = {
  ru: {
    all: "Все", along: "По пути", back: "Все заявки", respond: "Предложить поездку", retry: "Повторить", error: "Не удалось загрузить заявки. Проверь сеть.",
    partialEmpty: "В просмотренной части совпадений нет. Поиск проверил не все варианты.",
    partialRows: "Показаны не все результаты.", routeEmpty: "По твоим маршрутам заявок пока нет",
    noRides: "Нет опубликованных рейсов",
  },
  ba: {
    all: "Бөтәһе", along: "Юл ыңғайында", back: "Бөтә заявкалар", respond: "Сәфәр тәҡдим итеү", retry: "Ҡабатлау", error: "Заявкаларҙы йөкләп булманы. Сетте тикшер.",
    partialEmpty: "Ҡаралған өлөштә тап килгәндәре юҡ. Эҙләү бөтә варианттарҙы ла тикшермәне.",
    partialRows: "Бөтә һөҙөмтәләр ҙә күрһәтелмәгән.", routeEmpty: "Һинең юлдарың буйынса әлегә заявкалар юҡ",
    noRides: "Баҫтырылған сәфәрҙәр юҡ",
  },
};
const card = {
  id: 22, passenger_name: "Тест", from_city: "Сибай", to_city: "Акъяр", seats: 2, prefs: [], responded: false,
  matched_ride_id: 7, matched_ride_from_city: "Сибай", matched_ride_to_city: "Акъяр",
  matched_pickup_stop: "Сибай", matched_dropoff_stop: "Акъяр", matched_ride_depart_at: "2030-05-20T08:00:00Z",
};
const other = { ...card, id: 23, from_city: "Уфа", matched_ride_id: null };

async function matrixCell(browser, language, theme) {
  const names = labels[language];
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, viewport: { width: 360, height: 800 } });
  let feedBody = [], partialHeader = false;
  let rides = null;
  const log = [], cases = [], errors = [];
  try {
    await context.addInitScript(({ language, theme }) => {
      localStorage.setItem("yuldash.lang", language);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-driver-session");
      localStorage.setItem("yuldash.token", "synthetic-driver");
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { language, theme });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    page.on("pageerror", error => errors.push(error.message));
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", async route => {
      const request = route.request(), url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      const path = url.pathname.slice(api.length);
      if (path === "/me") return route.fulfill({ json: { id: 17, name: "Тест", role: "driver", verified: true, rating: null, rating_count: 0 } });
      if (path === "/requests/feed") {
        log.push(request.method() + " " + path + url.search);
        assert.equal(request.method(), "GET");
        assert(["", "?on_route=true"].includes(url.search));
        const along = url.search !== "";
        return route.fulfill({ json: along ? feedBody : [other], headers: along && partialHeader ? { "X-Yuldash-Partial": "1" } : {} });
      }
      if (path === "/driver/rides") {
        log.push(request.method() + " " + path + url.search);
        assert.equal(request.method(), "GET");
        assert(["", "?status=active"].includes(url.search));
        assert.equal(rides, null, "Only one driver lookup expected");
        rides = route;
        return;
      }
      if (path.startsWith("/requests/")) {
        errors.push("Unexpected request " + request.method() + " " + path);
        return route.fulfill({ status: 405, json: {} });
      }
      return route.fulfill({ json: [] }); // Unrelated app-shell reads and analytics.
    });
    const main = page.getByRole("main");
    const button = label => main.getByRole("button", { name: label, exact: true });
    const title = label => main.getByRole("heading", { name: label, exact: true });
    const readyAll = async () => {
      await main.getByRole("article").getByText("Уфа", { exact: true }).waitFor();
      assert.equal(await button(names.all).getAttribute("aria-pressed"), "true");
      assert.equal(await button(names.along).getAttribute("aria-pressed"), "false");
      assert.equal(await main.getByRole("status").count(), 0);
    };
    const chooseAlong = async (body, partial) => {
      feedBody = body;
      partialHeader = partial;
      await button(names.along).click();
      assert.equal(await button(names.along).getAttribute("aria-pressed"), "true");
      assert.equal(await button(names.all).getAttribute("aria-pressed"), "false");
    };
    const frames = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const reset = async label => { await button(label).click(); await readyAll(); };
    const ownReads = () => log.filter(line => line.startsWith("GET /driver/rides")).length;
    const isDriver = response => new URL(response.url()).pathname === api + "/driver/rides";
    await page.goto(origin + "/requests-feed");
    await readyAll();
    assert.deepEqual(await page.locator("html").evaluate(el => [el.lang, el.dataset.theme]), [language, theme]);
    const { prefs, ...legacyCard } = card;
    for (const withCard of [false, true]) {
      const start = log.length;
      await chooseAlong(withCard ? [legacyCard] : [], true);
      const status = main.getByRole("status"), expected = withCard ? names.partialRows : names.partialEmpty;
      await status.filter({ hasText: expected }).waitFor();
      assert.deepEqual(await status.allTextContents(), [expected]);
      assert.equal(await main.getByRole("article").count(), Number(withCard));
      assert.equal(await title(names.noRides).count() + await title(names.routeEmpty).count(), 0);
      if (withCard) {
        assert.equal(await main.getByRole("article").getByText("Сибай", { exact: true }).count(), 1);
        const timing = language === "ru" ? "Время по договорённости" : "Ваҡытты килешеп";
        await main.getByRole("article").getByText(timing, { exact: true }).waitFor();
        await button(names.respond).click();
        const dialog = page.getByRole("dialog", { name: language === "ru" ? "Твой отклик" : "Яуабың" });
        await dialog.waitFor();
        await page.keyboard.press("Escape");
        await dialog.waitFor({ state: "hidden" });
      }
      await reset(withCard ? names.all : names.back);
      assert.equal(ownReads(), 0, "A partial answer cannot establish the absence of driver rides");
      cases.push({ scenario: withCard ? "partial-card" : "partial-empty", status: expected,
        action: withCard ? names.respond : names.back, requests: log.slice(start) });
    }
    for (const outcome of ["no-rides", "active", "legacy-active", "http-error", "malformed", "change-filter"]) {
      const start = log.length, before = ownReads();
      const request = page.waitForRequest(isDriver);
      await chooseAlong([], false);
      await request;
      await title(names.routeEmpty).waitFor();
      assert(await button(names.back).isEnabled());
      assert.equal(await main.getByRole("status").count(), 0);
      const held = rides;
      assert(held, "Driver lookup must still be held when the fallback is visible");
      rides = null;
      if (outcome === "change-filter") {
        await reset(names.back);
        await held.fulfill({ json: [] }); // The original filter has already been left.
        await frames();
        await readyAll();
        assert.equal(await title(names.noRides).count(), 0);
      } else {
        const response = page.waitForResponse(isDriver);
        const responses = { active: { items: [{ status: "active" }] }, "legacy-active": [{ id: 17 }], malformed: {} };
        const body = responses[outcome] ?? [];
        await held.fulfill({ status: outcome === "http-error" ? 503 : 200, json: body });
        await (await response).finished();
        await frames();
        await title(outcome === "no-rides" ? names.noRides : names.routeEmpty).waitFor();
        assert.equal(await button(names.retry).count(), 0);
        await reset(names.back);
      }
      assert.equal(ownReads(), before + 1);
      cases.push({ scenario: outcome, visibleWhileHeld: names.routeEmpty,
        afterRelease: outcome === "change-filter" ? names.all : outcome === "no-rides" ? names.noRides : names.routeEmpty,
        requests: log.slice(start) });
    }
    const start = log.length, before = ownReads();
    await chooseAlong({}, false);
    await title(names.error).waitFor();
    await button(names.retry).waitFor();
    assert.equal(await main.getByRole("status").count(), 0);
    feedBody = { items: [{ ...card, prefs: null }], _partial: true };
    await button(names.retry).click();
    await main.getByRole("status").filter({ hasText: names.partialRows }).waitFor();
    assert(await button(names.respond).isEnabled());
    assert.equal(await button(names.along).getAttribute("aria-pressed"), "true");
    assert.equal(ownReads(), before);
    cases.push({ scenario: "malformed-feed-retry", error: names.error, retry: names.retry, recovered: names.partialRows, requests: log.slice(start) });
    assert.deepEqual(errors, []);
    return { language, theme, cases };
  } finally { await context.close(); }
}

let browser;
try {
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined,
    args: ["--disable-background-networking", "--no-proxy-server",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] });
  const results = [];
  for (const language of ["ru", "ba"]) for (const theme of ["light", "dark"]) {
    results.push(await matrixCell(browser, language, theme));
  }
  console.log(JSON.stringify({ browser: browser.version(), transport: "intercepted HTTP fixtures", results }, null, 2));
} finally {
  await browser?.close();
  await server.close();
}
