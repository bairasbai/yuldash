import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const couponA = { id: 2571, title: "Синтетический купон A", city: "Уфа", partner: { name: "Тест А" } };
const couponB = { id: 2572, title: "Синтетический купон B", city: "Уфа", partner: { name: "Тест Б" } };
const initialOwner = { generation: "mock-coupons-a", token: "only-fixture-a", user: { id: 257, city: "Уфа" } };

function pending() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function withScreen(run, props = {}, initial = initialOwner) {
  const savedFetch = globalThis.fetch;
  const savedHarness = globalThis.__sh;
  const savedFixture = globalThis.__coupons257;
  const fixture = {
    ...initial, near: [], mine: [], activations: [], reports: [], navigation: [], ApiError,
    request(queue, details) {
      const result = { ...pending(), ...details };
      this[queue].push(result);
      return result.promise;
    },
  };
  globalThis.fetch = () => { throw new Error("Реальные запросы запрещены"); };
  globalThis.__coupons257 = fixture;
  let wrapper, screen, key;
  try {
    const session = [
      "const f=()=>globalThis.__coupons257;",
      "export const ApiError=f().ApiError, getSessionGeneration=()=>f().generation, getToken=()=>f().token;",
    ].join("\n");
    const auth = "export const useAuth=()=>{const {token,user}=globalThis.__coupons257;return {user,isAuthed:!!token,status:token?'authed':'guest'};};";
    const Coupons = await bundleComponent("src/screens/CouponsScreen.tsx", {
      real: ["/benefitOwner"],
      mocks: {
        "/i18n/lang": langMock("ru"),
        "/api/client": session,
        "/auth/AuthProvider": auth,
        "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
        "react-router-dom": "export const useNavigate=()=>path=>globalThis.__coupons257.navigation.push(path);",
        "/api/coupons": [
          "const f=()=>globalThis.__coupons257;",
          'export const fetchCoupons=({signal}={})=>f().request("near",{signal});',
          'export const fetchMyCoupons=signal=>f().request("mine",{signal});',
          'export const activateCoupon=id=>f().request("activations",{id});',
          'export const reportCoupon=(id,reason)=>f().request("reports",{id,reason});',
        ].join("\n"),
      },
    });
    wrapper = mount(Coupons, props);
    const ui = {
      get tree() { return screen.tree; },
      async draw() {
        globalThis.__sh = wrapper.state;
        const root = wrapper.render();
        if (typeof root?.type !== "function") {
          screen = wrapper;
        } else if (!screen || root.key !== key) {
          if (screen !== wrapper) screen?.unmount();
          screen = mount(root.type, root.props);
          key = root.key;
        } else {
          screen.props = root.props;
        }
        globalThis.__sh = screen.state;
        screen.render();
        await screen.settle();
      },
      async click(label) {
        const control = button(this.tree, label);
        assert.ok(control, "Нет кнопки: " + label);
        void control.props.onClick();
        await this.draw();
      },
      async openCoupon(coupon) {
        const card = all(this.tree).find(node => node.props?.className === "coupon-card" && text(node).includes(coupon.title));
        const activate = button(card, "Активировать");
        assert.ok(activate);
        const action = activate.props.onClick();
        fixture.activations.at(-1).resolve({ code: "MOCK" + coupon.id, coupon, status: "reserved" });
        await action;
        await this.draw();
      },
      async openReport(reason) {
        await this.click("сообщить");
        const field = ofType(this.tree, "input")[0];
        assert.ok(field);
        field.props.onChange({ target: { value: reason } });
        await this.draw();
        return ofType(all(this.tree).find(node => node.props?.className === "act-card__actions"), "button")[0].props.onClick;
      },
    };
    await ui.draw();
    await run(ui, fixture);
  } finally {
    if (screen && screen !== wrapper) screen.unmount();
    wrapper?.unmount();
    globalThis.__sh = savedHarness;
    globalThis.__coupons257 = savedFixture;
    globalThis.fetch = savedFetch;
  }
}

