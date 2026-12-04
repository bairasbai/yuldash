import * as P from "./pwa-flows.mjs";
import { A, AF, fault, q1, sleep, wireFrom, wireSince } from "./stand.mjs";

function bookingState(bookingId) {
  return q1("SELECT status, pickup_stop, dropoff_stop, price, seats, onboard_at, done_at FROM booking WHERE id = ?", bookingId);
}

function stageReceipts(bookingId) {
  return q1("SELECT COUNT(*) n FROM commandreceipt WHERE target_id = ? AND scope = 'booking.driver_status' AND state = 'applied'", bookingId).n;
}

async function recoverDriver(sc, { android, page, passenger, bookingId, target, commandKey }) {
  const commandPath = "/command-intents/" + encodeURIComponent(commandKey);
  if (android) {
    const before = A.pid();
    A.forceStop();
    A.launch();
    const after = A.pid();
    sc.check(Boolean(before && after && before !== after), "Android driver runs in a new process", { before, after });
    await AF.openDriverCabinet();
    const label = (target === "onboard" ? "Отметка о посадке" : "Отметка о завершении") + " №" + bookingId;
    await A.scrollTo(label);
    await A.scrollTo("Проверить запрос");
    const offset = await wireFrom();
    await A.tapEnabledText("Проверить запрос");
    await A.waitFor(label, { gone: true, timeout: 20000 });
    const checked = (await wireSince(offset)).find(row => row.client === "android" && row.method === "GET" &&
      row.path === commandPath && row.status === 200);
    sc.check(Boolean(checked), "Android explicitly checks the persisted command after restart");
    const saved = q1("SELECT ref_id FROM commandreceipt WHERE request_key = ? AND target_id = ? AND scope = 'booking.driver_status' AND state = 'applied'", commandKey, bookingId);
    if (target === "onboard") {
      await A.scrollTo(/Пассажир в машине|В пути/);
    } else {
      await A.scrollTo(/^Пассажиры — оцените/);
      await A.scrollTo(passenger);
    }
    return saved?.ref_id;
  }

  await page.reload();
  await P.openDriverCabinet(page);
  const label = target === "onboard" ? /Отметка о посадке №/ : /Отметка о завершении №/;
  const recovery = page.locator("section.act-card").filter({ hasText: label });
  const button = recovery.getByRole("button", { name: "Проверить", exact: true });
  await button.waitFor({ timeout: 20000 });
  const [receipt] = await Promise.all([
    page.waitForResponse(response => response.request().method() === "GET" &&
      new URL(response.url()).pathname === commandPath),
    button.click(),
  ]);
  const saved = await receipt.json();
  sc.check(receipt.ok() && saved.state === "applied" && Number.isInteger(saved.ref_id),
    "PWA checks the saved command after page reload");
  await recovery.waitFor({ state: "hidden", timeout: 15000 });
  if (target === "onboard") {
    await P.driverRow(page, passenger).filter({ hasText: "Пассажир в машине" }).first().waitFor({ timeout: 20000 });
  } else {
    await page.locator(`[data-rate-card="${bookingId}"]`).waitFor({ timeout: 20000 });
  }
  return saved.ref_id;
}


