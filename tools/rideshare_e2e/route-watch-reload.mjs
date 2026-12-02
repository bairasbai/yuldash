// One fresh, dedicated local stand per run. Node with node:sqlite, Playwright and Chromium.
// Default loopback ports: WEB_PORT=20731, PROXY_PORT=20730, UPSTREAM_PORT=20732,
// PROXY_CONTROL_PORT=20733. For the standard stand set them to 4173, 8000, 8010, 8099.
// 1. Start qa_server.py on UPSTREAM_PORT with the fresh STAND_DB and CORS_ORIGINS set to the preview.
// 2. Start proxy.mjs with the three ports below. Build the PWA with VITE_API_BASE pointing at that
//    proxy and start its preview on WEB_PORT. Export the same VITE_API_BASE and STAND_DB here.
// 3. node tools/rideshare_e2e/route-watch-reload.mjs ru|ba before-forward|after-commit quick|list
// CHROMIUM_PATH selects an existing Chromium. NODE_PATH may point to an external Playwright install.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { createRequire } from "node:module";
import { db, sleep } from "./lib/common.mjs";
import { checkPwaStand, verifyPwaClient } from "./lib/pwa-preflight.mjs";

const [language, mode, surface] = process.argv.slice(2);
assert(["ru", "ba"].includes(language) && ["before-forward", "after-commit"].includes(mode) && ["quick", "list"].includes(surface),
  "Usage: node route-watch-reload.mjs ru|ba before-forward|after-commit quick|list");
function origin(key, defaultPort) {
  const port = Number(process.env[key] ?? defaultPort);
  assert(Number.isInteger(port) && port > 0 && port < 65536, "Invalid port: " + key);
  return "http://127.0.0.1:" + port;
}
const web = origin("WEB_PORT", 20731);
const proxy = origin("PROXY_PORT", 20730);
const api = origin("UPSTREAM_PORT", 20732);
const control = origin("PROXY_CONTROL_PORT", 20733);
assert.equal(new Set([web, proxy, api, control]).size, 4);
const stand = await checkPwaStand(web, proxy, process.env.VITE_API_BASE, api, process.env.STAND_DB);
// The data and control listeners must belong to the same proxy. A different proxy
// can point at the same QA server, so a matching upstream run ID alone is insufficient.
const logOffset = (await command("/log")).length;
const marker = "probe_" + randomUUID();
const proof = await fetch(proxy + "/__qa/stand?" + marker + "=1", {
  redirect: "error", signal: AbortSignal.timeout(5000),
});
assert.equal(proof.status, 200);
assert.equal((await proof.json()).run_id, stand.runId);
const probeLog = await command("/log?from=" + logOffset);
const matched = probeLog.filter(event => event.method === "GET" && event.path === "/__qa/stand?" + marker + "=…"
  && event.status === 200 && !event.outcome);
assert.equal(matched.length, 1, "Selected control port does not belong to the selected data proxy");
const { chromium } = createRequire(import.meta.url)("playwright");
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_PATH || undefined,
  args: ["--disable-background-networking", "--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"],
});
const ru = language === "ru";
const from = "Уфа", to = "Баймак";
const path = "/route-watch";
const quick = surface === "quick";
const controlRoute = { from: "Сибай", to: "Акъяр" };
let controlId;
const observed = [];
const blocked = [];

async function command(endpoint, body) {
  const response = await fetch(control + endpoint, {
    method: body ? "POST" : "GET", body: body && JSON.stringify(body),
    redirect: "error", signal: AbortSignal.timeout(5000),
  });
  assert.equal(response.status, 200, "Proxy control failed: " + endpoint);
  return response.json();
}

