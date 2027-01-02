import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

class FixtureError extends Error {
  constructor(status) {
    super("Synthetic read failure " + status);
    this.status = status;
  }
}

const checks = checker();
const account = { id: 26701 };
const otherAccount = { id: 26702 };
const kinds = ["standing", "incidents", "restrictions"];
const titles = {
  standing: "Не получилось загрузить состояние аккаунта",
  incidents: "Не получилось загрузить разборы",
  restrictions: "Не получилось загрузить ограничения",
};
const refreshMessages = {
  standing: "Обнови состояние аккаунта",
  incidents: "Обнови разборы",
  restrictions: "Обнови ограничения",
};
const standing = { can_act: true, reliability: 87, warnings: 2, strikes: 1, rating_shield: false };
const incident = {
  id: 26711, booking_route: "Синтетический разбор", my_role: "respondent",
  status: "awaiting_response", type: "regular", other_name: "Синтетический участник",
};
const restrictions = {
  items: [{ kind: "taxi_pause", until: null, title_ru: "Синтетическое ограничение", title_ba: "Һынау сикләүе",
    note_ru: "Синтетическое пояснение", note_ba: "Һынау аңлатмаһы" }],
  support_ru: "Обратиться в поддержку", support_ba: "Ярҙәмгә мөрәжәғәт итеү",
};

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

async function withFairness(run, lang = "ru") {
  const oldHarness = globalThis.__sh;
  const oldFetch = globalThis.fetch;
  const f = {
    error: FixtureError, generation: "fairness-267-a", user: account, tokenUserId: account.id, status: "authed",
    reads: { standing: [], incidents: [], restrictions: [] }, routes: [],
    read(kind, signal) {
      const request = { ...deferred(), signal, generation: this.generation };
      this.reads[kind].push(request);
      return request.promise;
    },
  };
  globalThis.__fairness267 = f;
  globalThis.fetch = () => { throw new Error("Unexpected network request"); };
  let wrapper;
  let page;
  let key;
  try {
    const Screen = await bundleComponent(process.argv[2] ?? "src/screens/FairnessCenterScreen.tsx", { mocks: {
      "/i18n/lang": langMock(lang),
      "react-router-dom": "export const useNavigate=()=>path=>globalThis.__fairness267.routes.push(path);",
      "/auth/AuthProvider": "export const useAuth=()=>({user:globalThis.__fairness267.user,status:globalThis.__fairness267.status});",
      "/api/client": [
        "const f=()=>globalThis.__fairness267;",
        "export const ApiError=f().error, getSessionGeneration=()=>f().generation;",
        "export const getAccountSession=()=>({userId:f().tokenUserId,generation:f().generation});",
        "export const isAccountSession=owner=>owner.userId===f().tokenUserId&&owner.generation===f().generation;",
      ].join("\n"),
      "/utils/sessionCredentials": "export const subscribeSessionChanges=()=>()=>{};",
      "/api/incidents": [
        "export const fetchStanding=signal=>globalThis.__fairness267.read('standing',signal);",
        "export const fetchMyIncidents=signal=>globalThis.__fairness267.read('incidents',signal);",
      ].join("\n"),
      "/api/safety": "export const fetchMyRestrictions=signal=>globalThis.__fairness267.read('restrictions',signal);",
    } });
    const ui = {
      get tree() { return page.tree; },
      async draw() {
        wrapper ??= mount(Screen);
        globalThis.__sh = wrapper.state;
        wrapper.render();
        const { type, key: nextKey, props } = wrapper.tree;
        if (typeof type === "function") {
          if (!page || page === wrapper || nextKey !== key) {
            if (page !== wrapper) page?.unmount();
            page = mount(type, props);
            key = nextKey;
          }
          page.props = props;
        } else {
          if (page !== wrapper) page?.unmount();
          page = wrapper;
          key = undefined;
        }
        globalThis.__sh = page.state;
        page.render();
        await page.settle();
      },
      retry(kind) {
        const error = ofType(ui.tree, "ErrorState").find(node => node.props.title === titles[kind]);
        assert.ok(error, "Нет повтора для " + kind);
        return error.props.onRetry;
      },
      update(kind) {
        const notice = all(ui.tree).find(node => node.props?.message === refreshMessages[kind]);
        assert.ok(notice, "Нет запроса на обновление для " + kind);
        return notice.props.onRefresh;
      },
      counts() { return kinds.map(kind => f.reads[kind].length); },
      unmount() { page.unmount(); },
    };
    await ui.draw();
    await run(ui, f);
  } finally {
    if (page !== wrapper) page?.unmount();
    wrapper?.unmount();
    globalThis.__sh = oldHarness;
    globalThis.fetch = oldFetch;
    delete globalThis.__fairness267;
  }
}

