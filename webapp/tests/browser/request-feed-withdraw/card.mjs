// Text and order from PremiumPassengerRequestCard, RouteOfferSummary and BookingSegmentNote.
// full-card.json is captured from GET /requests/feed by stand.py and compared again in live.mjs.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

export const fullCard = JSON.parse(readFileSync(new URL("full-card.json", import.meta.url), "utf8"));
const messages = {
  ru: {
    metrics: ["Мест", "Бюджет", "По прямой", "Категория"],
    unspecified: ["Договоримся", "Не рассчитано", "Обычная"], time: "Время по договорённости",
    ride: "Рейс", depart: "Выезд рейса", section: "Участок", pickup: "Посадка", dropoff: "Высадка",
    noPickup: "Место посадки не указано — уточни в чате", noDropoff: "Место высадки не указано — уточни в чате",
    timeHint: "Время посадки уточни в чате.", price: "Участок заявки: 500 ₽ за место", detour: "По пути · крюк ≈ 39 км",
    hospital: "В больницу", fresh: "Новый пассажир", rating: "★ 4.5 · 2 оценки", verified: "Проверен",
    prefs: ["Детское кресло", "Багаж", "Без курения"], sent: "Отклик отправлен", withdraw: "Отозвать",
  },
  ba: {
    metrics: ["Урын", "Бюджет", "Тура юлдан", "Төр"],
    unspecified: ["Килешербеҙ", "Иҫәпләнмәгән", "Ғәҙәти"], time: "Ваҡытты килешеп",
    ride: "Сәфәр", depart: "Сәфәрҙең юлға сығыуы", section: "Юл өлөшө", pickup: "Ултырыу", dropoff: "Төшөү",
    noPickup: "Ултырыу урыны күрһәтелмәгән — чатта асыҡла", noDropoff: "Төшөү урыны күрһәтелмәгән — чатта асыҡла",
    timeHint: "Ултырыу ваҡытын чатта асыҡла.", price: "Заявка участкаһы: бер урын 500 ₽", detour: "Юл ыңғайында · урау ≈ 39 км",
    hospital: "Дауаханаға", fresh: "Яңы пассажир", rating: "★ 4.5 · 2 баһа", verified: "Тикшерелгән",
    prefs: ["Балалар ултырғысы", "Йөк", "Тәмәке тартмаҫҡа"], sent: "Яуап ебәрелде", withdraw: "Кире алыу",
  },
};

export async function checkCard(card, row, language, populated) {
  const t = messages[language];
  const expected = populated ? [
    "14.01, 10:30", t.detour, t.ride + ": Сибай → Акъяр", t.depart + ": 14.01, 10:30",
    t.section + ": Ургаза → Акъяр", t.pickup + ": Ургаза", t.dropoff + ": Акъяр", t.timeHint, t.price,
    "2", t.metrics[0], "750 ₽", t.metrics[1], "≈ 108 км", t.metrics[2], t.hospital, t.metrics[3],
    row.passenger_name, t.rating, t.verified, row.comment, ...t.prefs, t.sent, t.withdraw,
  ] : [
    t.time, t.ride, t.noPickup, t.noDropoff, t.timeHint,
    "2", t.metrics[0], t.unspecified[0], t.metrics[1], t.unspecified[1], t.metrics[2], t.unspecified[2], t.metrics[3],
    row.passenger_name, t.fresh, t.sent, t.withdraw,
  ];
  await card.getByRole("button", { name: t.withdraw, exact: true }).waitFor();
  // External SVG symbols can resolve to zero-size shapes even when their <svg> container is present.
  const host = await card.elementHandle();
  await card.page().waitForFunction(el => {
    const symbols = [...el.querySelectorAll("svg use")];
    return symbols.length > 0 && symbols.every(node => {
      const { width, height } = node.getBBox();
      return width > 0 && height > 0;
    });
  }, host, { timeout: 7000 });
  const names = await card.locator("svg use").evaluateAll(nodes => nodes.map(el => el.getAttribute("href").split("#").at(-1)));
  for (const expectedIcon of ["EventSeat", "Payments", "Route", "Badge", "CheckCircle", ...(populated ? ["Schedule", "Verified", "SmokeFree"] : [])]) {
    assert(names.includes(expectedIcon), "Missing card icon " + expectedIcon);
  }
  const visible = (await card.innerText()).split("\n").map(value => value.trim()).filter(Boolean);
  assert(!visible.some(line => line === "→" || /(?:^|:)\s*→|→\s*$/.test(line)), "Empty endpoint in " + visible.join(" | "));
  let remaining = visible.join(" ").replace(/\s+/gu, " ");
  for (const value of [row.from_city, row.to_city, ...expected]) {
    const at = remaining.indexOf(value);
    assert(at >= 0, JSON.stringify({ missingOrOutOfOrder: value, visible }));
    remaining = remaining.slice(at + value.length);
  }
  for (const label of [...t.metrics, row.passenger_name, t.sent, t.withdraw]) {
    assert.equal(await card.getByText(label, { exact: true }).count(), 1, label);
  }
  if (!populated) {
    for (const label of [t.verified, t.detour, t.rating, ...t.prefs]) {
      assert.equal(await card.getByText(label, { exact: true }).count(), 0, label);
    }
  }
  return visible;
}
