import assert from "node:assert/strict";
import { JSX, REACT, all, finish, load, mount, one, settle, test, text } from "./fake-react.mjs";

const mocks = [
  [/^react$/, REACT],
  [/^react\/jsx-runtime$/, JSX],
  [/^framer-motion$/, "export const useReducedMotion = () => false;"],
  [/^\.\/Reveal$/, "export const Reveal = 'reveal';"],
  [/^\.\/BorderBeam$/, "export const BorderBeam = 'border';"],
  [/^\.\/useRevealOnce$/, "export const useRevealOnce = () => false;"],
  [/^\.\/analytics$/, "export const track = goal => globalThis.testGoals.push(goal);"],
  [/^\.\/lang$/, "export const useLang = () => ({ tr: key => key, lang: globalThis.testLang });"],
  [/^\.\/config$/, "export const STATS_API = '/test-landing-stats', LIVE_STATS = [], LEGAL = {};"],
];
const { StatsBand } = await load("../web/components/StatsBand.tsx", mocks);
const { EarlyAccess } = await load("../web/components/EarlyAccess.tsx", mocks);

const valid = { value: "12+", ru: "Поездки", ba: "Сәфәрҙәр" };
for (const { name, lang, body, label, values } of [
  { name: "неверные элементы пропущены", lang: "ru", body: { items: [null, { ...valid, value: 27 }, valid] }, label: valid.ru, values: [valid.value] },
  { name: "показана подпись на башкирском", lang: "ba", body: [valid], label: valid.ba, values: [valid.value] },
  { name: "при пустой подписи показаны штатные цифры", lang: "ba", body: [{ ...valid, ba: " " }], label: "stats_1l", values: ["stats_1n", "stats_2n", "stats_3n", "stats_4n"] },
]) {
  await test(`Статистика: ${name}`, async () => {
    const fetchBefore = globalThis.fetch;
    globalThis.testLang = lang;
    globalThis.fetch = async url => {
      assert.equal(url, "/test-landing-stats");
      return { ok: true, json: async () => body };
    };
    try {
      const page = mount(StatsBand);
      await settle(page);
      assert.ok(text(page.tree).includes(label));
      assert.deepEqual(all(page.tree, "AnimatedValue").map(node => node.props.raw), values);
      page.unmount();
    } finally {
      globalThis.fetch = fetchBefore;
    }
  });
}

await test("Форма отправляет один запрос до ответа, после ошибки разрешает повтор", async () => {
  const fetchBefore = globalThis.fetch;
  const pending = [];
  globalThis.testGoals = [];
  globalThis.fetch = (url, options) => {
    assert.equal(url, "/waitlist");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), { phone: "00000000000", role: "driver" });
    return new Promise(resolve => pending.push(resolve));
  };
  try {
    const page = mount(EarlyAccess);
    all(page.tree, "input").find(node => node.props.id === "ea-phone").props.onChange({ target: { value: "00000000000" } });
    const pickRole = key => all(page.render(), "button").find(node => node.props.role === "tab" && text(node) === key).props.onClick();
    pickRole("ea_tab_driver");
    const submit = one(page.render(), "form").props.onSubmit;
    const event = { preventDefault() {} };
    const first = submit(event);
    const second = submit(event);
    assert.equal(pending.length, 1);
    pending[0]({ ok: false, status: 503 });
    await Promise.all([first, second]);
    assert.ok(text(page.render()).includes("ea_err_send"));

    const retry = one(page.tree, "form").props.onSubmit(event);
    assert.equal(pending.length, 2);
    pickRole("ea_tab_passenger");
    pending[1]({ ok: true });
    await retry;
    await settle(page);
    await submit(event);
    assert.equal(pending.length, 2);
    assert.ok(text(page.tree).includes("ea_success_d"));
    assert.deepEqual(globalThis.testGoals, ["waitlist_driver"]);
    page.unmount();
  } finally {
    globalThis.fetch = fetchBefore;
  }
});

finish();
