// ================================================================
//  🔄 «Вышла новая версия» — зеркало Android UpdateBanner.
//
//  У сайта, добавленного на экран «Домой», нет магазина приложений:
//  человек может месяцами открывать вкладку, которая давно устарела.
//  Service worker скачивает новую версию сам, но применяет её только
//  после перезагрузки — до этого исправленный баг у человека всё ещё есть.
//
//  Поэтому баннер: обновление СКАЧАНО, осталось нажать. «Позже» уважаем —
//  посреди заказа такси перезагружать страницу нельзя, и решает человек.
// ================================================================
import { useEffect, useRef, useState } from "react";
import { registerSW } from "virtual:pwa-register";
import { useLang } from "../i18n/lang";
import { IconCheck } from "./Icons";

const UPDATE_WAIT_MS = 10_000;

export default function UpdateBanner() {
  const { appText } = useLang();
  const [ready, setReady] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const [phase, setPhase] = useState<"idle" | "applying" | "failed" | "unconfirmed">("idle");
  const apply = useRef<ReturnType<typeof registerSW> | null>(null);
  const pending = useRef<{ timer: number } | null>(null);

  useEffect(() => {
    let active = true;
    apply.current = registerSW({
      immediate: true,
      onNeedRefresh() {
        if (active) setReady(true);
      },
    });
    return () => {
      active = false;
      apply.current = null;
      if (pending.current) window.clearTimeout(pending.current.timer);
      pending.current = null;
    };
  }, []);

  if (!ready || dismissed) return null;

  const updating = phase === "applying";
  const canRetry = phase === "failed" || phase === "unconfirmed";
  const statusText = {
    idle: appText(
      "Обновление уже скачано — нажми, чтобы применить.",
      "Яңыртыу инде йөкләнде — ҡулланыр өсөн баҫ."
    ),
    applying: appText("Применяем обновление…", "Яңыртыуҙы ҡулланабыҙ…"),
    failed: appText("Не удалось применить обновление. Попробуй ещё раз.", "Яңыртыуҙы ҡулланып булманы. Тағы бер ҡабатла."),
    unconfirmed: appText(
      "Применение обновления пока не подтверждено. Можно повторить.",
      "Яңыртыуҙың ҡулланылыуы әлегә раҫланманы. Ҡабатларға мөмкин."
    ),
  }[phase];
  const dismissUpdate = () => {
    if (pending.current) return;
    apply.current = null;
    setDismissed(true);
  };
  const applyUpdate = async () => {
    const update = apply.current;
    if (!update || pending.current) return;
    const finish = (outcome: "failed" | "unconfirmed") => {
      if (pending.current !== attempt) return;
      window.clearTimeout(attempt.timer);
      pending.current = null;
      setPhase(outcome);
    };
    // Запрос активации может завершиться до того, как worker возьмёт управление.
    const attempt = { timer: window.setTimeout(() => finish("unconfirmed"), UPDATE_WAIT_MS) };
    pending.current = attempt;
    setPhase("applying");
    try {
      await update(true);
    } catch {
      finish("failed");
    }
  };

  return (
    <div className="update-banner" role="status">
      <span className="update-banner__ic" aria-hidden>
        <IconCheck size={18} />
      </span>
      <span className="update-banner__text">
        <b>{appText("Вышла новая версия", "Яңы версия сыҡты")}</b>
        <span>{statusText}</span>
      </span>
      <span className="update-banner__actions">
        <button type="button" className="update-banner__later" disabled={updating} onClick={dismissUpdate}>
          {appText("Позже", "Һуңыраҡ")}
        </button>
        <button type="button" className="update-banner__go" disabled={updating} onClick={() => void applyUpdate()}>
          {canRetry ? appText("Повторить", "Ҡабатлау") : appText("Обновить", "Яңыртыу")}
        </button>
      </span>
    </div>
  );
}
