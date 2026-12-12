import { lastTgAuthId, tgBotLogin } from "./common.mjs";
import { openDriverCabinet } from "./pwa-flows.mjs";
import { A, AF, q, q1, sleep, wireFrom, wireSince } from "./stand.mjs";

const details = "Детали поездки";
const telegram = "Войти через Telegram";
const travelerName = "Тестовый пассажир";
const travelerLabel = "Имя пассажира";
const guestHint = "Имя пассажира понадобится после входа.";
const otherTraveler = "Еду не я";
const bookSeat = "Забронировать место";
const bookingCommand = "/bookings/for-another/commands/v1";

function matchingField(label, matches) {
  const nodes = A.dump();
  for (let scope = A.find(nodes, label); scope; scope = scope.parent) {
    const fields = nodes.filter(node => {
      if (!matches(node) || !node.box) return false;
      for (let parent = node; parent; parent = parent.parent) if (parent === scope) return true;
      return false;
    });
    if (fields.length) return fields.length === 1 ? fields[0] : null;
  }
  return null;
}

function bookingWrites(events) {
  return events.filter(({ method, path }) => method === "POST" &&
    /^(?:\/api\/v1)?\/bookings(?:\/(?:for-another\/)?commands\/v1|\/for-another)?$/.test(path));
}

function checkEmulatorIsolation(sc) {
  sc.check(/^emulator-\d+$/.test(A.SERIAL) && A.SERIAL === process.env.ANDROID_SERIAL,
    "the guest run explicitly selects its dedicated emulator");
  sc.check(A.sh("settings get global airplane_mode_on", { quiet: true }).trim() === "1" &&
    A.sh("settings get global wifi_on", { quiet: true }).trim() === "0" &&
    !A.sh("ip route show default", { quiet: true }).trim() &&
    !A.sh("ip -6 route show default", { quiet: true }).trim() &&
    /\btcp:8000 tcp:8000\s*$/m.test(A.adb(["reverse", "--list"], { quiet: true })),
  "Android is offline except for the selected loopback tunnel");
}

async function enterGuestScreen() {
  await AF.ensureApp();
  for (let screen = 0; screen < 3; screen++) {
    const next = await A.waitFor(/^(Пропустить|Войти в Юлдаш|Войти через Telegram|Профиль)$/);
    if (next.text === telegram) return;
    if (next.text === "Войти в Юлдаш") {
      await A.scrollTo(telegram);
      return;
    }
    if (next.text === "Профиль") {
      await AF.logout();
      return;
    }
    await A.tapText("Пропустить");
  }
  await A.waitFor(telegram);
}

async function enterTelegramCode(booker) {
  const previous = lastTgAuthId();
  await A.scrollTo(telegram);
  await A.tapText(telegram);
  const { code } = await tgBotLogin({ ...booker, afterId: previous });
  // The app can open the Telegram handler. Return without reopening the booking or login screen.
  for (let back = 0; back < 2 && !AF.topActivity().includes(A.PKG); back++) {
    A.back();
    await sleep(700);
  }
  if (!AF.topActivity().includes(A.PKG)) throw new Error("Android did not return from the isolated Telegram handler");
  await A.tapText("Твоё имя (необязательно)");
  A.typeText(booker.firstName);
  A.hideKeyboard();
  await A.scrollTap("Код из Telegram");
  A.typeText(code);
  A.hideKeyboard();
  await A.scrollTap(/^Войти$/);
  await A.waitFor(details, { timeout: 30000 });
}

async function checkRestoredStop(sc, heading, stop) {
  await A.scrollTo(heading, { bottom: 0.68 });
  const choice = A.stopOption(A.dump(), heading, [stop]);
  sc.check(choice?.checked === true, "the stop is already selected after sign-in", { heading, stop });
}

