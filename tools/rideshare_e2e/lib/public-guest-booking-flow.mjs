import { PWA, pwaSmsLoginFromScreen } from "./pwa.mjs";
import { AF, q, q1, wireFrom, wireSince } from "./stand.mjs";

const proxy = "http://127.0.0.1:8000";
const traveler = "Тестовый пассажир";
const bookingCommand = "/bookings/for-another/commands/v1";

function bookingWrites(events) {
  return events.filter(({ method, path }) => method === "POST" &&
    /^(?:\/api\/v1)?\/bookings(?:\/(?:for-another\/)?commands\/v1|\/for-another)?$/.test(path));
}

export async function publicGuestBookingFlow(sc, { page, ride, route, pickup, dropoff, booker }) {
  const rideUrl = `${PWA}/rides/${ride.id}`;
  const guestUrl = `${proxy}/r/${ride.id}`;
  const other = page.getByRole("checkbox", { name: "Еду не я", exact: true });
  const nameField = page.getByRole("textbox", { name: /^Имя пассажира/ });
  const pickupRadio = page.locator(`input[name^=pickup-stop][value="${pickup}"]`);
  const dropoffRadio = page.locator(`input[name^=dropoff-stop][value="${dropoff}"]`);
  const rideBookings = () => q("SELECT id, passenger_id, status, pickup_stop, dropoff_stop, seats, traveler_name FROM booking WHERE ride_id = ?", ride.id);
  const seatSnapshot = () => q1("SELECT seats_left, leg_free FROM ride WHERE id = ?", ride.id);
  const start = await wireFrom();

  await sc.step("guest follows the browser link on the public ride card", async () => {
    const navigation = await page.goto(guestUrl, { waitUntil: "domcontentloaded" });
    sc.check(navigation?.status() === 200 && page.url() === guestUrl &&
      !navigation.request().headers().authorization, "the canonical public route opens without credentials on the stand");
    sc.check((await page.locator(".route").innerText()).trim() === route, "the public page identifies the published route");
    const openWeb = page.getByRole("link", { name: "Открыть в браузере", exact: true });
    sc.check(await openWeb.getAttribute("href") === rideUrl, "the browser link points to the same ride on the loopback PWA");
    await Promise.all([page.waitForURL(rideUrl), openWeb.click()]);
    await pickupRadio.check();
    await dropoffRadio.check();
    await other.check();
    await page.getByText("Имя пассажира понадобится после входа.", { exact: true }).waitFor();
    sc.check(await nameField.count() === 0, "the guest can choose to book for another but cannot enter the name yet");
  });

  await sc.step("SMS sign-in restores this guest selection without writing a booking", async () => {
    await page.getByRole("button", { name: "Войти и забронировать", exact: true }).click();
    await page.waitForURL(`${PWA}/login`);
    await pwaSmsLoginFromScreen(page, booker);
    await page.waitForURL(rideUrl);
    await nameField.waitFor();
    sc.check(await other.isChecked() && await pickupRadio.isChecked() && await dropoffRadio.isChecked(),
      "the original ride, both stops and the choice to book for another survive sign-in");
    sc.check(await nameField.inputValue() === "", "the authenticated form asks for a new traveler name");
    sc.check(rideBookings().length === 0 && bookingWrites(await wireSince(start)).length === 0,
      "opening the link and signing in did not submit a booking");
  });

  const booking = await sc.step("PWA books one seat on the chosen segment", async () => {
    await nameField.fill(traveler);
    const [response] = await Promise.all([
      page.waitForResponse(reply => reply.url() === proxy + bookingCommand && reply.request().method() === "POST"),
      page.getByRole("button", { name: "Забронировать место", exact: true }).click(),
    ]);
    sc.check(response.status() === 200, "the PWA booking command succeeded", { status: response.status() });
    const { id } = await response.json();
    await page.waitForURL(`${PWA}/booking/${id}`);
    const owner = q1('SELECT id, name FROM "user" WHERE phone = ?', booker.phone);
    const [stored] = rideBookings();
    sc.check(stored?.id === id && stored.passenger_id === owner?.id && stored.status === "pending" &&
      stored.pickup_stop === pickup && stored.dropoff_stop === dropoff && stored.seats === 1 &&
      stored.traveler_name === traveler, "one pending booking records the owner, the traveler and the selected segment", { booking_id: id });
    return { id, ownerName: owner.name };
  });

  await sc.step("Android confirms that booking and the PWA owner sees the result", async () => {
    await AF.driverCardAction({
      passenger: `Едет ${traveler} · бронировал ${booking.ownerName}`,
      action: /^Подтвердить$/,
      cardScoped: true,
    });
    await page.getByText("Подтверждена", { exact: true }).waitFor({ timeout: 30000 });
    const bookings = rideBookings();
    sc.check(bookings.length === 1 && bookings[0].id === booking.id && bookings[0].status === "confirmed",
      "the same booking is confirmed without a duplicate", { booking_id: booking.id });
    const seats = seatSnapshot();
    sc.check(seats?.seats_left === 2 && seats.leg_free === "3,2,3",
      "exactly one seat was taken and only on the chosen middle segment", { leg_free: seats?.leg_free });
    const wire = await wireSince(start);
    const writes = bookingWrites(wire);
    sc.check(writes.length === 1 && writes[0].path === bookingCommand && writes[0].client === "browser" && writes[0].status === 200,
      "the wire recorded exactly one successful PWA booking POST");
    sc.check(wire.some(event => event.client === "android" && event.method === "POST" && event.status === 200 &&
      [`/bookings/${booking.id}/commands/v1/confirm`, `/bookings/${booking.id}/confirm`].includes(event.path)),
    "the matching confirmation reached the stand from Android");
  });

  sc.facts.booking_id = booking.id;
}
