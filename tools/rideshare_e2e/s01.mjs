// W1-E2E-01 and W1-E2E-02 — each trip through both real clients.
// Pair A: Android passenger + PWA driver.  Pair B: Android driver + PWA passenger.
// V52-01: start the synthetic stand with RSACC_PILOT_ROUTE_ORDER=1, then use A|B <tag> pilot pilot-route-order.
// V52-02: same pilot stand with RIDESHARE_PUBLIC_PWA_ORIGIN set to the loopback PWA.
// node s01.mjs A|B <tag> pilot public-guest-booking
// node s01.mjs A|B [runTag] [pilot] [decision-*|request-trip|request-before-accept|request-after-accept|driver-before-write|driver-after-write|guest-revoke|guest-complete|privacy-account|privacy-window|privacy-meeting|client-layout|client-layout-request|client-layout-recovery-*|passport-confirmed|passport-onboard|passport-online-restart]
import { Scenario, runScenario } from "./lib/scenario.mjs";
import * as P from "./lib/pwa-flows.mjs";
import { correctBoarding, driverDeclines, passengerCancels } from "./lib/decision-flow.mjs";
import { agreePickupDetour, detourLayoutLabels, fulfillPickupDetour, requestDetourInBooking, setDetourTimetable } from "./lib/detour-consent-flow.mjs";
import { tryAgreedFallback } from "./lib/detour-fallback-flow.mjs";
import { driverNoShow } from "./lib/no-show-flow.mjs";
import { verifyGuestLink } from "./lib/guest-trip-flow.mjs";
import { publicGuestBookingAndroidFlow } from "./lib/public-guest-booking-android.mjs";
import { publicGuestBookingFlow } from "./lib/public-guest-booking-flow.mjs";
import { checkReceiptAccountSwitch } from "./lib/receipt-account-privacy.mjs";
import { checkDriverCabinetWindow, checkDriverReceiptWindow } from "./lib/receipt-contact-window.mjs";
import { enterAndroidMeetingNotes, enterPwaMeetingNotes, verifyMeetingContactBoundary } from "./lib/meeting-contact-privacy.mjs";
import { verifyAndroidDetourLayout, verifyAndroidLayoutPhase, verifyAndroidPublicationLayout, verifyAndroidRecoveryLayout } from "./lib/android-layout-matrix.mjs";
import { verifyPwaDetourLayout, verifyPwaLayoutPhase, verifyPwaRecoveryLayout } from "./lib/pwa-layout-matrix.mjs";
import { api } from "./lib/common.mjs";
import { openProfile } from "./lib/pwa.mjs";
import { driverStageAfterInterruptedSend, driverStageAfterLostReply } from "./lib/driver-stage-loss.mjs";
import { acceptTripRequest, verifyRequestTripCounts } from "./lib/request-trip-flow.mjs";
import { A, AF, ACC, q, q1, log, sleep, pwaClient, androidAs, userIdOf, lastRideOf, standHealthy, ufaClock, wireFrom, wireSince } from "./lib/stand.mjs";

const pair = process.argv[2] || "A";
const tag = process.argv[3] || new Date().toISOString().slice(11, 19).replace(/:/g, "");
A.setSerial(process.env.ANDROID_SERIAL || "emulator-5560");
const mode = process.argv[5];
const decisionModes = ["decision-decline", "decision-cancel", "decision-correct-boarding", "decision-no-show"];
const decision = decisionModes.includes(mode) ? mode : undefined;
const requestFaults = {
  "request-before-accept": "before-forward", "request-after-accept": "drop",
  "client-layout-recovery-before": "before-forward", "client-layout-recovery-after": "drop",
};
const acceptFault = Object.hasOwn(requestFaults, mode) ? requestFaults[mode] : undefined;
const viaRequest = mode === "request-trip" || mode === "client-layout-request" || acceptFault !== undefined;
const driverRecovery = ["driver-before-write", "driver-after-write"].includes(mode) ? mode : undefined;
const guestMode = mode === "guest-revoke" || mode === "guest-complete";
const accountPrivacy = mode === "privacy-account";
const contactWindow = mode === "privacy-window";
const meetingPrivacy = mode === "privacy-meeting";
const privacyProbe = guestMode || accountPrivacy || contactWindow || meetingPrivacy;
const layoutRecovery = mode === "client-layout-recovery-before" || mode === "client-layout-recovery-after";
const tripLayout = mode === "client-layout" || mode === "client-layout-request";
const publicationLayout = mode === "client-layout-publication";
const layoutProbe = tripLayout || layoutRecovery || publicationLayout;
const detourConsent = mode === "detour-consent";
const pilotRouteOrder = mode === "pilot-route-order";
const publicGuestBooking = mode === "public-guest-booking";
const androidGuest = publicGuestBooking && pair === "A";
const detourFallback = detourConsent && process.env.RSACC_DETOUR_FALLBACK === "1";
const fallbackProfiles = detourFallback && process.env.RSACC_DETOUR_FALLBACK_LAYOUT === "matrix"
  ? ["ru", "ba"].flatMap(lang => ["light", "dark"].map(theme => ({ lang, theme })))
  : undefined;
