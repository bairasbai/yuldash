// From webapp: VITE_API_BASE=/__taxi_boarding npm run build
// Set TAXI_BOARDING_CHROMIUM_PATH, TAXI_BOARDING_OUTPUT_DIR, and optional TAXI_BOARDING_PLAYWRIGHT_PATH.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, realpath, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)(process.env.TAXI_BOARDING_PLAYWRIGHT_PATH || "playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const profile = resolve(root, "tests/.boarding-browser-profile");
const expectedProfile = join(await realpath(resolve(root, "tests")), ".boarding-browser-profile");
const driverPath = process.env.TAXI_BOARDING_CHROMIUM_PATH;
const evidence = process.env.TAXI_BOARDING_OUTPUT_DIR;
assert.ok(driverPath && evidence, "Set the Chromium and evidence paths");
const api = "/__taxi_boarding";
const labels = {
  ru: {
    open: "Посадка отмечена ошибочно", pending: "Разбор посадки открыт · №45", expand: "Развернуть панель",
    finish: "Завершить поездку", route: "Изменить адрес", standing: "Стоим на остановке", sos: "Экстренная помощь",
    payment: /^Расчёт:/, paymentPicker: "Чем рассчитаемся",
    passengerInCar: "Пассажир в машине", seated: "Пассажир сел", arrived: "Водитель отметил прибытие",
    waitingFree: "Ожидание пока бесплатно", waiting: "Ожидание",
    read: "Проверить заказ", tripFare: "За поездку без ожидания", passengerPays: "Пассажир платит",
    paymentMethod: "Рассчитаются",
  },
  ba: {
    open: "Ултырыу яңылыш билдәләнгән", pending: "Ултырыу буйынса бәхәс асылды · №45", expand: "Панелде йәйеү",
    finish: "Сәфәрҙе тамамлау", route: "Адрес үҙгәртергә", standing: "Туҡталышта торабыҙ", sos: "Ашығыс ярҙам",
    payment: /^Түләү:/, paymentPicker: "Нимә менән түләйбеҙ",
    passengerInCar: "Пассажир машинала", seated: "Пассажир ултырҙы", arrived: "Йөрөтөүсе килеп етеүен билдәләне",
    waitingFree: "Көтөү әлегә бушлай", waiting: "Көтөү",
    read: "Заказды тикшерергә", tripFare: "Сәфәр өсөн (көтөүһеҙ)", passengerPays: "Пассажир түләй",
    paymentMethod: "Иҫәпләшәләр",
  },
};
const profileReads = {
  "/instant/driver/assignment": { order_id: 91 },
  "/taxi/application": { id: 1, status: "approved", docs_expired: false },
  "/driver/status": { online: true, verified: true, docs_status: "verified" },
  "/taxi/pretrip": { confirmed: true },
  "/driver/debt": { pay_now_kop: 0 },
  "/instant/workday": { net_today_kop: 0, remaining_sec: 3600, orders_today: 0 },
  "/instant/zone": { work_city: "Уфа" },
  "/instant/demand": { zones: [] },
  "/instant/driver/offer": { offer: null },
  "/instant/availability": { enabled: true },
  "/config/features": { taxi: true },
};

