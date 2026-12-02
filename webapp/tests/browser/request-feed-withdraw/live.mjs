// Invoked by stand.py after creating an isolated SQLite stand and building its PWA.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { preview } from "vite";
import { checkCard, fullCard } from "./card.mjs";
import { checkPwaStand, verifyPwaClient } from "../../../../tools/rideshare_e2e/lib/pwa-preflight.mjs";

const { chromium } = createRequire(import.meta.url)("playwright");
const web = "http://127.0.0.1:" + process.env.QA_WEB_PORT;
const api = "http://127.0.0.1:" + process.env.QA_API_PORT;
const stand = await checkPwaStand(web, api, process.env.VITE_API_BASE, api, process.env.STAND_DB);
const dist = resolve("dist");
const server = await preview({
  root: fileURLToPath(new URL("../../../", import.meta.url)), configFile: false,
  logLevel: "error", build: { outDir: dist },
  preview: { host: "127.0.0.1", port: Number(process.env.QA_WEB_PORT), strictPort: true },
});
const evidence = { stand: stand.runId, roles: [], stages: [], wire: [], unexpectedOrigins: [] };
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const reply = (page, path, method) => page.waitForResponse(r => r.url() === api + path && r.request().method() === method);
let browser;

async function login(name, phone, role) {
  const ctx = await browser.newContext({ serviceWorkers: "block", locale: "ru-RU", timezoneId: "Asia/Yekaterinburg", viewport: { width: 390, height: 844 } });
  await verifyPwaClient(ctx, stand, evidence.unexpectedOrigins);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  page.on("request", req => {
    const url = new URL(req.url());
    if (url.origin === api && /^\/(requests|responses)(\/|$)/.test(url.pathname)) {
      evidence.wire.push({ role, method: req.method(), path: url.pathname });
    }
  });
  await page.goto(web + "/login");
  await button(page, "Войти по номеру телефона").click();
  await page.getByRole("textbox", { name: "Номер телефона" }).fill(phone);
  const [challenge] = await Promise.all([reply(page, "/auth/request-code", "POST"), button(page, "Получить код").click()]);
  assert.equal(challenge.status(), 200);
  const code = (await challenge.json()).dev_code;
  assert.match(code, /^\d{6}$/);
  await page.getByRole("textbox", { name: "Имя", exact: true }).fill(name);
  await page.getByRole("textbox", { name: "Код из SMS" }).fill(code);
  const [verified] = await Promise.all([reply(page, "/auth/verify", "POST"), button(page, "Войти").click()]);
  assert.equal(verified.status(), 200);
  const id = (await verified.json()).user.id;
  assert(Number.isSafeInteger(id) && id > 0);
  await page.waitForURL(url => url.pathname !== "/login");
  evidence.roles.push({ role, id });
  return { page, id };
}

function fixture(phase, driver, passenger) {
  const script = fileURLToPath(new URL("stand.py", import.meta.url));
  const result = spawnSync(process.env.QA_PYTHON, ["-B", script, phase, stand.runId, String(driver), String(passenger)], {
    encoding: "utf8", timeout: 20000,
  });
  assert.equal(result.status, 0, result.stderr || result.error?.message);
  return JSON.parse(result.stdout);
}

async function passengerSees(page, requestId, responseIds) {
  const path = "/requests/" + requestId + "/responses";
  const [response] = await Promise.all([reply(page, path, "GET"), page.goto(web + path)]);
  assert.equal(response.status(), 200);
  const ids = (await response.json()).map(row => row.id);
  assert.deepEqual(ids, responseIds);
  if (ids.length) await page.getByText("Водитель проверки", { exact: true }).waitFor();
  else await page.getByRole("heading", { name: "Пока нет откликов" }).waitFor();
  return ids;
}