const closeDetourIntake = detourConsent && process.env.RSACC_CLOSE_DETOUR_REQUESTS === "1";
const detourLayout = closeDetourIntake && ["1", "matrix"].includes(process.env.RSACC_DETOUR_LAYOUT);
if (publicationLayout && pair !== "B") throw new Error("The publication layout requires the Android driver");
const layoutProfile = {
  lang: process.env.RSACC_LAYOUT_LANG ?? (publicationLayout ? "ru" : "ba"),
  theme: process.env.RSACC_LAYOUT_THEME ?? "dark",
};
if ((layoutRecovery || publicationLayout || detourLayout) && (!["ru", "ba"].includes(layoutProfile.lang) ||
    !["light", "dark"].includes(layoutProfile.theme))) {
  throw new Error("Choose a supported layout language and theme");
}
const detourProfiles = process.env.RSACC_DETOUR_LAYOUT === "matrix"
  ? ["ru", "ba"].flatMap(lang => ["light", "dark"].map(theme => ({ lang, theme })))
  : [layoutProfile];
if ((viaRequest || decision || driverRecovery || privacyProbe || layoutProbe || detourConsent || pilotRouteOrder || publicGuestBooking) && process.argv[4] !== "pilot") {
  throw new Error("The requested probe requires the isolated pilot");
}
const probe = viaRequest || decision || driverRecovery || privacyProbe || layoutProbe || detourConsent || pilotRouteOrder || publicGuestBooking ? undefined : mode;
const passportStages = {
  "passport-confirmed": "confirmed", "passport-onboard": "onboard", "passport-online-restart": "online-restart",
};
if (probe && (pair !== "A" || process.argv[4] !== "pilot" || !Object.hasOwn(passportStages, probe))) {
  throw new Error("The cold-passport probe requires pair A on the isolated pilot");
}
const requirement = publicGuestBooking ? "V52-02" : pilotRouteOrder ? "V52-01" : detourConsent ? "V52-04" : layoutProbe ? "W1-E2E-06" : viaRequest ? "W1-E2E-02" : decision ? "W1-E2E-03" :
  privacyProbe ? "W1-E2E-05" : probe || driverRecovery ? "W1-E2E-04" : "W1-E2E-01";
const sc = new Scenario(`${requirement}-${pair}-${tag}`, { requirement, pair: pair === "A" ? "android-passenger+pwa-driver" : "android-driver+pwa-passenger", ...((probe || driverRecovery || privacyProbe || layoutProbe || detourConsent || publicGuestBooking) && { probe: mode }), ...(acceptFault && { acceptFault }), ...(decision && { decision }), ...((layoutRecovery || publicationLayout) && { appearance: layoutProfile }), ...(detourLayout && { detourAppearances: detourProfiles }), ...(detourFallback && { detourFallback: true }), ...(fallbackProfiles && { fallbackAppearances: fallbackProfiles }) });
const PRICE = (pair === "A" ? 510 : 520) + Number(process.env.PRICE_OFFSET || 0);
const pilot = process.argv[4] === "pilot";
const mukasovo = "Мукасово 1-е (Баймакский р-н)";
const mukasovoBranch = "Мукасово 2-е (Баймакский р-н)";
const pilotStops = [pilotRouteOrder ? mukasovoBranch : mukasovo, "1-е Туркменево (Баймакский р-н)"];
const R = pilot
  ? pair === "A"
    ? { from: "Сибай", to: "Кусеево", stops: pilotStops }
    : { from: "Кусеево", to: "Сибай", stops: [...pilotStops].reverse() }
  : { from: "Уфа", to: "Мелеуз", stops: ["Стерлитамак", "Салават"], pickupChip: "Автовокзал Южный" };
const [pickup, dropoff] = R.stops;
// The route filters show the catalog labels, while booking stores the exact stop strings.
const [fromChoice, toChoice] = R.stops.map((stop) => pilot ? stop.split("(")[0].trim() : stop);
const section = `${pickup} → ${dropoff}`;
const MSG1 = `Здравствуйте! Встречаемся на остановке ${pickup}, рейс за ${PRICE} ₽`;
const MSG2 = (pair === "A" ? "Вижу вас, подъезжаю через пять минут" : "Хорошо, жду вас у входа") + `, рейс за ${PRICE} ₽`;
let pwa;
const meetingNotes = ["Синие ворота у клуба", "Белая калитка у стенда"];

function booking(rideId, passengerId) { return q1("SELECT * FROM booking WHERE ride_id = ? AND passenger_id = ? ORDER BY id DESC LIMIT 1", rideId, passengerId); }

