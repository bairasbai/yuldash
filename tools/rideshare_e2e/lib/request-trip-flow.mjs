import * as P from "./pwa-flows.mjs";
import { A, AF, q1, userIdOf } from "./stand.mjs";

function counts() {
  return q1("SELECT (SELECT COUNT(*) FROM ride) rides, (SELECT COUNT(*) FROM booking) bookings, (SELECT COUNT(*) FROM payment) payments, (SELECT COUNT(*) FROM ledgerentry) ledger");
}

async function createAndroidRequest(fromChoice, toChoice) {
  await AF.goHome();
  await AF.nav("Заявка");
  await A.scrollTap(/^Создать заявку$|^Создать новую$/);
  await AF.pickSuggestion("Откуда", fromChoice, fromChoice);
  await AF.pickSuggestion("Куда", toChoice, toChoice);
  await A.tapEnabledText("Опубликовать заявку");
  await A.waitFor("Посмотреть отклики", { timeout: 25000 });
}

async function createPwaRequest(page, fromChoice, toChoice) {
  await page.goto(P.PWA + "/request");
  await P.dismissInstall(page);
  await P.pickPlace(page, page.getByLabel("Откуда", { exact: true }), fromChoice, fromChoice);
  await P.pickPlace(page, page.getByLabel("Куда", { exact: true }), toChoice, toChoice);
  await P.click(page, P.btn(page, /^Найти водителя$/), "publish the passenger request");
  await page.getByText("Готово! Ищем водителя").waitFor({ timeout: 20000 });
}

async function sendAndroidOffer(price, passenger) {
  await AF.openDriverCabinet();
  const nearBottom = { bottom: 0.96 };
  await A.scrollTap(/^Заявки пассажиров(?:$|[,\s])/, { ...nearBottom, max: 14 });
  await A.waitFor("Заявки пассажиров", { timeout: 20000 });
  await A.scrollTo(passenger, nearBottom);
  await A.scrollTap("Предложить поездку", nearBottom);
  await A.scrollTap("Место в моём рейсе", nearBottom);
  await A.scrollTap("Твоя цена, ₽");
  A.typeText(String(price));
  A.hideKeyboard();
  await A.scrollTap("Отправить предложение", nearBottom);
  await A.waitFor("Отклик отправлен", { timeout: 25000 });
}

async function sendPwaOffer(page, price, passenger) {
  await page.goto(P.PWA + "/requests-feed");
  const card = page.locator("article.request-card")
    .filter({ has: page.getByText(passenger, { exact: true }) });
  await P.click(page, card.getByRole("button", { name: "Предложить поездку" }), "open the offer for the passenger");
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("radio", { name: /^Мой рейс/ }).check();
  await dialog.getByLabel("Цена, ₽", { exact: true }).fill(String(price));
  await P.click(page, dialog.getByRole("button", { name: "Отправить отклик" }), "offer a seat in the existing ride");
  await card.getByText("Отклик отправлен", { exact: true }).waitFor({ timeout: 20000 });
}

export async function acceptTripRequest(sc, { pair, page, ride, driverAcc, passAcc, pickup, dropoff, fromChoice, toChoice, price }) {
  const passenger = userIdOf(passAcc);
  const driver = userIdOf(driverAcc);
  const before = counts();

  await sc.step("passenger publishes a request for the two stops", async () => {
    if (pair === "A") await createAndroidRequest(fromChoice, toChoice);
    else await createPwaRequest(page, fromChoice, toChoice);
  });
  const request = q1("SELECT id, from_city, to_city, status, seats FROM riderequest WHERE passenger_id = ? ORDER BY id DESC LIMIT 1", passenger);
  sc.check(!!request && request.from_city === pickup && request.to_city === dropoff && request.status === "active" && request.seats === 1,
    "request stores the selected section and exactly one seat", { request_id: request?.id });
  sc.facts.request_id = request.id;

  await sc.step("driver offers one seat on the existing ride", async () => {
    if (pair === "A") await sendPwaOffer(page, price, passAcc.firstName);
    else await sendAndroidOffer(price, passAcc.firstName);
  });
  const offer = q1("SELECT id, ride_id, price, status, booking_id FROM requestresponse WHERE request_id = ? AND driver_id = ?", request.id, driver);
  sc.check(!!offer && offer.ride_id === ride.id && offer.price === price && offer.status === "offered" && offer.booking_id == null,
    "the displayed offer belongs to the same ride and has not booked a seat", { offer_id: offer?.id, ride_id: ride.id });
  sc.check(counts().bookings === before.bookings, "sending an offer creates no booking");
  sc.facts.offer_id = offer.id;

  await sc.step("passenger accepts the displayed offer", async () => {
    if (pair === "A") {
      await AF.goHome();
      await AF.nav("Заявка");
      await A.scrollTap("Посмотреть отклики");
      await A.scrollTo(`${price} ₽`);
      const accept = /^Поехать\s+с\s+ним$/;
      await A.scrollTo(accept, { bottom: 0.96 });
      await A.tapEnabledText(accept);
      await A.waitFor("Моя поездка", { timeout: 20000 });
    } else {
      await page.goto(P.PWA + "/requests/" + request.id + "/responses");
      await page.getByText(new RegExp(`^${price}\\s*₽$`)).first().waitFor({ timeout: 20000 });
      await P.click(page, P.btn(page, /^Поехать с ним$/), "accept the displayed offer");
      await page.waitForURL(/\/trip\/\d+/, { timeout: 20000 });
    }
  });

  const accepted = q1("SELECT status, booking_id FROM requestresponse WHERE id = ?", offer.id);
  const booked = q1("SELECT id, ride_id, status, seats, price, pickup_stop, dropoff_stop, confirmed_at FROM booking WHERE id = ?", accepted.booking_id);
  const matchedRequest = q1("SELECT status FROM riderequest WHERE id = ?", request.id);
  sc.check(accepted.status === "accepted" && matchedRequest.status === "matched" && booked?.ride_id === ride.id &&
    booked.status === "confirmed" && booked.seats === 1 && booked.price === price &&
    booked.pickup_stop === pickup && booked.dropoff_stop === dropoff,
    "acceptance confirms exactly the agreed booking in the existing ride", { booking_id: booked?.id });
  sc.check(Boolean(booked.confirmed_at), "accepted request stores booking confirmation time");
  const after = counts();
  sc.check(after.rides === before.rides && after.bookings === before.bookings + 1 && after.payments === before.payments && after.ledger === before.ledger,
    "acceptance adds one booking and no ride or payment entries", { before, after });
  const remaining = q1("SELECT seats_left FROM ride WHERE id = ?", ride.id).seats_left;
  sc.check(remaining === ride.seats_left - 1, "acceptance occupies one seat", { before: ride.seats_left, after: remaining });
  return before;
}

export function verifyRequestTripCompletion(sc, before) {
  const after = counts();
  sc.check(after.rides === before.rides && after.bookings === before.bookings + 1 &&
    after.payments === before.payments && after.ledger === before.ledger,
    "completion retains one agreed booking and does not add a ride or payment entries", { before, after });
}
