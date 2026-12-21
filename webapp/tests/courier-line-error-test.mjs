import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

class TestApiError extends Error {
  constructor(status, message = "Синтетическая ошибка " + status) { super(message); this.status = status; }
}

const scenarios = checker();
const profile = (online, overrides = {}) => ({
  id: 258, online, zone: "city", work_city: "Сибай", car_class: "walk",
  work_direction_id: null, paused_until: null, updated_at: "2026-12-21T09:00:00Z", ...overrides,
});
const cabinet = (value, paused_until = null) => ({ application: null, profile: value,
  statement: {}, rating: { avg: null, count: 0 }, paused_until });
const unknown = {
  ru: "Не удалось подтвердить статус линии. Показано последнее подтверждённое состояние.",
  ba: "Линияның торошон раҫлап булманы. Һуңғы раҫланған торош күрһәтелә.",
};

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function byProps(tree, check) {
  const element = all(tree).find(check);
  assert.ok(element, "Элемент сценария не найден");
  return element;
}

async function withCourier(run, { lang = "ru", online = false } = {}) {
  const beforeHarness = globalThis.__sh;
  const beforeFetch = globalThis.fetch;
  const f = {
    apiError: TestApiError, generation: "synthetic-courier-a", hasToken: true, tokenUserId: 25801,
    authUser: { id: 25801 }, authStatus: "authed", reads: [], writes: [], analytics: [],
    read(signal) {
      const request = { ...deferred(), signal, generation: this.generation };
      this.reads.push(request);
      return request.promise;
    },
    write(online, body) {
      const request = { ...deferred(), online, body, generation: this.generation };
      this.writes.push(request);
      return request.promise;
    },
  };
  globalThis.courierFixture258 = f;
  globalThis.fetch = () => { throw new Error("Внешние запросы запрещены"); };
  let wrapper;
  let page;
  let pageKey;
  try {
    const Courier = await bundleComponent("src/screens/CourierScreen.tsx", { mocks: {
      "/i18n/lang": langMock(lang),
      "react-router-dom": "export const useNavigate=()=>()=>{};",
      "/api/client": [
        "const f=()=>globalThis.courierFixture258;",
        'export const ApiError=f().apiError, getSessionGeneration=()=>f().generation, getToken=()=>f().hasToken?"synthetic-access":null;',
        'export const getAccountSession=()=>f().hasToken?{generation:f().generation,userId:f().tokenUserId}:null;',
        'export const isAccountSession=owner=>f().hasToken&&owner.generation===f().generation&&owner.userId===f().tokenUserId;',
      ].join("\n"),
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/auth/AuthProvider": "export const useAuth=()=>({status:globalThis.courierFixture258.authStatus,user:globalThis.courierFixture258.authUser});",
      "/utils/serverTime": "export const serverMs=Date.parse;",
      "../analytics": "export const track=event=>globalThis.courierFixture258.analytics.push(event);",
      "/api/courier": [
        "const f=()=>globalThis.courierFixture258;",
        'export const fetchCourierMe=signal=>f().read(signal), courierOnline=body=>f().write(true,body), courierOffline=()=>f().write(false);',
        'export const fetchCourierAvailable=undefined,payCourierCommission=undefined,setGoodsCost=undefined;',
      ].join("\n"),
    } });
    const ui = {
      get tree() { return page.tree; },
      get header() { return byProps(ui.tree, node => node.props.className === "line-hero__head"); },
      get orders() { return byProps(ui.tree, node => typeof node.props.onGoOnline === "function"); },
      get alert() { return all(ui.tree).find(node => node.props.role === "alert"); },
      get city() { return byProps(ui.tree, node => node.type === "input" && node.props.maxLength === 80); },
      async draw() {
        wrapper ??= mount(Courier);
        globalThis.__sh = wrapper.state;
        wrapper.render();
        const { type, key, props } = wrapper.tree;
        if (typeof type === "function") {
          if (!page || page === wrapper || key !== pageKey) {
            if (page !== wrapper) page?.unmount();
            page = mount(type, props);
            pageKey = key;
          }
          page.props = props;
        } else {
          if (page !== wrapper) page?.unmount();
          page = wrapper;
          pageKey = undefined;
        }
        globalThis.__sh = page.state;
        page.render();
        await page.settle();
      },
      async reply(index, value) {
        assert.ok(f.reads[index], "Не вызвано чтение #" + index);
        f.reads[index].resolve(value);
        await ui.draw();
      },
      async cabinetReload() {
        const tab = all(ui.tree).find(node => node.type === "button" && node.props.className?.startsWith("taxi-when__tab") && text(node) === "Кабинет");
        tab.props.onClick();
        await ui.draw();
        return byProps(ui.tree, node => typeof node.props.onReload === "function").props.onReload;
      },
    };
    await ui.draw();
    await ui.reply(0, cabinet(profile(online)));
    await run(ui, f);
  } finally {
    if (wrapper !== page) page?.unmount();
    wrapper?.unmount();
    globalThis.__sh = beforeHarness;
    globalThis.fetch = beforeFetch;
    delete globalThis.courierFixture258;
  }
}

