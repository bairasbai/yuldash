// Проверка черновиков форм на собранном модуле.
const store = new Map();
globalThis.localStorage = {
  get length() { return store.size; },
  key: (i) => [...store.keys()][i] ?? null,
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

const d = await import("./.bundles/draft-bundle.mjs");

let bad = 0;
const check = (ok, label, extra = "") => {
  if (!ok) bad++;
  console.log(`${ok ? "✓" : "✗"} ${label}${extra ? "   " + extra : ""}`);
};

const KEY = "taxi-application";
const P = "yuldash.draft." + KEY;

// --- 1. Текущая анкета хранит только характеристики машины ---
const privateValues = {
  inn: "027812345678", permit: "АА-123", birth: "1980-02-01", permitUrl: "/secure/docs/fixture",
  osagoUrl: "/secure/docs/another", selfieUrl: "/secure/docs/selfie", draftReview: "fake-review",
};
d.writeDraft(KEY, { ...privateValues, carClass: "comfort", carAc: false, unresolvedUploads: ["selfie", "/secure/docs/fixture"] });
const written = JSON.parse(store.get(P));
check(JSON.stringify(written.data) === JSON.stringify({ carClass: "comfort", carAc: false, unresolvedUploads: ["selfie"] }),
  "сохраняются характеристики и признак незавершённой загрузки, без личных полей и ссылок");
check(JSON.stringify(d.readDraft(KEY)) === JSON.stringify(written.data),
  "чтение возвращает только записанные характеристики");

// Старый формат очищается без продления срока и без переноса в другой сеанс.
const at = Date.now() - 2 * 24 * 3600 * 1000;
store.set(P, JSON.stringify({ at, session: "", data: { ...privateValues, carClass: "economy", carYear: "2020" } }));
check(JSON.stringify(d.readDraft(KEY)) === JSON.stringify({ carClass: "economy", carYear: "2020" }),
  "старый черновик восстанавливает только характеристики машины");
const migrated = JSON.parse(store.get(P));
check(migrated.at === at && migrated.session === "" && !("inn" in migrated.data) && !("permitUrl" in migrated.data),
  "лишние поля удалены без изменения срока и сеанса");
for (const session of ["another-session", undefined]) {
  store.set(P, JSON.stringify({ at, session, data: { ...privateValues, carClass: "economy" } }));
  check(d.readDraft(KEY) === null, "черновик другого сеанса или без сеанса не восстанавливается");
  const stripped = JSON.parse(store.get(P));
  check(stripped.at === at && stripped.session === session && JSON.stringify(stripped.data) === '{"carClass":"economy"}',
    "старые личные поля удаляются без присвоения чужого черновика");
}

// --- 2. Пустого черновика нет ---
check(d.readDraft("никогда-не-было") === null, "пустой ключ → null");

// --- 3. Протухший (старше недели) не отдаётся и вычищается ---
store.set(P, JSON.stringify({ at: Date.now() - 8 * 24 * 3600 * 1000, session: "", data: { inn: "старое" } }));
check(d.readDraft(KEY) === null, "черновику больше недели → не подставляем");
check(!store.has(P), "и он сразу вычищен из хранилища");

// --- 4. Повреждённый черновик не роняет форму ---
store.set(P, "{это не json");
check(d.readDraft(KEY) === null && !store.has(P), "повреждённый черновик удаляется и не мешает форме");
store.set(P, JSON.stringify({ data: { inn: "без метки времени" } }));
check(d.readDraft(KEY) === null && !store.has(P), "черновик без метки времени удаляется");

const unfiltered = JSON.stringify({ at, session: "", data: { ...privateValues, carYear: "2010" } });
const replaced = JSON.stringify({ at, session: "another-session", data: { carYear: "2024" } });
store.set(P, unfiltered);
const normalStorage = globalThis.localStorage;
let reads = 0;
globalThis.localStorage = { ...normalStorage, getItem(name) {
  if (name === P && ++reads === 2) store.set(P, replaced);
  return normalStorage.getItem(name);
} };
const discarded = d.readDraft(KEY);
globalThis.localStorage = normalStorage;
check(discarded === null && store.get(P) === replaced,
  "очистка не восстанавливает и не перезаписывает уже изменённый в другой вкладке черновик");

// --- 5. clearDraft стирает своё и только своё ---
d.writeDraft(KEY, { carYear: "2020" });
d.writeDraft("create-ride", { from: "Уфа" });
store.set("yuldash.token", "не-трогать");
d.clearDraft(KEY);
check(d.readDraft(KEY) === null, "clearDraft стёр свой черновик");
check(d.readDraft("create-ride") !== null, "чужой черновик уцелел");
check(store.get("yuldash.token") === "не-трогать", "токен не тронут");

// --- 6. Выход из аккаунта стирает ВСЕ черновики, но не токен ---
d.writeDraft(KEY, { carColor: "Белый" });
d.writeDraft("courier-application", { fullName: "чужое имя" });
d.clearAllDrafts();
check(
  d.readDraft(KEY) === null && d.readDraft("create-ride") === null && d.readDraft("courier-application") === null,
  "выход стёр все черновики"
);
check(store.get("yuldash.token") === "не-трогать", "токен и прочее уцелели");

// --- 7. Хранилище недоступно (приватный режим Safari) — не падаем ---
const broken = {
  get length() { throw new Error("SecurityError"); },
  key: () => { throw new Error("SecurityError"); },
  getItem: () => { throw new Error("SecurityError"); },
  setItem: () => { throw new Error("SecurityError"); },
  removeItem: () => { throw new Error("SecurityError"); },
};
const real = globalThis.localStorage;
globalThis.localStorage = broken;
let crashed = false;
try {
  d.writeDraft(KEY, { carYear: "2020" });
  d.readDraft(KEY);
  d.clearDraft(KEY);
  d.clearAllDrafts();
} catch {
  crashed = true;
}
globalThis.localStorage = real;
check(!crashed, "запрет хранилища не роняет экран");

const beforeMigration = JSON.stringify({ at, session: "", data: { ...privateValues, carYear: "2020" } });
store.set(P, beforeMigration);
globalThis.localStorage = { ...real, setItem() { throw new Error("SecurityError"); } };
check(d.readDraft(KEY) === null && store.get(P) === beforeMigration,
  "отказ записи при очистке не выдаёт личные данные форме");
globalThis.localStorage = real;

console.log(bad === 0 ? "\nВСЁ СОШЛОСЬ" : `\nПРОВАЛЕНО: ${bad}`);
process.exit(bad === 0 ? 0 : 1);
