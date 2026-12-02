// One fresh QA stand per mode. The fixture is the public JSON from seed-offer-reload.py.
// Usage: node offer-reload.mjs before-forward|after-commit fixture.json
// Requires Playwright on Node's module path. CHROMIUM_PATH may select an installed Chromium.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { API, db, sleep } from "./lib/common.mjs";
import { checkPwaStand, verifyPwaClient } from "./lib/pwa-preflight.mjs";

const [mode, fixtureFile] = process.argv.slice(2);
assert(["before-forward", "after-commit"].includes(mode) && fixtureFile,
  "Usage: node offer-reload.mjs before-forward|after-commit fixture.json");
const fixture = JSON.parse(readFileSync(fixtureFile, "utf8"));
const web = "http://127.0.0.1:4173";
const api = "http://127.0.0.1:8000";
const stand = await checkPwaStand(web, api, process.env.VITE_API_BASE, API, process.env.STAND_DB);
assert.equal(fixture.run_id, stand.runId, "Fixture belongs to a different stand");
for (const id of [fixture.response_id, fixture.request_id, fixture.ride_id, fixture.passenger.id, fixture.driver.id]) {
  assert(Number.isSafeInteger(id) && id > 0, "Invalid fixture ID");
}
assert.notEqual(fixture.passenger.id, fixture.driver.id);
const acceptPath = `/responses/${fixture.response_id}/accept`;
const responsesPath = `/requests/${fixture.request_id}/responses`;
const blocked = [];
const result = { mode, states: {}, roles: {} };

async function control(path, body) {
  const response = await fetch("http://127.0.0.1:8099" + path, {
    method: body ? "POST" : "GET", body: body && JSON.stringify(body),
    redirect: "error", signal: AbortSignal.timeout(5000),
  });
  assert.equal(response.status, 200, "Local proxy control failed: " + path);
  return response.json();
}

function snapshot(stage) {
  const connection = db();
  try {
    const ride = connection.prepare("SELECT seats_left FROM ride WHERE id = ?").get(fixture.ride_id);
    const offer = connection.prepare("SELECT status, booking_id FROM requestresponse WHERE id = ?").get(fixture.response_id);
    const bookings = connection.prepare(
      "SELECT id, passenger_id, seats, price, pickup_stop, dropoff_stop FROM booking WHERE ride_id = ? ORDER BY id"
    ).all(fixture.ride_id);
    return result.states[stage] = { seats: ride.seats_left, offer, bookings };
  } finally {
    connection.close();
  }
}

function assertEmpty(stage) {
  const { seats, offer, bookings } = snapshot(stage);
  assert.equal(seats, 3);
  assert.equal(offer.status, "offered");
  assert.equal(offer.booking_id, null);
  assert.equal(bookings.length, 0);
}

function assertBooked(stage) {
  const { seats, offer, bookings } = snapshot(stage);
  assert.equal(seats, 2);
  assert.equal(offer.status, "accepted");
  assert.equal(bookings.length, 1);
  const [booking] = bookings;
  assert.equal(booking.id, offer.booking_id);
  assert.equal(booking.passenger_id, fixture.passenger.id);
  assert.equal(booking.seats, 1);
  assert.equal(booking.price, 450);
  assert.equal(booking.pickup_stop, "Ургаза");
  assert.equal(booking.dropoff_stop, "Бурибай");
  return booking.id;
}

function reply(page, path, method) {
  return page.waitForResponse(response => response.url() === api + path && response.request().method() === method);
}

async function login(browser, account) {
  const context = await browser.newContext({
    serviceWorkers: "block", viewport: { width: 390, height: 844 }, locale: "ru-RU",
  });
  await verifyPwaClient(context, stand, blocked);
  const page = await context.newPage();
  await page.goto(web + "/login");
  await page.getByRole("button", { name: "Войти по номеру телефона" }).click();
  await page.getByRole("textbox", { name: "Номер телефона" }).fill(account.phone);
  const [challenge] = await Promise.all([
    reply(page, "/auth/request-code", "POST"), page.getByRole("button", { name: "Получить код" }).click(),
  ]);
  assert.equal(challenge.status(), 200);
  const code = (await challenge.json()).dev_code;
  assert.match(code, /^\d{6}$/);
  await page.getByRole("textbox", { name: "Код из SMS" }).fill(code);
  const [verified] = await Promise.all([
    reply(page, "/auth/verify", "POST"), page.getByRole("button", { name: "Войти", exact: true }).click(),
  ]);
  assert.equal(verified.status(), 200);
  assert.equal((await verified.json()).user.id, account.id);
  await page.waitForURL(url => url.pathname !== "/login");
  return page;
}