await checks.test("гостевая пустая витрина остаётся доступной", async () => {
  await withScreen(async (ui, f) => {
    assert.equal(f.near.length, 1);
    f.near[0].resolve([]);
    await ui.draw();
    assert.match(text(ui.tree), /Пока нет скидок/);
    assert.equal(f.mine.length, 0);
    assert.equal(f.activations.length, 0);
  }, {}, { generation: "mock-guest", token: null, user: null });
});

for (const status of [404, 405]) {
  await checks.test("витрина предлагает повтор при HTTP " + status, async () => {
    await withScreen(async (ui, f) => {
      f.near[0].reject(new ApiError(status, "Витрина недоступна"));
      await ui.draw();
      assert.match(text(ui.tree), /Не получилось загрузить/);
      assert.ok(button(ui.tree, "Повторить"));
      assert.doesNotMatch(text(ui.tree), /Скидки скоро/);
    });
  });
}

await checks.test("поздняя витрина после повтора не подменяет новую выдачу", async () => {
  await withScreen(async (ui, f) => {
    f.near[0].reject(new ApiError(503, "Временный сбой"));
    await ui.draw();
    const retry = button(ui.tree, "Повторить").props.onClick;
    retry();
    retry();
    assert.equal(f.near.length, 3);
    f.near[2].resolve([couponB]);
    await ui.draw();
    f.near[1].resolve([couponA]);
    await ui.draw();
    assert.match(text(ui.tree), /Синтетический купон B/);
    assert.doesNotMatch(text(ui.tree), /Синтетический купон A/);
    assert.equal(f.near[1].signal?.aborted, true);
  });
});

await checks.test("поздняя приватная история после повтора не подменяет новую", async () => {
  await withScreen(async (ui, f) => {
    f.mine[0].reject(new ApiError(503, "Временный сбой"));
    await ui.draw();
    const retry = button(ui.tree, "Повторить").props.onClick;
    retry();
    retry();
    const item = { status: "reserved", coupon: couponA };
    f.mine[2].resolve([{ ...item, code: "CURRENT" }]);
    await ui.draw();
    f.mine[1].resolve([{ ...item, code: "OUTDATED" }]);
    await ui.draw();
    assert.match(text(ui.tree), /CURRENT/);
    assert.doesNotMatch(text(ui.tree), /OUTDATED/);
    assert.equal(f.mine[1].signal?.aborted, true);
  }, { historyOnly: true });
});

await checks.test("пустая история сохраняет прежний экран и не загружает витрину", async () => {
  await withScreen(async (ui, f) => {
    f.mine[0].resolve([]);
    await ui.draw();
    assert.equal(ofType(ui.tree, "ComingSoon").length, 1);
    assert.equal(f.near.length, 0);
  }, { historyOnly: true });
});

await checks.test("только известный reserved показывается активным", async () => {
  await withScreen(async (ui, f) => {
    const rows = [
      ["Резерв", "reserved", "Активен"],
      ["Погашен", "redeemed", "Использован"],
      ["Отменён", "canceled", "Недействителен"],
      ["Истёк", "expired", "Недействителен"],
      ["Новый статус", "future", "Статус неизвестен"],
    ];
    f.mine[0].resolve(rows.map(([code, status]) => ({ code, status, coupon: couponA })));
    await ui.draw();
    const available = all(ui.tree).filter(node => node.props?.className === "mycoupon-row");
    assert.equal(available.length, rows.length);
    for (const [index, [code, , label]] of rows.entries()) {
      assert.ok(text(available[index]).includes(code));
      assert.ok(text(available[index]).endsWith(label), code + ": " + text(available[index]));
    }
  }, { historyOnly: true });
});

for (const [status, message] of [[404, "Купон не найден"], [429, "Слишком много жалоб"]]) {
  await checks.test("жалоба сохраняет серверную причину HTTP " + status, async () => {
    await withScreen(async (ui, f) => {
      f.near[0].resolve([couponA]); await ui.draw(); await ui.openCoupon(couponA);
      const send = await ui.openReport("Подменённая причина");
      const action = send();
      f.reports[0].reject(new ApiError(status, message));
      await action; await ui.draw();
      assert.match(text(ui.tree), new RegExp(message));
      assert.doesNotMatch(text(ui.tree), /Проверь связь/);
      assert.equal(f.reports.length, 1);
    });
  });
}

