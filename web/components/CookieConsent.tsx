"use client";

import { useEffect, useId, useRef, useState } from "react";
import { AnimatePresence, m } from "framer-motion";
import { useLang } from "./lang";
import { LEGAL, legalHref } from "./config";

import {
  analyticsEnabled,
  closeAnalyticsSettings,
  setAnalyticsChoice,
  useAnalyticsChoice,
  useAnalyticsSettingsOpen,
} from "./analytics";

export function CookieConsent() {
  const { lang, tr } = useLang();
  const choice = useAnalyticsChoice();
  const settingsOpen = useAnalyticsSettingsOpen();
  const [choiceNotSaved, setChoiceNotSaved] = useState(false);
  const titleId = useId();
  const textId = useId();
  const declineButton = useRef<HTMLButtonElement>(null);
  const dismissButton = useRef<HTMLButtonElement>(null);
  const show = analyticsEnabled && (choice === null || settingsOpen || choiceNotSaved);

  useEffect(() => {
    if (choiceNotSaved) dismissButton.current?.focus();
    else if (settingsOpen) declineButton.current?.focus();
  }, [choiceNotSaved, settingsOpen]);

  function close() {
    setChoiceNotSaved(false);
    closeAnalyticsSettings();
  }

  return (
    <AnimatePresence>
      {show && (
        <m.div
          initial={{ y: 80, opacity: 0 }}
          animate={{ y: 0, opacity: 1 }}
          exit={{ y: 80, opacity: 0 }}
          transition={{ type: "spring", stiffness: 300, damping: 30 }}
          role="dialog"
          aria-labelledby={titleId}
          aria-describedby={textId}
          onKeyDown={(event) => {
            if ((settingsOpen || choiceNotSaved) && event.key === "Escape") close();
          }}
          className="fixed inset-x-0 bottom-0 z-[55] p-3 md:bottom-4 md:left-1/2 md:right-auto md:w-[min(92vw,560px)] md:-translate-x-1/2"
        >
          <div className="flex flex-col items-center gap-3 rounded-canon border border-white/10 bg-forest px-5 py-4 sm:flex-row">
            <h2 id={titleId} className="sr-only">{tr("cookie_title")}</h2>
            {choiceNotSaved ? (
              <>
                <p id={textId} role="status" className="flex-1 text-center text-sm text-white/70 sm:text-left">
                  {tr("cookie_unsaved")}
                </p>
                <button
                  ref={dismissButton}
                  type="button"
                  onClick={close}
                  className="min-h-12 shrink-0 rounded-full border border-white/30 px-4 py-2 text-sm font-semibold text-white"
                >
                  {tr("cookie_close")}
                </button>
              </>
            ) : (
              <>
                <p id={textId} className="flex-1 text-center text-sm text-white/70 sm:text-left">
                  {tr("cookie_text")}{" "}
                  <a href={legalHref(LEGAL.privacy, lang)} className="text-green-glow underline-offset-2 hover:underline">
                    {tr("foot_privacy")}
                  </a>
                </p>
                <div className="flex shrink-0 flex-wrap justify-center gap-2">
                  <button
                    ref={declineButton}
                    type="button"
                    onClick={() => setChoiceNotSaved(!setAnalyticsChoice("deny"))}
                    className="min-h-12 rounded-full border border-white/30 px-4 py-2 text-sm font-semibold text-white"
                  >
                    {tr("cookie_no")}
                  </button>
                  <button
                    type="button"
                    onClick={() => setChoiceNotSaved(!setAnalyticsChoice("allow"))}
                    className="min-h-12 rounded-full bg-green-bright px-4 py-2 text-sm font-bold text-night"
                  >
                    {tr("cookie_ok")}
                  </button>
                </div>
              </>
            )}
          </div>
        </m.div>
      )}
    </AnimatePresence>
  );
}
