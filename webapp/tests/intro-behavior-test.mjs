import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";
import { createIntroTimeline, introInitialStage, INTRO_LOGO_SETTLE_MS, INTRO_MEANING_MS } from "../src/utils/introTimeline.js";

function clock() {
  let now = 0;
  let next = 0;
  const timers = new Map();
  return {
    timers,
    set(fn, delay) { const id = ++next; timers.set(id, { at: now + delay, fn }); return id; },
    clear(id) { timers.delete(id); },
    advance(to) {
      while (true) {
        const due = [...timers].filter(([, task]) => task.at <= to).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].fn();
      }
      now = to;
    },
  };
}

{
  const reduced = introInitialStage(true);
  assert.equal(reduced.brand, true);
  assert.equal(reduced.underline, true);
  assert.equal(reduced.sloganBa, true);
  assert.equal(reduced.meaningPhase, "before");
  const c = clock();
  let completions = 0;
  const timeline = createIntroTimeline(true, () => assert.fail("reduced motion must not stage animations"), () => completions++, c.set, c.clear);
  c.advance(999);
  assert.equal(completions, 0);
  c.advance(1000);
  timeline.skip();
  assert.equal(completions, 1);
  console.log("✓ reduced motion starts on the final frame and completes once after one second");
}

{
  const c = clock();
  let stage = introInitialStage(false);
  let completions = 0;
  const timeline = createIntroTimeline(false, (patch) => { stage = { ...stage, ...patch }; }, () => completions++, c.set, c.clear);
  assert.equal(INTRO_LOGO_SETTLE_MS, 172);
  assert.equal(INTRO_MEANING_MS, 332);
  c.advance(INTRO_MEANING_MS - 1);
  assert.equal(stage.meaningPhase, "before");
  c.advance(INTRO_MEANING_MS);
  assert.equal(stage.meaningPhase, "in");
  c.advance(1400);
  assert.equal(stage.skip, true);
  c.advance(INTRO_MEANING_MS + 1200);
  assert.equal(stage.meaningPhase, "out");
  c.advance(INTRO_MEANING_MS + 1620);
  assert.equal(stage.brand, true);
  c.advance(INTRO_MEANING_MS + 4300);
  assert.equal(stage.sloganBa, true);
  c.advance(INTRO_MEANING_MS + 6000);
  assert.equal(completions, 1);
  assert.equal(c.timers.size, 0);
  timeline.skip();
  assert.equal(completions, 1);
  console.log("✓ staged meaning, brand, language swap and one automatic completion");
}

{
  const c = clock();
  let completions = 0;
  const timeline = createIntroTimeline(false, () => {}, () => completions++, c.set, c.clear);
  timeline.skip();
  timeline.skip();
  c.advance(10000);
  assert.equal(completions, 1);
  assert.equal(c.timers.size, 0);
  console.log("✓ repeated tap cancels timers and transitions once");
}

{
  const c = clock();
  let patches = 0;
  let completions = 0;
  const timeline = createIntroTimeline(false, () => patches++, () => completions++, c.set, c.clear);
  timeline.dispose();
  c.advance(10000);
  timeline.skip();
  assert.equal(patches, 0);
  assert.equal(completions, 0);
  assert.equal(c.timers.size, 0);
  console.log("✓ unmount clears pending timers without late state updates or navigation");
}

const introScreen = (lang) => bundleComponent("src/screens/IntroScreen.tsx", {
  real: ["/introTimeline", "/introMotion"],
  mocks: {
    "react-router-dom": `export const useNavigate = () => (...args) => {
      (globalThis.__sh.calls.navigate ??= []).push(args);
    };`,
    "../flags": `export const flags = { setIntroSeen() {
      (globalThis.__sh.calls.setIntroSeen ??= []).push([]);
    } };`,
    "../i18n/lang": langMock(lang),
    "../fontScale": "export const useFontScale = () => [1];",
    "./IntroScreen.module.css": 'export default { skipTarget: "test-skip-target", visuallyHidden: "test-visually-hidden" };',
  },
});

const [IntroRu, IntroBa] = await Promise.all([introScreen("ru"), introScreen("ba")]);

function withIntro(Component, reduced, exercise) {
  const time = clock();
  const frames = new Set();
  const resizeListeners = new Set();
  let nextFrame = 0;
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const originalSetTimeout = globalThis.setTimeout;
  const originalClearTimeout = globalThis.clearTimeout;
  Object.defineProperty(globalThis, "window", {
    configurable: true,
    value: {
      devicePixelRatio: 1,
      matchMedia: (query) => ({ matches: query === "(prefers-reduced-motion: reduce)" && reduced }),
      addEventListener: (event, fn) => { if (event === "resize") resizeListeners.add(fn); },
      removeEventListener: (event, fn) => { if (event === "resize") resizeListeners.delete(fn); },
      requestAnimationFrame: () => { frames.add(++nextFrame); return nextFrame; },
      cancelAnimationFrame: (id) => frames.delete(id),
    },
  });
  globalThis.setTimeout = time.set;
  globalThis.clearTimeout = time.clear;
  const screen = mount(Component);
  try {
    screen.render();
    exercise({ screen, time, frames, resizeListeners });
  } finally {
    if (screen.state.mounted) screen.unmount();
    globalThis.setTimeout = originalSetTimeout;
    globalThis.clearTimeout = originalClearTimeout;
    if (originalWindow) Object.defineProperty(globalThis, "window", originalWindow);
    else delete globalThis.window;
  }
}

const skipButton = (screen) => {
  const [button, extra] = ofType(screen.tree, "button");
  assert.ok(button);
  assert.equal(extra, undefined);
  return button;
};

