import assert from "node:assert/strict";
import { bundleComponent, checker, langMock, mount, ofType, text } from "./shallow-harness.mjs";

const t = checker();
const ride = {
  order_id: 701, done_at: "2026-12-20T10:00:00Z", from: "А", to: "Б", price: 317,
  promo_discount_kop: 0, promo_comp_kop: 0, fee_kop: 951, net_kop: 30749,
  paid: false, fee_status: "unpaid", payment_method: "cash",
};

const fares = [
  ride,
  { ...ride, order_id: 702, fee_status: "pending" },
  { ...ride, order_id: 703, fee_status: "void", fee_kop: 0, net_kop: 0, paid: true, unpaid_confirmed: true },
  { ...ride, order_id: 704, fee_status: "paid", net_kop: 0, paid: true, unpaid_confirmed: true },
  { ...ride, order_id: 705, fee_status: "paid", paid: true },
  { ...ride, order_id: 706, fee_status: "none", price: 0, fee_kop: 0, net_kop: 0, paid: true },
];

for (const [lang, receiptLabel, costLabel, unpaidLabel, pendingLabel, voidLabel, paidLabel] of [
  ["ru", id => `Открыть чек поездки №${id}`, "Стоимость поездок", "Комиссия не оплачена", "Оплату проверяем", "Комиссия списана", "Комиссия оплачена"],
  ["ba", id => `№${id} сәфәренең чеген асыу`, "Сәфәрҙәр хаҡы", "Комиссия түләнмәгән", "Түләүҙе тикшерәбеҙ", "Комиссия һүндерелгән", "Комиссия түләнгән"],
]) {
  await t.test("История такси сохраняет копейки в сводке и ведёт в тот же чек (" + lang + ")", async () => {
    const routes = [];
    globalThis.__driverTaxiHistory = {
      routes,
      summary: { rides: fares, total_price: 951, total_fee_kop: 2853, total_net_kop: 92247 },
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
      assert.equal(totals.props.value, "922,47 ₽");
      const lines = ofType(totals.props.children, "MoneyLine");
      assert.equal(lines[0].props.label, costLabel);
      assert.deepEqual(lines.map(line => line.props.value), [
        "951 ₽", "− 28,53 ₽", "922,47 ₽",
      ]);
      const receipts = ofType(tree, "button").filter(node => node.props.className === "taxi-ride-row");
      assert.deepEqual(receipts.map(node => node.props["aria-label"]), fares.map(fare => receiptLabel(fare.order_id)));
      receipts.forEach(node => node.props.onClick());
      assert.deepEqual(routes, fares.map(fare => `/taxi-receipt/${fare.order_id}`));
      const tags = (row) => ofType(row, "span").filter(node => String(node.props.className).startsWith("ride-tag"));
      assert.ok(tags(receipts[0]).some(tag => text(tag) === unpaidLabel));
      assert.ok(tags(receipts[1]).some(tag => text(tag) === pendingLabel));
      assert.ok(tags(receipts[2]).some(tag => text(tag) === voidLabel));
      assert.ok(tags(receipts[3]).some(tag => text(tag) === paidLabel));
      for (const row of [receipts[2], receipts[3]]) {
        assert.ok(tags(row).some(tag => tag.props.className.includes("--danger")));
        assert.ok(tags(row).every(tag => !tag.props.className.includes("--mint")));
      }
      assert.ok(tags(receipts[4]).some(tag => text(tag) === paidLabel && tag.props.className.includes("--mint")));
      const commissionLabels = [unpaidLabel, pendingLabel, paidLabel, voidLabel];
      assert.ok(!tags(receipts[5]).some(tag => commissionLabels.includes(text(tag))));
    } finally {
      view.unmount();
      delete globalThis.__driverTaxiHistory;
    }
  });
}

t.done();
