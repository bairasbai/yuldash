import { createHash } from "node:crypto";
import { verifyAndroidFallbackLayout } from "./android-layout-matrix.mjs";
import { verifyPwaFallbackLayout } from "./pwa-layout-matrix.mjs";
import { A, fault, q1, sleep, wireFrom, wireSince } from "./stand.mjs";

function layoutControls(pickup, driver, pending) {
  const copy = {
    ru: {
      propose: "Предложить запасную остановку", kind: "Посадка", waiting: "Ждём ответа пассажира",
      offered: "Водитель предложил запасную остановку", withdraw: "Отозвать предложение",
      accept: "Перейти на запасную остановку", decline: "Оставить прежнюю точку",
    },
    ba: {
      propose: "Запас туҡталышты тәҡдим итергә", kind: "Ултырыу", waiting: "Юлсының яуабын көтәбеҙ",
      offered: "Йөрөтөүсе запас туҡталышты тәҡдим итте", withdraw: "Тәҡдимде кире алырға",
      accept: "Запас туҡталышҡа күсергә", decline: "Элекке урынды ҡалдырырға",
    },
  };
  return Object.fromEntries(Object.entries(copy).map(([lang, text]) => {
    const stop = `${text.kind} · ${pickup}`;
    const controls = pending ? [
      { name: driver ? "fallback-waiting" : "fallback-offered", label: driver ? text.waiting : text.offered, action: false },
      { name: "fallback-stop", label: stop, action: false },
      ...(driver
        ? [{ name: "fallback-withdraw", label: text.withdraw, action: true }]
        : [{ name: "fallback-accept", label: text.accept, action: true },
           { name: "fallback-decline", label: text.decline, action: true }]),
    ] : [{ name: "fallback-propose", label: `${text.propose} · ${stop}`, action: true }];
    return [lang, controls];
  }));
}

