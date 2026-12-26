import assert from "node:assert/strict";
import { bundleComponent, checker, langMock, mount, ofType } from "./shallow-harness.mjs";

const t = checker();
const ride = {
  order_id: 701, done_at: "2026-12-20T10:00:00Z", from: "А", to: "Б", price: 317,
  promo_discount_kop: 0, promo_comp_kop: 0, fee_kop: 951, net_kop: 30749,
  paid: false, fee_status: "unpaid", payment_method: "cash",
};

for (const [lang, openLabel, costLabel] of [
  ["ru", "Открыть чек поездки", "Стоимость поездок"],
  ["ba", "Сәфәр чеген асыу", "Сәфәрҙәр хаҡы"],
]) {
  await t.test("История такси сохраняет копейки в сводке и ведёт в тот же чек (" + lang + ")", async () => {
    const routes = [];
    globalThis.__driverTaxiHistory = {
      routes,
      summary: { rides: [ride], total_price: ride.price, total_fee_kop: ride.fee_kop, total_net_kop: ride.net_kop },
    };
    const Screen = await bundleComponent("src/screens/DriverTaxiRidesScreen.tsx", {
      real: ["/utils/format", "/utils/serverTime"],
      mocks: {
        "/i18n/lang": langMock(lang),
        "/api/driver": "export const fetchDriverTaxiRides = async () => globalThis.__driverTaxiHistory.summary;",
        "react-router-dom": "export const useNavigate = () => path => globalThis.__driverTaxiHistory.routes.push(path);",
      },
    });
    const view = mount(Screen);
    try {
      const tree = await view.settle();
      const [totals] = ofType(tree, "MoneyTotalsCard");
      assert.equal(totals.props.value, "307,49 ₽");
      const lines = ofType(totals.props.children, "MoneyLine");
      assert.equal(lines[0].props.label, costLabel);
      assert.deepEqual(lines.map(line => line.props.value), [
        "317 ₽", "− 9,51 ₽", "307,49 ₽",
      ]);
      const receiptButton = ofType(tree, "button").find(node => node.props["aria-label"] === openLabel);
      assert.ok(receiptButton);
      receiptButton.props.onClick();
      assert.deepEqual(routes, ["/taxi-receipt/701"]);
    } finally {
      view.unmount();
      delete globalThis.__driverTaxiHistory;
    }
  });
}

t.done();