await checks.test("ответ без ok:true не подтверждает отправку жалобы", async () => {
  await withScreen(async (ui, f) => {
    f.near[0].resolve([couponA]); await ui.draw(); await ui.openCoupon(couponA);
    const send = await ui.openReport("Подменённая причина");
    const action = send();
    f.reports[0].resolve({ ok: "true" });
    await action; await ui.draw();
    assert.match(text(ui.tree), /Не удалось подтвердить/);
    assert.doesNotMatch(text(ui.tree), /Спасибо/);
    assert.equal(ofType(ui.tree, "input")[0].props.value, "Подменённая причина");
  });
});

await checks.test("поздняя жалоба на A не меняет черновик открытого купона B", async () => {
  await withScreen(async (ui, f) => {
    f.near[0].resolve([couponA, couponB]); await ui.draw(); await ui.openCoupon(couponA);
    const send = await ui.openReport("Текст А");
    const old = send();
    await ui.click("Мои купоны");
    await ui.click("Скидки рядом");
    await ui.openCoupon(couponB);
    const sendB = await ui.openReport("Текст Б");
    f.reports[0].resolve({ ok: true, already: true });
    await old; await ui.draw();
    assert.doesNotMatch(text(ui.tree), /Спасибо/);
    assert.equal(ofType(ui.tree, "input")[0]?.props.value, "Текст Б");
    const current = sendB();
    assert.deepEqual(f.reports.map(({ id, reason }) => [id, reason]), [[couponA.id, "Текст А"], [couponB.id, "Текст Б"]]);
    f.reports[1].resolve({ ok: true, already: true });
    await current; await ui.draw();
    assert.match(text(ui.tree), /Спасибо/);
    assert.equal(ofType(ui.tree, "input").length, 0);
  });
});

await checks.test("смена сеанса скрывает выданный код и блокирует старую жалобу", async () => {
  await withScreen(async (ui, f) => {
    f.near[0].resolve([couponA]); await ui.draw(); await ui.openCoupon(couponA);
    const stale = await ui.openReport("Текст А");
    f.generation = "mock-coupons-b";
    f.user = { id: 999, city: "Уфа" };
    f.token = "only-fixture-b";
    await ui.draw();
    const old = stale();
    f.reports[0]?.resolve({ ok: true });
    await old; await ui.draw();
    assert.doesNotMatch(text(ui.tree), /MOCK2571|Текст А|Спасибо/);
    assert.equal(f.reports.length, 0);
  });
});

await checks.test("отменённый обработчик не отправляет прежний текст после повторного открытия того же купона", async () => {
  await withScreen(async (ui, f) => {
    f.near[0].resolve([couponA]); await ui.draw(); await ui.openCoupon(couponA);
    const stale = await ui.openReport("Прежний текст");
    await ui.click("Отмена");
    await ui.openReport("Свежий текст");
    const former = stale();
    f.reports[0]?.resolve({ ok: true });
    await former; await ui.draw();
    assert.equal(f.reports.length, 0);
    assert.equal(ofType(ui.tree, "input")[0].props.value, "Свежий текст");
  });
});

await checks.test("поздняя активация старого аккаунта не показывает код новому", async () => {
  await withScreen(async (ui, f) => {
    f.near[0].resolve([couponA]); await ui.draw();
    const request = button(ui.tree, "Активировать").props.onClick();
    f.generation = "mock-coupons-b";
    f.user = { id: 999, city: "Уфа" };
    f.token = "only-fixture-b";
    await ui.draw();
    f.activations[0].resolve({ code: "OLD-ACTIVATION", coupon: couponA, status: "reserved" });
    await request; await ui.draw();
    assert.doesNotMatch(text(ui.tree), /OLD-ACTIVATION/);
    assert.equal(f.activations.length, 1);
  });
});
checks.done();