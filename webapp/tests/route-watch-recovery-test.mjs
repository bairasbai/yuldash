import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const t = checker();
const h = globalThis.__watchRecovery = {};
h.ApiError = class extends Error { constructor(status, code) { super("network"); this.status = status; this.code = code; } };
const owner = { userId: 7, generation: "watch-owner" };
const route = { from: "Сибай", to: "Уфа", day: null };
const saved = { id: 7, from_city: route.from, to_city: route.to, direction: "forward", watch_kind: "rides",
  watch_date: null, notify_once: true };
const mockWatchClient = { "./client": "export class ApiError extends Error {};export const apiCommand=()=>{};" };
const [matching, watchPath] = await Promise.all(["matchingRouteWatch", "routeWatchPath"].map(exportName =>
  bundleComponent("src/api/routeWatch.ts", { exportName, mocks: mockWatchClient })));
h.matching = matching; h.watchPath = watchPath;
const client = `export const ApiError=globalThis.__watchRecovery.ApiError;
  export const getAccountSession=()=>globalThis.__watchRecovery.owner,
    isAccountSession=owner=>owner.userId===globalThis.__watchRecovery.owner.userId&&owner.generation===globalThis.__watchRecovery.owner.generation;`;
const requests = `const h=globalThis.__watchRecovery;
  export const fetchRouteWatches=async()=>{h.calls.push('GET');return h.read()};
  export const createRouteWatch=async(_owner, body)=>{h.calls.push('POST');return h.create(body)};
  export const deleteRouteWatch=async()=>{h.calls.push('DELETE');return h.remove()};
  export const matchingRouteWatch=(...args)=>h.matching(...args),routeWatchPath=route=>h.watchPath(route),
    validWatchPlace=()=>true,watchLocalDay=()=>null,
    routeWatchOutcomeUnknown=e=>!(e instanceof h.ApiError)||e.status===0||e.status>=500;`;
function reset(rows = []) {
  h.owner = owner; h.authStatus = "authed"; h.navigations = []; h.calls = []; h.rows = rows; h.read = async () => h.rows;
  h.create = async () => { h.rows = [saved]; return saved; };
  h.remove = async () => { h.rows = []; return { ok: true }; };
}
async function inner(Wrapper, props) {
  const outer = mount(Wrapper, props); await outer.settle();
  const child = outer.tree; outer.unmount();
  const page = mount(child.type, child.props); await page.settle();
  return page;
}
const alert = page => all(page.tree).filter(n => n.props?.role === "alert").map(text).join(" ");
const fields = page => all(page.tree).filter(n => n.type === "CityField");
const dateField = page => all(page.tree).find(n => n.type === "input" && n.props.type === "date");
const repeatField = page => all(page.tree).find(n => n.type === "input" && n.props.type === "checkbox");

