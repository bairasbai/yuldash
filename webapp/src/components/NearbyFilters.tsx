// ================================================================
//  Ряд фильтров ленты «Ближайшие поездки»: Откуда · Куда · Когда · Фильтры.
//  Зеркало NearbyFiltersPanel.kt и NearbyCityFilter.kt (Android).
//
//  Было двенадцать чипов в одном ряду: условия листались вбок, «Тихая поездка» пряталась за
//  краем экрана. Теперь каждый чип — один вопрос (где, куда, когда, какие условия), а ответ
//  выбирают в нижней шторке; выбранное видно прямо на чипе («Откуда · Баймак +1»,
//  «Когда · Завтра», «Фильтры · 2»).
// ================================================================
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { useLang } from "../i18n/lang";
import { GROUP_SIZES } from "../nearbySeats";
import type { NearbyCityFilter } from "../nearbyCityFilter";
import {
  chosenNames,
  cityChipLabel,
  cityRows,
  dayOptions,
  isOtherDay,
  isPickableDay,
  localDayIso,
  NEARBY_CONDITIONS,
  otherDayLabel,
  showRidesLabel,
  toggleCondition,
  whenChipLabel,
  type NearbyCondition,
} from "../nearbyFeed";
import CityField from "./CityField";
import SearchHistory from "./SearchHistory";
import { getSessionGeneration } from "../api/client";
import { recordSearch, searchRouteKey, type SearchRoute } from "../utils/searchHistory";
import { storageFenced } from "../utils/storageHealth";
import { moveRadioFocus, useSheetExit } from "./useSheetExit";
import { ConditionIcon } from "./conditionIcons";
import { IconCalendar, IconCheck, IconClose, IconFlag, IconPin, IconShield, IconTune, IconUsers } from "./Icons";

// ---------------------------------------------------------------- шторка и строки

/**
 * Нижняя шторка ленты: заголовок (+ действие справа, например «Сбросить») и содержимое.
 * Закрывается тапом по затемнению, Esc, крестиком и кнопкой внутри — одинаково: шторка уезжает
 * вниз, затемнение гаснет (пара к появлению `sheetUp` / `fadeIn`, `useSheetExit`), и только потом `onClose`
 * убирает её со страницы. Раньше она пропадала мгновенно (п.3 «Готово»). Фокус уходит внутрь и возвращается на чип.
 */
export function NearbySheet({
  title,
  onClose,
  action,
  children,
}: {
  title: string;
  /** Шторка уже уехала — убери её со страницы. */
  onClose: () => void;
  action?: ReactNode;
  /** Функцией — когда кнопке внутри («Готово», выбор дня) нужно закрыть шторку тем же движением. */
  children: ReactNode | ((close: () => void) => ReactNode);
}) {
  const { appText } = useLang();
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  // Фокус — на саму шторку (useSheetExit), а не на поле поиска: иначе на телефоне сразу вылезла бы
  // клавиатура. Esc, Tab по кругу и возврат фокуса на чип — тоже в хуке, одно на все шторки.
  const exit = useSheetExit(onClose, dialogRef);
  const close = exit.close;

  return exit.portal(
    <div className={exit.backdropClass} onClick={close} role="presentation">
      <div
        ref={dialogRef}
        className="sheet nbs"
        {...exit.dialogProps}
        aria-labelledby={titleId}
        onClick={(e) => e.stopPropagation()}
        onAnimationEnd={exit.onAnimationEnd}
      >
        <div className="sheet__grip" aria-hidden />
        <div className="nbs__head">
          <h2 className="nbs__title" id={titleId}>
            {title}
          </h2>
          {action}
          <button type="button" className="nbs__close" onClick={close} aria-label={appText("Закрыть", "Ябырға")}>
            <IconClose size={22} />
          </button>
        </div>
        <div className="nbs__body">{typeof children === "function" ? children(close) : children}</div>
      </div>
    </div>
  );
}

/**
 * Строка-галочка шторок ленты (города, условия, день): вся строка — цель нажатия ≥48, читалка
 * экрана слышит «флажок, отмечен» (`role="radio"` — «переключатель», для выбора одного из).
 */
export function NearbyCheckRow({
  label,
  selected,
  icon,
  role = "checkbox",
  tabIndex,
  onToggle,
}: {
  label: string;
  selected: boolean;
  icon?: ReactNode;
  role?: "checkbox" | "radio";
  tabIndex?: number;
  onToggle: () => void;
}) {
  return (
    <button type="button" role={role} aria-checked={selected} tabIndex={tabIndex} className={"nbs-row" + (selected ? " is-on" : "")} onClick={onToggle}>
      {icon && (
        <span className="nbs-row__icon" aria-hidden>
          {icon}
        </span>
      )}
      <span className="nbs-row__label">{label}</span>
      <span className="nbs-row__check" aria-hidden>
        <IconCheck size={20} />
      </span>
    </button>
  );
}

