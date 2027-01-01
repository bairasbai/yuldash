// Booking composition uses real IndexedDB and command hashing with a local fetch double.
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";
import { ROOT, all, bundleComponent, langMock, mount, text } from "./shallow-harness.mjs";
import { bookingCommandStub } from "./booking-command-stub.mjs";

const compiled = await build({
  stdin: {
    contents: [
      'export { getSessionGeneration, initializeSessionStorage, setSession } from "./src/api/client";',
      'export * from "./src/api/bookingCommands";',
      'export * from "./src/utils/guestBookingDraft";',
    ].join("\n"),
    resolveDir: ROOT,
    loader: "ts",
  },
  bundle: true,
  write: false,
  platform: "node",
  format: "esm",
  define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: "https://booking-party.test" }) },
});
let moduleNumber = 0;
const importClient = () => import("data:text/javascript;base64," +
  Buffer.from(compiled.outputFiles[0].text + "\n// " + moduleNumber++).toString("base64"));

Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
const user = { id: 7, created_at: "2026-01-01T10:00:00Z" };
const token = "header." + Buffer.from(JSON.stringify({ sub: "7" })).toString("base64url") + ".sig";
const rideId = 42;
const route = ["Акъяр", "Сибай"];
const plain = { ride_id: rideId, seats: 2, pickup_stop: route[0], dropoff_stop: route[1], expected_terms_version: 9 };
const mixed = { ...plain, traveler_count: 1, baggage_seats: 1, large_baggage: true };
const summary = { id: 71, ride_id: rideId, passenger_id: user.id, status: "pending", ...mixed };
const countPath = "/bookings/with-traveler-count/commands/v1";
const assistedCountPath = "/bookings/with-boarding-assistance-and-traveler-count/commands/v1";
const signal = () => new AbortController().signal;
const response = (body, status = 200) => new Response(JSON.stringify(body), { status });

function storage(initial = []) {
  const data = new Map(initial);
  return {
    get length() { return data.size; },
    key: index => [...data.keys()][index] ?? null,
    getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, String(value)),
    removeItem: key => data.delete(key),
  };
}
async function setup(authenticated = true) {
  globalThis.indexedDB = new IDBFactory();
  globalThis.sessionStorage = storage();
  globalThis.localStorage = storage([["yuldash.session", "generation-a"], ...(authenticated
    ? [["yuldash.token", token], ["yuldash.refresh", "synthetic-refresh"]]
    : [])]);
  const api = await importClient();
  await api.initializeSessionStorage();
  return [api, api.bookingCommandOwner(user, "generation-a")];
}
function mockFetch(handler) {
  globalThis.fetch = async (url, options) => {
    const target = new URL(url);
    assert.equal(target.origin, "https://booking-party.test");
    assert.equal(options.headers.Authorization, "Bearer " + token);
    return handler(target.pathname, options);
  };
}

{
  const [api, owner] = await setup();
  const requests = [];
  mockFetch((path, options) => {
    requests.push(path);
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), plain);
    return response(summary);
  });
  await api.createBooking(plain, signal(), owner, undefined, false, undefined, route);
  assert.deepEqual(requests, ["/bookings/commands/v1"]);
  console.log("PASS legacy booking sends no count fields and needs no capability request");
}

for (const unsupported of [{ body: {}, status: 200 }, { body: {}, status: 404 }, { body: {}, status: 405 }]) {
  const [api, owner] = await setup();
  mockFetch((path, options) => {
    assert.equal(path, "/bookings/capabilities");
    assert.equal(options.method, "GET");
    return response(unsupported.body, unsupported.status);
  });
  await assert.rejects(api.createBooking(mixed, signal(), owner), problem =>
    problem.kind === "unsupported" && problem.code === "booking_traveler_count_unavailable");
  assert.equal(await api.readBookingCommand(owner, rideId), undefined);
  console.log("PASS unavailable counts preflight leaves no POST and no stored command", unsupported.status);
}

for (const values of [
  { baggage_seats: 1 },
  { traveler_count: 1, baggage_seats: 1 },
  { traveler_count: 0, baggage_seats: 2, large_baggage: true },
  { traveler_count: "1", baggage_seats: 1, large_baggage: true },
  { traveler_count: 2, baggage_seats: 1, large_baggage: true },
  { traveler_count: 1, baggage_seats: 1, large_baggage: true, traveler_name: "Пассажир" },
]) {
  const [api, owner] = await setup();
  mockFetch(() => assert.fail("Invalid count cannot reach the transport"));
  await assert.rejects(api.createBooking({ ...plain, ...values }, signal(), owner), { kind: "changed" });
  console.log("PASS invalid/direct-for-another composition is rejected before fetch");
}

