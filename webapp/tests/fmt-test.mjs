import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
const f = await import("./.bundles/fmt-bundle.mjs");
const far = "2026-08-05T13:00:00";
const jan = "2026-01-09T10:00:00";
const ruDate = f.formatWhen(far, true);
const baDate = f.formatWhen(far, false);
await t.test("русский: короткий месяц", () => assert.match(ruDate, /^5 авг/));
await t.test("башкирский: свой месяц", () => assert.match(baDate, /^5 авг/));
await t.test("январь по-русски", () => assert.match(f.formatWhen(jan, true), /^9 янв/));
await t.test("январь по-башкирски", () => assert.match(f.formatWhen(jan, false), /^9 ғин/));
await t.test("время одинаково в обоих языках", () => assert.equal(ruDate.slice(-5), baDate.slice(-5)));
await t.test("без точки после месяца", () => assert.doesNotMatch(ruDate, /[а-яё]\./i));
const calls = globalThis.__priceInputFixture = { replies: [], ads: [], updates: [], items: [] };
const item = { id: 22, category: "regular", from_city: "Сибай", to_city: "Баймак", seats: 1 };
const inputByMode = tree => all(tree).find(node => node.type === "input" && node.props.inputMode === "numeric");

function type(input, value) {
  assert(input);
  input.props.onChange({ target: { value } });
}

function assertPriceError(tree, input) {
  assert.equal(input.props["aria-invalid"], true);
  const description = input.props["aria-describedby"];
  assert(description);
  const error = all(tree).find(node => node.props?.id === description);
  const label = all(tree).find(node => node.type === "label" && all(node).includes(input));
  assert(error && label && text(error).length > 0);
  assert(!all(label).includes(error));
}

