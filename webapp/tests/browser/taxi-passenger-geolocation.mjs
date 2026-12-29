// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const server = await preview({
  configFile: false,
  logLevel: "error",
  preview: { host: "127.0.0.1", port: 0 },
});
const origin = `http://127.0.0.1:${server.httpServer.address().port}`;
const api = "/__taxi_wait_phase";
const pickup = { address: "Тестовый адрес А", lat: 52.61, lng: 58.31 };
const token = "e30." + Buffer.from('{"sub":"19"}').toString("base64url") + ".fixture";

async function run(browser, { lang, theme, width, height }, permission) {
  const ru = lang === "ru";
  const context = await browser.newContext({
    serviceWorkers: "block",
    colorScheme: theme,
    viewport: { width, height },
  });
  const unexpectedWrites = [];
  const savedPickups = [];
  try {
    await context.addInitScript(({ lang, theme, permission, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.fontScale", "xlarge");
      localStorage.setItem("yuldash.session", "synthetic-taxi-geolocation");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
      if (permission === "denied") return;
      Object.defineProperty(navigator, "geolocation", {
        configurable: true,
        value: permission === "missing" ? undefined : {
          getCurrentPosition(_success, reject) {
            const deny = () => reject({ code: 1, message: "Synthetic permission denial" });
            if (window.holdNextLocation) {
              window.holdNextLocation = false;
              window.denyLocation = deny;
            } else {
              queueMicrotask(deny);
            }
          },
          watchPosition() { return 1; },
          clearWatch() {},
        },
      });
    }, { lang, theme, permission, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const path = url.pathname.startsWith(api + "/") ? url.pathname.slice(api.length) : null;
      if (path === "/me/update" && request.method() === "POST") {
        return route.fulfill({ json: { ok: true, language: lang } });
      }
      if (path === "/places/recent" && request.method() === "POST") {
        savedPickups.push(request.postDataJSON());
        return route.fulfill({ json: { id: 1, ...pickup } });
      }
      if (request.method() !== "GET") {
        unexpectedWrites.push(url.pathname);
        return route.abort();
      }
      if (!path) return route.continue();
      if (path === "/config/features") return route.fulfill({ json: { taxi: true } });
      if (path === "/me") return route.fulfill({ json: { id: 19, role: "passenger", language: lang } });
      if (path === "/instant/availability") return route.fulfill({ json: { enabled: true } });
      if (path === "/instant/nearby-drivers") return route.fulfill({ json: { drivers: [] } });
      if (path === "/places/recent") {
        return route.fulfill({ json: [pickup] });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    if (permission === "denied") {
      const session = await context.newCDPSession(page);
      const { targetInfo } = await session.send("Target.getTargetInfo");
      await session.send("Browser.setPermission", {
        browserContextId: targetInfo.browserContextId,
        origin,
        permission: { name: "geolocation" },
        setting: "denied",
      });
    }
    await page.goto(origin + "/taxi");
    if (permission === "denied") {
      const actual = await page.evaluate(async () =>
        (await navigator.permissions.query({ name: "geolocation" })).state,
      );
      assert.equal(actual, "denied");
    }
    const address = page.getByRole("textbox", { name: ru ? "Откуда едем" : "Ҡайҙан барабыҙ", exact: true });
    const locate = page.getByRole("button", {
      name: ru ? "Определить моё место" : "Урынымды билдәләү",
      exact: true,
    });
    const notice = page.getByRole("status").filter({
      hasText: ru
        ? "Не видим твоё место. Введи адрес подачи в поле «Откуда»."
        : "Урыныңды билдәләй алманыҡ. «Ҡайҙан» яланына адрес яҙ.",
    });
    await address.focus();
    if (permission === "late-denial") {
      await page.evaluate(() => { window.holdNextLocation = true; });
    }
    await locate.click();

    if (permission !== "late-denial") {
      await notice.waitFor();
      const textVisible = await notice.evaluate(async (node) => {
        await Promise.allSettled(node.getAnimations().map(animation => animation.finished));
        const text = document.createRange();
        text.selectNodeContents(node);
        const lines = Array.from(text.getClientRects());
        return lines.length > 0 && lines.every(line =>
          [0.25, 0.5, 0.75].every(fraction => node.contains(document.elementFromPoint(
            line.left + line.width / 2, line.top + line.height * fraction,
          ))),
        );
      });
      assert.equal(textVisible, true, "the address list must not cover the geolocation instructions");
      const sheet = page.locator(".taxi-sheet-scaffold");
      const stop = await sheet.getAttribute("data-stop");
      await notice.click();
      assert.equal(await sheet.getAttribute("data-stop"), stop, "reading the notice must not collapse the form");
      await address.focus();
      await page.keyboard.press("Tab");
      await page.keyboard.press("Tab");
      assert.equal(await locate.evaluate(button => button === document.activeElement), true);
      await page.keyboard.press("Enter");
      await notice.waitFor();
    }
    const panel = page.getByRole("region", { name: ru ? "Панель поездки" : "Сәфәр панеле", exact: true });
    const back = page.getByRole("button", { name: ru ? "Назад" : "Артҡа", exact: true });
    await panel.evaluate(node => Promise.allSettled(node.getAnimations().map(animation => animation.finished)));
    const panelBox = await panel.boundingBox();
    const backBox = await back.boundingBox();
    assert.ok(panelBox && backBox && panelBox.y >= backBox.y + backBox.height,
      "the order sheet must start below the map back button");

    await address.focus();
    await Promise.all([
      page.waitForResponse(response =>
        response.url() === origin + api + "/places/recent" && response.request().method() === "POST",
      ),
      page.getByRole("button", { name: pickup.address, exact: true }).click(),
    ]);
    await page.locator(".taxi-route__chosen").filter({ hasText: pickup.address }).waitFor();
    if (permission === "late-denial") {
      await page.evaluate(async () => {
        window.denyLocation();
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      });
    }
    assert.equal(await notice.count(), 0, "a resolved pickup must not show the geolocation prompt");
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).zoom), "1.3");
    assert.deepEqual(savedPickups, [pickup]);
    assert.deepEqual(unexpectedWrites, []);
    console.log(lang, theme, `${width}x${height}`, permission, "pickup remains usable");
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({
    headless: true,
    executablePath: process.env.CHROMIUM_PATH,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });
  const viewports = [{ width: 320, height: 350 }, { width: 320, height: 568 }, { width: 1280, height: 900 }];
  const profiles = ["ru", "ba"].flatMap(lang =>
    ["light", "dark"].flatMap(theme => viewports.map(viewport => ({ lang, theme, ...viewport }))),
  );
  for (const profile of profiles) {
    for (const permission of ["missing", "denied", "late-denial"]) {
      await run(browser, profile, permission);
    }
  }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
