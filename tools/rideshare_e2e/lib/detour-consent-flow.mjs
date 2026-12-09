import * as P from "./pwa-flows.mjs";
import { A, fault, q1, sleep, wireFrom, wireSince } from "./stand.mjs";

export const detourLayoutLabels = {
  ru: {
    closeRequests: "Закрыть заявки на заезд",
    closeRequestsWarning: "Ранее поданные заявки сохранятся. Открыть приём заново для этого рейса нельзя.",
    confirmClose: "Закрыть", proposePickup: "Предложить заезд · Посадка",
    pickerTitle: "Где тебя забрать?", landmark: "Тестовые ворота", pickerDone: "Готово",
    propose: "Предложить заезд",
  },
  ba: {
    closeRequests: "Өҫтәмә инеүгә ғаризаларҙы ябыу",
    closeRequestsWarning: "Алдан бирелгән ғаризалар һаҡланасаҡ. Был рейсҡа ҡабул итеүҙе яңынан асып булмай.",
    confirmClose: "Ябыу", proposePickup: "Өҫтәмә инеү тәҡдим итеү · Ултырыу",
    pickerTitle: "Һине ҡайҙан алырға?", landmark: "Һынау ҡапҡаһы", pickerDone: "Әҙер",
    propose: "Өҫтәмә инеү тәҡдим итеү",
  },
};
const { propose: requestLabel, proposePickup: pickupRequest, landmark } = detourLayoutLabels.ru;

async function waitForWire(offset, client, method, path) {
  const deadline = Date.now() + 20_000;
  do {
    const events = (await wireSince(offset)).filter(event =>
      event.client === client && event.method === method && event.path === path);
    if (events.length) return events;
    await sleep(300);
  } while (Date.now() < deadline);
  return [];
}

export async function setDetourTimetable(pair, page, stops, departure) {
  const clock = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Yekaterinburg", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  for (const [index, stop] of stops.entries()) {
    const time = new Date(departure.getTime() + (index + 1) * 10 * 60_000);
    if (pair === "A") {
      await page.getByRole("group", { name: "Время посадки на остановках" })
        .getByLabel(stop, { exact: true }).fill(P.localInput(time));
    } else {
      await A.scrollTap(`${stop} · Указать время`);
      await A.waitFor("Сохранить");
      const [hour, minute] = clock.format(time).split(":");
      A.typeText(hour, 0);
      A.typeText(minute, 1);
      A.hideKeyboard();
      await A.tapEnabledText("Сохранить");
    }
  }
}

export async function requestDetourInBooking(pair, page) {
  const option = "Нужен заезд с маршрута";
  if (pair === "A") {
    await A.scrollTap(option);
    await A.scrollTo(option, { max: 2, accepts: node => A.checkedNode(node) !== null });
  } else {
    await page.getByRole("checkbox", { name: option }).check();
  }
}

async function closeDetourRequests(sc, { pair, page, booking, rideId }) {
  await sc.step("driver closes intake without losing a submitted detour", async () => {
    const title = "Закрыть заявки на заезд";
    const done = "Новые заявки на заезд закрыты";
    const path = `/rides/${rideId}/close-detour-requests`;
    const client = pair === "A" ? "browser" : "android";
    const previous = q1("SELECT meet_proposal FROM booking WHERE id = ?", booking.id);
    const offset = await wireFrom();
    const armed = await fault({ mode: "drop", method: "POST", path: `^${path}$`,
      count: 1, tag: "detour-close-after-write" });
    sc.check(armed.ok === true, "the close requests response will be dropped after write");

    if (pair === "A") {
      await P.openDriverCabinet(page);
      await page.getByRole("button", { name: title, exact: true }).click();
      const dialog = page.getByRole("alertdialog", { name: title, exact: true });
      await dialog.getByRole("button", { name: "Закрыть", exact: true }).click();
      await page.getByText(done, { exact: true }).waitFor({ state: "visible" });
    } else {
      await A.waitFor("Кабинет водителя");
      await A.scrollTap(title, { inScrollable: true });
      await A.waitFor("Ранее поданные заявки сохранятся. Открыть приём заново для этого рейса нельзя.");
      A.clickInWindow("Закрыть", title);
      await A.waitFor(title, { gone: true });
      await A.scrollTo(done, { inScrollable: true });
    }

    const events = (await wireSince(offset)).filter(event => event.client === client);
    const writes = events.filter(event => event.method === "POST" && event.path === path);
    sc.check(writes.length === 1 && writes[0].status === 200 && writes[0].outcome === "response_dropped_after_server" &&
      events.some(event => event.n > writes[0].n && event.method === "GET" &&
        event.path.split("?")[0] === "/driver/rides" && event.status === 200),
    "the owner reads the saved closure after losing its response without a second write");
    const ride = q1("SELECT status, detour_requests_closed_at FROM ride WHERE id = ?", rideId);
    const booked = q1("SELECT meet_proposal FROM booking WHERE id = ?", booking.id);
    sc.check(ride.status === "active" && !!ride.detour_requests_closed_at &&
      !!previous.meet_proposal && booked.meet_proposal === previous.meet_proposal,
    "closing new requests does not remove the previously submitted detour or cancel the ride");
  });
}

