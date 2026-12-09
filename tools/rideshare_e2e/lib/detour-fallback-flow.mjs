import { A, fault, q1, sleep, wireFrom, wireSince } from "./stand.mjs";

function readBooking(id) {
  const row = q1("SELECT status, price, seats, pay_amount, meet_version, meet_lat, meet_lng, pickup_stop, " +
    "detour_agreements_json, detour_fallback_offers_json FROM booking WHERE id = ?", id);
  return { ...row, terms: JSON.parse(row.detour_agreements_json || "{}"),
    offers: JSON.parse(row.detour_fallback_offers_json || "[]") };
}

async function observe(read) {
  const end = Date.now() + 25_000;
  do {
    const value = await read();
    if (value) return value;
    await sleep(300);
  } while (Date.now() < end);
  return null;
}

export async function tryAgreedFallback(sc, { pair, page, bookingId, pickup }) {
  const path = `/bookings/${bookingId}/detour/fallback-offer`;
  const answer = `${path}/answer`;
  const driver = pair === "A" ? "browser" : "android";
  const passenger = pair === "A" ? "android" : "browser";
  const panel = page.locator(`[data-detour-fallback="${bookingId}"]`);
  const button = (name) => panel.getByRole("button", { name, exact: true });
  const proposing = "Предложить запасную остановку";
  const proposalLabel = driver === "android" ? `${proposing} · Посадка · ${pickup}` : proposing;
  const click = (client, label) => client === "android"
    ? A.scrollTap(label, { inScrollable: true }) : button(label).click();
  const show = (client, label) => client === "android"
    ? A.scrollTo(label, { inScrollable: true }) : button(label).waitFor({ state: "visible" });
  const writes = async (offset, client, route) => (await wireSince(offset)).filter(event =>
    event.client === client && event.method === "POST" && event.path === route);
  const hasReceiptRead = async (offset, client, after) => (await wireSince(offset)).some(event =>
    event.n > after && event.client === client && event.method === "GET" &&
    event.path === `${path}?offer_id=…` && event.status === 200);

  const original = readBooking(bookingId);
  const fareAndSeatUnchanged = row => row.price === original.price && row.seats === original.seats &&
    row.pay_amount === original.pay_amount && row.status === original.status && row.pickup_stop === original.pickup_stop;
  const originalPointStillSet = row => row.meet_version === original.meet_version &&
    row.meet_lat === original.meet_lat && row.meet_lng === original.meet_lng &&
    row.terms.pickup?.proposal_id === original.terms.pickup?.proposal_id && fareAndSeatUnchanged(row);

  async function offer(revision, drop = false) {
    const offset = await wireFrom();
    if (drop) {
      const armed = await fault({ mode: "drop", method: "POST", path: `^${path}$`, count: 1, tag: "fallback-offer-after-write" });
      sc.check(armed.ok === true, "the driver offer response will be lost after commit");
    }
    await click(driver, proposalLabel);
    await show(driver, "Отозвать предложение");
    const row = readBooking(bookingId);
    sc.check(row.offers.length === revision && row.offers.at(-1)?.decision === null && originalPointStillSet(row),
      "a fallback offer leaves the agreed point, booking and fare in force", { revision });
    const sent = await writes(offset, driver, path);
    sc.check(sent.length === 1 && sent[0].status === 200, "driver offer is written once", { revision });
    if (drop) sc.check(sent[0].outcome === "response_dropped_after_server" &&
      await observe(() => hasReceiptRead(offset, driver, sent[0].n)),
    "the driver reads the exact saved receipt after losing the offer response");
  }

  await sc.step("passenger keeps the agreed point after a manual retry", async () => {
    await offer(1, true);
    const offset = await wireFrom();
    const armed = await fault({ mode: "before-forward", method: "POST", path: `^${answer}$`,
      untilClear: true, tag: "fallback-decline-before-write" });
    sc.check(armed.ok === true, "the first decline cannot reach the server");
    try {
      await click(passenger, "Оставить прежнюю точку");
      await show(passenger, "Повторить");
      const sent = await writes(offset, passenger, answer);
      sc.check(sent.length === 1 && sent[0].outcome === "held_before_forward" &&
        await observe(() => hasReceiptRead(offset, passenger, sent[0].n)),
      "the client checks the exact uncertain result without an automatic POST retry");
      const row = readBooking(bookingId);
      sc.check(row.offers.at(-1)?.decision === null && originalPointStillSet(row),
        "the interrupted decline leaves the existing agreement and offer in place");
    } finally {
      const cleared = await fault({ mode: "clear" });
      sc.check(cleared.ok === true, "the decline can be sent on a manual retry");
    }
    await click(passenger, "Повторить");
    await show(driver, proposalLabel);
    const sent = await writes(offset, passenger, answer);
    const row = readBooking(bookingId);
    sc.check(sent.length === 2 && sent[1].status === 200 && !!sent[0].fallbackBodySha256 &&
      sent[0].fallbackBodySha256 === sent[1].fallbackBodySha256 && row.offers.length === 1 &&
      row.offers[0].decision === "decline" && originalPointStillSet(row),
    "manual retry sends identical bytes once and decline preserves the existing point");
  });

  await sc.step("driver withdraws only the second fallback offer", async () => {
    await offer(2);
    const offset = await wireFrom();
    await click(driver, "Отозвать предложение");
    await show(driver, proposalLabel);
    const sent = await writes(offset, driver, answer);
    const row = readBooking(bookingId);
    sc.check(sent.length === 1 && sent[0].status === 200 && row.offers.length === 2 &&
      row.offers[1].decision === "withdraw" && originalPointStillSet(row),
    "withdrawal leaves the original agreement and both offer histories intact");
  });

  await sc.step("passenger accepts the booked stop after a lost response", async () => {
    await offer(3);
    const offset = await wireFrom();
    const armed = await fault({ mode: "drop", method: "POST", path: `^${answer}$`, count: 1, tag: "fallback-accept-after-write" });
    sc.check(armed.ok === true, "the acceptance response will be dropped after commit");
    await click(passenger, "Перейти на запасную остановку");
    const first = await observe(async () => (await writes(offset, passenger, answer))[0]);
    sc.check(first?.status === 200 && first.outcome === "response_dropped_after_server" &&
      await observe(() => hasReceiptRead(offset, passenger, first.n)),
    "passenger reads an exact receipt after losing the committed acceptance");
    const row = readBooking(bookingId);
    const sent = await writes(offset, passenger, answer);
    sc.check(sent.length === 1 && row.offers.length === 3 && row.offers[2].decision === "accept" &&
      fareAndSeatUnchanged(row) && !row.terms.pickup && row.meet_version === original.meet_version + 1 &&
      row.meet_lat === null && row.meet_lng === null && await observe(async () => (await wireSince(offset)).some(event =>
        event.n > first.n && event.client === passenger && event.method === "GET" &&
        event.path === `/bookings/${bookingId}/details` && event.status === 200)),
    "acceptance returns to the booked stop, refreshes the trip and does not change the fare or seat");
  });
}
