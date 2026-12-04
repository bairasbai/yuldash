import { readFileSync, realpathSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { API, DB_PATH, EVID, REPO } from "./common.mjs";
import { PWA } from "./pwa.mjs";
import { checkPwaStand } from "./pwa-preflight.mjs";
import { A, AF, sleep, wireFrom, wireSince } from "./stand.mjs";
import * as P from "./pwa-flows.mjs";

const contactDeadlineDelayMs = 90000;

async function withSyntheticContactDeadline(booking, verify) {
  if (!process.env.STAND_DB || !process.env.RSACC_EVIDENCE) {
    throw new Error("Specify the isolated pilot database and evidence folder");
  }
  const path = realpathSync(DB_PATH);
  if (dirname(path) !== realpathSync(EVID) || !/^pilot[\da-z]+\.sqlite$/i.test(basename(path))) {
    throw new Error("Contact deadline changes require a dedicated synthetic pilot database");
  }
  await checkPwaStand(PWA, "http://127.0.0.1:8000", process.env.VITE_API_BASE, API, path);
  const config = readFileSync(join(REPO, "backend", "app", "config.py"), "utf8");
  const hours = Number(/^    chat_after_trip_hours: int = (\d+)$/m.exec(config)?.[1]);
  if (!Number.isInteger(hours) || hours <= 0) throw new Error("Could not derive the configured contact window");
  const db = new DatabaseSync(path, { enableForeignKeyConstraints: true });
  try {
    db.exec("PRAGMA busy_timeout = 3000");
    const old = db.prepare(`
      SELECT ride.depart_at FROM ride JOIN booking ON booking.ride_id = ride.id
      WHERE ride.id = ? AND booking.id = ? AND booking.status = 'done' AND booking.lost_item_until IS NULL
    `).get(booking.ride_id, booking.id);
    if (!old?.depart_at) throw new Error("Expected the completed pilot booking without a lost-item extension");
    const deadline = Date.now() + contactDeadlineDelayMs;
    const departAt = new Date(deadline - hours * 3600000).toISOString().replace("T", " ").replace("Z", "");
    const update = db.prepare("UPDATE ride SET depart_at = ? WHERE id = ? AND depart_at = ?");
    if (update.run(departAt, booking.ride_id, old.depart_at).changes !== 1) {
      throw new Error("Expected exactly one known synthetic departure to change");
    }
    try {
      await verify(deadline);
    } finally {
      if (update.run(old.depart_at, booking.ride_id, departAt).changes !== 1) {
        throw new Error("Could not restore the synthetic departure after checking the window");
      }
    }
  } finally {
    db.close();
  }
}

async function checkAndroidWindow(sc, { booking, passenger, route, section, deadline }) {
  const receiptPath = `/trips/${booking.id}/receipt`;
  const openReceipt = async () => {
    await A.scrollTap(/^Квитанция$/);
    await A.waitFor("Поездка завершена");
  };
  const openedAt = await wireFrom();
  await openReceipt();
  await A.scrollTo(section);
  const fetched = (await wireSince(openedAt)).some(row => row.client === "android" &&
    row.method === "GET" && row.path === receiptPath && row.status === 200);
  sc.check(fetched && Date.now() < deadline, "the Android driver receipt displays both personal stops while the window is open",
    { remainingMs: deadline - Date.now() });
  await sleep(Math.max(0, deadline - Date.now() - 9000));
  const beforeExpiry = A.find(A.dump(), section);
  sc.check(beforeExpiry && Date.now() < deadline, "the Android receipt still displays the section shortly before expiry");
  await sleep(Math.max(0, deadline - Date.now() + 1200));
  await A.waitFor(section, { gone: true, timeout: 10000 });
  const doneTitle = "Поездка завершена";
  for (let swipe = 0; swipe < 4 && !A.find(A.dump(), doneTitle); swipe++) {
    await A.swipeDown(0.55, { from: 0.29 });
  }
  await A.waitFor(doneTitle);
  const current = A.dump();
  const visibleAfterExpiry = await AF.screenTexts(3);
  const amount = `${booking.pay_amount ?? booking.price} ₽`;
  sc.check(A.find(current, route) && !visibleAfterExpiry.includes("Твой участок") &&
    visibleAfterExpiry.some(text => text.replace(/\s+/g, " ").includes(amount)),
    "the already-open Android receipt hides the section as the window expires");
  const reopenAt = await wireFrom();
  await AF.driverCardAction({ passenger, action: /^Открыть поездку$/ });
  await openReceipt();
  const visible = await AF.screenTexts(3);
  const reread = (await wireSince(reopenAt)).some(row => row.client === "android" &&
    row.method === "GET" && row.path === receiptPath && row.status === 200);
  sc.check(reread && !visible.includes(section) && !visible.includes("Твой участок"),
    "Android reopens the same receipt, with its personal stops still hidden");
}

async function checkPwaWindow(sc, { page, booking, deadline }) {
  const match = response => response.request().method() === "GET" &&
    new URL(response.url()).pathname === `/trips/${booking.id}/receipt`;
  const section = page.locator(".receipt section .receipt__route");
  const [first] = await Promise.all([page.waitForResponse(match), page.goto(PWA + `/receipt/${booking.id}`)]);
  await section.waitFor({ state: "visible", timeout: 15000 });
  const data = await first.json();
  const shownStops = (await section.locator(":scope > span").allTextContents()).map(text => text.trim()).filter(Boolean);
  sc.check(first.status() === 200 && data.role === "driver" && data.booking_id === booking.id &&
    shownStops.length === 2 && shownStops[0] === booking.pickup_stop && shownStops[1] === booking.dropoff_stop &&
    data.pickup_stop === booking.pickup_stop && data.dropoff_stop === booking.dropoff_stop &&
    data.completed_contact_remaining_ms > 0 && Date.now() < deadline,
    "PWA shows the original driver's receipt and both stops during the contact window");
  await section.waitFor({ state: "hidden", timeout: Math.max(10000, deadline - Date.now() + 10000) });
  sc.check(Date.now() >= deadline - 500 && await page.locator(".receipt").isVisible(),
    "PWA keeps the open receipt and removes the personal segment at expiry");
  const [fresh] = await Promise.all([page.waitForResponse(match), page.reload()]);
  await page.locator(".receipt").waitFor({ state: "visible", timeout: 15000 });
  const after = await fresh.json();
  sc.check(fresh.status() === 200 && after.booking_id === booking.id &&
    after.role === "driver" && after.pickup_stop == null && after.dropoff_stop == null &&
    after.completed_contact_remaining_ms == null && !(await section.count()),
    "the server and reopened PWA receipt omit the personal stops after expiry");
}

async function checkAndroidCabinetWindow(sc, { booking, passenger, route, section, deadline }) {
  const personal = "Участок: " + section;
  await AF.goHome();
  await AF.openDriverCabinet();
  await A.scrollTo(personal);
  sc.check(Date.now() < deadline, "the driver's Android cabinet shows the personal segment while access is open");
  await sleep(Math.max(0, deadline - Date.now() - 9000));
  const latestVisible = A.find(A.dump(), personal);
  sc.check(latestVisible && Date.now() < deadline, "the segment remains visible on Android shortly before expiry");
  await sleep(Math.max(0, deadline - Date.now() + 1200));
  await A.waitFor(personal, { gone: true, timeout: 10000 });

  const proveSameCard = async () => {
    await A.scrollTo(passenger);
    const state = A.dump();
    const name = A.find(state, passenger);
    const mainRoute = name && AF.below(state, name, route, 280);
    const visible = await AF.screenTexts(2);
    return Boolean(mainRoute && !visible.includes(personal) && !visible.includes("Высадка: " + booking.dropoff_stop));
  };
  sc.check(await proveSameCard(), "the open Android cabinet keeps the original passenger and route but hides the personal segment");
  await AF.goHome();
  const reopenAt = await wireFrom();
  await AF.openDriverCabinet();
  const fresh = await proveSameCard();
  const reread = (await wireSince(reopenAt)).some(row => row.client === "android" && row.method === "GET" &&
    row.path === "/driver/bookings" && row.status === 200);
  sc.check(fresh && reread, "Android reopens the same cabinet with the personal segment still hidden");
}

async function checkPwaCabinetWindow(sc, { page, booking, passenger, route, section, deadline }) {
  const match = response => response.request().method() === "GET" &&
    new URL(response.url()).pathname === "/driver/bookings";
  const open = () => Promise.all([page.waitForResponse(match), P.openDriverCabinet(page)]).then(([response]) => response);
  const first = await open();
  const row = page.locator(`[data-rate-card="${booking.id}"]`);
  const personal = row.getByText("Участок пассажира: " + section, { exact: true });
  await personal.waitFor({ state: "visible" });
  const before = (await first.json()).find(item => item.booking_id === booking.id);
  sc.check(first.ok() && before?.status === "done" && before.pickup_stop === booking.pickup_stop &&
    before.dropoff_stop === booking.dropoff_stop && Date.now() < deadline,
    "PWA shows both stops in the driver's open cabinet before expiry");
  await personal.waitFor({ state: "hidden", timeout: Math.max(10000, deadline - Date.now() + 10000) });
  const keepsCard = async () => await row.getByText(passenger, { exact: true }).isVisible() &&
    await row.getByText(route, { exact: true }).isVisible() && !(await personal.count());
  sc.check(Date.now() >= deadline - 500 && await keepsCard(),
    "PWA hides the personal segment at expiry while keeping the original cabinet row");
  const fresh = await open();
  await row.getByText(passenger, { exact: true }).waitFor({ state: "visible" });
  const after = (await fresh.json()).find(item => item.booking_id === booking.id);
  sc.check(fresh.ok() && after?.status === "done" && after.pickup_stop == null && after.dropoff_stop == null && await keepsCard(),
    "the server and reopened PWA cabinet keep the booking and omit both personal stops");
}

export async function checkDriverCabinetWindow(sc, { page, booking, passenger, route, section, android }) {
  return withSyntheticContactDeadline(booking, deadline => android
    ? checkAndroidCabinetWindow(sc, { booking, passenger, route, section, deadline })
    : checkPwaCabinetWindow(sc, { page, booking, passenger, route, section, deadline }));
}

export async function checkDriverReceiptWindow(sc, { page, booking, passenger, route, section, android }) {
  if (android) {
    // Open the completed trip before starting the short synthetic access window.
    await AF.driverCardAction({ passenger, action: /^Открыть поездку$/ });
    await A.scrollTo(/^Квитанция$/);
  }
  return withSyntheticContactDeadline(booking, deadline => android
    ? checkAndroidWindow(sc, { booking, passenger, route, section, deadline })
    : checkPwaWindow(sc, { page, booking, deadline }));
}