export async function driverStageAfterInterruptedSend(sc, {
  android, page, passenger, bookingId, rideId, target, submit,
}) {
  const client = android ? "android" : "browser";
  const path = `/bookings/${bookingId}/commands/v1/driver-status`;
  const matching = row => row.client === client && row.method === "POST" && row.path === path;
  const tag = "interrupted-driver-send-" + target;
  const initial = bookingState(bookingId);
  const receiptCount = stageReceipts(bookingId);
  const freeSeats = () => q1("SELECT seats_left FROM ride WHERE id = ?", rideId).seats_left;
  const seatsBefore = freeSeats();
  const offset = await wireFrom();
  const armed = await fault({ mode: "before-forward", method: "POST", path: "^" + path + "$", untilClear: true, tag });
  sc.check(armed.ok === true, "test cuts off this booking command before it reaches the server", { target });
  try {
    await submit();
    const sendDeadline = Date.now() + 25000;
    let interrupted = false;
    while (Date.now() < sendDeadline && !interrupted) {
      interrupted = (await wireSince(offset)).some(row => matching(row) && row.fault === tag && row.outcome === "held_before_forward");
      if (!interrupted) await sleep(350);
    }
    sc.check(interrupted, "the proxy observes the interrupted POST before the client restarts", { target });
    if (android) {
      const originalPid = A.pid();
      A.forceStop();
      A.launch();
      await A.waitFor("Профиль", { timeout: 45000 });
      sc.check(Boolean(originalPid && A.pid() && originalPid !== A.pid()), "Android restarts before the driver explicitly repeats");
      await AF.openDriverCabinet();
    } else {
      await page.reload();
      await P.openDriverCabinet(page);
    }

    const label = (target === "onboard" ? "Отметка о посадке" : "Отметка о завершении") + " №" + bookingId;
    const pending = android ? null : page.locator("section.act-card").filter({ hasText: label });
    if (android) {
      await A.scrollTo(label);
      await A.scrollTo("Проверить запрос");
    } else {
      await pending.waitFor({ state: "visible", timeout: 20000 });
    }
    const checkAt = await wireFrom();
    if (android) {
      await A.tapEnabledText("Проверить запрос");
      await A.scrollTo(/Решение пока неизвестно/);
    } else {
      const [response] = await Promise.all([
        page.waitForResponse(r => r.request().method() === "GET" &&
          new URL(r.url()).pathname.startsWith("/command-intents/")),
        pending.getByRole("button", { name: "Проверить", exact: true }).click(),
      ]);
      sc.check(response.ok() && (await response.json()).state === "unseen",
        "PWA finds that the original command has not reached the server");
    }
    const readback = (await wireSince(checkAt)).find(row => row.client === client &&
      row.method === "GET" && /^\/command-intents\/[^/?]+$/.test(row.path) && row.status === 200);
    const attemptsBefore = (await wireSince(offset)).filter(matching);
    sc.check(readback && attemptsBefore.length >= 1 &&
      attemptsBefore.every(row => row.fault === tag && row.outcome === "held_before_forward") &&
      JSON.stringify(bookingState(bookingId)) === JSON.stringify(initial) &&
      stageReceipts(bookingId) === receiptCount && freeSeats() === seatsBefore,
      "after restart a read does not advance the booking, change the stops or make a receipt", { target });

    const cleared = await fault({ mode: "clear" });
    sc.check(cleared.ok === true, "network allows the manual retry");
    if (android) {
      await A.scrollTo("Повторить тот же запрос");
      await A.tapEnabledText("Повторить тот же запрос");
      await A.scrollTo(target === "onboard" ? /Пассажир в машине|В пути/ : /^Пассажиры — оцените/);
    } else {
      await pending.getByRole("button", { name: "Повторить отправку", exact: true }).click();
      await pending.waitFor({ state: "hidden", timeout: 20000 });
      if (target === "onboard") {
        await P.driverRow(page, passenger).filter({ hasText: "Пассажир в машине" }).first().waitFor({ timeout: 20000 });
      } else {
        await page.locator(`[data-rate-card="${bookingId}"]`).waitFor({ timeout: 20000 });
      }
    }
    const applied = bookingState(bookingId);
    const requestKey = decodeURIComponent(readback.path.split("/").at(-1));
    const repeatedReceipt = q1("SELECT ref_id FROM commandreceipt WHERE request_key = ? AND target_id = ? AND scope = 'booking.driver_status' AND state = 'applied'", requestKey, bookingId);
    const attempts = (await wireSince(offset)).filter(matching);
    const timestamp = target === "onboard" ? "onboard_at" : "done_at";
    sc.check(attempts.length === attemptsBefore.length + 1 && attempts.at(-1).status === 200 &&
      applied.status === target && Boolean(applied[timestamp]) && applied.pickup_stop === initial.pickup_stop &&
      applied.dropoff_stop === initial.dropoff_stop && applied.price === initial.price && applied.seats === initial.seats &&
      repeatedReceipt?.ref_id === bookingId && stageReceipts(bookingId) === receiptCount + 1 &&
      q1("SELECT COUNT(*) n FROM booking WHERE ride_id = ?", rideId).n === 1 &&
      (target !== "onboard" || freeSeats() === seatsBefore),
      "the driver repeats the interrupted command manually and advances the same booking exactly once", { target });
  } finally {
    await fault({ mode: "clear" });
  }
}

