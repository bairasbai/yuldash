import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const { outputFiles } = await build({
  entryPoints: [fileURLToPath(new URL("../src/utils/taxiPickupTiming.ts", import.meta.url))],
  bundle: true, write: false, format: "esm", platform: "node",
});
const { classPickupMinutes } = await import(
  "data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64")
);

for (const [name, option, canShow, expected] of [
  ["Эконом: свои минуты", { open: true, pickup_eta_min: 2 }, true, 2],
  ["Комфорт: свои минуты", { open: true, pickup_eta_min: 7 }, true, 7],
  ["нет поля у класса", { open: true }, true, null],
  ["класс закрыт", { open: false, pickup_eta_min: 2 }, true, null],
  ["сервер не знает", { pickup_eta_min: null }, true, null],
  ["нулевое число", { pickup_eta_min: 0 }, true, null],
  ["не целое число", { pickup_eta_min: 1.5 }, true, null],
  ["не число", { pickup_eta_min: "2" }, true, null],
  ["предзаказ или идёт пересчёт", { open: true, pickup_eta_min: 2 }, false, null],
]) {
  assert.equal(classPickupMinutes(option, canShow), expected, name);
  console.log("✓ подача — " + name);
}