async function run(browser, origin, role, lang, theme) {
  const driver = role === "driver";
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 320, height: 750 },
  });
  const writes = [];
  const copy = labels[lang];
  const baseOrder = {
    id: 91, role, status: "onboard", boarding_revision: 0, boarding_dispute_id: null,
    driver_id: 19, passenger_id: 20, category: "standard", from_lat: 54.72, from_lng: 55.95,
    to_lat: 54.74, to_lng: 55.97, from_text: "Точка теста А", to_text: "Точка теста Б",
    distance_km: 7, eta_min: 20, price_estimate: 300, promo_discount_kop: 0,
    driver_name: "Тестовый водитель", driver_car: "Тестовая машина", driver_phone: "", driver_rating: 0,
    passenger_name: "Тестовый пассажир", passenger_phone: "", passenger_price_kop: 30000,
    driver_gross_kop: 30000, standing: false, stop_revision: 0, payment_method: "cash",
    waiting_fee_kop: 500, wait_free_min: 5, wait_fee_rub_per_min: 5,
  };
  let order = baseOrder;
  let lostReply = false;
  let verified = false;
  const checkLostRead = driver && lang === "ru" && theme === "light";
  let allowRead = !checkLostRead;
  try {
    const userId = driver ? 19 : 20;
    const token = "e30." + Buffer.from(JSON.stringify({ sub: String(userId) })).toString("base64url") + ".fixture";
    await context.addInitScript(({ lang, theme, token }) => {
      Object.defineProperty(navigator, "geolocation", { configurable: true, value: undefined });
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.fontScale", "xlarge");
      localStorage.setItem("yuldash.session", "synthetic-taxi-boarding");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const method = request.method();
      if (!url.pathname.startsWith(api + "/")) return method === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me/update") return route.fulfill({ json: { ok: true, language: lang } });
      if (path === "/me") return route.fulfill({ json: { id: userId, role, verified: true, language: lang } });
      if (method === "GET" && Object.hasOwn(profileReads, path)) return route.fulfill({ json: profileReads[path] });
      if (method === "GET" && path === "/instant/orders/mine") return route.fulfill({ json: [order] });
      if (method === "GET" && path === "/instant/orders/91") {
        if (lostReply && !allowRead) return route.abort();
        verified ||= lostReply;
        return route.fulfill({ json: order });
      }
      if (method === "POST" && path === "/instant/orders/91/boarding-dispute") {
        writes.push([path, request.postDataJSON()]);
        order = { ...order, boarding_revision: 1, boarding_dispute_id: 45 };
        lostReply = true;
        return route.abort();
      }
      if (method !== "GET") {
        writes.push([path]);
        return route.abort();
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(9000);
    await page.goto(origin + (driver ? "/taxi-drive" : "/taxi"));
    const grip = page.getByRole("button", { name: copy.expand, exact: true });
    await grip.press("Enter");
    const report = page.getByRole("button", { name: copy.open, exact: true });
    const passengerInCar = page.getByText(copy.passengerInCar, { exact: true });
    const paymentMethod = page.getByText(copy.paymentMethod, { exact: true });
    if (driver) {
      await passengerInCar.waitFor();
      await paymentMethod.waitFor();
    }
    const payment = page.getByRole("button", { name: copy.payment });
    const paymentPicker = page.getByText(copy.paymentPicker, { exact: true });
    if (!driver) {
      await payment.click();
      await paymentPicker.waitFor();
    }
    await report.click();
    if (checkLostRead) {
      const read = page.getByRole("button", { name: copy.read, exact: true });
      await read.waitFor();
      assert.equal(await passengerInCar.count(), 0);
      assert.equal(await page.getByText(copy.passengerPays, { exact: true }).count(), 0);
      assert.equal(await paymentMethod.count(), 0);
      allowRead = true;
      await read.click();
    }
    const pending = page.getByRole("status").filter({ hasText: copy.pending });
    await pending.getByText(copy.pending, { exact: true }).scrollIntoViewIfNeeded();
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    assert.equal(await page.locator(".taxi-sheet-scaffold").getAttribute("data-stop"), "full");
    assert.ok(await pending.isVisible());
    if (driver) {
      assert.equal(await passengerInCar.count(), 0);
      assert.equal(await page.getByText(copy.passengerPays, { exact: true }).count(), 0);
      assert.equal(await paymentMethod.count(), 0);
      assert.equal(await page.locator(".tdn-pay").getByText(copy.tripFare, { exact: true }).count(), 1);
      assert.equal(await page.getByRole("button", { name: copy.finish, exact: true }).isDisabled(), true);
    }
    assert.equal(await page.getByRole("button", { name: copy.route, exact: true }).count(), 0);
    assert.equal(await page.getByRole("button", { name: copy.standing, exact: true }).count(), 0);
    assert.equal(await payment.count(), 0);
    assert.equal(await paymentPicker.count(), 0);
    assert.equal(await page.locator(".wait-counter").count(), 0);
    assert.equal(await report.count(), 0);
    await page.getByRole("button", { name: copy.sos, exact: true }).click({ trial: true });
    assert.deepEqual(writes, [["/instant/orders/91/boarding-dispute", { expected_boarding_revision: 0 }]]);
    assert.ok(verified);
    await page.reload();
    const restoredTitle = page.locator(".taxi-sheet__header").getByText(copy.pending, { exact: true });
    await restoredTitle.waitFor();
    assert.equal(await page.locator(".taxi-sheet-scaffold").getAttribute("data-stop"), "half");
    assert.equal(await page.getByText(copy.pending, { exact: true }).count(), 1);
    if (driver) assert.equal(await passengerInCar.count(), 0);
    const bounds = await restoredTitle.boundingBox();
    assert.ok(bounds && bounds.y >= 0 && bounds.y + bounds.height <= page.viewportSize().height);
    await page.screenshot({ path: resolve(evidence, `${role}-${lang}-${theme}.png`), animations: "disabled" });
    order = { ...baseOrder, status: "arriving", boarding_revision: 2, waiting_fee_kop: 6300, waiting_started_at: null,
      promo_discount_kop: 5000, passenger_price_kop: 25000 };
    await page.reload();
    if (driver) {
      await page.getByRole("button", { name: copy.seated, exact: true }).waitFor();
      const driverPay = page.locator(".ttrip__pay");
      await driverPay.scrollIntoViewIfNeeded();
      assert.match(await driverPay.textContent(), /250\s*₽.*63\s*₽/);
      const promo = await page.locator(".ttrip-promo strong").textContent();
      assert.ok(promo.startsWith(copy.tripFare + ": "));
      assert.match(promo, /250\s*₽/);
    } else {
      await page.getByText(copy.arrived, { exact: true }).waitFor();
      if (await grip.isVisible()) await grip.press("Enter");
      const waiting = page.locator(".info-row").filter({ has: page.getByText(copy.waiting, { exact: true }) });
      await waiting.getByText("63 ₽", { exact: true }).waitFor();
      const fareRow = page.locator(".info-row").filter({ has: page.getByText(copy.tripFare, { exact: true }) });
      const fare = fareRow.getByText("250 ₽", { exact: true });
      await fare.scrollIntoViewIfNeeded();
      assert.ok(await fare.evaluate(node => {
        const range = document.createRange();
        range.selectNodeContents(node);
        const text = range.getBoundingClientRect();
        const row = node.closest(".info-row").getBoundingClientRect();
        return text.left >= row.left && text.right <= row.right && text.left >= 0 && text.right <= innerWidth;
      }), "Сумма поездки должна полностью помещаться в строке");
      assert.equal(await page.getByText(copy.waitingFree, { exact: true }).count(), 0);
    }
    await page.screenshot({ path: resolve(evidence, `${role}-${lang}-${theme}-restored.png`), animations: "disabled" });
    if (driver) {
      order = { ...order, status: "onboard", boarding_revision: 3, boarding_reviewed: true };
      await page.reload();
      await passengerInCar.waitFor();
      await paymentMethod.waitFor();
      const wait = page.locator(".tdn-pay").filter({ has: page.getByText(copy.waiting, { exact: true }) });
      await wait.getByText("63 ₽", { exact: true }).scrollIntoViewIfNeeded();
      const fare = page.locator(".tdn-pay").filter({ has: page.getByText(copy.tripFare, { exact: true }) });
      await fare.getByText("250 ₽", { exact: true }).waitFor();
    }
    assert.equal(writes.length, 1);
    console.log(`PASS ${role} ${lang} ${theme}: спор, потерянный ответ, перезагрузка, SOS, сохранённое ожидание`);
  } finally {
    await context.close();
  }
}

await mkdir(evidence, { recursive: true });
await mkdir(profile);
let server;
let child;
let browser;
let exited;
try {
  server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
  const origin = "http://127.0.0.1:" + server.httpServer.address().port;
  child = spawn(driverPath, [
    "--headless", "--no-first-run", "--no-default-browser-check", "--disable-gpu",
    "--disable-breakpad", "--disable-crash-reporter", "--disable-crashpad-for-testing",
    "--disable-background-networking", "--disable-extensions", "--disable-component-update",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--proxy-server=http://127.0.0.1:9",
    "--proxy-bypass-list=127.0.0.1", "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
    `--user-data-dir=${profile}`, "about:blank",
  ], { windowsHide: true, stdio: ["ignore", "ignore", "pipe"] });
  exited = once(child, "exit");
  const ws = await new Promise((resolveEndpoint, reject) => {
    let stderr = "";
    const timeout = setTimeout(() => reject(new Error("Chromium did not open local CDP")), 9000);
    child.once("error", error => { clearTimeout(timeout); reject(error); });
    child.once("exit", code => {
      clearTimeout(timeout);
      reject(new Error(`Chromium exited before CDP: ${code}\n${stderr.slice(-1500)}`));
    });
    child.stderr.on("data", chunk => {
      stderr += String(chunk);
      const endpoint = stderr.match(/DevTools listening on (ws:\/\/127\.0\.0\.1:\d+\S+)/);
      if (endpoint) {
        clearTimeout(timeout);
        resolveEndpoint(endpoint[1]);
      }
    });
  });
  console.log(`START ${new Date().toISOString()} Node/Vite PID ${process.pid} ${origin}; Chromium PID ${child.pid} CDP ${new URL(ws).port}; cwd ${root}`);
  browser = await chromium.connectOverCDP(ws);
  for (const role of ["passenger", "driver"])
    for (const lang of ["ru", "ba"])
      for (const theme of ["light", "dark"]) await run(browser, origin, role, lang, theme);
} finally {
  if (browser) {
    const session = await browser.newBrowserCDPSession().catch(() => null);
    await session?.send("Browser.close").catch(() => {});
    await browser.close().catch(() => {});
  }
  if (child && child.exitCode === null) {
    const stopped = await Promise.race([exited.then(() => true), new Promise(resolveStopped => setTimeout(() => resolveStopped(false), 3000))]);
    if (!stopped && child.kill()) await exited;
  }
  if (server) await new Promise(resolveClose => server.httpServer.close(resolveClose));
  assert.equal(await realpath(profile), expectedProfile);
  await rm(expectedProfile, { recursive: true, maxRetries: 6, retryDelay: 150 });
  console.log("STOP Vite closed, Chromium closed, private browser profile removed");
}