/** Чип, открывающий шторку. Выбранное — цветом и словами на самом чипе («Когда · Завтра»). */
function FeedChip({ icon, label, on, expanded, onClick }: {
  icon: ReactNode; label: string; on: boolean; expanded: boolean; onClick: () => void;
}) {
  return (
    <button type="button" className={"fchip" + (on ? " is-on" : "")} aria-haspopup="dialog" aria-expanded={expanded} onClick={onClick}>
      <span className="fchip__icon" aria-hidden>
        {icon}
      </span>
      {label}
    </button>
  );
}

export function NearbySeatsChip({ seats, onChange }: { seats: number; onChange: (next: number) => void }) {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<number | null>(null);
  const title = appText("Сколько вас едет", "Нисәү бараһығыҙ");
  const selectedIndex = GROUP_SIZES.indexOf(preview ?? seats);
  return (
    <>
      <FeedChip icon={<IconUsers size={15} />} label={appText(`Мест: ${seats}`, `Урын: ${seats}`)}
        on={seats > 1} expanded={open} onClick={() => { setPreview(null); setOpen(true); }} />
      {open && (
        <NearbySheet title={title} onClose={() => setOpen(false)}>
          {(close) => (
            <div role="radiogroup" aria-label={title} onKeyDown={(event) => {
              const next = moveRadioFocus(event);
              if (next !== undefined) setPreview(GROUP_SIZES[next]);
            }}>
              {GROUP_SIZES.map((count, index) => (
                <NearbyCheckRow key={count} label={String(count)} role="radio" selected={index === selectedIndex}
                  tabIndex={index === Math.max(0, selectedIndex) ? 0 : -1}
                  onToggle={() => { onChange(count); close(); }} />
              ))}
            </div>
          )}
        </NearbySheet>
      )}
    </>
  );
}

// ---------------------------------------------------------------- «Когда»

/** Чип «Когда» + шторка дня. Выбор одного из вариантов — шторка закрывается сразу. */
export function NearbyWhenChip({ day, onChange }: { day: string | null; onChange: (day: string | null) => void }) {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  return (
    <>
      <FeedChip icon={<IconCalendar size={15} />} label={whenChipLabel(day, new Date(), appText)} on={day != null} expanded={open} onClick={() => setOpen(true)} />
      {open && (
        <NearbySheet title={appText("Когда едем", "Ҡасан барабыҙ")} onClose={() => setOpen(false)}>
          {(close) => (
            <NearbyDayOptions
              day={day}
              onPick={(next) => {
                onChange(next);
                close();
              }}
            />
          )}
        </NearbySheet>
      )}
    </>
  );
}

/**
 * Варианты дня (все дни / сегодня / завтра) и «Другая дата…»: поездки в РБ планируют на выходные
 * и на неделю вперёд, а не только на «завтра». Календарь — родной, от сегодняшнего дня.
 */
