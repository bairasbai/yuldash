import * as P from "./pwa-flows.mjs";
import { A, AF, sleep, wireFrom, wireSince } from "./stand.mjs";

const noteLabel = "Пояснение: ворота, подъезд, что рядом";
const hiddenPrompt = "Место указано — откроется после подтверждения";
const closedPrompt = "Место было указано";
const locations = ["Где тебя забрать?", "Где тебя высадить?"];

export async function enterAndroidMeetingNotes(notes) {
  for (const [index, label] of locations.entries()) {
    await A.scrollTap(label);
    await A.scrollTo(noteLabel);
    const fields = A.dump().filter(node => node.class === "android.widget.EditText");
    if (fields.length !== 1) throw new Error("The meeting sheet must expose one editable note");
    // SET_TEXT can write the visible note without opening the keyboard or dismissing the sheet with Back.
    A.typeText(notes[index], 0);
    await A.waitFor(notes[index]);
    await A.scrollTap(/^Готово$/, { bottom: 0.96 });
    await A.scrollTo(notes[index]);
  }
}

export async function enterPwaMeetingNotes(page, notes) {
  for (const [index, label] of locations.entries()) {
    const button = page.getByRole("button", { name: AF.containsRe(label) });
    const picker = button.locator("..");
    await button.click();
    await picker.getByRole("textbox", { name: noteLabel, exact: true }).fill(notes[index]);
    await picker.getByRole("button", { name: "Готово", exact: true }).click();
    await button.getByText(notes[index], { exact: true }).waitFor({ state: "visible" });
  }
}

async function inspectAndroidCabinet(sc, { booking, passenger, passengerPhone, notes }) {
  const open = booking.status === "confirmed";
  await AF.goHome();
  const offset = await wireFrom();
  await AF.openDriverCabinet();
  if (open) {
    await A.scrollTo(notes[0]);
    await A.scrollTo("Высадить: " + notes[1]);
  } else {
    const prompt = booking.status === "pending" ? hiddenPrompt : closedPrompt;
    await A.scrollTo(prompt);
    // The same driver's only matching booking has acknowledged that both notes exist.
    const seen = await AF.screenTexts(3);
    sc.check(notes.every(note => !seen.some(text => text.includes(note))),
      "the Android driver cabinet displays the booking without its exact meeting notes", { status: booking.status });
  }
  sc.check((await wireSince(offset)).some(row => row.client === "android" && row.method === "GET" &&
    row.path === "/driver/bookings" && row.status === 200),
    "the Android cabinet loads the booking with the current rights", { status: booking.status });
  if (open) {
    await AF.driverCardAction({ passenger, action: /^Открыть поездку$/ });
    await A.waitFor("Моя поездка");
    await A.scrollTo("Позвонить");
    await A.tapEnabledText("Позвонить");
    try {
      const digits = passengerPhone.replace(/\D/g, "");
      const deadline = Date.now() + 15000;
      let correctNumber = false;
      while (Date.now() < deadline && !correctNumber) {
        if (/com\.(google\.)?android\.dialer/.test(AF.topActivity())) {
          correctNumber = A.dump().some(node => node.text?.replace(/\D/g, "") === digits);
        }
        if (!correctNumber) await sleep(300);
      }
      sc.check(correctNumber, "the Android dialer displays the confirmed passenger's number");
    } finally {
      for (let attempt = 0; attempt < 3 && !/com\.yuldash\.app/.test(AF.topActivity()); attempt++) A.back();
      await AF.ensureApp();
    }
  }
}

async function inspectPwaCabinet(sc, { page, booking, passenger, passengerPhone, notes }) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.request().method() === "GET" && new URL(r.url()).pathname === "/driver/bookings"),
    P.openDriverCabinet(page),
  ]);
  const rows = await response.json();
  const row = Array.isArray(rows) && rows.find(item => item.booking_id === booking.id);
  sc.check(response.ok() && row?.status === booking.status && row.meeting_point_set === true,
    "the PWA cabinet reads the expected booking and knows meeting details were provided",
    { status: booking.status });
  if (booking.status === "confirmed") {
    sc.check(row.meet_note === notes[0] && row.alight_note === notes[1],
      "the confirmed PWA booking receives both original meeting notes");
    await page.getByText(notes[0], { exact: true }).waitFor({ state: "visible" });
    await page.getByText("Высадить: " + notes[1], { exact: true }).waitFor({ state: "visible" });
    await P.driverOpenTrip(page, { passenger });
    const number = page.locator(`a[href="tel:${passengerPhone}"]`);
    await number.waitFor({ state: "visible" });
    sc.check(await number.count() === 1, "the PWA driver trip exposes the confirmed passenger’s number");
  } else {
    const prompt = booking.status === "pending" ? hiddenPrompt : closedPrompt;
    await page.getByText(prompt, { exact: true }).waitFor({ state: "visible" });
    sc.check(!row.meet_note && !row.alight_note &&
      (await Promise.all(notes.map(note => page.getByText(AF.containsRe(note)).count()))).every(count => count === 0),
      "neither exact meeting note is returned or shown in the PWA driver cabinet", { status: booking.status });
  }
}

export async function verifyMeetingContactBoundary(sc, { pair, page, passenger, passengerPhone, booking, notes }) {
  if (booking.status === "pending") {
    sc.check(booking.meet_note === notes[0] && booking.alight_note === notes[1],
      "the real passenger form persists both distinct notes on this booking");
    if (pair === "A") {
      await A.scrollTo(/^Телефон откроется после подтверждения/);
      sc.check(!A.find(A.dump(), "Позвонить"), "the pending Android passenger cannot call the driver");
    } else {
      await page.locator(".auth__note").filter({
        hasText: "Телефон и точное место встречи откроются, как только водитель подтвердит поездку.",
      }).waitFor({ state: "visible" });
      sc.check(!(await page.locator('a[href^="tel:"]').count()), "the pending PWA passenger cannot call the driver");
    }
  }
  const input = { page, booking, passenger, passengerPhone, notes };
  return pair === "A" ? inspectPwaCabinet(sc, input) : inspectAndroidCabinet(sc, input);
}
