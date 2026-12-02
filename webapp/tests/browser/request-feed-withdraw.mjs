// Build with VITE_API_BASE=/__withdraw_api npm run build. In webapp, run
// node tests/browser/request-feed-withdraw.mjs [dist]. CHROMIUM_PATH can select an installed Chromium.
// REQUEST_FEED_SCREENSHOTS optionally captures the RU/light sparse card and its confirmation at 411×707 CSS px.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { checkCard, fullCard } from "./request-feed-withdraw/card.mjs";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__withdraw_api";
const accessToken = n => "fixture." + Buffer.from(JSON.stringify({ sub: "17", generation: n })).toString("base64url") + ".fixture";
const server = await preview({
  root, configFile: false, logLevel: "error", build: { outDir: resolve(root, process.argv[2] ?? "dist") },
  preview: { host: "127.0.0.1", port: 0 },
});
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const copy = {
  ru: {
    withdraw: "Отозвать", keep: "Оставить", pending: "Отзываем…", title: "Отозвать отклик?",
    sent: "Отклик отправлен", done: "Отклик отозван", along: "По пути", offer: "Предложить поездку",
    detail: "Пассажир больше не увидит твой отклик на «Уфа → Баймак».",
    conflict: "Пассажир уже принял отклик — отозвать нельзя.", failure: "Не удалось подтвердить отзыв. Проверь сеть и повтори.",
    expired: "Сессия истекла. Войди заново.", terms: "Предложение уже изменилось. Обнови отклики и проверь условия.",
  },
  ba: {
    withdraw: "Кире алыу", keep: "Ҡалдырыу", pending: "Кире алабыҙ…", title: "Яуапты кире аларғамы?",
    sent: "Яуап ебәрелде", done: "Яуап кире алынды", along: "Юл ыңғайында", offer: "Сәфәр тәҡдим итеү",
    detail: "Пассажир «Уфа → Баймак» яуабыңды башҡа күрмәйәсәк.",
    conflict: "Пассажир яуапты ҡабул иткән — кире алып булмай.", failure: "Яуаптың кире алыныуын раҫлап булманы. Сетте тикшереп ҡабатла.",
    expired: "Сессия бөттө. Яңынан ин.", terms: "Тәҡдим үҙгәргән инде. Яуаптарҙы яңырт та шарттарҙы тикшер.",
  },
};
const target = { id: 101, my_response_id: 7103, from_city: "Уфа", to_city: "Баймак",
  passenger_name: "Тест", seats: 2, prefs: [], responded: true, matched_ride_id: 31,
  matched_ride_from_city: null, matched_ride_to_city: null, matched_ride_depart_at: null };
const neighbor = { ...target, id: 102, my_response_id: 8104, from_city: "Сибай", to_city: "Акъяр" };
const legacy = { ...target, id: 103, my_response_id: null, from_city: "Белорецк" };
const malformed = { ...target, id: 104, responded: "false", from_city: "Учалы" };
const adjacent = [neighbor, legacy, malformed];

