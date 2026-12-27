import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const owner = { generation: "fixture-support-a", userId: 27701 };
const preset = 107;
const paymentId = 27737;
const link = "https://payments.example.invalid/synthetic-flow";
const handoff = { status: "pending", method: "yookassa", payment_id: paymentId, confirmation_url: link };
const success = { status: "succeeded", method: "yookassa", payment_id: paymentId };
const manual = {
  status: "pending", method: "sbp_manual", payment_id: paymentId, amount: preset,
  payee: { phone: "00000000000", bank: "Synthetic bank", name: "Synthetic recipient" },
};
const copy = {
  ru: {
    pay: "Поддержать на 107 ₽", leave: "Не сейчас", paid: "Поддержка принята", sbp: "Ждём перевод",
    uncertain: "Не удалось подтвердить начало оплаты. Проверь операцию в приложении банка.",
    handoff: "Переходим к оплате…", validation: "Синтетическая ошибка суммы",
  },
  ba: {
    pay: "107 ₽ менән ярҙам итеү", leave: "Хәҙер түгел", paid: "Ярҙам ҡабул ителде", sbp: "Күсереүҙе көтәбеҙ",
    uncertain: "Түләү башланыуын раҫлап булманы. Банк ҡушымтаһында операцияны тикшер.",
    handoff: "Түләүгә күсәбеҙ…", validation: "Һынау суммаһы хатаһы",
  },
};
class FixtureApiError extends Error {
  constructor(status, message, code = "") {
    super(message);
    this.status = status;
    this.code = code;
  }
}
globalThis.__support277 = { errorClass: FixtureApiError };

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function open(Screen, reply) {
  const state = { calls: [], remembers: [], redirects: [], routes: [], owner, reply, errorClass: FixtureApiError };
  globalThis.__support277 = state;
  const original = globalThis.window;
  globalThis.window = { location: { set href(url) { state.redirects.push(url); } } };
  const view = mount(Screen);
  view.render();
  return {
    view, state,
    close() {
      view.unmount();
      if (original === undefined) delete globalThis.window;
      else globalThis.window = original;
    },
  };
}

const alert = tree => text(all(tree).find(node => node.props?.role === "alert"));
const submit = tree => all(tree).find(node => node.type === "button" && node.props.className === "btn-primary submit-btn");

