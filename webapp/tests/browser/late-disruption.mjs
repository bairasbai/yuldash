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
      const reply = await handleApi({ role, path, query: url.searchParams, method, request });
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

async function detourAdminScenario(browser, lang, theme) {
  const t = (ru, ba) => lang === "ru" ? ru : ba;
  const reported = "Высадили у поворота.";
  const title = t("Согласованный заезд сорвался", "Килешелгән өҫтәмә инеү өҙөлдө");
  const explanation = "Проверены отметки и версия водителя.";
  const availableAt = "2030-04-10T08:00:00";
  let detour = {
    id: 84, type: "rideshare_agreed_detour", status: "under_review", booking_id: 106,
    reporter_name: "Пассажир", respondent_name: "Водитель", booking_route: routeName,
    reporter_phone: "", respondent_phone: "", description: reported, respondent_statement: statement,
    evidence_urls: [], respondent_evidence_urls: [], appeal_text: "", appeal_status: "",
    severe: false, resolution: "", created_at: availableAt,
    detour_context: {
      kind: "dropoff", proposal_version: 4, agreed_at: availableAt, departed_at: availableAt,
      boarded_at: availableAt, cancelled_at: "2030-04-10T09:00:00",
      completed_at: null, passenger_confirmed_at: null,
      driver_reported_emergency: "detour_emergency_impassable_road",
    },
  };
  const sent = [];
  const { context, page } = await authenticatedPage(browser, "admin", lang, theme, ({ path, query, method, request }) => {
    if (path === adminPath && method === "GET") {
      return { json: query.get("status") === detour.status ? [detour] : [] };
    }
    if (path === adminPath + "/84/resolve" && method === "POST") {
      const body = request.postDataJSON();
      sent.push(body);
      if (body.expected_detour_revision !== detour.detour_revision) {
        return { status: 409, json: { detail: staleMessage } };
      }
      const appealStatus = detour.status !== "appealed" ? ""
        : body.resolution === detour.resolution ? "upheld" : "overturned";
      detour = {
        ...detour, status: "resolved", resolution: body.resolution, resolution_note: body.note,
        detour_revision: detour.detour_revision + 1, appeal_status: appealStatus,
      };
      return { json: detour };
    }
  });
  try {
    await page.goto(origin + adminPath);
    const card = page.locator("article").filter({ hasText: title });
    const open = card.getByRole("button", { name: t("Принять решение", "Ҡарар ҡабул итеү"), exact: true });
    const refresh = card.getByRole("button", { name: t("Обновить разбор", "Ҡарауҙы яңыртыу"), exact: true });
    const save = card.getByRole("button", { name: t("Сохранить решение", "Ҡарарҙы һаҡлау"), exact: true });
    const confirm = card.getByRole("radio", { name: t("Подтвердить нарушение", "Ҡағиҙә боҙолоуын раҫларға") });
    const dismiss = card.getByRole("radio", { name: t("Нарушение не подтвердилось", "Ҡағиҙә боҙолоуы раҫланманы") });
    const firstConfirmed = lang === "ru";
    const overturned = theme === "light";
    const secondConfirmed = overturned ? !firstConfirmed : firstConfirmed;
    const first = firstConfirmed ? confirm : dismiss;
    const second = secondConfirmed ? confirm : dismiss;
    const noteBox = card.getByRole("textbox", { name: t("Объяснение для обеих сторон", "Ике яҡҡа ла аңлатма") });

    await card.getByText(reported).waitFor();
    await card.getByText(t("Для высадки", "Төшөү өсөн")).waitFor();
    await card.getByText(t("Причина со слов водителя", "Йөрөтөүсе һүҙҙәре буйынса сәбәп")).waitFor();
    await card.getByText(t("Проезд закрыт", "Юл ябыҡ")).waitFor();
    assert.equal(await card.getByText(t("Нет отметки", "Билдә юҡ"), { exact: true }).count(), 2);
    await open.click();
    assert.equal(await card.getByRole("radio").count(), 2);
    assert.equal(await card.getByRole("switch").count(), 0);
    await refresh.waitFor();
    assert.equal(await save.count(), 0);
    assert.equal(sent.length, 0);
    detour = { ...detour, detour_revision: 0 };
    await refresh.click();
    await open.click();
    await first.click();
    assert.equal(await save.isDisabled(), true);
    await noteBox.fill(explanation);
    detour = { ...detour, respondent_statement: "Поступило новое объяснение.", detour_revision: 1 };
    await save.click();
    const conflict = card.getByRole("alert");
    await conflict.waitFor();
    assert.equal(await conflict.textContent(), staleMessage[lang]);
    assert.equal(await save.count(), 0);
    await refresh.click();
    await card.getByText(detour.respondent_statement).waitFor();
    await open.click();
    assert.equal(await noteBox.inputValue(), "");
    await first.click();
    await noteBox.fill(explanation);
    await save.click();
    await card.waitFor({ state: "hidden" });

    await page.getByRole("button", { name: t("Решённые", "Хәл ителгән"), exact: true }).click();
    await card.getByText(explanation).waitFor();
    assert.equal(await card.getByRole("button", { name: t("Пересмотреть решение", "Ҡарарҙы ҡабат ҡарау") }).count(), 0);

    detour = { ...detour, status: "appealed", appeal_status: "requested", appeal_text: appealText, detour_revision: 3 };
    await page.getByRole("button", { name: t("Апелляции", "Ялыуҙар"), exact: true }).click();
    await card.getByText(appealText).waitFor();
    await open.click();
    await second.click();
    await noteBox.fill(explanation);
    await save.click();
    await card.waitFor({ state: "hidden" });
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const decision = (confirmed, revision) => ({
      resolution: confirmed ? "detour_violation_confirmed" : "dismissed",
      fault: confirmed ? "respondent" : "none", note: explanation, expected_detour_revision: revision,
    });
    assert.deepEqual(sent, [decision(firstConfirmed, 0), decision(firstConfirmed, 1), decision(secondConfirmed, 3)]);
    await page.getByRole("button", { name: t("Решённые", "Хәл ителгән"), exact: true }).click();
    await card.getByText(overturned
      ? t("Апелляция · прежнее решение отменено", "Ялыу · элекке ҡарар ғәмәлдән сығарылды")
      : t("Апелляция · решение оставлено в силе", "Ялыу · ҡарар үҙ көсөндә ҡалды"), { exact: true }).waitFor();
    await card.getByText(secondConfirmed
      ? t("Нарушение подтверждено", "Ҡағиҙә боҙолоуы раҫланды")
      : t("Нарушение не подтвердилось", "Ҡағиҙә боҙолоуы раҫланманы"), { exact: true }).waitFor();
    console.log("Detour review", lang, theme, "missing/stale revision, verdict and appeal", detour.appeal_status);
  } finally {
    await context.close();
  }
}

