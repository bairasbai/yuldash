import assert from "node:assert/strict";
import { resolve } from "node:path";
import { ROOT, all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const source = resolve(process.argv[2] ?? resolve(ROOT, "src/screens"), "AdminTaxiScreen.tsx");
const office = url => ({
  id: 31, status: "pending", name: "Синтетическая заявка", birth_date: "",
  permit_number: "", permit_photo_url: url, review_version: "synthetic-review-1",
});

class TestApiError extends Error {}

async function withPreview(scenario) {
  const fixture = {
    generation: "anonymous-test-a",
    token: "synthetic-token",
    list: [],
    documents: [],
    commands: [],
    revoked: [],
    request(collection, args) {
      return new Promise((resolve, reject) => collection.push({ ...args, resolve, reject }));
    },
  };
  globalThis.taxiDocFixture = fixture;
  globalThis.taxiDocTestError = TestApiError;
  const savedFetch = globalThis.fetch;
  const savedRevoke = URL.revokeObjectURL;
  globalThis.fetch = () => { throw new Error("Настоящий fetch запрещён"); };
  URL.revokeObjectURL = url => fixture.revoked.push(url);
  const live = [];
  let root;
  let listOuter;
  let list;
  let listKey;
  let docOuter;
  let doc;
  let docKey;

  function render(harness) {
    globalThis.__sh = harness.state;
    return harness.render();
  }

  function begin(component, props) {
    const result = mount(component, props);
    live.push(result);
    render(result);
    return result;
  }

  function release(harness) {
    if (harness?.state.mounted) harness.unmount();
  }

  async function refresh(harness) {
    globalThis.__sh = harness.state;
    await harness.settle();
  }

  function syncList() {
    const wrapper = render(listOuter);
    if (typeof wrapper.type !== "function" || !wrapper.props?.generation) {
      list = listOuter;
      return;
    }
    if (list && listKey === wrapper.key) return;
    release(list);
    listKey = wrapper.key;
    list = begin(wrapper.type, wrapper.props);
  }

  function showDocument(url) {
    if (!docOuter) {
      const child = all(list.tree).find(node => typeof node.type === "function" && node.props?.url);
      assert.ok(child, "предпросмотр документа есть в карточке");
      docOuter = begin(child.type, { ...child.props, url });
    }
    docOuter.props = { ...docOuter.props, url };
    const view = render(docOuter);
    if (typeof view.type !== "function" || !view.props?.url) {
      doc = docOuter;
      return;
    }
    if (doc && docKey === view.key) return;
    release(doc);
    docKey = view.key;
    doc = begin(view.type, view.props);
  }

  try {
    const Screen = await bundleComponent(source, {
      mocks: {
        "react-router-dom": "export const useNavigate=()=>()=>{};",
        "/api/client": [
          "export const API_BASE='https://yuldash.example.invalid';",
          "export const ApiError=globalThis.taxiDocTestError;",
          "export const getSessionGeneration=()=>globalThis.taxiDocFixture.generation;",
          "export const getToken=()=>globalThis.taxiDocFixture.token;",
        ].join("\n"),
        "/api/admin": [
          "const f=()=>globalThis.taxiDocFixture;",
          "export const fetchTaxiApplications=(filter,signal)=>f().request(f().list,{filter,signal});",
          "export const fetchSecureDoc=(url,signal,rasterOnly)=>f().request(f().documents,{url,signal,rasterOnly});",
          "export const approveTaxiApp=(...args)=>{f().commands.push(args);return Promise.resolve({ok:true});};",
          "export const rejectTaxiApp=approveTaxiApp;",
          "export const confirmTaxiClasses=approveTaxiApp;",
          "export const fetchTaxiCities=()=>Promise.resolve([]);",
          "export const upsertTaxiCity=approveTaxiApp;",
          "export const deleteTaxiCity=approveTaxiApp;",
          "export const fetchPretripJournal=()=>Promise.resolve([]);",
        ].join("\n"),
        "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
        "/utils/serverTime": "export const serverDate=()=>null;",
        "/i18n/lang": langMock(),
      },
    });
    root = begin(Screen);
    const apps = all(root.tree).find(node => typeof node.type === "function" && node.type.name === "Applications");
    assert.ok(apps, "поддерево заявок найдено");
    listOuter = begin(apps.type, apps.props);
    syncList();
    fixture.list[0].resolve([office("/secure/docs/first.jpg")]);
    await refresh(list);
    showDocument("/secure/docs/first.jpg");

    await scenario({
      fixture, showDocument, syncList,
      settleDoc: () => refresh(doc),
      settleList: () => refresh(list),
      docTree: () => doc.tree,
      listTree: () => list.tree,
      closeDocument() {
        release(doc);
        if (docOuter !== doc) release(docOuter);
      },
    });
  } finally {
    for (const component of [...live].reverse()) release(component);
    URL.revokeObjectURL = savedRevoke;
    globalThis.fetch = savedFetch;
    delete globalThis.taxiDocFixture;
    delete globalThis.taxiDocTestError;
  }
}

const link = tree => ofType(tree, "a")[0];
const previewError = tree => ofType(tree, "ListedError")[0];

await checks.test("новый адрес сразу скрывает прежний снимок и освобождает ссылку", async () => {
  await withPreview(async ({ fixture, docTree, settleDoc, showDocument }) => {
    fixture.documents[0].resolve("blob:first-synthetic");
    await settleDoc();
    const initialLink = link(docTree());
    assert.equal(initialLink.props.href, "blob:first-synthetic");

    showDocument("https://yuldash.example.invalid/secure/docs/second.jpg");
    assert.equal(link(docTree()), undefined);
    let staleOpenPrevented = false;
    initialLink.props.onClick?.({ preventDefault() { staleOpenPrevented = true; } });
    assert.equal(staleOpenPrevented, true);
    assert.deepEqual(fixture.revoked, ["blob:first-synthetic"]);
    assert.equal(fixture.documents[1].url, "https://yuldash.example.invalid/secure/docs/second.jpg");
    assert.equal(fixture.documents[1].rasterOnly, true);
    fixture.documents[1].resolve("blob:second-synthetic");
    await settleDoc();
    assert.equal(link(docTree()).props.href, "blob:second-synthetic");
  });
});

await checks.test("прежний файл 404 не скрывает загруженный следующий документ", async () => {
  await withPreview(async ({ fixture, docTree, settleDoc, showDocument }) => {
    fixture.documents[0].reject(new Error("doc 404"));
    await settleDoc();
    assert.match(text(docTree()), /нет файла/);

    showDocument("/secure/docs/second.jpg");
    fixture.documents[1].resolve("blob:next-document");
    await settleDoc();
    assert.equal(link(docTree())?.props.href, "blob:next-document");
    assert.doesNotMatch(text(docTree()), /нет файла/);
  });
});

await checks.test("запоздалый blob предыдущего чтения отзывается и не подменяет текущий документ", async () => {
  await withPreview(async ({ fixture, docTree, settleDoc, showDocument }) => {
    showDocument("/secure/docs/new.jpg");
    const [old, fresh] = fixture.documents;
    assert.equal(old.signal.aborted, true);
    fresh.resolve("blob:current-document");
    await settleDoc();
    old.resolve("blob:late-document");
    await settleDoc();
    assert.deepEqual(fixture.revoked, ["blob:late-document"]);
    assert.equal(link(docTree()).props.href, "blob:current-document");
  });
});

for (const status of [401, 403]) {
  await checks.test("ошибка " + status + " показывает отказ в доступе без ссылки", async () => {
    await withPreview(async ({ fixture, docTree, settleDoc }) => {
      fixture.documents[0].reject(new Error("doc " + status));
      await settleDoc();
      assert.match(text(docTree()), /Нет доступа к файлу/);
      assert.doesNotMatch(text(docTree()), /нет файла/);
      assert.equal(link(docTree()), undefined);
      assert.equal(fixture.commands.length, 0);
    });
  });
}

await checks.test("ошибка чтения предлагает только повтор защищённого GET", async () => {
  await withPreview(async ({ fixture, docTree, settleDoc }) => {
    fixture.documents[0].reject(new Error("doc 503"));
    await settleDoc();
    assert.equal(link(docTree()), undefined);
    assert.match(previewError(docTree())?.props.message ?? "", /Не удалось загрузить файл/);
    previewError(docTree()).props.onRetry();
    await settleDoc();
    assert.equal(fixture.documents.length, 2);
    assert.deepEqual(fixture.documents.map(item => item.url), [
      "https://yuldash.example.invalid/secure/docs/first.jpg",
      "https://yuldash.example.invalid/secure/docs/first.jpg",
    ]);
    assert.equal(fixture.commands.length, 0);
  });
});

await checks.test("неудачное декодирование сохраняет ссылку только на текущий полученный файл", async () => {
  await withPreview(async ({ fixture, docTree, settleDoc }) => {
    fixture.documents[0].resolve("blob:unviewable-raster");
    await settleDoc();
    const image = ofType(docTree(), "img")[0];
    assert.equal(typeof image.props.onError, "function");
    image.props.onError();
    await settleDoc();
    assert.match(previewError(docTree()).props.message, /снимок не отображается/);
    const currentLink = link(docTree());
    assert.equal(currentLink.props.href, "blob:unviewable-raster");
    assert.match(text(currentLink), /Открыть файл/);
    previewError(docTree()).props.onRetry();
    let staleOpenPrevented = false;
    currentLink.props.onClick?.({ preventDefault() { staleOpenPrevented = true; } });
    assert.equal(staleOpenPrevented, true);
    await settleDoc();
    assert.deepEqual(fixture.revoked, ["blob:unviewable-raster"]);
    assert.equal(link(docTree()), undefined);
    assert.equal(fixture.documents.length, 2);
    assert.equal(fixture.commands.length, 0);
  });
});

await checks.test("смена сеанса закрывает старые ссылки и обработчики карточки", async () => {
  await withPreview(async ({ fixture, docTree, listTree, settleDoc, settleList, syncList, closeDocument }) => {
    fixture.documents[0].resolve("blob:previous-owner");
    await settleDoc();
    const oldLink = link(docTree());
    const oldApprove = button(listTree(), "Одобрить").props.onClick;
    fixture.generation = "anonymous-test-b";
    let stopped = false;
    oldLink.props.onClick?.({ preventDefault() { stopped = true; } });
    oldApprove();
    assert.equal(stopped, true);
    assert.equal(fixture.commands.length, 0);
    closeDocument();
    syncList();
    assert.equal(fixture.list.length, 2);
    fixture.list[1].resolve([]);
    await settleList();
    assert.doesNotMatch(text(listTree()), /Синтетическая заявка/);
    assert.deepEqual(fixture.revoked, ["blob:previous-owner"]);
  });
});

checks.done();
