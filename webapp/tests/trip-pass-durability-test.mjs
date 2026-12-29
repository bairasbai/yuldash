import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { IDBFactory } from "fake-indexeddb";

const bundleFor = async (apiBase) => {
  const built = await build({
    stdin: {
      contents: `export * from "./src/api/client"; export * from "./src/api/bookings";
        export * from "./src/api/bookingDecisions"; export * from "./src/utils/bookingCommandStore";
        export * from "./src/utils/offlineTripPass"; export * from "./src/utils/tripPassStore";`,
      resolveDir: fileURLToPath(new URL("../", import.meta.url)), loader: "ts",
    },
    bundle: true, write: false, platform: "node", format: "esm",
    define: { "import.meta.env": JSON.stringify({ VITE_API_BASE: apiBase }) },
  });
  return "data:text/javascript;base64," + Buffer.from(built.outputFiles[0].text).toString("base64");
};
const bundle = await bundleFor("https://trip-storage.test");
let instance = 0;
const fresh = async (source = bundle) => {
  const api = await import(source + "#" + ++instance);
  await api.initializeSessionStorage();
  return api;
};
const token = id => "test." + Buffer.from(JSON.stringify({ sub: String(id) })).toString("base64url") + ".test";
const booking = 42, rideId = 17, owner = { userId: 7, generation: "A" };
const boardA = "2026-10-24T12:00:00.123456Z", boardB = "2026-10-24T12:00:00.123457Z";
const active = { status: "confirmed" };
const boarding = onboard_at => ({ status: "onboard", onboard_at });
const receipt = at => ({ status: "confirmed", boarding_undo_confirmed_id: "undo-receipt", boarding_undo_onboard_at: at });
const snapshot = {
  bookingId: booking, rideId, fromCity: "Уфа", toCity: "Сибай", departAt: "2026-10-24T12:00:00Z",
  driverName: "QA", driverCar: "QA", driverPlate: "QA001", driverPhone: "QA synthetic",
  pickup: "QA point", pickupStop: "Ургаза", dropoffStop: "Бурибай", rideHasStops: true, price: 300, seats: 1, payMethod: "sbp",
};
const liveDetails = {
  booking_id: booking, ride_id: rideId, role: "passenger", status: "confirmed", contact_unlocked: true,
  from_city: snapshot.fromCity, to_city: snapshot.toCity, depart_at: snapshot.departAt,
  driver_name: snapshot.driverName, driver_car: snapshot.driverCar, driver_plate: snapshot.driverPlate,
  driver_phone: snapshot.driverPhone, pickup: snapshot.pickup, price: snapshot.price, seats: snapshot.seats,
};
const defer = () => {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { resolve, promise };
};

function reset() {
  const values = new Map();
  const installSession = (id, generation) => {
    values.set("yuldash.token", token(id));
    values.set("yuldash.refresh", "refresh-" + generation);
    values.set("yuldash.session", generation);
  };
  installSession(7, "A");
  globalThis.localStorage = {
    get length() { return values.size; },
    key: index => [...values.keys()][index] ?? null,
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: key => values.delete(key),
  };
  const factory = new IDBFactory();
  const h = { values, installSession, durability: [], abortNextWrite: false, pause: null, denyRead: false, beforePassWrite: null };
  globalThis.indexedDB = {
    open(name, ...args) {
      const request = factory.open(name, ...args);
      if (name !== "yuldash-trip-passes-v1") return request;
      request.addEventListener("success", () => {
        const db = request.result;
        const start = db.transaction.bind(db);
        db.transaction = (...args) => {
          if (args[0] === "sessions" && h.denyRead) throw new Error("trip storage unavailable");
          if (args[0] === "sessions" && args[1] === "readwrite" && h.beforePassWrite) {
            const beforeWrite = h.beforePassWrite;
            h.beforePassWrite = null;
            beforeWrite();
          }
          const tx = start(...args);
          const mode = args[1];
          if (mode === "readwrite") h.durability.push(args[2]?.durability);
          if (mode === "readwrite" && h.abortNextWrite) {
            h.abortNextWrite = false;
            queueMicrotask(() => tx.abort());
          }
          if (h.pause?.mode === mode) {
            const { gate, completed } = h.pause;
            h.pause = null;
            let handler;
            Object.defineProperty(tx, "oncomplete", {
              get: () => () => { completed.resolve(); void gate.promise.then(handler); },
              set: callback => { handler = callback; },
            });
          }
          return tx;
        };
      });
      return request;
    },
  };
  globalThis.fetch = async () => { throw new Error("Unexpected test request"); };
  return h;
}

