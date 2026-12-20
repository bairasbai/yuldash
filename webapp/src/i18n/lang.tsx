import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { dict, type DictKey, type Lang, type Pair } from "./dict";
import { getLanguage, getLanguageSaveStatus, saveLanguage, subscribeLanguage, subscribeLanguageSaveStatus } from "./languagePreference";
import { apiCommand, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";

interface LangCtx {
  lang: Lang;
  setLang: (l: Lang) => Promise<boolean>;
  toggle: () => void;
  /** Перевод по ключу словаря. */
  t: (key: DictKey) => string;
  /** Разовая пара (ru, ba) без ключа — зеркало appText(ru, ba). */
  appText: (ru: string, ba: string) => string;
  pick: (pair: Pair) => string;
}

const Ctx = createContext<LangCtx | null>(null);

export function LangProvider({ children }: { children: ReactNode }) {
  const lang = useSyncExternalStore(subscribeLanguage, getLanguage);
  const saveStatus = useSyncExternalStore(subscribeLanguageSaveStatus, getLanguageSaveStatus);
  const { user, isAuthed } = useAuth();
  const userId = isAuthed ? user?.id : undefined;
  const generation = getSessionGeneration();
  const [attempt, setAttempt] = useState(0);
  const intent = useMemo(() => ({ lang, generation, userId, attempt }), [lang, generation, userId, attempt]);
  const queue = useRef<{ intent: typeof intent; pending: Promise<void> } | null>(null);
  const [failedSync, setFailedSync] = useState<typeof intent | null>(null);

  useEffect(() => {
    const { lang, generation, userId } = intent;
    const owner = getAccountSession();
    if (!owner || owner.userId !== userId || owner.generation !== generation) return;
    let retired = false;
    const current = () => !retired && isAccountSession(owner) && getLanguage() === lang;
    // Меняем язык по порядку в пределах одного аккаунта.
    const previous = queue.current?.intent.generation === generation ? queue.current.pending : Promise.resolve();
    const pending = previous.then(async () => {
      if (!current()) return;
      let confirmed = false;
      try {
        const reply = await apiCommand<{ ok: boolean; language: Lang }>("/me/update", owner, {
          method: "POST",
          body: JSON.stringify({ language: lang }),
        });
        confirmed = reply?.ok === true && reply.language === lang;
      } catch { /* Выбор на устройстве уже сохранён. */ }
      if (current()) setFailedSync(confirmed ? null : intent);
    });
    queue.current = { intent, pending };
    return () => { retired = true; };
  }, [intent]);

  const toggle = useCallback(() => {
    void saveLanguage(getLanguage() === "ru" ? "ba" : "ru");
  }, []);

  const value = useMemo<LangCtx>(() => {
    const idx = lang === "ba" ? 1 : 0;
    return {
      lang,
      setLang: saveLanguage,
      toggle,
      t: (key) => dict[key][idx],
      appText: (ru, ba) => (lang === "ba" ? ba : ru),
      pick: (pair) => pair[idx],
    };
  }, [lang, toggle]);

  return (
    <Ctx.Provider value={value}>
      {children}
      {saveStatus === "saving" && (
        <p className="language-save-status" role="status">
          {value.appText("Сохраняем язык…", "Телде һаҡлайбыҙ…")}
        </p>
      )}
      {saveStatus === "failed" && (
        <p className="language-save-status" role="alert">
          {value.appText("Не получилось сохранить язык. Попробуй ещё раз.", "Телде һаҡлап булманы. Ҡабатлап ҡара.")}
        </p>
      )}
      {saveStatus === "idle" && failedSync === intent && (
        <div className="language-save-status">
          <span role="alert">
            {value.appText("Не получилось обновить язык уведомлений.", "Белдереүҙәрҙең телен яңыртып булманы.")}
          </span>{" "}
          <button type="button" className="btn-soft" style={{ pointerEvents: "auto" }} onClick={() => {
            if (queue.current?.intent !== intent || getLanguage() !== lang || getSessionGeneration() !== generation) return;
            setAttempt(value => value === attempt ? value + 1 : value);
          }}>
            {value.appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}
    </Ctx.Provider>
  );
}

export function useLang(): LangCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useLang must be used within <LangProvider>");
  return ctx;
}