// Exercise the two trusted image origins in the signed-in driver UI using controlled feed rows.
async function checkPassengerAvatars(page) {
  const relative = "/media/qa-passenger-avatar.png";
  const addresses = [api + relative, web + "/media/page-passenger-avatar.png"];
  const rows = [relative, addresses[1], "https://unowned.invalid/photo.png"].map((value, index) => ({
    ...fullCard, id: 201 + index, passenger_name: "Фото " + (index + 1), passenger_avatar: value,
  }));
  const image = readFileSync(resolve(dist, "icon-192.png"));
  const requests = [];
  await page.route(api + "/requests/feed", route => route.fulfill({ json: rows }));
  for (const url of addresses) {
    await page.route(url, async route => {
      const request = route.request();
      requests.push({ url, method: request.method(), authorization: Boolean(await request.headerValue("authorization")) });
      await route.fulfill({ contentType: "image/png", body: image });
    });
  }
  await page.reload();
  const cardFor = row => page.getByRole("article").filter({ hasText: row.passenger_name });
  const decoded = [];
  for (const [index, url] of addresses.entries()) {
    const size = await cardFor(rows[index]).locator("img.sm-avatar").evaluate(async img => {
      await img.decode();
      return [img.currentSrc, img.naturalWidth, img.naturalHeight];
    });
    assert.deepEqual(size, [url, 192, 192]);
    decoded.push({ url, width: size[1], height: size[2] });
  }
  const placeholder = cardFor(rows[2]).locator(".sm-avatar");
  assert.equal(await placeholder.innerText(), "Ф");
  assert.equal(await cardFor(rows[2]).locator("img.sm-avatar").count(), 0);
  assert.deepEqual(requests.map(row => row.url).sort(), [...addresses].sort());
  assert(requests.every(row => row.method === "GET" && !row.authorization));
  return { decoded, requests, initial: "Ф" };
}

async function checkBrokenPassengerAvatars(page) {
  const missing = "/media/missing-passenger.png";
  const corrupt = "/media/corrupt-passenger.png";
  const replacement = "/media/replaced-passenger.png";
  const rows = [
    { ...fullCard, id: 204, passenger_name: "һылыу", passenger_avatar: missing },
    { ...fullCard, id: 205, passenger_name: "Айгөл", passenger_avatar: corrupt },
  ];
  // The same driver sees the same request IDs after refreshing the feed via its route filter.
  await page.route(api + "/requests/feed*", route => route.fulfill({ json: rows }));
  const requests = [];
  for (const [path, status, body] of [
    [missing, 404, ""], [corrupt, 200, "invalid image bytes"],
    [replacement, 200, readFileSync(resolve(dist, "icon-192.png"))],
  ]) {
    await page.route(api + path, async route => {
      const req = route.request();
      requests.push({ path, status, method: req.method(), authorization: Boolean(await req.headerValue("authorization")) });
      await route.fulfill({ status, contentType: "image/png", body });
    });
  }
  await page.addInitScript(missingPath => {
    document.addEventListener("error", event => {
      if (event.target instanceof HTMLImageElement && new URL(event.target.src).pathname === missingPath) {
        window.failedPassengerImage = event.target;
      }
    }, true);
  }, missing);
  await page.reload();
  const cardFor = row => page.getByRole("article").filter({ hasText: row.passenger_name });
  const initials = [];
  for (const row of rows) {
    const card = cardFor(row);
    await card.locator(".request-card__passenger").scrollIntoViewIfNeeded();
    await card.locator("span.sm-avatar").waitFor();
    initials.push(await card.locator("span.sm-avatar").innerText());
    assert.equal(await card.locator("img.sm-avatar").count(), 0);
  }
  assert.deepEqual(initials, ["Һ", "А"]);
  assert.deepEqual(requests.map(row => row.path).sort(), [missing, corrupt].sort());

  rows[0].passenger_avatar = replacement;
  await button(page, "По пути").click();
  const avatar = cardFor(rows[0]).locator("img.sm-avatar");
  await avatar.scrollIntoViewIfNeeded();
  const decoded = await avatar.evaluate(async image => {
    await image.decode();
    return [image.currentSrc, image.naturalWidth, image.naturalHeight];
  });
  assert.deepEqual(decoded, [api + replacement, 192, 192]);
  // Deliver a late error from the previous image after the replacement has decoded.
  await page.evaluate(() => {
    const old = window.failedPassengerImage;
    if (!(old instanceof HTMLImageElement) || old.isConnected) throw new Error("Expected the detached 404 image");
    old.dispatchEvent(new Event("error"));
  });
  assert.equal(await avatar.getAttribute("src"), api + replacement);
  assert.equal(requests.filter(row => row.path === replacement).length, 1);
  assert(requests.every(row => row.method === "GET" && !row.authorization));
  return { initials, replacedRequestId: rows[0].id, decoded, lateErrorKeptReplacement: true, requests };
}