async function save(api, who = owner, value = snapshot) {
  const revision = await api.readTripPassRevision(who, value.bookingId);
  await api.observeTripPass(who, value.bookingId, active, revision, value);
  await api.saveTripPassCode(who, value.bookingId, revision, "4931");
}
const state = (api, id = booking) => api.readOfflineTrip(id);
const raw = async api => (await api.readTripRecords(owner, () => true))?.get(booking);
const reply = (body, status = 200) => new Response(JSON.stringify(body), { status });
const signal = () => new AbortController().signal;
const commandOwner = api => api.bookingCommandOwner({ id: 7, created_at: "2026-01-01T10:00:00Z" }, "A");
const termsFor = actor => ({ owner: actor, bookingId: booking, status: "confirmed", consequence: "early", termsKey: "a".repeat(64) });
const closed = state => ({ state, scope: "booking.cancel", ref_id: null, ref_kind: null, current: null });
let count = 0;
async function test(name, run) {
  const h = reset(), api = await fresh();
  await run(api, h);
  console.log("PASS " + name);
  count++;
}

for (const [endpoint, fetchBooking] of [
  ["details", api => api.fetchBookingDetails(booking, signal(), true)],
  ["role", api => api.fetchTripState(booking, signal())],
]) {
  await test("403 from booking " + endpoint + " removes the saved passport across reloads", async api => {
    await save(api);
    await save(api, owner, { ...snapshot, bookingId: booking + 1, rideId: rideId + 1 });
    assert.equal((await state(api)).pass.boardingCode, "4931");
    globalThis.fetch = async (url, init) => {
      assert.equal(url, "https://trip-storage.test/bookings/" + booking + "/" + endpoint);
      assert.equal(init.method, "GET");
      return reply({ detail: { ru: "Нет доступа к этой брони", ba: "Был урын һаҡлауға инеү юҡ" } }, 403);
    };
    const tab = await fresh(), notified = defer();
    globalThis.window = { BroadcastChannel };
    const unsubscribe = tab.subscribeTripPassChanges(notified.resolve);
    let timeout;
    try {
      await assert.rejects(fetchBooking(api), { name: "ApiError", status: 403 });
      await Promise.race([notified.promise, new Promise((_, reject) => {
        timeout = setTimeout(() => reject(Error("Other tab missed server revocation")), 2000);
      })]);
      assert.equal((await state(tab)).pass, null);
    } finally {
      clearTimeout(timeout);
      unsubscribe();
      delete globalThis.window;
    }
    const reload = await fresh();
    assert.equal((await state(reload)).pass, null, "The revoked booking must not expose its saved passport");
    assert.equal(typeof (await state(reload)).accessRevision, "string");
    assert.equal((await raw(reload)).pass, undefined);
    assert.equal((await state(reload, booking + 1)).pass.boardingCode, "4931");
  });

  await test("network failure, 503 and an ambiguous 404 from booking " + endpoint + " keep the passport and its deadline", async api => {
    await save(api);
    const before = await state(api);
    for (const status of [0, 503, 404]) {
      globalThis.fetch = async () => {
        if (status === 0) throw new Error("Synthetic network loss");
        return reply({ detail: "Not Found" }, status);
      };
      await assert.rejects(fetchBooking(api), { name: "ApiError", status });
      const after = await state(await fresh());
      assert.equal(after.pass.copyId, before.pass.copyId);
      assert.equal(after.pass.boardingCode, "4931");
      assert.equal(after.expiresAt, before.expiresAt);
    }
  });
}

await test("an earlier details response cannot expose or save details after a role refusal", async api => {
  await save(api);
  const otherTab = await fresh();
  const sent = defer(), release = defer();
  globalThis.fetch = async url => {
    if (url.endsWith("/details")) {
      sent.resolve();
      return release.promise;
    }
    assert.equal(url, "https://trip-storage.test/bookings/" + booking + "/role");
    return reply({}, 403);
  };
  const earlier = otherTab.fetchBookingDetails(booking, signal(), true);
  await sent.promise;
  try {
    await assert.rejects(api.fetchTripState(booking), { status: 403 });
  } finally {
    release.resolve(reply({ ...liveDetails, status: "onboard", onboard_at: boardA, paused_points: ["pickup"] }));
    await assert.rejects(earlier, { name: "AbortError" });
  }
  const revoked = await state(await fresh());
  assert.equal(revoked.pass, null);
  assert.equal(revoked.status, "confirmed", "The superseded details did not change the stored boarding state");
  assert.equal((await raw(api)).pausedMeetingPoints?.length ?? 0, 0);

  globalThis.fetch = async () => reply(liveDetails);
  const checked = await api.fetchBookingDetails(booking, undefined, true);
  assert.equal(checked.accessRevision, revoked.accessRevision);
  const renewed = await state(await fresh());
  assert.equal(renewed.pass.driverPhone, liveDetails.driver_phone);
  assert.equal(renewed.pass.boardingCode, "");
});

await test("a delayed refusal takes precedence over a success already displayed for the same login", async api => {
  await save(api);
  const sent = defer(), denied = defer();
  globalThis.fetch = async url => {
    if (url.endsWith("/role")) {
      sent.resolve();
      return denied.promise;
    }
    return reply(liveDetails);
  };
  const earlier = api.fetchTripState(booking);
  await sent.promise;
  try {
    const checked = await api.fetchBookingDetails(booking, undefined, true);
    assert.equal(checked.driver_phone, snapshot.driverPhone);
  } finally {
    denied.resolve(reply({}, 403));
    await assert.rejects(earlier, { status: 403 });
  }
  assert.equal((await state(await fresh())).pass, null);
});

