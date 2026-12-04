import { DatabaseSync } from "node:sqlite";
import * as P from "./pwa-flows.mjs";
import { API, DB_PATH } from "./common.mjs";
import { checkPwaStand } from "./pwa-preflight.mjs";
import { A, AF, q1, sleep, wireFrom, wireSince } from "./stand.mjs";

function minutesAgo(minutes) {
  return new Date(Date.now() - minutes * 60000).toISOString().replace("T", " ").replace("Z", "");
}

function resumedActivityMatches(matches) {
  const activities = A.sh("dumpsys activity activities", { quiet: true });
  return activities.split(/\r?\n/).some(line =>
    /\b(?:topResumedActivity|mResumedActivity)\s*[:=]/i.test(line) && matches(line));
}

async function changeSyntheticTime(statement, ...values) {
  if (process.env.STAND_DB !== DB_PATH || !DB_PATH) throw new Error("The synthetic database must be selected explicitly");
  await checkPwaStand(P.PWA, "http://127.0.0.1:8000", process.env.VITE_API_BASE, API, DB_PATH);
  const database = new DatabaseSync(DB_PATH);
  try {
    if (database.prepare(statement).run(...values).changes !== 1) throw new Error("Expected exactly one synthetic row");
  } finally {
    database.close();
  }
}

