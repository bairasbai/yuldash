import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ApiError } from "../api/client";
import { guestKey, guestPost, guestSession, type GuestView } from "../api/taxiGuest";
import { getLanguage } from "../i18n/languagePreference";

const statusText: Record<GuestView["status"], [string, string]> = {
  waiting: ["Ждём свободную машину", "Буш машина көтәбеҙ"],
  scheduled: ["Заказ на время", "Алдан бирелгән заказ"],
  created: ["Заказ создан", "Заказ бирелде"],
  searching: ["Ищем машину", "Машина эҙләйбеҙ"],
  offered: ["Ждём ответа водителя", "Йөрөтөүсенең яуабын көтәбеҙ"],
  accepted: ["Водитель едет к тебе", "Йөрөтөүсе һиңә килә"],
  arriving: ["Машина на месте", "Машина килде"],
  onboard: ["В пути", "Юлда"],
  done: ["Поездка завершена", "Сәфәр тамамланды"],
  cancelled: ["Заказ отменён", "Заказ кире алынды"],
  expired: ["Поиск завершён", "Эҙләү тамамланды"],
};

function subscribe(listener: () => void) {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
}

function currentKey() {
  return guestKey(window.location.hash);
}

export default function TaxiGuestScreen() {
  const key = useSyncExternalStore(subscribe, currentKey);
  const [lang, setLang] = useState(getLanguage);
  const appText = (ru: string, ba: string) => lang === "ba" ? ba : ru;
  return (
    <main lang={lang} className="taxi-guest">
      <button type="button" className="btn-soft" onClick={() => setLang(lang === "ba" ? "ru" : "ba")}>
        {appText("Башҡортса", "Русский")}
      </button>
      <h1>{appText("Твоя поездка", "Һинең сәфәрең")}</h1>
      {key ? <GuestTrip key={key} token={key} appText={appText} /> :
        <p role="alert">{appText("Ссылка неполная. Попроси новую у заказчика.", "Һылтанма тулы түгел. Заказ биреүсенән яңыһын һора.")}</p>}
      <a className="btn-soft" href="/help" referrerPolicy="no-referrer">{appText("Помощь", "Ярҙам")}</a>
    </main>
  );
}

