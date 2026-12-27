import { A, AF, fault, sleep, wireFrom, wireSince } from "./stand.mjs";
import { openProfile, PWA, shot } from "./pwa.mjs";

const listPath = "^/bookings/mine$";
const savedButton = "Открыть сохранённый паспорт";

async function androidOffline(sc, verify) {
  const tunnel = () => /\btcp:8000 tcp:8000\s*$/m.test(A.adb(["reverse", "--list"], { quiet: true }));
  sc.check(A.SERIAL === process.env.ANDROID_SERIAL && /^emulator-\d+$/.test(A.SERIAL) && tunnel() &&
    A.sh("settings get global airplane_mode_on", { quiet: true }).trim() === "1" &&
    A.sh("settings get global wifi_on", { quiet: true }).trim() === "0" &&
    !A.sh("ip route show default", { quiet: true }).trim() &&
    !A.sh("ip -6 route show default", { quiet: true }).trim(), "the isolated Android can reach only the local tunnel");
  const before = A.pid();
  A.forceStop();
  try {
    A.adb(["reverse", "--remove", "tcp:8000"]);
    sc.check(!tunnel(), "Android lost its only API route");
    A.launch();
    await A.waitFor("Поездки", { timeout: 45000 });
    const after = A.pid();
    sc.check(before && after && before !== after, "Android started in a new process without the API", { before, after });
    await AF.nav("Поездки");
    await A.tapText("Активные");
    await verify();
  } finally {
    A.forceStop();
    A.adb(["reverse", "tcp:8000", "tcp:8000"]);
    sc.check(tunnel(), "the isolated Android loopback tunnel was restored");
  }
}

async function openAndroidPassport() {
  await A.tapXY(...A.center(await A.scrollTo(savedButton)));
  await A.waitFor("Паспорт поездки", { timeout: 20000 });
}

async function pwaOffline(sc, profile, bookingId, verify) {
  const offset = await wireFrom();
  const cold = await openProfile(profile, { withoutApi: true });
  try {
    // Reach the local shell, with API and WebSocket blocked before its first navigation.
    await cold.page.addInitScript(() => Object.defineProperty(navigator, "onLine", { get: () => false }));
    await cold.page.goto(PWA, { waitUntil: "domcontentloaded" });
    await cold.page.getByRole("button", { name: "Открыть сохранённую поездку", exact: true }).click({ timeout: 25000 });
    await cold.page.waitForURL(new RegExp(`/trip/${bookingId}$`));
    await verify(cold.page);
    sc.check(!(await wireSince(offset)).some(event => event.client === "browser"),
      "no Chromium API request reached the stand during the cold read");
  } finally {
    await cold.ctx.close();
  }
}