function assertSingleCompletion(screen) {
  assert.deepEqual(screen.calls("setIntroSeen"), [[]]);
  assert.deepEqual(screen.calls("navigate"), [["/onboarding", { replace: true }]]);
}

const findByClass = (screen, name) => all(screen.tree)
  .filter((node) => node.props?.className?.split(" ").includes(name));

const checked = checker();
await checked.test("заставка отделена от одной нативной кнопки с подписью на языке интерфейса", () => {
  for (const [Intro, label] of [[IntroRu, "Пропустить"], [IntroBa, "Үткәреү"]]) {
    withIntro(Intro, false, ({ screen, time }) => {
      assert.equal(screen.tree.type, "div");
      assert.equal(screen.tree.props.className, "intro");
      assert.equal(screen.tree.props.onClick, undefined);
      const action = skipButton(screen);
      assert.ok(screen.tree.props.children.includes(action));
      assert.equal(action.props.type, "button");
      assert.equal(action.props["aria-label"], label);
      assert.equal(action.props.children, undefined);
      const [caption] = findByClass(screen, "intro__skip");
      assert.equal(text(caption), label);
      assert.equal(caption.props["aria-hidden"], true);
      time.advance(1399);
      screen.render();
      assert.equal(findByClass(screen, "intro__skip")[0].props.className, "intro__skip");
      time.advance(1400);
      screen.render();
      assert.equal(findByClass(screen, "intro__skip")[0].props.className, "intro__skip is-in");
    });
  }
});

await checked.test("раннее нажатие и повтор ведут в онбординг одним replace", () => {
  withIntro(IntroRu, false, ({ screen, time }) => {
    const click = skipButton(screen).props.onClick;
    assert.deepEqual(screen.calls("navigate"), []);
    click();
    click();
    time.advance(10_000);
    assertSingleCompletion(screen);
    assert.equal(time.timers.size, 0);
  });
});

await checked.test("скрытые слоганы молчат, затем доступен только текущий и срабатывает auto", () => {
  withIntro(IntroBa, false, ({ screen, time }) => {
    const visibility = () => findByClass(screen, "intro__slogan").map((node) => node.props["aria-hidden"]);
    assert.deepEqual(visibility(), [true, true]);
    time.advance(INTRO_MEANING_MS + 2_900);
    screen.render();
    assert.deepEqual(visibility(), [false, true]);
    time.advance(INTRO_MEANING_MS + 4_300);
    screen.render();
    assert.deepEqual(visibility(), [true, false]);
    time.advance(INTRO_MEANING_MS + 5_999);
    assert.deepEqual(screen.calls("navigate"), []);
    time.advance(INTRO_MEANING_MS + 6_000);
    skipButton(screen).props.onClick();
    assertSingleCompletion(screen);
  });
});

await checked.test("уменьшенное движение сразу показывает финальный кадр и завершает за секунду один раз", () => {
  withIntro(IntroRu, true, ({ screen, time, frames }) => {
    assert.ok(findByClass(screen, "intro__slogan")[1].props.className.includes("is-in"));
    assert.equal(frames.size, 0);
    time.advance(999);
    assert.deepEqual(screen.calls("navigate"), []);
    time.advance(1000);
    skipButton(screen).props.onClick();
    assertSingleCompletion(screen);
  });
});

await checked.test("уход до завершения снимает таймеры, кадр и resize, старое нажатие без перехода", () => {
  withIntro(IntroRu, false, ({ screen, time, frames, resizeListeners }) => {
    const click = skipButton(screen).props.onClick;
    assert.equal(frames.size, 1);
    assert.equal(resizeListeners.size, 2);
    screen.unmount();
    click();
    time.advance(10_000);
    assert.equal(time.timers.size, 0);
    assert.equal(frames.size, 0);
    assert.equal(resizeListeners.size, 0);
    assert.deepEqual(screen.calls("setIntroSeen"), []);
    assert.deepEqual(screen.calls("navigate"), []);
  });
});
await checked.test("слово Попутчик доступно целиком только в своей фазе, буквы декоративные", () => {
  withIntro(IntroBa, false, ({ screen, time }) => {
    const getMeaning = () => findByClass(screen, "intro__meaning")[0];
    assert.equal(getMeaning().props["aria-hidden"], true);
    time.advance(INTRO_MEANING_MS);
    screen.render();
    const meaning = getMeaning();
    assert.equal(meaning.props["aria-hidden"], false);
    const spoken = ofType(meaning, "span").filter((node) => node.props.className === "test-visually-hidden");
    assert.equal(spoken.length, 1);
    assert.equal(text(spoken[0]), "Попутчик");
    assert.equal(spoken[0].props.lang, "ru");
    const letters = ofType(meaning, "i");
    assert.equal(text(letters), "Попутчик");
    assert.ok(letters.every((letter) => letter.props["aria-hidden"] === true));
    time.advance(INTRO_MEANING_MS + 1200);
    screen.render();
    assert.equal(getMeaning().props["aria-hidden"], true);
  });
});

await checked.test("у каждого слогана свой язык независимо от языка интерфейса", () => {
  for (const Intro of [IntroRu, IntroBa]) {
    withIntro(Intro, false, ({ screen }) => {
      const slogans = findByClass(screen, "intro__slogan");
      assert.deepEqual(slogans.map((node) => [node.props.lang, text(node)]), [
        ["ru", "Поездки между своими"],
        ["ba", "Үҙебеҙҙекеләр араһында юллашыу"],
      ]);
    });
  }
});
checked.done();
