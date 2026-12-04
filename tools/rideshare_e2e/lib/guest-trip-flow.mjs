import * as P from "./pwa-flows.mjs";
import { openProfile } from "./pwa.mjs";
import { A, AF, q1, sleep, wireFrom, wireSince } from "./stand.mjs";

const contact = "Близкий пилота";
const syntheticPhone = "+79990301222";
const shareLabel = "Поделиться поездкой с близким";
const linkPattern = /^http:\/\/127\.0\.0\.1:8000\/t\/[\w-]+$/;

async function androidTripShare({ route, cardText }) {
  const openSheet = async () => {
    await AF.openMyBooking({ route, status: "Подтверждена", action: /^Открыть поездку$/, cardText });
    await A.scrollTap(shareLabel, { swipeFrom: 0.62 });
  };
  await openSheet();
  await A.tapEnabledText("Добавить близкого");
  await A.tapEnabledText("Добавить контакт");
  await A.waitFor("Новый контакт");
  await A.tapText("Имя");
  A.typeText(contact);
  await A.tapText("Телефон");
  A.typeText(syntheticPhone);
  A.back();
  await A.tapEnabledText("Добавить");
  await A.waitFor(contact);
  await openSheet();
  await A.tapEnabledText(contact);
  // Read only the rendered link. Never log its text, including on timeout.
  const timeout = Date.now() + 15000;
  while (Date.now() < timeout) {
    const rendered = A.find(A.dump(), linkPattern, { clickableAncestor: false });
    if (rendered) return new URL(rendered.text);
    await sleep(300);
  }
  throw new Error("Android did not display the synthetic guest link");
}

async function pwaTripShare({ page, route, cardText }) {
  await page.goto(P.PWA + "/trusted");
  await page.getByRole("textbox", { name: "Имя", exact: true }).fill(contact);
  await page.getByRole("textbox", { name: "Телефон", exact: true }).fill(syntheticPhone);
  await page.getByRole("button", { name: "Добавить", exact: true }).click();
  await page.getByText(contact, { exact: true }).waitFor({ timeout: 15000 });
  await P.openMyTrip(page, { route, cardText });
  await page.getByRole("button", { name: shareLabel, exact: true }).click();
  await page.getByRole("button", { name: contact, exact: true }).click();
  const rendered = page.locator(".share-link__url");
  await rendered.waitFor({ timeout: 15000 });
  return new URL((await rendered.innerText()).trim());
}

function guestUpdate(response, link, code) {
  return response.request().method() === "GET" && response.url() === link.href + "/state.json" &&
    response.status() === code;
}

async function proveNoRoute(guest, selector) {
  await guest.locator(selector).waitFor({ state: "visible", timeout: 20000 });
  const route = (await guest.locator("#route").textContent()).trim();
  return !route && !(await guest.locator("#map").isVisible());
}

export async function verifyGuestLink(sc, { pair, page, route, cardText, booking, complete, finish }) {
  const android = pair === "A";
  const expectedClient = android ? "android" : "browser";
  const trip = { route, cardText, page };
  const offset = await wireFrom();
  const link = android ? await androidTripShare(trip) : await pwaTripShare(trip);
  sc.check(linkPattern.test(link.href), "passenger created a link on the isolated test server");
  const shareRoute = "/bookings/" + booking.id + "/share";
  const first = (await wireSince(offset)).filter(row => row.method === "POST" && row.path === shareRoute);
  sc.check(first.length === 1 && first[0].status === 200 && first[0].client === expectedClient,
    "exactly one link was created by the passenger's app");

  const viewer = await openProfile("pilot-guest-" + pair, { fresh: true });
  const guest = viewer.page;
  try {
    const [state, openedPage] = await Promise.all([
      guest.waitForResponse(response => guestUpdate(response, link, 200)),
      guest.goto(link.href),
    ]);
    const data = await state.json();
    const header = await state.request().allHeaders();
    sc.check(openedPage.status() === 200 && /no-store/i.test(state.headers()["cache-control"]) &&
      !header.authorization && data.status === "wait" && data.car == null &&
      !Object.keys(data).some(key => /phone|contact|meeting/i.test(key)),
      "the guest opens the link without signing in and sees no phone, meeting point or live car before departure");
    await guest.waitForFunction(expected => document.querySelector("#route")?.textContent === expected, route);

    if (complete) {
      await finish();
      const stored = q1("SELECT status FROM booking WHERE id = ?", booking.id);
      sc.check(stored.status === "done" && await proveNoRoute(guest, "#done"),
        "completing the original booking clears the already open guest map");
      const final = await guest.request.get(link.href + "/state.json");
      const terminal = await final.json();
      sc.check(final.ok() && terminal.status === "finished" && terminal.outcome === "done" &&
        terminal.car === null && !Object.hasOwn(terminal, "from") && !Object.hasOwn(terminal, "to") &&
        /no-store/i.test(final.headers()["cache-control"]),
        "the final guest response omits the route and live location and cannot be cached");
      const fresh = await guest.reload();
      sc.check(fresh?.ok() && await proveNoRoute(guest, "#done"), "a guest reload still only shows completion");
    } else {
      const revoked = guest.waitForResponse(response => guestUpdate(response, link, 404), { timeout: 22000 });
      const action = android
        ? A.tapEnabledText("Отозвать")
        : page.getByRole("button", { name: "Отозвать доступ", exact: true }).click();
      const [, denial] = await Promise.all([action, revoked]);
      const writes = (await wireSince(offset)).filter(row =>
        row.method === "DELETE" && row.path.startsWith(shareRoute + "/"));
      sc.check(denial.status() === 404 && writes.length === 1 && writes[0].status === 200 &&
        writes[0].client === expectedClient && await proveNoRoute(guest, "#err"),
        "one passenger revocation clears the already open guest map");
      const fresh = await guest.reload();
      sc.check(fresh?.status() === 404, "the revoked link stays unavailable after reload");
    }
  } catch (error) {
    throw new Error(String(error?.message ?? error).replace(/\/t\/[\w-]+/g, "/t/<redacted>"));
  } finally {
    await viewer.ctx.close();
  }
}
