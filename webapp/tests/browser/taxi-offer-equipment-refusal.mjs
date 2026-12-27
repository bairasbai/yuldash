// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__taxi_wait_phase";
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const refusals = {
  taxi_offer_options_changed: {
    ru: "У машины нет нужных опций. Пропусти заказ.",
    ba: "Машинала кәрәкле өҫтәмәләр юҡ. Заказды үткәреп ебәр.",
  },
  taxi_offer_class_changed: {
    ru: "Подходящий класс машины больше недоступен. Пропусти заказ.",
    ba: "Машинаның тура килгән класы хәҙер мөмкин түгел. Заказды үткәреп ебәр.",
  },
  taxi_offer_driver_offline: {
    ru: "Ты не на линии. Пропусти заказ.",
    ba: "Һин линияла түгел. Заказды үткәреп ебәр.",
  },
  taxi_offer_preference_changed: {
    ru: "Заказ больше не подходит по условиям подбора. Пропусти заказ.",
    ba: "Заказ хәҙер һайлау шарттарына тура килмәй. Заказды үткәреп ебәр.",
  },
};
const labels = {
  ru: ["Входящий заказ", "Принять", "Пропустить"],
  ba: ["Яңы заказ", "Ҡабул итеү", "Үткәреп ебәреү"],
};
const reads = {
  "/instant/driver/assignment": { order_id: null },
  "/me": { id: 19, role: "driver", verified: true },
  "/taxi/application": {
    id: 1, status: "approved", docs_expired: false, osago_photo_required: false,
    osago_url: null, created_at: "2026-01-01", inn: "", permit_number: "", birth_date: "1990-01-01",
    license_since_year: 2010, osago_until: null, permit_until: null, inspection_until: null,
  },
  "/driver/status": { online: true, verified: true, docs_status: "verified" },
  "/taxi/pretrip": { confirmed: true },
  "/driver/debt": {
    unpaid_kop: 0, pending_kop: 0, due_at: null, overdue: false, blocked: false, block_reason: null,
    threshold_kop: 50000, sbp: { phone: "", name: "" }, weeks: [], pay_now_kop: 0, pay_now_due_at: null,
  },
  "/instant/workday": { net_today_kop: 0, seconds_online: 120, remaining_sec: 3600, orders_today: 0 },
  "/instant/zone": { work_city: "Уфа" },
  "/instant/demand": { zones: [] },
};

const pickupDisclosure = {
  ru: "Доплата за подачу ещё не рассчитана и не входит в сумму.",
  ba: "Килеп алыу өсөн өҫтәмә хаҡ әлегә иҫәпләнмәгән һәм суммаға инмәй.",
};