await test("an older bookings list cannot change the stage after a refusal", async api => {
  await save(api);
  const otherTab = await fresh(), sent = defer(), release = defer();
  globalThis.fetch = async url => {
    if (url.endsWith("/bookings/mine")) {
      sent.resolve();
      return release.promise;
    }
    assert.equal(url, "https://trip-storage.test/bookings/" + booking + "/role");
    return reply({}, 403);
  };
  const earlier = otherTab.fetchMyBookings();
  await sent.promise;
  try {
    await assert.rejects(api.fetchTripState(booking), { status: 403 });
  } finally {
    release.resolve(reply([{ id: booking, ...boarding(boardA) }]));
    await earlier;
  }
  assert.equal((await state(otherTab)).status, "confirmed");

  globalThis.fetch = async () => reply(liveDetails);
  await otherTab.fetchBookingDetails(booking, undefined, true);
  assert.equal((await state(otherTab)).pass.driverPhone, liveDetails.driver_phone);
  globalThis.fetch = async () => reply({ code: "1245" });
  await otherTab.fetchBoardingCode(booking);
  assert.equal((await state(otherTab)).pass.boardingCode, "1245");

  globalThis.fetch = async () => reply([{ id: booking, ...boarding(boardA) }]);
  await otherTab.fetchMyBookings();
  assert.equal((await state(otherTab)).status, "onboard");
  assert.equal((await state(otherTab)).pass.boardingCode, "");
  globalThis.fetch = async () => reply([{ id: booking, status: "done" }]);
  await otherTab.fetchMyBookings();
  assert.equal((await state(otherTab)).status, "terminal");
  assert.equal((await state(otherTab)).pass, null);
});

await test("a late refusal from an old login cannot revoke the same booking in a new login", async api => {
  await save(api);
  const sent = defer(), denied = defer();
  globalThis.fetch = async () => {
    sent.resolve();
    return denied.promise;
  };
  const earlier = api.fetchTripState(booking);
  await sent.promise;
  const tab = await fresh();
  try {
    const generation = await tab.setSession(token(8), "refresh-B");
    await save(tab, { userId: 8, generation }, { ...snapshot, driverName: "QA B" });
  } finally {
    denied.resolve(reply({}, 403));
    await assert.rejects(earlier, { status: 409 });
  }
  const after = await state(await fresh());
  assert.equal(after.pass.ownerId, 8);
  assert.equal(after.pass.driverName, "QA B");
});

for (const cached of [false, true]) {
  const situation = cached ? "with a saved passport" : "before the first save";
  await test("a failed revocation write still supersedes the earlier response " + situation, async (api, h) => {
    if (cached) await save(api);
    await save(api, owner, { ...snapshot, bookingId: booking + 1, rideId: rideId + 1 });
    const otherTab = await fresh(), sent = defer(), release = defer();
    globalThis.fetch = async url => {
      if (url.endsWith("/details")) {
        sent.resolve();
        return release.promise;
      }
      assert.equal(url, "https://trip-storage.test/bookings/" + booking + "/role");
      h.abortNextWrite = true;
      return reply({}, 403);
    };
    const earlier = otherTab.fetchBookingDetails(booking, signal(), true);
    await sent.promise;
    try {
      await assert.rejects(api.fetchTripState(booking), { status: 403 });
      assert.equal(h.abortNextWrite, false);
      if (!cached) {
        const differentApi = await fresh(await bundleFor("https://other-trip-storage.test"));
        assert.equal((await differentApi.readTripPassStamp(owner, booking))?.accessRevision, undefined);
      }
    } finally {
      release.resolve(reply({ ...liveDetails, status: "onboard", onboard_at: boardA, paused_points: ["pickup"] }));
      await assert.rejects(earlier, { name: "AbortError" });
    }

    const reload = await fresh(), revoked = await state(reload);
    assert.equal(revoked.pass, null);
    assert.equal(revoked.status, "confirmed");
    assert.equal(typeof revoked.accessRevision, "string");
    assert.equal((await raw(reload))?.pausedMeetingPoints?.length ?? 0, 0);
    assert.equal((await raw(reload))?.pass, undefined);
    assert.equal((await state(reload, booking + 1)).pass.boardingCode, "4931");

    globalThis.fetch = async () => reply({ ...liveDetails, driver_plate: "QA fresh" });
    const checked = await reload.fetchBookingDetails(booking, undefined, true);
    assert.equal(checked.accessRevision, revoked.accessRevision);
    const renewed = await state(await fresh());
    assert.equal(renewed.pass.driverPlate, "QA fresh");
    assert.equal(renewed.pass.boardingCode, "");

    globalThis.fetch = async () => reply({}, 403);
    await assert.rejects(reload.fetchTripState(booking), { status: 403 });
    const refusedAgain = await state(await fresh());
    assert.equal(refusedAgain.pass, null);
    assert.notEqual(refusedAgain.accessRevision, revoked.accessRevision, "The committed refusal supersedes the fallback");
  });
}