async function detourPartiesScenario(browser, lang, theme) {
  const t = (ru, ba) => lang === "ru" ? ru : ba;
  const draft = "Подъехал к остановке, но проезд закрыли.";
  const appeal = "Прошу проверить время перекрытия.";
  const confirmation = lang === "ru";
  let detour = {
    id: 85, booking_id: 192, booking_route: routeName, type: "rideshare_agreed_detour",
    status: "under_review", reporter_role: "passenger", description: "Заезд не состоялся.",
    respondent_statement: "", responded_at: null, severe: false, resolution: "", resolution_note: "",
    appeal_text: "", appeal_status: "", evidence_urls: [], respondent_evidence_urls: [],
    compensation_kop: 0, created_at: "2030-04-10T08:00:00Z", detour_context: { kind: "dropoff" },
  };
  const sent = [];
  function handleApi({ role, path, method, request }) {
    const my_role = role === "driver" ? "respondent" : role === "admin" ? "admin" : "reporter";
    const view = () => ({ ...detour, my_role, other_name: "Другой участник" });
    if (path === "/incidents/85" && method === "GET") return { json: view() };
    if (method === "POST" && ["/incidents/85/respond", "/incidents/85/appeal"].includes(path)) {
      const body = request.postDataJSON();
      sent.push([path, role, body]);
      if (body.expected_detour_revision !== detour.detour_revision) {
        return { status: 409, json: { detail: staleMessage } };
      }
      if (path.endsWith("/respond")) {
        assert.equal(role, "driver");
        assert.equal(detour.status, "under_review");
        detour = { ...detour, respondent_statement: body.statement, responded_at: "2030-04-10T10:00:00Z",
          detour_revision: detour.detour_revision + 1 };
      } else {
        assert.equal(detour.status, "resolved");
        assert.equal(detour.appeal_status, "");
        detour = { ...detour, status: "appealed", appeal_status: "requested", appeal_text: body.text,
          detour_revision: detour.detour_revision + 1 };
      }
      return { json: view() };
    }
  }

  const driver = await authenticatedPage(browser, "driver", lang, theme, handleApi);
  let passenger;
  let admin;
  const url = origin + "/incidents/85";
  const exact = name => ({ name, exact: true });
  const appealLabel = t("Подать апелляцию", "Ялыу бирергә");
  const respondLabel = t("Отправить объяснение", "Аңлатманы ебәреү");
  try {
    passenger = await authenticatedPage(browser, "passenger", lang, theme, handleApi);
    admin = await authenticatedPage(browser, "admin", lang, theme, handleApi);
    await Promise.all([driver.page.goto(url), passenger.page.goto(url), admin.page.goto(url)]);
    const title = t("Согласованный заезд сорвался", "Килешелгән өҫтәмә инеү өҙөлдө");
    await Promise.all([passenger.page.getByText(title).waitFor(), admin.page.getByText(title).waitFor()]);
    assert.equal(await passenger.page.getByRole("button", exact(t("Мы решили миром", "Тыныслыҡ менән хәл иттек"))).count(), 0);
    await passenger.page.getByText(t("Заезд для высадки", "Төшөү өсөн өҫтәмә инеү")).waitFor();
    assert.equal(await passenger.page.getByRole("button", exact(respondLabel)).count(), 0);
    assert.equal(await admin.page.getByRole("button", exact(respondLabel)).count(), 0);

    const d = driver.page;
    const open = d.getByRole("button", exact(respondLabel));
    const refresh = d.getByRole("button", exact(t("Обновить разбор", "Ҡарауҙы яңыртыу")));
    const send = d.getByRole("button", exact(t("Отправить", "Ебәреү")));
    await open.click();
    await d.getByRole("textbox").fill(draft);
    await refresh.waitFor();
    assert.equal(await send.count(), 0);
    assert.equal(sent.length, 0);
    detour = { ...detour, detour_revision: 0 };
    await refresh.click();
    await send.waitFor();
    assert.equal(await d.getByRole("textbox").inputValue(), draft);
    detour = { ...detour, detour_revision: 1 };
    await send.click();
    await d.getByRole("alert").waitFor();
    await refresh.waitFor();
    await refresh.click();
    await send.waitFor();
    assert.equal(await d.getByRole("textbox").inputValue(), draft);
    assert.equal(sent.length, 1);
    await send.click();
    await d.getByText(draft, { exact: true }).waitFor();
    await open.click();
    await d.getByRole("textbox").fill(draft + " Проверьте.");
    const verdict = confirmation ? "detour_violation_confirmed" : "dismissed";
    detour = { ...detour, status: "resolved", resolution: verdict, resolution_note: note, detour_revision: 3 };
    await send.click();
    await refresh.click();
    await d.getByText(t("Состояние разбора изменилось. Это действие уже недоступно.",
      "Бәхәсте ҡарау хәле үҙгәрҙе. Был ғәмәл башҡарыла алмай.")).waitFor();
    assert.equal(await d.getByRole("textbox").count(), 0);
    await admin.page.reload();
    await admin.page.getByText(note, { exact: true }).waitFor();
    assert.equal(await admin.page.getByRole("button", exact(appealLabel)).count(), 0);

    const appellant = theme === "light" ? driver : passenger;
    const other = theme === "light" ? passenger : driver;
    await appellant.page.reload();
    await appellant.page.getByRole("button", exact(appealLabel)).click();
    await appellant.page.getByRole("textbox").fill(appeal);
    await appellant.page.getByRole("button", exact(t("Подать", "Бирергә"))).click();
    await appellant.page.getByText(appeal, { exact: true }).waitFor();
    await appellant.page.getByText(note, { exact: true }).waitFor();
    await other.page.reload();
    await other.page.getByText(appeal, { exact: true }).waitFor();
    assert.equal(await other.page.getByRole("button", exact(appealLabel)).count(), 0);
    assert.deepEqual(sent, [
      ["/incidents/85/respond", "driver", { statement: draft, expected_detour_revision: 0 }],
      ["/incidents/85/respond", "driver", { statement: draft, expected_detour_revision: 1 }],
      ["/incidents/85/respond", "driver", { statement: draft + " Проверьте.", expected_detour_revision: 2 }],
      ["/incidents/85/appeal", theme === "light" ? "driver" : "passenger", { text: appeal, expected_detour_revision: 3 }],
    ]);
    console.log("Detour parties", lang, theme, "roles, draft, stale response and single appeal", verdict);
  } finally {
    await Promise.all([driver.context.close(), passenger?.context.close(), admin?.context.close()]);
  }
}