export async function publicGuestBookingAndroidFlow(sc, { page, ride, route, pickup, dropoff, booker }) {
  const rows = () => q("SELECT id, passenger_id, status, pickup_stop, dropoff_stop, seats, traveler_name FROM booking WHERE ride_id = ?", ride.id);
  const start = await wireFrom();
  const ridePath = `/rides/${ride.id}`;
  const otherSwitch = () => matchingField(otherTraveler, node => node.checkable === "true" && node.clickable === "true");
  const nameField = () => matchingField(travelerLabel, node => node.class === "android.widget.EditText");

  await sc.step("Android opens the published ride from a public link as a guest", async () => {
    sc.check(Number.isSafeInteger(ride.id) && ride.id > 0, "the public link carries a synthetic numeric ride ID");
    checkEmulatorIsolation(sc);
    await enterGuestScreen();
    const intent = A.adb(["shell", "am", "start", "-W", "-n", `${A.PKG}/.MainActivity`,
      "-a", "android.intent.action.VIEW", "-d", `https://yulbash.ru/r/${ride.id}`], { quiet: true });
    sc.check(/Status: ok/i.test(intent), "the public URI was delivered directly to MainActivity");
    await A.waitFor(details);
    await A.waitFor(route);
    sc.check(AF.topActivity().includes(A.PKG), "Android still shows the app, without opening the link in a browser");
    sc.check((await wireSince(start)).some(event => event.method === "GET" && event.client === "android" &&
      event.path === ridePath && event.status === 200), "the ride was read through the isolated Android API");
    await AF.tapOptionAfter("Где садишься?", [pickup]);
    await AF.tapOptionAfter("Где выходишь?", [dropoff]);
    await A.scrollTo(otherTraveler, { bottom: 0.68, inScrollable: true });
    const toggle = otherSwitch();
    sc.check(toggle?.checked === "false", "the guest begins with a booking for themselves");
    A.tapXY(...A.center(toggle));
    await A.scrollTo(guestHint);
    sc.check(!A.find(A.dump(), travelerLabel), "the guest sees the sign-in hint and cannot enter the traveler name yet");
  });

  await sc.step("the local Telegram sign-in restores the guest booking draft", async () => {
    const beforeLogin = await wireFrom();
    await A.tapEnabledText(bookSeat);
    await enterTelegramCode(booker);
    await A.waitFor(route);
    await checkRestoredStop(sc, "Где садишься?", pickup);
    await checkRestoredStop(sc, "Где выходишь?", dropoff);
    await A.scrollTo(otherTraveler, { bottom: 0.68, inScrollable: true });
    sc.check(otherSwitch()?.checked === "true", "the choice to book for another is retained");
    await A.scrollTo(travelerLabel, { bottom: 0.68, inScrollable: true });
    const field = nameField();
    sc.check(field && (!field.text || field.text === travelerLabel), "the restored form requests the name after sign-in");
    const wire = await wireSince(beforeLogin);
    sc.check(wire.some(event => event.method === "GET" && event.client === "android" &&
      event.path === ridePath && event.status === 200), "the same ride is re-read after sign-in");
    sc.check(rows().length === 0 && bookingWrites(await wireSince(start)).length === 0,
      "sign-in restored the form without submitting a booking");
  });

  const booking = await sc.step("Android submits one booking for the named traveler", async () => {
    await A.scrollTo(travelerLabel, { bottom: 0.68, inScrollable: true });
    const field = nameField();
    sc.check(field?.enabled === "true", "the authenticated name input is available");
    A.tapXY(...A.center(field));
    A.typeText(travelerName);
    A.hideKeyboard();
    await A.tapEnabledText(bookSeat);
    await A.waitFor("Отменить бронь", { timeout: 30000 });
    const owner = q1('SELECT id, name FROM "user" WHERE telegram_id = ?', String(booker.telegramId));
    const bookings = rows();
    const [stored] = bookings;
    sc.check(bookings.length === 1 && stored.passenger_id === owner?.id && stored.status === "pending" &&
      stored.traveler_name === travelerName && stored.pickup_stop === pickup && stored.dropoff_stop === dropoff && stored.seats === 1,
    "one pending booking records the owner, the traveler and the selected segment", { booking_id: stored?.id });
    return { id: stored.id, ownerName: owner.name };
  });

  await sc.step("the PWA driver confirms and Android sees the same booking", async () => {
    await openDriverCabinet(page);
    const card = page.locator(".act-card").filter({ hasText: route }).filter({ hasText: travelerName })
      .filter({ hasText: booking.ownerName }).filter({ has: page.getByRole("button", { name: "Подтвердить", exact: true }) });
    await card.first().waitFor();
    sc.check(await card.count() === 1, "the PWA driver sees exactly one pending card with the route and both names");
    const confirmationPaths = [`/bookings/${booking.id}/commands/v1/confirm`, `/bookings/${booking.id}/confirm`];
    const [response] = await Promise.all([
      page.waitForResponse(reply => {
        const url = new URL(reply.url());
        return url.origin === "http://127.0.0.1:8000" && reply.request().method() === "POST" &&
          confirmationPaths.includes(url.pathname);
      }),
      card.getByRole("button", { name: "Подтвердить", exact: true }).click(),
    ]);
    sc.check(response.status() === 200, "the PWA confirmation succeeded");
    await A.waitFor("Открыть поездку", { timeout: 30000 });
    const bookings = rows();
    sc.check(bookings.length === 1 && bookings[0].id === booking.id && bookings[0].status === "confirmed",
      "the same booking is confirmed without a duplicate", { booking_id: booking.id });
    const seats = q1("SELECT seats_left, leg_free FROM ride WHERE id = ?", ride.id);
    sc.check(seats?.seats_left === 2 && seats.leg_free === "3,2,3",
      "exactly one seat was taken and only on the chosen middle segment", { leg_free: seats?.leg_free });
    const wire = await wireSince(start);
    sc.check(wire.some(event => event.method === "GET" && event.client === "android" &&
      event.path === `/bookings/${booking.id}/details` && event.status === 200),
    "Android read details for the same booking ID");
    const writes = bookingWrites(wire);
    sc.check(writes.length === 1 && writes[0].path === bookingCommand && writes[0].client === "android" && writes[0].status === 200,
      "the wire recorded exactly one successful Android booking POST");
  });

  sc.facts.booking_id = booking.id;
}
