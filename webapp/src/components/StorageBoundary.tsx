import { Component, useState, type ReactNode } from "react";
import { activateStorageFence, probeStorage, reportStorageFailure, storageFenced, subscribeStorageFailure } from "../utils/storageHealth";
import { recoverStorage } from "../utils/storageRecovery";
import { pendingDeletedAccountCleanup, retryDeletedAccountCleanup } from "../utils/bookingCommandStore";
import { getSessionGeneration, initializeSessionStorage } from "../api/client";
import { saveLanguage } from "../i18n/languagePreference";
import { resetOutboxMemory } from "../utils/outbox";
import { IconShield } from "./Icons";

function StorageUnavailable({ retry }: { retry: (language?: "ru" | "ba") => Promise<void> }) {
  const [lang, setLang] = useState<"ru" | "ba">("ru");
  const [languageChosen, setLanguageChosen] = useState(false);
  const [busy, setBusy] = useState(false);
  const appText = (ru: string, ba: string) => lang === "ba" ? ba : ru;
  const check = async () => {
    setBusy(true);
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      await Promise.race([retry(languageChosen ? lang : undefined), new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error("Recovery still pending")), 10000); })]);
    } catch { /* The gate and any still-running cleanup lock stay closed. */ }
    finally { clearTimeout(timer); setBusy(false); }
  };
  return <main lang={lang} className="app-shell storage-unavailable" data-storage-unavailable="true">
    <div className="login-lang" role="group" aria-label={appText("Язык", "Тел")}>
      <button type="button" className="login-lang__chip" aria-pressed={lang === "ru"} onClick={() => { setLang("ru"); setLanguageChosen(true); }}>РУС</button>
      <button type="button" className="login-lang__chip" aria-pressed={lang === "ba"} onClick={() => { setLang("ba"); setLanguageChosen(true); }}>БАШ</button>
    </div>
    <div className="state" role="alert">
      <div className="state__icon"><IconShield size={32} /></div>
      <h2>{appText("Не удалось открыть хранилище", "Һаҡлағысты асып булманы")}</h2>
      <p>{appText("Для безопасности личные данные скрыты. Проверь настройки браузера и повтори — затем войди заново.", "Хәүефһеҙлек өсөн шәхси мәғлүмәттәр йәшерелде. Браузер көйләүҙәрен тикшер ҙә ҡабатла — аҙаҡ яңынан ин.")}</p>
      <button type="button" className="btn-primary" disabled={busy} onClick={() => void check()}>{busy ? appText("Проверяем…", "Тикшерәбеҙ…") : appText("Повторить", "Ҡабатлау")}</button>
    </div>
  </main>;
}

export default class StorageBoundary extends Component<{ children: ReactNode }, { blocked: boolean; error: unknown; version: number; initialized: boolean }> {
  private unsubscribe?: () => void;
  private retryFlight: Promise<void> | null = null;
  private retryLanguage?: "ru" | "ba";
  constructor(props: { children: ReactNode }) {
    super(props); activateStorageFence();
    this.state = { blocked: !probeStorage(), error: null, version: 0, initialized: false };
  }
  static getDerivedStateFromError(error: unknown) { return { error, blocked: true }; }
  componentDidCatch() { reportStorageFailure(); resetOutboxMemory(); }
  private failed = () => { resetOutboxMemory(); this.setState({ blocked: true }); };
  private check = () => { if (!probeStorage(false)) this.failed(); };
  private resumeCleanup = () => {
    this.check();
    if (!storageFenced()) void retryDeletedAccountCleanup();
  };
  private asyncError = (event: ErrorEvent | PromiseRejectionEvent) => {
    if (storageFenced() || !probeStorage(false)) { this.failed(); event.preventDefault(); }
  };
  componentDidMount() {
    this.unsubscribe = subscribeStorageFailure(this.failed);
    if (!this.state.blocked) void initializeSessionStorage().then(async session => {
      const pending = await pendingDeletedAccountCleanup(Boolean(session.access));
      if (pending.some(owner => owner.generation === getSessionGeneration())) {
        reportStorageFailure();
        return;
      }
      if (this.unsubscribe) this.setState({ initialized: true });
      if (pending.length) void retryDeletedAccountCleanup();
    }).catch(() => { if (this.unsubscribe) reportStorageFailure(false); });
    window.addEventListener("error", this.asyncError); window.addEventListener("unhandledrejection", this.asyncError);
    window.addEventListener("focus", this.resumeCleanup); window.addEventListener("online", this.resumeCleanup);
    document.addEventListener("visibilitychange", this.resumeCleanup);
    document.addEventListener("pointerdown", this.check, true); document.addEventListener("keydown", this.check, true);
  }
  componentWillUnmount() {
    this.retryFlight = null;
    this.retryLanguage = undefined;
    this.unsubscribe?.(); this.unsubscribe = undefined; window.removeEventListener("error", this.asyncError); window.removeEventListener("unhandledrejection", this.asyncError);
    window.removeEventListener("focus", this.resumeCleanup); window.removeEventListener("online", this.resumeCleanup);
    document.removeEventListener("visibilitychange", this.resumeCleanup);
    document.removeEventListener("pointerdown", this.check, true); document.removeEventListener("keydown", this.check, true);
  }
  private retry = (language?: "ru" | "ba") => {
    if (language) this.retryLanguage = language;
    if (this.retryFlight) return this.retryFlight;

    // A timed-out button can rejoin the same recovery. Publish its result once per mounted boundary.
    const flight = recoverStorage().then(() => {
      if (this.retryFlight !== flight) return;
      if (this.retryLanguage) void saveLanguage(this.retryLanguage);
      this.setState(state => ({ blocked: false, error: null, version: state.version + 1, initialized: true }));
    }).finally(() => {
      if (this.retryFlight !== flight) return;
      this.retryFlight = null;
      this.retryLanguage = undefined;
    });
    this.retryFlight = flight;
    return flight;
  };
  render() {
    // Keep ordinary application failures visible to normal diagnostics, not a false storage warning.
    if (this.state.error && !storageFenced() && probeStorage(false)) throw this.state.error;
    return this.state.blocked || storageFenced() ? <StorageUnavailable retry={this.retry} /> : !this.state.initialized ? null : <div key={this.state.version} style={{ display: "contents" }}>{this.props.children}</div>;
  }
}
