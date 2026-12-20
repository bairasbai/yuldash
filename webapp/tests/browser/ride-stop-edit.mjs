// Build with VITE_API_BASE=/__v52_stop_edit npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false,
  build: { outDir: process.env.V52_STOP_EDIT_DIST ?? "dist" },
  preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const api = "/__v52_stop_edit";
const abortOnly = process.argv.includes("--abort-only");

function isFinalStopLookup(request) {
  const url = new URL(request.url());
  return url.origin === origin && url.pathname === api + "/settlements" && url.searchParams.get("limit") === "30";
}
console.log(JSON.stringify({ owner: "RS-15 PWA browser fixture", pid: process.pid, origin }));
const towns = [
  { id: 1, name_ru: "Баймак", name_ba: "Баймаҡ", region: "Башкортостан", kind: "city" },
  { id: 2, name_ru: "Темясово", name_ba: "Тәмәс", region: "Башкортостан", kind: "village" },
  { id: 3, name_ru: "Ургаза", name_ba: "Урғаҙа", region: "Башкортостан", kind: "village" },
];

async function verify(browser, lang, theme, outcome) {
  const ru = lang === "ru";
  const labels = (r, b) => ru ? r : b;
  const name = (town) => ru ? town.name_ru : town.name_ba;
  const posted = [];
  const firstVersion = "a".repeat(64);
  const laterVersion = "b".repeat(64);
  const needsConsent = ["confirm", "offer-change"].includes(outcome);
  const freshToken = "e30." + Buffer.from('{"sub":"19"}').toString("base64url") + ".refreshed";
  let refreshCalls = 0;
  const pageErrors = [];
  const initial = towns.slice(0, 2).map(name).join(" | ");
  let ride = {
    id: 84, driver_id: 19, status: "active", category: "regular", from_city: "Сибай", to_city: "Акъяр",
    depart_at: "2030-04-10T12:00+05:00", seats_total: 3, seats_left: 3, price: 500,
    driver_name: "Тест", driver_rating: 5, driver_verified: true, terms_version: 7, waypoints: initial,
    can_edit_stops: outcome === "hidden" ? null : outcome !== "booked", can_edit_stop_timetable: false,
    stop_prices: [], stop_boarding_minutes: [],
  };
  let reconciliationReads = 0;
  let finalLookups = 0;
  const paths = [];
  let page;
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, timezoneId: "Asia/Yekaterinburg", viewport: { width: 390, height: 844 },
  });
  try {
    await context.addInitScript(({ lang, theme }) => {
      const token = "e30." + btoa(JSON.stringify({ sub: "19" })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-ride-stop-edit");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      const path = url.pathname.slice(api.length);
      paths.push(request.method() + " " + path);
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: {
        id: 19, role: "driver", verified: true, created_at: "2026-10-01T08:00:00",
      } });
      if (path === "/auth/refresh" && outcome === "auth") {
        refreshCalls++;
        return route.fulfill({ json: { access_token: freshToken, refresh_token: "local-refreshed-session" } });
      }
      if (path === "/driver/rides") {
        // A cabinet refresh after the form closes is separate from reconciliation.
        if (posted.length && page && await page.locator("form.act-card").count()) reconciliationReads++;
        if (outcome === "auth" && posted.length &&
            request.headers().authorization !== "Bearer " + freshToken) return route.fulfill({ status: 401 });
        return route.fulfill({ json: [ride] });
      }
      if (path === "/driver/bank-recipient") return route.fulfill({ status: 404, json: { detail: "Fixture" } });
      if (path === "/driver/status") return route.fulfill({ json: { docs_status: "approved", online: true } });
      if (path === "/driver/pay-settings") return route.fulfill({ json: { methods: ["cash"], updated_at: null } });
      if (path === "/settlements") {
        if (isFinalStopLookup(request)) {
          finalLookups++;
          if (outcome === "leave-during-validation") return;
        }
        return route.fulfill({ json: { items: towns } });
      }
      if (path === "/rides/84/tips") return route.fulfill({ json: { all_good: true, tips: [] } });
      if (path === "/rides/84") return route.fulfill({ json: ride });
      if (path === "/rides/84/edit" && request.method() === "POST") {
        const changed = request.postDataJSON();
        posted.push(changed);
        if (outcome === "auth" && posted.length === 1) return route.fulfill({ status: 401 });
        if ((needsConsent && posted.length === 1) || (outcome === "offer-change" && posted.length === 3)) {
          return route.fulfill({ status: 409, json: { detail: {
            code: "ride_stops_offers_open", offers_count: posted.length === 1 ? 2 : 3,
            open_offers_version: posted.length === 1 ? firstVersion : laterVersion,
            ru: "Закрыть открытые отклики?", ba: "Асыҡ яуаптарҙы ябырғамы?",
          } } });
        }
        if (outcome === "offer-change" && posted.length === 2) {
          return route.fulfill({ status: 409, json: { detail: {
            code: "ride_stops_offers_changed", ru: "Отклики изменились.", ba: "Яуаптар үҙгәрҙе.",
          } } });
        }
        if (outcome === "stale" && posted.length === 1) {
          ride = { ...ride, terms_version: 8 };
          return route.fulfill({ status: 409, json: { detail: { code: "ride_terms_changed", ru: "Условия изменились.", ba: "Шарттар үҙгәрҙе." } } });
        }
        if (changed.waypoints != null) {
          const stops = changed.waypoints.split(" | ");
          ride = { ...ride, waypoints: changed.waypoints, terms_version: ride.terms_version + 1,
            stop_prices: changed.stop_prices.map((price, index) => ({ stop: stops[index], price })),
            stop_boarding_minutes: changed.stop_boarding_minutes };
        } else {
          ride = { ...ride, comment: changed.comment };
        }
        if (outcome === "lost") return route.abort("failed");
        if (outcome === "body") return route.fulfill({ status: 200, contentType: "application/json", body: '{"id":' });
        return route.fulfill({ json: ride });
      }
      return route.fulfill({ json: path === "/config/features" ? { rides: true } : [] });
    });
    page = await context.newPage();
    page.setDefaultTimeout(12000);
    page.on("pageerror", error => pageErrors.push(error.message));
    await page.goto(origin + "/driver");
    await page.getByRole("button", { name: labels("Изменить цену и комментарий", "Хаҡ һәм аңлатма үҙгәртеү"), exact: true }).waitFor();
    const open = page.getByRole("button", { name: labels("Изменить остановки", "Туҡталыштарҙы үҙгәртеү"), exact: true });
    if (outcome === "hidden" || outcome === "booked") {
      if (outcome === "hidden") assert.equal(await open.count(), 0);
      else assert.equal(await open.isDisabled(), true);
      assert.deepEqual(posted, []);
      return;
    }
    await open.click();
    const form = page.locator("form.act-card");
    const stops = form.getByRole("textbox", { name: labels("Остановка по пути", "Юл ыңғайындағы туҡталыш"), exact: true });
    if (outcome === "leave-during-validation") {
      const save = form.getByRole("button", { name: labels("Сохранить", "Һаҡлау"), exact: true });
      await Promise.all([page.waitForRequest(isFinalStopLookup), save.click()]);
      const leave = page.getByRole("button", { name: new RegExp("^" + labels("Создать поездку", "Сәфәр булдырыу")) }).first();
      const [cancelled] = await Promise.all([
        page.waitForEvent("requestfailed", { predicate: isFinalStopLookup, timeout: 5000 }),
        page.waitForURL(origin + "/create-ride"),
        leave.click(),
      ]);
      assert.match(cancelled.failure()?.errorText ?? "", /ERR_ABORTED/);
      assert.equal(await form.count(), 0);
      assert.equal(finalLookups, 1);
      assert.deepEqual(posted, []);
      assert.equal(ride.waypoints, initial);
      assert.deepEqual(pageErrors, []);
      console.log(lang, theme, outcome, "cancelled one lookup, zero POST");
      return;
    }
    await form.getByRole("button", { name: labels("Добавить остановку", "Туҡталыш өҫтәү"), exact: true }).click();
    await stops.last().fill(name(towns[2]));
    await form.getByRole("option", { name: new RegExp(name(towns[2])) }).click();
    await form.getByRole("button", { name: labels("Выше", "Өҫкә"), exact: true }).last().click();
    await form.getByRole("button", { name: labels("Убрать остановку", "Туҡталышты алып ташлау"), exact: true }).first().click();
    const prices = outcome === "prices" ? [140, 290] : [];
    if (prices.length) {
      await form.getByRole("checkbox", { name: labels("Назначить цены остановок", "Туҡталыш хаҡтарын билдәләү") }).check();
      const inputs = form.getByRole("textbox", { name: labels("Цена до остановки, ₽", "Туҡталышҡа тиклем хаҡ, ₽") });
      for (const [index, price] of prices.entries()) await inputs.nth(index).fill(String(price));
    }
    const save = form.getByRole("button", { name: labels("Сохранить", "Һаҡлау"), exact: true });
    await save.click();
    const command = { waypoints: [name(towns[2]), name(towns[1])].join(" | "), stop_prices: prices,
      stop_boarding_minutes: [], expected_terms_version: 7 };
    const confirm = form.getByRole("button", {
      name: labels("Закрыть отклики и сохранить", "Яуаптарҙы ябырға һәм һаҡларға"), exact: true,
    });
    const firstConsent = { ...command, drop_offers: true, open_offers_version: firstVersion };
    if (needsConsent) {
      await form.getByText(labels("Открытых откликов — 2.", "Асыҡ яуаптар һаны — 2."), { exact: false }).waitFor();
      assert.deepEqual(posted, [command]);
      await confirm.click();
      if (outcome === "offer-change") {
        await form.getByText(labels("Проверь свои изменения", "үҙгәртеүҙәреңде тикшер"), { exact: false }).waitFor();
        assert.deepEqual(posted, [command, firstConsent]);
        assert.equal(ride.waypoints, initial);
        await save.click();
        await form.getByText(labels("Открытых откликов — 3.", "Асыҡ яуаптар һаны — 3."), { exact: false }).waitFor();
        assert.deepEqual(posted, [command, firstConsent, command]);
        await confirm.click();
      }
    } else if (outcome === "stale" || outcome === "auth") {
      await form.getByText(labels("Проверь свои изменения", "үҙгәртеүҙәреңде тикшер"), { exact: false }).waitFor();
      assert.deepEqual(posted, [command]);
      assert.equal(await stops.first().inputValue(), name(towns[2]));
      if (outcome === "auth") assert.equal(refreshCalls, 1);
      await save.click();
    }
    await open.waitFor();
    const attempts = {
      "confirm": [command, firstConsent],
      "offer-change": [command, firstConsent, command, { ...firstConsent, open_offers_version: laterVersion }],
      "stale": [command, { ...command, expected_terms_version: 8 }],
      "auth": [command, command],
    }[outcome] ?? [command];
    assert.deepEqual(posted, attempts);
    assert.equal(reconciliationReads > 0, ["lost", "body", "stale", "offer-change", "auth"].includes(outcome));
    assert.equal(ride.waypoints, command.waypoints);
    if (outcome === "prices") {
      await page.getByRole("button", { name: "Изменить цену и комментарий", exact: true }).click();
      const regularEdit = page.locator(".act-card").filter({ hasText: "Исправить поездку" });
      await regularEdit.getByRole("textbox", { name: "Комментарий", exact: true }).fill("Уточнил ориентир.");
      await regularEdit.getByRole("button", { name: "Сохранить", exact: true }).click();
      await open.waitFor();
      assert.deepEqual(posted, [command, { comment: "Уточнил ориентир.", expected_terms_version: 8 }]);
      assert.deepEqual(ride.stop_prices.map(item => item.price), prices);
    }
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    assert.deepEqual(pageErrors, []);
    console.log(lang, theme, outcome, "saved", posted.length, "POST", reconciliationReads, "reconciliation GET");
  } catch (error) {
    console.error(JSON.stringify({ lang, theme, outcome, path: page && new URL(page.url()).pathname,
      paths, pageErrors, buttons: page && await page.getByRole("button").allTextContents() }));
    throw error;
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH,
    args: ["--disable-background-networking", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] });
  for (const lang of ["ru", "ba"]) {
    for (const theme of ["light", "dark"]) await verify(browser, lang, theme, "leave-during-validation");
  }
  if (!abortOnly) {
    await verify(browser, "ru", "light", "confirm");
    await verify(browser, "ba", "dark", "offer-change");
    await verify(browser, "ru", "light", "auth");
    await verify(browser, "ba", "dark", "lost");
    await verify(browser, "ru", "dark", "stale");
    await verify(browser, "ba", "light", "save");
    await verify(browser, "ru", "light", "prices");
    await verify(browser, "ba", "dark", "body");
    await verify(browser, "ru", "light", "hidden");
    await verify(browser, "ba", "dark", "booked");
  }
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
