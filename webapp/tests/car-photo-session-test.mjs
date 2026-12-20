import assert from "node:assert/strict";
import { resolve } from "node:path";
import { ROOT, all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const screens = process.argv[2] ?? resolve(ROOT, "src/screens");
const slot = (code, url = null) => ({
  code, url, verdict: url ? "ok" : null, ru: code, ba: code,
  hint_ru: "Сними кадр", hint_ba: "Кадр төшөр",
});
const details = (mode, stage, slots = [slot("front", "mock-front")]) => ({
  mode, stage, enabled: true, required: true, status: "waiting", id: 15, seq: 1,
  slots, missing: slots.filter(row => !row.url).map(row => row.code),
});
class TestApiError extends Error {}

async function withScreen(scenario) {
  const fixture = {
    generation: "synthetic-owner-a",
    mode: "taxi",
    reads: [],
    writes: [],
    previews: [],
    request(items, details) {
      return new Promise((resolve, reject) => items.push({ ...details, resolve, reject }));
    },
  };
  let root;
  let screen;
  let key;
  const thumbs = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => { throw new Error("Настоящий fetch запрещён"); };
  globalThis.carPhotoFixture = fixture;
  globalThis.carPhotoTestError = TestApiError;

  function render(target) {
    globalThis.__sh = target.state;
    return target.render();
  }

  async function refresh(target = screen) {
    globalThis.__sh = target.state;
    await target.settle();
  }

  function openScope() {
    const view = render(root);
    if (typeof view.type !== "function" || !view.props?.generation) {
      screen = root;
      return;
    }
    const nextKey = view.key ?? view.props.mode + view.props.generation;
    if (screen && key === nextKey) return;
    screen?.unmount();
    key = nextKey;
    screen = mount(view.type, view.props);
    render(screen);
  }

  function fileInput() {
    const input = ofType(screen.tree, "input").find(node => node.props.type === "file");
    assert.ok(input, "поле камеры видно только на открытой проверке");
    const element = { click() {}, value: "", files: [] };
    if (typeof input.props.ref === "function") input.props.ref(element);
    else input.props.ref.current = element;
    return {
      choose(file) {
        element.files = [file];
        input.props.onChange({ target: element, currentTarget: element });
      },
    };
  }

  function shotTree() {
    const oldList = all(screen.tree).find(node => typeof node.type === "function" && node.props?.slots);
    if (!oldList) return screen.tree;
    const child = mount(oldList.type, oldList.props);
    return render(child);
  }

  try {
    const Screen = await bundleComponent(resolve(screens, "CarPhotoScreen.tsx"), {
      mocks: {
        "react-router-dom": [
          "export const useNavigate=()=>()=>{};",
          "export const useSearchParams=()=>[{get:()=>globalThis.carPhotoFixture.mode}];",
        ].join("\n"),
        "/api/client": [
          "export const ApiError=globalThis.carPhotoTestError;",
          "export const getSessionGeneration=()=>globalThis.carPhotoFixture.generation;",
        ].join("\n"),
        "/api/carphoto": [
          "const f=()=>globalThis.carPhotoFixture;",
          "export const fetchCarPhoto=(mode,signal)=>f().request(f().reads,{mode,signal});",
          "export const uploadCarPhoto=(mode,slot,file,kind,signal)=>f().request(f().writes,{mode,slot,file,kind,signal,operation:'upload'});",
          "export const submitCarPhoto=(mode,kind,signal)=>f().request(f().writes,{mode,kind,signal,operation:'submit'});",
        ].join("\n"),
        "/api/admin": [
          "export function loadSecureDocPreview(url,generation,ready,error){",
          "const item={url,generation,ready,error,disposed:0};",
          "globalThis.carPhotoFixture.previews.push(item);",
          "return ()=>{ item.disposed++; };",
          "}",
          "export function fetchSecureDoc(url,signal){",
          "const f=globalThis.carPhotoFixture;",
          "return f.request(f.previews,{url,signal});",
          "}",
        ].join("\n"),
        "/utils/serverTime": "export const serverDate=()=>null;",
        "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
        "/i18n/lang": langMock(),
      },
    });
    root = mount(Screen);
    openScope();

    await scenario({
      fixture, openScope, refresh, fileInput, shotTree,
      tree: () => screen.tree,
      mountPreview() {
        const node = all(shotTree()).find(item => typeof item.type === "function" && item.props?.url);
        assert.ok(node);
        const child = mount(node.type, node.props);
        thumbs.push(child);
        render(child);
        return child;
      },
    });
  } finally {
    for (const thumb of thumbs) if (thumb.state.mounted) thumb.unmount();
    screen?.unmount();
    if (screen !== root) root?.unmount();
    globalThis.fetch = originalFetch;
    delete globalThis.carPhotoFixture;
    delete globalThis.carPhotoTestError;
  }
}

async function retryFromFailure(fixture, refresh, tree) {
  fixture.reads[0].reject(new TestApiError("synthetic failure"));
  await refresh();
  const retry = button(tree(), "Повторить");
  assert.ok(retry, "ошибка чтения предлагает повторить");
  return retry.props.onClick;
}

await checks.test("поздний ответ такси не подменяет загруженную доставку", async () => {
  await withScreen(async ({ fixture, openScope, refresh, tree }) => {
    fixture.mode = "courier";
    openScope();
    fixture.reads[1].resolve(details("courier", "slow"));
    await refresh();
    fixture.reads[0].resolve(details("taxi", "blocked"));
    await refresh();
    assert.equal(fixture.reads[0].signal.aborted, true);
    assert.match(text(tree()), /Заказы уходят другим/);
    assert.doesNotMatch(text(tree()), /Заказы на паузе/);
  });
});

await checks.test("при повторном GET прежний поздний результат не применяется", async () => {
  await withScreen(async ({ fixture, refresh, tree }) => {
    const retry = await retryFromFailure(fixture, refresh, tree);
    retry();
    retry();
    fixture.reads[2].resolve(details("taxi", "slow"));
    await refresh();
    fixture.reads[1].resolve(details("taxi", "blocked"));
    await refresh();
    assert.equal(fixture.reads[1].signal?.aborted, true);
    assert.match(text(tree()), /Заказы уходят другим/);
    assert.doesNotMatch(text(tree()), /Заказы на паузе/);
  });
});

await checks.test("старый выбор файла после смены проверки не начинает загрузку", async () => {
  await withScreen(async ({ fixture, refresh, fileInput, shotTree, tree }) => {
    const retry = await retryFromFailure(fixture, refresh, tree);
    retry();
    fixture.reads[1].resolve(details("taxi", "slow"));
    await refresh();
    const input = fileInput();
    const shot = all(shotTree()).find(node => node.type === "button" && node.props["aria-label"]?.startsWith("front."));
    assert.ok(shot);
    shot.props.onClick();
    retry();
    fixture.reads[2].resolve({ ...details("taxi", "slow"), id: 16, seq: 2 });
    await refresh();

    const next = fileInput();
    const nextShot = all(shotTree()).find(node => node.type === "button" && node.props["aria-label"]?.startsWith("front."));
    assert.ok(nextShot);
    nextShot.props.onClick();

    input.choose({ name: "synthetic-old.jpg" });
    assert.equal(fixture.writes.length, 0);
    next.choose({ name: "synthetic-current.jpg" });
    assert.deepEqual(fixture.writes.map(write => [write.slot, write.file.name]), [["front", "synthetic-current.jpg"]]);
    fixture.writes[0].resolve({ ok: true });
    await refresh();
    fixture.reads[3].resolve(details("taxi", "slow"));
    await refresh();
  });
});

await checks.test("старый submit после чтения проверки с недостающим фото не отправляется", async () => {
  await withScreen(async ({ fixture, refresh, tree }) => {
    const retry = await retryFromFailure(fixture, refresh, tree);
    retry();
    fixture.reads[1].resolve(details("taxi", "slow"));
    await refresh();
    const storedSend = button(tree(), "Отправить на проверку").props.onClick;
    retry();
    fixture.reads[2].resolve(details("taxi", "slow", [slot("rear")]));
    await refresh();
    storedSend();
    assert.equal(fixture.writes.length, 0);
    assert.equal(button(tree(), "Отправить на проверку").props.disabled, true);
  });
});

await checks.test("подтверждённая отправка перечитывает пересекающийся GET и не оставляет загрузку", async () => {
  await withScreen(async ({ fixture, refresh, tree }) => {
    const retry = await retryFromFailure(fixture, refresh, tree);
    retry();
    fixture.reads[1].resolve(details("taxi", "slow"));
    await refresh();
    const send = button(tree(), "Отправить на проверку").props.onClick;
    send();
    send();
    assert.equal(fixture.writes.length, 1);

    retry();
    fixture.writes[0].resolve({ ...details("taxi", "ok"), status: "review" });
    await refresh();
    assert.equal(fixture.reads[2].signal?.aborted, true);
    assert.equal(fixture.reads.length, 4);
    fixture.reads[3].resolve({ ...details("taxi", "ok"), status: "review" });
    await refresh();
    fixture.reads[2].resolve(details("taxi", "blocked"));
    await refresh();
    assert.match(text(tree()), /Кадры у нас/);
    assert.doesNotMatch(text(tree()), /Заказы на паузе/);
    assert.equal(button(tree(), "Отправить на проверку"), undefined);
  });
});

await checks.test("смена аккаунта отменяет прежнюю запись и её последующее чтение", async () => {
  await withScreen(async ({ fixture, openScope, refresh, tree }) => {
    fixture.reads[0].resolve(details("taxi", "slow"));
    await refresh();
    const send = button(tree(), "Отправить на проверку").props.onClick;
    send();
    fixture.generation = "synthetic-owner-b";
    openScope();
    fixture.reads[1]?.resolve(details("taxi", "ok"));
    fixture.writes[0].resolve(details("taxi", "blocked"));
    await refresh();
    send();
    assert.equal(fixture.writes[0].signal?.aborted, true);
    assert.equal(fixture.writes.length, 1);
    assert.equal(fixture.reads.length, 2);
    assert.doesNotMatch(text(tree()), /Заказы на паузе/);
  });
});

await checks.test("миниатюра запрашивается от текущего владельца и закрывает свою ссылку", async () => {
  await withScreen(async ({ fixture, refresh, mountPreview }) => {
    fixture.reads[0].resolve(details("taxi", "slow"));
    await refresh();
    const thumb = mountPreview();
    assert.deepEqual(fixture.previews.map(item => [item.url, item.generation]), [["mock-front", "synthetic-owner-a"]]);
    fixture.previews[0].ready("blob:synthetic-front");
    await refresh(thumb);
    assert.equal(ofType(thumb.tree, "img")[0].props.src, "blob:synthetic-front");
    thumb.unmount();
    assert.equal(fixture.previews[0].disposed, 1);
  });
});

checks.done();
