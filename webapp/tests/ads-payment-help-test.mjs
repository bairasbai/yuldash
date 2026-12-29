import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const adsPath = "/ads";
const adForPayment = { id: "mock-ad-pay", status: "active", title: "Проверка размещения", budget_kop: 25100, paid: false };
const adForRenewal = { id: "mock-ad-renew", status: "active", title: "Проверка продления", budget_kop: 47200, paid: true };
const labels = {
  ru: { pay: "Оплатить размещение", renew: "Продлить размещение", help: "Как оплатить", done: "Готово", created: "Заявка на оплату создана" },
  ba: { pay: "Урынлаштырыуҙы түләү", renew: "Урынлаштырыуҙы оҙайтыу", help: "Нисек түләргә", done: "Әҙер", created: "Түләү заявкаһы булдырылды" },
};

function makeBrowser() {
  let index = 0;
  let nextKey = 1;
  const entries = [{ pathname: adsPath, key: "home", search: "", hash: "", state: null }];
  const browser = {
    entries,
    action: "POP",
    get location() { return entries[index]; },
    go(to, options = {}) {
      if (typeof to === "number") {
        index = Math.max(0, Math.min(entries.length - 1, index + to));
        browser.action = "POP";
        return;
      }
      const fields = typeof to === "string" ? { pathname: to, search: "", hash: "" } : to;
      const entry = { ...fields, key: String(nextKey++), state: options.state ?? null };
      entries.splice(index + (options.replace ? 0 : 1), Infinity, entry);
      if (!options.replace) index++;
      browser.action = options.replace ? "REPLACE" : "PUSH";
    },
  };
  return browser;
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

async function withCabinet(run, lang = "ru", { firstPageCursor = null, offlineInitially = false } = {}) {
  const fixture = {
    browser: makeBrowser(), owner: { generation: "mock-a", userId: 24 },
    commands: [], reads: [], pages: [],
    read(kind) {
      this.reads.push(kind);
      if (offlineInitially && kind === "packages") {
        return this.reads.filter((read) => read === "packages").length === 1
          ? Promise.reject(new Error("fixture offline"))
          : Promise.resolve([{ code: "city", title: "Городской тариф", period_days: 7, amount_kop: 19000 }]);
      }
      return Promise.resolve(kind === "mine" ? [adForPayment, adForRenewal] : []);
    },
    readPage(beforeId) {
      this.reads.push(["page", beforeId]);
      if (beforeId === null) {
        if (offlineInitially) {
          return this.reads.filter((read) => Array.isArray(read) && read[1] === null).length === 1
            ? Promise.reject(new Error("fixture offline"))
            : Promise.resolve({ items: [], stats: [], next_before_id: null });
        }
        return Promise.resolve({ items: [adForPayment, adForRenewal], stats: [], next_before_id: firstPageCursor });
      }
      const request = { ...deferred(), beforeId };
      this.pages.push(request);
      return request.promise;
    },
    command(kind, id) {
      const request = { ...deferred(), kind, id };
      this.commands.push(request);
      return request.promise;
    },
  };
  const oldFetch = globalThis.fetch;
  const oldHarness = globalThis.__sh;
  globalThis.fetch = () => { throw new Error("Внешние запросы запрещены"); };
  globalThis.adsHelpFixture = fixture;
  const router = 'const fixture=()=>globalThis.adsHelpFixture; export const useLocation=()=>fixture().browser.location, useNavigationType=()=>fixture().browser.action, useNavigate=()=>fixture().browser.go;';
  const mocks = {
    "react-router-dom": router,
    "/i18n/lang": langMock(lang),
    "/api/client": [
      "export class ApiError extends Error {}",
      "export const getSessionGeneration=()=>globalThis.adsHelpFixture.owner.generation;",
      "export const isAccountSession=({generation,userId})=>generation===getSessionGeneration()&&userId===globalThis.adsHelpFixture.owner.userId;",
    ].join("\n"),
    "/auth/AuthProvider": 'export const useAuth=()=>({status:"authed",user:{id:globalThis.adsHelpFixture.owner.userId}});',
    "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
    "/api/ads": [
      "const fixture=()=>globalThis.adsHelpFixture;",
      'export const fetchAdPackages=()=>fixture().read("packages"), fetchAdsMinePage=beforeId=>fixture().readPage(beforeId);',
      'export const payAd=id=>fixture().command("pay",id), renewAd=id=>fixture().command("renew",id), submitAd=id=>fixture().command("submit",id);',
    ].join("\n"),
  };
  let root;
  let child;
  let childKey;

  function unmountCabinet() {
    child?.unmount();
    root?.unmount();
    root = undefined;
    child = undefined;
    childKey = undefined;
  }

  try {
    const Cabinet = await bundleComponent("src/screens/AdsCabinetScreen.tsx", { mocks });
    const Help = await bundleComponent("src/screens/PaymentInfoScreen.tsx", { mocks: { "react-router-dom": router, "/i18n/lang": langMock(lang) } });
    const ui = {
      ...fixture, labels: labels[lang],
      get tree() { return (child ?? root)?.tree; },
      async draw() {
        if (fixture.browser.location.pathname !== adsPath) {
          unmountCabinet();
          return;
        }
        root ??= mount(Cabinet);
        globalThis.__sh = root.state;
        root.render();
        const { key, props, type } = root.tree;
        if (typeof type === "function" && (!child || childKey !== key)) {
          child?.unmount();
          child = mount(type, props);
          childKey = key;
        }
        const current = child ?? root;
        globalThis.__sh = current.state;
        current.render();
        await current.settle();
      },
      async drawBeforeOwnerRemount() {
        const current = child ?? root;
        globalThis.__sh = current.state;
        current.render();
        await current.settle();
      },
      async helpBack() {
        const help = mount(Help);
        try {
          help.render();
          const [header] = ofType(help.tree, "SubHeader");
          assert.equal(header.props.title, labels[lang].help);
          header.props.onBack();
        } finally {
          help.unmount();
        }
        await ui.draw();
      },
      async reload() {
        unmountCabinet();
        await ui.draw();
      },
    };
    await ui.draw();
    await run(ui, fixture);
  } finally {
    unmountCabinet();
    delete globalThis.adsHelpFixture;
    globalThis.fetch = oldFetch;
    globalThis.__sh = oldHarness;
  }
}

function action(ui, label) {
  const target = button(ui.tree, label);
  assert.ok(target, "Кнопка не найдена: " + label);
  assert.equal(Boolean(target.props.disabled), false);
  return target.props.onClick;
}

async function confirm(ui, kind, amount = 25100) {
  const before = ui.commands.length;
  const completion = action(ui, ui.labels[kind])();
  const request = ui.commands.at(-1);
  assert.equal(ui.commands.length, before + 1);
  assert.deepEqual([request.kind, request.id], [kind, kind === "pay" ? adForPayment.id : adForRenewal.id]);
  request.resolve({ amount_kop: amount, payment_id: 93, status: "pending" });
  await completion;
  await ui.draw();
  assert.match(text(ui.tree), new RegExp(ui.labels.created));
  assert.ok(text(ui.tree).includes(`${amount / 100} ₽`));
}

function assertHelp(ui) {
  assert.equal(ui.browser.location.pathname, adsPath);
  assert.deepEqual(ui.browser.location.state, { adPaymentHelp: true });
  assert.equal(ofType(ui.tree, "PaymentInfoScreen").length, 1);
  assert.doesNotMatch(text(ui.tree), /251 ₽|472 ₽/u);
}

await checks.test("оплата: справка и кнопка браузера возвращают подтверждение без повторного запроса", async () => {
  await withCabinet(async (ui) => {
    await confirm(ui, "pay");
    const initialReads = ui.reads.slice();
    action(ui, ui.labels.help)();
    await ui.draw();
    assertHelp(ui);
    ui.browser.go(-1);
    await ui.draw();
    assert.match(text(ui.tree), /Заявка на оплату создана/u);
    ui.browser.go(1);
    await ui.draw();
    assertHelp(ui);
    assert.deepEqual(ui.reads, initialReads);
    assert.equal(ui.commands.length, 1);
  });
});

await checks.test("продление: штатная стрелка справки возвращает башкирское подтверждение", async () => {
  await withCabinet(async (ui) => {
    await confirm(ui, "renew", 47200);
    action(ui, ui.labels.help)();
    await ui.draw();
    assertHelp(ui);
    await ui.helpBack();
    assert.ok(text(ui.tree).includes(ui.labels.created));
    assert.ok(text(ui.tree).includes("472 ₽"));
    assert.equal(ui.commands.length, 1);
  }, "ba");
});

await checks.test("два вызова прежнего обработчика справки создают ровно одну запись истории", async () => {
  await withCabinet(async (ui) => {
    await confirm(ui, "pay");
    const open = action(ui, ui.labels.help);
    open();
    open();
    assert.equal(ui.browser.entries.length, 2);
    await ui.draw();
    open();
    await ui.draw();
    assertHelp(ui);
    assert.equal(ui.browser.entries.length, 2);
    assert.equal(ui.commands.length, 1);
  });
});

await checks.test("старая запись Forward не открывает справку после завершения или для нового подтверждения", async () => {
  await withCabinet(async (ui) => {
    await confirm(ui, "pay");
    action(ui, ui.labels.help)();
    await ui.draw();
    ui.browser.go(-1);
    await ui.draw();
    action(ui, ui.labels.done)();
    await ui.draw();
    ui.browser.go(1);
    await ui.draw();
    assert.equal(ofType(ui.tree, "PaymentInfoScreen").length, 0);
    assert.doesNotMatch(text(ui.tree), /Заявка на оплату создана/u);
    ui.browser.go(-1);
    await ui.draw();
    await confirm(ui, "pay"); // Те же сумма и mock ID, но другой объект подтверждения.
    ui.browser.go(1);
    await ui.draw();
    assert.equal(ofType(ui.tree, "PaymentInfoScreen").length, 0);
    assert.match(text(ui.tree), /Заявка на оплату создана/u);
    action(ui, ui.labels.help)();
    await ui.draw();
    assertHelp(ui);
    assert.equal(ui.commands.length, 2);
  });
});

await checks.test("перезагрузка на записи справки не восстанавливает старое подтверждение", async () => {
  await withCabinet(async (ui) => {
    await confirm(ui, "pay");
    action(ui, ui.labels.help)();
    await ui.draw();
    assertHelp(ui);
    await ui.reload();
    assert.equal(ofType(ui.tree, "PaymentInfoScreen").length, 0);
    assert.doesNotMatch(text(ui.tree), /Заявка на оплату создана/u);
    await confirm(ui, "pay");
    assert.equal(ofType(ui.tree, "PaymentInfoScreen").length, 0);
    assert.equal(ui.commands.length, 2);
  });
});

for (const outcome of ["resolve", "reject"]) {
  await checks.test("ответ прежнего входа игнорируется: " + outcome, async () => {
    await withCabinet(async (ui, fixture) => {
      const previous = action(ui, ui.labels.pay);
      const completion = previous();
      fixture.owner = { generation: "mock-b", userId: 48 };
      void previous();
      assert.equal(ui.commands.length, 1);
      if (outcome === "resolve") ui.commands[0].resolve({ amount_kop: 25100, payment_id: 93, status: "pending" });
      else ui.commands[0].reject(new Error("Синтетический отказ прежнего входа"));
      await completion;
      await ui.drawBeforeOwnerRemount();
      assert.doesNotMatch(text(ui.tree), /Заявка на оплату создана|Не получилось создать оплату/u);
      await ui.draw();
      assert.equal(ofType(ui.tree, "PaymentInfoScreen").length, 0);
      assert.equal(ui.commands.length, 1);
    });
  });
}

await checks.test("смена входа во время справки сбрасывает её и закрывает прежний результат", async () => {
  await withCabinet(async (ui, fixture) => {
    await confirm(ui, "pay");
    const previous = action(ui, ui.labels.help);
    previous();
    await ui.draw();
    assertHelp(ui);
    fixture.owner = { generation: "mock-b", userId: 48 };
    await ui.draw();
    previous();
    await ui.draw();
    assert.equal(ofType(ui.tree, "PaymentInfoScreen").length, 0);
    assert.doesNotMatch(text(ui.tree), /Заявка на оплату создана/u);
    assert.equal(ui.browser.entries.length, 2);
    assert.equal(ui.commands.length, 1);
  });
});

for (const [kind, other, amount, rendered] of [
  ["pay", "renew", 18150, "181,50 ₽"],
  ["renew", "pay", 31325, "313,25 ₽"],
]) {
  await checks.test("одна ожидающая заявка сохраняет точную сумму: " + kind, async () => {
    await withCabinet(async (ui) => {
      const firstClick = action(ui, ui.labels[kind]);
      const otherClick = action(ui, ui.labels[other]);
      const first = firstClick();
      await ui.draw();
      assert.equal(button(ui.tree, ui.labels[other]).props.disabled, true);
      await otherClick();
      assert.equal(ui.commands.length, 1);

      ui.commands[0].resolve({ amount_kop: amount, payment_id: 93, status: "pending" });
      await first;
      await ui.draw();
      assert.match(text(ui.tree), new RegExp(ui.labels.created));
      assert.ok(text(ui.tree).includes(rendered));

      await otherClick();
      assert.equal(ui.commands.length, 1);
      assert.ok(text(ui.tree).includes(rendered));

      action(ui, ui.labels.done)();
      await ui.draw();
      await confirm(ui, other, 29100);
    }, kind === "pay" ? "ru" : "ba");
  });
}

await checks.test("дробный рубль подтверждается без округления", async () => {
  for (const [amount, shown] of [[31325, "313,25 ₽"], [Number.MAX_SAFE_INTEGER, "90 071 992 547 409,91 ₽"]]) {
    await withCabinet(async (ui) => {
      const pending = action(ui, ui.labels.renew)();
      ui.commands[0].resolve({ amount_kop: amount, payment_id: 93, status: "pending" });
      await pending;
      await ui.draw();
      assert.ok(text(ui.tree).includes(shown));
    });
  }
});

for (const [kind, other, lang, errorText] of [
  ["pay", "renew", "ru", "Не получилось создать оплату. Попробуй снова."],
  ["renew", "pay", "ba", "Оҙайтып булманы. Ҡабат ҡара."],
]) {
  await checks.test("невалидная сумма оставляет кабинет доступным для новой попытки: " + kind, async () => {
    await withCabinet(async (ui) => {
      for (const amount of [undefined, 0, -1, "18150", 12.5, Number.MAX_SAFE_INTEGER + 1]) {
        const pending = action(ui, ui.labels[kind])();
        ui.commands.at(-1).resolve({ amount_kop: amount, payment_id: 93, status: "pending" });
        await pending;
        await ui.draw();
        assert.doesNotMatch(text(ui.tree), new RegExp(ui.labels.created));
        assert.ok(text(ui.tree).includes(errorText));
        assert.equal(Boolean(button(ui.tree, ui.labels[other]).props.disabled), false);
      }
      await confirm(ui, kind, 28100);
    }, lang);
  });
}

await checks.test("после сетевого сбоя повтор пустого кабинета восстанавливает тарифы", async () => {
  await withCabinet(async (ui) => {
    const [errorState] = ofType(ui.tree, "ErrorState");
    assert.ok(errorState);
    errorState.props.onRetry();
    await ui.draw();
    assert.equal(ui.reads.filter((read) => read === "packages").length, 2);
    assert.ok(text(ui.tree).includes("Городской тариф"));
    assert.doesNotMatch(text(ui.tree), /Тарифы подгружаются/u);
  }, "ru", { offlineInitially: true });
});

await checks.test("следующая страница запрашивается один раз и добавляется к текущему списку", async () => {
  await withCabinet(async (ui) => {
    assert.ok(text(ui.tree).includes(adForPayment.title));
    const load = action(ui, "Показать ещё");
    load();
    load();
    await ui.draw();
    assert.equal(ui.pages.length, 1);
    assert.equal(ui.pages[0].beforeId, 73);
    assert.equal(button(ui.tree, "Загружаем…").props.disabled, true);
    const second = { ...adForRenewal, id: "page-two", title: "Объявление со второй страницы" };
    ui.pages[0].resolve({ items: [adForPayment, second], stats: [], next_before_id: null });
    await ui.draw();
    assert.ok(text(ui.tree).includes(second.title));
    assert.equal(text(ui.tree).split(adForPayment.title).length - 1, 1);
    assert.equal(Boolean(button(ui.tree, "Показать ещё")), false);
  }, "ru", { firstPageCursor: 73 });
});

await checks.test("ошибка следующей страницы сохраняет карточки, повтор использует тот же курсор", async () => {
  await withCabinet(async (ui) => {
    action(ui, "Тағы күрһәтергә")();
    ui.pages[0].reject(new Error("fixture unavailable"));
    await ui.draw();
    assert.ok(text(ui.tree).includes(adForRenewal.title));
    assert.ok(text(ui.tree).includes("Өҫтәмә иғландарҙы йөкләп булманы."));
    action(ui, "Ҡабатларға")();
    assert.deepEqual(ui.pages.map(request => request.beforeId), [73, 73]);
    ui.pages[1].resolve({ items: [], stats: [], next_before_id: null });
    await ui.draw();
    assert.ok(text(ui.tree).includes(adForRenewal.title));
    assert.equal(Boolean(button(ui.tree, "Ҡабатларға")), false);
  }, "ba", { firstPageCursor: 73 });
});

await checks.test("поздняя страница прежнего входа не добавляется в новый кабинет", async () => {
  await withCabinet(async (ui, fixture) => {
    action(ui, "Показать ещё")();
    assert.equal(ui.pages.length, 1);
    fixture.owner = { generation: "mock-b", userId: 25 };
    await ui.draw();
    ui.pages[0].resolve({
      items: [{ ...adForRenewal, id: "old-owner", title: "Старая страница другого владельца" }],
      stats: [], next_before_id: null,
    });
    await ui.draw();
    assert.ok(text(ui.tree).includes(adForPayment.title));
    assert.equal(text(ui.tree).includes("Старая страница другого владельца"), false);
  }, "ru", { firstPageCursor: 73 });
});

checks.done();
