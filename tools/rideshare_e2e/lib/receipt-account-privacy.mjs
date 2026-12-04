import { PWA, pwaLogin } from "./pwa.mjs";
import { A, AF, ACC, sleep, userIdOf, wireFrom, wireSince } from "./stand.mjs";

async function checkAndroidAccountSwitch(sc, { booking, androidOwner, participantIds, section, price }) {
  const receiptPath = `/trips/${booking.id}/receipt`;
  const bookingPaths = new Set([
    receiptPath, `/bookings/${booking.id}/details`, `/bookings/${booking.id}/role`,
  ]);
  const privateText = ["Твой участок", section, `${price} ₽`, "Поездка завершена", booking.boarding_code];
  const showsOldReceipt = () => {
    const nodes = A.dump();
    return privateText.some(text => text && A.find(nodes, text));
  };
  const openReceiptNotification = (recipient) => A.adb([
    "shell", "am", "start", "-W", "-n", "com.yuldash.app/.MainActivity",
    "--es", "type", "booking_done", "--es", "id", String(booking.id),
    "--es", "recipient_user_id", String(recipient),
  ], { quiet: true });

  const doneTitle = "Поездка завершена";
  for (let swipe = 0; swipe < 4 && !A.find(A.dump(), doneTitle); swipe++) {
    await A.swipeDown(0.55, { from: 0.29 });
  }
  await A.waitFor(doneTitle);
  await AF.logout();
  await AF.login(ACC.pwaStranger);
  await AF.goHome();
  const username = AF.containsRe(ACC.pwaStranger.firstName);
  await A.waitFor(username);
  const other = userIdOf(ACC.pwaStranger);
  sc.check(other && !participantIds.includes(other),
    "Android has switched to an account outside the original booking");
  sc.check(!showsOldReceipt(), "Android has cleared the previous receipt after sign-out");

  const oldOffset = await wireFrom();
  openReceiptNotification(androidOwner);
  await sleep(1800);
  const oldCalls = (await wireSince(oldOffset)).filter(row => row.client === "android" && bookingPaths.has(row.path));
  sc.check(oldCalls.length === 0 && !showsOldReceipt(),
    "an old Android notification for the previous account opens no booking and sends no private request");

  const foreignOffset = await wireFrom();
  openReceiptNotification(other);
  const deadline = Date.now() + 18000;
  let refused;
  while (Date.now() < deadline && !refused) {
    if (showsOldReceipt()) throw new Error("Android displayed the old receipt after switching accounts");
    const rows = (await wireSince(foreignOffset)).filter(row => row.client === "android" && bookingPaths.has(row.path));
    if (rows.some(row => row.status === 200)) throw new Error("The former Android booking returned successful private data");
    refused = rows.find(row => row.status === 403 || row.status === 404);
    if (!refused) await sleep(400);
  }
  sc.check(refused && !showsOldReceipt(), "Android denies the booking to the new account and keeps the old data hidden",
    { booking_id: booking.id, status: refused?.status });
}

async function checkPwaAccountSwitch(sc, { page, booking, participantIds, price }) {
  const path = `/receipt/${booking.id}`;
  const match = response => response.request().method() === "GET" &&
    new URL(response.url()).pathname === `/trips/${booking.id}/receipt`;
  const [allowed] = await Promise.all([page.waitForResponse(match), page.goto(PWA + path)]);
  await page.locator(".receipt").waitFor({ state: "visible", timeout: 15000 });
  const stops = [booking.pickup_stop, booking.dropoff_stop];
  const segment = page.locator(".receipt section .receipt__route");
  const renderedStops = (await segment.locator(":scope > span").allTextContents()).map(text => text.trim()).filter(Boolean);
  sc.check(allowed.status() === 200 && renderedStops.join("|") === stops.join("|"),
    "the original PWA account opens its completed receipt and sees its segment");

  await page.goto(PWA + "/settings");
  await page.getByText("Выйти из аккаунта", { exact: true }).click();
  await page.getByRole("button", { name: "Выйти", exact: true }).click();
  await page.waitForURL(/\/(login|map|onboarding)(?:\?|$)/, { timeout: 15000 });
  await pwaLogin(page, { ...ACC.pwaStranger, method: "sms" });
  const other = userIdOf(ACC.pwaStranger);
  sc.check(other && !participantIds.includes(other),
    "the same browser profile is now signed in as someone outside that booking");

  const [refused] = await Promise.all([page.waitForResponse(match), page.goto(PWA + path)]);
  await page.getByText("Повторить", { exact: true }).waitFor({ state: "visible", timeout: 15000 });
  const body = (await page.locator("body").innerText()).replace(/\s+/g, " ");
  const privateText = [...stops, `${price} ₽`, "Код посадки", booking.boarding_code];
  sc.check(refused.status() === 403 && !(await page.locator(".receipt").count()) &&
    !(await page.locator('a[href^="tel:"]').count()) && privateText.every(text => !text || !body.includes(text)),
    "PWA denies the former receipt and does not display the route, phone, price or boarding code",
    { booking_id: booking.id, status: refused.status() });
}

export async function checkReceiptAccountSwitch(sc, { page, booking, section, price, androidOwner, participantIds }) {
  await sc.step("switch accounts on Android without exposing the former booking", () =>
    checkAndroidAccountSwitch(sc, { booking, androidOwner, participantIds, section, price }));
  await sc.step("switch accounts in the same PWA profile without exposing the former receipt", () =>
    checkPwaAccountSwitch(sc, { page, booking, participantIds, price }));
}
