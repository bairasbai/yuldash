import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ApiError, apiCommand, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { checkGuestUrl, newGuestSecret, type GuestAccess } from "../api/taxiGuest";
import { useLang } from "../i18n/lang";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

interface Props {
  orderId: number;
  driver?: boolean;
  closed?: boolean;
}

export default function TaxiGuestAccessCard(props: Props) {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const owner = getAccountSession();
  if (!owner || owner.generation !== generation) return null;
  return <Access key={`${generation}:${owner.userId}:${props.orderId}:${!!props.driver}:${!!props.closed}`} {...props} owner={owner} />;
}

function Access({ orderId, driver, closed, owner }: Props & { owner: NonNullable<ReturnType<typeof getAccountSession>> }) {
  const { appText } = useLang();
  const [state, setState] = useState<GuestAccess>();
  const [link, setLink] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const request = useRef<AbortController>();
  const attempt = useRef<{ revision: number; key: string }>();
  const path = `/instant/orders/${orderId}/guest-access`;

  async function run(action: "load" | "issue" | "revoke" | "confirm") {
    if (request.current || !isAccountSession(owner)) return;
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    const timer = window.setTimeout(() => controller.abort(), 15000);
    const current = () => request.current === controller && isAccountSession(owner);
    setBusy(true);
    setError("");
    setCopied(false);
    setLink("");
    try {
      if (action === "issue") attempt.current ??= { revision: state!.revision, key: newGuestSecret() };
      const result = await apiCommand<GuestAccess & { url?: string }>(
        path + (action === "confirm" ? "/confirm" : action === "revoke" ? "?revision=" + state!.revision : ""),
        owner, {
          method: action === "load" ? "GET" : action === "revoke" ? "DELETE" : "POST",
          body: action === "issue" ? JSON.stringify(attempt.current) :
            action === "confirm" ? JSON.stringify({ code }) : undefined,
          signal,
        });
      if (!current()) return;
      if (!Number.isSafeInteger(result.revision) || result.revision < 0 ||
          [result.active, result.confirm_allowed, result.issue_allowed, result.revoke_allowed, result.confirmed]
            .some(value => typeof value !== "boolean")) throw new Error();
      if (action === "issue") {
        if (!result.active || !result.url || result.revision !== attempt.current!.revision + 1) throw new Error();
        setLink(checkGuestUrl(result.url, window.location.origin));
      }
      attempt.current = undefined;
      setState(result);
      setCode("");
    } catch (e) {
      if (!current()) return;
      if (e instanceof ApiError && e.code === "taxi_guest_wrong_code") {
        setError(appText("Код не совпал. Сверь его с пассажиром.", "Код тап килмәне. Пассажир менән тикшер."));
      } else {
        if (action !== "issue" || (e instanceof ApiError && e.status === 409)) {
          attempt.current = undefined;
          setState(undefined);
        }
        setError(appText("Не удалось проверить доступ. Повтори попытку.", "Инеү хоҡуғын тикшереп булманы. Ҡабатлап ҡара."));
      }
    } finally {
      clearTimeout(timer);
      if (current()) {
        request.current = undefined;
        setBusy(false);
      }
    }
  }

  useEffect(() => {
    void run("load");
    return () => {
      request.current?.abort();
      request.current = undefined;
    };
  }, []);

  if (closed && state && !state.active) return null;
  return (
    <section className="act-card taxi-guest-access" aria-busy={busy}>
      <h3 className="act-card__title">{appText("Доступ пассажира", "Пассажирға инеү хоҡуғы")}</h3>
      {busy && <p role="status">{appText("Проверяем…", "Тикшерәбеҙ…")}</p>}
      {error && <p role="alert">{error}</p>}
      {state && (
        <>
          <p className="act-card__text">
            {state.confirmed ? appText("Посадка подтверждена.", "Ултырыу раҫланды.")
              : state.active ? appText("Ссылка действует.", "Һылтанма эшләй.")
              : appText("Активной ссылки нет.", "Ғәмәлдәге һылтанма юҡ.")}
          </p>
          {state.issue_allowed && !closed && (
            <>
              <p className="act-card__text">{driver
                ? appText("Если заказчик недоступен, дай пассажиру ссылку на поездку и помощь. Оценить поездку по ней нельзя.",
                    "Заказ биреүсе менән бәйләнеш юҡ икән, пассажирға сәфәр һәм ярҙам һылтанмаһын бир. Уның аша баһа ҡуйып булмай.")
                : appText("Отправь ссылку только пассажиру. Для оценки он покажет код водителю при посадке. Оплата и чек остаются у тебя.",
                    "Һылтанманы пассажирға ғына ебәр. Баһа ҡуйыр өсөн ул ултырғанда кодты йөрөтөүсегә күрһәтһен. Түләү һәм чек һиндә ҡала.")}</p>
              {state.active && <p className="act-card__text">{appText("Новая ссылка отключит старую и сбросит подтверждение.", "Яңы һылтанма иҫкеһен һәм раҫлауҙы ғәмәлдән сығара.")}</p>}
              <button type="button" className="btn-soft" disabled={busy} onClick={() => void run("issue")}>
                {attempt.current ? appText("Повторить", "Ҡабатлау") : state.active ? appText("Заменить ссылку", "Һылтанманы алмаштырыу") : appText("Создать ссылку", "Һылтанма яһау")}
              </button>
            </>
          )}
          {link && <div className="share-link">
            <div className="share-link__url">{link}</div>
            <button type="button" className="btn-soft" onClick={async () => {
              try {
                await navigator.clipboard.writeText(link);
                setCopied(true);
              } catch {
                setError(appText("Выдели и скопируй ссылку вручную.", "Һылтанманы билдәләп, күсереп ал."));
              }
            }}>{copied ? appText("Скопировано", "Күсерелде") : appText("Скопировать ссылку", "Һылтанманы күсереп алыу")}</button>
          </div>}
          {state.revoke_allowed && !driver &&
            <button type="button" className="btn-soft" disabled={busy} onClick={() => void run("revoke")}>
              {appText("Отозвать доступ", "Инеү хоҡуғын туҡтатыу")}
            </button>}
          {driver && state.confirm_allowed && (
            <form onSubmit={event => { event.preventDefault(); if (/^[a-f0-9]{8}$/.test(code)) void run("confirm"); }}>
              <label className="field">{appText("Код на экране пассажира", "Пассажир экранындағы код")}
                <input className="field__input" autoComplete="off" spellCheck={false} maxLength={8} value={code}
                  onChange={event => setCode(event.target.value.trim().toLowerCase())} />
              </label>
              <button className="btn-primary" disabled={busy || !/^[a-f0-9]{8}$/.test(code)}>
                {appText("Подтвердить код", "Кодты раҫлау")}
              </button>
            </form>
          )}
          {driver && state.active && !state.confirm_allowed && !state.confirmed && !state.issue_allowed &&
            <p className="act-card__text">{appText("Попроси пассажира открыть код и обнови доступ.", "Пассажирҙан кодты асыуын һора һәм мәғлүмәтте яңырт.")}</p>}
        </>
      )}
      {!busy &&
        <button type="button" className="btn-soft" onClick={() => void run("load")}>
          {state ? appText("Обновить доступ", "Мәғлүмәтте яңыртыу") : appText("Повторить", "Ҡабатлау")}
        </button>}
    </section>
  );
}