for (const [body, expectedPath] of [
  [{ ...mixed, pickup_stop: "1-е Туркменево (Баймакский р-н)" }, countPath],
  [{ ...mixed, boarding_assistance: true }, assistedCountPath],
]) {
  const [api, owner] = await setup();
  const posts = [];
  let capabilityReads = 0;
  mockFetch((path, options) => {
    if (path === "/bookings/capabilities") {
      assert.equal(options.method, "GET");
      capabilityReads++;
      return response({ traveler_count: true, boarding_assistance: true });
    }
    assert.equal(path, expectedPath);
    assert.equal(options.method, "POST");
    posts.push({ key: options.headers["Idempotency-Key"], wire: options.body });
    if (posts.length === 1) throw new TypeError("Reply lost after the command");
    if (posts.length === 2) return response({}, 404);
    return response(summary);
  });
  const publishedRoute = [body.pickup_stop, body.dropoff_stop];
  await assert.rejects(api.createBooking(body, signal(), owner, undefined, false, undefined, publishedRoute), { kind: "unknown" });
  const restarted = await importClient();
  await restarted.initializeSessionStorage();
  const pending = await restarted.readBookingCommand(owner, rideId);
  assert.equal(pending.withTravelerCount, true);
  assert.equal(pending.publicSelection.travelerCount, 1);
  assert.equal(pending.publicSelection.baggageSeats, 1);
  const restored = await restarted.restorePublicBookingInput(pending);
  assert.deepEqual(JSON.parse(JSON.stringify(restored)), body);
  assert.equal(await restarted.restorePublicBookingInput({
    ...pending, publicSelection: { ...pending.publicSelection, travelerCount: 2, baggageSeats: 0 },
  }), undefined);
  await assert.rejects(restarted.createBooking(restored, signal(), owner, pending, true), { kind: "unknown" });
  assert.equal((await restarted.readBookingCommand(owner, rideId)).state, "unknown");
  await restarted.createBooking(restored, signal(), owner, pending, true);
  assert.equal(capabilityReads, 1, "exact retries bypass the feature preflight");
  assert.deepEqual(posts, [posts[0], posts[0], posts[0]], "lost reply and older server preserve exact bytes and key");
  assert.equal(await restarted.restorePublicBookingInput(await restarted.readBookingCommand(owner, rideId)), undefined);
  console.log("PASS restart, rolling rollback 404, flag-off retry with the same payload and key", expectedPath);
}

{
  const [api, owner] = await setup();
  mockFetch((path, options) => {
    if (path === "/bookings/capabilities") return response({ traveler_count: true });
    assert.equal(path, countPath);
    const input = JSON.parse(options.body);
    assert.equal(input.traveler_count, 2);
    assert.equal(input.baggage_seats, 0);
    assert.equal(Object.hasOwn(input, "large_baggage"), false);
    throw new TypeError("Reply lost before recording receipt");
  });
  const privateBody = { ...plain, traveler_count: 2, baggage_seats: 0, meeting: { note: "Не сохранять" } };
  await assert.rejects(api.createBooking(privateBody, signal(), owner, undefined, false, undefined, route), { kind: "unknown" });
  const pending = await api.readBookingCommand(owner, rideId);
  assert.equal(pending.withTravelerCount, true);
  assert.equal(pending.publicSelection, undefined);
  assert.equal(await api.restorePublicBookingInput(pending), undefined);
  assert.doesNotMatch(JSON.stringify(pending), /Не сохранять/);
  console.log("PASS zero baggage goes over the counted route and a private meeting note stays out of IndexedDB");
}

{
  const [api] = await setup(false);
  const selection = {
    seats: 2, pickupStop: route[0], dropoffStop: route[1], meeting: null, alighting: null,
    largeBaggage: true, baggageSeats: 1, boardingAssistance: true,
  };
  const guest = api.getSessionGeneration();
  for (const invalid of [{ baggageSeats: 2 }, { baggageSeats: "1" }, { largeBaggage: false }, { forAnother: true }]) {
    assert.equal(api.rememberGuestBookingDraft(rideId, { ...selection, ...invalid }, guest), undefined);
  }
  const nonce = api.rememberGuestBookingDraft(rideId, selection, guest);
  assert.ok(nonce);
  const draft = api.claimGuestBookingDraft(nonce, guest);
  const generation = await api.setSession(token, "synthetic-refresh");
  assert.ok(generation);
  assert.equal(api.publishGuestBookingDraft(draft, generation), nonce);
  assert.deepEqual(api.consumeGuestBookingDraft(nonce, rideId, generation), selection);
  assert.equal(api.consumeGuestBookingDraft(nonce, rideId, generation), null);
  console.log("PASS guest composition and free boarding assistance are restored exactly once after login");
}