export async function driverStageAfterLostReply(sc, {
  android, page, passenger, bookingId, rideId, target, submit,
}) {
  const client = android ? "android" : "browser";
  const endpoint = new RegExp("^/bookings/" + bookingId + "/(?:commands/v1/)?driver-status$");
  const matching = row => row.client === client && row.method === "POST" && endpoint.test(row.path);
  const initial = bookingState(bookingId);
  const receiptsBefore = stageReceipts(bookingId);
  const occupiedBefore = q1("SELECT seats_left FROM ride WHERE id = ?", rideId).seats_left;
  const offset = await wireFrom();
  const tag = "lost-driver-reply-" + target;
  const armed = await fault({ mode: "drop", method: "POST", path: endpoint.source, count: 1, tag });
  sc.check(armed.ok === true, "one driver response will be lost after server processing", { target });
  await submit();

  const deadline = Date.now() + 25000;
  let committed;
  while (Date.now() < deadline) {
    committed = (await wireSince(offset)).find(row =>
      matching(row) && row.fault === tag && row.outcome === "response_dropped_after_server");
    if (committed) break;
    await sleep(350);
  }
  const first = bookingState(bookingId);
  const timestamp = target === "onboard" ? "onboard_at" : "done_at";
  sc.check(committed?.status === 200 && first.status === target && Boolean(first[timestamp]) &&
    first.pickup_stop === initial.pickup_stop && first.dropoff_stop === initial.dropoff_stop &&
    first.price === initial.price && first.seats === initial.seats,
    "the server saves the requested stage once and preserves the original trip conditions", { target });
  const latest = q1("SELECT request_key FROM commandreceipt WHERE target_id = ? AND scope = 'booking.driver_status' AND state = 'applied' ORDER BY id DESC LIMIT 1", bookingId);
  sc.check(committed.path.includes("/commands/v1/") && Boolean(latest?.request_key) &&
    stageReceipts(bookingId) === receiptsBefore + 1, "the interrupted stage has exactly one new persisted command");

  const occupiedAfter = q1("SELECT seats_left FROM ride WHERE id = ?", rideId).seats_left;
  if (target === "onboard") sc.check(occupiedAfter === occupiedBefore, "boarding keeps the existing seat reservation");
  const checkAt = await wireFrom();
  const recoveredBookingId = await recoverDriver(sc, {
    android, page, passenger, bookingId, target, commandKey: latest.request_key,
  });
  sc.check(recoveredBookingId === bookingId, "the driver recovered the original booking ID");

  const recovered = bookingState(bookingId);
  const after = await wireSince(offset);
  const attempts = after.filter(matching);
  sc.check(attempts.length >= 1 && attempts.every(row => row.status === 200) &&
    attempts.filter(row => row.outcome === "response_dropped_after_server").length === 1 &&
    (android || attempts.length === 1),
    "reopening the stage uses the saved result without a second application", { attempts: attempts.length });
  sc.check((await wireSince(checkAt)).some(row => row.client === client && row.method === "GET" && row.status === 200 &&
    (/^\/command-intents\//.test(row.path) || /^\/driver\/bookings/.test(row.path) ||
      row.path.startsWith("/bookings/" + bookingId + "/"))),
    "the restarted client retrieves a saved result for this stage");
  sc.check(JSON.stringify(recovered) === JSON.stringify(first) &&
    stageReceipts(bookingId) === receiptsBefore + 1 &&
    q1("SELECT COUNT(*) n FROM booking WHERE ride_id = ?", rideId).n === 1 &&
    q1("SELECT seats_left FROM ride WHERE id = ?", rideId).seats_left === occupiedAfter,
    "the original booking, stops, stage timestamp and reserved seat survive restart");
}
