import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const { outputFiles } = await build({
  entryPoints: [fileURLToPath(new URL("../src/api/client.ts", import.meta.url))],
  bundle: true,
  write: false,
  format: "esm",
  platform: "node",
  define: { "import.meta.env": '{"VITE_API_BASE":"http://127.0.0.1/api"}' },
});
const { apiGet, ApiError } = await import(
  "data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64")
);

const cases = [
  { name: "RU with a non-string BA sibling", lang: "ru", detail: { ru: " Проверь имя. ", ba: false, code: "name_required" }, expected: "Проверь имя.", code: "name_required" },
  { name: "BA with a non-string RU sibling", lang: "ba", detail: { ru: 17, ba: " Исемде тикшер. ", code: "name_required" }, expected: "Исемде тикшер.", code: "name_required" },
  { name: "BA with no usable translation", lang: "ba", detail: { ru: false, ba: 17, code: "name_required" }, expected: "Мәғлүмәт дөрөҫ түгел. Тикшереп ҡара.", code: "name_required" },
  { name: "structured validation with repeated fields", lang: "ru", detail: [{ loc: ["body", "phone"] }, { loc: ["body", "phone"] }, { loc: ["body", "name"] }], expected: "Проверь: телефон, имя." },
  { name: "validation ignores non-string field names", lang: "ba", detail: [{ loc: ["body", ["phone"]] }, { loc: ["body", "name"] }], expected: "Тикшер: исем." },
  { name: "validation has no known field names", lang: "ru", detail: [{ loc: ["body", "other"] }, { loc: ["body", 3] }], expected: "Данные заполнены неверно. Проверь поля." },
];

let failed = 0;
for (const { name, lang, detail, expected, code = "" } of cases) {
  globalThis.localStorage = { getItem: key => key === "yuldash.lang" ? lang : null };
  globalThis.fetch = async url => {
    assert.equal(url, "http://127.0.0.1/api/audit-fixture");
    return Response.json({ detail }, { status: 422 });
  };
  try {
    await assert.rejects(apiGet("/audit-fixture", { auth: false }), error => {
      assert.ok(error instanceof ApiError);
      assert.deepEqual([error.status, error.message, error.code], [422, expected, code]);
      return true;
    });
    console.log("PASS " + name);
  } catch (error) {
    failed++;
    console.error("FAIL " + name, error);
  }
}
if (failed > 0) process.exitCode = 1;
