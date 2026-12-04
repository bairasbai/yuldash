import * as P from "./pwa-flows.mjs";
import { A, AF, q1, sleep, wireFrom, wireSince } from "./stand.mjs";

function currentBooking(id) {
  return q1("SELECT id, status, cancel_reason, onboard_at, boarding_undo_request_id, boarding_undo_answer FROM booking WHERE id = ?", id);
}

async function cancelWrites(offset, id) {
  const path = "/bookings/" + id + "/commands/v1/cancel";
  return (await wireSince(offset)).filter((entry) => entry.method === "POST" && entry.path === path);
}

async function verifyCancellation(sc, { offset, booking, ride, reason, client }) {
  const deadline = Date.now() + 20000;
  let writes = [];
  while (Date.now() < deadline) {
    writes = await cancelWrites(offset, booking.id);
    if (writes.length) break;
    await sleep(300);
  }
  sc.check(writes.length === 1 && writes[0].status === 200 && writes[0].client === client,
    "one confirmation from the expected client changes the booking");
  const updated = currentBooking(booking.id);
  sc.check(updated?.status === "cancelled" && updated.cancel_reason === reason, "the same booking records the expected cancellation reason");
  const rows = q1("SELECT COUNT(*) n FROM booking WHERE ride_id = ?", ride.id).n;
  const remaining = q1("SELECT seats_left FROM ride WHERE id = ?", ride.id).seats_left;
  sc.check(rows === 1 && remaining === ride.seats_left, "cancellation leaves one historical booking and all original seats free");
}

export async function driverDeclines(sc, { pair, page, ride, booking, passenger }) {
  const android = pair === "B";
  const offset = await wireFrom();
  await sc.step("driver declines a pending booking after reviewing the dialog", async () => {
    if (android) {
      await AF.driverCardAction({ passenger, action: /^Отклонить$/ });
      await A.waitFor("Отклонить бронь?");
    } else {
      await P.driverDecide(page, { passenger, action: "Отклонить" });
      await page.getByRole("alertdialog", { name: "Отклонить бронь?", exact: true }).waitFor({ timeout: 20000 });
    }
    sc.check(currentBooking(booking.id)?.status === "pending" && (await cancelWrites(offset, booking.id)).length === 0,
      "opening the decline dialog leaves the pending booking untouched");
    if (android) await A.tapEnabledText("Да, отклонить");
    else await P.click(page, P.btn(page, /^Да, отклонить$/), "confirm decline");
    await verifyCancellation(sc, { offset, booking, ride, reason: "driver_declined", client: android ? "android" : "browser" });
  });

  await sc.step("the passenger sees a driver decline", async () => {
    if (android) {
      await page.goto(P.PWA + "/booking/" + booking.id);
      await page.getByText(/^Водитель отклонил бронь/).first().waitFor({ timeout: 20000 });
    } else {
      await AF.goHome();
      await AF.nav("Поездки");
      await A.tapText("История");
      await A.scrollTo("Отклонена");
    }
    sc.check((await cancelWrites(offset, booking.id)).length === 1, "reading the passenger result does not repeat cancellation");
  });
}

