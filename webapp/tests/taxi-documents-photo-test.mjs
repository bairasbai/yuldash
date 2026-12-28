import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount, text } from "./shallow-harness.mjs";

class TestApiError extends Error {
  constructor(status) {
    super(`HTTP ${status}`);
    this.status = status;
  }
}

const check = checker();
const screenPath = "src/screens/TaxiDocumentsScreen.tsx";
const ready = { enabled: true, required: false };
const blocked = { enabled: true, required: true, stage: "blocked" };
const byRole = (tree, role) => all(tree).find((node) => node.props.role === role);
const photoCard = (tree) => all(tree).find((node) => node.type === "button" && node.props.className?.startsWith("docs-photo "));
const photoRetry = (tree) => all(tree).find((node) => node.type === "button" && node.props.className === "btn-soft");
const policyPhoto = (tree) => all(tree).find((node) => node.type === "TaxiPolicyPhoto");
const appRetry = (tree) => all(tree).find((node) => node.type === "ErrorState")?.props.onRetry;

async function bundle(lang) {
  return bundleComponent(screenPath, {
    mocks: {
      "/i18n/lang": langMock(lang),
      "/auth/AuthProvider": `export const useAuth = () => ({ status: "authed", user: { id: globalThis.__taxiDocsPhoto.userId } });`,
      "/api/client": `
        export const ApiError = globalThis.__taxiDocsPhoto.ApiError;
        export const getSessionGeneration = () => globalThis.__taxiDocsPhoto.generation;
        export const getAccountSession = () => ({
          userId: globalThis.__taxiDocsPhoto.tokenUserId, generation: globalThis.__taxiDocsPhoto.generation,
        });
        export const isAccountSession = (owner) => globalThis.__taxiDocsPhoto.isOwner(owner);
      `,
      "/api/instant": `
        export const fetchTaxiApplication = () => globalThis.__taxiDocsPhoto.fetchDocs();
        export const updateTaxiDocuments = () => { throw new Error("Запись запрещена"); };
      `,
      "/api/carphoto": `export const fetchCarPhoto = (...args) => globalThis.__taxiDocsPhoto.fetchPhoto(...args);`,
      "/utils/sessionCredentials": `export const subscribeSessionChanges = () => () => {};`,
      "/components/TaxiPolicyPhoto": `
        export const TaxiPolicyPhoto = "TaxiPolicyPhoto";
        export const useTaxiDocumentsMutation = () => () => { throw new Error("No document mutations in fixture"); };
      `,
      "react-router-dom": `export const useNavigate = () => (path) => globalThis.__taxiDocsPhoto.destinations.push(path);`,
    },
  });
}

function fixture() {
  const mock = globalThis.__taxiDocsPhoto = {
    ApiError: TestApiError,
    userId: 1,
    tokenUserId: 1,
    generation: "first",
    reads: 0,
    docsFailure: false,
    policyRequired: true,
    requests: [],
    destinations: [],
    isOwner({ userId, generation }) {
      return userId === mock.tokenUserId && generation === mock.generation;
    },
    async fetchDocs() {
      mock.reads++;
      if (mock.docsFailure) throw new TestApiError(503);
      return { id: 100, docs_missing: [], osago_photo_required: mock.policyRequired };
    },
    fetchPhoto(mode, signal) {
      assert.equal(mode, "taxi");
      return new Promise((resolve, reject) => mock.requests.push({ signal, resolve, reject }));
    },
  };
  return mock;
}

function start(Screen) {
  const root = mount(Screen);
  let inner;
  let key;
  const render = () => {
    globalThis.__sh = root.state;
    const entry = root.render();
    if (typeof entry?.type !== "function") {
      inner?.unmount();
      inner = undefined;
      return entry;
    }
    if (!inner || entry.key !== key) {
      inner?.unmount();
      key = entry.key;
      inner = mount(entry.type, entry.props);
    }
    globalThis.__sh = inner.state;
    return inner.render();
  };
  render();
  return {
    render,
    settle() {
      const current = inner ?? root;
      globalThis.__sh = current.state;
      return current.settle();
    },
    unmount() {
      inner?.unmount();
      root.unmount();
    },
  };
}

const ru = {
  loading: "Проверяем статус фотоконтроля…",
  error: "Не удалось загрузить статус фотоконтроля.",
  retry: "Повторить",
  retryLabel: "Повторить загрузку статуса фотоконтроля",
  passed: "Фотоконтроль пройден",
};
const ba = {
  loading: "Фотоконтроль хәлен тикшерәбеҙ…",
  error: "Фотоконтроль хәлен йөкләп булманы.",
  retry: "Ҡабатлау",
  retryLabel: "Ҡабатлау — фотоконтроль хәлен йөкләү",
  passed: "Фотоконтроль үтелгән",
};

