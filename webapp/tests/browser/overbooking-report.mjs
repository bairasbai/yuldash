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

async function detourScenario(browser, lang, theme) {
  const t = (ru, ba) => lang === "ru" ? ru : ba;
  const draft = "Высадили у поворота перед остановкой.";
  const offboardCancellation = lang === "ru" && theme === "dark";
  const kind = offboardCancellation ? "pickup" : "dropoff";
  const first = { kind, proposal_id: "first-agreement", proposal_version: 2 };
  const updated = { kind, proposal_id: "updated-agreement", proposal_version: 4 };
  const pickup = { kind: "pickup", proposal_id: "pickup", proposal_version: 1 };
  const openedId = 91;
  const choices = agreement => offboardCancellation ? [agreement] : [pickup, agreement];
  let reportOptions = choices(first);
  let status = theme === "light" ? "onboard" : lang === "ru" ? "cancelled" : "done";
  let reportRecorded = false;
  let refuseRefresh = false;
  const writes = [];
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 390, height: 840 },
  });
  try {
    await context.addInitScript(({ lang, theme }) => {
      const token = "e30." + btoa(JSON.stringify({ sub: "11" })).replace(/=+$/, "") + ".fixture";
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-detour");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      const method = request.method();
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return method === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") return route.fulfill({
        json: { id: 11, role: "passenger", verified: true, created_at: "2030-04-01T08:00:00Z" },
      });
      if (path === "/bookings/49/details") return route.fulfill({
        json: { ...booking, booking_id: 49, status, overbooking_report_driver_id: null,
          cancelled_in_transit: status === "cancelled" && !offboardCancellation, listing_hidden: false },
      });
      if (path === "/bookings/49/role") {
        if (refuseRefresh) return route.fulfill({ status: 503, json: { detail: "fixture refresh refusal" } });
        return route.fulfill({ json: {
          role: "passenger", status, peer_id: 19, driver_phase: "departed",
          cancelled_in_transit: status === "cancelled" && !offboardCancellation, problem_report_sec: 240,
          ...(reportOptions.length > 0 ? { detour_report_options: reportOptions } : {}),
        } });
      }
      if (path === "/bookings/50/details") return route.fulfill({
        json: { ...booking, booking_id: 50, overbooking_report_driver_id: null, driver_name: "Другая бронь" },
      });
      if (path === "/bookings/50/role") return route.fulfill({
        json: { role: "passenger", peer_id: 27, status: "cancelled", driver_phase: "" },
      });
      if (path === "/incidents" && method === "POST") {
        const body = request.postDataJSON();
        writes.push(body);
        if (writes.length === 1) {
          return route.fulfill({ status: 409, json: { detail: {
            ru: "Соглашение обновилось.", ba: "Килешеү яңырҙы.", code: "detour_case_terms_changed",
          } } });
        }
        if (!reportRecorded) {
          reportRecorded = true;
          reportOptions = [];
          if (status === "onboard") status = "cancelled";
          return route.abort("failed");
        }
        return route.fulfill({ json: { id: openedId } });
      }
      if (path === `/incidents/${openedId}` && method === "GET") return route.fulfill({
        json: { id: openedId, my_role: "reporter", other_name: "Водитель", booking_id: 49,
          type: "rideshare_agreed_detour", status: "under_review", created_at: "2030-04-10T09:00:00Z",
          description: draft, evidence_urls: [], respondent_evidence_urls: [], detour_context: { kind } },
      });
      return method === "GET" ? route.fulfill({ json: [] }) : route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    await page.goto(origin + (offboardCancellation ? "/booking/49" : "/trip/49"));
    const form = page.getByRole("region", { name: t("Согласованный заезд", "Килешелгән өҫтәмә инеү") });
    const start = form.getByRole("button", { name: t("Сообщить о сорванном заезде", "Өҙөлгән өҫтәмә инеү тураһында хәбәр итеү") });
    const save = form.getByRole("button", { name: t("Открыть разбор", "Ҡарауҙы асыу") });
    const refresh = form.getByRole("button", { name: t("Обновить бронь", "Бронде яңыртыу") });
    const retry = form.getByRole("button", { name: t("Повторить отправку", "Ҡабат ебәреү") });
    const explanation = form.getByRole("textbox", { name: t("Как было", "Нисек булды") });
    const stop = form.getByRole("radio", { name: offboardCancellation
      ? t("Заезд для посадки", "Ултырыу өсөн өҫтәмә инеү")
      : t("Заезд для высадки", "Төшөү өсөн өҫтәмә инеү") });
    await start.click();
    assert.equal(await form.getByRole("radio").count(), choices(first).length);
    await explanation.fill(draft);
    assert.equal(await save.isDisabled(), true);
    await stop.click();
    await save.click();
    await form.getByText(t("Соглашение обновилось.", "Килешеү яңырҙы.")).waitFor();
    assert.equal(await explanation.inputValue(), draft);
    assert.equal(await stop.isDisabled(), true);
    assert.equal(await save.count(), 0);

    refuseRefresh = true;
    await refresh.click();
    await form.getByText(t("Не получилось обновить бронь. Попробуй ещё раз.",
      "Бронде яңыртып булманы. Тағы бер тапҡыр ҡара.")).waitFor();
    assert.equal(await stop.isDisabled(), true);
    assert.equal(writes.length, 1);
    refuseRefresh = false;
    reportOptions = choices(updated);
    await refresh.click();
    await save.waitFor();
    assert.equal(await explanation.inputValue(), draft);
    assert.equal(await stop.getAttribute("aria-checked"), "false");
    assert.equal(await save.isDisabled(), true);
    await stop.click();
    await save.click();
    await retry.waitFor();

    if (!offboardCancellation) {
      const closed = page.waitForResponse(response => response.url().endsWith("/bookings/49/role") && response.ok());
      await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      const live = await (await closed).json();
      assert.equal("detour_report_options" in live, false);
    }
    if (status === "cancelled" && !offboardCancellation) {
      await page.getByText(t("Поездку отменили в пути", "Сәфәр юлда кире алынды"), { exact: true }).waitFor();
    }
    assert.equal(await explanation.inputValue(), draft);
    assert.equal(writes.length, 2);
    await retry.click();
    await page.waitForURL(`**/incidents/${openedId}`);
    await page.getByText(draft, { exact: true }).waitFor();
    const payload = detour => ({ respondent_id: 19, booking_id: 49, type: "rideshare_agreed_detour", description: draft, detour });
    assert.deepEqual(writes, [payload(first), payload(updated), payload(updated)]);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);

    const otherBooking = page.waitForResponse(response => response.url().endsWith("/bookings/50/role") && response.ok());
    await page.goto(origin + "/trip/50");
    await otherBooking;
    assert.equal(await start.count(), 0);
    assert.equal(await retry.count(), 0);
    console.log("Detour intake", lang, theme, offboardCancellation ? "booking" : "trip",
      "explicit reselect, lost response and exact replay after the window closed");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"]) {
      await scenario(browser, lang, theme);
      await detourScenario(browser, lang, theme);
    }
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
