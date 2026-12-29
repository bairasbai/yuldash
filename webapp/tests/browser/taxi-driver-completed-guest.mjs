// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
// With Playwright available: CHROMIUM_PATH=... node tests/browser/taxi-driver-completed-guest.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_wait_phase";
const publicationId = "00000000-0000-4000-8000-000000000701";
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const labels = {
  ru: ["Завершить поездку", "Поездка завершена", "Заказ для другого человека", "4,9 · 48 поездок", "Чек и детали", "Вернуться на линию"],
  ba: ["Сәфәрҙе тамамлау", "Сәфәр тамамланды", "Икенсе кеше өсөн заказ", "4,9 · 48 сәфәр", "Чек һәм ентеклектәр", "Линияға ҡайтыу"],
};
const reads = {
  "/me": { id: 19, role: "driver", verified: true },
  "/instant/driver/assignment": { order_id: 701 },
  "/taxi/application": {
    id: 1, status: "approved", docs_expired: false, osago_photo_required: false,
    osago_url: null, created_at: "2026-01-01", inn: "", permit_number: "", birth_date: "1990-01-01",
    license_since_year: 2010, osago_until: null, permit_until: null, inspection_until: null,
  },
  "/driver/status": { online: true, verified: true, docs_status: "verified" },
  "/taxi/pretrip": { confirmed: true },
  "/driver/debt": { pay_now_kop: 0 },
  "/instant/workday": { net_today_kop: 0, seconds_online: 120, remaining_sec: 3600, orders_today: 0 },
  "/instant/zone": { work_city: "Уфа" },
  "/instant/demand": { zones: [] },
  "/instant/driver/offer": { offer: null },
};

const money = {
  ru: ["Сумма для пассажира", "Сумма поездки", "Чистыми за поездку"],
  ba: ["Пассажир өсөн сумма", "Сәфәр хаҡы", "Сәфәрҙән таҙа килем"],
};

async function verifyExpandedDriverSheet(page, finish) {
  const grip = page.locator(".taxi-sheet__grip button");
  await grip.focus();
  await grip.press("ArrowUp");
  const sheet = page.locator('.taxi-sheet-scaffold[data-stop="full"] > .taxi-sheet');
  await sheet.waitFor();
  for (const viewport of [{ width: 320, height: 750 }, { width: 320, height: 350 }, { width: 1280, height: 900 }]) {
    await page.setViewportSize(viewport);
    const { sheetTop, controlsBottom } = await sheet.evaluate(async node => {
      const body = node.querySelector(".taxi-sheet__body");
      await Promise.all(body.getAnimations().map(animation => animation.finished));
      const controls = [...node.parentElement.querySelectorAll(".taxi-sheet__overlay-btn")];
      return {
        sheetTop: node.getBoundingClientRect().top,
        controlsBottom: Math.max(...controls.map(button => button.getBoundingClientRect().bottom)),
      };
    });
    assert.ok(sheetTop >= controlsBottom - 1, `map controls overlap the driver sheet at ${viewport.width}×${viewport.height}`);
    await grip.click({ trial: true });
    if (viewport.height === 350) {
      const heading = sheet.locator(".tdn-head h1");
      await heading.scrollIntoViewIfNeeded();
      const headingIsExposed = await heading.evaluate(node => {
        const range = document.createRange();
        range.selectNodeContents(node);
        const lines = [...range.getClientRects()];
        return lines.length > 0 && lines.every(rect =>
          node.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2)),
        );
      });
      assert.ok(headingIsExposed, "the finish action must not cover the driver status in a short viewport");
      await grip.focus();
      let reachedFinish = false;
      for (let step = 0; step < 12 && !reachedFinish; step++) {
        await page.keyboard.press("Tab");
        const focused = await sheet.evaluate(node => {
          const action = document.activeElement;
          const rect = action.getBoundingClientRect();
          return {
            label: action.ariaLabel || action.textContent.trim(),
            exposed: node.contains(action) &&
              action.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2)),
          };
        });
        assert.ok(focused.exposed, `focused driver action is covered: ${focused.label}`);
        reachedFinish = focused.label === finish;
      }
      assert.ok(reachedFinish, "keyboard focus reaches the finish action in a short viewport");
    }
    await page.locator(".tdn-navi").click({ trial: true });
    await page.getByRole("button", { name: finish, exact: true }).click({ trial: true });
  }
  await page.setViewportSize({ width: 320, height: 750 });
}