try {
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined,
    args: ["--disable-background-networking", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] });
  evidence.browser = browser.version();
  const driver = await login("Водитель проверки", "+79990573101", "driver");
  const passenger = await login("Пассажир проверки", "+79990573102", "passenger");
  const page = driver.page;
  const neighbor = [7100, 102, driver.id, "offered"];
  assert.deepEqual(fixture("prepare", driver.id, passenger.id), [neighbor]);
  const card = city => page.getByRole("article").filter({ hasText: city });
  const dialog = page.getByRole("alertdialog", { name: "Отозвать отклик?" });
  const target = card("Уфа"), other = card("Сибай"), completed = [neighbor];
  await page.goto(web + "/requests-feed");

  for (const mode of ["direct", "lost-after-commit"]) {
    await button(target, "Предложить поездку").click();
    await page.getByRole("spinbutton").fill("500");
    const [sent] = await Promise.all([reply(page, "/requests/101/respond", "POST"), button(page, "Отправить отклик").click()]);
    assert.equal(sent.status(), 200);
    const id = (await sent.json()).id;
    assert(Number.isSafeInteger(id) && id !== 101 && id !== 7100);
    await button(target, "Отозвать").click();
    await button(dialog, "Оставить").click();
    await dialog.waitFor({ state: "hidden" });
    const before = fixture("read", driver.id, passenger.id);
    assert.deepEqual(before, [...completed, [id, 101, driver.id, "offered"]]);
    evidence.stages.push({ mode, phase: "kept", sqlite: before,
      passengerTarget: await passengerSees(passenger.page, 101, [id]),
      passengerNeighbor: await passengerSees(passenger.page, 102, [7100]) });

    await button(target, "Отозвать").click();
    const from = evidence.wire.length;
    const path = "/responses/" + id;
    if (mode === "lost-after-commit") {
      await page.route(api + path, async route => {
        assert.equal(route.request().method(), "DELETE");
        const response = await route.fetch({ maxRetries: 0, maxRedirects: 0 });
        assert.equal(response.status(), 200);
        assert.deepEqual(await response.json(), { ok: true });
        await route.abort("failed"); // Discard the genuine upstream acknowledgment only after FastAPI has returned it.
      }, { times: 1 });
    }
    await button(dialog, "Отозвать").click();
    await page.getByText("Отклик отозван", { exact: true }).waitFor();
    await button(target, "Предложить поездку").waitFor();
    await button(other, "Отозвать").waitFor();
    const driverRequests = evidence.wire.slice(from).filter(row => row.role === "driver").map(row => row.method + " " + row.path);
    const reads = mode === "lost-after-commit" ? ["GET /responses/mine", "GET /requests/feed"] : ["GET /requests/feed"];
    assert.deepEqual(driverRequests, ["DELETE " + path, ...reads]);
    completed.push([id, 101, driver.id, "withdrawn"]);
    const after = fixture("read", driver.id, passenger.id);
    assert.deepEqual(after, completed);
    await page.reload();
    await button(target, "Предложить поездку").waitFor();
    await button(other, "Отозвать").waitFor();
    evidence.stages.push({ mode, phase: "withdrawn-and-reloaded", sqlite: after, driverRequests,
      passengerTarget: await passengerSees(passenger.page, 101, []),
      passengerNeighbor: await passengerSees(passenger.page, 102, [7100]) });
  }
  fixture("full-card", driver.id, passenger.id);
  const [feed] = await Promise.all([reply(page, "/requests/feed", "GET"), page.reload()]);
  assert.equal(feed.status(), 200);
  const full = (await feed.json()).find(row => row.id === 103);
  assert.deepEqual(full, fullCard);
  evidence.fullCard = { response: full, visible: await checkCard(card(full.from_city), full, "ru", true) };
  evidence.controlledAvatars = await checkPassengerAvatars(page);
  evidence.brokenAvatars = await checkBrokenPassengerAvatars(page);
  assert.deepEqual(evidence.unexpectedOrigins, []);
  assert.equal(evidence.wire.filter(row => row.method === "DELETE").length, 2);
  const assets = resolve(dist, "assets");
  evidence.assets = Object.fromEntries(readdirSync(assets).filter(name => /^(index-|RequestsFeedScreen-).*\.js$/.test(name))
    .map(name => [name, createHash("sha256").update(readFileSync(resolve(assets, name))).digest("hex")]));
  console.log(JSON.stringify({ status: "PASS", ...evidence }, null, 2));
} finally {
  await browser?.close();
  await server.close();
}