async function uiLogin(page) {
  await page.goto(web + "/login");
  await page.getByRole("button", { name: "Войти по номеру телефона" }).click();
  await page.getByRole("textbox", { name: "Номер телефона" }).fill("+79990571001");
  const [challenge] = await Promise.all([
    responseFor(page, "POST", "/auth/request-code"), page.getByRole("button", { name: "Получить код" }).click(),
  ]);
  assert.equal(challenge.status(), 200);
  const code = (await challenge.json()).dev_code;
  assert.match(code, /^\d{6}$/);
  await page.getByRole("textbox", { name: "Имя", exact: true }).fill("Тест");
  await page.getByRole("textbox", { name: "Код из SMS" }).fill(code);
  const [verified] = await Promise.all([
    responseFor(page, "POST", "/auth/verify"), page.getByRole("button", { name: "Войти", exact: true }).click(),
  ]);
  assert.equal(verified.status(), 200);
  const userId = (await verified.json()).user.id;
  assert(Number.isSafeInteger(userId) && userId > 0);
  await page.waitForURL(url => url.pathname !== "/login");
  if (!ru) {
    await page.goto(web + "/settings");
    await page.getByRole("button", { name: /Язык/ }).click();
    await page.waitForFunction(() => document.documentElement.lang === "ba");
  }
  return userId;
}

function responseFor(page, method, endpoint) {
  return page.waitForResponse(reply => reply.request().method() === method && reply.url() === proxy + endpoint);
}

function savedIds(rows) {
  const neighbors = rows.filter(row => row.id === controlId);
  assert.equal(neighbors.length, 1, "Control subscription disappeared");
  assert.equal(neighbors[0].from_city, controlRoute.from);
  assert.equal(neighbors[0].to_city, controlRoute.to);
  assert.equal(neighbors[0].direction, "forward");
  assert.equal(neighbors[0].watch_kind, "rides");
  assert.equal(neighbors[0].watch_date, null);
  return targetIds(rows.filter(row => row.id !== controlId));
}

function targetIds(rows) {
  for (const row of rows) {
    assert(Number.isSafeInteger(row.id) && row.id > 0);
    assert.equal(row.from_city, from);
    assert.equal(row.to_city, to);
    assert.equal(row.direction, "forward");
    assert.equal(row.watch_kind, "rides");
    assert.equal(row.watch_date, null);
  }
  return rows.map(row => row.id);
}

function databaseIds(userId) {
  const conn = db();
  try {
    return savedIds(conn.prepare("SELECT id,from_city,to_city,direction,watch_kind,watch_date FROM routewatch WHERE user_id=? ORDER BY id").all(userId));
  } finally { conn.close(); }
}

