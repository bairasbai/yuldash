import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api/client";
import {
  cancelDriverBankWidget, confirmDriverBankRecipient, driverBankWidgetUrl, readDriverBankRecipient,
  readDriverBankRecipientProgress, revokeDriverBankRecipient,
  startDriverBankRecipient, type DriverBankRecipient, type DriverBankRecipientSetup, type RecipientRequestOwner,
} from "../api/driverBankRecipient";
import { useLang } from "../i18n/lang";
import {
  clearRecipientSetup, currentRecipientSetupOwner, keepRecipientSetup, readRecipientSetup, recipientSetupOwnerActive,
} from "../utils/driverBankRecipientSetup";

type SetupOwner = NonNullable<ReturnType<typeof currentRecipientSetupOwner>>;
type Notice = "load-error" | "action-unknown" | "ready" | "confirmed" | "revoked";
type Revocation = {
  owner: SetupOwner;
  previousVersion: string;
  expectedVersion: string | null;
  checkedActive: boolean;
};

export function DriverBankRecipientCard({ userId, generation, onRecipientChanged }: RecipientRequestOwner & {
  onRecipientChanged?: () => void;
}) {
  const { appText, lang } = useLang();
  const [recipient, setRecipient] = useState<DriverBankRecipient>();
  const [setup, setSetup] = useState<DriverBankRecipientSetup | null>(null);
  const [captureReady, setCaptureReady] = useState(false);
  const [widgetLink, setWidgetLink] = useState<{ setupId: string; url: string } | null>(null);
  const [notice, setNotice] = useState<Notice>("ready");
  const [revokeVersion, setRevokeVersion] = useState<string | null>(null);
  const [busy, setBusy] = useState(true);
  const request = useRef<AbortController | null>(null);
  const recipientVersion = useRef<string | null>();
  const pendingRevocation = useRef<Revocation | null>(null);

  const run = useCallback(async (work: (owner: SetupOwner, signal: AbortSignal) => Promise<void>,
    error: Notice = "action-unknown") => {
    if (request.current) return;
    const owner = currentRecipientSetupOwner({ userId, generation });
    if (!owner) {
      setNotice("load-error");
      setBusy(false);
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    try {
      await work(owner, controller.signal);
    } catch {
      if (!controller.signal.aborted && recipientSetupOwnerActive(owner)) setNotice(error);
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted && recipientSetupOwnerActive(owner)) setBusy(false);
    }
  }, [userId, generation]);

  const sync = useCallback(async (owner: SetupOwner, signal: AbortSignal, fallback: Notice = "ready",
    rejectedSetup = false, confirmedVersion: string | null = null, manualCheck = false) => {
    if (signal.aborted || !recipientSetupOwnerActive(owner)) return;
    const stored = readRecipientSetup(owner);
    let receiptVersion: string | null = null;
    let captured = false;
    if (stored) {
      try {
        const progress = await readDriverBankRecipientProgress(owner, stored, signal);
        receiptVersion = progress.confirmation?.version ?? null;
        captured = progress.capture_ready;
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 404) throw error;
        rejectedSetup = true;
      }
    }
    const current = await readDriverBankRecipient(owner, signal);
    if (signal.aborted || !recipientSetupOwnerActive(owner)) return;
    const pending = stored && !rejectedSetup && receiptVersion === null && stored.version === current.version
      && Date.parse(stored.expires_at) > Date.now() ? stored : null;
    if (stored && !pending) clearRecipientSetup(owner, stored);
    const previousVersion = recipientVersion.current;
    recipientVersion.current = current.version;
    setRecipient(current);
    if (previousVersion !== undefined && previousVersion !== current.version) onRecipientChanged?.();
    setSetup(pending);
    setCaptureReady(pending !== null && captured);
    setWidgetLink((link) => link?.setupId === pending?.setup_id && !captured && current.state !== "disabled" ? link : null);
    const revocation = pendingRevocation.current;
    if (revocation) {
      if (revocation.owner.userId === owner.userId && recipientSetupOwnerActive(revocation.owner)) {
        const changed = typeof current.version === "string" && current.version.length > 0
          && current.version !== revocation.previousVersion;
        const matches = revocation.expectedVersion === null || current.version === revocation.expectedVersion;
        if (changed && matches && current.can_revoke === false) {
          pendingRevocation.current = null;
          setNotice("revoked");
          return;
        }
        if (current.version === revocation.previousVersion && current.can_revoke === true) {
          revocation.checkedActive ||= manualCheck;
          setNotice(revocation.checkedActive ? "ready" : "action-unknown");
          return;
        }
        if (!changed || current.can_revoke !== true) {
          setNotice("action-unknown");
          return;
        }
        // Другой реквизит уже доступен. Он не подтверждает результат прежнего отключения.
      }
      pendingRevocation.current = null;
    }
    const confirmed = receiptVersion ?? confirmedVersion;
    setNotice(confirmed !== null && confirmed === current.version ? "confirmed" : fallback);
  }, [onRecipientChanged]);

  const refresh = useCallback(() => { void run(sync, "load-error"); }, [run, sync]);
  const checkStatus = useCallback(() => {
    void run((owner, signal) => sync(owner, signal, "ready", false, null, true), "load-error");
  }, [run, sync]);

  useEffect(() => {
    refresh();
    window.addEventListener("focus", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      request.current?.abort();
      request.current = null;
    };
  }, [refresh]);

  function begin() {
    if (!recipient || recipient.state === "disabled") return;
    setNotice("ready");
    void run(async (owner, signal) => {
      const launch = await startDriverBankRecipient(owner, recipient.version, signal);
      if (signal.aborted || !recipientSetupOwnerActive(owner)) return;
      if (launch.setup.version !== recipient.version) throw new Error("Recipient version changed");
      const theme = typeof document === "undefined" ? undefined : document.documentElement.dataset.theme;
      const url = driverBankWidgetUrl(launch, lang, theme);
      keepRecipientSetup(owner, launch.setup);
      setWidgetLink({ setupId: launch.setup.setup_id, url });
      await sync(owner, signal);
    });
  }

  function confirm() {
    if (!setup || recipient?.state === "disabled" || (setup.flow === "widget" && !captureReady)) return;
    void run(async (owner, signal) => {
      const saved = readRecipientSetup(owner);
      if (saved?.setup_id !== setup.setup_id || saved.flow !== setup.flow || Date.parse(saved.expires_at) <= Date.now()) {
        await sync(owner, signal);
        return;
      }
      keepRecipientSetup(owner, saved);
      let version: string;
      try {
        version = (await confirmDriverBankRecipient(owner, saved, signal)).version;
      } catch (error) {
        const rejected = error instanceof ApiError && (error.status === 409 || error.status === 404);
        await sync(owner, signal, "action-unknown", rejected);
        return;
      }
      await sync(owner, signal, "ready", false, version);
    });
  }

  function cancelWidget() {
    if (setup?.flow !== "widget") return;
    const pending = setup;
    void run(async (owner, signal) => {
      try {
        await cancelDriverBankWidget(owner, pending, signal);
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 404) {
          await sync(owner, signal, "action-unknown");
          return;
        }
      }
      if (signal.aborted || !recipientSetupOwnerActive(owner)) return;
      clearRecipientSetup(owner, pending);
      await sync(owner, signal);
    });
  }

  function revoke() {
    if (revokeVersion === null || recipient?.version !== revokeVersion) return;
    const version = revokeVersion;
    setRevokeVersion(null);
    void run(async (owner, signal) => {
      const revocation: Revocation = { owner, previousVersion: version, expectedVersion: null, checkedActive: false };
      pendingRevocation.current = revocation;
      try {
        const result = await revokeDriverBankRecipient(owner, version, signal);
        revocation.expectedVersion = result.version;
      } catch {
        // После потери ответа читаем состояние того же владельца. Команду не повторяем.
      }
      await sync(owner, signal, "action-unknown");
    });
  }

  if (recipient?.state === "disabled" && !recipient.can_revoke && notice === "ready" && !setup) return null;
  const title = appText("Реквизит для выплат", "Түләүҙәр өсөн реквизит");
  const failed = notice === "load-error" || notice === "action-unknown";
  const enabled = !!recipient && recipient.state !== "disabled";

  return (
    <section className="act-card" aria-label={title}>
      <h3 className="act-card__title">{title}</h3>
      {busy && <p role="status">{appText("Проверяем реквизит…", "Реквизитты тикшерәбеҙ…")}</p>}
      {failed && <>
        <p role="alert">{notice === "load-error"
          ? appText("Не удалось загрузить реквизит.", "Реквизитты йөкләп булманы.")
          : appText("Не получили подтверждение. Проверь статус.", "Раҫлау килмәне. Торошон тикшер.")}</p>
        <button type="button" className="btn-ghost" onClick={checkStatus} disabled={busy}>
          {appText("Проверить статус", "Торошон тикшерергә")}
        </button>
      </>}
      {recipient?.state === "configured" &&
        <p className="act-card__text">{appText("Реквизит подключён.", "Реквизит тоташҡан.")}</p>}
      {recipient?.state === "requires_reconnect" &&
        <p className="act-card__text">{appText("Подключи реквизит заново.", "Реквизитты яңынан тоташтыр.")}</p>}
      {recipient?.state === "disabled" && (recipient.can_revoke || setup) &&
        <p className="act-card__text">{appText("Подключение на паузе.", "Тоташтырыу туҡтатылған.")}</p>}
      {notice === "confirmed" &&
        <p role="status">{appText("Подключение подтверждено.", "Тоташтырыу раҫланды.")}</p>}
      {notice === "revoked" &&
        <p role="status">{appText("Реквизит отключён.", "Реквизит һүндерелде.")}</p>}
      {enabled && !setup && !revokeVersion &&
        <button type="button" className="btn-primary" disabled={busy || failed} onClick={begin}>
          {recipient.can_revoke
            ? appText("Заменить тестовый реквизит", "Һынау реквизитын алмаштырырға")
            : appText("Подключить тестовый реквизит", "Һынау реквизитын тоташтырырға")}
        </button>}
      {enabled && setup?.flow === "widget" && !captureReady && !revokeVersion && <>
        {!busy && !failed && widgetLink?.setupId === setup.setup_id
          ? <a className="btn-primary" href={widgetLink.url} target="_blank" rel="noopener noreferrer">
            {appText("Открыть окно реквизита", "Реквизит тәҙрәһен асырға")}
          </a>
          : <button type="button" className="btn-primary" disabled={busy || failed} onClick={begin}>
            {appText("Получить ссылку на окно", "Тәҙрә һылтанмаһын алырға")}
          </button>}
        {!failed && <button type="button" className="btn-ghost" onClick={refresh} disabled={busy}>
          {appText("Проверить статус", "Торошон тикшерергә")}
        </button>}
      </>}
      {enabled && setup && (setup.flow !== "widget" || captureReady) && !revokeVersion && <>
        <p className="act-card__text">{appText(
          "Подтверди использование этого тестового реквизита для выплат попутки.",
          "Попутка түләүҙәре өсөн ошо һынау реквизитын ҡулланыуҙы раҫла.",
        )}</p>
        <button type="button" className="btn-primary" disabled={busy || failed} onClick={confirm}>
          {appText("Подтвердить реквизит", "Реквизитты раҫларға")}
        </button>
      </>}
      {setup?.flow === "widget" && !revokeVersion &&
        <button type="button" className="btn-ghost" disabled={busy} onClick={cancelWidget}>
          {appText("Отменить подключение", "Тоташтырыуҙы кире алырға")}
        </button>}
      {recipient?.can_revoke && recipient.version && !revokeVersion &&
        <button type="button" className="btn-ghost" disabled={busy || failed}
          onClick={() => setRevokeVersion(recipient.version)}>
          {appText("Отключить реквизит", "Реквизитты һүндерергә")}
        </button>}
      {revokeVersion !== null && <>
        <p className="act-card__text">{appText("Отключить текущий реквизит для будущих выплат?",
          "Киләһе түләүҙәр өсөн әлеге реквизитты һүндерергәме?")}</p>
        <button type="button" className="btn-primary" disabled={busy || failed || recipient?.version !== revokeVersion}
          onClick={revoke}>{appText("Подтвердить отключение", "Һүндереүҙе раҫларға")}</button>
        <button type="button" className="btn-ghost" onClick={() => setRevokeVersion(null)}>
          {appText("Назад", "Артҡа")}
        </button>
      </>}
    </section>
  );
}