function readBooking(id) {
  const row = q1("SELECT status, price, seats, pay_amount, meet_version, pickup_stop, dropoff_stop, " +
    "meet_lat, meet_lng, meet_note, meet_landmark_id, alight_lat, alight_lng, alight_note, alight_landmark_id, " +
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

export async function tryAgreedFallback(sc, { pair, page, bookingId, pickup, userId, profiles }) {
  const path = `/bookings/${bookingId}/detour/fallback-offer`;
  const answer = `${path}/answer`;
  const driver = pair === "A" ? "browser" : "android";
  const passenger = pair === "A" ? "android" : "browser";
  const panel = page.locator(`[data-detour-fallback="${bookingId}"]`);
  const button = (name) => panel.getByRole("button", { name, exact: true });
  const proposalLabel = `Предложить запасную остановку · Посадка · ${pickup}`;
  const click = (client, label) => client === "android"
    ? A.scrollTap(label, { inScrollable: true }) : button(label).click();
  const show = (client, label) => client === "android"
    ? A.scrollTo(label, { inScrollable: true }) : button(label).waitFor({ state: "visible" });
  const writes = async (offset, client, route) => (await wireSince(offset)).filter(event =>
    event.client === client && event.method === "POST" && event.path === route);
  const hasReceiptRead = async (offset, client, after, offerId) => {
    const digest = createHash("sha256").update(offerId).digest("hex");
    return (await wireSince(offset)).some(event => event.n > after && event.client === client && event.method === "GET" &&
      event.path === `${path}?offer_id=…` && event.status === 200 && event.fallbackOfferIdSha256 === digest);
  };

  const original = readBooking(bookingId);
  const fareAndSeatUnchanged = row => row.price === original.price && row.seats === original.seats &&
    row.pay_amount === original.pay_amount && row.status === original.status &&
    row.pickup_stop === original.pickup_stop && row.dropoff_stop === original.dropoff_stop;
  const dropoffUnchanged = row => ["alight_lat", "alight_lng", "alight_note", "alight_landmark_id"]
    .every(field => row[field] === original[field]);
  const originalPointStillSet = row => row.meet_version === original.meet_version &&
    ["meet_lat", "meet_lng", "meet_note", "meet_landmark_id"].every(field => row[field] === original[field]) &&
    row.detour_agreements_json === original.detour_agreements_json && dropoffUnchanged(row) && fareAndSeatUnchanged(row);
  let resolved = [];

  async function verifyLayout(pending) {
    if (!profiles) return;
    await sc.step(pending ? "localized pending fallback controls" : "localized fallback offer entry", async () => {
      const offset = await wireFrom();
      const before = readBooking(bookingId);
      if (pending || pair === "A") {
        await verifyPwaFallbackLayout(sc, {
          page, profiles, bookingId, driver: pair === "A", controls: layoutControls(pickup, pair === "A", pending),
        });
      }
      if (pending || pair === "B") {
        await verifyAndroidFallbackLayout(sc, {
          profiles, bookingId, userId, driver: pair === "B", controls: layoutControls(pickup, pair === "B", pending),
        });
      }
      const writes = (await wireSince(offset)).filter(event => event.method === "POST" &&
        (event.path === path || event.path === answer));
      sc.check(writes.length === 0 && JSON.stringify(readBooking(bookingId)) === JSON.stringify(before),
        "viewing localized fallback controls leaves the offer, point, fare and seat unchanged");
    });
  }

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
      await observe(() => hasReceiptRead(offset, driver, sent[0].n, row.offers.at(-1).offer_id)),
    "the driver reads the exact saved receipt after losing the offer response");
    return row.offers.at(-1).offer_id;
  }

  await verifyLayout(false);

  await sc.step("passenger keeps the agreed point after a manual retry", async () => {
    const offerId = await offer(1, true);
    await verifyLayout(true);
    const offset = await wireFrom();
    const armed = await fault({ mode: "before-forward", method: "POST", path: `^${answer}$`,
      untilClear: true, tag: "fallback-decline-before-write" });
    sc.check(armed.ok === true, "the first decline cannot reach the server");
    try {
      await click(passenger, "Оставить прежнюю точку");
      await show(passenger, "Повторить");
      const sent = await writes(offset, passenger, answer);
      sc.check(sent.length === 1 && sent[0].outcome === "held_before_forward" &&
        await observe(() => hasReceiptRead(offset, passenger, sent[0].n, offerId)),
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
      row.offers[0].offer_id === offerId && row.offers[0].decision === "decline" && originalPointStillSet(row),
    "manual retry sends identical bytes once and decline preserves the existing point");
    resolved = row.offers;
  });

  await sc.step("driver withdraws only the second fallback offer", async () => {
    const offerId = await offer(2);
    const offset = await wireFrom();
    await click(driver, "Отозвать предложение");
    await show(driver, proposalLabel);
    const sent = await writes(offset, driver, answer);
    const row = readBooking(bookingId);
    sc.check(sent.length === 1 && sent[0].status === 200 && row.offers.length === 2 &&
      row.offers[1].offer_id === offerId && row.offers[1].decision === "withdraw" && originalPointStillSet(row) &&
      JSON.stringify(row.offers.slice(0, 1)) === JSON.stringify(resolved),
    "withdrawal leaves the original agreement and both offer histories intact");
    resolved = row.offers;
  });

  await sc.step("passenger accepts the booked stop after a lost response", async () => {
    const offerId = await offer(3);
    const offset = await wireFrom();
    const armed = await fault({ mode: "drop", method: "POST", path: `^${answer}$`, count: 1, tag: "fallback-accept-after-write" });
    sc.check(armed.ok === true, "the acceptance response will be dropped after commit");
    await click(passenger, "Перейти на запасную остановку");
    const first = await observe(async () => (await writes(offset, passenger, answer))[0]);
    sc.check(first?.status === 200 && first.outcome === "response_dropped_after_server" &&
      await observe(() => hasReceiptRead(offset, passenger, first.n, offerId)),
    "passenger reads an exact receipt after losing the committed acceptance");
    const row = readBooking(bookingId);
    const sent = await writes(offset, passenger, answer);
    sc.check(sent.length === 1 && row.offers.length === 3 && row.offers[2].offer_id === offerId &&
      row.offers[2].decision === "accept" && JSON.stringify(row.offers.slice(0, 2)) === JSON.stringify(resolved) &&
      fareAndSeatUnchanged(row) && dropoffUnchanged(row) && !row.terms.pickup &&
      JSON.stringify(row.terms.dropoff) === JSON.stringify(original.terms.dropoff) &&
      row.meet_version === original.meet_version + 1 && row.meet_lat === null && row.meet_lng === null &&
      row.meet_note === "" && row.meet_landmark_id === null && await observe(async () => (await wireSince(offset)).some(event =>
        event.n > first.n && event.client === passenger && event.method === "GET" &&
        event.path === `/bookings/${bookingId}/details` && event.status === 200)),
    "acceptance returns to the booked stop, refreshes the trip and does not change the fare or seat");
  });
}
