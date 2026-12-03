// Build with VITE_API_BASE=/__v52_timetable npm run build.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const api = "/__v52_timetable";
const departure = "2030-04-10T23:40";
const nextDay = "2030-04-11T00:15";
const stops = [
  { id: 40, name_ru: "Баймак", name_ba: "Баймаҡ", kind: "city", region: "Башкортостан" },
  { id: 41, name_ru: "Темясово", name_ba: "Тәмәс", kind: "village", region: "Башкортостан" },
];
const fixtureRide = {
  id: 81, driver_id: 19, status: "active", category: "regular", from_city: "Сибай", to_city: "Уфа",
  depart_at: departure + "+05:00", seats_total: 3, seats_left: 3, price: 500, driver_name: "Тест",
  driver_rating: 5, driver_verified: true, terms_version: 0,
};

async function run(browser, lang, theme) {
  const ru = lang === "ru";
  const firstStop = ru ? "Баймак" : "Баймаҡ";
  const secondStop = ru ? "Темясово" : "Тәмәс";
  const posted = [];
  const edits = [];
  const paths = [];
  const pageErrors = [];
  const ride = { ...fixtureRide, waypoints: firstStop + " | " + secondStop, stop_boarding_minutes: [19, 35] };
  let passenger = false;
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, timezoneId: "Asia/Yekaterinburg", viewport: { width: 390, height: 840 },
  });
  try {
    await context.addInitScript(({ lang, theme }) => {
      const subject = sessionStorage.getItem("synthetic-timetable-passenger") ? "31" : "19";
      const token = "e30." + btoa(JSON.stringify({ sub: subject })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-timetable");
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
      paths.push(request.method() + " " + path);
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: { id: passenger ? 31 : 19,
        role: passenger ? "passenger" : "driver", verified: true, created_at: "2026-10-01T08:00:00" } });
      if (path === "/settlements") return route.fulfill({ json: { items: stops } });
      if (path === "/driver/rides") return route.fulfill({ json: [ride] });
      if (path === "/driver/pay-settings") return route.fulfill({ json: { methods: ["cash"], updated_at: null } });
      if (path === "/rides/81/tips") return route.fulfill({ json: { all_good: true, tips: [] } });
      if (path === "/rides/commands/v1" && request.method() === "POST") {
        posted.push(request.postDataJSON());
        return route.fulfill({ json: ride });
      }
      if (path === "/rides/81") return route.fulfill({ json: ride });
      if (path === "/rides/81/edit" && request.method() === "POST") {
        const change = request.postDataJSON();
        edits.push(change);
        ride.stop_boarding_minutes = change.stop_boarding_minutes;
        ride.terms_version += 1;
        return route.fulfill({ json: ride });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.on("pageerror", error => pageErrors.push(error.message));
    page.setDefaultTimeout(8000);
    await page.goto(origin + "/create-ride");
    await page.getByLabel(ru ? "Откуда" : "Ҡайҙан", { exact: true }).fill("Сибай");
    await page.getByLabel(ru ? "Куда" : "Ҡайҙа", { exact: true }).fill("Уфа");
    await page.getByLabel(ru ? "Когда выезжаешь" : "Ҡасан сығаһың").fill(departure);
    const add = page.getByRole("button", { name: ru ? "Добавить остановку" : "Туҡталыш өҫтәү" });
    await add.click();
    const inputs = page.locator('input[aria-describedby="create-ride-stops-rule"]');
    await inputs.nth(0).fill(firstStop);
    await page.getByRole("option", { name: new RegExp(firstStop) }).click();
    await add.click();
    await inputs.nth(1).fill(secondStop);
    await page.getByRole("option", { name: new RegExp(secondStop) }).click();
    await page.getByLabel(firstStop, { exact: true }).fill("2030-04-10T23:59");
    await page.getByLabel(secondStop, { exact: true }).fill(nextDay);
    await page.waitForFunction(value => Object.keys(localStorage).some(key =>
      key.startsWith("yuldash.draft.") && localStorage.getItem(key)?.includes(value)), nextDay);
    await page.reload();
    const afterReload = page.getByLabel(secondStop, { exact: true });
    await afterReload.waitFor();
    assert.equal(await afterReload.inputValue(), nextDay);
    assert.equal(await page.getByLabel(firstStop, { exact: true }).inputValue(), "2030-04-10T23:59");
    const submit = page.getByRole("button", { name: ru ? "Опубликовать" : "Баҫтырырға", exact: true });
    try {
      const [response] = await Promise.all([
        page.waitForResponse(reply => reply.url() === origin + api + "/rides/commands/v1"),
        submit.click(),
      ]);
      assert.equal(response.status(), 200);
    } catch (error) {
      throw new Error("Publication: " + (await page.locator(".auth__error").allTextContents()).join(" / ") +
        "\nRequests: " + paths.join(", "), { cause: error });
    }
    assert.equal(posted.length, 1);
    assert.deepEqual(posted[0].stop_boarding_minutes, [19, 35]);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);

    await page.goto(origin + "/driver");
    try {
      await page.getByRole("button", { name: ru ? "Исправить поездку" : "Сәфәрҙе төҙәтеү", exact: true }).click();
    } catch (error) {
      throw new Error("Edit screen: " + (await page.locator("body").innerText()).slice(0, 1400) +
        "\nErrors: " + pageErrors.join(" / ") + "\nRequests: " + paths.join(", "), { cause: error });
    }
    const editStop = page.getByLabel(secondStop, { exact: true });
    assert.equal(await editStop.inputValue(), nextDay);
    await editStop.fill("2030-04-11T00:20");
    const save = page.locator(".act-card").filter({ has: editStop })
      .getByRole("button", { name: ru ? "Сохранить" : "Һаҡлау", exact: true });
    const [edited] = await Promise.all([
      page.waitForResponse(reply => reply.url() === origin + api + "/rides/81/edit"),
      save.click(),
    ]);
    assert.equal(edited.status(), 200);
    assert.deepEqual(edits, [{ stop_boarding_minutes: [19, 40], expected_terms_version: 0 }]);

    passenger = true;
    await page.evaluate(() => {
      localStorage.clear();
      sessionStorage.setItem("synthetic-timetable-passenger", "yes");
    });
    await page.goto(origin + "/rides/81");
    await page.getByRole("radio", { name: new RegExp(secondStop + ".*11\\.04\\.2030, 00:20") }).waitFor();
    console.log(lang, theme, "черновик, публикация, правка и показ посадки после полуночи прошли");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      await run(browser, lang, theme);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
