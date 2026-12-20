import {
  useCallback, useRef, useState,
  type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent, type ReactNode, type RefObject,
} from "react";
import { useLang } from "../i18n/lang";

export type TaxiSheetStop = "peek" | "half" | "full";
const STOPS: TaxiSheetStop[] = ["peek", "half", "full"];
/** Насколько надо потянуть шапку, чтобы шторка переехала на соседнее положение — как в Android. */
const SWIPE_THRESHOLD = 48;

function useTaxiSectionRef(toggle: RefObject<HTMLButtonElement>) {
  const section = useRef<HTMLDivElement | null>(null);
  return useCallback((node: HTMLDivElement | null) => {
    const previous = section.current;
    const button = toggle.current;
    // React снимает ref перед удалением секции из DOM.
    if (!node && previous?.contains(previous.ownerDocument.activeElement) && button?.isConnected) {
      button.focus({ preventScroll: true });
    }
    section.current = node;
  }, [toggle]);
}

/**
 * Общая шторка такси — зеркало Android TaxiSheetScaffold: карта во весь экран, поверх неё
 * панель с положениями peek / half / full. Высота идёт по содержимому, тянут за всю
 * шапку, жест — шагами: вверх на положение выше, вниз — ниже. Главное действие — в подвале,
 * вне прокрутки, видно в любом положении.
 */
export default function TaxiSheet({
  map,
  header,
  body,
  extra,
  footer,
  overlay,
  stop: controlled,
  onStopChange,
  initialStop = "half",
  maxStop = "full",
  halfBodyFraction = 0.38,
}: {
  map: ReactNode;
  header: ReactNode;
  body?: ReactNode;
  extra?: ReactNode;
  footer?: ReactNode;
  overlay?: ReactNode;
  stop?: TaxiSheetStop;
  onStopChange?: (stop: TaxiSheetStop) => void;
  initialStop?: TaxiSheetStop;
  /** Экран ожидания водителя ограничивает панель положением half. */
  maxStop?: Exclude<TaxiSheetStop, "peek">;
  /** Доля экрана под тело в положении half; в full — 0.56, как в Android. */
  halfBodyFraction?: number;
}) {
  const { appText } = useLang();
  const toggleRef = useRef<HTMLButtonElement>(null);
  const bodyRef = useTaxiSectionRef(toggleRef);
  const extraRef = useTaxiSectionRef(toggleRef);
  const [inner, setInner] = useState<TaxiSheetStop>(initialStop);
  const maxIndex = STOPS.indexOf(maxStop);
  const stopIndex = Math.min(STOPS.indexOf(controlled ?? inner), maxIndex);
  const stop = STOPS[stopIndex];
  const expanded = stop === maxStop;
  const setStop = (next: TaxiSheetStop) => {
    if (next === stop) return;
    setInner(next);
    onStopChange?.(next);
  };
  const step = (delta: 1 | -1) => {
    const next = Math.min(maxIndex, Math.max(0, stopIndex + delta));
    setStop(STOPS[next]);
  };

  // Копим жест до отпускания: решение принимаем один раз, а не на каждом кадре.
  const drag = useRef<{ id: number; startY: number } | null>(null);
  const moved = useRef(false);
  // Поля и действия заголовка используют свои события. Кнопка панели остаётся зоной хвата.
  const fromControl = (target: EventTarget | null, grip: HTMLDivElement) => {
    if (!(target instanceof Element)) return false;
    const control = target.closest("input, textarea, select, button, a, [role='button'], [contenteditable], [tabindex]");
    return control !== null && grip.contains(control) && control !== toggleRef.current;
  };
  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!e.isPrimary || e.button !== 0 || fromControl(e.target, e.currentTarget)) return;
    drag.current = { id: e.pointerId, startY: e.clientY };
    moved.current = false;
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const current = drag.current;
    if (current?.id === e.pointerId && Math.abs(e.clientY - current.startY) > 6) moved.current = true;
  };
  const onPointerUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    const current = drag.current;
    if (current?.id !== e.pointerId) return;
    const swipe = e.clientY - current.startY;
    drag.current = null;
    if (swipe < -SWIPE_THRESHOLD) step(1);
    else if (swipe > SWIPE_THRESHOLD) step(-1);
  };
  const onGripClick = (e: ReactMouseEvent<HTMLDivElement>) => {
    if (fromControl(e.target, e.currentTarget) || (e.detail > 0 && moved.current)) return;
    setStop(expanded ? STOPS[maxIndex - 1] : maxStop);
  };

  const bodyFraction = stop === "full" ? 0.56 : halfBodyFraction;

  return (
    <div className="taxi-sheet-scaffold" data-stop={stop}>
      <div className="taxi-sheet-scaffold__map">{map}</div>
      <section className="taxi-sheet" aria-label={appText("Панель поездки", "Сәфәр панеле")}>
        <div
          className="taxi-sheet__grip"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={(e) => { if (drag.current?.id === e.pointerId) drag.current = null; }}
          onClick={onGripClick}
        >
          <button
            ref={toggleRef}
            type="button"
            aria-label={expanded ? appText("Свернуть панель", "Панелде йыйыу") : appText("Развернуть панель", "Панелде йәйеү")}
            style={{
              display: "grid", placeItems: "center", width: "100%", minHeight: "calc(2 * var(--space-xl))",
              padding: 0, border: 0, background: "transparent", cursor: "inherit",
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowUp") { e.preventDefault(); step(1); }
              if (e.key === "ArrowDown") { e.preventDefault(); step(-1); }
            }}
          >
            <span className="taxi-sheet__handle" aria-hidden />
          </button>
          <div className="taxi-sheet__header">{header}</div>
        </div>
        <div className="taxi-sheet__body" style={{ maxHeight: `calc(${bodyFraction} * 100dvh)` }}>
          {stop !== "peek" && body && <div ref={bodyRef} className="taxi-sheet__section">{body}</div>}
          {stop === "full" && extra && <div ref={extraRef} className="taxi-sheet__section">{extra}</div>}
        </div>
        {footer && <div className="taxi-sheet__footer">{footer}</div>}
      </section>
      {overlay}
    </div>
  );
}

/** Круглая кнопка поверх карты (свернуть, SOS) — Surface(CircleShape, CanonSurface, 48/52). */
export function TaxiSheetOverlayButton({
  position,
  label,
  onClick,
  children,
  large = false,
}: {
  position: "left" | "right";
  label: string;
  onClick: () => void;
  children: ReactNode;
  large?: boolean;
}) {
  return (
    <button
      type="button"
      className={"taxi-sheet__overlay-btn taxi-sheet__overlay-btn--" + position + (large ? " is-large" : "")}
      onClick={onClick}
      aria-label={label}
    >
      {children}
    </button>
  );
}