await checks.test("положение доступно до разбора и переживает 503, Retry читает только разборы", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    await ui.draw();
    assert.match(text(ui.tree), /87%/);
    assert.doesNotMatch(text(ui.tree), /Споров нет/);
    f.reads.incidents[0].reject(new FixtureError(503));
    f.reads.restrictions[0].resolve(restrictions);
    await ui.draw();
    assert.match(text(ui.tree), /87%|Синтетическое ограничение/);
    assert.match(text(ui.tree), /Синтетическое ограничение/);
    assert.doesNotMatch(text(ui.tree), /Споров нет|Скоро здесь/);
    const retry = ui.retry("incidents");
    retry();
    retry();
    await ui.draw();
    assert.deepEqual(ui.counts(), [1, 2, 1]);
    f.reads.incidents[1].resolve([]);
    await ui.draw();
    assert.match(text(ui.tree), /Споров нет/);
    assert.match(text(ui.tree), /87%/);
    button(ui.tree, "Обновить").props.onClick();
    await ui.draw();
    assert.deepEqual(ui.counts(), [1, 3, 1]);
  });
});

await checks.test("404 положения не прячет разборы, ограничения и поддержку, их маршруты сохранены", async () => {
  await withFairness(async (ui, f) => {
    f.reads.incidents[0].resolve([incident]);
    f.reads.restrictions[0].resolve(restrictions);
    await ui.draw();
    assert.match(text(ui.tree), /Синтетический разбор/);
    f.reads.standing[0].reject(new FixtureError(404));
    await ui.draw();
    assert.match(text(ui.tree), /Синтетическое ограничение/);
    assert.match(text(ui.tree), /Ждут тебя: 1/);
    assert.doesNotMatch(text(ui.tree), /Скоро здесь|Всё в порядке/);
    button(ui.tree, "Синтетический разбор").props.onClick();
    button(ui.tree, "Обратиться в поддержку").props.onClick();
    assert.deepEqual(f.routes, ["/incidents/26711", "/support"]);
    ui.retry("standing")();
    await ui.draw();
    assert.deepEqual(ui.counts(), [2, 1, 1]);
    f.reads.standing[1].resolve(standing);
    await ui.draw();
    assert.match(text(ui.tree), /87%/);
  });
});

await checks.test("ошибка ограничений имеет свой Retry и не скрывает две успешные секции", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    f.reads.incidents[0].resolve([incident]);
    f.reads.restrictions[0].reject(new FixtureError(503));
    await ui.draw();
    assert.match(text(ui.tree), /87%/);
    assert.match(text(ui.tree), /Синтетический разбор/);
    ui.retry("restrictions")();
    await ui.draw();
    assert.deepEqual(ui.counts(), [1, 1, 2]);
    f.reads.restrictions[1].resolve(restrictions);
    await ui.draw();
    assert.match(text(ui.tree), /Синтетическое ограничение/);
  });
});

await checks.test("три отказа дают три секционных ошибки, 404 разбора не выдаётся за пустой список", async () => {
  await withFairness(async (ui, f) => {
    for (const kind of kinds) f.reads[kind][0].reject(new FixtureError(404));
    await ui.draw();
    assert.equal(ofType(ui.tree, "ErrorState").length, 3);
    assert.doesNotMatch(text(ui.tree), /Скоро здесь|Споров нет/);
    ui.retry("incidents")();
    await ui.draw();
    assert.deepEqual(ui.counts(), [1, 2, 1]);
    assert.equal(ofType(ui.tree, "ErrorState").length, 2);
  });
});

