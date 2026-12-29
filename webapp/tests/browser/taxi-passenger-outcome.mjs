// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
// With Playwright available: node tests/browser/taxi-passenger-outcome.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_wait_phase";
const labels = {
  ru: { active: "В пути", submit: "Отправить оценку", thanks: "Спасибо за оценку", receipt: "Чек и детали", back: "Назад", to: "Куда едем", searching: "Подбираем водителя" },
  ba: { active: "Юлда", submit: "Баһаны ебәреү", thanks: "Баһа өсөн рәхмәт", receipt: "Чек һәм ентеклектәр", back: "Артҡа", to: "Ҡайҙа барабыҙ", searching: "Йөрөтөүсе эҙләйбеҙ" },
};
const now = Date.parse("2026-12-28T10:00:00Z");

async function verify(browser, origin, lang, theme) {
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 360, height: 740 },
    geolocation: { latitude: 54.72, longitude: 55.95 }, permissions: ["geolocation"],
  });
  const page = await context.newPage();
  const text = labels[lang];
  const writes = [];
  const newOrders = [];
  let nextOrder = null;
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const token = "e30." + Buffer.from('{"sub":"19"}').toString("base64url") + ".fixture";
  let order = {
    id: 901, role: "passenger", status: "onboard", category: "standard", created_at: new Date(now).toISOString(),
    from_text: "Пункт А", to_text: "Пункт Б", from_lat: 54.72, from_lng: 55.95, to_lat: 54.75, to_lng: 55.98,
    distance_km: 4, eta_min: 9, price_estimate: 350, passenger_price_kop: 35050, promo_discount_kop: 0,
    driver_id: 91, driver_name: "Тестовый водитель", driver_car: "Тестовый автомобиль",
    payment_method: "cash", paid: true, can_rate: false, my_stars: 0,
  };
  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-passenger-outcome");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return request.method() === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") {
        return route.fulfill({ json: { id: 19, role: "passenger", verified: true } });
      }
      if (request.method() === "POST" && path === "/instant/orders/901/rate") {
        const stars = request.postDataJSON().stars;
        writes.push(stars);
        order = { ...order, my_stars: stars };
        return writes.length === 1
          ? route.fulfill({ status: 503, json: {} })
          : route.fulfill({ json: { ratee_id: 91, rating: stars, count: 1 } });
      }
      if (request.method() === "POST" && path === "/instant/estimate") {
        const { category } = request.postDataJSON();
        return route.fulfill({ json: {
          price: 420, price_locked_sec: 180, base_price: 420, ride_price: 420, distance_km: 6, eta_min: 13,
          options: [{ category, price: 420, open: true }], price_factors: [], available_options: [],
        } });
      }
      if (request.method() === "POST" && path === "/instant/orders/attempt/v2") {
        const body = request.postDataJSON();
        newOrders.push(body);
        nextOrder = {
          ...order, id: 902, status: "searching", driver_id: null, driver_name: "", driver_car: "",
          from_text: body.from_text, to_text: body.to_text, my_stars: 0, can_rate: false,
        };
        return route.fulfill({ json: nextOrder });
      }
      if (request.method() !== "GET") return route.abort();
      if (path === "/config/features") return route.fulfill({ json: { taxi: true } });
      if (path === "/instant/availability") return route.fulfill({ json: { enabled: true } });
      if (path === "/instant/nearby-drivers") return route.fulfill({ json: { drivers: [] } });
      if (path === "/places/recent") return route.fulfill({ json: [
        { address: "Следующий адрес", lat: 54.76, lng: 55.99 },
      ] });
      if (path === "/instant/orders/mine") return route.fulfill({ json: nextOrder ? [nextOrder, order] : [order] });
      if (path === "/instant/orders/901") return route.fulfill({ json: order });
      if (path === "/instant/orders/902" && nextOrder) return route.fulfill({ json: nextOrder });
      if (path === "/instant/orders/901/receipt") {
        return route.fulfill({ json: {
          order_id: order.id, role: "passenger", from_text: order.from_text, to_text: order.to_text,
          done_at: new Date(now).toISOString(), distance_km: order.distance_km,
          amount: 350, amount_kop: 35050, price_kop: 35050, waiting_fee_kop: 0, promo_discount_kop: 0,
          payment_method: "cash", paid: true, driver_name: order.driver_name, driver_verified: true,
          my_stars: order.my_stars, can_rate: order.can_rate,
        } });
      }
      return route.fulfill({ json: [] });
    });

    page.setDefaultTimeout(9500);
    await page.clock.install({ time: new Date(now) });
    await page.goto(origin + "/taxi");
    try {
      await page.getByRole("heading", { name: text.active, exact: true }).waitFor();
    } catch (error) {
      throw new Error(`${lang} ${theme} active trip: ${(await page.locator("body").innerText()).slice(0, 350)}`, { cause: error });
    }
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    order = { ...order, status: "done", price_final: 350, can_rate: true };
    const completed = page.waitForResponse(async response => {
      if (!response.ok() || !response.url().endsWith("/instant/orders/901")) return false;
      const result = await response.json();
      return result.status === "done";
    });
    await Promise.all([completed, page.clock.runFor(4000)]);
    const submit = page.getByRole("button", { name: text.submit, exact: true });
    try {
      await submit.waitFor();
    } catch (error) {
      throw new Error(`${lang} ${theme} terminal trip: ${(await page.locator("body").innerText()).slice(0, 350)}`, { cause: error });
    }
    await page.getByRole("radiogroup").getByRole("radio").nth(3).click();
    await submit.click();
    await page.getByText(text.thanks, { exact: true }).waitFor();
    assert.deepEqual(writes, [4], "an uncertain reply should be resolved by reading, not sending again");

    await page.getByRole("button", { name: new RegExp(`^${text.receipt}`) }).click();
    await page.waitForURL("**/taxi-receipt/901");
    await page.locator(".rcpt__amount").filter({ hasText: /^350,50 ₽$/ }).waitFor();
    const stars = value => page.getByRole("radio", { name: String(value), exact: true });
    assert.equal(await stars(4).getAttribute("aria-checked"), "true");
    await stars(5).click();
    await page.waitForFunction(() => document.querySelector('[role="radio"][aria-label="5"][aria-checked="true"]:enabled'));
    assert.deepEqual(writes, [4, 5]);
    await page.reload();
    await stars(5).waitFor();
    assert.equal(await stars(5).getAttribute("aria-checked"), "true");
    await page.getByRole("button", { name: text.back, exact: true }).click();
    await page.waitForURL("**/taxi");
    try {
      await page.getByRole("textbox", { name: text.to, exact: true }).waitFor();
    } catch (error) {
      throw new Error(`${lang} ${theme} next order: ${errors.join("; ")} ${(await page.locator("body").innerText()).slice(0, 350)}`, { cause: error });
    }
    assert.equal(await page.getByText(text.thanks, { exact: true }).count(), 0);
    await page.getByRole("textbox", { name: text.to, exact: true }).focus();
    await page.getByText("Следующий адрес", { exact: true }).first().click();
    await page.getByRole("button", { name: /до.*420|420.*тиклем/ }).click();
    await page.getByText(text.searching, { exact: true }).first().waitFor();
    assert.equal(newOrders.length, 1);
    assert.equal(newOrders[0].to_text, "Следующий адрес");
    assert.equal(nextOrder.id, 902);
    assert.deepEqual(writes, [4, 5]);
    assert.deepEqual(errors, []);
    console.log(lang, theme, "completed passenger trip, rating readback, receipt edit and a new order passed");
  } finally {
    await context.close();
  }
}

const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
let browser;
try {
  browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || undefined,
    headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });
  for (const lang of ["ru", "ba"]) {
    for (const theme of ["light", "dark"]) await verify(browser, origin, lang, theme);
  }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