await test("legacy ownership pair is ignored and a fresh authenticated pass survives a reload", async (api, h) => {
  h.values.set("yuldash.tripPass.42", JSON.stringify({ ...snapshot, ownerId: 7, sessionGeneration: "A", ownershipId: "old", boardingCode: "0000", savedAt: Date.now() }));
  h.values.set("yuldash.tripPass.42.owner", JSON.stringify({ ownerId: 7, generation: "A", ownershipId: "old" }));
  assert.equal((await state(api)).pass, null);
  assert.deepEqual((await api.listOfflineTripOptions()).trips, []);
  await save(api);
  const reload = await fresh();
  assert.equal((await state(reload)).pass.boardingCode, "4931");
  assert.deepEqual((await reload.listOfflineTripOptions()).trips, [{
    bookingId: booking, fromCity: snapshot.fromCity, toCity: snapshot.toCity, departAt: snapshot.departAt,
  }]);
  assert(h.durability.every(level => level === "strict"));
});

await test("the six-hour deadline follows the authenticated details, not later patches", async api => {
  const realNow = Date.now;
  const start = realNow();
  const sixHours = 6 * 3_600_000;
  let now = start;
  Date.now = () => now;
  try {
    await save(api);
    now += 1500;
    const other = { ...snapshot, bookingId: booking + 1, rideId: rideId + 1 };
    await save(api, owner, other);
    const revision = await api.readTripPassRevision(owner, booking);

    now = start + sixHours - 1;
    await api.saveTripPassPayment(owner, booking, revision, "cash", 450);
    await api.saveTripPassCode(owner, booking, revision, "1294");
    assert.equal((await state(api)).pass.boardingCode, "1294");
    assert.equal((await state(api)).expiresAt, start + sixHours);
    assert.equal((await api.listOfflineTripOptions()).expiresAt, start + sixHours);

    now++;
    assert.equal((await state(api)).pass, null);
    const reload = await fresh();
    assert.equal((await state(reload)).pass, null);
    const options = await reload.listOfflineTripOptions();
    assert.deepEqual(options.trips.map(trip => trip.bookingId), [other.bookingId]);
    assert.equal(options.expiresAt, start + 1500 + sixHours);
    now++;
    await reload.saveTripPassCode(owner, booking, revision, "too-late");
    await reload.saveTripPassPayment(owner, booking, revision, "sbp", 999);
    assert.equal((await raw(reload)).pass, undefined);
    assert.equal((await state(reload)).pass, null);

    await reload.observeTripPass(owner, booking, active, revision, snapshot);
    assert.equal((await state(reload)).pass, null);
    const renewedRevision = await reload.readTripPassRevision(owner, booking);
    assert.notEqual(renewedRevision, revision);
    await reload.observeTripPass(owner, booking, active, renewedRevision, snapshot);
    const renewed = await state(reload);
    assert.equal(renewed.pass.savedAt, now);
    assert.equal(renewed.pass.boardingCode, "");
    assert.equal(renewed.expiresAt, now + sixHours);
    await reload.saveTripPassCode(owner, booking, renewed.revision, "6973");
    assert.equal((await state(reload)).pass.boardingCode, "6973");
    assert.equal((await state(reload)).expiresAt, renewed.expiresAt);
  } finally {
    Date.now = realNow;
  }
});

await test("a rollback invalidates only the observed copy and rejects an in-flight older response", async api => {
  const realNow = Date.now;
  const start = realNow();
  let now = start;
  Date.now = () => now;
  try {
    await save(api);
    const other = { ...snapshot, bookingId: booking + 1, rideId: rideId + 1 };
    await save(api, owner, other);
    now = start + 1000;
    const stale = await api.readTripPassRevision(owner, booking);
    assert.equal((await state(api)).pass?.boardingCode, "4931");
    now = start + 500;
    const reload = await fresh();
    assert.equal((await state(reload)).pass, null);
    assert.equal((await state(reload, other.bookingId)).pass?.boardingCode, "4931");
    assert.equal((await raw(reload)).pass, undefined);
    await reload.observeTripPass(owner, booking, active, stale, snapshot);
    await reload.saveTripPassCode(owner, booking, stale, "old-code");
    assert.equal((await state(reload)).pass, null);
    await save(api, owner, other);
    assert.equal((await state(reload)).pass, null);
    await save(reload);
    assert.equal((await state(reload)).pass?.boardingCode, "4931");
  } finally {
    Date.now = realNow;
  }
});

await test("expired copies stay closed when the wall clock returns inside the window", async api => {
  const realNow = Date.now;
  const start = realNow();
  const sixHours = 6 * 3_600_000;
  let now = start;
  Date.now = () => now;
  try {
    await save(api);
    now += sixHours;
    assert.deepEqual((await api.listOfflineTripOptions()).trips, []);
    now--;
    const reload = await fresh();
    assert.equal((await state(reload)).pass, null);
    assert.deepEqual((await reload.listOfflineTripOptions()).trips, []);
  } finally {
    Date.now = realNow;
  }
});