for (const lang of ["ru", "ba"]) {
  const labels = lang === "ru" ? {
    follow: "Следить за маршрутом", stop: "Не следить", retry: "Повторить", notConfirmed: "Изменение подписки не подтвердилось.",
    createMissing: "Подписка не появилась.", deleteRemains: "Подписка осталась.",
    modeUnknown: "Не удалось подтвердить режим уведомлений.", modeConflict: "На этот маршрут уже есть подписка с другим режимом.",
    used: "Разовая подписка сработала",
    configure: "Настроить уведомления", notified: "Уже сообщили", removeUsed: "Удалить подписку",
  } : {
    follow: "Маршрутты күҙәтергә", stop: "Күҙәтмәҫкә", retry: "Ҡабатлау", notConfirmed: "Яҙылыуҙың үҙгәреүе раҫланманы.",
    createMissing: "Яҙылыу күренмәне.", deleteRemains: "Яҙылыу ҡалды.",
    modeUnknown: "Хәбәрҙәр режимын раҫлап булманы.", modeConflict: "Был маршрутҡа башҡа режимда яҙылыу бар.",
    used: "Бер тапҡырлыҡ яҙылыу эшләне",
    configure: "Хәбәрҙәрҙе көйләү", notified: "Хәбәр ебәрелде", removeUsed: "Яҙылыуҙы юйыу",
  };
  const mocks = {
    "/i18n/lang": langMock(lang), "/api/client": client, "/api/routeWatch": requests,
    "react-router-dom": `export const useNavigate=()=>(...args)=>globalThis.__watchRecovery.navigations.push(args),
      useSearchParams=()=>[new URLSearchParams('from=Сибай&to=Уфа')],Link='Link';`,
    "/auth/AuthProvider": "export const useAuth=()=>({status:globalThis.__watchRecovery.authStatus});",
  };
  const Inline = await bundleComponent("src/components/WatchRouteButton.tsx", { mocks });
  const Full = await bundleComponent("src/screens/RouteWatchesScreen.tsx", { mocks });

  await t.test(`${lang} inline: a signed-in passenger can open settings for the selected date without subscribing`, async () => {
    const dated = { from: " Сибай ", to: " Уфа ", day: "2030-05-01" };
    reset();
    const undated = await inner(Inline, { route });
    try { assert.equal(button(undated.tree, labels.configure), undefined); }
    finally { undated.unmount(); }
    const page = await inner(Inline, { route: dated });
    try {
      assert(button(page.tree, labels.follow));
      button(page.tree, labels.configure).props.onClick();
      const [[path]] = h.navigations;
      const url = new URL(path, "https://fixture.invalid");
      assert.equal(url.pathname, "/route-watches");
      assert.deepEqual(Object.fromEntries(url.searchParams), { from: "Сибай", to: "Уфа", date: dated.day });
      assert.deepEqual(h.calls, ["GET", "GET"]);
    } finally { page.unmount(); }
  });

  await t.test(`${lang} inline: guest goes through login and retains the selected date`, async () => {
    const dated = { ...route, day: "2030-05-01" };
    reset(); h.authStatus = "guest";
    const page = mount(Inline, { route: dated });
    try {
      await page.settle();
      assert.equal(button(page.tree, labels.configure), undefined);
      button(page.tree, labels.follow).props.onClick();
      assert.deepEqual(h.navigations, [["/login", { state: { from: watchPath(dated) } }]]);
      assert.deepEqual(h.calls, []);
    } finally { page.unmount(); }
  });

  await t.test(`${lang} inline: a consumed watch can be removed without offering to configure it again`, async () => {
    const dated = { ...route, day: "2030-05-01" };
    reset([{ ...saved, watch_date: dated.day, last_notified_at: "2030-04-30T10:00:00Z" }]);
    const page = await inner(Inline, { route: dated });
    try {
      assert(text(all(page.tree).find(n => n.props?.role === "status")).includes(labels.notified));
      assert(button(page.tree, labels.removeUsed));
      assert.equal(button(page.tree, labels.configure), undefined);
    } finally { page.unmount(); }
  });

  await t.test(`${lang} screen: a dated repeat is opt-in and a changed date clears it`, async () => {
    reset(); const page = await inner(Full, {});
    try {
      const day = "2030-05-01";
      assert.equal(repeatField(page), undefined);
      dateField(page).props.onChange({ target: { value: day } }); await page.settle();
      assert.equal(repeatField(page).props.checked, false);
      repeatField(page).props.onChange({ target: { checked: true } }); await page.settle();
      assert.equal(repeatField(page).props.checked, true);
      dateField(page).props.onChange({ target: { value: "2030-05-02" } }); await page.settle();
      assert.equal(repeatField(page).props.checked, false);
      dateField(page).props.onChange({ target: { value: "" } }); await page.settle();
      assert.equal(repeatField(page), undefined);
      h.create = async (body) => {
        assert.equal(body.notify_once, true);
        assert.equal(body.watch_date, null);
        h.rows = [{ ...saved, last_notified_at: "2030-04-30T19:00:00Z" }];
        return h.rows[0];
      };
      await button(page.tree, labels.follow).props.onClick(); await page.settle();
      assert(text(page.tree).includes(labels.used));
      assert.equal(h.calls.filter(c => c === "POST").length, 1);
      assert(all(page.tree).some(n => n.type === "button" && n.props["aria-label"] === (lang === "ru" ? "Удалить" : "Юйыу")));
    } finally { page.unmount(); }
  });

  await t.test(`${lang} screen: recovery cannot confirm another policy; mode conflict keeps the draft`, async () => {
    reset(); const page = await inner(Full, {});
    try {
      const day = "2030-05-01";
      dateField(page).props.onChange({ target: { value: day } }); await page.settle();
      repeatField(page).props.onChange({ target: { checked: true } }); await page.settle();
      h.create = async (body) => {
        assert.equal(body.notify_once, false);
        assert.equal(body.watch_date, `${day}T00:00:00`);
        h.rows = [{ ...saved, watch_date: day }];
        throw new TypeError("reply lost");
      };
      await button(page.tree, labels.follow).props.onClick(); await page.settle();
      assert(alert(page).includes(labels.modeUnknown));
      assert.equal(repeatField(page).props.checked, true);
      h.create = async () => { throw new h.ApiError(409, "watch_mode_conflict"); };
      await button(page.tree, labels.follow).props.onClick(); await page.settle();
      assert(alert(page).includes(labels.modeConflict));
      assert.equal(repeatField(page).props.checked, true);
      assert.deepEqual(h.calls, ["GET", "POST", "GET", "POST"]);
    } finally { page.unmount(); }
  });

  await t.test(`${lang} inline: shows saved place names when the search uses different case and spaces`, async () => {
    reset([saved]);
    const page = await inner(Inline, { route: { from: "  сИбАй ", to: " уфа  ", day: null } });
    try {
      const status = all(page.tree).find(n => n.props?.role === "status");
      assert.equal(text(status), lang === "ru" ? "Следим · Сибай → Уфа" : "Күҙәтәбеҙ · Сибай → Уфа");
      assert(button(page.tree, labels.stop));
      assert.deepEqual(h.calls, ["GET"]);
    } finally { page.unmount(); }
  });

  for (const surface of ["inline", "screen"]) {
    const show = () => inner(surface === "inline" ? Inline : Full, surface === "inline" ? { route } : {});
    const actionOf = (page, remove = false) => remove && surface === "screen"
        ? all(page.tree).find(n => n.type === "button" && n.props?.["aria-label"] === (lang === "ru" ? "Удалить" : "Юйыу"))
        : button(page.tree, remove ? labels.stop : labels.follow);
    const mutate = async (page, remove = false) => {
      const action = actionOf(page, remove);
      assert(action, "mutation button is present");
      await action.props.onClick(); await page.settle();
      return action;
    };
    const retry = async page => {
      if (surface === "screen") {
        const state = all(page.tree).find(n => n.type === "ErrorState");
        assert(state); state.props.onRetry();
      } else {
        const action = button(page.tree, labels.retry); assert(action); action.props.onClick();
      }
      await page.settle();
    };

    await t.test(`${lang} ${surface}: successful create is checked by GET before displaying a saved subscription`, async () => {
      reset(); const page = await show();
      try {
        h.create = async () => saved; // A valid acknowledgement is not proof that the row is readable.
        await mutate(page);
        assert.deepEqual(h.calls, ["GET", "POST", "GET"]);
        assert(alert(page).includes(surface === "inline" ? labels.notConfirmed : labels.createMissing));
        if (surface === "inline") assert(button(page.tree, labels.follow));
        else assert.deepEqual(fields(page).map(n => n.props.value), [route.from, route.to]);
      } finally { page.unmount(); }
    });

    await t.test(`${lang} ${surface}: successful create only confirms the ID returned by POST`, async () => {
      reset(); const page = await show();
      try {
        h.create = async () => { h.rows = [{ ...saved, id: 8 }]; return saved; };
        await mutate(page);
        assert(alert(page).includes(surface === "inline" ? labels.notConfirmed : labels.createMissing));
        assert.deepEqual(h.calls, ["GET", "POST", "GET"]);
      } finally { page.unmount(); }
    });

    await t.test(`${lang} ${surface}: an older duplicate cannot prevent confirmation of the acknowledged ID`, async () => {
      reset(); const page = await show();
      try {
        h.create = async () => { h.rows = [saved, { ...saved, id: 9 }]; return { ...saved, id: 9 }; };
        await mutate(page);
        assert.equal(alert(page), "");
        assert.deepEqual(h.calls, ["GET", "POST", "GET"]);
        if (surface === "inline") {
          assert(button(page.tree, labels.stop));
          assert.equal(h.matching(h.rows, route).id, 7, "current subscription retains the smallest ID");
        } else assert.deepEqual(fields(page).map(n => n.props.value), ["", ""]);
      } finally { page.unmount(); }
    });

    await t.test(`${lang} ${surface}: a matching older row cannot confirm a foreign identity under the acknowledged ID`, async () => {
      for (const foreign of [
        { from_city: "Акъяр" }, { to_city: "Баймак" }, { direction: "both" },
        { watch_kind: "requests" }, { watch_date: "2030-05-02" },
      ]) {
        reset(); const page = await show();
        try {
          h.create = async () => { h.rows = [saved, { ...saved, id: 9, ...foreign }]; return { ...saved, id: 9 }; };
          await mutate(page);
          assert(alert(page).includes(surface === "inline" ? labels.notConfirmed : labels.createMissing));
          assert.deepEqual(h.calls, ["GET", "POST", "GET"]);
          if (surface === "screen") assert.deepEqual(fields(page).map(n => n.props.value), [route.from, route.to]);
        } finally { page.unmount(); }
      }
    });

    for (const lost of [false, true]) await t.test(`${lang} ${surface}: ${lost ? "lost" : "successful"} create reply plus unreadable GET waits for manual GET without another POST`, async () => {
      reset(); const page = await show();
      try {
        h.create = async () => {
          h.rows = [saved]; h.read = async () => { throw new TypeError("unreadable GET"); };
          if (lost) throw new TypeError("reply lost");
          return saved;
        };
        const retained = await mutate(page);
        assert.deepEqual(h.calls, ["GET", "POST", "GET"]);
        await retained.props.onClick(); await page.settle();
        assert.equal(h.calls.filter(c => c === "POST").length, 1, "pending reconciliation blocks a retained action");
        if (surface === "inline") assert.equal(button(page.tree, labels.stop), undefined);
        h.read = async () => h.rows;
        await retry(page);
        assert.deepEqual(h.calls, ["GET", "POST", "GET", "GET"]);
        assert.equal(alert(page), "");
        if (surface === "inline") assert(button(page.tree, labels.stop));
        else assert.deepEqual(fields(page).map(n => n.props.value), ["", ""]);
      } finally { page.unmount(); }
    });

    for (const outcome of ["successful", "lost", "404"]) await t.test(`${lang} ${surface}: ${outcome} delete reply is checked by GET and retry never repeats DELETE`, async () => {
      reset([saved]); const page = await show();
      try {
        h.remove = async () => {
          h.rows = []; h.read = async () => { throw new TypeError("GET unavailable"); };
          if (outcome === "lost") throw new TypeError("reply lost");
          if (outcome === "404") throw new h.ApiError(404);
          return { ok: true };
        };
        const retained = await mutate(page, true);
        await retained.props.onClick(); await page.settle();
        assert.deepEqual(h.calls, ["GET", "DELETE", "GET"]);
        h.read = async () => [];
        await retry(page);
        assert.deepEqual(h.calls, ["GET", "DELETE", "GET", "GET"]);
        assert.equal(alert(page), "");
        assert.equal(button(page.tree, labels.stop), undefined);
      } finally { page.unmount(); }
    });

    await t.test(`${lang} ${surface}: successful delete cannot hide a row that remains on the server`, async () => {
      reset([saved]); const page = await show();
      try {
        h.remove = async () => ({ ok: true });
        await mutate(page, true);
        assert.deepEqual(h.calls, ["GET", "DELETE", "GET"]);
        assert(alert(page).includes(surface === "inline" ? labels.notConfirmed : labels.deleteRemains));
        if (surface === "inline") assert(button(page.tree, labels.stop));
      } finally { page.unmount(); }
    });

    for (const remove of [false, true]) await t.test(`${lang} ${surface}: two clicks before the next frame send one ${remove ? "DELETE" : "POST"}`, async () => {
      reset(remove ? [saved] : []); const page = await show();
      try {
        let finish;
        const held = new Promise(resolve => { finish = resolve; });
        if (remove) h.remove = async () => { await held; h.rows = []; return { ok: true }; };
        else h.create = async () => { await held; h.rows = [saved]; return saved; };
        const action = actionOf(page, remove);
        const first = action.props.onClick(), second = action.props.onClick();
        assert.deepEqual(h.calls, ["GET", remove ? "DELETE" : "POST"]);
        finish(); await Promise.all([first, second]); await page.settle();
        assert.deepEqual(h.calls, ["GET", remove ? "DELETE" : "POST", "GET"]);
      } finally { page.unmount(); }
    });

    if (surface === "screen") await t.test(`${lang} screen: creation never erases a draft edited while POST is in flight`, async () => {
      reset(); const page = await show();
      try {
        let finish;
        h.create = () => new Promise(resolve => { finish = resolve; });
        const request = actionOf(page).props.onClick();
        fields(page)[1].props.onChange("Баймак"); await page.settle();
        h.rows = [saved]; finish(saved); await request; await page.settle();
        assert.deepEqual(h.calls, ["GET", "POST", "GET"]);
        assert.equal(alert(page), "");
        assert.deepEqual(fields(page).map(n => n.props.value), [route.from, "Баймак"]);
      } finally { page.unmount(); }
    });
  }
}
t.done();