function GuestTrip({ token, appText }: { token: string; appText: (ru: string, ba: string) => string }) {
  const [view, setView] = useState<GuestView & { early_finish_reason?: string }>();
  const [code, setCode] = useState("");
  const [stars, setStars] = useState(0);
  const [error, setError] = useState<"access" | "network" | "action">();
  const [busy, setBusy] = useState(true);
  const [storageError, setStorageError] = useState(false);
  const request = useRef<AbortController>();
  const session = useRef<string>();
  const codeUntil = useRef(0);

  async function refresh(action: "view" | "claim" | "rate" = "view", background = false) {
    if (token !== currentKey() || (background && request.current)) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    const current = () => request.current === controller && token === currentKey();
    const timer = window.setTimeout(() => controller.abort(), 15000);
    if (!background) setBusy(true);
    try {
      if (!session.current) {
        session.current = await guestSession(token).catch(() => undefined);
        if (!current()) return;
        setStorageError(!session.current);
      }
      let failed = false;
      if (action !== "view" && session.current) {
        try {
          if (action === "claim") {
            const result = await guestPost<{ code: string }>("claim", token, session.current, signal);
            if (!current()) return;
            if (!/^[a-f0-9]{8}$/.test(result.code)) throw new Error();
            setCode(result.code);
            codeUntil.current = Date.now() + 60000;
          } else {
            const result = await guestPost<{ stars: number }>("rate", token, session.current, signal, stars);
            if (result.stars !== stars) throw new Error();
          }
        } catch {
          failed = true;
        }
      }
      if (!current()) return;
      const data = await guestPost<GuestView & { early_finish_reason?: string }>("view", token, session.current, signal);
      if (!current()) return;
      if (!Object.prototype.hasOwnProperty.call(statusText, data.status) || !Number.isSafeInteger(data.reference) ||
          data.reference <= 0 || typeof data.can_claim !== "boolean" ||
          [data.vehicle, data.plate, data.driver_phone, data.from_text, data.to_text].some(s => typeof s !== "string")) throw new Error();
      setView(data);
      if (!data.can_claim || Date.now() >= codeUntil.current) setCode("");
      setError(previous => failed && data.rating !== "submitted" && (action === "rate" || !data.confirmed)
        ? "action" : background && previous === "action" && data.rating !== "submitted" ? previous : undefined);
    } catch (e) {
      if (!current()) return;
      setView(undefined);
      setCode("");
      setError(e instanceof ApiError && [403, 404, 410].includes(e.status) ? "access" : "network");
    } finally {
      clearTimeout(timer);
      if (current()) {
        request.current = undefined;
        setBusy(false);
      }
    }
  }

  useEffect(() => {
    void refresh();
    const check = () => { if (!document.hidden) void refresh("view", true); };
    const timer = window.setInterval(check, 10000);
    document.addEventListener("visibilitychange", check);
    window.addEventListener("pageshow", check);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("pageshow", check);
      request.current?.abort();
      request.current = undefined;
    };
  }, []);

  return (
    <section className="act-card" aria-busy={busy}>
      {busy && <p role="status">{appText("Проверяем поездку…", "Сәфәрҙе тикшерәбеҙ…")}</p>}
      {error && <p role="alert">{error === "access"
        ? appText("Доступ закрыт. Попроси новую ссылку у заказчика.", "Инеү ябылған. Заказ биреүсенән яңы һылтанма һора.")
        : error === "action" ? appText("Действие не подтверждено. Попробуй ещё раз.", "Ғәмәл раҫланманы. Ҡабатлап ҡара.")
        : appText("Не удалось обновить поездку. Проверь связь.", "Сәфәрҙе яңыртып булманы. Бәйләнеште тикшер.")}</p>}
      {view && <>
        <h2 aria-live="polite">{appText(...statusText[view.status])}</h2>
        {view.status === "done" && view.early_finish_reason === "breakdown" && (
          <p>{appText("Поездка завершена досрочно. Машина сломалась.", "Сәфәр иртәрәк тамамланды. Машина ватылды.")}</p>
        )}
        {view.price_consent_waiting && <p>{appText("Ждём подтверждения цены от заказчика", "Заказ биреүсенең хаҡты раҫлауын көтәбеҙ")}</p>}
        <p>{appText("Номер для поддержки", "Ярҙам хеҙмәте өсөн номер")} · {view.reference}</p>
        {(view.from_text || view.to_text) && <p>{view.from_text} → {view.to_text}</p>}
        {(view.vehicle || view.plate) && <strong>{view.vehicle} {view.plate}</strong>}
        {/^\+[1-9]\d{6,14}$/.test(view.driver_phone) && (
          <a className="btn-soft" href={`tel:${view.driver_phone}`}>{appText("Позвонить водителю", "Йөрөтөүсегә шылтыратыу")}</a>
        )}
        {storageError && <p role="alert">{appText("Для кода и оценки разреши хранение данных в браузере.", "Код һәм баһа өсөн браузерҙа мәғлүмәт һаҡлауҙы рөхсәт ит.")}</p>}
        {view.confirmed && <p role="status">{appText("Водитель подтвердил посадку.", "Йөрөтөүсе ултырыуыңды раҫланы.")}</p>}
        {view.can_claim && !storageError && <>
          <p>{appText("Чтобы оценить поездку, при посадке покажи код водителю. После поездки открой ссылку в этом же браузере.",
            "Баһа ҡуйыр өсөн ултырғанда кодты йөрөтөүсегә күрһәт. Сәфәрҙән һуң һылтанманы ошо уҡ браузерҙа ас.")}</p>
          {code && <strong role="status">{code}</strong>}
          <button type="button" className="btn-primary" disabled={busy} onClick={() => void refresh("claim")}>
            {code ? appText("Проверить код", "Кодты тикшереү") : appText("Показать код", "Кодты күрһәтеү")}
          </button>
        </>}
        {view.rating === "unverified" && <p>{appText("Оценка доступна только в браузере, где водитель подтвердил код при посадке.",
          "Баһаны тик ултырғанда йөрөтөүсе кодты раҫлаған браузерҙа ҡуйып була.")}</p>}
        {view.status === "done" && view.rating === "unavailable" && <p>{appText(
          "Для оценки нужна ссылка заказчика и подтверждение кода при посадке.",
          "Баһа ҡуйыу өсөн заказсы һылтанмаһы һәм ултырғанда кодты раҫлау кәрәк.",
        )}</p>}
        {view.rating === "submitted" && <p role="status">{appText("Твоя оценка", "Һинең баһаң")} · {view.stars} / 5</p>}
        {view.rating === "available" && view.status === "done" && !storageError && <>
          <p>{appText("Водитель подтвердил код при посадке. Как прошла поездка?", "Йөрөтөүсе ултырғанда кодты раҫланы. Сәфәр нисек үтте?")}</p>
          <div className="act-card__actions">
            {[1, 2, 3, 4, 5].map(n => <button type="button" key={n} aria-pressed={n === stars} disabled={busy}
              className={stars === n ? "btn-primary" : "btn-soft"} onClick={() => setStars(n)}>{n}</button>)}
          </div>
          <button type="button" className="btn-primary" disabled={!stars || busy} onClick={() => void refresh("rate")}>
            {appText("Отправить оценку", "Баһаны ебәреү")}
          </button>
        </>}
      </>}
      <button type="button" className="btn-soft" disabled={busy} onClick={() => void refresh()}>
        {error ? appText("Повторить", "Ҡабатлау") : appText("Обновить", "Яңыртыу")}
      </button>
    </section>
  );
}
