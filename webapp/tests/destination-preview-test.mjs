import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { LatestDestinationPreview } from "../src/utils/destinationPreview.js";
import { bundleComponent, button, mount, ofType, text, all, langMock } from "./shallow-harness.mjs";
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
  component.includes("changeDestination(order.id, preview.point, preview.quote.total_kop, generation, order.boarding_revision)"),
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
  const view = mount(Screen, { order: { id: 17, role: "passenger", boarding_revision: 6, stops: [B] }, onDone: () => done++ });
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
    assert.equal(h.writes[1].path, path + "?boarding_revision=6");
    assert.equal(h.writes[1].body.max_price_kop, 34550);
    assert.equal(done, 1);
    check(true, name + " — старый сервер, новая цена, повторное согласие и смена сессии");
  } finally {
    view.unmount();
    delete globalThis.__routeTest;
  }
}

for (const [lang, entry, busyLabel, emptyLabel, errorLabel, retryLabel] of [
  ["ru", "ChangeDestination", "Ищем адрес…", "Ничего не нашли", "Не удалось найти адрес.", "Повторить"],
  ["ba", "Stops", "Адрес эҙләйбеҙ…", "Бер нәмә лә табылманы", "Адресты табып булманы.", "Ҡабатлау"],
]) {
  const requests = [];
  const picked = [];
  requests.generation = "first";
  globalThis.__addressSearchFixture = requests;
  const oldWindow = globalThis.window;
  const timers = new Map();
  let nextTimer = 0;
  globalThis.window = {
    ...oldWindow,
    setTimeout(callback) { const id = ++nextTimer; timers.set(id, callback); return id; },
    clearTimeout(id) { timers.delete(id); },
  };
  function startRequest() {
    const scheduled = timers.entries().next().value;
    assert.ok(scheduled);
    timers.delete(scheduled[0]);
    scheduled[1]();
    return requests.at(-1);
  }
  let view;
  try {
    const Parent = await bundleComponent("src/components/TaxiTripActions.tsx", {
      exportName: entry,
      real: ["/utils/destinationPreview.js"],
      mocks: {
        "/i18n/lang": langMock(lang),
        "/api/client": `
          export class ApiError extends Error {}
          export const getSessionGeneration = () => globalThis.__addressSearchFixture.generation;
          export const getAccountSession = () => ({ generation: getSessionGeneration(), userId: 3 });
        `,
        "/api/discovery": "export const geocode = (query, signal) => new Promise((resolve, reject) => globalThis.__addressSearchFixture.push({query, signal, resolve, reject}));",
      },
    });
    const parent = mount(Parent, { order: { id: 17, role: "passenger", stops: [] }, onDone() {} });
    parent.render().props.onClick();
    const nested = all(parent.render()).find(node => typeof node.type === "function" && typeof node.props?.onPick === "function");
    assert.ok(nested, entry + " has an address search");
    parent.unmount();
    view = mount(nested.type, { ...nested.props, onPick: (point) => picked.push(point) });
    const change = (value) => ofType(view.render(), "input")[0].props.onChange({ target: { value } });
    change("Улица А");
    assert.match(text(view.render()), new RegExp(busyLabel));
    assert.equal(text(view.tree).includes(emptyLabel), false);
    const first = startRequest();
    first.resolve({ items: [{ lat: 54.7, lon: 55.9, title: "Подсказка А" }] });
    await view.settle();
    const oldButton = button(view.tree, "Подсказка А");
    assert.ok(oldButton);
    change("Улица Б");
    oldButton.props.onClick();
    assert.equal(picked.length, 0);
    assert.equal(button(view.render(), "Подсказка А"), undefined);
    const outdated = startRequest();
    change("Улица В");
    view.render();
    assert.equal(outdated.signal.aborted, true);
    const newest = startRequest();
    newest.resolve({ items: [{ lat: 54.8, lon: 56.1, title: "Подсказка В" }] });
    await view.settle();
    outdated.reject(new Error("late synthetic response"));
    await view.settle();
    assert.ok(button(view.tree, "Подсказка В"));
    assert.equal(text(view.tree).includes(errorLabel), false);

    change("Улица Г");
    view.render();
    startRequest().resolve({ items: [] });
    await view.settle();
    assert.equal(text(view.tree).includes(emptyLabel), true);

    change("Улица Д");
    view.render();
    startRequest().reject(new Error("offline fixture"));
    await view.settle();
    assert.equal(text(view.tree).includes(errorLabel), true);
    assert.equal(text(view.tree).includes(emptyLabel), false);
    button(view.tree, retryLabel).props.onClick();
    view.render();
    const retry = startRequest();
    assert.equal(retry.query, "Улица Д");
    retry.resolve({ items: [{ lat: 54.7, lon: 55.9, title: "Подсказка Д" }] });
    await view.settle();
    button(view.tree, "Подсказка Д").props.onClick();
    assert.deepEqual(picked, [{ lat: 54.7, lng: 55.9, text: "Подсказка Д" }]);

    change("Улица Е");
    view.render();
    startRequest().reject(new Error("offline fixture for the former account"));
    await view.settle();
    const oldRetry = button(view.tree, retryLabel);
    const oldInput = ofType(view.tree, "input")[0].props.onChange;
    requests.generation = "next";
    oldRetry.props.onClick();
    oldInput({ target: { value: "Тот же старый запрос" } });
    view.render();
    assert.equal(timers.size, 0, "previous session cannot enqueue a geocode");
    assert.equal(ofType(view.tree, "input")[0].props.value, "");
    assert.equal(button(view.tree, retryLabel), undefined);
    check(true, lang+" "+entry+" distinguishes pending, empty and failure and rejects stale choices");
  } catch(error) {
    check(false, lang+" "+entry+" distinguishes pending, empty and failure and rejects stale choices", error.message);
  } finally {
    view?.unmount();
    globalThis.window = oldWindow;
    delete globalThis.__addressSearchFixture;
  }
}

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