fixture();
const RussianScreen = await bundle("ru");
const BashkirScreen = await bundle("ba");
for (const [lang, labels, Screen] of [["ru", ru, RussianScreen], ["ba", ba, BashkirScreen]]) {
  await check.test(`${lang}: ошибка фото видна, повтор загружает только фото, карточка открывается`, async () => {
    const mock = fixture();
    const screen = start(Screen);
    try {
      const pending = await screen.settle();
      assert.ok(all(pending).some((node) => node.props.className === "docs-hero"));
      assert.equal(policyPhoto(pending)?.props.app.osago_photo_required, true);
      mock.requests[0].reject(lang === "ru" ? new TestApiError(503) : new TypeError("Без сети"));
      const failed = await screen.settle();
      assert.equal(text(byRole(failed, "alert")), labels.error);
      assert.equal(policyPhoto(failed)?.props.app.osago_photo_required, true);
      assert.equal(text(byRole(pending, "status")), labels.loading);
      const retry = photoRetry(failed);
      assert.equal(text(retry), labels.retry);
      assert.equal(retry.props["aria-label"], labels.retryLabel);
      assert.ok(retry.props["aria-label"].includes(text(retry)));
      assert.equal(retry.props.type, "button");
      retry.props.onClick();
      const retrying = await screen.settle();
      assert.equal(text(byRole(retrying, "status")), labels.loading);
      assert.equal(byRole(retrying, "alert"), undefined);
      assert.equal(photoCard(retrying), undefined);
      const pendingRetry = photoRetry(retrying);
      assert.equal(text(pendingRetry), labels.retry);
      assert.equal(pendingRetry.props["aria-disabled"], true);
      assert.notEqual(pendingRetry.props.disabled, true);
      pendingRetry.props.onClick();
      assert.equal(mock.reads, 1);
      assert.equal(mock.requests.length, 2);
      mock.requests[1].resolve(ready);
      const resolved = await screen.settle();
      assert.equal(policyPhoto(resolved)?.props.app.osago_photo_required, true);
      const card = photoCard(resolved);
      assert.ok(text(card).includes(labels.passed));
      card.props.onClick();
      assert.deepEqual(mock.destinations, ["/car-photo"]);
    } finally { screen.unmount(); }
  });
}

await check.test("AbortError с активным сигналом завершает загрузку и сохраняет кнопку повтора", async () => {
  const mock = fixture();
  const screen = start(RussianScreen);
  try {
    const interrupted = new DOMException("Прервано чтение", "AbortError");
    assert.equal(mock.requests[0].signal.aborted, false);
    mock.requests[0].reject(interrupted);
    const error = await screen.settle();
    assert.equal(text(byRole(error, "alert")), ru.error);
    photoRetry(error).props.onClick();
    mock.requests[1].reject(interrupted);
    const retryError = await screen.settle();
    assert.equal(text(byRole(retryError, "alert")), ru.error);
    assert.equal(photoRetry(retryError).props["aria-disabled"], false);
    photoRetry(retryError).props.onClick();
    assert.equal(mock.requests.length, 3);
  } finally { screen.unmount(); }
});

for (const outcome of ["enabled: false", 403, 404]) {
  await check.test(`${outcome}: фотоконтроль скрывается без ошибки`, async () => {
    const mock = fixture();
    const screen = start(RussianScreen);
    try {
      if (typeof outcome === "number") mock.requests[0].reject(new TestApiError(outcome));
      else mock.requests[0].resolve({ enabled: false });
      const tree = await screen.settle();
      assert.ok(all(tree).some((node) => node.props.className === "docs-hero"));
      assert.equal(byRole(tree, "status"), undefined);
      assert.equal(byRole(tree, "alert"), undefined);
      assert.equal(photoCard(tree), undefined);
      assert.equal(photoRetry(tree), undefined);
    } finally { screen.unmount(); }
  });
}

await check.test("общий повтор убирает прежний результат фото до нового ответа", async () => {
  const mock = fixture();
  mock.docsFailure = true;
  const screen = start(RussianScreen);
  try {
    mock.requests[0].resolve(ready);
    const failed = await screen.settle();
    mock.docsFailure = false;
    appRetry(failed)();
    const pending = await screen.settle();
    assert.equal(photoCard(pending), undefined);
    assert.equal(text(byRole(pending, "status")), ru.loading);
    assert.equal(mock.reads, 2);
    assert.equal(mock.requests.length, 2);
    mock.requests[1].reject(new TestApiError(503));
    assert.equal(text(byRole(await screen.settle(), "alert")), ru.error);
  } finally { screen.unmount(); }
});

