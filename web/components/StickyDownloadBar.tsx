"use client";

import { useEffect, useState } from "react";
import { AnimatePresence, m } from "framer-motion";
import { useLang } from "./lang";
import { useDownload } from "./DownloadProvider";
import { APK_URL } from "./config";
import { analyticsEnabled, track, useAnalyticsChoice, useAnalyticsSettingsOpen } from "./analytics";

// Залипающая кнопка «Скачать» внизу — только мобайл, появляется после героя
// Буфер внизу оставляем свободным, пока видны настройки аналитики.
export function StickyDownloadBar() {
  const { tr } = useLang();
  const { request, ready } = useDownload();
  const [scrolledPast, setScrolledPast] = useState(false);
  const choice = useAnalyticsChoice();
  const settingsOpen = useAnalyticsSettingsOpen();

  useEffect(() => {
    const onScroll = () => setScrolledPast(window.scrollY > 700);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  const hasChoice = choice === "allow" || choice === "deny";
  const show = scrolledPast && !settingsOpen && (!analyticsEnabled || hasChoice);
  const content = (
    <>
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M12 3v12" /><path d="m7 11 5 5 5-5" /><path d="M5 21h14" />
      </svg>
      {tr("sticky_cta")} Юлдаш
    </>
  );
  const className = "glass flex w-full items-center justify-center gap-2.5 rounded-canon bg-green-bright/95 py-3.5 text-base font-bold text-night shadow-glow active:scale-[0.98]";

  return (
    <AnimatePresence>
      {show && (
        <m.div
          initial={{ y: 90, opacity: 0 }}
          animate={{ y: 0, opacity: 1 }}
          exit={{ y: 90, opacity: 0 }}
          transition={{ type: "spring", stiffness: 320, damping: 30 }}
          className="fixed inset-x-0 bottom-0 z-40 p-3 md:hidden"
          style={{ paddingBottom: "max(0.75rem, env(safe-area-inset-bottom))" }}
        >
          {ready ? (
            <a href={APK_URL} download onClick={() => track("download")} className={className}>
              {content}
            </a>
          ) : (
            <button type="button" onClick={request} className={className}>
              {content}
            </button>
          )}
        </m.div>
      )}
    </AnimatePresence>
  );
}
