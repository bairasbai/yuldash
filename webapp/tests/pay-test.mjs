import { all, bundleComponent, langMock, mount } from "./shallow-harness.mjs";

// Память о платеже, ради которого человек ушёл в банк.
const store = new Map();
globalThis.localStorage = {
  get length() { return store.size; },
  key: (i) => [...store.keys()][i] ?? null,
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

const m = await import("./.bundles/pay-bundle.mjs");

let bad = 0;
const check = (ok, label, extra = "") => {
  if (!ok) bad++;
  console.log(`${ok ? "✓" : "✗"} ${label}${extra ? "   " + extra : ""}`);
};

const K = "yuldash.pendingPayment";

// --- 1. Запомнили → вернулись → знаем, что проверять и куда вести ---
m.rememberPayment(9012, "boost", "/driver");
let p = m.readPendingPayment();
check(p?.paymentId === 9012 && p?.what === "boost" && p?.backTo === "/driver",
  "после возврата из банка знаем номер платежа и куда вернуть", JSON.stringify(p));

// --- 2. Оплата подтверждена → забываем ---
m.forgetPayment();
check(m.readPendingPayment() === null, "подтверждённый платёж забыт");

// --- 3. Ничего не платили — экран возврата не выдумывает платёж ---
check(m.readPendingPayment() === null, "без платежа → null");

// --- 4. Вчерашний платёж не всплывает через сутки ---
store.set(K, JSON.stringify({ paymentId: 1, what: "trip", backTo: "/x", at: Date.now() - 25 * 3600 * 1000 }));
check(m.readPendingPayment() === null, "платежу больше суток → не показываем");
check(!store.has(K), "и он вычищен");

// --- 5. Мусор в хранилище не роняет экран возврата ---
store.set(K, "{сломано");
check(m.readPendingPayment() === null, "повреждённая запись → null");
store.set(K, JSON.stringify({ what: "trip" }));
check(m.readPendingPayment() === null, "запись без номера платежа → не доверяем");

// --- 6. Запрет хранилища (приватный режим) не ломает оплату ---
const real = globalThis.localStorage;
globalThis.localStorage = {
  get length() { throw new Error("SecurityError"); },
  key: () => { throw new Error("SecurityError"); },
  getItem: () => { throw new Error("SecurityError"); },
  setItem: () => { throw new Error("SecurityError"); },
  removeItem: () => { throw new Error("SecurityError"); },
};
let crashed = false;
try {
  m.rememberPayment(5, "debt", "/taxi-drive");
  m.readPendingPayment();
  m.forgetPayment();
} catch { crashed = true; }
globalThis.localStorage = real;
check(!crashed, "приватный режим Safari не ломает уход в банк");

function fixtureAccountExports(key) {
  return `const account = () => globalThis.${key};
export const getAccountSession = () => ({ userId: account().userId, generation: account().generation });
export const getSessionGeneration = () => account().generation;
export const isAccountSession = owner => owner.userId === account().userId && owner.generation === account().generation;`;
}

for (const language of ["ru", "ba"]) {
  for (const outcome of ["no local record", "failed status polls", "confirmed"]) {
    const timers = new Map();
    const oldWindow = globalThis.window;
    const fixture = { polls: 0, forgotten: 0, pending: outcome === "no local record" ? null : { paymentId: 21, what: "trip", backTo: "/map" } };
    let sequence = 0;
    globalThis.window = {
      setTimeout(callback) {
        const id = ++sequence;
        timers.set(id, callback);
        return id;
      },
      clearTimeout(id) { timers.delete(id); },
    };
    globalThis.__payResultFixture = {
      ...fixture,
      userId: 2,
      generation: "owner-A",
      status() {
        fixture.polls++;
        if (outcome === "failed status polls") throw new Error("fixture status unavailable");
        return { payment_id: 21, status: "succeeded", purpose: "ride" };
      },
      forget() { fixture.forgotten++; return true; },
    };

    try {
      const Screen = await bundleComponent("src/screens/PayDoneScreen.tsx", {
        mocks: {
          "react-router-dom": "export const useNavigate = () => () => {};",
          "/i18n/lang": langMock(language),
          "/api/boost": "export const fetchPaymentStatus = async () => globalThis.__payResultFixture.status();",
          "/api/client": fixtureAccountExports("__payResultFixture"),
          "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
          "/utils/pendingPayment": "export const readPendingPayment = () => globalThis.__payResultFixture.pending; export const isPendingPaymentCurrent = () => Boolean(globalThis.__payResultFixture.pending); export const forgetPayment = () => globalThis.__payResultFixture.forget();",
        },
      });
      const view = mount(Screen);
      view.render();
      await view.settle();
      while (timers.size > 0 && fixture.polls < 5) {
        const [id, fire] = timers.entries().next().value;
        timers.delete(id);
        fire();
        await view.settle();
      }
      const nodes = all(view.tree);
      const title = nodes.find(node => node.type === "h2")?.props.children;
      const message = nodes.find(node => node.type === "p")?.props.children;
      const canCheckAgain = nodes.some(node => node.type === "button" &&
        ["Проверить ещё раз", "Тағы тикшерергә"].includes(node.props.children));

      if (outcome === "confirmed") {
        check(fixture.polls === 1 && fixture.forgotten === 1 &&
          title === (language === "ru" ? "Спасибо, оплата прошла 💚" : "Рәхмәт, түләү үтте 💚"),
          "confirmed payment still shows success in " + language);
      } else {
        check(title === (language === "ru" ? "Не удалось подтвердить статус платежа" : "Түләү торошон раҫлап булманы") &&
          message === (language === "ru"
            ? "Проверь операцию в приложении банка. Если нужна помощь, напиши в поддержку."
            : "Банк ҡушымтаһында операцияны тикшер. Ярҙам кәрәкһә, ярҙам хеҙмәтенә яҙ.") &&
          fixture.polls === (outcome === "failed status polls" ? 5 : 0) &&
          canCheckAgain === (outcome === "failed status polls") && fixture.forgotten === 0,
          "unknown status is explicit: " + outcome + " " + language, String(title));
      }
      view.unmount();
    } finally {
      globalThis.window = oldWindow;
      delete globalThis.__payResultFixture;
    }
  }
}

for (const boundary of ["replacement", "account change", "unmount", "wrong status id", "queued retry"]) {
  store.clear();
  m.rememberPayment(41, "trip", "/map");
  const original = m.readPendingPayment();
  const checks = [];
  const state = {
    generation: "owner-A",
    userId: 2,
    pending: m.readPendingPayment,
    current: expected => m.isPendingPaymentCurrent?.(expected) ?? true,
    forget: m.forgetPayment,
    status: (id, signal) => new Promise(resolve => checks.push({ id, signal, resolve })),
  };
  const oldWindow = globalThis.window;
  const timers = new Map();
  let nextTimer = 0;
  globalThis.window = {
    setTimeout(run) {
      const id = ++nextTimer;
      timers.set(id, run);
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  };
  globalThis.__latePaymentFixture = state;
  try {
    const Screen = await bundleComponent("src/screens/PayDoneScreen.tsx", {
      mocks: {
        "react-router-dom": "export const useNavigate = () => () => {};",
        "/i18n/lang": langMock("ru"),
        "/api/boost": "export const fetchPaymentStatus = (...args) => globalThis.__latePaymentFixture.status(...args);",
        "/api/client": fixtureAccountExports("__latePaymentFixture"),
        "/utils/sessionCredentials": "export const subscribeSessionChanges = () => () => {};",
        "/utils/pendingPayment": "export const readPendingPayment = () => globalThis.__latePaymentFixture.pending(); export const isPendingPaymentCurrent = (...args) => globalThis.__latePaymentFixture.current(...args); export const forgetPayment = (...args) => globalThis.__latePaymentFixture.forget(...args);",
      },
    });
    const view = mount(Screen);
    view.render();
    await view.settle();
    check(checks.length === 1 && checks[0].id === 41, "one status read belongs to the original local payment (" + boundary + ")");

    if (boundary === "queued retry") {
      checks[0].resolve({ payment_id: 41, status: "pending", purpose: "ride" });
      await view.settle();
      const queued = [...timers.values()][0];
      check(typeof queued === "function", "a pending status schedules an ordinary retry");
      view.unmount();
      queued?.();
      await view.settle();
      check(checks.length === 1 && m.readPendingPayment()?.paymentId === 41,
        "a retry callback already queued before unmount cannot start another status read");
      continue;
    }

    if (boundary === "replacement") {
      m.rememberPayment(82, "boost", "/driver");
    } else if (boundary === "account change") {
      state.generation = "owner-B";
      state.userId = 3;
      view.render();
    } else if (boundary === "unmount") {
      view.unmount();
    }
    const expected = m.readPendingPayment();
    checks[0].resolve({ payment_id: boundary === "wrong status id" ? 999 : 41, status: "succeeded", purpose: "ride" });
    await view.settle();
    const stored = m.readPendingPayment();
    const stillCheckingAnotherAccount = checks.length > 1;
    const showsPaid = all(view.tree).some(node => node.type === "h2" && node.props.children === "Спасибо, оплата прошла 💚");
    const lifecycleCanceled = !["account change", "unmount"].includes(boundary) || checks[0].signal?.aborted === true;
    check(original?.paymentId === 41 && expected?.paymentId != null && stored?.paymentId === expected.paymentId &&
      stored.at === expected.at && !showsPaid && !stillCheckingAnotherAccount && lifecycleCanceled,
      "a late confirmed status cannot clear or publish outside its intent (" + boundary + ")");
    if (boundary !== "unmount") view.unmount();
  } finally {
    globalThis.window = oldWindow;
    delete globalThis.__latePaymentFixture;
  }
}

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
