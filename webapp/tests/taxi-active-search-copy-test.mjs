import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = path => readFileSync(new URL(path, import.meta.url), "utf8");
const android = source("../../android/app/src/main/java/com/yuldash/app/TaxiSearchingScreen.kt");
const web = source("../src/screens/InstantOrderScreen.tsx");

const androidBody = android.split("body = {")[1]?.split("LinearProgressIndicator(")[0];
const webBody = web.split('className="taxi-search">')[1]?.split('className="taxi-search__bar"')[0];
for (const [platform, body] of [["Android", androidBody], ["PWA", webBody]]) {
  assert.ok(body, `${platform}: не найдена подпись активного поиска`);
  assert.match(body, /appText\(\s*"Подбираем водителя",\s*"Йөрөтөүсе эҙләйбеҙ"\s*,?\s*\)/, platform);
  assert.doesNotMatch(body, /watchedSec|searchStatusText|меньше минуты|бер минуттан кәм/, platform);
}
console.log("✓ Такси: активный поиск сообщает только о подборе водителя, RU/BA на Android и PWA");