async function waitForHeld(accepts) {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    const held = (await accepts()).find(event => event.outcome === "response_held");
    if (held) return held;
    await sleep(50);
  }
  throw new Error("The proxy did not receive the server's response");
}

async function openBooking(page, role, bookingId) {
  await page.getByRole("button", { name: "Открыть бронь" }).click();
  await page.waitForURL(web + "/trip/" + bookingId);
  await page.locator(".info-row__v").filter({ hasText: /450\s*₽/ }).first().waitFor();
  result.roles[role] = { bookingId, rubles: 450 };
}

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_PATH || undefined,
  args: ["--disable-background-networking", "--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"],
});
let faultSet = false;
try {
  result.chromium = browser.version();
  assertEmpty("initial");
  const passenger = await login(browser, fixture.passenger);
  const offerUrl = web + responsesPath;
  await passenger.goto(offerUrl);
  const choose = passenger.getByRole("button", { name: "Поехать с ним" });
  const open = passenger.getByRole("button", { name: "Открыть бронь" });
  await choose.waitFor();
  const offset = (await control("/log")).length;
  const accepts = async () => (await control("/log?from=" + offset)).filter(
    event => event.method === "POST" && event.path === acceptPath
  );
  const fault = { method: "POST", path: "^" + acceptPath + "$", tag: "offer-reload-" + mode };
  const before = mode === "before-forward";
  await control("/fault", before
    ? { ...fault, mode: "before-forward", untilClear: true }
    : { ...fault, mode: "hold-response", count: 1 });
  faultSet = true;

  // The client rereads the offer after an ambiguous acceptance. A held response
  // lets us inspect the committed row before the browser hears about the loss.
  let held;
  let bookingId;
  const [reconciliation] = await Promise.all([
    reply(passenger, responsesPath, "GET"),
    (async () => {
      await choose.click();
      if (before) return;
      held = await waitForHeld(accepts);
      assert.equal(held.status, 200);
      bookingId = assertBooked("committedWhileResponseHeld");
      assert.equal(passenger.url(), offerUrl);
      await control("/fault/release", { id: held.n });
    })(),
  ]);
  assert.equal(reconciliation.status(), 200);
  await (before ? choose : open).waitFor();
  if (before) assertEmpty("afterLoss");
  else assert.equal(assertBooked("afterLoss"), bookingId);

  const failureEvents = await accepts();
  if (before) {
    assert.equal(failureEvents.length, 1, "Unexpected acceptance before manual retry");
    assert.equal(failureEvents[0].outcome, "held_before_forward");
  } else {
    assert.equal(failureEvents.length, 2);
    assert.equal(failureEvents[0].n, held.n);
    assert.equal(failureEvents[1].outcome, "held_response_dropped");
    assert.equal(failureEvents[1].held, held.n);
  }
  await control("/fault", { mode: "clear" });
  faultSet = false;
  const [reload] = await Promise.all([reply(passenger, responsesPath, "GET"), passenger.reload()]);
  assert.equal(reload.status(), 200);
  await (before ? choose : open).waitFor();
  assert.deepEqual(await accepts(), failureEvents, "Reload issued another acceptance");

  if (before) {
    assertEmpty("afterReload");
    const [accepted] = await Promise.all([reply(passenger, acceptPath, "POST"), choose.click()]);
    assert.equal(accepted.status(), 200);
    bookingId = (await accepted.json()).booking_id;
    assert.equal(assertBooked("afterManualRetry"), bookingId);
    await passenger.waitForURL(web + "/trip/" + bookingId);
    await passenger.goto(offerUrl);
  } else {
    assert.equal(assertBooked("afterReload"), bookingId);
    assert.equal(await choose.count(), 0);
  }
  await openBooking(passenger, "passenger", bookingId);
  const driver = await login(browser, fixture.driver);
  await driver.goto(web + "/my-responses");
  await openBooking(driver, "driver", bookingId);
  assert.equal(assertBooked("afterRoleReads"), bookingId);
  const final = await accepts();
  if (before) {
    assert.equal(final.length, failureEvents.length + 1);
    assert.equal(final.at(-1).status, 200);
    assert.equal(final.at(-1).outcome, undefined);
  } else {
    assert.deepEqual(final, failureEvents);
  }
  assert(final.every(event => event.client === "browser"));
  assert.deepEqual(blocked, [], "PWA requested an unexpected origin");
  result.acceptWire = final.map(({ n, method, path, status, outcome, held }) => ({ n, method, path, status, outcome, held }));
  console.log(JSON.stringify({ status: "PASS", ...result }, null, 2));
} finally {
  try {
    if (faultSet) await control("/fault", { mode: "clear" });
  } finally {
    await browser.close();
  }
}