await checks.test("смена credentials до нового подтверждённого пользователя не читает и не публикует старые результаты", async () => {
  await withFairness(async (ui, f) => {
    f.reads.incidents[0].reject(new FixtureError(503));
    await ui.draw();
    const oldRetry = ui.retry("incidents");
    f.generation = "fairness-267-b";
    f.tokenUserId = otherAccount.id;
    await ui.draw();
    oldRetry();
    f.reads.standing[0].resolve(standing);
    f.reads.restrictions[0].reject(new FixtureError(503));
    await ui.draw();
    assert.deepEqual(ui.counts(), [1, 1, 1]);
    assert.ok(f.reads.standing[0].signal.aborted);
    assert.ok(f.reads.restrictions[0].signal.aborted);
    assert.doesNotMatch(text(ui.tree), /87%|Синтетическое ограничение/);
    f.status = "loading";
    f.user = null;
    await ui.draw();
    assert.deepEqual(ui.counts(), [1, 1, 1]);
    f.status = "authed";
    f.user = otherAccount;
    await ui.draw();
    assert.deepEqual(ui.counts(), [2, 2, 2]);
    oldRetry();
    for (const kind of kinds) assert.equal(f.reads[kind][1].generation, "fairness-267-b");
    f.reads.standing[1].resolve({ ...standing, reliability: 92 });
    f.reads.incidents[1].resolve([]);
    f.reads.restrictions[1].resolve({ items: [] });
    await ui.draw();
    assert.deepEqual(ui.counts(), [2, 2, 2]);
    assert.match(text(ui.tree), /92%/);
    assert.doesNotMatch(text(ui.tree), /87%/);
  });
});

await checks.test("новое поколение того же аккаунта без повторного входа не добавляет GET, старый Retry сгорает", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    f.reads.incidents[0].reject(new FixtureError(503));
    await ui.draw();
    const oldRetry = ui.retry("incidents");
    f.generation = "fairness-267-renewed";
    await ui.draw();
    oldRetry();
    assert.deepEqual(ui.counts(), [1, 1, 1]);
    assert.doesNotMatch(text(ui.tree), /87%/);
    f.user = { ...account };
    await ui.draw();
    assert.deepEqual(ui.counts(), [1, 1, 1]);
    oldRetry();
    assert.deepEqual(ui.counts(), [1, 1, 1]);
    ui.update("incidents")();
    await ui.draw();
    assert.deepEqual(ui.counts(), [1, 2, 1]);
    assert.equal(f.reads.incidents[1].generation, "fairness-267-renewed");
  });
});

await checks.test("после ухода сохранённый Retry бездействует, оставшиеся чтения отменяются", async () => {
  await withFairness(async (ui, f) => {
    f.reads.incidents[0].reject(new FixtureError(503));
    await ui.draw();
    const oldRetry = ui.retry("incidents");
    ui.unmount();
    oldRetry();
    assert.deepEqual(ui.counts(), [1, 1, 1]);
    assert.equal(f.reads.standing[0].signal.aborted, true);
    assert.equal(f.reads.restrictions[0].signal.aborted, true);
  });
});

await checks.test("ба: подписи ограничений и поддержки остаются из ответа", async () => {
  await withFairness(async (ui, f) => {
    f.reads.restrictions[0].resolve(restrictions);
    f.reads.incidents[0].resolve([]);
    await ui.draw();
    assert.match(text(ui.tree), /Һынау сикләүе/);
    assert.match(text(ui.tree), /Һынау аңлатмаһы/);
    assert.ok(button(ui.tree, "Ярҙәмгә мөрәжәғәт итеү"));
    assert.match(text(ui.tree), /Бәхәс юҡ/);
  }, "ba");
});

await checks.test("штатное открытие показывает все три успешные секции и читает каждую один раз", async () => {
  await withFairness(async (ui, f) => {
    assert.deepEqual(ui.counts(), [1, 1, 1]);
    f.reads.standing[0].resolve(standing);
    f.reads.incidents[0].resolve([incident]);
    f.reads.restrictions[0].resolve(restrictions);
    await ui.draw();
    for (const expected of ["87%", "Синтетический разбор", "Синтетическое ограничение"]) {
      assert.ok(text(ui.tree).includes(expected), expected);
    }
    assert.equal(ofType(ui.tree, "ErrorState").length, 0);
    button(ui.tree, "Синтетический разбор").props.onClick();
    button(ui.tree, "Обратиться в поддержку").props.onClick();
    assert.deepEqual(f.routes, ["/incidents/26711", "/support"]);
    assert.deepEqual(ui.counts(), [1, 1, 1]);
  });
});

