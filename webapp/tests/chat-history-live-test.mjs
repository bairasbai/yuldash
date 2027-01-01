// Actual TripChat component and asynchronous adapters. No browser/server delivery claim.
import assert from "node:assert/strict";
import { all, bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const tests = checker();
const h = globalThis.__chatHistoryLive = {};
const original = { id: 17, text: "original saved row", sender_id: 7, deleted: false, edited: false };
const other = { id: 18, text: "new live row", sender_id: 8, deleted: false, edited: false };
const clone = list => list.map(row => ({ ...row }));
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
const listen = (target, name, fn) => { const key = target + ":" + name; if (!h.events.has(key)) h.events.set(key, new Set()); h.events.get(key).add(fn); };
const unlisten = (target, name, fn) => h.events.get(target + ":" + name)?.delete(fn);
const emit = key => h.events.get(key)?.forEach(fn => fn());
globalThis.document = { body: { style: { overflow: "" } }, visibilityState: "visible",
  addEventListener: (name, fn) => listen("document", name, fn), removeEventListener: (name, fn) => unlisten("document", name, fn) };
globalThis.window = {
  setTimeout: () => 1, clearTimeout() {},
  setInterval: (fn, ms) => { const id = ++h.timerSerial; h.intervals.set(id, { fn, ms }); return id; },
  clearInterval: id => h.intervals.delete(id), addEventListener: (name, fn) => listen("window", name, fn), removeEventListener: (name, fn) => unlisten("window", name, fn),
};
function reset() {
  Object.assign(h, {
    generation: "synthetic-owner-A", bookingDetails: undefined, accessRefusal: undefined,
    server: [{ ...original }], gets: 0, inFlight: 0, maxConcurrent: 0,
    posts: [], deletes: [], edits: [], acknowledgements: [], enqueues: [], intervals: new Map(), timerSerial: 0, events: new Map(),
    fetch: () => clone(h.server), post: async () => { throw Error("Unexpected send"); },
    edit: async () => { throw Error("Unexpected edit"); },
    remove: async id => { h.server = h.server.filter(row => row.id !== id); return { ...original }; },
  });
}
const mocks = lang => ({
  "/i18n/lang": langMock(lang),
  "react-router-dom": `export const useNavigate=()=>()=>{},useParams=()=>({id:'42'}),useLocation=()=>({key:'default',state:null});`,
  "/auth/AuthProvider": `export const useAuth=()=>({user:{id:7}});`,
  "/api/client": `export class ApiError extends Error {}; globalThis.__chatHistoryLive.ApiError=ApiError;
    export const getSessionGeneration=()=>globalThis.__chatHistoryLive.generation;`,
  "/utils/tripPassStore": `export const subscribeTripPassChanges=fn=>{
    const h=globalThis.__chatHistoryLive;h.accessRefusal=fn;return()=>{delete h.accessRefusal;};
  };`,
  "/api/bookings": `export const fetchBookingDetails=async()=>globalThis.__chatHistoryLive.bookingDetails ?? ({booking_id:42,status:'confirmed',role:'passenger',driver_name:'Synthetic driver',from_city:'Сибай',to_city:'Акъяр'});`,
  "/api/chatMedia": `export const newChatMediaKey=()=> 'history-media-fixture';
    export const chatMediaRetrySupported=async()=>false, uploadBookingChatMedia=async blob=>blob.text();`,
  "/api/chat": `export const IMG_PREFIX='[img]'; export const fetchChatMessagePage=(booking)=>{const h=globalThis.__chatHistoryLive;h.gets++;h.inFlight++;h.maxConcurrent=Math.max(h.maxConcurrent,h.inFlight);let result;
      try{result=h.fetch(h.gets,booking);}catch(error){result=Promise.reject(error);}return Promise.resolve(result).then(messages=>({messages,has_more:false})).finally(()=>h.inFlight--);};
    export const openBookingChat=(booking,handlers)=>{const h=globalThis.__chatHistoryLive;h.handlers=handlers;handlers.onOpen?.();return{close(){},send:async()=>null};};
    export const sendMessageRest=(...args)=>{const h=globalThis.__chatHistoryLive;h.posts.push(args);return h.post(...args);};
    export const editMessage=(booking,id,value)=>{const h=globalThis.__chatHistoryLive;h.edits.push([booking,id,value]);return h.edit(id,value);};
    export const deleteMessage=(booking,id,scope)=>{const h=globalThis.__chatHistoryLive;h.deletes.push([booking,id,scope]);return h.remove(id,scope);};`,
  "/utils/useChatReceipts": `const view={items:new Map(),unread:null,refresh(){}};export const useChatReceipts=()=>view;`,
  "/utils/outbox": `export const acknowledgeMessage=async(...args)=>{globalThis.__chatHistoryLive.acknowledgements.push(args);},createOutboxId=()=> 'history-live-intent',
    enqueue=async(...args)=>{globalThis.__chatHistoryLive.enqueues.push(args);},isPermanentRejection=()=>false,outboxCount=()=>0,flushOutbox=async()=>0,
    subscribeOutbox=()=>()=>{},watchOutbox=(fn,onReceipt)=>{globalThis.__chatHistoryLive.flush=fn;globalThis.__chatHistoryLive.hiddenReceipt=onReceipt;return()=>{};};`,
});
const bodies = s => all(s.tree).filter(n => n.type === "ChatMessageBody").map(n => n.props.text);
const attachVoice = (s, url) => all(s.tree).find(n => n.type === "ChatVoiceButton")
  .props.onAttachment(new Blob([url], { type: "audio/mp4" }), "voice.m4a");
function changed() {
  assert.equal(typeof h.handlers.onHistoryChanged, "function", "history_changed handler is absent");
  h.handlers.onHistoryChanged();
}
const sourceRow = (s, lang) => all(s.tree).find(n => n.type === "button" && n.props["aria-label"] === (lang === "ru" ? "Действия с сообщением" : "Хәбәр менән эштәр"));
async function hide(s, lang) {
  assert.ok(sourceRow(s, lang), "saved row action menu is absent");
  sourceRow(s, lang).props.onClick(); await s.settle();
  const remove = button(s.tree, lang === "ru" ? "Скрыть у себя" : "Үҙемдән йәшерергә");
  assert.ok(remove, "hide-only action is absent"); remove.props.onClick(); await s.settle();
}

for (const lang of ["ru", "ba"]) {
  const Screen = await bundleComponent("src/screens/TripChatScreen.tsx", { mocks: mocks(lang), real: ["/utils/tripChat.js", "/utils/completedBookingPrivacy"] });
  async function open() {
    const outer = mount(Screen); await outer.settle(); const child = outer.tree; outer.unmount();
    assert.equal(typeof child.type, "function");
    const s = mount(child.type, child.props); await s.settle();
    assert.deepEqual(bodies(s), [original.text]); assert.equal(h.gets, 1); return s;
  }
  await tests.test(`${lang}: cold chat waits for trip status and refreshes active status into expired history`, async () => {
    reset();
    const held = deferred();
    h.bookingDetails = held.promise;
    const s = mount(Screen);
    try {
      await s.settle();
      assert.equal(s.tree.props.allowWrite(), false, "a cold route is not writable before the booking status");
      held.resolve({ booking_id: 42, status: "confirmed", role: "passenger" });
      await s.settle();
      assert.equal(s.tree.props.allowWrite(), true);
      const refresh = [...h.intervals.values()].find(timer => timer.ms === 12_000);
      assert.ok(refresh);
      const retained = s.tree.props.allowWrite;
      const denial = deferred();
      h.bookingDetails = denial.promise;
      refresh.fn();
      denial.reject(Object.assign(new h.ApiError("synthetic refusal"), { status: 403 }));
      await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
      assert.equal(retained(), false, "the retained permission is revoked before the next render");
      await s.settle();
      h.bookingDetails = { booking_id: 42, status: "confirmed", role: "passenger" };
      refresh.fn();
      await s.settle();
      assert.equal(s.tree.props.allowWrite(), true);
      h.bookingDetails = { booking_id: 42, status: "done", role: "passenger", completed_contact_remaining_ms: 0 };
      refresh.fn();
      await s.settle();
      assert.equal(s.tree.props.allowWrite(), false);
    } finally { s.unmount(); }
  });
  await tests.test(`${lang}: cancellation closes the editor and preserves history on reopening`, async () => {
    for (const role of ["passenger", "driver"]) {
      reset();
      h.bookingDetails = { booking_id: 42, status: "confirmed", role };
      const guard = mount(Screen);
      await guard.settle();
      const originalProps = guard.tree.props;
      assert.equal(originalProps.allowWrite(), true);
      const refresh = [...h.intervals.values()].find(timer => timer.ms === 12_000);
      try {
        h.bookingDetails = { booking_id: 42, status: "cancelled", role };
        refresh.fn();
        await guard.settle();
        assert.equal(originalProps.allowWrite(), false);
      } finally { guard.unmount(); }

      const reopened = await open();
      try {
        assert.deepEqual(bodies(reopened), [original.text]);
        assert.equal(all(reopened.tree).some(node => node.type === "input" && node.props.enterKeyHint === "send"), false);
        assert.match(text(reopened.tree), lang === "ru" ? /Переписка доступна для чтения/ : /Яҙышыуҙы уҡырға мөмкин/);
        assert.equal(h.enqueues.length + h.posts.length, 0);
      } finally { reopened.unmount(); }
    }
  });
  await tests.test(`${lang}: same-owner 403 from another tab defeats an earlier trip response and retained send`, async () => {
    reset();
    const guard = mount(Screen);
    await guard.settle();
    const props = guard.tree.props;
    assert.equal(props.allowWrite(), true);
    const chat = mount(guard.tree.type, props);
    const held = deferred();
    try {
      await chat.settle();
      all(chat.tree).find(n => n.type === "input" && n.props.enterKeyHint === "send")
        .props.onChange({ target: { value: "case for the revoked booking" } });
      await chat.settle();
      const sendLabel = lang === "ru" ? "Отправить" : "Ебәреү";
      const retained = all(chat.tree).find(n => n.type === "button" && n.props["aria-label"] === sendLabel).props.onClick;
      h.bookingDetails = held.promise;
      const refresh = [...h.intervals.values()].find(timer => timer.ms === 12_000);
      refresh.fn();
      h.accessRefusal({kind: "access-refused", bookingId: 42, generation: h.generation, userId: 8, accessRevision: "denied"});
      assert.equal(props.allowWrite(), true, "another account cannot revoke this screen");
      h.accessRefusal({kind: "access-refused", bookingId: 42, generation: h.generation, userId: 7, accessRevision: "denied"});
      assert.equal(props.allowWrite(), false, "cross-tab refusal is synchronous");
      retained();
      held.resolve({ booking_id: 42, status: "confirmed", role: "passenger", accessRevision: "previous" });
      await chat.settle();
      globalThis.__sh = guard.state;
      await guard.settle();
      assert.equal(props.allowWrite(), false);
      assert.equal(h.enqueues.length + h.posts.length, 0);
      assert.ok(all(guard.tree).some(node => node.props.role === "alert"));
      assert.ok(!text(guard.tree).includes(original.text));
    } finally { held.resolve(null); chat.unmount(); guard.unmount(); }
  });
  await tests.test(`${lang}: expired completed chat keeps history and does not start a send from a retained callback`, async () => {
    for (const role of ["passenger", "driver"]) {
      reset();
      const now = Date.now();
      h.bookingDetails = { booking_id: 42, role, status: "done", driver_name: "Synthetic driver", passenger_name: "Synthetic passenger",
        from_city: "Сибай", to_city: "Акъяр", completedContactDeadline: { monotonic: performance.now() + 60_000, wall: now + 60_000 } };
      const s = await open();
      const realNow = Date.now;
      const sendLabel = lang === "ru" ? "Отправить" : "Ебәреү";
      const sender = () => all(s.tree).find(n => n.type === "button" && n.props["aria-label"] === sendLabel);
      try {
        assert.ok(sender());
        const input = all(s.tree).find(n => n.type === "input" && n.props.enterKeyHint === "send");
        input.props.onChange({ target: { value: "synthetic late draft" } });
        await s.settle();
        const retained = sender().props.onClick;
        Date.now = () => now + 120_000;
        retained();
        await s.settle();
        assert.equal(h.enqueues.length + h.posts.length, 0);
        s.render();
        assert.equal(sender(), undefined);
        assert.deepEqual(bodies(s), [original.text]);
        assert.equal(h.enqueues.length + h.posts.length, 0);
        h.remove = async () => { throw Error("synthetic hide connection loss"); };
        await hide(s, lang);
        assert.deepEqual(bodies(s), [original.text]);
        assert.match(text(s.tree), lang === "ru" ? /Не удалось подтвердить удаление/ : /Юйыуҙы раҫлап булманы/);
      } finally { Date.now = realNow; s.unmount(); }
    }
  });
  await tests.test(`${lang}: live edit and delete-all reload the authorized history instead of replacing a duplicate frame`, async () => {
    reset(); const s = await open();
    try {
      h.handlers.onMessage({ ...original, text: "stale duplicate" }); await s.settle();
      assert.deepEqual(bodies(s), [original.text]);
      h.server = [{ ...original, text: "edited server row", edited: true }]; changed(); await s.settle();
      assert.equal(h.gets, 2); assert.deepEqual(bodies(s), ["edited server row"]);
      h.server = [{ ...original, text: "", deleted: true }]; changed(); await s.settle();
      assert.equal(h.gets, 3); assert.deepEqual(bodies(s), []);
      assert.match(text(s.tree), lang === "ru" ? /Сообщение удалено/ : /Хәбәр юйылды/);
      h.handlers.onMessage({ ...original }); await s.settle(); assert.deepEqual(bodies(s), []);
    } finally { s.unmount(); }
  });
  for (const operation of ["edit", "all"]) await tests.test(`${lang}: own ${operation} confirmation remains visible when its earlier invalidation GET fails`, async () => {
    reset(); const s = await open(), receipt = deferred();
    const confirmed = operation === "edit"
      ? { ...original, text: "confirmed own edit", edited: true }
      : { ...original, text: "", deleted: true };
    try {
      h.fetch = () => Promise.reject(Error("synthetic refresh failed after own mutation"));
      const mutate = () => { h.server = [{ ...confirmed }]; changed(); return receipt.promise; };
      if (operation === "edit") h.edit = mutate;
      else h.remove = (_id, scope) => { assert.equal(scope, "all"); return mutate(); };
      sourceRow(s, lang).props.onClick(); await s.settle();
      if (operation === "edit") {
        button(s.tree, lang === "ru" ? "Поправить" : "Төҙәтергә").props.onClick(); await s.settle();
        all(s.tree).find(n => n.type === "input" && n.props["aria-label"] === (lang === "ru" ? "Поправить сообщение" : "Хәбәрҙе төҙәтеү"))
          .props.onChange({ target: { value: confirmed.text } }); await s.settle();
        button(s.tree, lang === "ru" ? "Сохранить" : "Һаҡлау").props.onClick();
      } else button(s.tree, lang === "ru" ? "Удалить у всех" : "Барыһынан юйырға").props.onClick();
      await s.settle(); assert.equal(h.gets, 2);
      if (operation === "edit") {
        // While its REST receipt is pending, this row renders the edit control
        // in place of ChatMessageBody. The confirmed body is asserted below.
        const editor = all(s.tree).find(n => n.type === "input" && n.props["aria-label"] === (lang === "ru" ? "Поправить сообщение" : "Хәбәрҙе төҙәтеү"));
        assert.ok(editor, "pending edit lost its editor"); assert.equal(editor.props.value, confirmed.text);
        assert.deepEqual(bodies(s), []);
      } else assert.deepEqual(bodies(s), [original.text]);
      receipt.resolve({ ...confirmed }); await s.settle();
      assert.deepEqual(bodies(s), operation === "edit" ? [confirmed.text] : [], "confirmed known row was discarded because refresh failed");
      if (operation === "edit") assert.equal(all(s.tree).some(n => n.type === "input" && n.props["aria-label"] === (lang === "ru" ? "Поправить сообщение" : "Хәбәрҙе төҙәтеү")), false, "confirmed edit did not close its editor");
      if (operation === "all") assert.match(text(s.tree), lang === "ru" ? /Сообщение удалено/ : /Хәбәр юйылды/);
      const retry = button(s.tree, lang === "ru" ? "Повторить" : "Ҡабатлау"); assert.ok(retry);
      assert.ok(all(s.tree).some(n => n.props.role === "alert"));
      const changes = h.posts.length + h.edits.length + h.deletes.length; assert.equal(changes, 1);
      h.fetch = () => clone(h.server); retry.props.onClick(); await s.settle();
      assert.equal(h.posts.length + h.edits.length + h.deletes.length, changes, "history retry repeated a mutation");
      assert.deepEqual(bodies(s), operation === "edit" ? [confirmed.text] : []);
      assert.equal(h.maxConcurrent, 1);
    } finally { receipt.resolve({ ...confirmed }); s.unmount(); }
  });
  await tests.test(`${lang}: hide in another own window suppresses known and previously unseen late frames`, async () => {
    reset(); const s = await open();
    try {
      h.server = []; changed(); await s.settle(); assert.deepEqual(bodies(s), []);
      h.handlers.onMessage({ ...original }); await s.settle(); assert.deepEqual(bodies(s), []);
      h.handlers.onMessage({ ...other }); await s.settle();
      assert.deepEqual(bodies(s), [], "unseen delayed frame bypassed authoritative history"); assert.equal(h.gets, 3);
      assert.equal(h.maxConcurrent, 1);
    } finally { s.unmount(); }
  });
  await tests.test(`${lang}: repeated invalidations coalesce and discard a superseded held GET`, async () => {
    reset(); const s = await open(), held = deferred();
    try {
      h.fetch = call => call === 2 ? held.promise : clone(h.server);
      h.server = [{ ...original, text: "superseded edit" }]; changed(); await s.settle();
      h.server = [{ ...original, text: "latest edit" }]; changed(); changed(); await s.settle();
      assert.equal(h.gets, 2); assert.equal(h.maxConcurrent, 1); assert.deepEqual(bodies(s), [original.text]);
      held.resolve([{ ...original, text: "superseded edit" }]); await s.settle();
      assert.equal(h.gets, 3); assert.equal(h.maxConcurrent, 1); assert.deepEqual(bodies(s), ["latest edit"]);
    } finally { held.resolve([]); s.unmount(); }
  });
  await tests.test(`${lang}: a new message arriving during a held GET is not misclassified as hidden`, async () => {
    reset(); const s = await open(), held = deferred();
    try {
      h.fetch = call => call === 2 ? held.promise : clone(h.server); changed(); await s.settle();
      h.server = [{ ...original }, { ...other }]; h.handlers.onMessage({ ...other }); await s.settle();
      assert.equal(h.gets, 2); held.resolve([{ ...original }]); await s.settle();
      assert.deepEqual(bodies(s), [original.text, other.text]); assert.equal(h.gets, 3); assert.equal(h.maxConcurrent, 1);
      h.handlers.onMessage({ ...other, text: "late duplicate must not overwrite" }); await s.settle();
      assert.deepEqual(bodies(s), [original.text, other.text]);
    } finally { held.resolve([]); s.unmount(); }
  });
  await tests.test(`${lang}: successful local hide fences a held pre-hide history and ordinary late echo`, async () => {
    reset(); const s = await open(), held = deferred();
    try {
      h.fetch = call => call === 2 ? held.promise : clone(h.server); h.flush(); await s.settle(); assert.equal(h.gets, 2);
      await hide(s, lang); assert.deepEqual(bodies(s), []);
      held.resolve([{ ...original }]); await s.settle(); assert.deepEqual(bodies(s), []);
      h.handlers.onMessage({ ...original }); await s.settle(); assert.deepEqual(bodies(s), []); assert.equal(h.maxConcurrent, 1);
    } finally { held.resolve([]); s.unmount(); }
  });
  await tests.test(`${lang}: normal-mode new live row survives an older in-flight outbox snapshot`, async () => {
    reset(); const s = await open(), held = deferred();
    try {
      h.fetch = call => call === 2 ? held.promise : clone(h.server); h.flush(); await s.settle();
      h.server = [{ ...original }, { ...other }]; h.handlers.onMessage({ ...other }); await s.settle();
      assert.deepEqual(bodies(s), [original.text, other.text], "normal live delivery was unnecessarily delayed");
      held.resolve([{ ...original }]); await s.settle();
      assert.deepEqual(bodies(s), [original.text, other.text]); assert.equal(h.gets, 3); assert.equal(h.maxConcurrent, 1);
    } finally { held.resolve([]); s.unmount(); }
  });
  await tests.test(`${lang}: polling, outbox refresh and invalidation share the same in-flight read`, async () => {
    reset(); const s = await open(), held = deferred();
    try {
      h.fetch = call => call === 2 ? held.promise : clone(h.server); h.flush(); await s.settle();
      h.handlers.onClose(); await s.settle();
      const poll = [...h.intervals.values()].find(timer => timer.ms === 7000); assert.ok(poll);
      poll.fn(); h.flush(); changed(); await s.settle(); assert.equal(h.gets, 2); assert.equal(h.maxConcurrent, 1);
      held.resolve([{ ...original }]); await s.settle(); assert.equal(h.gets, 3); assert.equal(h.maxConcurrent, 1);
    } finally { held.resolve([]); s.unmount(); }
  });
  await tests.test(`${lang}: three unchanged seven-second poll ticks do not invalidate their own slow GET`, async () => {
    reset(); const s = await open(), held = deferred(), unintendedFollowUp = deferred();
    try {
      h.handlers.onClose(); await s.settle();
      const poll = [...h.intervals.values()].find(timer => timer.ms === 7000); assert.ok(poll);
      const baselineGets = h.gets;
      h.fetch = call => call === baselineGets + 1 ? held.promise : unintendedFollowUp.promise;
      poll.fn(); await s.settle(); assert.equal(h.gets, baselineGets + 1);
      poll.fn(); poll.fn(); poll.fn(); await s.settle(); assert.equal(h.gets, baselineGets + 1); assert.equal(h.maxConcurrent, 1);
      held.resolve([{ ...original, text: "accepted slow history" }]); await s.settle();
      assert.equal(h.gets, baselineGets + 1, "unchanged polling made the slow response stale and caused another GET");
      assert.deepEqual(bodies(s), ["accepted slow history"]);
    } finally { s.unmount(); held.resolve([]); unintendedFollowUp.resolve([]); }
  });
  await tests.test(`${lang}: failed refresh keeps nonempty history and explicit retry only performs GET`, async () => {
    reset(); const s = await open();
    try {
      h.fetch = call => call === 2 ? Promise.reject(Error("synthetic history offline")) : clone(h.server);
      changed(); await s.settle(); assert.deepEqual(bodies(s), [original.text]);
      const retry = button(s.tree, lang === "ru" ? "Повторить" : "Ҡабатлау"); assert.ok(retry, "nonempty failed history has no retry");
      assert.ok(all(s.tree).some(n => n.props.role === "alert"), "refresh error is not visible/accessibly announced");
      h.server = [{ ...original, text: "recovered history" }]; retry.props.onClick(); await s.settle();
      assert.equal(h.gets, 3); assert.deepEqual(bodies(s), ["recovered history"]);
      assert.equal(h.posts.length + h.edits.length + h.deletes.length, 0);
    } finally { s.unmount(); }
  });
  await tests.test(`${lang}: late REST text receipt is acknowledged but not shown before authorized history`, async () => {
    reset(); const s = await open(), receipt = deferred();
    try {
      h.post = () => receipt.promise;
      const input = all(s.tree).find(n => n.type === "input" && n.props["aria-label"] === (lang === "ru" ? "Сообщение" : "Хәбәр"));
      input.props.onChange({ target: { value: "late own receipt" } }); await s.settle();
      all(s.tree).find(n => n.type === "button" && n.props["aria-label"] === (lang === "ru" ? "Отправить" : "Ебәреү")).props.onClick(); await s.settle();
      assert.equal(h.posts.length, 1); await hide(s, lang); assert.deepEqual(bodies(s), []);
      receipt.resolve({ id: 19, sender_id: 7, text: "late own receipt" }); await s.settle();
      assert.deepEqual(bodies(s), []); assert.equal(h.acknowledgements.length, 1); assert.equal(h.posts.length, 1);
      assert.ok(h.gets >= 2); assert.equal(h.maxConcurrent, 1);
    } finally { receipt.resolve({ id: 19, sender_id: 7, text: "late own receipt" }); s.unmount(); }
  });
  await tests.test(`${lang}: own WS acknowledgement clears outbox separately from unknown-row display`, async () => {
    reset(); const s = await open();
    try {
      await hide(s, lang);
      const receipt = { id: 19, sender_id: 7, text: "late owned echo", request_id: "owned-queued-intent" };
      h.handlers.onAcknowledged(receipt); h.handlers.onMessage(receipt); await s.settle();
      assert.deepEqual(bodies(s), []); assert.equal(h.acknowledgements.length, 1);
      assert.equal(h.acknowledgements[0][1], receipt.request_id); assert.equal(h.posts.length, 0); assert.ok(h.gets >= 2);
    } finally { s.unmount(); }
  });
  await tests.test(`${lang}: background outbox hidden receipt immediately removes a known row even when GET fails`, async () => {
    reset(); const s = await open();
    try {
      h.fetch = () => Promise.reject(Error("unavailable history"));
      h.hiddenReceipt(42, { id: original.id, sender_id: 7, request_id: "original-intent", hidden_for_me: true }); await s.settle();
      assert.deepEqual(bodies(s), []);
      h.handlers.onMessage({ ...original }); await s.settle(); assert.deepEqual(bodies(s), []);
    } finally { s.unmount(); }
  });
  await tests.test(`${lang}: late voice receipt cannot expose a row absent from authorized history`, async () => {
    reset(); const s = await open(), receipt = deferred(); const voiceUrl = "https://synthetic.invalid/voice/history-live.m4a";
    try {
      h.post = () => receipt.promise;
      attachVoice(s, voiceUrl); await s.settle();
      assert.equal(h.posts.length, 1); await hide(s, lang);
      receipt.resolve({ id: 20, sender_id: 7, text: "", voice_url: voiceUrl }); await s.settle();
      assert.deepEqual(bodies(s), []); assert.equal(all(s.tree).filter(n => n.type === "VoiceBubble").length, 0);
      assert.ok(h.gets >= 2); assert.equal(h.posts.length, 1); assert.equal(h.maxConcurrent, 1);
    } finally { receipt.resolve({ id: 20, sender_id: 7, text: "", voice_url: voiceUrl }); s.unmount(); }
  });
  await tests.test(`${lang}: original voice response delayed across a lost channel cannot undo a missed hide`, async () => {
    reset(); const s = await open(), receipt = deferred(); const voiceUrl = "https://synthetic.invalid/delayed.m4a";
    try {
      h.post = () => receipt.promise;
      attachVoice(s, voiceUrl); await s.settle();
      h.server = []; h.handlers.onClose(); await s.settle();
      h.fetch = () => Promise.reject(Error("history unavailable after recovered empty snapshot"));
      receipt.resolve({ id: 20, sender_id: 7, text: "", voice_url: voiceUrl }); await s.settle();
      assert.equal(all(s.tree).filter(n => n.type === "VoiceBubble").length, 0);
      assert.equal(h.posts.length, 1); assert.equal(h.maxConcurrent, 1);
    } finally { receipt.resolve({ id: 20, sender_id: 7, text: "", voice_url: voiceUrl }); s.unmount(); }
  });
  for (const boundary of ["online", "visibility"]) await tests.test(`${lang}: ${boundary} return with empty outbox refreshes history and fences delayed original voice`, async () => {
    reset(); const s = await open(), receipt = deferred(), voiceUrl = "https://synthetic.invalid/return.m4a";
    try {
      h.post = () => receipt.promise;
      attachVoice(s, voiceUrl); await s.settle();
      h.server = [];
      if (boundary === "online") emit("window:online");
      else {
        document.visibilityState = "hidden"; emit("document:visibilitychange"); await s.settle();
        document.visibilityState = "visible"; emit("document:visibilitychange");
      }
      await s.settle(); assert.deepEqual(bodies(s), []); assert.ok(h.gets >= 2);
      h.fetch = () => Promise.reject(Error("history unavailable"));
      receipt.resolve({ id: 20, sender_id: 7, text: "", voice_url: voiceUrl }); await s.settle();
      assert.equal(all(s.tree).filter(n => n.type === "VoiceBubble").length, 0);
      assert.equal(h.posts.length, 1); assert.equal(h.maxConcurrent, 1);
    } finally { document.visibilityState = "visible"; receipt.resolve({ id: 20, sender_id: 7, text: "", voice_url: voiceUrl }); s.unmount(); }
  });
  await tests.test(`${lang}: missed own hide and same-key voice retry accepts content-free receipt`, async () => {
    reset(); const s = await open(), voiceUrl = "https://synthetic.invalid/hidden.m4a";
    try {
      h.post = async () => { throw Error("lost committed response"); };
      attachVoice(s, voiceUrl); await s.settle();
      assert.ok(button(s.tree, lang === "ru" ? "Повторить отправку" : "Ҡабат ебәреү"));
      h.post = async (...args) => ({ id: 20, sender_id: 7, request_id: args[3], hidden_for_me: true });
      h.fetch = () => Promise.reject(Error("history unavailable"));
      button(s.tree, lang === "ru" ? "Повторить отправку" : "Ҡабат ебәреү").props.onClick(); await s.settle();
      assert.equal(button(s.tree, lang === "ru" ? "Повторить отправку" : "Ҡабат ебәреү"), undefined);
      assert.equal(all(s.tree).filter(n => n.type === "VoiceBubble").length, 0);
      assert.equal(h.posts.length, 2); assert.equal(h.posts[0][3], h.posts[1][3]);
    } finally { s.unmount(); }
  });
  await tests.test(`${lang}: unknown voice reconciliation and live invalidation share the held history request`, async () => {
    reset(); const s = await open(), held = deferred();
    const voiceUrl = "https://synthetic.invalid/voice/reconcile-live.m4a";
    const voice = { id: 20, sender_id: 7, text: "", voice_url: voiceUrl };
    try {
      h.fetch = call => call === 2 ? held.promise : clone(h.server);
      h.post = async () => { throw Error("synthetic lost voice reply"); };
      attachVoice(s, voiceUrl); await s.settle();
      assert.equal(h.gets, 2); assert.equal(h.posts.length, 1);
      h.server = [{ ...original }, voice]; changed(); await s.settle(); assert.equal(h.gets, 2);
      held.resolve([{ ...original }]); await s.settle();
      assert.equal(h.gets, 3); assert.equal(h.maxConcurrent, 1); assert.equal(h.posts.length, 1);
      assert.equal(all(s.tree).filter(n => n.type === "VoiceBubble").length, 1);
      assert.equal(button(s.tree, lang === "ru" ? "Повторить отправку" : "Ҡабат ебәреү"), undefined);
    } finally { held.resolve([]); s.unmount(); }
  });
  for (const boundary of ["owner", "unmount"]) await tests.test(`${lang}: ${boundary} fences held history and retained invalidation`, async () => {
    reset(); const s = await open(), held = deferred();
    try {
      h.fetch = call => call === 2 ? held.promise : clone(h.server); changed(); await s.settle();
      const retained = h.handlers.onHistoryChanged;
      if (boundary === "owner") h.generation = "synthetic-owner-B"; else s.unmount();
      retained(); held.resolve([{ ...original, text: "private late old owner row" }]); await s.settle();
      assert.equal(h.gets, 2); assert.ok(!bodies(s).includes("private late old owner row"));
    } finally { held.resolve([]); s.unmount(); }
  });
}
tests.done();