async function run(browser, lang, theme, forOther, hasBreakdown, nextOrder = false) {
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, viewport: { width: 320, height: 750 },
    ...(nextOrder && { geolocation: { latitude: 54.72, longitude: 55.95 }, permissions: ["geolocation"] }),
  });
  const page = await context.newPage();
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  const writes = [];
  const ratings = [];
  let nextOffer = null;
  let acceptedNext = null;
  const legacyReceipt = forOther && !hasBreakdown;
  const closedWindow = !forOther && !hasBreakdown;
  let order = {
    id: 701, driver_id: 19, status: "onboard", role: "driver", category: "standard", payment_method: legacyReceipt ? "negotiate" : "cash",
    from_lat: 54.72, from_lng: 55.95, to_lat: 54.74, to_lng: 55.97,
    from_text: "Точка теста А", to_text: "Точка теста Б", distance_km: 7, eta_min: 20, price_estimate: 300,
    passenger_name: forOther ? "Тестовый гость" : "Тестовый пассажир", passenger_phone: "",
    for_other: forOther, passenger_rating: 4.9, passenger_trips: 48,
    driver_gross_kop: hasBreakdown ? 30000 : 0, driver_fee_kop: 4500, driver_net_kop: 25500, passenger_price_kop: 30000,
    // Simulate a legacy server: the booker can still be rated, even for a guest.
    can_rate: true, my_stars: forOther && !hasBreakdown ? 2 : 0, paid: false, promo_discount_kop: 0,
  };
  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.fontScale", "xlarge");
      localStorage.setItem("yuldash.session", "synthetic-taxi-done-guest");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
      localStorage.setItem("yuldash.taxi.activeOrder", "701");
    }, { lang, theme, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const method = request.method();
      if (!url.pathname.startsWith(api + "/")) return method === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") return route.fulfill({ json: reads["/me"] });
      if (method === "GET" && path === "/instant/driver/offer" && nextOffer) {
        return route.fulfill({ json: { offer: acceptedNext ? null : nextOffer } });
      }
      if (method === "GET" && path === "/instant/driver/assignment" && nextOffer) {
        return route.fulfill({ json: { order_id: acceptedNext?.id ?? null } });
      }
      if (method === "GET" && path === "/instant/orders/702" && acceptedNext) {
        return route.fulfill({ json: acceptedNext });
      }
      if (method === "GET" && Object.hasOwn(reads, path)) return route.fulfill({ json: reads[path] });
      if (method === "GET" && path === "/instant/orders/701/receipt") {
        return route.fulfill({ json: {
          order_id: 701, role: "driver", from_text: order.from_text, to_text: order.to_text,
          amount: 300, amount_kop: 30000, price_kop: 30000, waiting_fee_kop: 0, promo_discount_kop: 0,
          payment_method: "cash", paid: false, driver_name: "Тестовый водитель", driver_verified: true,
          my_stars: ratings[0]?.stars ?? order.my_stars,
          ...(!legacyReceipt && { for_other: forOther }),
          ...((!legacyReceipt || theme === "dark") && { can_rate: !closedWindow }),
        } });
      }
      if (method === "GET" && path === "/instant/orders/701") return route.fulfill({ json: order });
      if (method === "POST" && path === "/instant/presence/publication") {
        assert.deepEqual(request.postDataJSON(), {});
        return route.fulfill({ json: { publication_id: publicationId } });
      }
      if (method === "POST" && path === "/instant/presence/revoke") {
        assert.equal(request.postDataJSON().publication_id, publicationId);
        return route.fulfill({ json: { ok: true } });
      }
      if (method === "POST" && path === "/instant/presence") return route.fulfill({ json: { ok: true } });
      if (method === "GET") return route.fulfill({ json: [] });
      writes.push(path);
      if (method === "POST" && path === "/instant/orders/701/done") {
        order = { ...order, status: "done", price_final: 300 };
        return route.fulfill({ json: order });
      }
      if (method === "POST" && path === "/instant/orders/701/rate") {
        ratings.push(request.postDataJSON());
        return route.fulfill({ json: { ratee_id: 11, rating: 2, count: 1 } });
      }
      if (method === "POST" && path === "/instant/orders/702/accept" && nextOffer) {
        acceptedNext = { ...nextOffer, status: "accepted", passenger_name: "Следующий пассажир" };
        return route.fulfill({ json: acceptedNext });
      }
      return route.abort();
    });
    page.setDefaultTimeout(9000);
    await page.goto(origin + "/taxi-drive");
    await page.waitForFunction(() => document.documentElement.dataset.fontScale === "xlarge");
    assert.equal(await page.locator("html").evaluate(node => Number(getComputedStyle(node).zoom)), 1.3);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const [finish, completed, other, direct, receipt, back] = labels[lang];
    if (forOther && hasBreakdown) await verifyExpandedDriverSheet(page, finish);
    await page.getByRole("button", { name: finish, exact: true }).click();
    await page.getByRole("heading", { name: completed, exact: true }).waitFor();
    const who = page.locator(".tdc-rate__who");
    assert.equal(await who.locator("strong").innerText(), order.passenger_name);
    assert.equal(await who.locator("small").innerText(), forOther ? other : direct);
    const [riderAmount, totalLabel, netLabel] = money[lang];
    assert.equal(await page.locator(".tdc-hero__amount").innerText(), hasBreakdown ? "255 ₽" : "300 ₽");
    assert.equal(await page.locator(".tdc-hero__label").innerText(), hasBreakdown ? netLabel : totalLabel);
    const cells = page.locator(".tdc-money__cell");
    assert.equal(await cells.nth(0).locator("small").innerText(), riderAmount);
    assert.equal(await cells.nth(0).locator("strong").innerText(), "300 ₽");
    assert.equal(await cells.nth(1).locator("strong").innerText(), hasBreakdown ? "45 ₽" : "—");
    assert.equal(await cells.evaluateAll(items => items.every(el => el.scrollWidth <= el.clientWidth + 1)), true);
    assert.equal(await cells.evaluateAll(items => items.every(cell => {
      const bounds = cell.getBoundingClientRect();
      return [...cell.children].every(label => {
        const range = document.createRange();
        range.selectNodeContents(label);
        const text = range.getBoundingClientRect();
        return text.left >= bounds.left - 1 && text.right <= bounds.right + 1 &&
          label.scrollHeight <= label.clientHeight + 1;
      });
    })), true, "each driver receipt label and amount stays inside its cell");
    assert.equal(await page.getByRole("button", { name: back, exact: true }).isEnabled(), true);
    assert.equal(await page.getByRole("button", { name: new RegExp(receipt) }).isEnabled(), true);
    await who.scrollIntoViewIfNeeded();
    assert.equal(await who.evaluate(el => el.scrollWidth <= el.clientWidth + 1), true);
    assert.deepEqual(writes, ["/instant/orders/701/done"]);
    const card = page.locator(".tdc-rate");
    if (forOther) {
      assert.equal(await card.getByRole("radio").count(), 0, "guest must not offer ratings for the booker");
      assert.equal(await card.getByRole("button").count(), 0);
      assert.equal(await card.locator(".tdc-rate__done").count(), 0);
      assert.deepEqual(ratings, []);
    } else {
      await card.getByRole("radio", { name: lang === "ru" ? "2 звезды" : "2 йондоҙ" }).click();
      await card.getByRole("button", { name: lang === "ru" ? "Опоздание" : "Һуңланы" }).click();
      assert.deepEqual(ratings, []);
      await card.getByRole("button", { name: lang === "ru" ? "Отправить оценку" : "Баһаны ебәреү" }).click();
      await card.getByText(lang === "ru" ? "Спасибо за оценку" : "Баһа өсөн рәхмәт").waitFor();
      assert.deepEqual(ratings, [{ stars: 2, tags: "late" }]);
      assert.deepEqual(writes, ["/instant/orders/701/done", "/instant/orders/701/rate"]);
    }
    if (nextOrder) {
      nextOffer = {
        ...order, id: 702, status: "searching", offer_expires_at: new Date(Date.now() + 60000).toISOString(),
        from_text: "Следующая точка подачи", to_text: "Следующее назначение",
        passenger_name: "", passenger_phone: "", can_rate: false, my_stars: 0,
      };
      await page.getByRole("button", { name: back, exact: true }).click();
      const offer = page.getByRole("dialog");
      await offer.getByText("Следующая точка подачи", { exact: true }).waitFor();
      await offer.getByRole("button", { name: lang === "ru" ? "Принять" : "Ҡабул итеү", exact: true }).click();
      await page.getByText("Следующий пассажир", { exact: true }).first().waitFor();
      assert.equal(await page.getByRole("heading", { name: completed, exact: true }).count(), 0);
      assert.deepEqual(writes, ["/instant/orders/701/done", "/instant/orders/701/rate", "/instant/orders/702/accept"]);
      console.log(lang, theme, "returned to the line and accepted a different order");
      return;
    }
    await page.getByRole("button", { name: new RegExp(receipt) }).click();
    await page.getByText("Заказ № 701", { exact: true }).waitFor();
    const cash = lang === "ru" ? "Наличные получил" : "Аҡсаны алдым";
    assert.equal(await page.getByRole("button", { name: cash }).isEnabled(), true);
    const help = lang === "ru" ? /Проблема с поездкой/ : /Сәфәр менән проблема/;
    assert.equal(await page.getByRole("button", { name: help }).isEnabled(), true);
    const receiptStars = page.locator(".rcpt-rate").getByRole("radio");
    if (forOther || closedWindow) {
      assert.equal(await receiptStars.count(), 0, "a receipt cannot bypass the rating gate");
    } else {
      assert.equal(await receiptStars.count(), 5);
      assert.equal(await receiptStars.nth(1).getAttribute("aria-checked"), "true");
      const sent = page.waitForResponse(origin + api + "/instant/orders/701/rate");
      await receiptStars.nth(3).click();
      assert.equal((await sent).status(), 200);
      await page.locator(".rcpt-rate__ok").waitFor();
      assert.deepEqual(ratings[1], { stars: 4, tags: "" });
    }
    await page.getByRole("button", { name: help }).click();
    await page.getByText(lang === "ru" ? "Что случилось?" : "Нимә булды?").waitFor();
    assert.equal(ratings.length, forOther ? 0 : closedWindow ? 1 : 2);
    console.log(lang, theme, forOther ? "guest" : "direct", hasBreakdown ? "net+fee" : "fare only", "completed card + receipt passed");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({
    headless: true, executablePath: process.env.CHROMIUM_PATH,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      for (const other of [true, false])
        for (const hasBreakdown of [true, false]) await run(browser, lang, theme, other, hasBreakdown);
  for (const lang of ["ru", "ba"]) {
    for (const theme of ["light", "dark"]) await run(browser, lang, theme, false, true, true);
  }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