async function verifyColdPassport(b, route) {
  await sc.step(`cold passport after ${b.status}`, async () => {
    const ownEmulator = /^emulator-\d+$/.test(A.SERIAL) && A.SERIAL === process.env.ANDROID_SERIAL;
    const tunnel = () => /\btcp:8000 tcp:8000\s*$/m.test(A.adb(["reverse", "--list"], { quiet: true }));
    const offlineRadio = () => A.sh("settings get global airplane_mode_on", { quiet: true }).trim() === "1" &&
      A.sh("settings get global wifi_on", { quiet: true }).trim() === "0" &&
      !A.sh("ip route show default", { quiet: true }).trim() &&
      !A.sh("ip -6 route show default", { quiet: true }).trim();
    sc.check(ownEmulator && tunnel() && offlineRadio(), "owned emulator reaches the isolated API only through the local tunnel");
    // The code can render before the asynchronous save completes.
    const saveObservationMs = 8000;
    await sleep(saveObservationMs);
    log("android.passport.save.observed", { booking_status: b.status, observation_ms: saveObservationMs });
    A.screencap(`passport-before-${b.status}`);
    const before = A.pid();
    A.forceStop();
    try {
      A.adb(["reverse", "--remove", "tcp:8000"]);
      sc.check(!tunnel() && offlineRadio(), "no route to the server before cold start");
      A.launch();
      const tripNav = await A.waitFor("Поездки", { timeout: 45000 });
      const after = A.pid();
      sc.check(before && after && before !== after, "Android process restarted with the tunnel removed", { before, after });
      A.tapXY(...A.center(tripNav));
      await A.tapText("Активные");
      const saved = await A.scrollTo("Открыть сохранённый паспорт").catch(() => null);
      sc.check(!!saved, `saved passport is offered for the ${b.status} booking`, { booking_id: b.id });
      A.tapXY(...A.center(saved));
      await A.waitFor("Паспорт поездки", { timeout: 20000 });
      const code = await A.scrollTo(/^\d{6}$/).catch(() => null);
      sc.check(code?.text === b.boarding_code, "cold passenger passport contains the booking's code");
      A.screencap(`passport-without-network-${b.status}`);
    } catch (error) {
      try { A.screencap(`passport-unavailable-${b.status}`); } catch {}
      throw error;
    } finally {
      try {
        A.forceStop();
      } finally {
        A.adb(["reverse", "tcp:8000", "tcp:8000"]);
        sc.check(tunnel(), "local emulator tunnel restored");
      }
    }
  });
  const current = booking(b.ride_id, b.passenger_id);
  sc.check(current?.id === b.id && current.status === b.status, "reading the passport leaves the booking unchanged", { route });
}

async function verifyRecoveredRequestRestart({ b, page, route, passengerName, before }) {
  const offset = await wireFrom();
  const acceptPath = `/responses/${sc.facts.offer_id}/accept`;
  await sc.step("both clients reopen the recovered booking after restart", async () => {
    const previousPid = A.pid();
    A.forceStop();
    A.launch();
    await A.waitFor("Поездки", { timeout: 45000 });
    const newPid = A.pid();
    sc.check(previousPid && newPid && previousPid !== newPid, "Android reopened in a new process");
    await page.reload();
    if (pair === "A") {
      await AF.openMyBooking({ route, status: "Подтверждена", cardText: `${PRICE} ₽` });
      const code = await A.waitFor(/^\d{6}$/, { timeout: 20000 });
      sc.check(code.text === b.boarding_code, "Android reload shows the code for the same booking");
      await P.driverOpenTrip(page, { passenger: passengerName });
    } else {
      await AF.driverCardAction({ passenger: passengerName, action: /^Открыть поездку$/ });
      await A.waitFor("Моя поездка", { timeout: 20000 });
      await P.openMyTrip(page, { route, cardText: `${PRICE} ₽` });
      const code = await page.locator("text=/^\\d{6}$/").first().innerText();
      sc.check(code.trim() === b.boarding_code, "PWA reload shows the code for the same booking");
    }
    sc.check(new URL(page.url()).pathname === `/trip/${b.id}`, "PWA reopens the same booking ID");
    const recovered = booking(b.ride_id, b.passenger_id);
    sc.check(recovered?.id === b.id && recovered.status === "confirmed" && recovered.pickup_stop === b.pickup_stop &&
      recovered.dropoff_stop === b.dropoff_stop && recovered.price === b.price,
      "restart keeps the original confirmed booking, both stops and the accepted price");
    sc.check(!(await wireSince(offset)).some((e) => e.method === "POST" && e.path === acceptPath),
      "restart does not send another offer acceptance");
    verifyRequestTripCounts(sc, before, "restart");
  });
}

