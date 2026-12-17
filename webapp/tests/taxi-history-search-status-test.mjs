import assert from "node:assert/strict";
import { all, bundleComponent, checker, langMock, mount, text } from "./shallow-harness.mjs";

const check=checker();
const fallback={ id:76, status:"expired", role:"passenger", created_at:null,
  from_text:"Test start",to_text:"Test end",passenger_price_kop:0 };
const future=new Date(Date.now()+600_000).toISOString();
const past=new Date(Date.now()-600_000).toISOString();
const timeout={cancel_by:"system",cancel_reason:"stuck_timeout"};
for (const [language,waiting,closed,none,done,cancel] of [
  ["ru","Ожидание машины","Поиск завершён","Машину не нашли","Поездка завершена","Отменена"],
  ["ba","Машина көтөү","Эҙләү тамамланды","Машина табылманы","Сәфәр тамамланды","Кире алынған"],
]) {
  const History=await bundleComponent("src/screens/MyTaxiTripsScreen.tsx",{real:["/utils/format","/utils/serverTime"],mocks:{
    "/i18n/lang":langMock(language),
    "react-router-dom":"export const useNavigate = () => () => {};",
    "/api/instant":"export const fetchMyOrders = async () => globalThis.__taxiHistoryStatusRows;",
    "/api/client":"export class ApiError extends Error {}",
  }});
  for (const [fields,label] of [
    [timeout,closed],
    [{...timeout,wait_until:future},waiting],
    [{wait_until:future},waiting],
    [{wait_until:past},none],
    [{},none],
    [{status:"cancelled"},cancel],
    [{status:"done",passenger_price_kop:17500},done],
  ]) {
    await check.test(`${language}: history shows ${label} for ${JSON.stringify(fields)}`,async()=>{
      globalThis.__taxiHistoryStatusRows=[{...fallback,...fields}];
      const rendered=mount(History);
      rendered.render();
      await rendered.settle();
      const cards=all(rendered.tree).filter(n=>n.props?.className==="money-row");
      assert.equal(cards.length,1);
      const badge=all(cards[0]).find(n=>n.props?.className==="money-row__date");
      assert.equal(text(badge),label);
      assert.equal(cards[0].type,fields.status==="done"?"button":"div");
      rendered.unmount();
    });
  }
  await check.test(`${language}: open history updates at the queue deadline`, async () => {
    const originalNow = Date.now;
    const schedule = globalThis.setTimeout;
    let time = originalNow(), expire;
    const rendered = mount(History);
    try {
      Date.now = () => time;
      globalThis.setTimeout = (fn, delay, ...args) => {
        if (delay !== 60000) return schedule(fn, delay, ...args);
        expire = fn;
      };
      globalThis.__taxiHistoryStatusRows = [{ ...fallback, ...timeout, wait_until: new Date(time + 60000).toISOString() }];
      rendered.render();
      await rendered.settle();
      const badge = () => text(all(rendered.tree).find(n => n.props?.className === "money-row__date"));
      assert.equal(badge(), waiting);
      time += 60000;
      expire();
      await rendered.settle();
      assert.equal(badge(), closed);
    } finally {
      rendered.unmount();
      Date.now = originalNow;
      globalThis.setTimeout = schedule;
    }
  });
}
delete globalThis.__taxiHistoryStatusRows;
check.done();