await test("a copy belongs to the full API base even when the browser storage stays the same", async api => {
  await save(api);
  const previousRevision = await api.readTripPassRevision(owner, booking);
  const cancelledBooking = booking + 1;
  await api.finishTripPass(owner, cancelledBooking);
  const other = await fresh(await bundleFor("https://trip-storage.test/api-second"));
  assert.deepEqual(other.getAccountSession(), api.getAccountSession());
  assert.equal((await state(other)).pass, null);
  assert.deepEqual((await other.listOfflineTripOptions()).trips, []);
  await other.observeTripPass(owner, booking, active, previousRevision, snapshot);
  assert.equal((await state(other)).pass, null);
  await save(other);
  assert.equal((await state(other)).pass?.boardingCode, "4931");
  assert.equal((await state(other, cancelledBooking)).status, "terminal");
  assert.equal((await state(api)).pass, null);
});

await test("an unbound stored copy needs a new authenticated read", async api => {
  await save(api);
  await api.editTripRecords(owner, () => true, rows => {
    const original = rows.get(booking);
    const { apiBase, ...legacyCopy } = original.pass;
    assert.equal(apiBase, api.API_BASE);
    assert.ok(original.clockCheckedAt > 0);
    return { result: true, trips: new Map(rows).set(booking, { ...original, pass: legacyCopy }) };
  }, false);
  const reload = await fresh();
  assert.equal((await state(reload)).pass, null);
  assert.deepEqual((await reload.listOfflineTripOptions()).trips, []);
  await save(reload);
  assert.equal((await state(reload)).pass?.boardingCode, "4931");
});

await test("clock observations notify other readers only when the stored copy closes", async api => {
  const realNow = Date.now;
  const start = realNow();
  let now = start;
  let changes = 0;
  Date.now = () => now;
  let stop;
  try {
    await save(api);
    stop = api.subscribeTripPassChanges(() => changes++);
    now++;
    assert.ok((await state(api)).pass);
    now++;
    assert.equal((await api.listOfflineTripOptions()).trips.length, 1);
    assert.equal(changes, 0);
    now = start + 6 * 3_600_000;
    assert.equal((await state(api)).pass, null);
    assert.equal(changes, 1);
    assert.equal((await state(api)).pass, null);
    assert.equal(changes, 1);
  } finally {
    stop?.();
    Date.now = realNow;
  }
});

await test("a clock rollback between the snapshot transaction and rendering hides the copy", async (api, h) => {
  const realNow = Date.now;
  const start = realNow();
  let now = start;
  Date.now = () => now;
  const gate = defer(), completed = defer();
  try {
    await save(api);
    now = start + 1000;
    h.pause = { mode: "readwrite", gate, completed };
    const reading = state(api);
    await completed.promise;
    now = start + 500;
    gate.resolve();
    assert.equal((await reading).pass, null);
    now = start + 1500;
    assert.equal((await raw(api)).pass, undefined);
    assert.equal((await state(await fresh())).pass, null);
  } finally {
    gate.resolve();
    Date.now = realNow;
  }
});

await test("a clock rollback between reading and writing detaches only the observed copy", async (api, h) => {
  const realNow = Date.now;
  const start = realNow();
  let now = start;
  Date.now = () => now;
  try {
    await save(api);
    const other = { ...snapshot, bookingId: booking + 1 };
    await save(api, owner, other);
    now = start + 1000;
    h.beforePassWrite = () => { now = start + 500; };
    assert.equal((await state(api)).pass, null);
    now = start + 1500;
    const reload = await fresh();
    assert.equal((await raw(reload)).pass, undefined);
    assert.equal((await state(reload)).pass, null);
    assert.equal((await state(reload, other.bookingId)).pass?.boardingCode, "4931");
  } finally {
    Date.now = realNow;
  }
});

await test("an expiry observed after the snapshot transaction survives a later clock rollback", async (api, h) => {
  const realNow = Date.now;
  const start = realNow();
  const age = 6 * 3_600_000;
  let now = start;
  Date.now = () => now;
  const gate = defer(), completed = defer();
  try {
    await save(api);
    now = start + age - 1;
    h.pause = { mode: "readwrite", gate, completed };
    const reading = api.listOfflineTripOptions();
    await completed.promise;
    now = start + age;
    gate.resolve();
    assert.deepEqual((await reading).trips, []);
    now = start + age - 1;
    assert.equal((await raw(api)).pass, undefined);
    assert.equal((await state(await fresh())).pass, null);
  } finally {
    gate.resolve();
    Date.now = realNow;
  }
});

await test("a rejected older snapshot does not remove a replacement written by another tab", async (api, h) => {
  const realNow = Date.now;
  const start = realNow();
  let now = start;
  Date.now = () => now;
  const gate = defer(), completed = defer();
  try {
    await save(api);
    now = start + 1000;
    h.pause = { mode: "readwrite", gate, completed };
    const reading = state(api);
    await completed.promise;
    now = start + 1500;
    const other = await fresh();
    await save(other, owner, { ...snapshot, driverName: "QA fresh" });
    now = start + 500;
    gate.resolve();
    assert.equal((await reading).pass, null);
    now = start + 1600;
    assert.equal((await state(other)).pass?.driverName, "QA fresh");
  } finally {
    gate.resolve();
    Date.now = realNow;
  }
});

