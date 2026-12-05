import assert from "node:assert/strict";
import { sharePublishedRide } from "./.bundles/published-ride-share.mjs";

const ride = {id: 202, from_city: "Кусеево", to_city: "Сибай", depart_at: "2030-04-17T10:00:00Z", price: 150, seats_left: 2};
const clipboard = [];
const messages = [];
const browser = {
  share: async payload => { messages.push(payload.text); },
  clipboard: { writeText: async text => { clipboard.push(text); } },
};

assert.equal(await sharePublishedRide(ride, true, browser), false);
assert.match(messages[0], /свободно мест: 2.*https:\/\/yulbash\.ru\/r\/202$/);
assert.deepEqual(clipboard, []);
assert.equal(await sharePublishedRide({ ...ride, boarding_closed: true }, false, { clipboard: browser.clipboard }), true);
assert.match(clipboard[0], /Ултыртыу ябылған.*https:\/\/yulbash\.ru\/r\/202\?lang=ba$/);
assert.doesNotMatch(clipboard[0], /буш урын/);
const cancelled = { ...browser, share: async () => { throw new DOMException("Dismissed", "AbortError"); } };
assert.equal(await sharePublishedRide(ride, false, cancelled), false);
assert.equal(clipboard.length, 1);
assert.equal(await sharePublishedRide({ ...ride, only_trusted: true }, true, browser), false);
assert.equal(clipboard.length, 1);
assert.equal(messages.length, 1);
const unavailable = { ...browser, share: async () => { throw new DOMException("Unavailable", "NotAllowedError"); } };
assert.equal(await sharePublishedRide(ride, true, unavailable), true);
assert.match(clipboard[1], /https:\/\/yulbash\.ru\/r\/202$/);
// Пересылка после полуночи и смена часового пояса не меняют дату сообщения.
const cases = [
  ["2026-12-06T08:00:00", "06.12.2026, 13:00 (UTC+5)"],
  ["2026-12-05T19:30:00Z", "06.12.2026, 00:30 (UTC+5)"],
  ["2026-12-06T00:30:00+05:00", "06.12.2026, 00:30 (UTC+5)"],
  ["2026-12-31T19:00:00.123456", "01.01.2027, 00:00 (UTC+5)"],
];
for (const tz of ["Europe/Moscow", "Asia/Yekaterinburg", "UTC"]) {
  process.env.TZ = tz;
  for (const ru of [true, false]) {
    for (const [depart_at, expected] of cases) {
      await sharePublishedRide({ ...ride, depart_at }, ru, browser);
      assert.ok(messages.at(-1).includes(expected), `${tz}, ${depart_at}: ${messages.at(-1)}`);
    }
    for (const depart_at of ["2026-12-06", "broken"]) {
      await sharePublishedRide({ ...ride, depart_at }, ru, browser);
      assert.ok(messages.at(-1).includes(ru ? "Время уточняется" : "Ваҡыт асыҡлана"));
    }
  }
}
console.log("49 passed");