for (const lang of ["ru", "ba"]) {
  const ru = lang === "ru";
  const Respond = await bundleComponent("src/screens/RequestsFeedScreen.tsx", {
    exportName: "RespondSheet",
    real: ["/featureRules", "/utils/format"],
    mocks: {
      "/RequestChildRestraint": "export const useRestraintOfferCapability=()=>({state:'off'});export const RestraintOfferStatus='RestraintOfferStatus';",
      "/i18n/lang": langMock(lang),
      "/features": "export const getFeatures = () => ({ ready: true, rides: true }); export const useFeatures = getFeatures;",
      "/api/client": 'export class ApiError extends Error {} export const API_BASE = ""; export const getSessionGeneration = () => "driver"; export const isAccountSession = () => true;',
      "/api/requests": `export const fetchChildRestraintOffer=()=>{};export const fetchRequestsFeed = () => {}, fetchMyResponses = () => {}, withdrawResponse = () => {};
        export const respondToRequest = async (_, amount) => { globalThis.__priceInputFixture.replies.push(amount); return { id: 82 }; };`,
      "/useSheetExit": "export const useSheetExit = () => ({ leaving: false, portal: value => value, dialogProps: {}, close() {} });",
    },
  });
  const Ads = await bundleComponent("src/screens/AdminAdsScreen.tsx", {
    real: ["/utils/format"],
    mocks: {
      "/i18n/lang": langMock(lang),
      "react-router-dom": "export const useNavigate = () => () => {};",
      "/api/client": 'export class ApiError extends Error {} export const getSessionGeneration = () => "test-admin"; export const getAccountSession = () => ({userId: 21}); export const isAccountSession = () => true;',
      "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
      "/api/admin": `export const fetchAdminAds = async () => ({ items: globalThis.__priceInputFixture.items, founder_used: 0, founder_limit: 10 });
        export const fetchAdStats = async () => ({});
        export const approveAd = () => {}, rejectAd = () => {}, setAdStatus = () => {}, archiveAd = () => {};
        export const adminUpdateAd = async (...args) => { globalThis.__priceInputFixture.updates.push(args); };
        export const adminCreateAd = async body => { globalThis.__priceInputFixture.ads.push(body.price); };`,
    },
  });

  function mountAds() {
    const route = mount(Ads);
    const { type, props } = route.render();
    route.unmount();
    return mount(type, props);
  }

  await t.test(`${lang}: отклик отклоняет неверный формат и передаёт разрешённую сумму без округления`, async () => {
    calls.replies = [];
    for (const [value, expected] of [
      ["12.50", null], ["12,50", null], ["1e2", null], ["-150", null], ["1000001", null],
      ["", 0], ["0", 0], ["100001", 100001], ["1000000", 1000000],
    ]) {
      const page = mount(Respond, { item, onClose() {}, onDone() {} });
      try {
        await page.settle();
        type(inputByMode(page.tree), value);
        await page.settle();
        assert.equal(inputByMode(page.tree).props.value, value);
        const submit = button(page.tree, ru ? "Отправить отклик" : "Яуап ебәрергә");
        const before = calls.replies.length;
        await submit.props.onClick();
        await page.settle();
        if (expected === null) {
          assert.equal(submit.props.disabled, true);
          assert.equal(calls.replies.length, before, `не отправлять значение ${value}`);
          assertPriceError(page.tree, inputByMode(page.tree));
        } else {
          assert.deepEqual(calls.replies.slice(before), [expected]);
        }
      } finally { page.unmount(); }
    }
  });

  await t.test(`${lang}: черновик рекламы сохраняет точную целую цену и отклоняет дробь или лишнюю цифру`, async () => {
    calls.items = [];
    const ads = mountAds();
    try {
      await ads.settle();
      all(ads.tree).find(node => node.type === "button" && text(node).includes(ru ? "Создать" : "Булдырыу")).props.onClick();
      await ads.settle();
      const form = all(ads.tree).find(node => node.type?.name === "CreateAdForm");
      assert(form);
      calls.ads = [];
      for (const [value, expected] of [
        ["12,50", null], ["12.50", null], ["8rub", null], ["12345678", null], ["00000001", null], ["-500", null],
        ["", 0], ["0", 0], ["0000001", 1], ["9999999", 9999999],
      ]) {
        const page = mount(form.type, { ...form.props, onDone() {} });
        try {
          await page.settle();
          for (const [label, value] of [
            [ru ? "Рекламодатель" : "Рекламала ҡатнашыусы", "Тест"],
            [ru ? "Заголовок" : "Башлыҡ", "Тест"],
            ["erid", "test-id"],
          ]) {
            const field = all(page.tree).find(node => node.type === "label" && text(node).includes(label));
            type(all(field).find(node => node.type === "input"), value);
            await page.settle();
          }
          all(page.tree).find(node => node.type === "textarea").props.onChange({ target: { value: "Тестовый текст" } });
          type(inputByMode(page.tree), value);
          await page.settle();
          assert.equal(inputByMode(page.tree).props.value, value);
          const submit = button(page.tree, ru ? "Создать (черновик)" : "Булдырыу (ҡаралама)");
          const before = calls.ads.length;
          await submit.props.onClick();
          await page.settle();
          if (expected === null) {
            assert.equal(submit.props.disabled, true);
            assert.equal(calls.ads.length, before, `не отправлять значение ${value}`);
            assertPriceError(page.tree, inputByMode(page.tree));
          } else {
            assert.deepEqual(calls.ads.slice(before), [expected]);
          }
        } finally { page.unmount(); }
      }
    } finally { ads.unmount(); }
  });

  await t.test(`${lang}: правка существующего объявления не отправляет цену и не создаёт черновик`, async () => {
    const ad = {
      id: "test-ad", partner: "Тест", title: "Тест", text: "Тестовый текст",
      erid: "test-id", cities: [], placements: [], status: "draft",
    };
    calls.items = [ad];
    calls.ads = [];
    calls.updates = [];
    const screen = mountAds();
    let page;
    try {
      await screen.settle();
      const card = all(screen.tree).find(node => node.props?.ad === ad);
      assert(card);
      card.props.onEdit();
      await screen.settle();
      const form = all(screen.tree).find(node => node.type?.name === "CreateAdForm");
      assert.equal(form?.props.edit, ad);
      page = mount(form.type, { ...form.props, onDone() {} });
      await page.settle();
      assert.equal(inputByMode(page.tree), undefined);
      await button(page.tree, ru ? "Сохранить" : "Һаҡлау").props.onClick();
      assert.deepEqual(calls.ads, []);
      assert.equal(calls.updates.length, 1);
      assert.equal(calls.updates[0][0], ad.id);
      assert(!Object.hasOwn(calls.updates[0][1], "price"));
    } finally {
      page?.unmount();
      screen.unmount();
    }
  });
}

t.done();
