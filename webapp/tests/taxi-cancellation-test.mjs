import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const bundle = await build({
  entryPoints: [fileURLToPath(new URL("../src/utils/taxiCancellation.ts", import.meta.url))],
  bundle: true, write: false, format: "esm",
});
const { taxiCancellation } = await import(
  "data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].contents).toString("base64")
);

const parts = { total_kop: 1236, base_kop: 1001, pickup_kop: 202, waiting_kop: 33 };
const order = {
  status: "cancelled", cancel_fee_kop: 1236, cancel_fee_parts: parts, cancel_by: "passenger",
  no_show: false, wait_free_min: 5,
};

for (const lang of ["ru", "ba"]) {
  const text = (ru, ba) => lang === "ru" ? ru : ba;
  const summary = (changes = {}) => taxiCancellation({ ...order, ...changes }, text);
  const freeNote = cancel_by => summary({ cancel_by, cancel_fee_kop: 0 }).passengerNote;
  assert.equal(freeNote("system"), text("Заказ закрыт автоматически.", "Заказ автоматик ябылды."));
  for (const actor of [null, undefined, "unrecognized"]) {
    assert.equal(freeNote(actor), text("Не удалось уточнить, кто отменил заказ.", "Заказды кем кире алғанын асыҡлап булманы."));
  }
  assert.match(freeNote("passenger"), text(/Ты отменил/, /Һин заказды кире алдың/));
  assert.match(freeNote("driver"), text(/Водитель отменил/, /Йөрөтөүсе баш тартты/));
  const resolution = { cancel_by: "support", cancel_reason: "boarding_dispute_no_trip", cancel_fee_kop: 0 };
  const noTrip = summary(resolution);
  const noTripNote = text("Поездка не состоялась. За отмену не начислено.",
    "Сәфәр булманы. Кире алған өсөн түләү иҫәпләнмәне.");
  assert.equal(noTrip.passengerNote, noTripNote);
  assert.equal(noTrip.driverNote, noTripNote);
  assert.equal(noTrip.details, "");
  for (const invalid of [{ cancel_by: "driver" }, { no_show: true }, { cancel_fee_kop: 1236 }]) {
    assert.notEqual(summary({ ...resolution, ...invalid }).driverNote, noTripNote);
  }
  console.log("✓", lang, "Решение поддержки закрывает поездку без начисления");
  for (const no_show of [false, true]) {
    const paid = summary({ no_show, cancel_by: no_show ? "driver" : "passenger" });
    assert.equal(paid.label, text("Плата за отмену", "Кире алыу өсөн түләү"));
    assert.equal(paid.amount, "12,36 ₽");
    assert.ok(paid.passengerNote.includes(paid.amount));
    assert.match(paid.passengerNote, text(/переведи/i, /күсер/i));
    assert.match(paid.driverNote, text(/не списываются/, /алынмай/));
    assert.equal(paid.details, text(
      "Подача — 10,01 ₽ · Дальняя подача — 2,02 ₽ · Ожидание — 0,33 ₽",
      "Килеү — 10,01 ₽ · Алыҫтан килеү — 2,02 ₽ · Көтөү — 0,33 ₽"
    ));
    console.log("✓", lang, "Точная сумма и состав для двух ролей, no_show =", no_show);
  }
  for (const cancel_fee_parts of [
    undefined, { ...parts, total_kop: 1200 }, { ...parts, waiting_kop: 34 }, { base_kop: 1236 },
    { ...parts, pickup_kop: 236, waiting_kop: -1 },
    { ...parts, pickup_kop: 202.5, waiting_kop: 32.5 },
  ]) {
    const mismatch = summary({ cancel_fee_parts });
    assert.equal(mismatch.details, "");
    assert.equal(mismatch.amount, "12,36 ₽");
    assert.ok(mismatch.passengerNote.includes(mismatch.amount));
  }
  assert.equal(summary({
    cancel_fee_parts: { total_kop: 1236, base_kop: 0, pickup_kop: 0, waiting_kop: 1236 },
  }).details, text("Ожидание — 12,36 ₽", "Көтөү — 12,36 ₽"));
  console.log("✓", lang, "Неверный состав скрыт, нулевые строки пропущены");

  const free = summary({ no_show: true, cancel_by: "driver", cancel_fee_kop: 0 });
  assert.equal(free.hasFee, false);
  assert.equal(free.details, "");
  assert.equal(free.amount, "0 ₽");
  assert.match(free.passengerNote, text(/Платы за отмену нет/, /Кире алыу бушлай/));
  assert.doesNotMatch(free.passengerNote, /₽|переведи|күсер/i);
  assert.equal(free.label, text("Без компенсации", "Компенсацияһыҙ"));
  console.log("✓", lang, "Без платы за невыход перевод не требуется");
}