await test("failure of the observed invalidation write cannot reopen the copy after reload", async (api, h) => {
  const realNow = Date.now;
  const start = realNow();
  let now = start;
  Date.now = () => now;
  const gate = defer(), completed = defer();
  try {
    await save(api);
    const originalId = (await raw(api)).pass.copyId;
    now = start + 1000;
    h.pause = { mode: "readwrite", gate, completed };
    const reading = state(api);
    await completed.promise;
    now = start + 500;
    h.abortNextWrite = true;
    gate.resolve();
    const denied = await reading;
    assert.equal(denied.status, "storage-unavailable");
    assert.equal(denied.pass, null);
    assert.equal((await raw(api)).pass.copyId, originalId);

    now = start + 1500;
    const reload = await fresh();
    assert.equal((await state(reload)).pass, null);
    assert.equal((await raw(reload)).pass, undefined);
    await save(reload);
    assert.notEqual((await raw(reload)).pass.copyId, originalId);
    assert.equal((await state(reload)).pass?.boardingCode, "4931");
  } finally {
    gate.resolve();
    Date.now = realNow;
  }
});

await test("hide commits once, survives reload and keeps late writes and other trips isolated", async (api, h) => {
  await save(api);
  const other = { ...snapshot, bookingId: booking + 1, rideId: rideId + 1 };
  await save(api, owner, other);
  const stale = await api.readTripPassRevision(owner, booking);
  const tab = await fresh();
  globalThis.window = { BroadcastChannel };
  const notified = defer();
  const unsubscribe = tab.subscribeTripPassChanges(notified.resolve);
  let timeout;
  try {
    assert.equal((await state(tab)).pass.boardingCode, "4931");
    assert.equal(await api.hideTripPass(owner, booking), true);
    await Promise.race([notified.promise, new Promise((_, reject) => {
      timeout = setTimeout(() => reject(Error("Other tab missed removal")), 2000);
    })]);
    assert.equal((await state(tab)).pass, null);
  } finally {
    clearTimeout(timeout);
    unsubscribe();
    delete globalThis.window;
  }

  await tab.observeTripPass(owner, booking, active, stale, snapshot);
  await tab.saveTripPassCode(owner, booking, stale, "late");
  await tab.saveTripPassPayment(owner, booking, stale, "cash", 500);
  await tab.observeTripPass(owner, booking, boarding(boardA), stale, snapshot);
  const boarded = await tab.readTripPassRevision(owner, booking);
  await tab.observeTripPass(owner, booking, receipt(boardA), boarded, snapshot);
  await save(tab);

  const reload = await fresh();
  assert.equal((await state(reload)).pass, null);
  assert.equal((await raw(reload)).hidden, true);
  assert.equal((await raw(reload)).pass, undefined);
  assert.deepEqual((await reload.listOfflineTripOptions()).trips.map(trip => trip.bookingId), [other.bookingId]);
  assert.equal(await reload.holdTripPassCancellation(owner, booking, "test-key"), "held");
  assert.equal(await reload.releaseTripPassCancellation(owner, booking, "test-key"), true);
  await save(reload);
  assert.equal((await state(reload)).pass, null);
  assert(h.durability.every(level => level === "strict"));
});

await test("failed hide makes no partial write and retry can confirm durability", async (api, h) => {
  await save(api);
  h.abortNextWrite = true;
  assert.equal(await api.hideTripPass(owner, booking), false);
  assert.equal((await raw(api)).hidden, undefined);
  assert.equal((await state(api)).pass.boardingCode, "4931");
  assert.equal(await api.hideTripPass(owner, booking), true);
  assert.equal(await api.hideTripPass(owner, booking), true);
  assert.equal((await state(await fresh())).pass, null);
});

await test("observing boarding strips the code and rejects the late confirmed details and code", async api => {
  await save(api);
  const stale = await api.readTripPassRevision(owner, booking);
  await api.observeTripPass(owner, booking, boarding(boardA), undefined);
  await api.observeTripPass(owner, booking, active, stale, { ...snapshot, pickup: "stale" });
  await api.saveTripPassCode(owner, booking, stale, "old-code");
  const reload = await fresh();
  const view = await state(reload);
  assert.equal(view.status, "onboard");
  assert.equal(view.pass.boardingCode, "");
  assert.equal(view.pass.pickup, snapshot.pickup);
  assert.equal(view.pass.pickupStop, snapshot.pickupStop);
  assert.equal(view.pass.dropoffStop, snapshot.dropoffStop);
});

await test("only a receipt for the latest exact boarding permits a fresh code", async api => {
  await save(api);
  await api.observeTripPass(owner, booking, boarding(boardA), undefined);
  await api.observeTripPass(owner, booking, boarding(boardB), undefined);
  const beforeUndo = await api.readTripPassRevision(owner, booking);
  const reload = await fresh();
  await reload.observeTripPass(owner, booking, receipt(boardA), beforeUndo);
  assert.equal((await state(reload)).status, "onboard");
  await reload.observeTripPass(owner, booking, receipt(boardB), beforeUndo);
  assert.equal((await state(reload)).status, "confirmed");
  assert.equal((await state(reload)).pass.boardingCode, "");
  await reload.saveTripPassCode(owner, booking, beforeUndo, "old");
  assert.equal((await state(reload)).pass.boardingCode, "");
  const afterUndo = await reload.readTripPassRevision(owner, booking);
  await reload.saveTripPassCode(owner, booking, afterUndo, "fresh");
  await reload.observeTripPass(owner, booking, boarding(boardB.replace("Z", "+00:00")), undefined);
  assert.equal((await state(reload)).pass.boardingCode, "fresh");
});