await checks.test("после подтверждения нового сеанса того же пользователя три прежних результата не возвращаются", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    f.reads.incidents[0].resolve([incident]);
    f.reads.restrictions[0].resolve(restrictions);
    await ui.draw();
    for (const value of ["87%", "Синтетический разбор", "Синтетическое ограничение"]) {
      assert.ok(text(ui.tree).includes(value), value);
    }
    const oldIncident = button(ui.tree, "Синтетический разбор").props.onClick;
    f.generation = "fairness-267-renewed";
    await ui.draw();
    f.user = { ...account };
    await ui.draw();

    assert.doesNotMatch(text(ui.tree), /87%|Синтетический разбор|Синтетическое ограничение/);
    assert.equal(ofType(ui.tree, "ErrorState").length, 0);
    assert.deepEqual(ui.counts(), [1, 1, 1]);
    for (const kind of kinds) assert.equal(typeof ui.update(kind), "function");
    oldIncident();
    assert.deepEqual(f.routes, []);

    ui.update("standing")();
    await ui.draw();
    assert.deepEqual(ui.counts(), [2, 1, 1]);
    f.reads.standing[1].resolve({ ...standing, reliability: 91 });
    await ui.draw();
    assert.match(text(ui.tree), /91%/);
    assert.doesNotMatch(text(ui.tree), /87%|Синтетический разбор|Синтетическое ограничение/);
    assert.equal(typeof ui.update("incidents"), "function");
    assert.equal(typeof ui.update("restrictions"), "function");
  });
});

for (const [label, malformed, valid] of [
  ["пустой объект не заменяет {items: []}", {}, { items: [] }],
  ["голый массив не заменяет {restrictions: []}", [], { restrictions: [] }],
]) {
  await checks.test(label, async () => {
    await withFairness(async (ui, f) => {
      f.reads.standing[0].resolve(standing);
      f.reads.incidents[0].resolve([incident]);
      f.reads.restrictions[0].resolve(malformed);
      await ui.draw();
      assert.match(text(ui.tree), /87%/);
      assert.match(text(ui.tree), /Синтетический разбор/);
      ui.retry("restrictions")();
      await ui.draw();
      assert.deepEqual(ui.counts(), [1, 1, 2]);
      f.reads.restrictions[1].resolve(valid);
      await ui.draw();
      assert.equal(ofType(ui.tree, "ErrorState").length, 0);
      assert.doesNotMatch(text(ui.tree), /Синтетическое ограничение/);
    });
  });
}

await checks.test("здоровье аккаунта не утверждается до получения ограничений или при отказе чтения", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    f.reads.incidents[0].resolve([]);
    await ui.draw();
    assert.match(text(ui.tree), /Состояние аккаунта/);
    assert.doesNotMatch(text(ui.tree), /Всё в порядке|Есть ограничения/);
    assert.equal(button(ui.tree, "Написать в поддержку"), undefined);

    f.reads.restrictions[0].reject(new FixtureError(503));
    await ui.draw();
    assert.match(text(ui.tree), /Состояние аккаунта/);
    assert.doesNotMatch(text(ui.tree), /Всё в порядке|Есть ограничения/);
    const support = button(ui.tree, "Написать в поддержку");
    assert.ok(support);
    support.props.onClick();
    assert.deepEqual(f.routes, ["/support"]);
    assert.deepEqual(ui.counts(), [1, 1, 1]);

    f.generation = "new-fairness-owner";
    f.tokenUserId = otherAccount.id;
    support.props.onClick();
    assert.deepEqual(f.routes, ["/support"]);
  });
});

await checks.test("известные ограничения показывают предупреждение, серверная подпись поддержки сохраняется", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    f.reads.incidents[0].resolve([]);
    f.reads.restrictions[0].resolve(restrictions);
    await ui.draw();
    const card = all(ui.tree).find(node => node.props?.className === "act-card act-card--warn" &&
      text(node).includes("Есть ограничения"));
    assert.ok(card);
    assert.doesNotMatch(text(ui.tree), /Всё в порядке|Аккаунт на паузе/);
    assert.match(text(ui.tree), /Синтетическое ограничение/);
    assert.ok(button(ui.tree, "Обратиться в поддержку"));
    assert.deepEqual(ui.counts(), [1, 1, 1]);
  });
});

await checks.test("глобальная пауза важнее ограничения, поддержка есть и при пустом списке", async () => {
  for (const items of [[], restrictions.items]) {
    await withFairness(async (ui, f) => {
      f.reads.standing[0].resolve({ ...standing, can_act: false });
      f.reads.incidents[0].resolve([]);
      f.reads.restrictions[0].resolve({ items });
      await ui.draw();
      assert.match(text(ui.tree), /Аккаунт на паузе/);
      assert.doesNotMatch(text(ui.tree), /Всё в порядке|Есть ограничения/);
      const support = button(ui.tree, "Написать в поддержку");
      assert.ok(support);
      support.props.onClick();
      assert.deepEqual(f.routes, ["/support"]);
      assert.deepEqual(ui.counts(), [1, 1, 1]);
    });
  }
});