{
  const form = globalThis.__bookingPartyForm = { sent: [], deny: true, restraint: false };
  const Sheet = await bundleComponent("src/components/RideSheet.tsx", {
    real: ["/utils/pickupStops", "/featureRules", "/utils/bookingComposition", "/utils/bookingCommandLabels", "/utils/childRestraint", "/useRideBookingMode"],
    mocks: {
      "/i18n/lang": langMock("ru"),
      "/api/client": 'export class ApiError extends Error {}; export const getSessionGeneration = () => "booking-party";',
      "/api/rides": 'export const fetchRide = async () => globalThis.__bookingPartyForm.freshRide;',
      "/useSheetExit": "export const useSheetExit = () => ({ leaving: false, portal: node => node, close() {} });",
      "react-router-dom": "export const useNavigate = () => () => {};",
      "/features": "export const useFeatures = () => ({ rides: true, ready: true }); export const getFeatures = useFeatures;",
      "/AuthProvider": "export const useAuth = () => ({ isAuthed: true });",
      "/OwnBookingsProvider": "export const useOwnBooking = () => null; export const useRefreshOwnBookings = () => () => {};",
      "/utils/format": "export const formatWhen = () => ''; export const priceLabel = String; export const rideshareFareLabel = String; export const payMethodLabel = String; export const pluralRu = (_n,_a,b) => b;",
      "/api/bookingCommands": bookingCommandStub(`export const createBooking = async input => {
        const form = globalThis.__bookingPartyForm;
        form.sent.push(input);
        if (form.deny) {
          const failure = new BookingCommandProblem("unsupported");
          failure.code = "booking_traveler_count_unavailable";
          throw failure;
        }
        return { id: 77, status: "pending" };
      };`, `async () => ({ enabled: globalThis.__bookingPartyForm.restraint, driver: globalThis.__bookingPartyForm.restraint })`),
    },
  });
  const ride = {
    id: 42, driver_id: 8, from_city: route[0], to_city: route[1], waypoints: "",
    seats_left: 3, price: 500, category: "regular", direct_booking_policy_v52: true, traveler_count_available: true,
  };
  const view = mount(Sheet, {
    ride, onClose() {}, initialSeats: 2, initialGuestOptions: { largeBaggage: true, baggageSeats: 1 },
  });
  const choice = () => all(view.tree).find(node => node.type === "BookingCompositionChoice");
  const submit = () => all(view.tree).find(node => node.type === "button" && node.props.className?.includes("sheet__cta"));
  view.render();
  assert.equal(submit().props.disabled, true);
  await view.settle();
  assert.equal(choice().props.baggageSeats, 1);
  assert.ok(text(view.tree).includes("Итого: 1000"));
  assert.equal(submit().props.disabled, false);
  await submit().props.onClick();
  await view.settle();
  assert.deepEqual([form.sent[0].seats, form.sent[0].traveler_count, form.sent[0].baggage_seats], [2, 1, 1]);
  assert.equal(submit().props.disabled, true);
  assert.equal(choice().props.available, false);
  assert.ok(text(view.tree).includes("Указать число людей в этой брони пока нельзя"));
  await submit().props.onClick();
  assert.equal(form.sent.length, 1);
  choice().props.onChange(0);
  await view.settle();
  assert.equal(submit().props.disabled, false);
  assert.equal(choice(), undefined);
  form.deny = false;
  await submit().props.onClick();
  assert.equal(form.sent[1].seats, 2);
  assert.equal(Object.hasOwn(form.sent[1], "traveler_count"), false);
  assert.equal(Object.hasOwn(form.sent[1], "baggage_seats"), false);
  view.unmount();
  form.restraint = true;
  const priorDocument = globalThis.document;
  globalThis.document = { visibilityState: "visible", addEventListener() {}, removeEventListener() {} };
  form.freshRide = { ...ride, terms_version: 4, requires_manual_confirmation: false,
    booking_server_at: "2026-12-26T10:00:00Z", child_restraint_stock: { seats: 1, boosters: 1 } };
  const withRestraint = mount(Sheet, {
    ride: form.freshRide,
    onClose() {}, initialSeats: 2,
  });
  const restraintChoice = () => all(withRestraint.tree).find(node => node.type === "BookingChildRestraintChoice");
  const restraintSubmit = () => all(withRestraint.tree).find(node => node.type === "button" &&
    node.props.className?.includes("sheet__cta"));
  await withRestraint.settle();
  assert.ok(restraintChoice());
  restraintChoice().props.onChange("mixed");
  await withRestraint.settle();
  assert.equal(restraintChoice().props.mode, "mixed");
  assert.equal(restraintSubmit().props.disabled, true);
  const previousRequestCount = form.sent.length;
  await restraintSubmit().props.onClick();
  assert.equal(form.sent.length, previousRequestCount);
  restraintChoice().props.onChange("driver");
  restraintChoice().props.onRequestChange({ seats: 1, boosters: 1 });
  await withRestraint.settle();
  assert.equal(restraintSubmit().props.disabled, false, text(withRestraint.tree));
  await restraintSubmit().props.onClick();
  assert.equal(form.sent.at(-1).expected_booking_mode, "manual");
  assert.deepEqual(form.sent.at(-1).child_restraint_request, { seats: 1, boosters: 1 });
  assert.equal(form.sent.at(-1).expected_price, 500);
  withRestraint.unmount();
  const accompanied = mount(Sheet, { ride: form.freshRide, onClose() {}, initialSeats: 2,
    initialGuestOptions: { minor: true, largeBaggage: true, baggageSeats: 1 } });
  const accompaniedNode = match => all(accompanied.tree).find(match);
  const accompaniedRestraint = () => accompaniedNode(node => node.type === "BookingChildRestraintChoice");
  const accompaniedSubmit = () => accompaniedNode(node => node.props.className === "btn-primary sheet__cta");
  await accompanied.settle();
  accompaniedNode(node => node.props.autoComplete === "name").props.onChange({ target: { value: "Алия" } });
  accompaniedNode(node => node.props.autoComplete === "tel").props.onChange({ target: { value: "+79990000000" } });
  accompaniedNode(node => node.type === "label" && text(node).includes("Взрослый едет вместе с подростком"))
    .props.children[1].props.onChange({ currentTarget: { checked: true } });
  accompaniedRestraint().props.onChange("driver");
  accompaniedRestraint().props.onRequestChange({ seats: 1, boosters: 0 });
  await accompanied.settle();
  assert.equal(accompaniedSubmit().props.disabled, true);
  const beforeAccompanied = form.sent.length;
  await accompaniedSubmit().props.onClick();
  assert.equal(form.sent.length, beforeAccompanied);
  accompaniedNode(node => node.type === "BookingCompositionChoice").props.onChange(0);
  accompaniedRestraint().props.onRequestChange({ seats: 1, boosters: 1 });
  await accompanied.settle();
  assert.equal(accompaniedSubmit().props.disabled, true);
  await accompaniedSubmit().props.onClick();
  assert.equal(form.sent.length, beforeAccompanied);
  accompaniedRestraint().props.onRequestChange({ seats: 1, boosters: 0 });
  await accompanied.settle();
  assert.equal(accompaniedSubmit().props.disabled, false);
  await accompaniedSubmit().props.onClick();
  assert.equal(form.sent.at(-1).minor_accompanied, true);
  assert.equal(form.sent.at(-1).traveler_count, 2);
  assert.deepEqual(form.sent.at(-1).child_restraint_request, { seats: 1, boosters: 0 });
  accompanied.unmount();
  console.log("PASS accompanied minor needs two actual passenger seats and one seat without a child restraint");
  globalThis.document = priorDocument;
  console.log("PASS mixed equipment blocks booking until the group chooses one provider, driver stock requires manual consent");
  delete globalThis.__bookingPartyForm;
  console.log("PASS real booking sheet preserves price, blocks stale capability and resumes only after an explicit change");
}

