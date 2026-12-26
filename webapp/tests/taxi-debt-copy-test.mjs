import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
function state(changes = {}) {
  return {
    blocked: false, block_reason: null, unpaid_kop: 0, pending_kop: 15050,
    pay_now_kop: 0, pay_now_due_at: null, due_at: null, weeks: [], sbp: { phone: "", name: "" }, ...changes,
  };
}

for (const lang of ["ru", "ba"]) {
  const ru = lang === "ru";
  const Card = await bundleComponent("src/components/DebtCard.tsx", {
    real: ["/utils/format"],
    mocks: {
      "/i18n/lang": langMock(lang),
      "/api/driver": "export const fetchDriverDebt = async () => globalThis.__taxiDebtCard; export const declareDebtPaid = () => { throw Error('unexpected write'); };",
    },
  });

  async function check(data, inspect) {
    globalThis.__taxiDebtCard = data;
    const view = mount(Card);
    try {
      await inspect(await view.settle());
    } finally {
      view.unmount();
      delete globalThis.__taxiDebtCard;
    }
  }

  for (const reason of ["declare_stale", "declare_abuse"]) {
    await t.test("Неподтверждённый перевод требует чека, пока к оплате 0 (" + lang + " " + reason + ")", async () => {
      await check(state({ blocked: true, block_reason: reason }), tree => {
        const body = text(tree);
        assert.ok(body.includes(ru ? "Перевод не подтверждён" : "Күсереү раҫланмаған"), body);
        assert.ok(body.includes(ru ? "Напиши в поддержку и приложи чек" : "Ярҙам хеҙмәтенә яҙ һәм чекты ебәр"), body);
        assert.ok(body.includes("150,50 ₽"));
        assert.ok(!body.includes(ru ? "Оплати долг" : "бурысты түлә"));
        assert.equal(button(tree, ru ? "Я оплатил" : "Түләнем"), undefined);
      });
    });
  }
  await t.test("Обычная просрочка сохраняет сумму и действие (" + lang + ")", async () => {
    await check(state({ blocked: true, block_reason: "overdue", unpaid_kop: 12075, pending_kop: 0 }), tree => {
      const body = text(tree);
      assert.ok(body.includes(ru ? "Оплати долг" : "бурысты түлә"));
      assert.ok(body.includes("120,75 ₽"));
      assert.ok(button(tree, ru ? "Я оплатил" : "Түләнем"));
    });
  });
  await t.test("Различает заявленный перевод и отдельный долг (" + lang + ")", async () => {
    await check(state({ blocked: true, block_reason: "declare_stale", unpaid_kop: 12075 }), tree => {
      const body = text(tree);
      assert.ok(body.includes(ru ? "Напиши в поддержку и приложи чек" : "Ярҙам хеҙмәтенә яҙ һәм чекты ебәр"));
      assert.ok(body.includes("120,75 ₽"));
      assert.ok(body.includes("150,50 ₽"));
      assert.ok(button(tree, ru ? "Я оплатил" : "Түләнем"));
    });
  });
  await t.test("Свежее заявление не блокирует такси и не предлагает оплату (" + lang + ")", async () => {
    await check(state(), tree => {
      const body = text(tree);
      assert.ok(body.includes(ru ? "Такси уже работает" : "Такси эшләй инде"));
      assert.ok(body.includes("150,50 ₽"));
      assert.equal(button(tree, ru ? "Я оплатил" : "Түләнем"), undefined);
    });
  });
}

t.done();