export async function driverNoShow(sc, { pair, page, ride, booking, passenger }) {
  const android = pair === "B";
  const policy = await fetch(API + "/safety/policy", { redirect: "error" });
  sc.check(policy.ok && (await policy.json()).control_call_wait_min === 10,
    "the isolated stand enables the agreed ten-minute control-call rule");
  const state = () => q1("SELECT status, control_call_at, no_show, cancel_reason FROM booking WHERE id = ?", booking.id);
  const client = android ? "android" : "browser";
  const callPath = "/bookings/" + booking.id + "/control-call";
  const noShowPath = "/bookings/" + booking.id + "/commands/v1/no-show";
  const offset = await wireFrom();
  const writes = async (path) => (await wireSince(offset)).filter((e) => e.method === "POST" && e.path === path);
  const openTrip = android
    ? () => AF.driverCardAction({ passenger, action: /^Открыть поездку$/ })
    : () => P.driverOpenTrip(page, { passenger });

  await sc.step("driver arrives and confirms a synthetic phone dial attempt", async () => {
    // Move only the synthetic departure so the selected stop is due on both pilot routes.
    await changeSyntheticTime("UPDATE ride SET depart_at = ? WHERE id = ? AND status = 'active'", minutesAgo(45), ride.id);
    await openTrip();
    if (android) {
      await A.tapEnabledText(/^Я выехал$/);
      await A.tapEnabledText(/^Подъезжаю$/);
      await A.scrollTap(/^Контрольный звонок$/, { swipeFrom: 0.62 });
      const deadline = Date.now() + 20000;
      let dialer = false;
      while (Date.now() < deadline) {
        dialer = resumedActivityMatches(line => /dialer|com\.android\.phone/i.test(line));
        if (dialer) break;
        await sleep(400);
      }
      sc.check(dialer, "Android opens the dialer without placing a call");
      // The first Back can dismiss the dial pad and leave the dialer in front.
      for (let attempt = 0; attempt < 4 && !resumedActivityMatches(line => line.includes(A.PKG + "/")); attempt++) {
        A.back();
        await sleep(700);
      }
      await A.waitFor("Моя поездка", { timeout: 15000 });
      await A.scrollTo("Подтвердить попытку звонка", { swipeFrom: 0.62 });
    } else {
      await P.click(page, P.btn(page, /^Выехал$/), "depart toward the booked stop");
      await P.click(page, P.btn(page, /^Подъезжаю$/).first(), "arrive for the booked stop");
      await P.click(page, P.btn(page, /^Контрольный звонок$/), "open the passenger contact");
      // Exercise the real link handler without handing the synthetic number to the host OS.
      await page.evaluate(() => document.addEventListener("click", (event) => {
        if (event.target instanceof Element && event.target.closest('a[href^="tel:"]')) event.preventDefault();
      }, { capture: true, once: true }));
      await page.getByRole("link", { name: "Позвонить пассажиру", exact: true }).click();
      await P.btn(page, /^Подтвердить попытку звонка$/).waitFor({ timeout: 20000 });
    }
    sc.check(!state().control_call_at && (await writes(callPath)).length === 0,
      "the dial action itself does not confirm a call");
    if (android) await A.tapEnabledText("Подтвердить попытку звонка");
    else await P.click(page, P.btn(page, /^Подтвердить попытку звонка$/), "confirm the call attempt");

    const deadline = Date.now() + 20000;
    let confirmations = [];
    while (Date.now() < deadline) {
      confirmations = await writes(callPath);
      if (confirmations.length) break;
      await sleep(300);
    }
    sc.check(confirmations.length === 1 && confirmations[0].status === 200 && confirmations[0].client === client &&
      Boolean(state().control_call_at) && state().status === "confirmed", "one successful confirmation starts waiting");
    if (android) {
      await A.scrollTo(/^Не пришёл — можно отметить с /, { swipeFrom: 0.62 });
      const label = await A.scrollTo(/^Не пришёл$/, { swipeFrom: 0.62 });
      sc.check(label.enabled === "false" || label.parent?.enabled === "false",
        "Android displays a disabled no-show action before the waiting period ends");
    } else {
      const action = P.btn(page, /^Не пришёл$/);
      await action.waitFor({ timeout: 20000 });
      sc.check(await action.isDisabled(), "PWA disables no-show before the waiting period ends");
    }
    sc.check((await writes(noShowPath)).length === 0, "no no-show command has reached the server");
  });

  await sc.step("driver confirms no-show after the synthetic waiting period", async () => {
    await changeSyntheticTime(
      "UPDATE booking SET control_call_at = ? WHERE id = ? AND ride_id = ? AND status = 'confirmed' AND control_call_at IS NOT NULL",
      minutesAgo(11), booking.id, ride.id);
    if (!android) await page.reload();
    await openTrip();
    let confirmationButton;
    if (android) {
      await A.scrollTap(/^Не пришёл$/, { swipeFrom: 0.62 });
      confirmationButton = await A.waitFor("Да, не пришёл");
    } else {
      await P.click(page, P.btn(page, /^Не пришёл$/), "review no-show consequences");
      await P.btn(page, /^Да, не пришёл$/).waitFor({ timeout: 20000 });
    }
    sc.check(state().status === "confirmed" && (await writes(noShowPath)).length === 0,
      "reviewing the no-show dialog does not change the booking");
    if (android) {
      A.screencap("android-no-show-confirmation");
      A.tapXY(...A.center(confirmationButton));
    } else {
      await P.click(page, P.btn(page, /^Да, не пришёл$/), "confirm no-show");
    }

    const deadline = Date.now() + 20000;
    let commands = [];
    while (Date.now() < deadline) {
      commands = await writes(noShowPath);
      if (commands.length) break;
      await sleep(300);
    }
    const final = state();
    sc.check(commands.length === 1 && commands[0].status === 200 && commands[0].client === client &&
      final.status === "cancelled" && final.no_show === 1 && final.cancel_reason === "no_show",
      "one no-show command cancels the original booking with the right reason");
    sc.check(q1("SELECT seats_left FROM ride WHERE id = ?", ride.id).seats_left === ride.seats_left &&
      q1("SELECT COUNT(*) AS n FROM booking WHERE ride_id = ?", ride.id).n === 1,
      "the original seats are available and the booking is retained only in history");
  });

  await sc.step("the passenger sees the saved no-show cancellation", async () => {
    if (android) {
      await page.goto(P.PWA + "/booking/" + booking.id);
      await page.getByText("Отменена", { exact: true }).first().waitFor({ timeout: 20000 });
    } else {
      await AF.goHome();
      await AF.nav("Поездки");
      await A.tapText("История");
      await A.scrollTo("Отменена");
    }
    sc.check((await writes(noShowPath)).length === 1, "opening the passenger result does not repeat no-show");
  });
}