const component = "src/components/BookingComposition.tsx";
for (const [language, passengers, bags] of [["ru", "Пассажиры", "Места для багажа"], ["ba", "Пассажирҙар", "Багаж өсөн урындар"]]) {
  const options = { mocks: { "/i18n/lang": langMock(language) }, real: ["/bookingComposition"] };
  const Choice = await bundleComponent(component, { ...options, exportName: "BookingCompositionChoice" });
  let choice = null;
  const view = mount(Choice, { seats: 3, baggageSeats: 1, largeBaggage: true, enabled: true, available: true,
    onChange: value => { choice = value; } });
  assert.ok(text(view.render()).includes(passengers + " 2"));
  const control = all(view.tree).find(node => node.type === "select");
  assert.equal(control.props.value, 1);
  assert.deepEqual(all(control).filter(node => node.type === "option").map(node => node.props.value), [0, 1, 2]);
  assert.ok(text(view.tree).includes(bags));
  control.props.onChange({ currentTarget: { value: "2" } });
  assert.equal(choice, 2);
  view.props.available = false;
  assert.deepEqual(all(view.render()).filter(node => node.type === "option").map(node => node.props.value), [0, 1]);
  view.unmount();
  const Summary = await bundleComponent(component, { ...options, exportName: "BookingCompositionSummary" });
  const summaryView = mount(Summary, { seats: 2, travelerCount: 2, baggageSeats: 0 });
  assert.equal(text(summaryView.render()), passengers + " 2 · " + bags + " 0");
  summaryView.props.travelerCount = null;
  assert.equal(summaryView.render(), null);
  summaryView.props.travelerCount = 1;
  assert.equal(summaryView.render(), null);
  summaryView.unmount();
  console.log("PASS choice bounds and private summary respect known/unknown counts", language);
}