export async function passengerCancels(sc, { pair, page, ride, booking, route, cardText }) {
  const android = pair === "A";
  const offset = await wireFrom();
  await sc.step("passenger cancels a confirmed booking with a selected reason", async () => {
    if (android) {
      await AF.openMyBooking({ route, status: "Подтверждена", action: /^Открыть поездку$/, cardText });
      // The passenger action bar occupies the bottom of the screen.
      await A.scrollTap(/^Отменить поездку$/, { swipeFrom: 0.62 });
      await A.tapText("Планы поменялись");
    } else {
      await P.openMyTrip(page, { route, cardText });
      await P.click(page, P.btn(page, /^Отменить поездку$/), "open cancellation conditions");
      const confirmation = page.getByRole("alertdialog", { name: "Отменить поездку?", exact: true });
      await confirmation.getByRole("button", { name: "Планы поменялись", exact: true }).click();
    }
    sc.check(currentBooking(booking.id)?.status === "confirmed" && (await cancelWrites(offset, booking.id)).length === 0,
      "reading conditions and choosing a reason leaves the booking confirmed");
    if (android) await A.tapEnabledText("Да, отменить");
    else await P.click(page, P.btn(page, /^Да, отменить$/), "confirm passenger cancellation");
    await verifyCancellation(sc, { offset, booking, ride, reason: "plans_changed", client: android ? "android" : "browser" });
  });

  await sc.step("the passenger can reopen the cancelled booking without another write", async () => {
    if (android) {
      await AF.goHome();
      await AF.nav("Поездки");
      await A.tapText("История");
      await A.scrollTo("Отменена");
    } else {
      await page.goto(P.PWA + "/booking/" + booking.id);
      await page.getByText("Отменена", { exact: true }).first().waitFor({ timeout: 20000 });
    }
    sc.check((await cancelWrites(offset, booking.id)).length === 1, "reading the cancellation does not repeat the command");
  });
}

export async function correctBoarding(sc, { pair, page, ride, booking, passenger, route, cardText }) {
  const androidDriver = pair === "B";
  const readSeats = () => q1("SELECT seats_left FROM ride WHERE id = ?", ride.id).seats_left;
  const readAnswer = () => currentBooking(booking.id);
  const offset = await wireFrom();
  const undo = "/bookings/" + booking.id + "/boarded/undo";
  const seats = readSeats();
  let requestId;

  await sc.step("driver asks the passenger to correct boarding", async () => {
    if (androidDriver) {
      await AF.driverCardAction({ passenger, action: /^Исправить посадку ·/ });
      await A.scrollTo("Ждём подтверждения пассажира");
    } else {
      await P.openDriverCabinet(page);
      const row = P.driverRow(page, passenger).filter({ hasText: "Пассажир в машине" }).first();
      await row.getByRole("button", { name: /^Отменить отметку посадки,/ }).click();
      await row.getByText("Ждём подтверждения пассажира", { exact: true }).waitFor({ timeout: 20000 });
    }
    const pending = readAnswer();
    requestId = pending.boarding_undo_request_id;
    sc.check(Boolean(requestId) && pending.boarding_undo_answer == null && pending.status === "onboard" &&
      pending.onboard_at === booking.onboard_at && readSeats() === seats,
      "a correction request preserves the boarded state and the occupied seat");
  });

  await sc.step("passenger confirms that boarding has not happened", async () => {
    if (androidDriver) {
      await P.openMyTrip(page, { route, cardText });
      await P.click(page, P.btn(page, /^Я ещё не сел$/), "confirm the correction");
    } else {
      await AF.openMyBooking({ route, status: "В пути", cardText });
      await A.tapEnabledText("Я ещё не сел");
    }
    const deadline = Date.now() + 20000;
    let actions = [];
    while (Date.now() < deadline) {
      actions = (await wireSince(offset)).filter((entry) =>
        entry.method === "POST" && [undo, undo + "/respond"].includes(entry.path));
      if (actions.length >= 2) break;
      await sleep(300);
    }
    const corrected = readAnswer();
    sc.check(corrected?.status === "confirmed" && corrected.boarding_undo_request_id === requestId &&
      corrected.boarding_undo_answer === 1 && corrected.onboard_at == null && readSeats() === seats,
      "the confirmed correction updates the same booking and still reserves its seat");

    sc.check(actions.length === 2 && actions[0].path === undo && actions[0].status === 200 &&
      actions[0].client === (androidDriver ? "android" : "browser") && actions[1].path === undo + "/respond" &&
      actions[1].status === 200 && actions[1].client === (androidDriver ? "browser" : "android"),
      "one driver request and one passenger answer are persisted");
  });
}
