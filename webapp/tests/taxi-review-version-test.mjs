import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

// Подменяем транспорт. Путь, сериализация тела и выбранная версия идут из обычного клиента.
const entry = fileURLToPath(new URL("../src/api/admin.ts", import.meta.url));
const result = await build({
  entryPoints: [entry], bundle: true, write: false, platform: "node", format: "esm",
  plugins: [{
    name: "taxi-review-transport",
    setup(builder) {
      builder.onResolve({ filter: /^\.\/client$/ }, () => ({ path: "client", namespace: "test" }));
      builder.onLoad({ filter: /.*/, namespace: "test" }, () => ({
        contents: `
          export const apiPost = (path, body) => [path, JSON.parse(JSON.stringify(body))];
          export const apiGet = () => {}, apiDelete = () => {}, apiCommand = () => {};
          export const getToken = () => {}, isOwnApiUrl = () => {};
        `,
      }));
    },
  }],
});
const { approveTaxiApp, rejectTaxiApp } = await import(
  "data:text/javascript;base64," + Buffer.from(result.outputFiles[0].text).toString("base64")
);
const version = "a".repeat(64);
const path = "/admin/taxi-applications/17/";
assert.deepEqual(await approveTaxiApp(17, undefined, version), [path + "approve", { review_version: version }]);
console.log("✓ Одобрение относится к просмотренной заявке");
assert.deepEqual(await rejectTaxiApp(17, "Другое фото", version), [
  path + "reject", { comment: "Другое фото", review_version: version },
]);
console.log("✓ Отклонение передаёт причину и версию");
assert.deepEqual(await approveTaxiApp(17), [path + "approve", {}]);
assert.deepEqual(await rejectTaxiApp(17, "Фото"), [path + "reject", { comment: "Фото" }]);
console.log("✓ Ответ без версии совместим со старым сервером");
