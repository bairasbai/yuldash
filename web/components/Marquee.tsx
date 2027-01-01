"use client";

import { m, MotionConfig } from "framer-motion";
import { useLang } from "./lang";
import { usePrefersReducedMotion } from "./useIsMobile";

// Все города республиканского значения + райцентры 54 районов Башкортостана.
// Башкирские названия выверены по башкирской Википедии (ba.wikipedia.org).
// Несколько спорных райцентров оставлены в русской форме — на финальную проверку носителю.
const CITIES: [string, string][] = [
  // Города республиканского значения
  ["Уфа", "Өфө"],
  ["Стерлитамак", "Стәрлетамаҡ"],
  ["Салават", "Салауат"],
  ["Нефтекамск", "Нефтекама"],
  ["Октябрьский", "Октябрьский"],
  ["Сибай", "Сибай"],
  ["Кумертау", "Күмертау"],
  ["Агидель", "Ағиҙел"],
  ["Межгорье", "Межгорье"],
  // Райцентры 54 районов
  ["Аскарово", "Асҡар"],
  ["Раевский", "Раевка"],
  ["Архангельское", "Архангел"],
  ["Аскино", "Асҡын"],
  ["Толбазы", "Толбазы"],
  ["Баймак", "Баймаҡ"],
  ["Бакалы", "Баҡалы"],
  ["Старобалтачево", "Иҫке Балтас"],
  ["Белебей", "Бәләбәй"],
  ["Новобелокатай", "Яңы Балаҡатай"],
  ["Белорецк", "Белорет"],
  ["Бижбуляк", "Бишбүләк"],
  ["Бирск", "Бөрө"],
  ["Языково", "Языково"],
  ["Благовещенск", "Благовещен"],
  ["Буздяк", "Бүздәк"],
  ["Бураево", "Борай"],
  ["Старосубхангулово", "Иҫке Собханғол"],
  ["Красноусольский", "Красноусол"],
  ["Давлеканово", "Дәүләкән"],
  ["Месягутово", "Мәсәғүт"],
  ["Дюртюли", "Дүртөйлө"],
  ["Ермекеево", "Йәрмәкәй"],
  ["Исянгулово", "Исәнгол"],
  ["Зилаир", "Йылайыр"],
  ["Иглино", "Иглин"],
  ["Верхнеяркеево", "Үрге Яркәй"],
  ["Ишимбай", "Ишембай"],
  ["Калтасы", "Ҡалтасы"],
  ["Караидель", "Ҡариҙел"],
  ["Кармаскалы", "Ҡырмыҫҡалы"],
  ["Верхние Киги", "Үрге Ҡыйғы"],
  ["Николо-Берёзовка", "Николо-Берёзовка"],
  ["Мраково", "Мораҡ"],
  ["Кушнаренково", "Кушнаренко"],
  ["Ермолаево", "Ермолаево"],
  ["Мелеуз", "Мәләүез"],
  ["Большеустьикинское", "Оло Ыҡ"],
  ["Мишкино", "Мишкә"],
  ["Киргиз-Мияки", "Ҡырғыҙ-Миәкә"],
  ["Красная Горка", "Красная Горка"],
  ["Малояз", "Малаяҙ"],
  ["Стерлибашево", "Стәрлебаш"],
  ["Верхние Татышлы", "Үрге Тәтешле"],
  ["Туймазы", "Туймазы"],
  ["Учалы", "Учалы"],
  ["Фёдоровка", "Федоровка"],
  ["Акъяр", "Аҡъяр"],
  ["Чекмагуш", "Саҡмағош"],
  ["Чишмы", "Шишмә"],
  ["Шаран", "Шаран"],
  ["Янаул", "Яңауыл"],
];

export function Marquee() {
  const reduce = usePrefersReducedMotion();
  const { lang } = useLang();
  const names = CITIES.map((c) => (lang === "ba" ? c[1] : c[0]));
  const row = reduce ? names : [...names, ...names];

  return (
    <section className="relative overflow-hidden border-y border-white/5 py-6" aria-hidden={!reduce || undefined}>
      <div className="pointer-events-none absolute inset-y-0 left-0 z-10 w-24 bg-gradient-to-r from-night to-transparent" />
      <div className="pointer-events-none absolute inset-y-0 right-0 z-10 w-24 bg-gradient-to-l from-night to-transparent" />

      <div
        className={reduce ? "overflow-x-auto" : undefined}
        role={reduce ? "region" : undefined}
        aria-label={reduce ? (lang === "ba" ? "Башҡортостан ҡалалары" : "Города Башкортостана") : undefined}
        tabIndex={reduce ? 0 : undefined}
      >
        <MotionConfig reducedMotion={reduce ? "always" : "never"}>
          <m.div
            key={reduce ? "still" : "animated"}
            className="flex w-max items-center gap-10"
            animate={reduce ? { x: 0 } : { x: ["0%", "-50%"] }}
            transition={reduce ? { duration: 0 } : { duration: 240, repeat: Infinity, ease: "linear" }}
          >
            {/* Разделитель — простая золотая точка (не SVG-курай): 148 SVG-курая
                давали ~3000 DOM-узлов (половина страницы) и тормозили рендер/гидрацию. */}
            {row.map((city, i) => (
              <div key={i} className="flex items-center gap-10">
                <span className="whitespace-nowrap font-display text-xl font-bold text-white/45 transition-colors hover:text-white/80 sm:text-2xl">
                  {city}
                </span>
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-gold-light/40" aria-hidden="true" />
              </div>
            ))}
          </m.div>
        </MotionConfig>
      </div>
    </section>
  );
}