async function run(browser, lang, theme, code, message, priceCase, offerHeight = 750, withStopsAndInset = false) {
  const heartbeat = code === "presence_denied" || code === "presence_offline";
  const denialStatus = code === "presence_offline" ? 409 : 403;
  const debtBlocked = code === "blocked_debt";
  const pretripBlocked = code === "blocked_pretrip";
  const blocked = debtBlocked ? "debt" : pretripBlocked ? "pretrip" : null;
  const waiting = blocked !== null || heartbeat || code === "waiting";
  const offlineError = { ru: "Не удалось уйти с линии", ba: "Линиянан сығып булманы" };
  const polls = [];
  let heartbeatReplies = 0;
  let statusChecked = false;
  let driverOnline = reads["/driver/status"].online;
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, reducedMotion: "reduce",
    isMobile: !!priceCase, hasTouch: !!priceCase,
    viewport: { width: 320, height: offerHeight },
  });
  const writes = [];
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  const token = "e30." + Buffer.from(JSON.stringify({ sub: "19" })).toString("base64url") + ".fixture";
  const now = new Date("2026-12-13T07:29:00Z");
  let offer = waiting ? null : {
    id: 701, offer_expires_at: new Date(+now + 22500).toISOString(), status: "offered",
    from_text: "Точка теста А", to_text: "Точка теста Б", distance_km: 7, eta_min: 20,
    category: "standard", payment_method: "cash", price_estimate: 450, options: ["seat_1_4"],
    passenger_rating: 4.9, passenger_trips: 48, promo_discount_kop: 0,
  };
  if (priceCase) {
    const knownFee = priceCase === "known_fee" ? 9000 : 0;
    const promo = priceCase === "pending" ? 3000 : 0;
    Object.assign(offer, {
      from_text: "Уфа, улица Менделеева, 158, вход со стороны парковки",
      to_text: "Баймакский район, село Большебасаево, улица Центральная, у сельского клуба",
      price_estimate: 500 + knownFee / 100, driver_gross_kop: 50000 + knownFee,
      driver_net_kop: 48500 + knownFee, driver_fee_kop: 1500, driver_fee_percent: 3,
      pickup_pending: priceCase === "pending", pickup_fee_kop: knownFee,
      pickup_enroute: priceCase === "known_fee",
      promo_discount_kop: promo, passenger_price_kop: 50000 + knownFee - promo,
    });
  }
  if (withStopsAndInset) offer.stops = [
    { lat: 54.71, lng: 56.04, text: "Скрытая проверочная точка один", done: false },
    { lat: 54.72, lng: 56.05, text: "Скрытая проверочная точка два", done: false },
  ];
  try {
    if (waiting) await context.addInitScript(delayFirstFix => {
      const fix = () => ({ coords: { latitude: 54.7351, longitude: 55.9587 }, timestamp: Date.now() });
      Object.defineProperty(navigator, "geolocation", { value: {
        watchPosition() { return 1; },
        getCurrentPosition(callback) {
          if (delayFirstFix) {
            window.firstFix = () => callback(fix());
            delayFirstFix = false;
          } else callback(fix());
        },
        clearWatch() {},
      } });
    }, heartbeat);
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.fontScale", "xlarge");
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-taxi-offer-equipment");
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
      if (path === "/me") return route.fulfill({ json: reads["/me"] });
      if (path === "/me/update" && method === "POST") {
        return route.fulfill({ json: { ok: true, language: request.postDataJSON().language } });
      }
      if (path === "/driver/status" && method === "GET") {
        if (writes.length === 1) statusChecked = true;
        return route.fulfill({ json: { ...reads[path], online: driverOnline } });
      }
      if (path === "/driver/debt" && method === "GET" && debtBlocked) {
        return route.fulfill({ json: {
          ...reads[path], pending_kop: 15050, blocked: true, block_reason: "declare_stale",
          weeks: [{ week: "2026-12-07", amount_kop: 15050, status: "pending" }],
        } });
      }
      if (method === "GET" && Object.hasOwn(reads, path)) return route.fulfill({ json: reads[path] });
      if (method === "GET" && path === "/instant/driver/offer") {
        if (heartbeat) {
          polls.push("GET");
          if (polls.length === 3) return route.fulfill({ status: 503, json: {} });
          return route.fulfill({ json: polls.length === 1 ? { offer: null, blocked: "debt" } : { offer: null } });
        }
        return route.fulfill({ json: { offer, blocked } });
      }
      if (method === "POST" && path === "/instant/presence") {
        if (heartbeat) {
          polls.push("POST");
          heartbeatReplies++;
          if (heartbeatReplies === 1) return route.fulfill({ status: denialStatus, json: {} });
          if (heartbeatReplies === 2) {
            return route.fulfill({ json: { ok: false, shift_seconds_online: 120, shift_remaining_sec: 3600 } });
          }
        }
        return route.fulfill({ json: { ok: true, shift_seconds_online: 120, shift_remaining_sec: 3600 } });
      }
      if (method === "GET") return route.fulfill({ json: [] });
      writes.push(path);
      if (debtBlocked && method === "POST" && path === "/driver/online") {
        assert.deepEqual(request.postDataJSON(), { online: false });
        if (writes.length === 1) return route.fulfill({ status: 503, json: { detail: offlineError } });
        driverOnline = false;
        return route.fulfill({ json: { online: driverOnline } });
      }
      if (path === "/instant/orders/701/accept") {
        offer = null;
        return route.fulfill({ status: code === "taxi_offer_driver_offline" ? 403 : 409, json: { detail: { ...message, code } } });
      }
      if (path === "/instant/orders/701/decline") {
        offer = null;
        return route.fulfill({ json: {} });
      }
      return route.abort();
    });
    page.setDefaultTimeout(9000);
    await page.clock.install({ time: now });
    if (heartbeat) await page.clock.pauseAt(new Date(+now + 60_000));
    await page.goto(origin + "/taxi-drive");
    const font = page.locator('html[data-font-scale="xlarge"]');
    await font.waitFor({ state: "attached" });
    assert.equal(await font.evaluate(node => Number(getComputedStyle(node).zoom)), 1.3);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    if (waiting) {
      const ru = lang === "ru";
      const pill = page.locator(".tdw-pill");
      const strip = page.locator(".tdw-blocked:not(.tdw-blocked--warn)");
      const exit = page.getByRole("button", { name: ru ? "Уйти с линии" : "Линиянан сығыу" });
      const searching = ru ? "На линии · ищем заказ" : "Линияла · заказ эҙләйбеҙ";
      const paused = ru ? "На паузе" : "Паузала";
      if (pretripBlocked) {
        await strip.getByText(ru ? "Подтверди готовность к смене" : "Сменаға әҙерлегеңде раҫла").waitFor();
        assert.equal(await strip.locator("span").innerText(), ru ? "Открой предрейсовую проверку" : "Рейс алдынан тикшереүҙе ас");
        assert.equal(await pill.innerText(), paused);
        assert.equal(await exit.isEnabled(), true);
        assert.deepEqual(writes, []);
        console.log(lang, theme, code, "pretrip pause explained");
        return;
      }
      if (heartbeat) {
        const debt = strip.getByText(ru ? "Линия на паузе из-за комиссии" : "Комиссия арҡаһында линия паузала");
        const observe = async (path, status, trigger) => {
          const pending = page.waitForResponse(r => r.url().endsWith(path));
          await trigger();
          const response = await pending;
          assert.equal(response.status(), status);
          await response.finished();
        };
        await debt.waitFor();
        await observe("/instant/presence", denialStatus, () => page.evaluate(() => window.firstFix()));
        await observe("/instant/driver/offer", 503, () => page.clock.fastForward(3100));
        assert.equal(await debt.isVisible(), true);
        assert.equal(await pill.innerText(), paused);
        await observe("/instant/driver/offer", 200, () => page.clock.fastForward(3100));
        await strip.getByText(ru ? "Новые заказы недоступны" : "Яңы заказдар алып булмай").waitFor();
        assert.equal(await pill.innerText(), paused);
        await observe("/instant/presence", 200, () => page.clock.fastForward(9000));
        assert.equal(await pill.innerText(), paused);
        assert.equal(await exit.isEnabled(), true);
        await observe("/instant/presence", 200, () => page.clock.fastForward(15100));
        await pill.getByText(searching, { exact: true }).waitFor();
        assert.equal(await strip.count(), 0);
        assert.deepEqual(polls.slice(0, 4), ["GET", "POST", "GET", "GET"]);
        assert.deepEqual(writes, []);
        console.log(lang, theme, code, "debt priority, polling failure and heartbeat recovery passed");
        return;
      }
      await pill.getByText(debtBlocked ? paused : searching, { exact: true }).waitFor();
      for (const stop of ["peek", "half"]) {
        if (stop === "half") await page.getByRole("button", { name: ru ? "Развернуть панель" : "Панелде йәйеү" }).click();
        await page.locator(`.taxi-sheet-scaffold[data-stop="${stop}"]`).waitFor();
        assert.equal(await exit.isEnabled(), true);
        if (debtBlocked) {
          assert.equal(await strip.count(), 1);
          assert.equal(await strip.isVisible(), true);
          assert.equal(await strip.locator("strong").innerText(), ru ? "Линия на паузе из-за комиссии" : "Комиссия арҡаһында линия паузала");
          assert.equal(await strip.locator("span").innerText(), ru ? "Проверь статус комиссии в кабинете" : "Кабинетта комиссияның торошон тикшер");
          if (stop === "peek") {
            assert.deepEqual(writes, []);
            await exit.click();
            await page.getByRole("alert").filter({ hasText: offlineError[lang] }).waitFor();
            assert.equal(statusChecked, true);
            assert.equal(await exit.isEnabled(), true);
            assert.equal(await strip.isVisible(), true);
          }
          assert.doesNotMatch(await page.locator("body").innerText(), /ищем заказ|ищем следующий|заказ эҙләйбеҙ|заказды эҙләйбеҙ|позовём|саҡырырбыҙ|Сообщим, когда появится заказ|Заказ барлыҡҡа килһә хәбәр итербеҙ|Оплати в кабинете|Кабинетта түлә/i);
        } else if (stop === "half") {
          assert.equal(await strip.count(), 0);
          await page.getByText(ru ? "Ищем заказ рядом" : "Яҡында заказ эҙләйбеҙ", { exact: true }).waitFor();
          await page.getByText(ru ? "Сообщим, когда появится заказ" : "Заказ барлыҡҡа килһә хәбәр итербеҙ").waitFor();
        }
      }
      if (debtBlocked) {
        await exit.click();
        await page.getByRole("switch", { name: ru ? /Я на линии/ : /Мин эштә/, checked: false }).waitFor();
        const debtCard = page.locator("section.debt-card");
        await debtCard.getByText(ru ? "Перевод не подтверждён" : "Күсереү раҫланмаған", { exact: true }).waitFor();
        assert.equal(await debtCard.getByText("150,50 ₽", { exact: true }).first().isVisible(), true);
        assert.match(await debtCard.innerText(), ru ? /Напиши в поддержку и приложи чек/ : /Ярҙам хеҙмәтенә яҙ һәм чекты ебәр/);
        assert.equal(await debtCard.getByRole("button", { name: ru ? "Я оплатил" : "Түләнем" }).count(), 0);
        assert.deepEqual(writes, ["/driver/online", "/driver/online"]);
        assert.equal(await page.getByText(offlineError[lang]).count(), 0);
      } else assert.deepEqual(writes, []);
      console.log(lang, theme, code, "driver waiting passed");
      return;
    }
    if (withStopsAndInset) {
      // Имитируем нижний отступ 34 px при масштабе 1,3. Это не прогон на iPhone.
      await page.addStyleTag({ content: ".toffer__actions { padding-bottom: calc(var(--space-sm) + 26px); }" });
    }
    const [title, accept, skip] = labels[lang];
    const dialog = page.getByRole("dialog", { name: title, exact: true });
    if (priceCase) {
      const body = await dialog.innerText();
      if (priceCase === "known_fee") {
        assert.ok(body.includes(lang === "ru" ? "Тебе по пути" : "Юл ыңғайы"));
        assert.doesNotMatch(body, /половинная|вдвое|яртылаш|ике тапҡыр/i);
      }
      const acceptButton = dialog.getByRole("button", { name: accept, exact: true });
      const descriptionId = await acceptButton.getAttribute("aria-describedby");
      if (withStopsAndInset) {
        const count = dialog.getByText(lang === "ru" ? "Остановки по пути: 2" : "Юлдағы туҡталыштар: 2", { exact: true });
        assert.equal(await count.evaluate(node => {
          const box = node.getBoundingClientRect();
          const hit = document.elementFromPoint((box.left + box.right) / 2, (box.top + box.bottom) / 2);
          return box.top >= 0 && box.bottom <= innerHeight && (hit === node || node.contains(hit));
        }), true, "stop count must be visible on the first frame");
        assert.ok(!body.includes("Скрытая проверочная точка"), "stop addresses must not be shown");
      }
      if (priceCase === "pending") {
        assert.ok(body.includes(pickupDisclosure[lang]));
        assert.ok(descriptionId);
        const qualification = await dialog.evaluate((node, id) => {
          const scroll = node.querySelector(".toffer__scroll");
          const notice = document.getElementById(id);
          const action = node.querySelector(".toffer__actions").getBoundingClientRect();
          const box = notice?.getBoundingClientRect();
          return {
            message: notice?.textContent,
            visible: !!box && box.width > 0 && box.height > 0 && !scroll.contains(notice) &&
              scroll.scrollTop === 0 && box.left >= 0 && box.right <= innerWidth &&
              box.top >= 0 && box.bottom <= action.top && action.bottom <= innerHeight,
          };
        }, descriptionId);
        assert.equal(qualification.message, pickupDisclosure[lang]);
        assert.equal(qualification.visible, true, "disclosure must be visible without scrolling before accept");
        assert.ok(body.includes(lang === "ru" ? "Без доплаты за подачу: 500" : "Килеп алыу өҫтәмәһенән тыш: 500"));
        assert.ok(body.includes(lang === "ru" ? "Со скидкой без доплаты: 470" : "Ташлама менән, өҫтәмәһеҙ: 470"));
        assert.ok(!body.includes(lang === "ru" ? "Пассажир платит 500" : "Пассажир 500 ₽ түләй"));
      } else {
        assert.ok(!body.includes(pickupDisclosure[lang]));
        assert.equal(descriptionId, null);
        const known = lang === "ru" ? "Подача: 90" : "Килеп алыу: 90";
        assert.equal(body.includes(known), priceCase === "known_fee");
      }
      assert.equal(await acceptButton.isEnabled(), true);
      assert.equal(await acceptButton.evaluate(button => {
        const box = button.getBoundingClientRect();
        const hit = document.elementFromPoint((box.left + box.right) / 2, (box.top + box.bottom) / 2);
        return box.top >= 0 && box.bottom <= innerHeight && (hit === button || button.contains(hit));
      }), true, "accept must be reachable without scrolling");
      for (const stop of await dialog.locator(".route-tl__item").all()) {
        await stop.scrollIntoViewIfNeeded();
        assert.equal(await stop.evaluate(row => {
          const bounds = row.getBoundingClientRect();
          const port = row.closest(".toffer__scroll").getBoundingClientRect();
          return bounds.height > 0 && bounds.top >= port.top - 0.5 && bounds.bottom <= port.bottom + 0.5;
        }), true, "route caption and address line must fit together after scrolling");
      }
      assert.deepEqual(writes, []);
      console.log(lang, theme, priceCase, "pickup disclosure before accept passed");
      return;
    }
    await dialog.getByRole("button", { name: accept, exact: true }).click();
    await dialog.waitFor({ state: "detached" });
    const note = page.getByRole("status").filter({ hasText: message[lang] });
    assert.equal(await note.innerText(), message[lang]);
    assert.deepEqual(writes, ["/instant/orders/701/accept"]);
    console.log(lang, theme, code, "terminal refusal passed");
  } finally {
    await context.close();
    assert.deepEqual(pageErrors, [], `${lang} ${theme} ${code}: uncaught browser errors`);
  }
}

let browser;
try {
  browser = await chromium.launch({
    headless: true, executablePath: process.env.CHROMIUM_PATH,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });
  for (const lang of ["ru", "ba"]) for (const theme of ["light", "dark"]) {
    if (!process.env.TAXI_PENDING_ONLY && !process.env.TAXI_COMBINED_ONLY) {
      await run(browser, lang, theme, "waiting", null);
      await run(browser, lang, theme, "blocked_debt", null);
      await run(browser, lang, theme, "blocked_pretrip", null);
      await run(browser, lang, theme, "presence_denied", null);
      await run(browser, lang, theme, "presence_offline", null);
    }
    for (const offerHeight of [568, 480]) {
      if (!process.env.TAXI_COMBINED_ONLY) {
        for (const priceCase of ["known_zero", "known_fee", "pending"]) {
          await run(browser, lang, theme, null, null, priceCase, offerHeight);
        }
      }
      await run(browser, lang, theme, null, null, "pending", offerHeight, true);
    }
    if (!process.env.TAXI_PENDING_ONLY && !process.env.TAXI_COMBINED_ONLY) {
      for (const [code, message] of Object.entries(refusals)) await run(browser, lang, theme, code, message);
    }
  }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