for (const lang of ["ru", "ba"]) {
  await scenarios.test(lang + ": 503 у шапки сохраняет статус, повторного GET/POST нет", async () => {
    await withCourier(async (ui, f) => {
      const send = ui.header.props.onClick();
      assert.equal(f.writes.length, 1);
      f.writes[0].reject(new TestApiError(503));
      await send;
      await ui.draw();
      assert.equal(text(ui.alert), unknown[lang]);
      assert.equal(ui.header.props["aria-pressed"], false);
      assert.equal(ui.header.props.disabled, false);
      assert.equal(f.reads.length, 1);
      assert.equal(f.writes.length, 1);
      assert.deepEqual(f.analytics, []);
    }, { lang });
  });
}

await scenarios.test("ошибка 422 из заказов видна там же, кабинет не перечитывается", async () => {
  await withCourier(async (ui, f) => {
    const send = ui.orders.props.onGoOnline();
    f.writes[0].reject(new TestApiError(422, "Синтетическая проверка города"));
    await send;
    await ui.draw();
    assert.equal(ui.orders.props.lineError, "Синтетическая проверка города");
    assert.equal(ui.orders.props.lineDisabled, false);
    assert.equal(ui.alert, undefined);
    assert.equal(f.reads.length, 1);
    assert.equal(f.writes.length, 1);
  });
});

await scenarios.test("существующий профильный GET при 403 выполняется один раз и сохраняет причину отказа", async () => {
  await withCourier(async (ui, f) => {
    const send = ui.header.props.onClick();
    f.writes[0].reject(new TestApiError(403, "Синтетический отказ линии"));
    await send;
    assert.equal(f.reads.length, 2);
    await ui.reply(1, cabinet(profile(false)));
    assert.equal(text(ui.alert), "Синтетический отказ линии");
    assert.equal(f.writes.length, 1);
  });
});

await scenarios.test("поздний ответ обычного чтения не подменяет актуальный профиль", async () => {
  await withCourier(async (ui, f) => {
    const reload = await ui.cabinetReload();
    reload();
    reload();
    assert.equal(f.reads.length, 3);
    assert.equal(f.reads[1].signal?.aborted, true);
    await ui.reply(2, cabinet(profile(true, { work_city: "Баймак" })));
    await ui.reply(1, cabinet(profile(false, { work_city: "Уфа" })));
    assert.equal(ui.header.props["aria-pressed"], true);
    assert.equal(ui.city.props.value, "Баймак");
  });
});

await scenarios.test("принятый ответ команды отменяет конкурирующее чтение и оставляет прежнюю аналитику", async () => {
  await withCourier(async (ui, f) => {
    const reload = await ui.cabinetReload();
    const send = ui.header.props.onClick();
    reload();
    f.writes[0].resolve(profile(true));
    await send;
    await ui.draw();
    await ui.reply(1, cabinet(profile(false)));
    assert.equal(ui.header.props["aria-pressed"], true);
    assert.equal(f.reads[1].signal?.aborted, true);
    assert.deepEqual(f.analytics, ["courier_online"]);
    assert.equal(f.writes.length, 1);
  });
});

await scenarios.test("испорченный успешный ответ не переключает линию и не запускает сверку", async () => {
  await withCourier(async (ui, f) => {
    const send = ui.header.props.onClick();
    f.writes[0].resolve({ online: "true" });
    await send;
    await ui.draw();
    assert.equal(text(ui.alert), unknown.ru);
    assert.equal(ui.header.props["aria-pressed"], false);
    assert.equal(ui.header.props.disabled, false);
    assert.equal(f.reads.length, 1);
    assert.deepEqual(f.analytics, []);
  });
});

await scenarios.test("уход с линии, зона и подтверждение города делят одну синхронную блокировку", async () => {
  await withCourier(async (ui, f) => {
    ui.city.props.onChange({ target: { value: "Баймак" } });
    await ui.draw();
    const heading = ui.header.props.onClick;
    const zone = button(ui.tree, "Между городами").props.onClick;
    const city = button(ui.tree, "Сохранить город").props.onClick;
    const send = heading();
    void heading();
    void zone();
    void city();
    assert.equal(f.writes.length, 1);
    assert.equal(f.writes[0].online, false);
    f.writes[0].resolve(profile(false));
    await send;
    await ui.draw();
    assert.equal(ui.header.props["aria-pressed"], false);
    assert.equal(ui.city.props.value, "Баймак");
    assert.equal(f.reads.length, 1);
  }, { online: true });
});