for (const status of ["cancelled", "done"]) {
  await test("terminal history is permanent even when late details are already in flight: " + status, async api => {
    await save(api);
    const stale = await api.readTripPassRevision(owner, booking);
    globalThis.fetch = async () => reply([{ id: booking, status, cancelled_in_transit: status === "cancelled",
      cancelled_in_transit_at: new Date().toISOString() }]);
    await api.fetchMyBookings();
    await api.observeTripPass(owner, booking, active, stale, snapshot);
    await api.observeTripPass(owner, booking, receipt(boardA), stale);
    const reload = await fresh();
    const view = await state(reload);
    assert.equal(view.pass, null);
    assert.equal(view.cancelledInTransit, status === "cancelled");
    const record = await raw(reload);
    assert.equal(record.status, "terminal");
    assert.deepEqual(Object.keys(record).sort(), status === "cancelled" ? ["cancelledInTransitAt", "status"] : ["status"]);
  });
}

await test("the bookings list strips a used code and keeps the exact boarding for undo", async api => {
  await save(api);
  globalThis.fetch = async () => reply([{ id: booking, ...boarding(boardB) }]);
  await api.fetchMyBookings();
  assert.equal((await state(api)).pass.boardingCode, "");
  const restart = await fresh();
  const revision = await restart.readTripPassRevision(owner, booking);
  await restart.observeTripPass(owner, booking, receipt(boardA), revision);
  assert.equal((await state(restart)).status, "onboard");
  await restart.observeTripPass(owner, booking, receipt(boardB), revision);
  assert.equal((await state(restart)).status, "confirmed");
  assert.equal((await state(restart)).pass.boardingCode, "");
});

await test("terminal whole ride also rejects the first delayed snapshot", async api => {
  const stale = await api.readTripPassRevision(owner, booking);
  await api.finishTripPassRide(owner, rideId);
  await api.observeTripPass(owner, booking, active, stale, snapshot);
  assert.equal((await state(await fresh())).status, "terminal");
});

await test("the cancellation is already hidden when the first request and retry are sent", async (api, h) => {
  await save(api);
  const actor = commandOwner(api), stale = await api.readTripPassRevision(owner, booking);
  let postKey, attempts = 0;
  globalThis.fetch = async (url, init) => {
    assert.match(url, /\/commands\/v1\/cancel$/);
    const key = new Headers(init.headers).get("Idempotency-Key");
    assert(key);
    assert.equal((await state(await fresh())).status, "held");
    assert.equal((await raw(api)).pass, undefined);
    if (++attempts === 1) { postKey = key; throw new Error("test response lost"); }
    assert.equal(key, postKey);
    return reply({ id: booking, ride_id: rideId, passenger_id: 7, status: "cancelled" });
  };
  const gate = defer(), completed = defer();
  h.pause = { mode: "readwrite", gate, completed };
  const cancellation = api.cancelPassengerBooking(actor, termsFor(actor), "", signal());
  await completed.promise;
  assert.equal(attempts, 0, "Do not send before the strict transaction completion reaches the caller");
  gate.resolve();
  await assert.rejects(cancellation, { kind: "pending" });
  await api.observeTripPass(owner, booking, active, stale, snapshot);
  const restart = await fresh();
  assert.equal((await state(restart)).pass, null);
  const [saved] = await restart.readDriverDecisions(actor);
  assert.equal((await restart.repeatDriverDecision(actor, saved, signal())).state, "applied");
  assert.equal((await state(await fresh())).status, "terminal");
  assert.equal(attempts, 2);
});

await test("a failed preflight commit sends no cancellation and a later attempt can succeed", async (api, h) => {
  await save(api);
  const actor = commandOwner(api);
  h.abortNextWrite = true;
  let sends = 0;
  globalThis.fetch = async () => { sends++; throw new Error("not allowed"); };
  await assert.rejects(api.cancelPassengerBooking(actor, termsFor(actor), "", signal()), { kind: "storage" });
  assert.equal(sends, 0);
  assert.equal((await state(await fresh())).pass.boardingCode, "4931");
});

