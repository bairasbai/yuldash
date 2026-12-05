"use client";

import { useLang } from "./lang";
import { Reveal } from "./Reveal";
import { OrnamentKicker } from "./Ornament";

// Только примеры расширения, не расписание и не предложения мест.
const FUTURE_ROUTES = [
  { from: { ru: "Уфа", ba: "Өфө" }, to: { ru: "Стерлитамак", ba: "Стәрлетамаҡ" } },
  { from: { ru: "Уфа", ba: "Өфө" }, to: { ru: "Сибай", ba: "Сибай" } },
  { from: { ru: "Уфа", ba: "Өфө" }, to: { ru: "Белорецк", ba: "Белорет" } },
  { from: { ru: "Уфа", ba: "Өфө" }, to: { ru: "Нефтекамск", ba: "Нефтекама" } },
  { from: { ru: "Уфа", ba: "Өфө" }, to: { ru: "Октябрьский", ba: "Октябрьский" } },
  { from: { ru: "Сибай", ba: "Сибай" }, to: { ru: "Магнитогорск", ba: "Магнитогорск" } },
];

export function Routes() {
  const { tr, lang } = useLang();

  return (
    <section id="routes" className="relative px-6 py-24">
      <div className="mx-auto max-w-6xl">
        <Reveal className="mx-auto max-w-2xl text-center">
          <OrnamentKicker />
          <h2 className="font-display text-4xl font-extrabold tracking-tight sm:text-5xl">
            {tr("routes_title")}
          </h2>
          <p className="mt-4 text-lg text-white/60">{tr("routes_sub")}</p>
        </Reveal>

        <ul className="mt-14 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {FUTURE_ROUTES.map(({ from, to }) => (
            <li key={from.ru + ":" + to.ru} className="glass rounded-canon p-6 text-center font-display text-lg font-bold">
              {from[lang]} ↔ {to[lang]}
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