await scenarios.test("после смены владельца старый обработчик и старый ответ не применяются", async () => {
  await withCourier(async (ui, f) => {
    const previous = ui.header.props.onClick;
    const pending = previous();
    f.generation = "synthetic-courier-b";
    f.tokenUserId = 25802;
    void previous();
    assert.equal(f.writes.length, 1);
    f.writes[0].resolve(profile(true));
    await pending;
    await ui.draw();
    assert.equal(f.reads.length, 1, "Смена credentials ещё не подтверждает новый профиль");
    f.authUser = { id: 25802 };
    await ui.draw();
    await ui.reply(1, cabinet(profile(false, { work_city: "Белорецк" })));
    assert.equal(ui.header.props["aria-pressed"], false);
    assert.equal(ui.city.props.value, "Белорецк");
    assert.deepEqual(f.analytics, []);
  });
});

await scenarios.test("чтение, начатое до неопределённого ответа, не стирает предупреждение", async () => {
  await withCourier(async (ui, f) => {
    const reload = await ui.cabinetReload();
    const send = ui.header.props.onClick();
    reload();
    f.writes[0].reject(new TestApiError(503));
    await send;
    await ui.reply(1, cabinet(profile(false)));
    assert.equal(text(ui.alert), unknown.ru);
    assert.equal(ui.header.props.disabled, false);
    assert.equal(f.writes.length, 1);
    assert.equal(f.reads.length, 2);
  });
});

await scenarios.test("выбор зоны офлайн — черновик, выход отправляет последнее значение только один раз", async () => {
  await withCourier(async (ui, f) => {
    const go = ui.header.props.onClick;
    button(ui.tree, "По республике").props.onClick();
    assert.equal(f.writes.length, 0);
    const send = go();
    assert.equal(f.writes.length, 1);
    assert.deepEqual(f.writes[0].body, { zone: "region", work_city: "Сибай" });
    f.writes[0].resolve(profile(true));
    await send;
    await ui.draw();
    assert.equal(ui.header.props["aria-pressed"], true);
    assert.equal(f.reads.length, 1);
  });
});

await scenarios.test("403 при смене зоны показывает отказ, не перечитывает профиль и оставляет подтверждённую зону", async () => {
  await withCourier(async (ui, f) => {
    const send = button(ui.tree, "Между городами").props.onClick();
    f.writes[0].reject(new TestApiError(403, "Синтетический отказ изменения зоны"));
    await send;
    await ui.draw();
    assert.equal(text(ui.alert), "Синтетический отказ изменения зоны");
    assert.match(button(ui.tree, "По городу").props.className, /chip--on/u);
    assert.equal(f.reads.length, 1);
    assert.equal(f.writes.length, 1);
    assert.deepEqual(f.analytics, []);
  }, { online: true });
});

await scenarios.test("новое поколение того же пользователя не инициирует GET до или после подтверждения AuthProvider", async () => {
  await withCourier(async (ui, f) => {
    const previous = ui.header.props.onClick;
    f.generation = "synthetic-courier-same-user";
    await ui.draw();
    assert.equal(f.reads.length, 1);
    assert.equal(ui.header.props.disabled, true);
    await previous();
    assert.equal(f.writes.length, 0);

    f.authUser = { id: f.tokenUserId };
    await ui.draw();
    assert.equal(f.reads.length, 1);
    assert.equal(ui.header.props.disabled, false);
    await previous();
    assert.equal(f.writes.length, 0);
    const action = ui.header.props.onClick();
    assert.equal(f.writes.length, 1);
    assert.equal(f.writes[0].generation, f.generation);
    f.writes[0].resolve(profile(true));
    await action;
    await ui.draw();
    assert.equal(ui.header.props["aria-pressed"], true);
    assert.equal(f.reads.length, 1);
  });
});

await scenarios.test("локальный выбор зоны не скрывает неподтверждённую линию", async () => {
  await withCourier(async (ui, f) => {
    const pending = ui.header.props.onClick();
    f.writes[0].reject(new TestApiError(503));
    await pending;
    await ui.draw();
    assert.equal(text(ui.alert), unknown.ru);
    button(ui.tree, "По республике").props.onClick();
    await ui.draw();
    assert.equal(text(ui.alert), unknown.ru);
    assert.equal(f.reads.length, 1);
    assert.equal(f.writes.length, 1);
  });
});

await scenarios.test("тот же ID после обычной паузы RequireAuth даёт ровно одно чтение при повторном mount", async () => {
  await withCourier(async (ui, f) => {
    f.generation = "synthetic-courier-same-user-remount";
    await ui.draw();
    assert.equal(f.reads.length, 1);
    f.authStatus = "loading";
    await ui.draw();
    assert.equal(f.reads.length, 1);
    f.authUser = { id: f.tokenUserId };
    f.authStatus = "authed";
    await ui.draw();
    await ui.reply(1, cabinet(profile(false)));
    assert.equal(f.reads.length, 2);
    assert.equal(ui.header.props.disabled, false);
  });
});

scenarios.done();