for (const status of ["rejected", "closed_no_effect"]) {
  await test("verified " + status + " opens only a fresh check and never restores old content", async api => {
    await save(api);
    const actor = commandOwner(api), oldRevision = await api.readTripPassRevision(owner, booking);
    globalThis.fetch = async () => { throw new Error("lost response"); };
    await assert.rejects(api.cancelPassengerBooking(actor, termsFor(actor), "", signal()), { kind: "pending" });
    const [saved] = await api.readDriverDecisions(actor);
    globalThis.fetch = async () => reply({ state: "unseen", scope: null, ref_kind: null, ref_id: null, current: null });
    assert.equal((await api.checkDriverDecision(actor, saved, false, signal())).state, "unseen");
    assert.equal((await state(api)).status, "held");
    globalThis.fetch = async () => reply(closed(status));
    assert.equal((await api.checkDriverDecision(actor, saved, status === "closed_no_effect", signal())).state, status);
    await api.observeTripPass(owner, booking, active, oldRevision, snapshot);
    const reload = await fresh();
    assert.equal((await state(reload)).pass, null);
    await save(reload);
    assert.equal((await state(reload)).pass.boardingCode, "4931");
  });
}

await test("a closed cancellation cannot return from a late tab, including after a later boarding", async api => {
  await save(api);
  const otherTab = await fresh();
  assert.equal(await otherTab.releaseTripPassCancellation(owner, booking, "old-key"), true);
  await save(api);
  assert.equal(await api.holdTripPassCancellation(owner, booking, "old-key"), "closed");
  assert.equal((await state(api)).pass.boardingCode, "4931");
  await api.observeTripPass(owner, booking, boarding(boardA), undefined);
  await api.observeTripPass(owner, booking, receipt(boardA), await api.readTripPassRevision(owner, booking));
  assert.equal(await otherTab.holdTripPassCancellation(owner, booking, "old-key"), "closed");
  assert.equal(await api.holdTripPassCancellation(owner, booking, "new-key"), "held");
  assert.equal(await otherTab.releaseTripPassCancellation(owner, booking, "old-key"), true);
  assert.equal((await state(api)).status, "held");
});

await test("a new receipt after missed boarding requires a new code even after a prior undo", async api => {
  await save(api);
  await api.observeTripPass(owner, booking, receipt(boardA), await api.readTripPassRevision(owner, booking));
  let revision = await api.readTripPassRevision(owner, booking);
  await api.saveTripPassCode(owner, booking, revision, "from first undo");
  await api.observeTripPass(owner, booking, receipt(boardB), revision);
  assert.equal((await state(api)).pass.boardingCode, "");
  await api.saveTripPassCode(owner, booking, revision, "late");
  assert.equal((await state(await fresh())).pass.boardingCode, "");
  revision = await api.readTripPassRevision(owner, booking);
  await api.saveTripPassCode(owner, booking, revision, "from second undo");
  assert.equal((await state(api)).pass.boardingCode, "from second undo");
});

await test("an old cancelled booking does not reopen the emergency hint, and driver gets no hint", async api => {
  const ancient = new Date(Date.now() - 7 * 60 * 60 * 1000).toISOString();
  await api.observeTripPass(owner, booking, { status: "cancelled", role: "passenger", cancelled_in_transit: true,
    cancelled_in_transit_at: ancient }, undefined);
  assert.equal((await state(api)).cancelledInTransit, false);
  await api.observeTripPass(owner, booking + 1, { status: "cancelled", role: "driver", cancelled_in_transit: true,
    cancelled_in_transit_at: new Date().toISOString() }, undefined);
  assert.equal((await state(api, booking + 1)).cancelledInTransit, false);
});

await test("session credentials are published only after the old generation is durably revoked", async (api, h) => {
  await save(api);
  const gate = defer(), completed = defer();
  h.pause = { mode: "readwrite", gate, completed };
  const next = api.setSession(token(8), "refresh-B");
  await completed.promise;
  assert.equal(api.getSessionGeneration(), "A");
  assert.equal(api.getToken(), token(7));
  assert.equal((await state(await fresh()))?.pass ?? null, null);
  gate.resolve();
  await next;
  assert.equal(api.getAccountSession().userId, 8);
  h.installSession(7, "A"); // Simulate rollback of the browser's localStorage credentials.
  assert.equal((await state(await fresh()))?.pass ?? null, null);
  await save(api);
  assert.equal((await state(api))?.pass ?? null, null);
});

await test("a read captured before an account switch cannot return the old pass", async (api, h) => {
  const gate = defer(), completed = defer();
  const realNow = Date.now;
  let now = realNow();
  Date.now = () => now;
  try {
    await save(api);
    now++;
    h.pause = { mode: "readwrite", gate, completed };
    const reading = state(api);
    await completed.promise;
    const other = await fresh();
    const generation = await other.setSession(token(8), "refresh-B");
    gate.resolve();
    assert.equal(await reading, null);
    const actor = { userId: 8, generation };
    await save(api, actor, { ...snapshot, driverName: "QA B" });
    assert.equal((await state(api)).pass.driverName, "QA B");
  } finally {
    gate.resolve();
    Date.now = realNow;
  }
});

await test("a failed database read has no localStorage fallback", async (api, h) => {
  await save(api);
  h.values.set("yuldash.tripPass.42", JSON.stringify(snapshot));
  h.denyRead = true;
  const denied = await state(api);
  assert.equal(denied.status, "storage-unavailable");
  assert.equal(denied.pass, null);
  assert.equal(await api.listOfflineTripOptions(), null);
});

console.log(count + " trip pass durability checks passed");
