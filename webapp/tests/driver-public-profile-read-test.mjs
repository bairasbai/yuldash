import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const checks = checker();
const firstId = 26201;
const secondId = 26202;
const profile = (id, name) => ({
  id, name, avatar_url: "", verified: false, days_in_service: 12, trips_count: 0,
  car: "", rating: null, rating_count: 0, reviews: [],
});
const schedule = (id, from, time = "") => ({
  id, from_city: from, to_city: "Тестовый пункт", weekdays: "1,3", time, comment: "",
});
const first = profile(firstId, "Водитель А");
const second = profile(secondId, "Водитель Б");

function pending() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

class ApiError extends Error {
  constructor(status) {
    super("Синтетический HTTP " + status);
    this.status = status;
  }
}

async function withProfile(run, route = String(firstId)) {
  const savedFetch = globalThis.fetch;
  const savedHarness = globalThis.__sh;
  const savedFixture = globalThis.__driverSchedule262;
  const fixture = {
    route, generation: "fixture-a", profile: [], schedule: [], navigate: [], ApiError,
    read(name, args) {
      const deferred = { ...pending(), args };
      this[name].push(deferred);
      return deferred.promise;
    },
  };
  globalThis.fetch = () => { throw new Error("Реальные запросы запрещены"); };
  globalThis.__driverSchedule262 = fixture;
  let wrapper, screen, key;
  try {
    const DriverProfile = await bundleComponent("src/screens/DriverProfileScreen.tsx", {
      mocks: {
        "/i18n/lang": langMock("ru"),
        "/auth/AuthProvider": "export const useAuth=()=>({isAuthed:false});",
        "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
        "react-router-dom": "export const useParams=()=>({id:globalThis.__driverSchedule262.route}), useNavigate=()=>path=>globalThis.__driverSchedule262.navigate.push(path);",
        "/api/driver": 'export const fetchDriverPublic=(...args)=>globalThis.__driverSchedule262.read("profile",args);',
        "/api/client": [
          "const f=()=>globalThis.__driverSchedule262;",
          "export const ApiError=f().ApiError, getSessionGeneration=()=>f().generation;",
          'export const apiGet=(...args)=>f().read("schedule",args);',
        ].join("\n"),
      },
    });
    wrapper = mount(DriverProfile);
    const ui = {
      get tree() { return screen.tree; },
      async draw() {
        globalThis.__sh = wrapper.state;
        const root = wrapper.render();
        if (typeof root?.type !== "function") {
          screen = wrapper;
        } else if (!screen || root.key !== key) {
          if (screen !== wrapper) screen?.unmount();
          screen = mount(root.type, root.props);
          key = root.key;
        } else {
          screen.props = root.props;
        }
        globalThis.__sh = screen.state;
        screen.render();
        await screen.settle();
      },
      error() { return ofType(this.tree, "ErrorState")[0]; },
      async scheduleRetry() {
        const retry = button(this.tree, "Повторить");
        assert.ok(retry, "Ожидалась кнопка повтора расписания");
        retry.props.onClick();
        await this.draw();
      },
    };
    await ui.draw();
    await run(ui, fixture);
  } finally {
    if (screen && screen !== wrapper) screen.unmount();
    wrapper?.unmount();
    globalThis.__sh = savedHarness;
    globalThis.__driverSchedule262 = savedFixture;
    globalThis.fetch = savedFetch;
  }
}

await checks.test("профиль Б не показывает прежнее расписание до свежего ответа", async () => {
  await withProfile(async (ui, f) => {
    f.profile[0].resolve(first);
    f.schedule[0].resolve([schedule(1, "Старый маршрут")]);
    await ui.draw();
    assert.match(text(ui.tree), /Старый маршрут/);
    f.route = String(secondId);
    await ui.draw();
    f.profile[1].resolve(second);
    await ui.draw();
    assert.match(text(ui.tree), /Водитель Б/);
    assert.doesNotMatch(text(ui.tree), /Старый маршрут/);
    assert.match(text(ui.tree), /Загружаем расписание/);
    assert.ok(f.profile[0].args[1].aborted);
    assert.ok(f.schedule[0].args[1].signal.aborted);
    f.schedule[1].resolve([schedule(2, "Новый маршрут")]);
    await ui.draw();
    assert.match(text(ui.tree), /Новый маршрут/);
  });
});

