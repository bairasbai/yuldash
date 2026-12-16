import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const t = checker();
const h = globalThis.__returnTripPlan = {};
const client = `const h=globalThis.__returnTripPlan;
  export class ApiError extends Error { constructor(status,message) { super(message); this.status=status; } }
  export const getSessionGeneration=()=>h.generation;
  export const apiPost=(path,body,opts)=>{h.calls.push({path,body,opts});return h.reply()};`;
const fit = {
  ride_id: 42, booking_id: null, pickup_stop: "Кусеево", dropoff_stop: "Мукасово",
  pickup_from_start: true, dropoff_at_end: false,
  pickup_at: "2030-05-10T12:15:00Z", scheduled_dropoff_at: "2030-05-10T12:45:00Z", timing: "fits",
};
const none = { status: "no_offer", partial: false, trip: null };
const input = {
  from: "Сибай", to: "Кусеево", day: "2030-05-10", seats: 2,
  generation: "first", authenticated: false, conditions: ["child"], verifiedOnly: true,
};
const defaultReply = async () => ({ status: "available", partial: false, trip: fit });

function reset() {
  h.generation = input.generation;
  h.calls = [];
  h.reply = defaultReply;
}

function field(page, type, index = 0) {
  return ofType(page.tree, "input").filter(n => n.props.type === type)[index];
}
function fill(page, type, index, value) {
  field(page, type, index).props.onChange({ target: { value } });
}
function submit(page) {
  return ofType(page.tree, "form")[0].props.onSubmit({ preventDefault() {} });
}
function result(page) {
  const node = all(page.tree).find(n => typeof n.type === "function" && n.props.plan);
  return node ? node.type(node.props) : undefined;
}

