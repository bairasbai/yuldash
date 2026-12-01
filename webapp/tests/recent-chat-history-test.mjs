import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount } from "./shallow-harness.mjs";

const tests = checker();
const h = globalThis.__recentChat = {};
const old = { id: 17, text: "previous", sender_id: 8 };
const newer = { id: 18, text: "newly received", sender_id: 8 };
const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};
globalThis.window = {
  setInterval(fn) { h.intervals.set(++h.serial, fn); return h.serial; },
  clearInterval(id) { h.intervals.delete(id); },
  setTimeout(fn, delay) { h.timeouts.set(++h.serial, { fn, delay }); return h.serial; },
  clearTimeout(id) { h.timeouts.delete(id); },
};
const bodies = (screen) => all(screen.tree)
  .filter((node) => node.type === "ChatMessageBody").map((node) => node.props.text);

for (const mode of ["Instant", "Parcel"]) {
  for (const lang of ["ru", "ba"]) {
    const Root = await bundleComponent(`src/screens/${mode}ChatScreen.tsx`, {
      real: ["/utils/useRecentChatHistory", "/utils/taxiChatWriteWindow"],
      mocks: {
        "/i18n/lang": langMock(lang),
        "react-router-dom": `export const useNavigate=()=>()=>{},useParams=()=>({orderId:'42',parcelId:'42'});`,
        "/auth/AuthProvider": `export const useAuth=()=>({user:{id:7}});`,
        "/api/client": `export class ApiError extends Error{};export const getSessionGeneration=()=>globalThis.__recentChat.generation;`,
        "/api/instant": `export const fetchInstantOrder=async()=>globalThis.__recentChat.order;`,
        "/api/parcels": `export const fetchMyParcels=async()=>[],fetchCarrying=async()=>[];`,
        "/api/chat": `const h=()=>globalThis.__recentChat;
          const read=(id,signal)=>{h().reads.push({id,signal});return h().fetch();};
          const open=(id,handlers)=>{h().handlers=handlers;return {close(){},send(...args){h().socketSends.push(args);return false;}};};
          export const fetchOrderMessages=read,fetchParcelMessages=read,openOrderChat=open,openParcelChat=open,
            sendOrderMessageRest=(...args)=>{h().restSends.push(args);return h().send();},sendParcelMessageRest=()=>{};`,
      },
    });
    async function open(fetch, order = {status: "accepted"}) {
      Object.assign(h, { generation: "test-login-A", intervals: new Map(), timeouts: new Map(), reads: [], serial: 0, fetch, order, restSends: [], socketSends: [] });
      const outer = mount(Root);
      const tree = outer.render();
      if (typeof tree.type !== "function") {
        await outer.settle();
        return outer;
      }
      outer.unmount();
      const screen = mount(tree.type, tree.props);
      await screen.settle();
      return screen;
    }
    const poll = () => {
      assert.equal(h.intervals.size, 1);
      [...h.intervals.values()][0]();
    };
    await tests.test(`${mode}/${lang}: delayed initial history does not replace a live message`, async () => {
      const initial = deferred();
      const screen = await open(() => initial.promise);
      try {
        h.handlers.onOpen();
        h.handlers.onMessage(newer);
        await screen.settle();
        assert.deepEqual(bodies(screen), [newer.text]);
        initial.resolve([old]);
        await screen.settle();
        assert.deepEqual(bodies(screen), [old.text, newer.text]);
        h.handlers.onMessage(newer);
        await screen.settle();
        assert.deepEqual(bodies(screen), [old.text, newer.text]);
      } finally { initial.resolve([]); screen.unmount(); }
    });
    await tests.test(`${mode}/${lang}: only one fallback history read; old duplicates do not restore hidden rows`, async () => {
      const next = deferred();
      const screen = await open(() => Promise.resolve([old]));
      try {
        h.fetch = () => next.promise;
        poll();
        poll();
        assert.equal(h.reads.length, 2);
        h.handlers.onMessage(old);
        h.handlers.onMessage(newer);
        next.resolve([]);
        await screen.settle();
        assert.deepEqual(bodies(screen), [newer.text]);
        h.fetch = () => Promise.resolve([{ ...newer, text: "server confirmed" }]);
        poll();
        await screen.settle();
        assert.deepEqual(bodies(screen), ["server confirmed"]);
      } finally { next.resolve([]); screen.unmount(); }
    });
    await tests.test(`${mode}/${lang}: a timed-out poll cannot overwrite the next history response`, async () => {
      const held = deferred();
      const screen = await open(() => Promise.resolve([old]));
      try {
        h.fetch = () => held.promise;
        poll();
        [...h.timeouts.values()].at(-1).fn();
        assert.equal(h.reads[1].signal.aborted, true);
        h.fetch = () => Promise.resolve([newer]);
        poll();
        await screen.settle();
        assert.deepEqual(bodies(screen), [newer.text]);
        held.resolve([old]);
        await screen.settle();
        assert.deepEqual(bodies(screen), [newer.text]);
      } finally { held.resolve([]); screen.unmount(); }
    });
    await tests.test(`${mode}/${lang}: outdated login response and socket event are ignored`, async () => {
      const initial = deferred();
      const screen = await open(() => initial.promise);
      try {
        h.generation = "test-login-B";
        h.handlers.onMessage(newer);
        initial.resolve([old]);
        await screen.settle();
        assert.deepEqual(bodies(screen), []);
      } finally { initial.resolve([]); screen.unmount(); }
    });
    if (mode === "Instant") {
      for (const role of ["passenger", "driver"]) {
        await tests.test(`Taxi lost item/${role}/${lang}: REST confirmation survives stale poll and input locks at expiry`, async () => {
          const held = deferred();
          const now = Date.now;
          const end = Date.parse("2026-12-01T12:00:00.000Z");
          Date.now = () => end - 1000;
          let screen;
          try {
            screen = await open(() => Promise.resolve([old]), { role, status: "done", lost_item_until: "2026-12-01T12:00:00.000" });
            h.fetch = () => held.promise;
            poll();
            const quick = () => all(screen.tree).find((node) => node.type === "QuickReplies");
            const callbacks = quick().props;
            h.send = () => Promise.resolve(newer);
            callbacks.onPick("lost item");
            await screen.settle();
            assert.deepEqual(h.restSends, [[42, "lost item"]]);
            assert.deepEqual(h.socketSends, []);
            assert.deepEqual(bodies(screen), [old.text, newer.text]);
            held.resolve([old]);
            await screen.settle();
            assert.deepEqual(bodies(screen), [old.text, newer.text]);

            Date.now = () => end;
            [...h.timeouts.values()].find(({ delay }) => delay === 1000).fn();
            await screen.settle();
            assert.equal(quick(), undefined);
            callbacks.onPick("late click");
            assert.equal(h.restSends.length, 1);
            assert.deepEqual(bodies(screen), [old.text, newer.text]);
          } finally {
            screen?.unmount();
            held.resolve([]);
            Date.now = now;
          }
        });
      }
    }
    await tests.test(`${mode}/${lang}: leaving chat aborts an unfinished read`, async () => {
      const held = deferred();
      const screen = await open(() => held.promise);
      try {
        const signal = h.reads[0].signal;
        screen.unmount();
        assert.equal(signal.aborted, true);
      } finally { held.resolve([]); }
    });
  }
}
tests.done();
