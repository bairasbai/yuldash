// Build with VITE_API_BASE=/__v52_disruption npm run build, then run this script with Playwright available.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const api = "/__v52_disruption";
const incidentPath = "/incidents/42";
const adminPath = "/admin/incidents";
const routeName = "Сибай → Уфа";
const statement = "Машина заглохла рядом с выездом из города.";
const note = "Модератор изучил обстоятельства отмены.";
const appealText = "Появилось подтверждение эвакуации автомобиля.";
const staleMessage = { ru: "Материалы разбора обновились.", ba: "Ҡарау материалдары яңырҙы." };
const server = await preview({ root, configFile: false, preview: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
console.log("Late disruption preview", origin, "PID", process.pid, new Date().toISOString(), process.cwd());

async function authenticatedPage(browser, role, lang, theme, handleApi) {
  const context = await browser.newContext({
    serviceWorkers: "block", colorScheme: theme, timezoneId: "Asia/Yekaterinburg", viewport: { width: 390, height: 840 },
  });
  try {
    const id = role === "admin" ? 70 : 19;
    const token = "e30." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".fixture";
    await context.addInitScript(({ lang, theme, role, token }) => {
      localStorage.setItem("yuldash.lang", lang);
      localStorage.setItem("yuldash.theme", theme);
      localStorage.setItem("yuldash.session", "synthetic-disruption-" + role);
      localStorage.setItem("yuldash.token", token);
      localStorage.setItem("yuldash.refresh", "synthetic-refresh");
    }, { lang, theme, role, token });
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      const method = request.method();
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith(api + "/")) return method === "GET" ? route.continue() : route.abort();
      const path = url.pathname.slice(api.length);
      if (path === "/me" || path === "/me/update") {
        return route.fulfill({ json: { id, role, verified: true, created_at: "2030-04-01T08:00:00Z" } });
      }
      if (request.headers().authorization !== "Bearer " + token) {
        return route.fulfill({ status: 401, json: {} });
      }
      const reply = handleApi({ role, path, query: url.searchParams, method, request });
      if (reply) return route.fulfill(reply);
      if (method !== "GET") return route.abort();
      return route.fulfill({ json: [] });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    return { context, page };
  } catch (error) {
    await context.close();
    throw error;
  }
}

async function scenario(browser, lang, theme) {
  const t = (ru, ba) => lang === "ru" ? ru : ba;
  const type = t("Водитель поздно отменил бронь", "Йөрөтөүсе бронде һуңлап ғәмәлдән сығарҙы");
  const confirmed = t("Срыв без уважительной причины подтверждён", "Сәфәрҙең етди сәбәпһеҙ өҙөлөүе раҫланды");
  const dismissed = t("Срыв без уважительной причины не подтверждён", "Сәфәрҙең етди сәбәпһеҙ өҙөлөүе раҫланманы");
  const overturn = theme === "light";
  const revisedNote = overturn ? "Подтверждение эвакуации принято." : "Документ об эвакуации относится к другому дню.";
  const verdict = overturn ? dismissed : confirmed;
  const appealResult = overturn
    ? t("Апелляция · прежнее решение отменено", "Ялыу · элекке ҡарар ғәмәлдән сығарылды")
    : t("Апелляция · решение оставлено в силе", "Ялыу · ҡарар үҙ көсөндә ҡалды");
  const unknownReporter = "Удалённый участник (фикстура)";
  const writes = [];
  let incident = {
    id: 42, booking_id: 47, booking_route: routeName, type: "rideshare_driver_disruption",
    reporter_role: "system", reporter_id: null, reporter_name: unknownReporter, reporter_phone: "",
    respondent_id: 19, respondent_name: "Тестовый водитель", respondent_phone: "", severe: false,
    status: "awaiting_response", description: "", evidence_urls: [], respondent_evidence_urls: [],
    respondent_statement: "", responded_at: null, resolution: "", resolution_note: "", resolved_at: null,
    appeal_text: "", appeal_status: "", compensation_kop: 0, fault: "", disruption_revision: 0,
    created_at: "2030-04-10T08:00:00Z", updated_at: "2030-04-10T08:00:00Z",
    disruption_at: "2030-04-10T08:00:00", disruption_pickup_at: "2030-04-10T10:00:00",
  };
  const ordinary = { ...incident, id: 43, type: "rude", status: "under_review", reporter_role: "passenger",
    reporter_id: 11, reporter_name: "Тестовый пассажир", description: "Обычный спор" };

  function handleApi({ role, path, query, method, request }) {
    const driverView = () => ({ ...incident, my_role: "respondent", other_name: unknownReporter });
    if (role === "driver") {
      if (path === "/me/standing") return { json: { standing: "good", strikes: 0, warnings: 0, reliability: 100, can_act: true } };
      if (path === "/incidents/mine") return { json: [driverView()] };
      if (path === incidentPath && method === "GET") return { json: driverView() };
      if (path === incidentPath + "/respond" && method === "POST") {
        const body = request.postDataJSON();
        writes.push(["respond", body]);
        incident = { ...incident, respondent_statement: body.statement, status: "under_review",
          responded_at: "2030-04-10T08:15:00Z", disruption_revision: 1 };
        return { json: driverView() };
      }
      if (path === incidentPath + "/appeal" && method === "POST") {
        const body = request.postDataJSON();
        writes.push(["appeal", body]);
        incident = { ...incident, appeal_text: body.text, appeal_status: "requested", status: "appealed", disruption_revision: 4 };
        return { json: driverView() };
      }
    }
    if (role === "admin" && path === adminPath && method === "GET") {
      const status = query.get("status");
      return { json: [incident, ordinary].filter(item => !status || item.status === status) };
    }
    if (role === "admin" && path === adminPath + "/42/resolve" && method === "POST") {
      const body = request.postDataJSON();
      writes.push(["resolve", body]);
      if (body.expected_disruption_revision !== incident.disruption_revision) {
        return { status: 409, json: { detail: staleMessage } };
      }
      const appealStatus = incident.appeal_status !== "requested"
        ? incident.appeal_status
        : incident.resolution === body.resolution ? "upheld" : "overturned";
      incident = { ...incident, status: "resolved", resolution: body.resolution, fault: body.fault, resolution_note: body.note,
        resolved_at: "2030-04-10T08:30:00Z", disruption_revision: incident.disruption_revision + 1, appeal_status: appealStatus };
      return { json: { ...incident, my_role: "admin", other_name: "" } };
    }
  }

  const driver = await authenticatedPage(browser, "driver", lang, theme, handleApi);
  let admin;
  try {
    const page = driver.page;
    await page.goto(origin + "/fairness");
    await page.getByRole("button", { name: new RegExp(type) }).click();
    await page.getByText(type, { exact: true }).waitFor();
    await page.getByText(routeName, { exact: false }).waitFor();
    await page.getByText(t("Зафиксировано Юлдашем", "Юлдаш теркәгән"), { exact: true }).waitFor();
    assert.equal(await page.getByText(unknownReporter, { exact: false }).count(), 0);
    await page.getByRole("button", { name: t("Отправить объяснение", "Аңлатманы ебәреү"), exact: true }).click();
    await page.getByRole("textbox").fill(" " + statement + " ");
    await page.getByRole("button", { name: t("Отправить", "Ебәреү"), exact: true }).click();
    await page.getByText(statement, { exact: true }).waitFor();

    admin = await authenticatedPage(browser, "admin", lang, theme, handleApi);
    const adm = admin.page;
    await adm.goto(origin + adminPath);
    const card = adm.locator("article").filter({ hasText: type });
    const open = card.getByRole("button", { name: t("Принять решение", "Ҡарар ҡабул итеү"), exact: true });
    const save = card.getByRole("button", { name: t("Сохранить решение", "Ҡарарҙы һаҡлау"), exact: true });
    const confirm = card.getByRole("radio", { name: t("Подтвердить срыв без уважительной причины", "Сәфәрҙең етди сәбәпһеҙ өҙөлөүен раҫларға"), exact: true });
    const dismiss = card.getByRole("radio", { name: t("Не подтвердить срыв без уважительной причины", "Сәфәрҙең етди сәбәпһеҙ өҙөлөүен раҫламаҫҡа"), exact: true });
    const explanation = card.getByRole("textbox", { name: t("Объяснение для водителя", "Йөрөтөүсе өсөн аңлатма") });

    await card.getByText(statement, { exact: true }).waitFor();
    await card.getByText(t("Отмена", "Кире алыу"), { exact: true }).waitFor();
    await card.getByText("10.04, 13:00", { exact: true }).waitFor();
    await card.getByText(t("Посадка по плану", "План буйынса ултырыу"), { exact: true }).waitFor();
    await card.getByText("10.04, 15:00", { exact: true }).waitFor();
    assert.equal(await card.getByText(unknownReporter, { exact: false }).count(), 0);
    await open.click();
    assert.equal(await card.getByRole("radio").count(), 2);
    assert.equal(await card.getByRole("switch").count(), 0);
    assert.equal(await card.getByRole("textbox").count(), 1);
    await confirm.click();
    await explanation.fill("  ");
    assert.equal(await save.isDisabled(), true);
    await explanation.fill(" " + note + " ");
    // The decision was opened against revision 1. A newer explanation arrived before save.
    incident = { ...incident, respondent_statement: statement + " Машину увёз эвакуатор.", disruption_revision: 2 };
    await save.click();
    const conflict = card.getByRole("alert");
    await conflict.waitFor();
    assert.equal(await conflict.textContent(), staleMessage[lang]);
    assert.equal(await save.count(), 0);
    await card.getByRole("button", { name: t("Обновить разбор", "Ҡарауҙы яңыртыу"), exact: true }).click();
    await card.getByText(incident.respondent_statement, { exact: true }).waitFor();
    await open.click();
    assert.equal(await explanation.inputValue(), "");
    await confirm.click();
    await explanation.fill(note);
    await save.click();
    await card.waitFor({ state: "hidden" });

    await page.reload();
    await page.getByText(confirmed, { exact: true }).waitFor();
    await page.getByText(note, { exact: true }).waitFor();
    await page.getByRole("button", { name: t("Подать апелляцию", "Ялыу бирергә"), exact: true }).click();
    await page.getByRole("textbox").fill(appealText);
    await page.getByRole("button", { name: t("Подать", "Бирергә"), exact: true }).click();
    await page.getByText(appealText, { exact: true }).waitFor();
    await page.getByText(confirmed, { exact: true }).waitFor();

    await adm.getByRole("button", { name: t("Апелляции", "Ялыуҙар"), exact: true }).click();
    await card.getByText(appealText, { exact: true }).waitFor();
    await open.click();
    await (overturn ? dismiss : confirm).click();
    await explanation.fill(revisedNote);
    await save.click();
    await card.waitFor({ state: "hidden" });
    await adm.getByRole("button", { name: t("Решённые", "Хәл ителгән"), exact: true }).click();
    await card.getByText(verdict, { exact: true }).waitFor();
    await card.getByText(appealResult, { exact: true }).waitFor();
    await card.getByText(revisedNote, { exact: true }).waitFor();
    await page.reload();
    await page.getByText(verdict, { exact: true }).waitFor();
    await page.getByText(revisedNote, { exact: true }).waitFor();
    await page.getByText(appealResult, { exact: true }).waitFor();
    assert.equal(await page.getByRole("button", { name: t("Подать апелляцию", "Ялыу бирергә") }).count(), 0);

    await adm.getByRole("button", { name: t("На разборе", "Ҡарала"), exact: true }).click();
    const ordinaryCard = adm.locator("article").filter({ hasText: ordinary.description });
    await ordinaryCard.getByRole("button", { name: t("Принять решение", "Ҡарар ҡабул итеү"), exact: true }).click();
    await ordinaryCard.getByRole("radio", { name: t("Страйк", "Страйк"), exact: true }).waitFor();
    await ordinaryCard.getByRole("switch").waitFor();

    assert.deepEqual(writes, [
      ["respond", { statement }],
      ["resolve", { resolution: "late_disruption_confirmed", fault: "respondent", note, expected_disruption_revision: 1 }],
      ["resolve", { resolution: "late_disruption_confirmed", fault: "respondent", note, expected_disruption_revision: 2 }],
      ["appeal", { text: appealText }],
      ["resolve", { resolution: overturn ? "dismissed" : "late_disruption_confirmed",
        fault: overturn ? "none" : "respondent", note: revisedNote, expected_disruption_revision: 4 }],
    ]);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    assert.equal(await adm.locator("html").getAttribute("data-theme"), theme);
    console.log(lang, theme, "объяснение, отказ по старой ревизии, решение и апелляция", incident.appeal_status);
    incident = { ...incident, resolution: "dismissed", fault: "none", appeal_status: "", appeal_text: "" };
    await page.reload();
    await page.getByText(dismissed, { exact: true }).waitFor();
    assert.equal(await page.getByRole("button", { name: t("Подать апелляцию", "Ялыу бирергә") }).count(), 0);
  } finally {
    await Promise.all([driver.context.close(), admin?.context.close()]);
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"])
      await scenario(browser, lang, theme);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