export async function passportAfterPassengerList(sc, { pair, booking, readBooking, route, cardText, profile, passengerContext, markBoarded }) {
  const android = pair === "A";
  const client = android ? "android" : "browser";
  const stagePath = `^/bookings/${booking.id}(?:/|$)`;
  let pwaList;
  try {
    await sc.step("the confirmed passport contains the unused code after cold start", async () => {
      if (android) {
        // The visible code can precede completion of the asynchronous passport write.
        await sleep(8000);
        await androidOffline(sc, async () => {
          await openAndroidPassport();
          sc.check(!!(await A.scrollTo(booking.boarding_code)), "the confirmed Android copy has the code");
        });
      } else {
        await passengerContext.close();
        await pwaOffline(sc, profile, booking.id, async page => {
          await page.getByText(booking.boarding_code, { exact: true }).waitFor({ state: "visible" });
        });
      }
    });

    await sc.step("the passenger list learns boarding after a lost response and manual retry", async () => {
      await fault({ mode: "before-forward", path: stagePath, client, untilClear: true, tag: "passport-private-reads" });
      await fault({ mode: "before-forward", method: "WS", path: "^/", client, untilClear: true, tag: "passport-passenger-ws" });
      const start = await wireFrom();
      await markBoarded();
      const boarded = readBooking();
      sc.check(boarded?.id === booking.id && boarded.status === "onboard" && !!boarded.onboard_at,
        "the driver marked the same booking onboard in SQLite");
      await fault({ mode: "drop", method: "GET", path: listPath, client, tag: "passport-list-drop" });
      await fault({ mode: "before-forward", method: "GET", path: listPath, client, untilClear: true, tag: "passport-list-retries" });
      if (android) {
        A.launch();
        await A.waitFor("Поездки", { timeout: 45000 });
        await AF.nav("Поездки");
        // A historical summary can appear above the list error.
        await A.scrollTo("Не удалось загрузить поездки", { max: 12 });
      } else {
        pwaList = await openProfile(profile);
        await pwaList.page.goto(PWA + "/rides", { waitUntil: "domcontentloaded" });
        await pwaList.page.getByRole("alert").getByText("Не удалось загрузить поездки").waitFor({ timeout: 45000 });
      }
      const failed = (await wireSince(start)).filter(e => e.client === client && e.fault === "passport-list-drop");
      sc.check(failed.length === 1 && failed[0].status === 200 && failed[0].outcome === "response_dropped_after_server",
        "the first successful passenger list response was lost");
      await fault({ mode: "clear", tag: "passport-list-retries" });
      if (android) {
        await A.tapXY(...A.center(await A.scrollTo("Повторить")));
        await A.waitFor("В пути", { timeout: 25000 });
        sc.check(!!A.find(A.dump(), route), "Android list names the same route without opening trip details");
      } else {
        const page = pwaList.page;
        await page.getByRole("alert").getByRole("button", { name: "Повторить", exact: true }).click();
        await page.getByRole("tab", { name: "Активные" }).click();
        const card = page.locator("article.my-trip-card").filter({ hasText: route }).filter({ hasText: cardText });
        await card.locator(".my-trip-card__status").filter({ hasText: "В пути" }).waitFor({ timeout: 25000 });
        await pwaList.ctx.close();
        pwaList = null;
      }
      const events = await wireSince(start);
      const retry = events.filter(e => e.client === client && e.method === "GET" && e.path === "/bookings/mine" &&
        e.status === 200 && !e.outcome && e.n > failed[0].n);
      sc.check(retry.length >= 1 && !events.some(e => e.client === client &&
        (e.outcome === "upgrade" || (new RegExp(stagePath).test(e.path) && e.status === 200 && !e.outcome))),
        "the retry list was the only successful passenger booking-state read");
    });

    await sc.step("cold restart keeps the consumed code inaccessible", async () => {
      if (android) await androidOffline(sc, async () => {
        const boardedLabel = "В сохранённой копии: пассажир сел";
        const retryLabel = "Проверить статус";
        await A.scrollTo("Последняя сохранённая копия");
        const text = await AF.screenTexts();
        sc.check([route, boardedLabel, retryLabel].every(value => text.includes(value)),
          "Android shows the offline summary for the same boarded trip");
        sc.check(!text.includes(savedButton) && !text.includes(booking.boarding_code),
          "Android closes the former passport until permitted fields can be refreshed");
        await A.scrollTo(boardedLabel);
        A.screencap("android-boarded-offline-summary");
      });
      else await pwaOffline(sc, profile, booking.id, async page => {
        await page.getByText(route, { exact: true }).first().waitFor({ state: "visible" });
        sc.check(await page.getByText(booking.boarding_code, { exact: true }).count() === 0,
          "PWA retains the permitted trip without the consumed code");
        await shot(page, "pwa-boarded-offline-passport.png");
      });
      const current = readBooking();
      sc.check(current?.id === booking.id && current.status === "onboard", "the offline read left the server booking onboard");
    });
  } finally {
    if (pwaList) await pwaList.ctx.close();
    for (const tag of ["passport-private-reads", "passport-passenger-ws", "passport-list-drop", "passport-list-retries"]) {
      await fault({ mode: "clear", tag });
    }
  }
}