for (const lang of ["ru", "ba"]) {
  const component = await bundleComponent("src/components/ReturnTripPlan.tsx", {
    real: ["/api/returnTripPlan", "/utils/serverTime"],
    mocks: {
      "/api/client": client, "./client": client,
      "/i18n/lang": langMock(lang),
      "react-router-dom": "export const Link = 'Link';",
    },
  });
  const label = lang === "ru" ? {
    open: "Нужна поездка обратно", noOffer: "Подходящих рейсов пока нет", pending: "Бронь ждёт ответа",
    confirmed: "Обратная бронь подтверждена", uncertain: "Не можем подтвердить, что получится вернуться вовремя.",
    late: "По расписанию позже твоего срока.", error: "Не удалось проверить обратный рейс.",
  } : {
    open: "Кире яҡҡа сәфәр кәрәк", noOffer: "Әлегә яраҡлы рейстар юҡ", pending: "Бронь яуап көтә",
    confirmed: "Кире юлға бронь раҫланған", uncertain: "Ваҡытында ҡайтып етеүҙе раҫлай алмайбыҙ.",
    late: "Расписание буйынса һинең срогыңдан һуңыраҡ.", error: "Кире рейсты тикшереп булманы.",
  };

  async function open(props = input) {
    const page = mount(component, props);
    await page.settle();
    button(page.tree, label.open).props.onClick();
    await page.settle();
    assert.equal(field(page, "date").props.value, props.day);
    assert.equal(h.calls.length, 0);
    fill(page, "time", 0, "17:00");
    fill(page, "time", 1, "19:00");
    await page.settle();
    return page;
  }

  await t.test(`${lang}: reverses the route, preserves search filters and sends only explicitly entered alternative stops`, async () => {
    reset();
    const page = await open();
    try {
      ofType(page.tree, "CityField")[1].props.onChange("Мукасово");
      await page.settle();
      await submit(page);
      await page.settle();
      const [request] = h.calls;
      assert.deepEqual(request.body, {
        from_city: "Кусеево", to_city: "Сибай", date: input.day, earliest_time: "17:00", deadline: "19:00",
        pickup_stops: [], dropoff_stops: ["Мукасово"], seats: 2, verified_only: true, conditions: ["child"],
      });
      assert.equal(request.path, "/rides/return-plan");
      assert.equal(request.opts.auth, false);
      const view = result(page);
      assert.match(text(view), /17:15[\s\S]*17:45/);
      assert.deepEqual(ofType(view, "Link")[0].props.state.rideMatch, {
        owner: input.generation, rideId: 42, exactSegment: true, matched_stop: "Кусеево",
        matched_from_start: true, matched_dropoff_stop: "Мукасово", matched_to_end: false,
      });
      assert.equal(ofType(view, "Link")[0].props.to, "/rides/42");
    } finally { page.unmount(); }
  });

  await t.test(`${lang}: pending remains pending and a booked trip warns if its arrival is unknown or too late`, async () => {
    reset();
    const page = await open({ ...input, authenticated: true });
    try {
      h.reply = async () => ({ status: "pending", partial: true,
        trip: { ...fit, booking_id: 7, scheduled_dropoff_at: null, timing: "unknown" } });
      await submit(page);
      await page.settle();
      assert.equal(h.calls[0].opts.auth, true);
      assert(text(result(page)).includes(label.pending));
      assert(text(result(page)).includes(label.uncertain));
      assert.equal(ofType(result(page), "Link")[0].props.to, "/booking/7");
      h.reply = async () => ({ status: "confirmed", partial: true,
        trip: { ...fit, booking_id: 7, scheduled_dropoff_at: "2030-05-10T15:00:00Z", timing: "late" } });
      await submit(page);
      await page.settle();
      assert(text(result(page)).includes(label.confirmed));
      assert(text(result(page)).includes(label.late));
      assert.equal(ofType(result(page), "Link")[0].props.to, "/trip/7");
    } finally { page.unmount(); }
  });

  await t.test(`${lang}: after a network error the same input is sent on retry; an empty result has a support link`, async () => {
    reset();
    const page = await open();
    try {
      h.reply = async () => { throw new Error("offline"); };
      await submit(page);
      await page.settle();
      assert(text(page.tree).includes(label.error));
      assert.equal(field(page, "time", 1).props.value, "19:00");
      h.reply = async () => none;
      await submit(page);
      await page.settle();
      assert.deepEqual(h.calls[0].body, h.calls[1].body);
      assert(text(result(page)).includes(label.noOffer));
      assert.equal(ofType(result(page), "Link")[0].props.to, "/support");
    } finally { page.unmount(); }
  });

  await t.test(`${lang}: rejects a private booking in a guest response`, async () => {
    reset();
    const page = await open();
    try {
      h.reply = async () => ({ status: "confirmed", partial: false, trip: { ...fit, booking_id: 7 } });
      await submit(page);
      await page.settle();
      assert(text(page.tree).includes(label.error));
      assert.equal(result(page), undefined);
    } finally { page.unmount(); }
  });

  await t.test(`${lang}: late responses after editing or changing the account never appear`, async () => {
    reset();
    const page = await open();
    try {
      let finish;
      h.reply = () => new Promise(resolve => { finish = resolve; });
      const inFlight = submit(page);
      await page.settle();
      const firstSignal = h.calls[0].opts.signal;
      fill(page, "time", 1, "20:00");
      await page.settle();
      assert.equal(firstSignal.aborted, true);
      finish(await defaultReply());
      await inFlight;
      await page.settle();
      assert.equal(result(page), undefined);
      const nextFlight = submit(page);
      await page.settle();
      h.generation = "second";
      finish(await defaultReply());
      await nextFlight;
      page.render();
      assert.equal(page.tree, null);
    } finally { page.unmount(); }
  });
}

await t.test("an edited return route cannot silently substitute a new start", async () => {
  const preserve = await bundleComponent("src/utils/pickupStops.ts", { exportName: "preserveRideMatch" });
  const stale = await bundleComponent("src/utils/pickupStops.ts", { exportName: "staleExactRideMatch" });
  const ride = { id: fit.ride_id, from_city: fit.pickup_stop, to_city: "Сибай", waypoints: fit.dropoff_stop };
  const state = { rideMatch: {
    owner: "first", rideId: ride.id, exactSegment: true, matched_stop: ride.from_city, matched_from_start: true,
    matched_dropoff_stop: fit.dropoff_stop, matched_to_end: false,
  } };
  assert.equal(stale(ride, state, "first"), false);
  assert.equal(preserve(ride, state, "first").matched_from_start, true);
  const changed = { ...ride, from_city: "Баймак", waypoints: `${fit.pickup_stop} | ${fit.dropoff_stop}` };
  assert.equal(stale(changed, state, "first"), true);
  assert.equal(preserve(changed, state, "first").matched_stop, null);
  assert.equal(stale(changed, state, "second"), false);
  assert.equal(preserve(changed, state, "second"), changed);
});

t.done();