await checks.test("ба: пустая серверная подпись не скрывает поддержку при известном ограничении", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    f.reads.incidents[0].resolve([]);
    f.reads.restrictions[0].resolve({ ...restrictions, support_ba: " " });
    await ui.draw();
    const support = button(ui.tree, "Ярдамға яҙырға");
    assert.ok(support);
    support.props.onClick();
    assert.deepEqual(f.routes, ["/support"]);
    assert.deepEqual(ui.counts(), [1, 1, 1]);
  }, "ba");
});

await checks.test("в каждом разборе есть декоративная стрелка, подсказка о ходе остаётся только там, где ждут ответа", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    f.reads.restrictions[0].resolve({ items: [] });
    f.reads.incidents[0].resolve([
      incident, { ...incident, id: 26712, booking_route: "Закрытый синтетический разбор", status: "closed" },
    ]);
    await ui.draw();
    const current = button(ui.tree, incident.booking_route);
    const closed = button(ui.tree, "Закрытый синтетический разбор");
    assert.ok(current && closed);
    for (const card of [current, closed]) {
      const arrows = ofType(card, "IconChevron");
      assert.equal(arrows.length, 1);
      assert.ok(all(card).some(node => node.props?.["aria-hidden"] === true && ofType(node, "IconChevron").length === 1));
    }
    assert.match(text(current), /Твоя очередь/);
    assert.doesNotMatch(text(closed), /Твоя очередь/);
    closed.props.onClick();
    current.props.onClick();
    assert.deepEqual(f.routes, ["/incidents/26712", "/incidents/26711"]);
  });
});

await checks.test("штатное здоровое состояние сохраняет зелёное подтверждение при успешно пустых ограничениях", async () => {
  await withFairness(async (ui, f) => {
    f.reads.standing[0].resolve(standing);
    f.reads.incidents[0].resolve([]);
    f.reads.restrictions[0].resolve({ items: [] });
    await ui.draw();
    const card = all(ui.tree).find(node => node.props?.className === "act-card act-card--mint");
    assert.ok(card);
    assert.match(text(card), /Всё в порядке/);
    assert.equal(button(ui.tree, "Написать в поддержку"), undefined);
    assert.deepEqual(ui.counts(), [1, 1, 1]);
  });
});

await checks.test("нестроковая подпись поддержки даёт запасную кнопку при известных ограничениях", async () => {
  for (const malformed of [42, {}]) {
    await withFairness(async (ui, f) => {
      f.reads.standing[0].resolve(standing);
      f.reads.incidents[0].resolve([]);
      f.reads.restrictions[0].resolve({ ...restrictions, support_ru: malformed });
      await ui.draw();
      assert.match(text(ui.tree), /Есть ограничения/);
      assert.match(text(ui.tree), /Синтетическое ограничение/);
      const support = button(ui.tree, "Написать в поддержку");
      assert.ok(support);
      support.props.onClick();
      assert.deepEqual(f.routes, ["/support"]);
      assert.deepEqual(ui.counts(), [1, 1, 1]);
    });
  }
});

