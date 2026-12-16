import assert from "node:assert/strict";
import { all, bundleComponent, button, langMock, mount, text } from "./shallow-harness.mjs";

const owner = { generation: "fixture-session", userId: 7 };
const ride = { id: 81, direct_booking_policy_v52: true };
const path = "/rides/81/detour/departure-preparation";
const departPath = "/rides/81/depart";
const labels = {
  ru: ["Отметить выезд", "Подготовить ранний выезд", "Ждём выбор пассажиров", "Проверить ещё раз", "Подтвердить выезд"],
  ba: ["Юлға сығыуҙы билдәләү", "Иртә юлға сығыуҙы әҙерләргә",
    "Килешелгән өҫтәмә инеү буйынса юлсыларҙың һайлауын көтәбеҙ", "Тағы бер тикшерергә", "Юлға сығыуҙы раҫлау"],
};

class ApiError extends Error {
  constructor(status, code = "") {
    super(code);
    this.status = status;
    this.code = code;
  }
}

for (const [lang, [open, prepare, waiting, refresh, confirm]] of Object.entries(labels)) {
  let recorded = 0;
  let accountCurrent = true;
  let state = "clear";
  let getReady;
  let lostResponse = true;
  const sent = [];
  globalThis.__departure = {
    ApiError,
    isCurrent(session) { return accountCurrent && session === owner; },
    async send(url, session, options) {
      assert.equal(session, owner);
      assert.ok(options.signal instanceof AbortSignal);
      sent.push([options.method, url]);
      if (options.method === "POST") {
        assert.equal(options.oneShot, true);
        assert.equal(options.body, undefined);
      }
      if (url === departPath) {
        if (state === "preparation_required") throw new ApiError(409, "detour_departure_preparation_required");
        return {};
      }
      if (options.method === "GET" && getReady) await getReady;
      if (state === "off") throw new ApiError(404, "detour_departure_preparation_off");
      if (state === "legacy") throw new ApiError(404);
      if (options.method === "POST") {
        state = "passenger_choice_pending";
        if (lostResponse) {
          lostResponse = false;
          throw new ApiError(0);
        }
      }
      return { state, preparation_id: state === "passenger_choice_pending" || state === "ready" ? 1 : null,
        pending_bookings: state === "passenger_choice_pending" ? 1 : 0 };
    },
  };
  const Driver = await bundleComponent("src/components/RideDepartureAction.tsx", {
    real: ["/detourDeparturePreparation"],
    mocks: {
      "/i18n/lang": langMock(lang),
      "/client": `const fixture=globalThis.__departure;
        export const ApiError=fixture.ApiError;
        export const isAccountSession=fixture.isCurrent;
        export const apiCommand=fixture.send;`,
      "/api/rides": `export const recordRideDeparture=(id,owner,signal)=>
        globalThis.__departure.send("/rides/"+id+"/depart",owner,{method:"POST",oneShot:true,signal});`,
    },
  });
  function mountDriver() {
    return mount(Driver, { owner, ride, onRecorded() { recorded++; } });
  }
  async function click(h, label) {
    const node = button(h.tree ?? h.render(), label);
    assert.ok(node, text(h.tree));
    assert.equal(node.props.disabled === true, false);
    node.props.onClick();
    await h.settle();
  }

  const h = mountDriver();
  await click(h, open);
  assert.deepEqual(sent, [["GET", path]]);
  state = "preparation_required";
  await click(h, confirm);
  assert.deepEqual(sent.slice(1), [["POST", departPath], ["GET", path]]);
  assert.equal(recorded, 0);
  assert.equal(button(h.tree, confirm), undefined);
  await click(h, prepare);
  assert.deepEqual(sent.slice(3), [["POST", path], ["GET", path]]);
  assert.ok(text(h.tree).includes(waiting));
  assert.equal(button(h.tree, confirm), undefined);
  assert.equal(recorded, 0);
  state = "ready";
  await click(h, refresh);
  assert.equal(recorded, 0);
  assert.deepEqual(sent.slice(5), [["GET", path]]);
  await click(h, confirm);
  assert.equal(recorded, 1);
  assert.deepEqual(sent.slice(6), [["POST", departPath]]);
  h.unmount();
  console.log(`PASS ${lang}: stale ready status, uncertain preparation, waiting and separate departure`);

  for (const compatible of ["off", "legacy", "scheduled", "clear"]) {
    state = compatible;
    const h = mountDriver();
    const before = sent.length;
    await click(h, open);
    assert.equal(button(h.tree, prepare), undefined);
    await click(h, confirm);
    assert.deepEqual(sent.slice(before), [["GET", path], ["POST", departPath]]);
    h.unmount();
  }
  console.log(`PASS ${lang}: OFF, old server, scheduled cutoff and no shortfall preserve the ordinary confirmation`);

  state = "preparation_required";
  const stale = mountDriver();
  let unblock;
  getReady = new Promise(resolve => { unblock = resolve; });
  const before = sent.length;
  button(stale.render(), open).props.onClick();
  accountCurrent = false;
  unblock();
  await stale.settle();
  assert.equal(all(stale.render()).length, 0);
  assert.deepEqual(sent.slice(before), [["GET", path]]);
  stale.unmount();
  console.log(`PASS ${lang}: account change during the private read cannot reopen an action`);
}