async function cell(browser, language, theme) {
  const t = copy[language];
  const ctx = await browser.newContext({ serviceWorkers: "block", colorScheme: theme, timezoneId: "Asia/Yekaterinburg",
    viewport: { width: 411, height: 707 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1.75 });
  let rows = [target, ...adjacent], history = [], historyStatus = 200, held;
  let refreshCount = 0, requireNewTokenForFeed = false;
  const traffic = [], checks = [], errors = [];
  try {
    await ctx.addInitScript(({ language, theme, token }) => {
      localStorage.setItem("yuldash.lang", language);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "withdraw-scenario");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { language, theme, token: accessToken(0) });
    await ctx.routeWebSocket("**/*", socket => socket.close());
    await ctx.route("**/*", async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return route.continue();
      const path = url.pathname.slice(api.length);
      if (path === "/auth/refresh" && req.method() === "POST") {
        refreshCount++;
        traffic.push("POST " + path);
        return route.fulfill({ json: { access_token: accessToken(refreshCount), refresh_token: "fresh-refresh-" + refreshCount } });
      }
      if (path === "/me") return route.fulfill({ json: { id: 17, name: "Тест", role: "driver", verified: true } });
      if (path === "/requests/feed" && req.method() === "GET") {
        traffic.push("GET " + path + url.search);
        if (requireNewTokenForFeed && req.headers().authorization !== "Bearer " + accessToken(1)) {
          return route.fulfill({ status: 401, json: {} });
        }
        return route.fulfill({ json: rows });
      }
      if (path === "/responses/mine" && req.method() === "GET") {
        traffic.push("GET " + path);
        return route.fulfill({ status: historyStatus, json: history });
      }
      if (path === "/responses/" + target.my_response_id && req.method() === "DELETE" && !held && !req.postData()) {
        traffic.push("DELETE " + path);
        held = route;
        return;
      }
      if (path.startsWith("/requests/") || path.startsWith("/responses/")) {
        errors.push(req.method() + " " + path);
        return route.fulfill({ status: 405, json: {} });
      }
      return route.fulfill({ json: [] });
    });
    const page = await ctx.newPage();
    page.setDefaultTimeout(7000);
    page.on("pageerror", err => errors.push(err.message));
    const button = (scope, name) => scope.getByRole("button", { name, exact: true });
    const card = city => page.getByRole("article").filter({ hasText: city });
    const first = card(target.from_city), second = card(neighbor.from_city);
    const dialog = page.locator('[role="dialog"], [role="alertdialog"]').filter({ hasText: t.title });
    const deletePath = "DELETE /responses/" + target.my_response_id;
    const feed = "GET /requests/feed", alongFeed = feed + "?on_route=true", mine = "GET /responses/mine";
    const stale = { ...target, responded: false, my_response_id: null };
    const saved = { id: target.my_response_id, request_id: target.id };
    const reset = async () => {
      rows = [target, ...adjacent];
      await page.reload();
      await open();
    };
    const go = async () => {
      await page.goto(origin + "/requests-feed");
      await second.waitFor();
      assert.deepEqual(await page.locator("html").evaluate(el => [el.lang, el.dataset.theme]), [language, theme]);
    };
    const open = async () => {
      await button(first, t.withdraw).click();
      await dialog.getByText(t.detail, { exact: true }).waitFor();
      assert(await button(dialog, t.keep).evaluate(el => el === document.activeElement));
    };
    const submit = async () => {
      const requested = page.waitForRequest(req => req.method() === "DELETE");
      // Two synchronous activations also exercise the interval before a React rerender.
      await button(dialog, t.withdraw).evaluate(el => { el.click(); el.click(); });
      await requested;
      assert(await button(dialog, t.pending).isDisabled());
      assert(await button(dialog, t.keep).isDisabled());
      await page.keyboard.press("Escape");
      await page.mouse.click(3, 3);
      assert(await dialog.isVisible());
      assert(held);
      const route = held;
      held = undefined;
      return route;
    };

    await go();
    assert.equal(await button(first, t.withdraw).count(), 1, "Own sent card has no withdrawal action");
    await first.getByText(t.sent, { exact: true }).waitFor();
    assert.equal(await button(card(legacy.from_city), t.withdraw).count(), 0);
    assert.equal(await button(card(malformed.from_city), t.withdraw).count(), 0);
    await button(page, t.along).click();
    await page.waitForFunction(label => [...document.querySelectorAll("button")].some(el => el.textContent === label && el.getAttribute("aria-pressed") === "true"), t.along);
    await open();
    await button(dialog, t.keep).click();
    await dialog.waitFor({ state: "hidden" });
    assert(await button(first, t.withdraw).evaluate(el => el === document.activeElement));
    for (const cancel of [() => page.keyboard.press("Escape"), () => page.mouse.click(3, 3)]) {
      await open();
      await cancel();
      await dialog.waitFor({ state: "hidden" });
      assert(await button(first, t.withdraw).evaluate(el => el === document.activeElement));
    }
    assert.deepEqual(traffic, [feed, alongFeed]);
    checks.push({ scenario: "cancel-button-escape-backdrop", mutations: 0 });

    await open();
    const failed = await submit();
    // A withdrawn row for another request cannot attest to this deletion.
    history = [{ ...saved, request_id: neighbor.id, status: "withdrawn" }];
    await failed.abort("failed");
    await page.getByText(t.failure, { exact: true }).waitFor();
    assert(await dialog.isVisible());
    assert(await button(dialog, t.withdraw).isEnabled());
    assert.deepEqual(traffic, [feed, alongFeed, deletePath, mine]);
    const successful = await submit();
    rows = [stale, ...adjacent];
    await successful.fulfill({ json: { ok: true } });
    await page.getByText(t.done, { exact: true }).waitFor();
    await button(first, t.offer).waitFor();
    assert.equal(await button(first, t.withdraw).count(), 0);
    assert(await button(second, t.withdraw).isEnabled());
    assert.equal(await button(page, t.along).getAttribute("aria-pressed"), "true");
    assert.deepEqual(traffic, [feed, alongFeed, deletePath, mine, deletePath, alongFeed]);
    const recoveryTrace = traffic.slice();
    await page.reload();
    await button(first, t.offer).waitFor();
    await second.getByText(t.sent, { exact: true }).waitFor();
    assert(await button(second, t.withdraw).isEnabled());
    checks.push({ scenario: "error-manual-retry-and-reopen", requests: recoveryTrace, afterReload: traffic.at(-1) });

    for (const [code, message] of [["response_already_accepted", t.conflict], ["response_terms_changed", t.terms]]) {
      await reset();
      const start = traffic.length;
      const conflict = await submit();
      rows = code === "response_already_accepted" ? adjacent : [target, ...adjacent];
      const terms = code === "response_terms_changed";
      await conflict.fulfill({ status: 409, json: { detail: { code,
        ru: terms ? copy.ru.terms : "Отклик уже принят — отозвать нельзя",
        ba: terms ? copy.ba.terms : "Яуап инде ҡабул ителгән — кире алып булмай" } } });
      await page.getByRole("status").filter({ hasText: message }).waitFor();
      await dialog.waitFor({ state: "hidden" });
      await button(second, t.withdraw).waitFor();
      assert.equal(await first.count(), terms ? 1 : 0);
      assert.deepEqual(traffic.slice(start), [deletePath, feed]);
      checks.push({ scenario: code, requests: traffic.slice(start) });
    }
    for (const status of ["withdrawn", "accepted"]) {
      await reset();
      const start = traffic.length;
      const unknown = await submit();
      history = [{ ...saved, status }];
      rows = status === "withdrawn" ? [stale, ...adjacent] : adjacent;
      if (status === "withdrawn") await unknown.abort("failed");
      else await unknown.fulfill({ json: { ok: false } }); // 2xx alone does not prove a withdrawal.
      await page.getByRole("status").filter({ hasText: status === "withdrawn" ? t.done : t.conflict }).waitFor();
      await dialog.waitFor({ state: "hidden" });
      await button(second, t.withdraw).waitFor();
      if (status === "withdrawn") assert(await button(first, t.offer).isVisible());
      else assert.equal(await first.count(), 0);
      assert.deepEqual(traffic.slice(start), [deletePath, mine, feed]);
      checks.push({ scenario: "reconciled-" + status, requests: traffic.slice(start) });
    }
    for (const [scenario, entries] of [
      ["missing-in-limited-history", []],
      ["damaged-history-with-matching-row", [null, { ...saved, status: "withdrawn" }]],
    ]) {
      await reset();
      const start = traffic.length;
      history = entries;
      await (await submit()).fulfill({ status: 503, json: {} });
      await dialog.getByRole("alert").filter({ hasText: t.failure }).waitFor();
      assert(await button(dialog, t.withdraw).isEnabled());
      await button(dialog, t.keep).click();
      await dialog.waitFor({ state: "hidden" });
      assert(await button(first, t.withdraw).isEnabled());
      assert.deepEqual(traffic.slice(start), [deletePath, mine]);
      checks.push({ scenario, requests: traffic.slice(start) });
    }
    // Prove the session really can refresh: first expire the ordinary feed GET and let it recover.
    requireNewTokenForFeed = true;
    const auth = traffic.length;
    await reset();
    assert.deepEqual(traffic.slice(auth), [feed, "POST /auth/refresh", feed]);
    const expired = traffic.length;
    await (await submit()).fulfill({ status: 401, json: {} });
    await dialog.getByRole("alert").filter({ hasText: t.expired }).waitFor();
    assert.deepEqual(traffic.slice(expired), [deletePath]);
    await button(dialog, t.keep).click();
    await dialog.waitFor({ state: "hidden" });
    checks.push({ scenario: "expired-withdraw-with-usable-refresh", requests: traffic.slice(expired) });

    await open();
    const readExpired = traffic.length;
    historyStatus = 401;
    await (await submit()).abort("failed");
    await dialog.getByRole("alert").filter({ hasText: t.failure }).waitFor();
    assert.deepEqual(traffic.slice(readExpired), [deletePath, mine]);
    assert.equal(refreshCount, 1);
    assert(await button(dialog, t.withdraw).isEnabled());
    checks.push({ scenario: "expired-verification-with-usable-refresh", requests: traffic.slice(readExpired) });
    // Compare what the browser actually received with the two rows used for the native screenshots.
    requireNewTokenForFeed = false;
    rows = [target, neighbor];
    async function reloadFixture(expected) {
      const [response] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === api + "/requests/feed" && r.request().method() === "GET"),
        page.reload(),
      ]);
      assert.equal(response.status(), 200);
      assert.deepEqual(await response.json(), expected);
    }
    await reloadFixture(rows);
    const sparseText = await checkCard(first, target, language, false);
    await checkCard(second, neighbor, language, false);
    const output = language === "ru" && theme === "light" && process.env.REQUEST_FEED_SCREENSHOTS;
    if (output) {
      await mkdir(output, { recursive: true });
      await page.evaluate(() => document.fonts.ready);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: resolve(output, "card-top.png"), animations: "disabled" });
      await first.evaluate(el => el.scrollIntoView({
        block: el.getBoundingClientRect().height <= innerHeight ? "center" : "end", behavior: "instant",
      }));
      const bounds = await first.boundingBox();
      for (const control of [first.getByText(t.sent, { exact: true }), button(first, t.withdraw)]) {
        const box = await control.boundingBox();
        assert(box && box.y >= 0 && box.y + box.height <= page.viewportSize().height);
      }
      await page.screenshot({ path: resolve(output, "card-withdraw.png"), animations: "disabled" });
      await button(first, t.withdraw).tap();
      await dialog.getByText(t.detail, { exact: true }).waitFor();
      await page.screenshot({ path: resolve(output, "dialog.png"), animations: "disabled" });
      await writeFile(resolve(output, "capture.json"), JSON.stringify({
        viewport: page.viewportSize(), dpr: await page.evaluate(() => window.devicePixelRatio), language, theme, bounds,
        response: rows, card: sparseText, dialog: await dialog.innerText(),
      }, null, 2) + "\n");
      await button(dialog, t.keep).tap();
      await dialog.waitFor({ state: "hidden" });
    }
    const before = traffic.length;
    await button(first, t.withdraw).focus();
    await page.keyboard.press("Enter");
    await dialog.getByText(t.detail, { exact: true }).waitFor();
    assert(await button(dialog, t.keep).evaluate(el => document.activeElement === el));
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    assert(await button(first, t.withdraw).evaluate(el => document.activeElement === el));
    assert.equal(traffic.length, before);
    checks.push({ scenario: "sparse-card-and-keyboard-withdrawal", text: sparseText });
    rows = [fullCard];
    await reloadFixture(rows);
    const populatedText = await checkCard(card(fullCard.from_city), fullCard, language, true);
    checks.push({ scenario: "populated-card-from-fastapi", text: populatedText });
    assert.deepEqual(errors, []);
    return { language, theme, checks };
  } catch (error) {
    throw new Error(language + "/" + theme + ": " + error.message + "\nRecorded HTTP: " + traffic.join(", "), { cause: error });
  } finally { await ctx.close(); }
}

let browser;
try {
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined,
    args: ["--disable-background-networking", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] });
  const runs = [];
  for (const language of ["ru", "ba"]) for (const theme of ["light", "dark"]) runs.push(await cell(browser, language, theme));
  console.log(JSON.stringify({ browser: browser.version(), transport: "controlled HTTP", runs }, null, 2));
} finally {
  await browser?.close();
  await server.close();
}