async function withIncident301(lang, fields, verify) {
  const oldHarness = globalThis.__sh;
  const oldFetch = globalThis.fetch;
  const initial = {
    id: 30101, type: "regular", my_role: "reporter", status: "under_review",
    other_name: "Синтетический участник", evidence_urls: [], respondent_evidence_urls: [],
    description: "Синтетический разбор", created_at: "2026-12-28T10:00:00Z", ...fields,
  };
  const writes = [];
  const f = {
    error: FixtureError,
    async read() { return initial; },
    async appeal(id, note) {
      writes.push(["appeal", id, note]);
      return { ...initial, status: "appealed", appeal_text: note };
    },
    withdraw(id) {
      writes.push(["withdraw", id]);
      return f.withdrawResult.promise;
    },
  };
  globalThis.__incident301 = f;
  globalThis.fetch = () => { throw new Error("Unexpected network request"); };
  let view;
  try {
    const Screen = await bundleComponent("src/screens/IncidentDetailScreen.tsx", { mocks: {
      "/i18n/lang": langMock(lang),
      "react-router-dom": 'export const useNavigate=()=>()=>{}; export const useParams=()=>({id:"30101"});',
      "/api/client": 'export const ApiError=globalThis.__incident301.error, API_BASE="/synthetic-api"; export const isOwnApiUrl=()=>false, getSessionGeneration=()=>"A";',
      "/api/incidents": [
        "export const fetchIncident=(...args)=>globalThis.__incident301.read(...args);",
        'export const TAXI_PAYMENT_DISPUTE_TYPE="taxi_payment_dispute", TAXI_PAYMENT_DISPUTE_TITLE=["Спор об оплате","Түләү буйынса бәхәс"];',
        'export const TAXI_PAYMENT_DISPUTE_TEXT_NOTICE=["Синтетическая подсказка","Һынау белешмәһе"];',
        "export const appealIncident=(...args)=>globalThis.__incident301.appeal(...args);",
        "export const withdrawIncident=(...args)=>globalThis.__incident301.withdraw(...args);",
        "export function respondIncident(){throw new Error('Unexpected response command');}",
      ].join("\n"),
      "./FairnessCenterScreen": "export const incidentStatusLabel=status=>status;",
    }, real: ["/utils/detourIncident", "/utils/lateDisruption", "/utils/childRestraint"] });
    const route = mount(Screen);
    const child = route.render();
    route.unmount();
    view = mount(child.type, child.props);
    await view.settle();
    await verify(view, f, writes);
  } finally {
    view?.unmount();
    delete globalThis.__incident301;
    globalThis.__sh = oldHarness;
    globalThis.fetch = oldFetch;
  }
}

const decision301 = "Предыдущее синтетическое решение";
const appeal301 = "Синтетические доводы апелляции";

for (const [lang, labels] of [
  ["ru", { openAppeal: "Подать апелляцию", submitAppeal: "Подать", verdict: "Решение",
    peace: "Мы решили миром", approve: "Да, решили миром", cancel: "Отмена" }],
  ["ba", { openAppeal: "Ялыу бирергә", submitAppeal: "Бирергә", verdict: "Ҡарар",
    peace: "Тыныслыҡ менән хәл иттек", approve: "Эйе, килештек", cancel: "Баш тартыу" }],
]) {
  await checks.test(lang + ": подача апелляции сохраняет прежнее решение на экране", async () => {
    await withIncident301(lang, {
      my_role: "respondent", status: "resolved", resolution: "warning", resolution_note: decision301,
    }, async (view, _fixture, writes) => {
      assert.ok(text(view.tree).includes(decision301));
      button(view.tree, labels.openAppeal).props.onClick();
      await view.settle();
      ofType(view.tree, "textarea")[0].props.onChange({ target: { value: appeal301 } });
      await view.settle();
      button(view.tree, labels.submitAppeal).props.onClick();
      await view.settle();
      assert.deepEqual(writes, [["appeal", 30101, appeal301]]);
      assert.ok(text(view.tree).includes(decision301));
      assert.ok(text(view.tree).includes(appeal301));
    });
  });

  await checks.test(lang + ": отмена закрытия убирает старую ошибку без новой команды", async () => {
    await withIncident301(lang, {}, async (view, fixture, writes) => {
      const pending = deferred();
      fixture.withdrawResult = pending;
      button(view.tree, labels.peace).props.onClick();
      await view.settle();
      button(view.tree, labels.approve).props.onClick();
      await view.settle();
      assert.equal(button(view.tree, labels.cancel).props.disabled, true);
      const failure = new FixtureError(503);
      pending.reject(failure);
      await view.settle();
      assert.ok(all(view.tree).some(node => node.props?.role === "alert" && text(node) === failure.message));
      button(view.tree, labels.cancel).props.onClick();
      await view.settle();
      button(view.tree, labels.peace).props.onClick();
      await view.settle();
      assert.ok(!text(view.tree).includes(failure.message));
      assert.deepEqual(writes, [["withdraw", 30101]]);
    });
  });
}

await checks.test("апелляция без сохранённого решения не создаёт карточку решения", async () => {
  await withIncident301("ru", {
    my_role: "respondent", status: "appealed", resolution: "   ", resolution_note: decision301, appeal_text: appeal301,
  }, async view => {
    assert.ok(text(view.tree).includes(appeal301));
    assert.ok(!text(view.tree).includes(decision301));
  });
});

checks.done();