await check.test("один клик по ошибке принимает одну попытку, удержанная кнопка не дублирует GET", async () => {
  const mock = fixture();
  const screen = start(RussianScreen);
  try {
    mock.requests[0].reject(new TestApiError(503));
    const control = photoRetry(await screen.settle());
    assert.ok(control, "Photo error should have its own explicit Retry button");
    const retry = control.props.onClick;
    retry();
    retry();
    await screen.settle();
    assert.equal(mock.requests.length, 2);
    mock.requests[1].resolve(blocked);
    assert.ok(text(photoCard(await screen.settle())).includes("Заказы на паузе"));
    retry();
    assert.equal(mock.requests.length, 2);
  } finally { screen.unmount(); }
});

for (const oldResult of [ready, new TestApiError(503)]) {
  await check.test("общий повтор отменяет старое фото; поздний ответ не меняет свежий блок", async () => {
    const mock = fixture();
    mock.docsFailure = true;
    const screen = start(RussianScreen);
    try {
      const failed = await screen.settle();
      mock.docsFailure = false;
      appRetry(failed)();
      await screen.settle();
      assert.equal(mock.requests.length, 2);
      assert.equal(mock.requests[0].signal.aborted, true);
      mock.requests[1].resolve(blocked);
      const latest = text(photoCard(await screen.settle()));
      assert.ok(latest.includes("Заказы на паузе"));
      if (oldResult instanceof Error) mock.requests[0].reject(oldResult);
      else mock.requests[0].resolve(oldResult);
      const tree = await screen.settle();
      assert.equal(text(photoCard(tree)), latest);
      assert.equal(byRole(tree, "alert"), undefined);
    } finally { screen.unmount(); }
  });
}

for (const nextUserId of [1, 2]) {
  await check.test(`смена поколения с владельцем ${nextUserId}: старый статус и поздний ответ скрыты`, async () => {
    const mock = fixture();
    const screen = start(RussianScreen);
    try {
      mock.requests[0].resolve(ready);
      assert.ok(text(photoCard(await screen.settle())).includes(ru.passed));
      mock.generation = "second";
      mock.userId = mock.tokenUserId = nextUserId;
      assert.equal(photoCard(screen.render()), undefined);
      const pending = await screen.settle();
      assert.equal(text(byRole(pending, "status")), ru.loading);
      assert.equal(mock.requests[1].signal.aborted, false);

      mock.tokenUserId = 3;
      mock.requests[1].resolve(ready);
      const afterSessionChange = await screen.settle();
      assert.equal(photoCard(afterSessionChange), undefined);
      assert.equal(byRole(afterSessionChange, "alert"), undefined);

      mock.userId = 3;
      screen.render();
      mock.requests[2].resolve(blocked);
      assert.ok(text(photoCard(await screen.settle())).includes("Заказы на паузе"));
    } finally { screen.unmount(); }
  });
}

await check.test("старый показанный переход недействителен после смены владельца", async () => {
  const mock = fixture();
  const screen = start(RussianScreen);
  try {
    mock.requests[0].resolve(ready);
    const card = photoCard(await screen.settle());
    assert.ok(card);
    mock.generation = "replacement";
    mock.userId = mock.tokenUserId = 73;
    card.props.onClick();
    assert.deepEqual(mock.destinations, []);
    screen.render();
    assert.equal(photoCard(await screen.settle()), undefined);
    mock.requests[1].resolve(blocked);
    const fresh = photoCard(await screen.settle());
    assert.ok(fresh);
    card.props.onClick();
    fresh.props.onClick();
    assert.deepEqual(mock.destinations, ["/car-photo"]);
  } finally { screen.unmount(); }
});

await check.test("повреждённый ответ не выдаётся за отключённый или пройденный контроль", async () => {
  const mock = fixture();
  const screen = start(RussianScreen);
  try {
    mock.requests[0].resolve({ enabled: true, required: "false" });
    const tree = await screen.settle();
    assert.equal(photoCard(tree), undefined);
    assert.equal(text(byRole(tree, "alert")), ru.error);
  } finally { screen.unmount(); }
});

await check.test("уход с экрана отменяет запрос фото, поздний ответ не виден на новом экране", async () => {
  const mock = fixture();
  const leaving = start(RussianScreen);
  leaving.unmount();
  assert.equal(mock.requests[0].signal?.aborted, true);
  const screen = start(RussianScreen);
  try {
    mock.requests[0].resolve(blocked);
    const pending = await screen.settle();
    assert.equal(photoCard(pending), undefined);
    assert.equal(text(byRole(pending, "status")), ru.loading);
    mock.requests[1].resolve(ready);
    assert.ok(text(photoCard(await screen.settle())).includes(ru.passed));
  } finally { screen.unmount(); }
});

check.done();
