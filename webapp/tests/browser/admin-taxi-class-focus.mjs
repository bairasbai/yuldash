// From webapp: VITE_API_BASE=/__taxi_wait_phase npm run build
// Then, with Playwright available: CHROMIUM_PATH=... node tests/browser/admin-taxi-class-focus.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";


const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = `http://127.0.0.1:${server.httpServer.address().port}`;
const api = "/__taxi_wait_phase";
const token = "e30." + Buffer.from('{"sub":"19"}').toString("base64url") + ".fixture";
const applicants = ["Первый водитель стенда", "Второй водитель стенда"];
const applications = applicants.map((name, index) => ({
  id: index + 1, name, status: "approved", class_review_supported: true, review_version: "fixture",
  vehicle: { year: 2023, seats: 5, classes: ["comfort"] },
}));
const labels = {
  ru: { cabinet: "Кабинет админа", taxi: "Таксисты", approved: "Одобрены", edit: "Изменить классы", cancel: "Отмена" },
  ba: { cabinet: "Админ кабинеты", taxi: "Таксистар", approved: "Раҫланған", edit: "Кластарҙы үҙгәртергә", cancel: "Баш тартыу" },
};

async function verify(browser, lang, theme, width) {
  const context = await browser.newContext({ serviceWorkers: "block", colorScheme: theme,
    viewport: { width, height: width === 320 ? 568 : 900 } });
  const text = labels[lang];
  const writes = [];
  const heldSave = Promise.withResolvers();
  const savePath = "/admin/taxi-applications/2/approve";
  try {
    await context.addInitScript(({ lang, theme, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.fontScale", "xlarge");
      localStorage.setItem("yuldash.session", "synthetic-class-focus");
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const path = url.pathname.startsWith(api + "/") ? url.pathname.slice(api.length) : null;
      if (request.method() === "POST" && (path === "/events" || path === "/me/update")) {
        return route.fulfill({ json: { ok: true, language: lang } });
      }
      if (request.method() === "POST" && path === savePath) {
        writes.push(path);
        await heldSave.promise;
        return route.fulfill({ status: 503, json: { detail: "Тестовая ошибка сохранения" } });
      }
      if (request.method() !== "GET") { writes.push(url.pathname); return route.abort(); }
      if (path === null) return route.continue();
      if (path === "/config/features") return route.fulfill({ json: { taxi: true } });
      if (path === "/me") return route.fulfill({ json: { id: 19, role: "admin", name: "Тестовый администратор", language: lang } });
      if (path === "/admin/taxi/pretrip") return route.fulfill({ json: { day: "2026-01-01", items: [] } });
      if (path === "/admin/taxi-applications" && url.searchParams.get("status") === "approved") {
        return route.fulfill({ json: applications });
      }
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    await page.goto(origin);
    await page.getByRole("link", { name: "Профиль", exact: true }).click();
    await page.getByText(text.cabinet, { exact: true }).click();
    await page.getByText(text.taxi, { exact: true }).click();
    await page.waitForURL(origin + "/admin/taxi");
    await page.getByRole("radio", { name: text.approved, exact: true }).click();

    for (const name of applicants) {
      const card = page.getByRole("article").filter({ hasText: name });
      const editor = card.getByRole("button", { name: text.edit, exact: true });
      await editor.press("Enter");
      const firstClass = card.getByRole("checkbox", { name: "Комфорт", exact: true });
      assert.equal(await firstClass.evaluate(input => input === document.activeElement), true);
      const cancel = card.getByRole("button", { name: text.cancel, exact: true });
      await cancel.press("Enter");
      assert.equal(await editor.evaluate(button => button === document.activeElement), true, `${name}: cancel must restore focus to its editor`);
      await page.keyboard.press("Tab");
      assert.equal(await editor.evaluate(button => button === document.activeElement), false, `${name}: Tab must continue from the restored focus`);
    }
    assert.deepEqual(writes, []);
    const first = page.getByRole("article").filter({ hasText: applicants[0] });
    const second = page.getByRole("article").filter({ hasText: applicants[1] });
    const firstEditor = first.getByRole("button", { name: text.edit, exact: true });
    await firstEditor.press("Enter");
    await second.getByRole("button", { name: text.edit, exact: true }).press("Enter");
    const posted = page.waitForRequest(request => request.method() === "POST" &&
      new URL(request.url()).pathname === api + savePath);
    const save = lang === "ru" ? "Сохранить классы" : "Кластарҙы һаҡларға";
    await second.getByRole("button", { name: save, exact: true }).press("Enter");
    await posted;
    await first.getByRole("button", { name: text.cancel, exact: true }).press("Enter");
    assert.equal(await firstEditor.isDisabled(), true);
    assert.equal(await first.evaluate(article => article === document.activeElement), true,
      "Cancel during another card's save must focus the original card");
    heldSave.resolve();
    await second.getByRole("alert").waitFor();
    assert.equal(await firstEditor.isEnabled(), true);
    assert.equal(await first.evaluate(article => article === document.activeElement), true);
    assert.deepEqual(writes, [savePath]);
    const zoom = await page.evaluate(() => getComputedStyle(document.documentElement).zoom);
    assert.equal(zoom, "1.3");
    console.log(`${lang}/${theme}/${width}: focus returns to the correct editor or card during a delayed save`);
  } finally {
    heldSave.resolve();
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] });
  for (const lang of Object.keys(labels)) {
    for (const theme of ["light", "dark"]) {
      for (const width of [320, 1280]) await verify(browser, lang, theme, width);
    }
  }
} finally {
  await browser?.close();
  await new Promise(resolve => server.httpServer.close(resolve));
}