for (const [language, words] of Object.entries(copy)) {
  const Screen = await bundleComponent("src/screens/SupportYuldashScreen.tsx", {
    mocks: {
      "react-router-dom": "export const useNavigate = () => path => globalThis.__support277.routes.push(path);",
      "/i18n/lang": langMock(language),
      "/api/client": `export const ApiError = globalThis.__support277.errorClass;
        export const getAccountSession = () => globalThis.__support277.owner;
        export const getSessionGeneration = () => globalThis.__support277.owner?.generation ?? "fixture-signed-out";
        export const isAccountSession = owner => owner?.generation === getSessionGeneration() &&
          owner?.userId === globalThis.__support277.owner?.userId;
      `,
      "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
      "/api/support-donate": `export const SUPPORT_PRESETS_RUB = [107, 207, 307];
        export const SUPPORT_MIN_RUB = 10, SUPPORT_MAX_RUB = 999;
        export const supportDonate = async amount => {
          const state = globalThis.__support277;
          state.calls.push(amount);
          return state.reply();
        };
      `,
      "/utils/pendingPayment": "export const rememberPayment = (...args) => globalThis.__support277.remembers.push(args);",
    },
  });

  await checks.test(language + ": одно подтверждённое действие и заблокированный переход", async () => {
    const gate = deferred();
    const { view, state, close } = open(Screen, () => gate.promise);
    try {
      const click = button(view.tree, words.pay).props.onClick;
      const first = click();
      const duplicate = click();
      gate.resolve(handoff);
      await Promise.all([first, duplicate]);
      await view.settle();
      const observed = {
        requests: [...state.calls], redirects: [...state.redirects], record: [...state.remembers],
        action: text(submit(view.tree)), locked: submit(view.tree).props.disabled,
      };
      await click();
      assert.deepEqual(observed, {
        requests: [preset], redirects: [link], record: [[paymentId, "donate", "/support-yuldash"]],
        action: words.handoff, locked: true,
      });
      assert.deepEqual(state.calls, [preset]);
    } finally {
      close();
    }
  });

  await checks.test(language + ": строка с userinfo не запускает переход", async () => {
    const { view, state, close } = open(Screen, () => ({
      ...handoff, confirmation_url: "https://@payments.example.invalid/",
    }));
    try {
      await submit(view.tree).props.onClick();
      await view.settle();
      assert.deepEqual(state.remembers, []);
      assert.deepEqual(state.redirects, []);
      assert.equal(alert(view.tree), words.uncertain);
    } finally {
      close();
    }
  });

  await checks.test(language + ": неопределённый ответ не начинает новый платёж", async () => {
    for (const reply of [
      () => null,
      () => ({ status: "pending", method: "yookassa", payment_id: paymentId }),
      () => ({ ...handoff, confirmation_url: "/synthetic-relative" }),
      () => ({ ...handoff, confirmation_url: "https://@payments.example.invalid/" }),
      () => ({ ...handoff, confirmation_url: "https:payments.example.invalid" }),
      () => ({ ...handoff, confirmation_url: "http://payments.example.invalid/" }),
      () => ({ ...handoff, payment_id: 0 }),
      () => ({ ...handoff, method: "fixture-unknown-method" }),
      () => ({ ...manual, payee: { phone: [] } }),
      ...[0, 408, 503].map(status => () => { throw new FixtureApiError(status, "Synthetic uncertain"); }),
    ]) {
      const { view, state, close } = open(Screen, reply);
      try {
        const click = button(view.tree, words.pay).props.onClick;
        await click();
        await view.settle();
        const observed = { alert: alert(view.tree), locked: submit(view.tree)?.props.disabled, records: state.remembers, redirects: state.redirects };
        await click();
        assert.deepEqual(observed, { alert: words.uncertain, locked: true, records: [], redirects: [] });
        assert.deepEqual(state.calls, [preset]);
      } finally {
        close();
      }
    }
  });

  await checks.test(language + ": ожидающий счёт объясняет отказ без нового перевода", async () => {
    const conflict = language === "ru" ? "Платёж №27737 ещё не подтверждён." : "№27737 түләүе әле раҫланмаған.";
    for (const code of ["prior_invoice_pending", ""]) {
      const { view, state, close } = open(Screen, () => { throw new FixtureApiError(409, conflict, code); });
      try {
        await submit(view.tree).props.onClick();
        await view.settle();
        assert.equal(alert(view.tree), code ? conflict : words.uncertain);
        assert.equal(Boolean(submit(view.tree).props.disabled), !code);
        assert.deepEqual(state.calls, [preset]);
        assert.deepEqual(state.remembers, []);
        assert.deepEqual(state.redirects, []);
      } finally { close(); }
    }
  });

  await checks.test(language + ": известный отказ возвращает явное действие, успех отображается прежним текстом", async () => {
    const { view, state, close } = open(Screen, () => { throw new FixtureApiError(400, words.validation); });
    try {
      await submit(view.tree).props.onClick();
      await view.settle();
      const announced = alert(view.tree);
      assert.equal(submit(view.tree).props.disabled, false);
      assert.deepEqual(state.calls, [preset]);
      state.reply = () => success;
      await submit(view.tree).props.onClick();
      await view.settle();
      assert.deepEqual(all(view.tree).filter(node => node.type === "h2").map(text), [words.paid]);
      assert.deepEqual(state.calls, [preset, preset]);
      assert.deepEqual(state.remembers, []);
      assert.equal(announced, words.validation);
    } finally {
      close();
    }
  });

  await checks.test(language + ": действующий ответ СБП отображает прежние синтетические реквизиты", async () => {
    const { view, state, close } = open(Screen, () => manual);
    try {
      await submit(view.tree).props.onClick();
      await view.settle();
      assert.equal(all(view.tree).find(node => node.type === "SubHeader")?.props.title, words.sbp);
      const payee = all(view.tree).find(node => node.type === "SbpPay");
      assert.deepEqual([payee.props.phone, payee.props.bank, payee.props.name, payee.props.amountRub],
        [manual.payee.phone, manual.payee.bank, manual.payee.name, preset]);
      assert.deepEqual(state.remembers, []);
      assert.deepEqual(state.redirects, []);
    } finally {
      close();
    }
  });

  if (language === "ru") {
    for (const action of ["back", "owner", "unmount"]) {
      await checks.test("запоздалый ответ не применяется: " + action, async () => {
        const gate = deferred();
        const { view, state, close } = open(Screen, () => gate.promise);
        try {
          const pending = submit(view.tree).props.onClick();
          if (action === "back") button(view.tree, words.leave).props.onClick();
          if (action === "owner") {
            state.owner = { generation: "fixture-support-b", userId: 27702 };
            view.render();
          }
          if (action === "unmount") view.unmount();
          gate.resolve(handoff);
          await pending;
          assert.deepEqual(state.calls, [preset]);
          assert.deepEqual(state.redirects, []);
          assert.deepEqual(state.remembers, []);
          assert.deepEqual(state.routes, action === "back" ? [-1] : []);
        } finally {
          close();
        }
      });
    }
  }
}

delete globalThis.__support277;
checks.done();
