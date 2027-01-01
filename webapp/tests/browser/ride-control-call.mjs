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
    booking.minor_guardian_phone = guardian !== "hidden" ? "+7 (999) 000-33-44" : "";
  }
  let terms = { control_call_required: true, control_call_epoch: 3, control_call_wait_sec: 0 };
  const calls = [];
  const noShows = [];
  const contactEpochs = [];
  let blocked = false;
  let detailsReads = 0;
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
      window.syntheticDialAttempts = [];
      document.addEventListener("click", event => {
        const link = event.target.closest?.("a[href^='tel:']");
        if (link) {
          window.syntheticDialAttempts.push(link.getAttribute("href"));
          event.preventDefault();
        }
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
      if (path === "/bookings/47/control-call/contact" && request.method() === "GET") {
        contactEpochs.push(url.searchParams.get("epoch"));
        if (blocked) return route.fulfill({ status: 409, json: { detail: {
          code: "control_call_contact_unavailable", ru: "Связь по этой брони сейчас недоступна.",
          ba: "Был бронь буйынса бәйләнеш хәҙер мөмкин түгел.",
        } } });
        return route.fulfill({ json: {
          number: guardian === "ordinary" ? "+79990001122" : "+79990003344",
          guardian: guardian !== "ordinary",
        } });
      }
      if (path === "/bookings/47/details") {
        detailsReads++;
        return route.fulfill({ json: blocked ? { ...booking, minor_guardian_phone: "", minor_guardian_name: "" } : booking });
      }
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
    if (guardian.startsWith("card-")) {
      const card = page.locator("button.info-row--link").filter({ hasText: ru ? "Взрослый" : "Оло кеше" });
      await card.waitFor();
      assert.equal(await card.getAttribute("href"), null);
      const beforeDial = detailsReads;
      blocked = guardian === "card-blocked";
      await card.click();
      if (blocked) {
        await page.getByText(ru ? "Не удалось открыть контакт. Попробуй ещё раз."
          : "Бәйләнеште асып булманы. Ҡабатлап ҡара.", { exact: true }).waitFor();
        await card.waitFor({ state: "detached" });
        assert.deepEqual(await page.evaluate(() => window.syntheticDialAttempts), []);
      } else {
        await page.waitForFunction(() => window.syntheticDialAttempts.length === 1);
        assert.deepEqual(await page.evaluate(() => window.syntheticDialAttempts), ["tel:+79990003344"]);
      }
      assert.ok(detailsReads > beforeDial);
      assert.deepEqual(contactEpochs, []);
      assert.equal(await confirm.count(), 0);
      assert.deepEqual(calls, []);
      console.log(lang, theme, guardian, "ordinary contact checks fresh details before dialing");
      return;
    }
    assert.equal(await confirm.count(), 0);
    assert.equal(await absent.count(), 0);
    await control.click();
    const passenger = page.getByRole("button", { name: ru ? "Позвонить пассажиру" : "Юлсыға шылтыратыу", exact: true });
    const adult = page.getByRole("button", { name: ru ? "Позвонить взрослому" : "Оло кешегә шылтыратырға", exact: true });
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
    const dial = guardian === "ordinary" ? passenger : adult;
    await dial.waitFor();
    assert.equal(await dial.getAttribute("href"), null);
    assert.deepEqual(contactEpochs, []);
    blocked = guardian === "blocked";
    await dial.click();
    if (blocked) {
      await page.getByText(ru ? "Связь по этой брони сейчас недоступна."
        : "Был бронь буйынса бәйләнеш хәҙер мөмкин түгел.", { exact: true }).waitFor();
      assert.deepEqual(contactEpochs, ["3"]);
      assert.deepEqual(await page.evaluate(() => window.syntheticDialAttempts), []);
      assert.equal(await confirm.count(), 0);
      assert.deepEqual(calls, []);
      console.log(lang, theme, "block after preparation; no dial and no confirmation");
      return;
    }
    await confirm.waitFor();
    assert.deepEqual(contactEpochs, ["3"]);
    assert.deepEqual(await page.evaluate(() => window.syntheticDialAttempts),
      [guardian === "visible" ? "tel:+79990003344" : "tel:+79990001122"]);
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
      for (const guardian of ["ordinary", "visible", "hidden", "blocked", "card-allowed", "card-blocked"])
        await verify(browser, lang, theme, guardian);
} finally {
  await browser?.close();
  server.httpServer.closeAllConnections();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