export function NearbyDayOptions({ day, onPick }: { day: string | null; onPick: (day: string | null) => void }) {
  const { appText } = useLang();
  const now = useMemo(() => new Date(), []);
  const [picking, setPicking] = useState(false);
  const [previewIndex, setPreviewIndex] = useState<number | null>(null);
  const dateRef = useRef<HTMLInputElement>(null);
  const other = isOtherDay(day, now);
  const options = dayOptions(now);
  const customIndex = options.length;
  const selectedIndex = previewIndex ?? (other ? customIndex : options.findIndex((o) => day === o.value));

  useEffect(() => {
    if (!picking) return;
    const el = dateRef.current;
    if (!el) return;
    el.focus();
    try {
      el.showPicker?.();
    } catch {
      /* браузер не умеет открывать календарь сам — поле видно, дату выбирают в нём */
    }
  }, [picking]);

  return (
    <div className="nbs__body">
      <div className="nbs__body" role="radiogroup" aria-label={appText("Когда едем", "Ҡасан барабыҙ")} onKeyDown={(event) => {
        const next = moveRadioFocus(event);
        if (next !== undefined) setPreviewIndex(next);
      }}>
        {options.map((o, index) => (
          <NearbyCheckRow key={o.value ?? "all"} role="radio" label={appText(o.ru, o.ba)} selected={index === selectedIndex}
            tabIndex={index === Math.max(0, selectedIndex) ? 0 : -1}
            onToggle={() => { setPreviewIndex(null); onPick(o.value); }} />
        ))}
        <NearbyCheckRow role="radio" label={otherDayLabel(day, now, appText)} selected={selectedIndex === customIndex}
          tabIndex={selectedIndex === customIndex ? 0 : -1}
          onToggle={() => { setPreviewIndex(customIndex); setPicking(true); }} />
      </div>
      {picking && (
        <label className="field nbs__date">
          <span className="field__label">{appText("Дата поездки", "Сәфәр көнө")}</span>
          <input
            ref={dateRef}
            className="field__input"
            type="date"
            min={localDayIso(now)}
            value={other && day ? day : ""}
            onChange={(e) => {
              // Прошедший день и пустое поле (человек стёр дату) ленту не меняют.
              if (isPickableDay(e.target.value, now)) {
                setPreviewIndex(null);
                onPick(e.target.value);
              }
            }}
          />
        </label>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- «Фильтры» (условия)

/**
 * Чип «Фильтры · N» + шторка условий. Условия применяются сразу (лента за шторкой обновляется),
 * кнопка внизу показывает, сколько поездок осталось, — человек видит цену каждой галочки.
 */
export function NearbyConditionsChip({
  chosen,
  onChange,
  verifiedOnly,
  total,
}: {
  chosen: readonly NearbyCondition[];
  onChange: (next: NearbyCondition[]) => void;
  verifiedOnly: boolean;
  total: number;
}) {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  const base = appText("Фильтры", "Фильтрҙар");
  return (
    <>
      <FeedChip icon={<IconTune size={15} />} label={chosen.length ? `${base} · ${chosen.length}` : base} on={chosen.length > 0} expanded={open} onClick={() => setOpen(true)} />
      {open && (
        <NearbySheet
          title={base}
          onClose={() => setOpen(false)}
          action={
            chosen.length > 0 ? (
              <button type="button" className="nbs__reset" onClick={() => onChange([])}>
                {appText("Сбросить", "Бушатырға")}
              </button>
            ) : null
          }
        >
          {(close) => (
            <>
              <NearbyConditionsList chosen={chosen} onChange={onChange} verifiedOnly={verifiedOnly} />
              <button type="button" className="btn-primary nbs__cta" onClick={close}>
                <span aria-live="polite">{showRidesLabel(total, appText)}</span>
              </button>
            </>
          )}
        </NearbySheet>
      )}
    </>
  );
}

/** Пояснение «только проверенные» + галочки условий. */
export function NearbyConditionsList({
  chosen,
  onChange,
  verifiedOnly,
}: {
  chosen: readonly NearbyCondition[];
  onChange: (next: NearbyCondition[]) => void;
  verifiedOnly: boolean;
}) {
  const { appText } = useLang();
  return (
    <>
      {/* «Только проверенные» включают в «Безопасности», а режет она эту же ленту. Без строки здесь
          человек видел меньше поездок и не понимал почему. */}
      {verifiedOnly && (
        <p className="nbs-note">
          <IconShield size={20} />
          <span>
            {appText(
              "Показываем только проверенных водителей — так включено в «Безопасности».",
              "Тик тикшерелгән йөрөтөүселәрҙе күрһәтәбеҙ — «Хәүефһеҙлек» бүлегендә шулай ҡабыҙылған."
            )}
          </span>
        </p>
      )}
      <div role="group" aria-label={appText("Фильтры", "Фильтрҙар")} className="nbs__body">
        {NEARBY_CONDITIONS.map((c) => {
          const on = chosen.includes(c.key);
          return (
            <div key={c.key} className="nbs__body">
              <NearbyCheckRow label={appText(c.ru, c.ba)} selected={on} icon={<ConditionIcon condition={c.key} size={20} />} onToggle={() => onChange(toggleCondition(chosen, c.key))} />
              {/* «Только женщины» — это и женщины за рулём, а не одни поездки с такой отметкой. */}
              {c.key === "women" && on && (
                <p className="nbs-hint">{appText("Женщины за рулём и поездки «только для женщин».", "Рулдә ҡатын-ҡыҙҙар һәм «тик ҡатын-ҡыҙ өсөн» сәфәрҙәр.")}</p>
              )}
            </div>
          );
        })}
      </div>
    </>
  );
}

// ---------------------------------------------------------------- «Откуда» и «Куда»

/**
 * Чипы «Откуда» и «Куда» в общем ряду. Нет городов с поездками (старый сервер, пустая база) —
 * не рисуем ничего: пустая шторка хуже.
 */
export function NearbyCityChips({ filter, hasHistory = false, onRepeat }: {
  filter: NearbyCityFilter; hasHistory?: boolean; onRepeat?: () => void;
}) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const [sheet, setSheet] = useState<{ side: "from" | "to"; generation: string; original: string } | null>(null);
  const generation = getSessionGeneration();
  const open = (side: "from" | "to") => setSheet({ side, generation, original: searchRouteKey(filter) });
  const current = sheet?.generation === generation && !storageFenced() ? sheet : null;
  if (!filter.offered && !hasHistory) return null;
  const isFrom = current?.side === "from";
  const accepts = () => current !== null && current.generation === getSessionGeneration() && !storageFenced();
  function close() {
    setSheet(null);
    if (!accepts()) return;
    filter.dropUnchosenFound();
    if (current && current.original !== searchRouteKey(filter)) {
      const labels = Object.fromEntries([...filter.fromOptions, ...filter.toOptions, ...filter.found].map(city => [city.ru, city.ba]));
      void recordSearch(current.generation, { from: filter.from, to: filter.to, labels });
    }
  }
  function repeat(route: SearchRoute) {
    if (!accepts() || !current) return;
    setSheet(null);
    for (const [ru, ba] of Object.entries(route.labels ?? {})) filter.addFound({ ru, ba });
    filter.setFrom([...route.from]);
    filter.setTo([...route.to]);
    onRepeat?.();
  }
  return (
    <>
      <FeedChip
        icon={<IconPin size={15} />}
        label={cityChipLabel(appText("Откуда", "Ҡайҙан"), chosenNames(filter.from, filter.fromOptions, filter.found, ru))}
        on={filter.from.length > 0}
        expanded={isFrom}
        onClick={() => open("from")}
      />
      <FeedChip
        icon={<IconFlag size={15} />}
        label={cityChipLabel(appText("Куда", "Ҡайҙа"), chosenNames(filter.to, filter.toOptions, filter.found, ru))}
        on={filter.to.length > 0}
        expanded={current?.side === "to"}
        onClick={() => open("to")}
      />
      {current && (
        <NearbyCitySheet
          generation={current.generation}
          accepts={accepts}
          onRepeat={repeat}
          title={isFrom ? appText("Откуда", "Ҡайҙан") : appText("Куда", "Ҡайҙа")}
          anyLabel={isFrom ? appText("Все города", "Бөтә ҡалалар") : appText("Любое направление", "Теләһә ҡайҙа")}
          filter={filter}
          isFrom={isFrom}
          onClose={close}
        />
      )}
    </>
  );
}

/**
 * Шторка выбора мест: поиск по справочнику (райцентры, деревни РБ и приграничья — та же строка,
 * что в публикации поездки), «Все города» снимает выбор, ниже — галочки: сначала найденные
 * поиском, потом города, где поездки есть сейчас. Можно несколько.
 */
function NearbyCitySheet({
  generation,
  accepts,
  onRepeat,
  title,
  anyLabel,
  filter,
  isFrom,
  onClose,
}: {
  generation: string;
  accepts: () => boolean;
  onRepeat: (route: SearchRoute) => void;
  title: string;
  anyLabel: string;
  filter: NearbyCityFilter;
  isFrom: boolean;
  onClose: () => void;
}) {
  const { appText } = useLang();
  const [query, setQuery] = useState("");
  const chosen = isFrom ? filter.from : filter.to;
  const options = isFrom ? filter.fromOptions : filter.toOptions;
  const setChosen = (cities: string[]) => {
    if (accepts()) (isFrom ? filter.setFrom : filter.setTo)(cities);
  };
  return (
    <NearbySheet title={title} onClose={onClose}>
      {(close) => (
        <>
          <SearchHistory generation={generation} filter={filter} onRepeat={onRepeat} />
          <CityField
            label={appText("Найти город или деревню", "Ҡала йәки ауыл табыу")}
            value={query}
            onChange={setQuery}
            onPick={(s) => {
              if (!accepts()) return;
              filter.addFound({ ru: s.name_ru, ba: s.name_ba || s.name_ru });
              if (!chosen.includes(s.name_ru)) setChosen([...chosen, s.name_ru]);
              setQuery(""); // выбрали — поле свободно для следующего города
            }}
          />
          <NearbyCheckRow label={anyLabel} selected={chosen.length === 0} onToggle={() => setChosen([])} />
          {cityRows(chosen, options, filter.found).map((city) => {
            const on = chosen.includes(city.ru);
            return (
              <NearbyCheckRow
                key={city.ru}
                label={appText(city.ru, city.ba)}
                selected={on}
                onToggle={() => setChosen(on ? chosen.filter((c) => c !== city.ru) : [...chosen, city.ru])}
              />
            );
          })}
          <button type="button" className="btn-primary nbs__cta" onClick={close}>
            {appText("Готово", "Әҙер")}
          </button>
        </>
      )}
    </NearbySheet>
  );
}
