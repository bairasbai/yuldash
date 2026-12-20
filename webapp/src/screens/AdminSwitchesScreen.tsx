import { OwnerBankTestPanel } from "../components/OwnerBankTestPanel";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  fetchOwnerSwitches, OWNER_SWITCHES, PAID_PAUSED, PAID_SWITCH, RIDESHARE_CARD_SWITCH, saveOwnerSwitch,
  type OwnerSwitchKey, type OwnerSwitches,
} from "../api/ownerSwitches";
import AlertDialog from "../components/AlertDialog";
import { ListedEmpty, ListedError, ListedLoading } from "../components/adminUi";
import { useLang } from "../i18n/lang";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { SubHeader } from "./ConsentsScreen";

type LoadState =
  | { phase: "loading" }
  | { phase: "error"; message?: string }
  | { phase: "ready"; rows: OwnerSwitches };
type Confirmation = { key: "login.sms" | typeof PAID_SWITCH; affected: number; revision?: number };
type Readback = { key: OwnerSwitchKey; value: boolean; conflict: boolean };

const OWNER_SWITCH_DEADLINE_MS = 20_000;

async function withSwitchDeadline<T>(parent: AbortSignal, request: (signal: AbortSignal) => Promise<T>): Promise<T> {
  if (parent.aborted) throw new DOMException("Owner switch request cancelled", "AbortError");
  const child = new AbortController();
  const abort = () => child.abort();
  parent.addEventListener("abort", abort, { once: true });
  const deadline = setTimeout(abort, OWNER_SWITCH_DEADLINE_MS);
  const interrupted = new Promise<never>((_resolve, reject) => {
    child.signal.addEventListener("abort", () => reject(child.signal.reason), { once: true });
  });
  try {
    return await Promise.race([request(child.signal), interrupted]);
  } finally {
    clearTimeout(deadline);
    parent.removeEventListener("abort", abort);
  }
}

export default function AdminSwitchesScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <SwitchesForSession key={generation} generation={generation} />;
}

