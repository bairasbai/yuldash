"use client";

import { useEffect, useState } from "react";
import { usePrefersReducedMotion } from "./useIsMobile";

/**
 * Печатающаяся строка: набирает фразу, держит паузу, стирает, берёт следующую.
 * При prefers-reduced-motion — просто показывает первую фразу без анимации.
 * Каретка мигает через CSS (.tw-caret).
 */
export function Typewriter({
  phrases,
  typeMs = 55,
  deleteMs = 28,
  holdMs = 1700,
  className = "",
  startDelayMs = 600,
  once = false,
}: {
  phrases: string[];
  typeMs?: number;
  deleteMs?: number;
  holdMs?: number;
  className?: string;
  startDelayMs?: number;
  once?: boolean;
}) {
  const reduce = usePrefersReducedMotion();
  const [text, setText] = useState("");
  if ((reduce || phrases.length === 0) && text !== "") setText("");

  useEffect(() => {
    if (reduce || phrases.length === 0) return;
    let index = 0;
    let phase: "type" | "hold" | "delete" = "type";
    let timer: ReturnType<typeof setTimeout>;
    let pos = 0;
    let cancelled = false;

    const tick = () => {
      if (cancelled) return;
      const full = phrases[index % phrases.length] ?? "";

      if (phase === "type") {
        pos++;
        setText(full.slice(0, pos));
        if (pos >= full.length) {
          if (once) return; // одноразовый набор — останавливаемся на полной фразе
          phase = "hold";
          timer = setTimeout(tick, holdMs);
        } else {
          timer = setTimeout(tick, typeMs);
        }
      } else if (phase === "hold") {
        phase = "delete";
        timer = setTimeout(tick, deleteMs);
      } else {
        pos--;
        setText(full.slice(0, Math.max(pos, 0)));
        if (pos <= 0) {
          phase = "type";
          index++;
          timer = setTimeout(tick, 320);
        } else {
          timer = setTimeout(tick, deleteMs);
        }
      }
    };

    timer = setTimeout(tick, startDelayMs);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // фразы фиксированы по языку; смена языка пересоздаёт компонент через key
  }, [reduce, phrases, typeMs, deleteMs, holdMs, startDelayMs, once]);

  return (
    <span className={className} aria-live="polite">
      {reduce ? phrases[0] ?? "" : text}
      {!reduce && <span className="tw-caret" aria-hidden="true" />}
    </span>
  );
}