for (const outcome of ["success", "error"]) {
  await checks.test("поздний прежний профиль и расписание остаются погашенными (" + outcome + ")", async () => {
    await withProfile(async (ui, f) => {
      f.route = String(secondId);
      await ui.draw();
      f.profile[1].resolve(second);
      f.schedule[1].resolve([schedule(2, "Новый маршрут")]);
      await ui.draw();
      f.profile[0].resolve(first);
      if (outcome === "success") f.schedule[0].resolve([schedule(1, "Старый маршрут")]);
      else f.schedule[0].reject(new ApiError(503));
      await ui.draw();
      assert.match(text(ui.tree), /Водитель Б/);
      assert.match(text(ui.tree), /Новый маршрут/);
      assert.doesNotMatch(text(ui.tree), /Водитель А|Старый маршрут|Не удалось загрузить расписание/);
    });
  });
}

await checks.test("503 расписания сохраняет профиль и повторяет только расписание до пустого 200", async () => {
  await withProfile(async (ui, f) => {
    f.profile[0].resolve(first);
    f.schedule[0].reject(new ApiError(503));
    await ui.draw();
    assert.match(text(ui.tree), /Водитель А/);
    assert.match(text(ui.tree), /Не удалось загрузить расписание/);
    await ui.scheduleRetry();
    assert.equal(f.profile.length, 1);
    assert.equal(f.schedule.length, 2);
    assert.equal(f.schedule[0].args[1].signal.aborted, true);
    f.schedule[1].resolve([]);
    await ui.draw();
    assert.match(text(ui.tree), /Водитель А/);
    assert.match(text(ui.tree), /Пока нет регулярных маршрутов/);
    assert.doesNotMatch(text(ui.tree), /Не удалось загрузить расписание/);
  });
});

for (const [code, title] of [[404, "Профиль водителя не найден"], [403, "Нет доступа к профилю"]]) {
  await checks.test("профиль HTTP " + code + " скрывает расписание и показывает причину", async () => {
    await withProfile(async (ui, f) => {
      f.schedule[0].resolve([schedule(1, "Маршрут без профиля")]);
      f.profile[0].reject(new ApiError(code));
      await ui.draw();
      assert.equal(ui.error()?.props.title, title);
      assert.equal(ui.error()?.props.hint, "");
      assert.doesNotMatch(text(ui.tree), /Маршрут без профиля/);
      ui.error().props.onRetry();
      await ui.draw();
      assert.equal(f.profile.length, 2);
      assert.equal(f.schedule.length, 2);
      assert.equal(typeof f.profile[1].args[1]?.aborted, "boolean");
      assert.equal(typeof f.schedule[1].args[1].signal?.aborted, "boolean");
    });
  });
}

await checks.test("сбой профиля остаётся отличим от отсутствия и отправляет отменяемый повтор", async () => {
  await withProfile(async (ui, f) => {
    f.profile[0].reject(new ApiError(503));
    f.schedule[0].resolve([]);
    await ui.draw();
    assert.equal(ui.error()?.props.title, undefined);
    ui.error().props.onRetry();
    await ui.draw();
    assert.ok(f.profile[1].args[1], "Повтор профиля должен передавать сигнал отмены");
    assert.ok(f.schedule[1].args[1].signal, "Повтор расписания должен передавать сигнал отмены");
    f.profile[1].resolve(first);
    f.schedule[1].resolve([]);
    await ui.draw();
    assert.match(text(ui.tree), /Водитель А/);
  });
});

await checks.test("публичный запрос сохраняет guest-контракт и не добавляет разделитель без времени", async () => {
  await withProfile(async (ui, f) => {
    assert.deepEqual(f.profile[0].args.slice(0, 1), [firstId]);
    assert.equal(f.schedule[0].args[0], "/drivers/" + firstId + "/schedule");
    assert.equal(f.schedule[0].args[1].auth, false);
    f.profile[0].resolve(first);
    f.schedule[0].resolve([schedule(1, "Гостевой маршрут")]);
    await ui.draw();
    const row = all(ui.tree).find(node => node.props?.className === "list-row__sub");
    assert.equal(text(row), "Пн Ср");
  });
});

await checks.test("недопустимый ID маршрута не отправляет чтение", async () => {
  await withProfile(async (ui, f) => {
    assert.equal(f.profile.length, 0);
    assert.equal(f.schedule.length, 0);
    assert.ok(ui.error());
  }, "-2");
});

checks.done();