export async function agreePickupDetour(sc, { pair, page, booking, pickup, passenger, closeIntake, rideId }) {
  await sc.step("passenger proposes a detour through the booked pickup stop", async () => {
    const commandPath = `/bookings/${booking.id}/meeting-point`;
    const detailPath = `/bookings/${booking.id}/details`;
    const offset = await wireFrom();
    const armed = await fault({ mode: "drop", method: "POST", path: `^${commandPath}$`,
      count: 1, tag: "detour-proposal-after-write" });
    sc.check(armed.ok === true, "one detour proposal response will be dropped after commit");
    if (pair === "A") {
      await A.scrollTap(pickupRequest, { inScrollable: true });
      await A.scrollTap(landmark);
      const beforeRefresh = await wireFrom();
      const refreshed = await waitForWire(beforeRefresh, "android", "GET", detailPath);
      sc.check(refreshed.some(event => event.status === 200),
        "the Android detour picker stays open across a fresh booking details read");
      await A.waitFor(landmark);
      A.screencap("android-detour-point-selected");
      A.clickInWindow(requestLabel, "Где тебя забрать?");
      await waitForWire(offset, "android", "POST", commandPath);
      await A.waitFor("Моя поездка");
      await A.scrollTo(/^Ждём ответа водителя/, { inScrollable: true });
    } else {
      await page.getByRole("button", { name: pickupRequest, exact: true }).click();
      const picker = page.getByRole("button", { name: /Где тебя забрать|Укажи место заезда/ }).locator("..");
      await picker.getByRole("button").first().click();
      await picker.getByRole("button", { name: landmark, exact: true }).click();
      await picker.getByRole("button", { name: "Готово", exact: true }).click();
      await page.getByRole("button", { name: requestLabel, exact: true }).click();
      await page.getByText(/^Ждём ответа водителя/).waitFor({ state: "visible" });
    }
    const client = pair === "A" ? "android" : "browser";
    const events = (await wireSince(offset)).filter(event => event.client === client);
    const writes = events.filter(event => event.method === "POST" && event.path === commandPath);
    sc.check(writes.length === 1 && writes[0].status === 200 && writes[0].outcome === "response_dropped_after_server" &&
      events.some(event => event.n > writes[0].n && event.method === "GET" && event.path === detailPath && event.status === 200),
    "the passenger reads the already submitted proposal after losing its response");
    const row = q1("SELECT meet_proposal, detour_agreements_json FROM booking WHERE id = ?", booking.id);
    const proposal = JSON.parse(row.meet_proposal || "{}");
    sc.check(proposal.kind === "pickup" && proposal.detour_fallback === pickup &&
      proposal.point?.landmark_id > 0 && !row.detour_agreements_json,
    "the real proposal stores a curated point and preserves the booked fallback before consent");
  });

  if (closeIntake) await closeDetourRequests(sc, { pair, page, booking, rideId });

  await sc.step("driver explicitly agrees to the pickup detour", async () => {
    const offset = await wireFrom();
    const driver = pair === "A" ? "browser" : "android";
    if (pair === "A") {
      await P.openDriverCabinet(page);
      const row = P.driverRow(page, passenger).first();
      await row.getByText(`Запасная остановка · ${pickup}`, { exact: true }).waitFor();
      await row.getByRole("button", { name: "Подтвердить заезд", exact: true }).click();
    } else {
      await A.waitFor("Кабинет водителя");
      const refresh = await waitForWire(offset, driver, "GET", "/driver/bookings");
      sc.check(refresh.some(event => event.status === 200),
        "the open Android driver cabinet refreshes the booking without being reopened");
      await A.scrollTo(`Запасная остановка · ${pickup}`, { inScrollable: true });
      await A.scrollTap("Подтвердить заезд", { inScrollable: true });
    }
    const answers = await waitForWire(offset, driver, "POST", `/bookings/${booking.id}/meeting-point/answer`);
    sc.check(answers.length === 1 && answers[0].status === 200, "the explicit driver consent returns success once");
    const row = q1("SELECT meet_proposal, detour_agreements_json, price FROM booking WHERE id = ?", booking.id);
    const agreed = JSON.parse(row.detour_agreements_json || "{}").pickup;
    sc.check(!row.meet_proposal && agreed?.fallback === pickup && !!agreed?.proposal_id && row.price === booking.price,
      "the driver confirms the single detour agreement without changing the fare");
  });
}

export async function fulfillPickupDetour(sc, { pair, page, booking }) {
  await sc.step("passenger confirms fulfillment of the agreed pickup detour", async () => {
    if (pair === "A") await A.scrollTap("Подтвердить выполнение", { inScrollable: true });
    else await page.getByRole("button", { name: "Подтвердить выполнение", exact: true }).click();
    if (pair === "A") await A.scrollTo("Выполнение подтверждено", { inScrollable: true });
    else await page.getByText("Выполнение подтверждено", { exact: true }).waitFor();
    const row = q1("SELECT detour_agreements_json, status FROM booking WHERE id = ?", booking.id);
    const pickup = JSON.parse(row.detour_agreements_json || "{}").pickup;
    sc.check(!!pickup?.fulfilled_at && !!pickup?.fulfilled_boarding_at && row.status === "onboard",
      "passenger confirms the actual detour while the ride remains active");
  });
}
