import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { LatestDestinationPreview } from "../src/utils/destinationPreview.js";
import { bundleComponent, mount, ofType, text, all, langMock } from "./shallow-harness.mjs";
import assert from "node:assert/strict";

const HERE = dirname(fileURLToPath(import.meta.url));
const component = readFileSync(join(HERE, "../src/components/TaxiTripActions.tsx"), "utf8");

let bad = 0;
const check = (ok, label, extra = "") => {
  if (!ok) bad++;
  console.log(`${ok ? "✓" : "✗"} ${label}${extra ? "   " + extra : ""}`);
};

const A = { lat: 54.72, lng: 55.94, text: "Адрес A" };
const B = { lat: 54.75, lng: 56.01, text: "Адрес B" };
const quoteA = { price: 200 };
const quoteB = { price: 900 };
const samePoint = (left, right) =>
  left.lat === right.lat && left.lng === right.lng && left.text === right.text;

// A выбран первым, B вторым. Порядок ответов A→B: A уже чужой и не должен даже мигнуть.
{
  const gate = new LatestDestinationPreview(samePoint);
  const requestA = gate.begin(A);
  const requestB = gate.begin(B);
  const afterA = gate.resolve(requestA, quoteA);
  const afterB = gate.resolve(requestB, quoteB);
  check(afterA === null, "A→B, ответы A→B: старый ответ A отброшен");
  check(afterB?.point === B && afterB?.quote === quoteB, "A→B, ответы A→B: сохранена цена B");
}

// Тот же выбор, обратный порядок ответов B→A: поздний A не затирает уже показанный B.
{
  const gate = new LatestDestinationPreview(samePoint);
  const requestA = gate.begin(A);
  const requestB = gate.begin(B);
  const afterB = gate.resolve(requestB, quoteB);
  const afterA = gate.resolve(requestA, quoteA);
  check(afterB?.point === B && afterB?.quote === quoteB, "A→B, ответы B→A: сначала сохранена цена B");
  check(afterA === null, "A→B, ответы B→A: поздний ответ A отброшен");
  check(gate.canApply(B, afterB), "можно подтвердить цену текущего адреса B");
  check(!gate.canApply(A, afterB), "нельзя подтвердить quote, принадлежащий другому адресу");
}

// Ошибка старого запроса не должна заменить состояние нового запроса и снять его busy.
{
  const gate = new LatestDestinationPreview(samePoint);
  const requestA = gate.begin(A);
  gate.begin(B);
  check(!gate.isCurrent(requestA), "ошибка и finally старого A игнорируются");
}

check(
  component.includes("previewGate.current.resolve(revision, await previewDestination(order.id, p))"),
  "настоящий ChangeDestination пропускает ответ клиента через сторож порядка"
);
check(
  component.includes("!previewGate.current.canApply(point, preview)"),
  "настоящий ChangeDestination запрещает подтверждение чужой цены"
);
check(
  component.includes("changeDestination(order.id, preview.point, preview.quote.total_kop, generation)"),
  "клиент отправляет точку, к которой привязана показанная цена"
);

for (const [name, route] of [["Stops", "waypoints"], ["ChangeDestination", "destination"]]) {
  const h = globalThis.__routeTest = { requests: [], writes: [], total: undefined, generation: "one" };
  const Screen = await bundleComponent("src/components/TaxiTripActions.tsx", {
    exportName: name,
    real: ["/api/instant", "/utils/format", "/utils/destinationPreview.js"],
    mocks: {
      "/i18n/lang": langMock("ru"),
      "client": `
        export class ApiError extends Error {}
        export const getSessionGeneration = () => globalThis.__routeTest.generation;
        export const getAccountSession = () => ({ generation: getSessionGeneration(), userId: 3 });
        export const isAccountSession = () => true;
        export function apiGet() { throw Error("Unexpected GET"); }
        export async function apiPost(path, body) {
          const h = globalThis.__routeTest;
          h.requests.push({ path, body });
          return { price: 300, driven_km: 2, total_kop: h.total };
        }
        export async function apiCommand(path, owner, opts) {
          const h = globalThis.__routeTest;
          h.writes.push({ path, owner, opts, body: JSON.parse(opts.body) });
          if (h.writes.length === 1) {
            h.total = 34550;
            throw Object.assign(new ApiError(), { status: 409, code: "price_changed" });
          }
          return { applied: true };
        }
      `,
    },
  });
  let done = 0;
  const view = mount(Screen, { order: { id: 17, role: "passenger", stops: [B] }, onDone: () => done++ });
  const submit = () => ofType(view.tree, "button").find(n => n.props.className === "btn-primary");
  try {
    view.render();
    view.tree.props.onClick();
    await view.settle();
    const pick = () => all(view.tree).find(n => typeof n.props?.onPick === "function").props.onPick(A);
    await pick();
    await view.settle();
    assert.equal(submit(), undefined, "Старый ответ без total_kop не открывает подтверждение");
    assert.equal(h.writes.length, 0);
    h.total = 28000;
    await pick();
    await view.settle();
    assert.match(text(submit()), /280 ₽/);
    assert.equal(h.writes.length, 0);
    const apply = submit().props.onClick;
    apply();
    apply();
    await view.settle();
    assert.equal(h.writes.length, 1);
    assert.equal(h.writes[0].body.max_price_kop, 28000);
    assert.equal(h.writes[0].opts.oneShot, true);
    assert.equal(h.requests.length, 3);
    assert.match(text(view.tree), /Цена изменилась/);
    assert.match(text(submit()), /345,50 ₽/);
    const path = "/instant/orders/17/" + route;
    for (const request of h.requests) {
      assert.equal(request.path, route === "waypoints" ? path + "/preview" : path);
      assert.equal(request.body.preview, true);
    }
    h.generation = "two";
    submit().props.onClick();
    assert.equal(h.writes.length, 1);
    h.generation = "one";
    submit().props.onClick();
    await view.settle();
    assert.equal(h.writes[1].path, path);
    assert.equal(h.writes[1].body.max_price_kop, 34550);
    assert.equal(done, 1);
    check(true, name + " — старый сервер, новая цена, повторное согласие и смена сессии");
  } finally {
    view.unmount();
    delete globalThis.__routeTest;
  }
}

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