let faultArmed = false;
try {
  const context = await browser.newContext({ serviceWorkers: "block", locale: "ru-RU", timezoneId: "Asia/Yekaterinburg" });
  await verifyPwaClient(context, stand, blocked);
  const page = await context.newPage();
  const userId = await uiLogin(page);
  const add = page.getByRole("button", { name: ru ? "Следить за маршрутом" : "Маршрутты күҙәтергә", exact: true });
  const controlUrl = web + "/route-watches?" + new URLSearchParams(controlRoute);
  const [initialList] = await Promise.all([responseFor(page, "GET", path), page.goto(controlUrl)]);
  assert.equal(initialList.status(), 200);
  assert.deepEqual(await initialList.json(), [], "Start with a fresh QA account");
  const [seeded, seededList] = await Promise.all([
    responseFor(page, "POST", path), responseFor(page, "GET", path), add.click(),
  ]);
  assert.equal(seeded.status(), 200);
  assert.equal(seededList.status(), 200);
  controlId = (await seeded.json()).id;
  assert(Number.isSafeInteger(controlId) && controlId > 0);
  assert.deepEqual(savedIds(await seededList.json()), []);
  assert.deepEqual(databaseIds(userId), []);
  await page.locator(".repeat-route").getByText(controlRoute.to, { exact: true }).waitFor();
  const offset = (await command("/log")).length; // Exclude the independent control fixture.
  const events = async () => (await command("/log?from=" + offset)).filter(e =>
    e.client === "browser" && (e.path === path || e.path.startsWith(path + "/"))
  );
  const targetRow = page.locator(".list-row").filter({ hasText: to });
  const remove = quick ? page.getByRole("button", { name: ru ? "Не следить" : "Күҙәтмәҫкә", exact: true })
    : targetRow.getByRole("button", { name: ru ? "Удалить" : "Юйыу", exact: true });
  const quickStatus = page.getByRole("status").filter({ hasText: ru ? "Следим" : "Күҙәтәбеҙ" });
  const notCreated = quick
    ? (ru ? "Изменение подписки не подтвердилось. Попробуй ещё раз." : "Яҙылыуҙың үҙгәреүе раҫланманы. Тағы бер тапҡыр ҡара.")
    : (ru ? "Подписка не появилась. Попробуй ещё раз." : "Яҙылыу күренмәне. Тағы бер тапҡыр ҡара.");

  async function verifyRead(action, expected, stage) {
    const [reply] = await Promise.all([responseFor(page, "GET", path), action()]);
    assert.equal(reply.status(), 200);
    assert.deepEqual(savedIds(await reply.json()), expected);
    assert.deepEqual(databaseIds(userId), expected);
    if (expected.length) {
      await remove.waitFor();
      assert.equal(await remove.count(), 1);
      if (quick) {
        await quickStatus.filter({ hasText: from + " → " + to }).waitFor();
      } else {
        const route = targetRow.locator(".repeat-route");
        await route.getByText(from, { exact: true }).waitFor();
        await route.getByText(to, { exact: true }).waitFor();
      }
    } else {
      await add.waitFor();
      assert.equal(await remove.count(), 0);
    }
    if (!quick) await page.locator(".repeat-route").getByText(controlRoute.to, { exact: true }).waitFor();
    observed.push({ stage, apiAndDatabaseIds: expected });
  }

  async function arm(method, endpoint, faultMode) {
    const filter = { method, path: "^" + endpoint + "$", mode: faultMode };
    if (faultMode === "before-forward") filter.untilClear = true;
    await command("/fault", filter);
    faultArmed = true;
  }
  async function clear() {
    await command("/fault", { mode: "clear" });
    faultArmed = false;
  }

  // Capture the real successful commit in SQLite while the client is still waiting.
  async function loseCommittedResponse(method, endpoint, button, expectedCount) {
    await arm(method, endpoint, "hold-response");
    await button.click();
    const deadline = Date.now() + 15000;
    let held;
    while (Date.now() < deadline) {
      held = (await events()).find(e => e.method === method && e.path === endpoint && e.outcome === "response_held");
      if (held) break;
      await sleep(50);
    }
    assert.equal(held?.status, 200, method + " response was not held after a successful server write");
    const ids = databaseIds(userId);
    assert.equal(ids.length, expectedCount);
    observed.push({ stage: method + " committed before response delivery", databaseIds: ids });
    await verifyRead(() => command("/fault/release", { id: held.n }), ids, "reconciled " + method);
    await clear();
    assert.equal(await page.getByRole("alert").count(), 0);
    return ids;
  }

  const url = web + (quick ? "/rides/feed?" : "/route-watches?") + new URLSearchParams({ from, to });
  await verifyRead(() => page.goto(url), [], "initial");
  const build = await page.locator('script[type="module"][src]').first().getAttribute("src");
  let ids;
  if (mode === "before-forward") {
    await arm("POST", path, "before-forward");
    await verifyRead(() => add.click(), [], "POST lost before forwarding");
    await page.getByRole("alert").getByText(notCreated).waitFor();
    await clear();
    await verifyRead(() => page.reload(), [], "reload before manual retry");
    const [success, list] = await Promise.all([responseFor(page, "POST", path), responseFor(page, "GET", path), add.click()]);
    assert.equal(success.status(), 200);
    assert.equal(list.status(), 200);
    ids = targetIds([await success.json()]);
    assert.deepEqual(savedIds(await list.json()), ids);
    assert.deepEqual(databaseIds(userId), ids);
    await remove.waitFor();
    observed.push({ stage: "manual retry", apiAndDatabaseIds: ids });
  } else {
    ids = await loseCommittedResponse("POST", path, add, 1);
  }
  await verifyRead(() => page.reload(), ids, "reload after create");
  if (quick) {
    const previousWire = await events();
    const lowerCaseRoute = new URLSearchParams({ from: from.toLowerCase(), to: to.toLowerCase() });
    await verifyRead(() => page.goto(web + "/rides/feed?" + lowerCaseRoute), ids, "open lower-case route");
    const label = await quickStatus.innerText();
    assert.equal(label, (ru ? "Следим" : "Күҙәтәбеҙ") + " · Уфа → Баймак");
    const reread = (await events()).slice(previousWire.length);
    assert(reread.length > 0 && reread.every(event => event.method === "GET" && event.status === 200));
    observed.push({ stage: "lower-case route shows saved names", label, apiAndDatabaseIds: ids });
  }
  const deletePath = path + "/" + ids[0];
  if (mode === "after-commit") {
    await loseCommittedResponse("DELETE", deletePath, remove, 0);
  } else {
    await arm("DELETE", deletePath, "before-forward");
    await verifyRead(() => remove.click(), ids, "DELETE lost before forwarding");
    const failedRemoval = quick ? notCreated :
      (ru ? "Подписка осталась. Попробуй удалить её ещё раз." : "Яҙылыу ҡалды. Уны тағы бер тапҡыр юйып ҡара.");
    await page.getByRole("alert").getByText(failedRemoval).waitFor();
    await clear();
    await verifyRead(() => page.reload(), ids, "reload before manual delete retry");
    const [success, list] = await Promise.all([responseFor(page, "DELETE", deletePath), responseFor(page, "GET", path), remove.click()]);
    assert.equal(success.status(), 200);
    assert.equal((await success.json()).ok, true);
    assert.equal(list.status(), 200);
    assert.deepEqual(savedIds(await list.json()), []);
    assert.deepEqual(databaseIds(userId), []);
    await add.waitFor();
    observed.push({ stage: "manual delete retry", apiAndDatabaseIds: [] });
  }
  await verifyRead(() => page.reload(), [], "reload after delete");
  const wire = await events();
  const writes = wire.filter(e => e.method === "POST" || e.method === "DELETE");
  if (mode === "before-forward") {
    assert.equal(writes.length, 4);
    for (const [index, method, endpoint] of [[0, "POST", path], [2, "DELETE", deletePath]]) {
      const held = writes[index], retry = writes[index + 1];
      assert.equal(held.method, method); assert.equal(held.path, endpoint);
      assert.equal(held.outcome, "held_before_forward");
      assert.equal(retry.method, method); assert.equal(retry.path, endpoint);
      assert.equal(retry.status, 200);
      assert.equal(retry.outcome, undefined);
    }
  } else {
    assert.equal(writes.length, 4);
    for (const [index, method, endpoint] of [[0, "POST", path], [2, "DELETE", deletePath]]) {
      const held = writes[index], lost = writes[index + 1];
      assert.equal(held.method, method); assert.equal(held.path, endpoint);
      assert.equal(held.outcome, "response_held");
      assert.equal(lost.outcome, "held_response_dropped"); assert.equal(lost.held, held.n);
    }
  }
  assert.deepEqual(blocked, []);
  const counts = Object.fromEntries(["POST", "DELETE"].map(method => {
    // A held response and its subsequent release are two wire events for one browser request.
    const attempts = writes.filter(e => e.method === method && e.outcome !== "held_response_dropped");
    return [method, { browserAttempts: attempts.length, reachedFastAPI: attempts.filter(e => e.status === 200).length }];
  }));
  console.log(JSON.stringify({ status: "PASS", language, mode, surface, controlSubscription: { ...controlRoute, id: controlId },
    targetSubscription: { from, to, id: ids[0], direction: "forward", kind: "rides", date: null }, counts, chromium: browser.version(), build, observed,
    wire: wire.map(({ n, method, path, status, outcome, held }) => ({ n, method, path, status, outcome, held })),
  }, null, 2));
} finally {
  try { if (faultArmed) await command("/fault", { mode: "clear" }); }
  finally { await browser.close(); }
}
