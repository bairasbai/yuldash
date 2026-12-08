import * as P from "./pwa-flows.mjs";
import { A, AF, fault, q1, sleep, userIdOf, wireFrom, wireSince } from "./stand.mjs";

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
  await A.waitFor("Заявки пассажиров", { timeout: 25000 });
  await A.scrollTo("Отклик отправлен", nearBottom);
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

async function acceptDisplayedOffer(sc, {
  pair, page, request, offer, price, acceptFault, lang = "ru", inspectRecovery,
}) {
  const android = pair === "A";
  const ba = lang === "ba";
  const accept = ba ? /^Уның\s+менән\s+барырға$/ : /^Поехать\s+с\s+ним$/;
  const openBooking = ba ? /^Бронде асыу$/ : /^Открыть бронь$/;
  const tripTitle = ba ? "Минең сәфәр" : "Моя поездка";
  const path = "/responses/" + offer.id + "/accept";
  const responses = "/requests/" + request.id + "/responses";

  if (android) {
    await AF.goHome();
    await AF.nav(ba ? "Ғариза" : "Заявка");
    await A.scrollTap(ba ? "Яуаптарҙы ҡарау" : "Посмотреть отклики");
    await A.scrollTo(`${price} ₽`);
  } else {
    await page.goto(P.PWA + responses);
    await page.getByText(new RegExp(`^${price}\\s*₽$`)).first().waitFor({ timeout: 20000 });
  }

  const clickAction = async (label, step) => {
    if (android) {
      await A.scrollTo(label, { bottom: 0.96 });
      await A.tapEnabledText(label);
    } else {
      await P.click(page, P.btn(page, label), step);
    }
  };

  let offset;
  if (acceptFault) {
    offset = await wireFrom();
    const armed = await fault({ mode: acceptFault, method: "POST", path: "^" + path + "$", count: 1, tag: acceptFault });
    sc.check(armed.ok === true, "a single acceptance interruption is armed");
  }
  await clickAction(accept, "accept the displayed offer");

  if (acceptFault) {
    const beforeWrite = acceptFault === "before-forward";
    const outcome = beforeWrite ? "held_before_forward" : "response_dropped_after_server";
    const client = android ? "android" : "browser";
    const relevant = (entry) => entry.method === "POST" && entry.path === path && entry.client === client;
    const deadline = Date.now() + 30000;
    let writes = [];
    let readBack = false;
    while (Date.now() < deadline) {
      const events = await wireSince(offset);
      writes = events.filter(relevant);
      readBack = writes.length > 0 && events.some((e) =>
        e.n > writes[0].n && e.method === "GET" && e.path === responses && e.client === client && e.status === 200);
      if (readBack) break;
      await sleep(300);
    }
    sc.check(readBack && writes.length === 1 && writes[0].outcome === outcome && writes[0].fault === acceptFault &&
      (beforeWrite ? writes[0].status === undefined : writes[0].status === 200),
      "client reads saved offer state after exactly one interrupted acceptance", { outcome });
    const interrupted = q1("SELECT status, booking_id FROM requestresponse WHERE id = ?", offer.id);
    sc.check(beforeWrite ? interrupted.status === "offered" && interrupted.booking_id == null :
      interrupted.status === "accepted" && interrupted.booking_id > 0,
      "server state agrees with the point at which the exchange was interrupted");
    const recoveryAction = beforeWrite ? accept : openBooking;
    await inspectRecovery?.(recoveryAction);
    await clickAction(recoveryAction, beforeWrite ? "retry the same offer manually" : "open the booking already saved");
    if (android) await A.waitFor(tripTitle, { timeout: 20000 });
    else await page.waitForURL(/\/trip\/\d+/, { timeout: 20000 });
    const finalWrites = (await wireSince(offset)).filter(relevant);
    sc.check(beforeWrite ? finalWrites.length === 2 && finalWrites[1].status === 200 : finalWrites.length === 1,
      "opening or retrying the offer does not produce a duplicate acceptance", { attempts: finalWrites.length });
    if (!beforeWrite) {
      sc.check(q1("SELECT booking_id FROM requestresponse WHERE id = ?", offer.id).booking_id === interrupted.booking_id,
        "readback keeps the original booking ID");
    }
  } else if (android) {
    await A.waitFor(tripTitle, { timeout: 20000 });
  } else {
    await page.waitForURL(/\/trip\/\d+/, { timeout: 20000 });
  }
}

export async function acceptTripRequest(sc, {
  pair, page, ride, driverAcc, passAcc, pickup, dropoff, fromChoice, toChoice, price, acceptFault, inspectOffer, runRecovery, pwaDriverPage,
}) {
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
    if (pwaDriverPage || pair === "A") await sendPwaOffer(pwaDriverPage ?? page, price, passAcc.firstName);
    else await sendAndroidOffer(price, passAcc.firstName);
  });
  const offer = q1("SELECT id, ride_id, price, status, booking_id FROM requestresponse WHERE request_id = ? AND driver_id = ?", request.id, driver);
  sc.check(!!offer && offer.ride_id === ride.id && offer.price === price && offer.status === "offered" && offer.booking_id == null,
    "the displayed offer belongs to the same ride and has not booked a seat", { offer_id: offer?.id, ride_id: ride.id });
  sc.check(counts().bookings === before.bookings, "sending an offer creates no booking");
  sc.facts.offer_id = offer.id;
  await inspectOffer?.({ request, offer });

  const acceptOffer = layout => acceptDisplayedOffer(sc, { pair, page, request, offer, price, acceptFault, ...layout });
  await sc.step("passenger accepts the displayed offer", () =>
    runRecovery ? runRecovery(acceptOffer) : acceptOffer());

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

export function verifyRequestTripCounts(sc, before, stage) {
  const after = counts();
  sc.check(after.rides === before.rides && after.bookings === before.bookings + 1 &&
    after.payments === before.payments && after.ledger === before.ledger,
    `${stage} retains one agreed booking and does not add a ride or payment entries`, { before, after });
}