await runScenario(sc, async () => {
  await standHealthy(sc);
  if (pilotRouteOrder || publicGuestBooking) {
    const stand = await api("/__qa/stand");
    const ranks = stand.json?.pilot_stop_order;
    sc.check(stand.status === 200 && stand.json?.external === "blocked" && ranks &&
      Number.isInteger(ranks[mukasovo]) && ranks[mukasovoBranch] === ranks[mukasovo] &&
      ranks["Сибай"] < ranks[mukasovo] && ranks[mukasovo] < ranks[pilotStops[1]] &&
      ranks[pilotStops[1]] < ranks["Кусеево (Баймакский р-н)"],
    "the isolated stand enforces the pilot order with the Mukasovo branch");
  }
  const driverAcc = pair === "A" ? ACC.pwaDriver : ACC.andDriver;
  const passAcc = pair === "A" ? ACC.andPassenger : ACC.pwaPassenger;
  pwa = publicGuestBooking && !androidGuest
    ? await openProfile("public-guest-booking", { fresh: true })
    : await pwaClient(pair === "A" ? ACC.pwaDriver : ACC.pwaPassenger);
  const page = pwa.page;
  sc.pages = [page];
  if (!androidGuest) await sc.step("android account", () => androidAs(pair === "A" ? ACC.andPassenger : ACC.andDriver));
  const deviceZone = pair === "B" ? A.sh("getprop persist.sys.timezone", { quiet: true }).trim() : undefined;
  if (pair === "B" && !deviceZone) throw new Error("Android time zone not set");
  const nextDeparture = ufaClock(20, deviceZone);
  const depart = detourConsent && nextDeparture.hh === 23 && nextDeparture.mm >= 40 ? ufaClock(65, deviceZone) : nextDeparture;
  const setTimetable = detourConsent ? () => setDetourTimetable(pair, page, R.stops, depart.date) : undefined;
  const storedPlace = (name) => pilot && !publicationLayout && name === "Кусеево" ? "Кусеево (Баймакский р-н)" : name;

  if (pilotRouteOrder) {
    await sc.step("refuse backtracking on publication", async () => {
      const driverId = userIdOf(driverAcc);
      const rideCount = () => q1("SELECT COUNT(*) n FROM ride WHERE driver_id = ?", driverId).n;
      const before = rideCount();
      const offset = await wireFrom();
      const stops = [...R.stops].reverse();
      const error = "Расставь остановки по ходу поездки, без повторов и возврата назад.";
      if (pair === "A") {
        const readInputs = () => page.locator("input[placeholder='Город или село'], input[type=datetime-local], input[type=number], input[placeholder='Например, Темясово']")
          .evaluateAll(inputs => inputs.map(input => input.value));
        let valuesBefore;
        await P.publishRide(page, { from: R.from, to: R.to, departAt: depart.date, seats: 3, price: PRICE, stops,
          beforePublish: async () => { valuesBefore = await readInputs(); },
          afterSubmit: async () => {
            await page.getByText(error, { exact: true }).waitFor();
            const after = await readInputs();
            sc.check(valuesBefore.length >= 6 && JSON.stringify(after) === JSON.stringify(valuesBefore),
              "PWA retains the endpoints, departure, price and stop inputs");
            // A rejected command keeps its receipt until the driver explicitly starts a new publication.
            const startNew = page.getByRole("button", { name: "Начать новую публикацию", exact: true });
            await startNew.click();
            await startNew.waitFor({ state: "hidden" });
          } });
      } else {
        await AF.publishRide({ from: R.from, to: R.to, hh: depart.hh, mm: depart.mm, day: depart.day, seats: 3, price: PRICE, stops,
          afterSubmit: async () => {
            await A.scrollTo(error, { inScrollable: true });
            for (const place of [storedPlace(R.from), storedPlace(R.to), ...stops]) {
              const label = place === storedPlace("Кусеево") ? /^Кусеево(?: \(Баймакский р-н\))?$/ : place;
              const field = await A.scrollTo(label, { inScrollable: true, accepts: node => node.class === "android.widget.EditText" });
              sc.check(Boolean(field), "Android retains an editable place after the rejection", { place });
            }
          } });
      }
      const client = pair === "A" ? "browser" : "android";
      const writes = (await wireSince(offset)).filter(e => e.client === client && e.method === "POST" &&
        /^(?:\/api\/v1)?\/rides\/commands\/v1$/.test(e.path));
      sc.check(writes.length === 1 && writes[0].status === 400, "the driver client received a server rejection");
      sc.check(rideCount() === before, "the reversed order created no ride");
    });
  }

  // 1. Publication
  await sc.step("publish ride with two stops", async () => {
    if (pair === "A") {
      await P.publishRide(page, { from: R.from, to: R.to, pickupChip: R.pickupChip, departAt: depart.date,
        seats: 3, price: PRICE, stops: R.stops, beforePublish: setTimetable });
    } else {
      const publish = (lang, beforePublish) => AF.publishRide({
        from: R.from, to: R.to, stops: R.stops, hh: depart.hh, mm: depart.mm, day: depart.day,
        seats: 3, price: PRICE, lang, beforePublish: beforePublish ?? setTimetable,
      });
      if (publicationLayout) await verifyAndroidPublicationLayout(sc, layoutProfile, publish);
      else await publish();
    }
  });
  const ride = lastRideOf(driverAcc);
  sc.facts.ride_id = ride.id;
  const route = `${storedPlace(R.from)} → ${storedPlace(R.to)}`;
  sc.check(ride.from_city === storedPlace(R.from) && ride.to_city === storedPlace(R.to),
    "the correct endpoints and direction are stored", { expected: route, stored: [ride.from_city, ride.to_city] });
  const storedDeparture = new Date(ride.depart_at.replace(" ", "T") + "Z");
  sc.check(Math.abs(storedDeparture.getTime() - depart.date.getTime()) < 60_000,
    "published departure matches the planned minute", { stored: ride.depart_at, planned: depart.date.toISOString() });
  sc.check(ride.price === PRICE && ride.waypoints === R.stops.join(" | ") && ride.seats_left === 3 && ride.status === "active",
    "ride stored with both stops, 3 seats, price", { ride_id: ride.id, waypoints: ride.waypoints, seats_left: ride.seats_left });
  if (detourConsent) {
    sc.check(JSON.stringify(JSON.parse(ride.stop_boarding_minutes_json || "[]")) === "[10,20]",
      "pilot detour ride stores both boarding times");
  }
  if (publicationLayout) {
    sc.check(q1("SELECT COUNT(*) n FROM ride WHERE driver_id = ?", userIdOf(driverAcc)).n === 1,
      "the driver published exactly one ride");
    return;
  }

  if (publicGuestBooking) {
    const bookAsGuest = androidGuest ? publicGuestBookingAndroidFlow : publicGuestBookingFlow;
    return bookAsGuest(sc, { page, ride, route, pickup, dropoff, booker: passAcc });
  }

  const pid = userIdOf(passAcc);
  const layoutPhase = async (phase, context) => {
    const androidDriver = pair === "B";
    const fixture = { phase, ...context, route, passengerName: passAcc.firstName };
    await sc.step(`PWA narrow layout with large text (${phase})`, () => verifyPwaLayoutPhase(sc, {
      ...fixture, page, driver: !androidDriver, price: `${PRICE} ₽`, stopNames: [pickup, dropoff],
    }));
    await sc.step(`Android narrow layout with large text (${phase})`, () => verifyAndroidLayoutPhase(sc, {
      ...fixture, driver: androidDriver, price: PRICE, segment: section, userId: androidDriver ? userIdOf(driverAcc) : pid,
    }));
  };
  const meetingBoundary = booking => verifyMeetingContactBoundary(sc, {
    pair, page, booking, passenger: passAcc.firstName, passengerPhone: passAcc.phone, notes: meetingNotes,
  });
  let requestBaseline;
  if (viaRequest) {
    let runRecovery;
    if (layoutRecovery) {
      const shortRoute = mode === "client-layout-recovery-after" && ride.to_city === "Сибай"
        ? { from: ride.from_city, to: ride.to_city }
        : undefined;
      runRecovery = pair === "A"
        ? run => verifyAndroidRecoveryLayout(sc, layoutProfile, run)
        : run => verifyPwaRecoveryLayout(sc, page, { ...layoutProfile, shortRoute }, run);
    }
    const inspectOffer = mode === "client-layout-request"
      ? ({ request }) => layoutPhase("offered", { requestId: request.id })
      : undefined;
    requestBaseline = await acceptTripRequest(sc, {
      pair, page, ride, driverAcc, passAcc, pickup, dropoff, fromChoice, toChoice, price: PRICE, acceptFault,
      inspectOffer, runRecovery,
    });
  } else {
    // 2-3. Search by stops, choose pickup and dropoff, book
    await sc.step("search by stops and open the card", async () => {
      if (pair === "A") {
        const card = await AF.searchAndOpen({ from: fromChoice, to: toChoice, cardText: `${PRICE} ₽` });
        sc.facts.android_card = card;
        const nodes = A.dump();
        sc.check(!A.find(nodes, "Позвонить"), "Android: no call button before booking");
        const note = await A.scrollTo(/^Телефон откроется после подтверждения/).catch(() => null);
        sc.check(!!note, "Android: «phone opens after confirmation» note on ride details");
      } else {
        const seg = await P.searchRide(page, { from: fromChoice, to: toChoice, routeText: route, cardText: `${PRICE} ₽` });
        sc.check(seg.includes(`Твой участок: ${section}`), "PWA card shows the passenger segment", { seg: seg.replace(/\s+/g, " ").slice(0, 120) });
      }
    });
    await sc.step("choose pickup/dropoff and book", async () => {
      const configureMeetingPoints = detourConsent ? () => requestDetourInBooking(pair, page)
        : meetingPrivacy ? () => pair === "A"
          ? enterAndroidMeetingNotes(meetingNotes) : enterPwaMeetingNotes(page, meetingNotes) : undefined;
      if (pair === "A") await AF.chooseStopsAndBook({ pickup, dropoff, configureMeetingPoints });
      else await P.bookRide(page, { pickup, dropoff, configureMeetingPoints });
    });
    const b = booking(ride.id, pid);
    sc.facts.booking_id = b?.id;
    sc.check(b && b.status === "pending" && b.pickup_stop === pickup && b.dropoff_stop === dropoff && b.seats === 1,
      "booking pending with chosen pickup and dropoff", { booking_id: b?.id, status: b?.status, pickup: b?.pickup_stop, dropoff: b?.dropoff_stop });

    if (pilotRouteOrder) {
      sc.check(q1("SELECT COUNT(*) n FROM booking WHERE ride_id = ? AND passenger_id = ?", ride.id, pid).n === 1,
        "the mixed pair created exactly one booking for the corrected route");
      return;
    }

    // contacts closed before confirmation (both sides)
    await sc.step("contacts closed while pending", async () => {
      if (pair === "A") {
        await P.openDriverCabinet(page);
        const telLinks = await page.locator('a[href^="tel:"]').count();
        sc.check(telLinks === 0, "PWA driver: no phone link for a pending booking", { telLinks });
        await P.shot(page, `pwa-driver-pending.png`);
      } else {
        const telLinks = await page.locator('a[href^="tel:"]').count();
        sc.check(telLinks === 0, "PWA passenger: no driver phone link while pending", { telLinks });
      }
    });

    if (decision === "decision-decline") {
      return driverDeclines(sc, { pair, page, ride, booking: b, passenger: passAcc.firstName });
    }

    if (meetingPrivacy) {
      await sc.step("the driver cannot see pending meeting notes", () => meetingBoundary(b));
    }

    // 4. Confirmation by the driver
    await sc.step("driver confirms", async () => {
      if (pair === "A") await P.driverDecide(page, { passenger: passAcc.firstName, action: "Подтвердить" });
      else await AF.driverDecide({ passenger: passAcc.firstName, action: "Подтвердить" });
    });
  }
  let b = booking(ride.id, pid);
  sc.facts.booking_id = b?.id;
  sc.check(b.status === "confirmed" && !!b.confirmed_at, "booking confirmed in DB", { status: b.status });

  if (decision === "decision-cancel") {
    return passengerCancels(sc, { pair, page, ride, booking: b, route, cardText: `${PRICE} ₽` });
  }

  if (decision === "decision-no-show") {
    return driverNoShow(sc, { pair, page, ride, booking: b, passenger: passAcc.firstName });
  }

  if (guestMode) {
    const finish = async () => {
      if (pair === "B") {
        await AF.driverBoard({ passenger: passAcc.firstName });
        await AF.driverComplete({ passenger: passAcc.firstName });
      } else {
        await P.driverBoard(page, { passenger: passAcc.firstName });
        await P.driverOpenTrip(page, { passenger: passAcc.firstName });
        await P.tripButton(page, "Завершить поездку");
      }
    };
    return sc.step("the unauthenticated guest sees updated access", () => verifyGuestLink(sc, {
      pair, page, route, cardText: `${PRICE} ₽`, booking: b, complete: mode === "guest-complete", finish,
    }));
  }

  if (meetingPrivacy) {
    await sc.step("the confirmed driver can see both notes and call", () => meetingBoundary(b));
  }

  // 5. Passenger sees confirmation, phone and boarding code
  await sc.step("passenger sees confirmation, phone and boarding code", async () => {
    if (pair === "A") {
      await AF.openMyBooking({ route, status: "Подтверждена", action: /^Открыть поездку$/, cardText: `${PRICE} ₽` });
      await A.waitFor("Позвонить", { timeout: 30000 });
      const code = await A.waitFor(/^\d{6}$/, { timeout: 20000 });
      sc.check(code.text === b.boarding_code, "Android shows the same boarding code as the server", {});
      A.screencap("android-passenger-confirmed-trip");
    } else {
      await P.openMyTrip(page, { route, cardText: `${PRICE} ₽` });
      await page.getByText("Код посадки").first().waitFor({ timeout: 30000 });
      const shown = await page.locator("text=/^\\d{6}$/").first().innerText();
      sc.check(shown.trim() === b.boarding_code, "PWA shows the same boarding code as the server");
      const tel = await page.locator('a[href^="tel:"]').count();
      sc.check(tel >= 1, "PWA passenger: driver phone link after confirmation", { tel });
      await P.shot(page, `pwa-passenger-confirmed.png`);
    }
  });

  if (acceptFault) {
    await verifyRecoveredRequestRestart({ b, page, route, passengerName: passAcc.firstName, before: requestBaseline });
    if (!layoutRecovery) return;
  }
  if (passportStages[probe] === "confirmed") return verifyColdPassport(b, route);
  if (tripLayout) await layoutPhase("confirmed", { bookingId: b.id });
  if (detourLayout) {
    await sc.step("detour controls in the selected language and theme", async () => {
      const offset = await wireFrom();
      await verifyPwaDetourLayout(sc, {
        page, profiles: detourProfiles, bookingId: b.id, driver: pair === "A", textByLanguage: detourLayoutLabels,
      });
      await verifyAndroidDetourLayout(sc, {
        selectedProfiles: detourProfiles, driver: pair === "B", bookingId: b.id, userId: userIdOf(passAcc),
        textByLanguage: detourLayoutLabels,
        reopen: () => AF.openMyBooking({ route, status: "Подтверждена", action: /^Открыть поездку$/, cardText: `${PRICE} ₽` }),
      });
      const writes = (await wireSince(offset)).filter(event => event.method === "POST" &&
        (event.path === `/bookings/${b.id}/meeting-point` || event.path === `/rides/${ride.id}/close-detour-requests`));
      sc.check(writes.length === 0, "inspecting the localized detour controls submits neither command");
    });
  }
  if (detourConsent) {
    await agreePickupDetour(sc, {
      pair, page, booking: b, pickup, passenger: passAcc.firstName, closeIntake: closeDetourIntake, rideId: ride.id,
    });
  }
  if (detourFallback) await tryAgreedFallback(sc, {
    pair, page, bookingId: b.id, pickup, profiles: fallbackProfiles,
    userId: pair === "A" ? userIdOf(passAcc) : undefined,
  });

  // 6. Chat both ways
  await sc.step("chat: passenger → driver → passenger", async () => {
    if (pair === "A") {
      await A.tapText("Написать");
      await AF.chatSend(MSG1);
      await P.chatOpenFromInbox(page, { name: passAcc.firstName, text: MSG1 });
      await P.chatSee(page, MSG1);
      const header = await page.locator("body").innerText();
      sc.check(header.split("\n").slice(0, 6).some((l) => l.trim() === passAcc.firstName), "PWA driver chat header names the passenger (parity with Android)");
      await P.chatSend(page, MSG2);
      await AF.chatSee(MSG2);
      A.screencap("android-chat");
      await P.shot(page, `pwa-chat.png`);
    } else {
      await P.tripButton(page, "Написать");
      await P.chatSend(page, MSG1);
      await AF.chatOpenFromInbox({ name: passAcc.firstName, text: MSG1 });
      await AF.chatSee(MSG1);
      await AF.chatSend(MSG2);
      await P.chatSee(page, MSG2);
      A.screencap("android-chat");
      await P.shot(page, `pwa-chat.png`);
    }
  });
  const msgs = q("SELECT sender_id, text FROM message WHERE booking_id = ? ORDER BY id", b.id);
  sc.check(msgs.length === 2 && msgs[0].text === MSG1 && msgs[1].text === MSG2, "exactly two chat messages stored in order", { count: msgs.length });

  // 7. Boarding marked by the driver
  const verifyDriverStage = driverRecovery === "driver-before-write" ? driverStageAfterInterruptedSend : driverStageAfterLostReply;
  const driverStage = (target, submit) => verifyDriverStage(sc, {
    android: pair === "B", page, passenger: passAcc.firstName, bookingId: b.id, rideId: ride.id, target, submit,
  });
  await sc.step("driver marks boarded", async () => {
    if (driverRecovery) {
      await driverStage("onboard", async () => {
        if (pair === "B") return AF.driverBoard({ passenger: passAcc.firstName });
        await P.openDriverCabinet(page);
        await P.driverRow(page, passAcc.firstName).getByRole("button", { name: "Сел", exact: true }).click();
      });
    } else if (pair === "A") await P.driverBoard(page, { passenger: passAcc.firstName });
    else await AF.driverBoard({ passenger: passAcc.firstName, cardScoped: detourConsent });
  });
  b = booking(ride.id, pid);
  sc.check(b.status === "onboard" && !!b.onboard_at, "booking onboard in DB", { status: b.status });

  if (decision === "decision-correct-boarding") {
    return correctBoarding(sc, { pair, page, ride, booking: b, passenger: passAcc.firstName, route, cardText: `${PRICE} ₽` });
  }

  if (passportStages[probe] === "onboard") {
    await AF.openMyBooking({ route, status: "В пути", cardText: `${PRICE} ₽` });
    await A.waitFor(/В пути|Водитель отметил посадку/);
    return verifyColdPassport(b, route);
  }

  // 8. Restart both clients: Android process death, PWA reload; stage preserved
  await sc.step("restart both clients, stage preserved", async () => {
    const before = A.pid();
    A.forceStop();
    await sleep(1000);
    A.launch();
    await sleep(3000);
    const after = A.pid();
    sc.check(before && after && before !== after, "Android process really restarted", { before, after });
    if (pair === "A") {
      await AF.openMyBooking({ route, status: "В пути", cardText: `${PRICE} ₽` });
      A.screencap("android-after-restart");
      await page.reload(); await sleep(2500);
      await P.openDriverCabinet(page);
      await P.driverRow(page, passAcc.firstName).filter({ hasText: "Пассажир в машине" }).first().waitFor({ timeout: 20000 });
    } else {
      await AF.openDriverCabinet();
      await A.scrollTo(/Пассажир в машине|В пути/);
      A.screencap("android-after-restart");
      await page.reload(); await sleep(2500);
      await P.openMyTrip(page, { route, cardText: `${PRICE} ₽` });
      await page.getByText(/В пути|Едем|Ты в машине|Водитель отметил посадку/).first().waitFor({ timeout: 20000 });
      await P.shot(page, "pwa-passenger-after-reload.png");
    }
  });

  if (passportStages[probe] === "online-restart") {
    await sc.step("the online restart saves the boarding code", async () => {
      await A.waitFor(/В пути|Водитель отметил посадку/);
      const warning = "Код не сохранён на телефоне";
      const initialWarning = await A.has(warning);
      await sleep(8000);
      await A.swipeDown(0.4);
      const finalWarning = await A.has(warning);
      A.screencap("android-passport-online-restart");
      sc.check(!initialWarning && !finalWarning, "the online restart displays no passport save warning");
    });
    return verifyColdPassport(b, route);
  }

  if (detourConsent && !detourFallback) await fulfillPickupDetour(sc, { pair, page, booking: b });

  // 9. Completion
  await sc.step("driver completes the trip", async () => {
    const complete = async () => {
      if (pair === "B") return AF.driverComplete({ passenger: passAcc.firstName, cardScoped: detourConsent });
      await P.driverOpenTrip(page, { passenger: passAcc.firstName });
      await P.tripButton(page, "Завершить поездку");
    };
    if (driverRecovery) await driverStage("done", complete);
    else await complete();
  });
  b = booking(ride.id, pid);
  sc.check(b.status === "done" && !!b.done_at, "booking done in DB", { status: b.status });

  if (meetingPrivacy) {
    await sc.step("the driver loses the exact notes when the booking is complete", () => meetingBoundary(b));
  }

  // 10-11. Two ratings and both receipts
  await sc.step("passenger rates driver and opens receipt", async () => {
    if (pair === "A") {
      const seen = await AF.passengerRateAndReceipt({ stars: 5, route, cardText: `${PRICE} ₽`, expect: [section, `${PRICE} ₽`, driverAcc.firstName] });
      sc.check(true, "Android receipt shows segment, price and driver", { lines: seen.length });
    }
    else {
      const receipt = await P.passengerRateAndReceipt(page, { stars: 5, bookingId: b.id });
      if (viaRequest || detourConsent) sc.check(receipt.replace(/\s+/g, " ").includes(`${PRICE} ₽`), "PWA passenger receipt preserves the agreed price");
    }
  });
  await sc.step("driver rates passenger and opens receipt", async () => {
    if (pair === "A") {
      await P.driverRatePassenger(page, { bookingId: b.id, stars: 4 });
      const receipt = await P.driverReceipt(page, { bookingId: b.id });
      if (viaRequest || detourConsent) sc.check(receipt.replace(/\s+/g, " ").includes(`${PRICE} ₽`), "PWA driver receipt preserves the agreed price");
    } else {
      const receipt = await AF.driverRateAndReceipt({ passenger: passAcc.firstName, stars: 4, cardScoped: detourConsent });
      if (viaRequest || detourConsent) sc.check(receipt.some((line) => line.replace(/\s+/g, " ").includes(`${PRICE} ₽`)), "Android driver receipt preserves the agreed price");
    }
  });
  const ratings = q("SELECT rater_id, ratee_id, stars FROM rating WHERE booking_id = ? ORDER BY id", b.id);
  sc.check(ratings.length === 2 && ratings.some((r) => r.stars === 5 && r.ratee_id === userIdOf(driverAcc)) && ratings.some((r) => r.stars === 4 && r.ratee_id === pid),
    "two ratings stored: passenger→driver 5, driver→passenger 4", { ratings: ratings.map((r) => r.stars) });

  if (accountPrivacy) {
    const driverId = userIdOf(driverAcc);
    return checkReceiptAccountSwitch(sc, {
      page, booking: b, section, price: PRICE,
      androidOwner: pair === "A" ? pid : driverId,
      participantIds: [pid, driverId],
    });
  }

  if (contactWindow) {
    const input = { page, booking: b, passenger: passAcc.firstName, route, section, android: pair === "B" };
    await sc.step("the completed driver receipt hides the passenger segment after the contact window expires", () =>
      checkDriverReceiptWindow(sc, input));
    return sc.step("the open driver cabinet hides the passenger segment at contact expiry", () =>
      checkDriverCabinetWindow(sc, input));
  }

  // 12. History on both sides
  await sc.step("history on both sides", async () => {
    if (pair === "A") { await AF.passengerHistory({ route }); await P.driverArchive(page, { route }); }
    else { await AF.driverArchive({ route }); await P.passengerHistory(page, { route }); }
  });
  if (tripLayout) await layoutPhase("completed", { bookingId: b.id });
  const rideAfter = q1("SELECT seats_left, status FROM ride WHERE id = ?", ride.id);
  const others = q("SELECT COUNT(*) n FROM booking WHERE ride_id = ?", ride.id)[0].n;
  sc.check(others === 1, "no extra bookings on the ride", { bookings: others });
  if (requestBaseline) verifyRequestTripCounts(sc, requestBaseline, "completion");
  sc.facts.ride_after = rideAfter;
}, async () => { if (pwa) await pwa.ctx.close(); });
