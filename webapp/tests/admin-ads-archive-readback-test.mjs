import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const ad = { id: "11", title: "Синтетический Founder", partner: "Тест", text: "Описание", plan: "founder",
  status: "pending_review", erid: "fixture-marker", placements: [], cities: [], paid: false };
const other = { ...ad, id: "12", title: "Синтетическое второе", plan: "standard", status: "active" };
const replacement = { ...other, id: "13", title: "Синтетическая карточка с края страницы" };
const adminA = { generation: "mock-owner-a", userId: 21 };
const adminB = { generation: "mock-owner-b", userId: 22 };
const notice = /Не удалось уточнить, ушло ли объявление в архив/u;

class ApiError extends Error {
  constructor(status, code = "") { super("Синтетический HTTP " + status); this.status = status; this.code = code; }
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function matchingButton(tree, label) {
  const node = button(tree, label);
  assert.ok(node, "Кнопка не найдена: " + label);
  return node;
}

async function withAds(run) {
  const oldHarness = globalThis.__sh;
  const oldFetch = globalThis.fetch;
  globalThis.fetch = () => { throw new Error("Реальные запросы запрещены"); };
  const f = {
    owner: adminA, apiError: ApiError, reads: [], stats: [], archives: [], writes: [], actions: [], formWrites: [], formGate: null, gate: null,
    read(list, signal) {
      const request = { ...deferred(), signal, owner: this.owner };
      this[list].push(request);
      return request.promise;
    },
    async archive(id, owner, allowAttempt) {
      const request = { ...deferred(), id, owner };
      this.archives.push(request);
      if (this.gate) await this.gate.promise;
      if (allowAttempt && !await allowAttempt()) throw new ApiError(409, "command_scope_changed");
      this.writes.push(request);
      return request.promise;
    },
    async saveForm(...args) {
      this.formWrites.push(args);
      if (this.formGate) await this.formGate.promise;
    },
    action(kind, id) {
      const request = { ...deferred(), kind, id };
      this.actions.push(request);
      return request.promise;
    },
  };
  globalThis.adsQueueTest = f;
  const mounts = [];
  let wrapper;
  let screen;
  let screenKey;
  let editor;
  let editorKey;
  try {
    const Ads = await bundleComponent("src/screens/AdminAdsScreen.tsx", { real: ["/utils/format"], mocks: {
      "react-router-dom": "export const useNavigate=()=>()=>{};",
      "/api/client": [
        "const f=()=>globalThis.adsQueueTest;",
        "export const ApiError=f().apiError, getAccountSession=()=>f().owner, getSessionGeneration=()=>f().owner.generation;",
        "export const isAccountSession=owner=>owner.generation===f().owner.generation&&owner.userId===f().owner.userId;",
      ].join("\n"),
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/i18n/lang": langMock(),
      "/api/admin": [
        "const f=()=>globalThis.adsQueueTest;",
        'export const fetchAdminAds=(signal)=>f().read("reads",signal), fetchAdStats=(signal)=>f().read("stats",signal);',
        'export const adminCreateAd=body=>f().saveForm(body), adminUpdateAd=(...args)=>f().saveForm(...args);',
        'export const archiveAd=(...args)=>f().archive(...args), approveAd=id=>f().action("approve",id), rejectAd=id=>f().action("reject",id), setAdStatus=id=>f().action("status",id);',
      ].join("\n"),
    } });
    const ui = {
      get tree() { return screen.tree; },
      get editor() { return editor; },
      async draw() {
        wrapper ??= mount(Ads);
        globalThis.__sh = wrapper.state;
        wrapper.render();
        const { type, key, props } = wrapper.tree;
        if (typeof type === "function" && (!screen || key !== screenKey)) {
          if (screen !== wrapper) screen?.unmount();
          editor?.unmount();
          editor = undefined;
          screen = mount(type, props);
          screenKey = key;
        }
        screen ??= wrapper;
        globalThis.__sh = screen.state;
        screen.render();
        await screen.settle();
        const form = all(screen.tree).find(node => node.props?.founderFull !== undefined);
        if (!form || form.key !== editorKey) {
          editor?.unmount();
          editor = undefined;
        }
        if (form) {
          editor ??= mount(form.type, form.props);
          editorKey = form.key;
          editor.props = form.props;
          globalThis.__sh = editor.state;
          editor.render();
          await editor.settle();
        }
      },
      card(id = ad.id) {
        const node = all(screen.tree).find(candidate => candidate.props?.ad?.id === id);
        assert.ok(node, "Рекламная карточка отсутствует: " + id);
        return node;
      },
      cardButton(label, id = ad.id) {
        const { type, props } = ui.card(id);
        const card = mount(type, props);
        mounts.push(card);
        card.render();
        return matchingButton(card.tree, label);
      },
      async formDone() {
        matchingButton(ui.tree, "Создать").props.onClick();
        await ui.draw();
        const form = all(ui.tree).find(node => node.props?.founderFull !== undefined);
        assert.ok(form, "Форма не открылась");
        return form.props.onDone;
      },
      select(filter) {
        const [chips] = ofType(ui.tree, "AdminFilterChips");
        chips.props.onChange(filter);
      },
      async reply(index, items, used, cardStats = {}) {
        assert.ok(f.reads[index], "Не начато чтение списка #" + index);
        f.reads[index].resolve({ items, founder_used: used, founder_limit: 10 });
        f.stats[index]?.resolve(cardStats);
        await ui.draw();
      },
    };
    await ui.draw();
    await ui.reply(0, [ad, other], 10);
    await run(ui, f);
  } finally {
    for (const view of mounts) view.unmount();
    editor?.unmount();
    if (screen !== wrapper) screen?.unmount();
    wrapper?.unmount();
    delete globalThis.adsQueueTest;
    globalThis.fetch = oldFetch;
    globalThis.__sh = oldHarness;
  }
}

async function inspectRequests() {
  await new Promise(resolve => setImmediate(resolve));
}

function launchArchive(ui, id = ad.id) {
  const archive = ui.cardButton("Удалить", id);
  assert.equal(Boolean(archive.props.disabled), false);
  return archive.props.onClick();
}

await checks.test("новый список и новая статистика сохраняются после позднего ответа", async () => {
  await withAds(async (ui, f) => {
    const done = await ui.formDone();
    done();
    f.reads[1].reject(new ApiError(503));
    await ui.draw();
    const [error] = ofType(ui.tree, "ListedError");
    error.props.onRetry();
    error.props.onRetry();
    assert.equal(f.reads.length, 4);
    assert.equal(f.reads[2].signal?.aborted, true);
    assert.equal(f.stats[2].signal?.aborted, true);
    await ui.reply(3, [ad], 8, { [ad.id]: { impressions: 8, clicks: 3 } });
    await ui.reply(2, [ad, other], 10, { [ad.id]: { impressions: 99, clicks: 44 } });
    assert.match(text(ui.tree), /Founder 8\/10/u);
    assert.equal(ui.card().props.stat.impressions, 8);
  });
});

await checks.test("точный ответ архива отменяет старое чтение и берёт карточки и Founder у сервера", async () => {
  await withAds(async (ui, f) => {
    const done = await ui.formDone();
    const handler = ui.cardButton("Удалить").props.onClick;
    const archive = handler();
    void handler();
    await inspectRequests();
    assert.equal(f.writes.length, 1);
    done();
    const obsolete = f.reads[1];
    f.writes[0].resolve({ ok: true });
    await archive;
    await ui.draw();
    assert.equal(f.reads.length, 3);
    assert.equal(obsolete.signal.aborted, true);
    const page = Array.from({ length: 198 }, (_, n) => ({ ...other, id: String(1000 + n) }));
    await ui.reply(2, [other, ...page, replacement], 3);
    await ui.reply(1, [ad, other], 10);
    assert.match(text(ui.tree), /Founder 3\/10/u);
    assert.equal(all(ui.tree).filter(node => node.props?.ad).length, 200);
    assert.ok(ui.card(replacement.id));
  });
});

for (const outcome of ["malformed", "uncertain"]) {
  await checks.test("исход не подтверждён: фильтр и ручное чтение не разрешают повторный DELETE (" + outcome + ")", async () => {
    await withAds(async (ui, f) => {
      const archive = launchArchive(ui);
      await inspectRequests();
      assert.equal(f.writes.length, 1);
      if (outcome === "malformed") f.writes[0].resolve({ ok: false });
      else f.writes[0].reject(new ApiError(503));
      await archive;
      await ui.draw();
      assert.equal(f.reads.length, 1);
      assert.match(text(ui.tree), notice);
      ui.select("active");
      await ui.draw();
      ui.select("");
      await ui.draw();
      const archiveAgain = ui.cardButton("Удалить");
      assert.equal(archiveAgain.props.disabled, true);
      void archiveAgain.props.onClick();
      assert.equal(f.writes.length, 1);
      matchingButton(ui.tree, "Проверить список").props.onClick();
      assert.equal(f.reads.length, 2);
      await ui.reply(1, outcome === "malformed" ? [other] : [ad, other], 7);
      assert.match(text(ui.tree), /Founder 7\/10/u);
      assert.match(text(ui.tree), notice);
      assert.equal(f.writes.length, 1);
      if (outcome === "uncertain") assert.equal(ui.cardButton("Удалить").props.disabled, true);
    });
  });
}

for (const reason of ["filter", "owner"]) {
  await checks.test("после задержки reconcile устаревший DELETE не отправляется (" + reason + ")", async () => {
    await withAds(async (ui, f) => {
      f.gate = deferred();
      const archive = launchArchive(ui);
      assert.equal(f.archives.length, 1);
      if (reason === "filter") {
        ui.select("active");
        ui.select("");
      } else f.owner = adminB;
      f.gate.resolve();
      const mutation = await Promise.race([archive.then(() => "done"), inspectRequests().then(() => "pending")]);
      assert.equal(mutation, "done");
      assert.equal(f.writes.length, 0);
      await ui.draw();
      if (reason === "owner") {
        await ui.reply(1, [replacement], 2);
        assert.equal(ui.card(replacement.id).props.ad.title, replacement.title);
      }
    });
  });
}

await checks.test("позднее чтение не стирает подтверждённое одобрение", async () => {
  await withAds(async (ui, f) => {
    const done = await ui.formDone();
    const approve = ui.cardButton("Одобрить").props.onClick();
    done();
    f.actions[0].resolve({});
    await approve;
    assert.equal(f.reads[1].signal.aborted, true);
    await ui.reply(2, [{ ...ad, status: "active" }, other], 10);
    await ui.reply(1, [ad, other], 10);
    assert.equal(ui.card().props.ad.status, "active");
  });
});

await checks.test("отказ 403 скрывает приватный список и Founder и не вызывает DELETE повторно", async () => {
  await withAds(async (ui, f) => {
    const archive = launchArchive(ui);
    await inspectRequests();
    f.writes[0].reject(new ApiError(403));
    await archive;
    await ui.draw();
    assert.doesNotMatch(text(ui.tree), /Founder 10\/10/u);
    assert.equal(all(ui.tree).filter(node => node.props?.ad).length, 0);
    assert.equal(f.writes.length, 1);
  });
});

await checks.test("одобрение другой карточки сохраняет чтение, нужное после архива", async () => {
  await withAds(async (ui, f) => {
    const second = { ...ad, id: other.id, plan: other.plan };
    const fresh = await ui.formDone();
    fresh();
    await ui.reply(1, [ad, second], 10);
    const archive = launchArchive(ui);
    const approve = ui.cardButton("Одобрить", second.id).props.onClick();
    await inspectRequests();
    f.writes[0].resolve({ ok: true });
    await archive;
    assert.equal(f.reads.length, 3);
    f.actions[0].resolve({});
    await approve;
    assert.equal(f.reads[2].signal.aborted, true);
    await ui.reply(3, [{ ...second, status: "active" }, replacement], 4);
    await ui.reply(2, [second, replacement], 4);
    assert.match(text(ui.tree), /Founder 4\/10/u);
    assert.equal(ui.card(second.id).props.ad.status, "active");
    assert.equal(all(ui.tree).some(node => node.props?.ad?.id === ad.id), false);
    assert.equal(f.writes.length, 1);
  });
});

await checks.test("испорченное чтение не подтверждает архив, после повтора карта всё ещё защищена", async () => {
  await withAds(async (ui, f) => {
    const archive = launchArchive(ui);
    await inspectRequests();
    f.writes[0].resolve({ ok: "true" });
    await archive;
    await ui.draw();
    matchingButton(ui.tree, "Проверить список").props.onClick();
    f.reads[1].resolve({ items: [ad] });
    await ui.draw();
    const [error] = ofType(ui.tree, "ListedError");
    assert.equal(typeof error.props.onRetry, "function");
    assert.doesNotMatch(text(ui.tree), /Founder/u);
    error.props.onRetry();
    await ui.reply(2, [ad, other], 8);
    assert.match(text(ui.tree), notice);
    assert.equal(ui.cardButton("Удалить").props.disabled, true);
    assert.equal(f.writes.length, 1);
  });
});

await checks.test("позднее подтверждение старого владельца не перечитывает список для нового", async () => {
  await withAds(async (ui, f) => {
    const archive = launchArchive(ui);
    await inspectRequests();
    assert.equal(f.writes.length, 1);
    f.owner = adminB;
    await ui.draw();
    f.writes[0].resolve({ ok: true });
    await archive;
    assert.equal(f.reads.length, 2);
    await ui.reply(1, [replacement], 2);
    assert.match(text(ui.tree), /Founder 2\/10/u);
    assert.doesNotMatch(text(ui.tree), notice);
    assert.ok(ui.card(replacement.id));
  });
});

await checks.test("обёртка архива передаёт DELETE для исходного владельца с one-shot", async () => {
  const original = globalThis.adsCommandTest;
  const calls = [];
  globalThis.adsCommandTest = calls;
  try {
    const archiveAd = await bundleComponent("src/api/admin.ts", { exportName: "archiveAd", mocks: {
      "./client": [
        'export const API_BASE = "", isOwnApiUrl = () => false;',
        'export const apiGet=()=>{}, apiPost=()=>{}, apiDelete=()=>{}, getSessionGeneration=()=>"", getToken=()=>null;',
        'export const apiCommand=(...args)=>{globalThis.adsCommandTest.push(args);return Promise.resolve({ok:true});};',
      ].join("\n"),
    } });
    const allowAttempt = async () => false;
    assert.deepEqual(await archiveAd(ad.id, adminA, allowAttempt), { ok: true });
    assert.deepEqual(calls, [[`/admin/ads/${ad.id}`, adminA, { method: "DELETE", oneShot: true, allowAttempt }]]);
  } finally {
    globalThis.adsCommandTest = original;
  }
});

function draftField(editor, label) {
  const field = ofType(editor.tree, "label").find(node => text(node).includes(label));
  const input = all(field).find(node => node.type === "input" || node.type === "textarea");
  assert.ok(input, "Поле черновика не найдено: " + label);
  return input;
}

async function enterDraft(ui, price) {
  await ui.formDone();
  const editor = ui.editor;
  for (const [label, value] of [
    ["Рекламодатель", "Синтетический рекламодатель"],
    ["Заголовок", "Синтетическое название"],
    ["Текст", "Синтетическое описание"],
    ["erid", "synthetic-erid"],
    ["Цена партнёру", price],
  ]) {
    draftField(editor, label).props.onChange({ target: { value } });
  }
  await ui.draw();
  return editor;
}

for (const result of ["success", "error then retry"]) {
  await checks.test("черновик сохраняется при чтении после архива соседней карточки (" + result + ")", async () => {
    await withAds(async (ui, f) => {
      const price = result === "success" ? "0012,50" : "0000120";
      const editor = await enterDraft(ui, price);
      const archive = launchArchive(ui, other.id);
      await inspectRequests();
      f.writes[0].resolve({ ok: true });
      await archive;
      await ui.draw();
      assert.ok(ui.editor === editor, "Форма осталась смонтирована при незавершённом GET");
      assert.equal(draftField(editor, "Заголовок").props.value, "Синтетическое название");
      assert.equal(draftField(editor, "Цена партнёру").props.value, price);
      assert.equal(matchingButton(editor.tree, "Создать (черновик)").props.disabled, true);
      f.stats[1].reject(new ApiError(503));

      if (result === "success") {
        await ui.reply(1, [ad], 9);
      } else {
        f.reads[1].reject(new ApiError(503));
        await ui.draw();
        assert.ok(ui.editor === editor, "Временная ошибка списка не скрыла черновик");
        const [error] = ofType(ui.tree, "ListedError");
        error.props.onRetry();
        await ui.reply(2, [ad], 9);
      }
      assert.ok(ui.editor === editor);
      assert.equal(draftField(editor, "Рекламодатель").props.value, "Синтетический рекламодатель");
      assert.equal(draftField(editor, "Цена партнёру").props.value, price);
      assert.equal(matchingButton(editor.tree, "Создать (черновик)").props.disabled, result === "success");
      assert.deepEqual(f.formWrites, []);
    });
  });
}

for (const boundary of ["list 401", "stats 403", "owner change"]) {
  await checks.test("закрытая приватная форма не отправляет старый обработчик (" + boundary + ")", async () => {
    await withAds(async (ui, f) => {
      const editor = await enterDraft(ui, "120");
      const save = matchingButton(editor.tree, "Создать (черновик)");
      assert.equal(save.props.disabled, false);
      if (boundary === "owner change") {
        f.owner = adminB;
      } else {
        const archive = launchArchive(ui, other.id);
        await inspectRequests();
        f.writes[0].resolve({ ok: true });
        await archive;
        if (boundary === "list 401") f.reads[1].reject(new ApiError(401));
        else f.stats[1].reject(new ApiError(403));
        await inspectRequests();
      }
      await save.props.onClick();
      assert.deepEqual(f.formWrites, []);
      await ui.draw();
      assert.equal(ui.editor, undefined);
    });
  });
}

async function chooseEdit(ui, id) {
  const edit = ui.cardButton("Изменить", id);
  assert.equal(Boolean(edit.props.disabled), false);
  edit.props.onClick();
  await ui.draw();
  assert.ok(ui.editor);
  assert.equal(ui.editor.props.edit.id, id);
  return ui.editor;
}

function editSave(editor) {
  const control = ofType(editor.tree, "button").find(node => node.props.className?.includes("ads-btn--tall"));
  assert.ok(control);
  return control;
}

for (const outcome of ["resolve", "reject"]) {
  await checks.test("повтор Изменить для того же ID сохраняет цикл отправки (" + outcome + ")", async () => {
    await withAds(async (ui, f) => {
      const editor = await chooseEdit(ui, ad.id);
      const input = draftField(editor, "Заголовок");
      input.props.onChange({ target: { value: "Изменённый синтетический заголовок" } });
      await ui.draw();
      f.formGate = deferred();
      const save = editSave(editor).props.onClick();
      await ui.draw();
      assert.equal(editSave(editor).props.disabled, true);
      assert.equal(await chooseEdit(ui, ad.id), editor);
      assert.equal(draftField(editor, "Заголовок").props.value, "Изменённый синтетический заголовок");
      assert.equal(editSave(editor).props.disabled, true);
      assert.equal(f.formWrites.length, 1);

      if (outcome === "resolve") f.formGate.resolve();
      else f.formGate.reject(new ApiError(503));
      await save;
      await ui.draw();

      if (outcome === "resolve") {
        assert.equal(ui.editor, undefined);
        assert.equal(f.reads.length, 2);
      } else {
        assert.equal(ui.editor, editor);
        assert.match(text(editor.tree), /Синтетический HTTP 503/u);
        assert.equal(editSave(editor).props.disabled, false);
        f.formGate = null;
        await editSave(editor).props.onClick();
        await ui.draw();
        assert.equal(ui.editor, undefined);
      }
      assert.equal(f.formWrites.length, outcome === "resolve" ? 1 : 2);
      assert.ok(f.formWrites.every(args => args[0] === ad.id));
    });
  });
}

await checks.test("другая выбранная карточка получает отдельную форму и свободное сохранение", async () => {
  await withAds(async (ui, f) => {
    const first = await chooseEdit(ui, ad.id);
    f.formGate = deferred();
    const staleSave = editSave(first).props.onClick();
    await ui.draw();
    const second = await chooseEdit(ui, other.id);
    assert.notEqual(second, first);

    f.formGate.resolve();
    await staleSave;
    await ui.draw();
    assert.equal(ui.editor, second);
    assert.equal(draftField(second, "Заголовок").props.value, other.title);
    assert.equal(editSave(second).props.disabled, false);
    assert.equal(f.reads.length, 1);
    assert.equal(f.formWrites.length, 1);
    f.formGate = null;
    await editSave(second).props.onClick();
    await ui.draw();
    assert.equal(ui.editor, undefined);
    assert.deepEqual(f.formWrites.map(args => args[0]), [ad.id, other.id]);
  });
});

checks.done();