function SwitchesForSession({ generation }: { generation: string }) {
  const { appText, lang } = useLang();
  const navigate = useNavigate();
  const [state, setState] = useState<LoadState>({ phase: "loading" });
  const [revision, reload] = useState(0);
  const [busy, setBusy] = useState<OwnerSwitchKey | null>(null);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [saveError, setSaveError] = useState("");
  const [readback, setReadback] = useState<Readback | null>(null);
  const activeWrite = useRef<AbortController | null>(null);
  const confirmationHost = useRef<HTMLDivElement>(null);
  const controls = useRef<Partial<Record<OwnerSwitchKey, HTMLButtonElement | null>>>({});
  const restoreFocus = useRef<OwnerSwitchKey | null>(null);

  const isCurrent = useCallback((signal: AbortSignal) =>
    !signal.aborted && generation === getSessionGeneration(), [generation]);

  const readSwitches = useCallback(async (signal: AbortSignal) => {
    if (!isCurrent(signal)) return;
    setState({ phase: "loading" });
    try {
      const { switches } = await withSwitchDeadline(signal, (readSignal) => fetchOwnerSwitches(generation, readSignal));
      if (isCurrent(signal)) setState({ phase: "ready", rows: switches ?? {} });
    } catch (error) {
      if (isCurrent(signal)) {
        setState({ phase: "error", message: error instanceof ApiError ? error.message : undefined });
      }
    }
  }, [generation, isCurrent]);

  useEffect(() => {
    const source = new AbortController();
    void readSwitches(source.signal);
    return () => source.abort();
  }, [readSwitches, revision]);

  useLayoutEffect(() => () => activeWrite.current?.abort(), []);

  useEffect(() => {
    if (!confirmation) return;
    const host = confirmationHost.current;
    const options = host?.querySelectorAll<HTMLButtonElement>("button:not([disabled])");
    const first = options?.[0];
    const last = options?.[options.length - 1];
    if (!host || !first || !last) return;
    restoreFocus.current = confirmation.key;
    first.focus();
    function trapTab(event: KeyboardEvent) {
      if (event.key !== "Tab") return;
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    }
    host.addEventListener("keydown", trapTab);
    return () => host.removeEventListener("keydown", trapTab);
  }, [confirmation]);

  useEffect(() => {
    const key = restoreFocus.current;
    const control = key ? controls.current[key] : null;
    if (!confirmation && busy === null && control?.disabled === false) {
      control.focus();
      restoreFocus.current = null;
    }
  }, [confirmation, busy, state.phase]);

  async function save(key: OwnerSwitchKey, value: boolean, confirmed = false,
                      revision = state.phase === "ready" ? state.rows[key]?.revision : undefined) {
    const row = state.phase === "ready" ? state.rows[key] : undefined;
    if (activeWrite.current || generation !== getSessionGeneration() || !row ||
        (key === RIDESHARE_CARD_SWITCH && value && row.card_test_mode !== true)) return;
    const source = new AbortController();
    activeWrite.current = source;
    setBusy(key);
    setConfirmation(null);
    setSaveError("");
    setReadback(null);
    try {
      const next = await withSwitchDeadline(source.signal, (signal) =>
        saveOwnerSwitch(key, value, confirmed, generation, signal, revision));
      if (activeWrite.current !== source) return;
      if (!isCurrent(source.signal)) return;
      if (key === PAID_SWITCH) {
        await readSwitches(source.signal);
      } else {
        setState((prev) => prev.phase === "ready" ? { phase: "ready", rows: { ...prev.rows, [key]: next } } : prev);
      }
    } catch (error: unknown) {
      if (activeWrite.current !== source || !isCurrent(source.signal)) return;
      if ((key === "login.sms" || key === PAID_SWITCH) && !value && !confirmed && error instanceof ApiError &&
          error.status === 409 && error.code === "switch_needs_confirm" && error.affected) {
        setConfirmation({ key, affected: error.affected, revision });
        return;
      }
      const conflict = error instanceof ApiError && error.status === 409 && error.code === "switch_revision_conflict";
      const unknown = !(error instanceof ApiError) || error.status === 0 || error.status === 408 || error.status >= 500;
      if (conflict || unknown) setReadback({ key, value, conflict });
      else setSaveError(error.message || appText("Не удалось сохранить.", "Һаҡлап булманы."));
      await readSwitches(source.signal);
    } finally {
      if (activeWrite.current === source) {
        activeWrite.current = null;
        if (isCurrent(source.signal)) setBusy(null);
      }
    }
  }

  const labels: Record<OwnerSwitchKey, string> = {
    [PAID_SWITCH]: appText("Платные подключения", "Түләүле хеҙмәттәр"),
    [RIDESHARE_CARD_SWITCH]: appText("Оплата картой — подготовка", "Карта менән түләү — әҙерлек"),
    "external.sms_notices": appText("SMS-уведомления", "SMS-хәбәрҙәр"),
    "login.sms": "SMS", "login.telegram": "Telegram", "login.vk": "VK ID", "login.whatsapp": "WhatsApp",
  };
  const blockerLabels: Record<string, string> = {
    SMS_PROVIDER: appText("SMS-провайдер не настроен", "SMS-провайдер көйләнмәгән"),
    SMS_RU_API_ID: appText("Не задан ключ SMS.ru", "SMS.ru асҡысы ҡуйылмаған"),
    SMS_FROM: appText("Не задано имя отправителя SMS", "SMS ебәреүсенең исеме ҡуйылмаған"),
    SMS_BUDGET_HMAC_KEY: appText("Не настроен ключ учёта лимитов SMS", "SMS лимиттарын иҫәпләү асҡысы көйләнмәгән"),
    SMS_NOTIFY_ENABLED: appText("SMS-уведомления ещё не согласованы", "SMS-хәбәрҙәр әле килешелмәгән"),
    SMSDAR_SENDER: appText("Не задано имя отправителя SMSDAR", "SMSDAR ебәреүсеһенең исеме ҡуйылмаған"),
    smsru_confirmation_pending: appText("Подключение SMS.ru ещё не подтверждено", "SMS.ru-ға тоташыу әле раҫланмаған"),
    [PAID_PAUSED]: appText("Платные подключения на паузе", "Түләүле хеҙмәттәр туҡтатылып тора"),
    SMSDAR_ID: appText("Не задан идентификатор SMSDAR", "SMSDAR идентификаторы ҡуйылмаған"),
    SMSDAR_PASSWORD: appText("Не задан пароль SMSDAR", "SMSDAR серһүҙе ҡуйылмаған"),
    TELEGRAM_BOT_TOKEN: appText("Не задан ключ бота Telegram", "Telegram ботының асҡысы ҡуйылмаған"),
    TELEGRAM_WEBHOOK_SECRET: appText("Не настроена проверка сообщений от бота", "Бот хәбәрҙәрен тикшереү көйләнмәгән"),
    sms_atomic_budget_pending: appText("Лимит платных SMS ещё не готов", "Түләүле SMS лимиты әле әҙер түгел"),
    vk_id_integration_pending: appText("Вход через VK ID ещё не подключён", "VK ID аша инеү әле тоташтырылмаған"),
    whatsapp_integration_pending: appText("Вход через WhatsApp ещё не подключён", "WhatsApp аша инеү әле тоташтырылмаған"),
  };
  const onOff = (value: boolean) => value
    ? appText("Включено", "Ҡабыҙылған")
    : appText("Выключено", "Һүндерелгән");
  const dateFormat = new Intl.DateTimeFormat(lang === "ba" ? "ba-RU" : "ru-RU", {
    dateStyle: "medium", timeStyle: "short",
  });
  const formatDate = (value: string) => dateFormat.format(new Date(value));
  const options = state.phase === "ready" ? OWNER_SWITCHES.filter((key) => state.rows[key]) : [];
  const confirmPause = confirmation?.key === PAID_SWITCH;
  const reloadedSwitch = readback && state.phase === "ready" ? state.rows[readback.key] : undefined;
  const savedValueMatches = readback !== null && reloadedSwitch?.stored === readback.value;
  let readbackMessage = "";
  if (readback) {
    if (state.phase === "loading") {
      readbackMessage = appText("Проверяем текущее состояние…", "Әлеге торошто тикшерәбеҙ…");
    } else if (state.phase === "error") {
      readbackMessage = appText("Не удалось проверить сохранение.", "Һаҡлауҙы тикшереп булманы.");
    } else if (!reloadedSwitch) {
      readbackMessage = appText("Настройки больше нет в обновлённом списке. Сохранение не подтверждено.",
        "Яңыртылған исемлектә көйләү юҡ. Һаҡлау раҫланманы.");
    } else if (readback.conflict) {
      readbackMessage = appText("Настройка уже изменилась. Показано текущее состояние.",
        "Көйләү үҙгәргән. Әлеге торош күрһәтелә.");
    } else {
      readbackMessage = savedValueMatches
        ? appText("Сохранённое значение совпадает с выбранным.", "Һаҡланған ҡиммәт һайланғанына тура килә.")
        : appText("Сохранение не подтверждено. Показано текущее состояние.",
          "Һаҡлау раҫланманы. Әлеге торош күрһәтелә.");
    }
  }
  const uncertain = state.phase === "ready" && readback &&
    (!reloadedSwitch || (!readback.conflict && !savedValueMatches));
  const loadError = state.phase === "error"
    ? [saveError, readbackMessage || state.message].filter(Boolean).join(" ") || undefined
    : undefined;

  return (
    <>
      <SubHeader title={appText("Выключатели", "Күсергестәр")} onBack={() => navigate("/admin")} />
      <div className="alist">
        {saveError && state.phase !== "error" && <p className="auth__error" role="alert">{saveError}</p>}
        {readbackMessage && state.phase !== "error" && <p className={uncertain ? "auth__error" : "dl-hint"}
          role={uncertain ? "alert" : "status"}>{readbackMessage}</p>}
        {state.phase === "loading" && !readback && !saveError && <div><ListedLoading /></div>}
        {state.phase === "error" && <ListedError message={loadError} onRetry={() => reload((prev) => prev + 1)} />}
        {state.phase === "ready" && options.length === 0 && (
          <>
            <ListedEmpty title={appText("Настроек пока нет", "Көйләүҙәр әлегә юҡ")}
              subtitle={appText("Попробуй обновить список.", "Исемлекте яңыртып ҡара.")} />
            <button type="button" className="abtn" onClick={() => reload((prev) => prev + 1)}>
              {appText("Обновить", "Яңыртыу")}
            </button>
          </>
        )}
        {state.phase === "ready" && options.map((key) => {
          const row = state.rows[key];
          if (!row) return null;
          const card = key === RIDESHARE_CARD_SWITCH;
          const cardConfigured = !card || row.card_test_mode === true;
          const effective = cardConfigured && row.effective;
          const label = card && row.card_test_mode === true
            ? appText("Тестовая оплата картой", "Карта менән һынау түләүе") : labels[key];
          const wanted = row.stored ?? effective;
          const locked = key === "login.telegram";
          const inFlight = row.in_flight ?? 0;
          const needsRevision = card || key.startsWith("external.");
          const revisionAvailable = !needsRevision ||
            (typeof row.revision === "number" && Number.isSafeInteger(row.revision) && row.revision >= 0);
          const canEnable = cardConfigured && row.blockers.every((code) => code === PAID_PAUSED);
          return (
            <section key={key} className="acard">
              <div className="acard__row acard__row--between">
                <div className="acard__grow">
                  <h3 className="acard__title">{label}</h3>
                  <p id={`${key}-status`} className="acard__sub">
                    {(!cardConfigured || row.blockers.length > 0) ? appText("Сейчас недоступно", "Әле эшләмәй") : onOff(effective)}
                    {row.stored === null
                      ? ` · ${appText("По умолчанию", "Ғәҙәттә")}`
                      : row.stored !== effective
                        ? ` · ${appText("Сохранено", "Һаҡланған")} — ${onOff(row.stored)}` : ""}
                  </p>
                </div>
                <button type="button" className="acity__switch" role="switch" aria-label={label}
                  ref={(button) => { controls.current[key] = button; }}
                  aria-checked={wanted} aria-describedby={`${key}-status`}
                  disabled={busy !== null || confirmation !== null || locked || row.editable === false ||
                    !revisionAvailable || (!wanted && !canEnable)}
                  onClick={() => void save(key, !wanted)}>
                  {busy === key ? <span className="spinner spinner--sm" aria-hidden /> :
                    <span className={`switch${wanted ? " on" : ""}`} aria-hidden />}
                </button>
              </div>
              {locked && <p className="acard__note">
                {appText("Нужен для входа администратора.", "Администратор инеү өсөн кәрәк.")}
              </p>}
              {key === PAID_SWITCH && <p className="acard__note">
                {appText("Ставит на паузу платные подключения. Настройки сохраняются.",
                  "Түләүле хеҙмәттәрҙе туҡтатып тора. Көйләүҙәр һаҡлана.")}
              </p>}
              {row.editable === false && <p className="acard__note">
                {appText("Эту настройку меняет владелец.", "Был көйләүҙе хужа үҙгәртә.")}
              </p>}
              {row.blockers.map((blocker) => <p key={typeof blocker === "string" ? blocker : blocker.code} className="acard__note">
                {typeof blocker === "string"
                  ? blockerLabels[blocker] ?? appText("Подключение ещё не готово.", "Тоташтырыу әле әҙер түгел.")
                  : appText(blocker.ru, blocker.ba)}
              </p>)}
              {Number.isSafeInteger(inFlight) && inFlight > 0 && <p className="acard__note">
                {appText(`SMS в процессе отправки — ${inFlight}`, `Ебәрелеп ятҡан SMS — ${inFlight}`)}
              </p>}
              {row.updated_at && <p className="acard__date">
                <time dateTime={row.updated_at}>{formatDate(row.updated_at)}</time>
                {row.updated_by_name && ` · ${row.updated_by_name}`}
              </p>}
              {row.history.length > 0 && (
                <details>
                  <summary className="abtn">{appText("История изменений", "Үҙгәрештәр тарихы")}</summary>
                  <ul>
                    {row.history.map((change, index) => (
                      <li key={`${change.created_at}-${index}`} className="acard__note">
                        {onOff(change.new_value)} · <time dateTime={change.created_at}>{formatDate(change.created_at)}</time>
                        {change.admin_name && ` · ${change.admin_name}`}
                        {change.note && <p>{change.note}</p>}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </section>
          );
        })}
        {state.phase === "ready" && state.rows[RIDESHARE_CARD_SWITCH]?.card_test_mode === true &&
          <OwnerBankTestPanel key={generation} generation={generation} />}
      </div>
      {confirmation && (
        <div ref={confirmationHost}>
          <AlertDialog
            title={confirmPause
              ? appText("Приостановить платные подключения?", "Түләүле хеҙмәттәрҙе туҡтатып торорғамы?")
              : appText("Отключить SMS?", "SMS-ты һүндерергәме?")}
            descriptionId="owner-sms-switch-warning"
            text={appText(
              `Без способа входа останутся аккаунты пользователей — ${confirmation.affected}.`,
              `Инеү ысулы ҡалмаясаҡ ҡулланыусы аккаунттары — ${confirmation.affected}.`,
            )}
            dismiss={{ label: appText("Отмена", "Кире алыу"), onClick: () => setConfirmation(null) }}
            confirm={{ label: confirmPause ? appText("Приостановить", "Туҡтатып тороу")
              : appText("Отключить SMS", "SMS-ты һүндереү"), tone: "danger",
              onClick: () => void save(confirmation.key, false, true, confirmation.revision) }}
            onClose={() => setConfirmation(null)}
          />
        </div>
      )}
    </>
  );
}