async function detourRouteChangeScenario(browser) {
  const newCaseText = "Другая синтетическая поездка.";
  const opening = {
    id: 85, type: "rideshare_agreed_detour", status: "under_review", my_role: "respondent",
    description: "Исходное дело.", respondent_statement: "", evidence_urls: [],
    respondent_evidence_urls: [], appeal_status: "", appeal_text: "", resolution: "",
    created_at: "2030-04-10T08:00:00Z", other_name: "Другой участник",
  };
  const requested = Promise.withResolvers();
  const proceed = Promise.withResolvers();
  let hold = false;
  const { context, page } = await authenticatedPage(browser, "driver", "ru", "light", async ({ path, method }) => {
    if (path === "/incidents/86" && method === "GET") {
      return { json: { ...opening, id: 86, description: newCaseText, detour_revision: 0 } };
    }
    if (path === "/incidents/85" && method === "GET") {
      if (hold) {
        requested.resolve();
        await proceed.promise;
      }
      return { json: opening };
    }
  });
  try {
    await page.goto(origin + "/incidents/85");
    await page.getByRole("button", { name: "Отправить объяснение", exact: true }).click();
    hold = true;
    await page.getByRole("button", { name: "Обновить разбор", exact: true }).click();
    await requested.promise;
    const aborted = page.waitForEvent("requestfailed", { predicate: req => req.url().endsWith(api + "/incidents/85") });
    await page.evaluate(() => {
      window.history.pushState(window.history.state, "", "/incidents/86");
      window.dispatchEvent(new PopStateEvent("popstate", { state: window.history.state }));
    });
    await page.getByText(newCaseText, { exact: true }).waitFor();
    await aborted;
    proceed.resolve();
    await page.getByRole("button", { name: "Отправить объяснение", exact: true }).waitFor();
    console.log("Detour parties: leaving the case aborts a pending refresh");
  } finally {
    proceed.resolve();
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  for (const lang of ["ru", "ba"])
    for (const theme of ["light", "dark"]) {
      await scenario(browser, lang, theme);
      await detourAdminScenario(browser, lang, theme);
      await detourPartiesScenario(browser, lang, theme);
    }
  await detourRouteChangeScenario(browser);
} finally {
  await browser?.close();
  await new Promise((resolve, reject) => server.httpServer.close(error => error ? reject(error) : resolve()));
}
