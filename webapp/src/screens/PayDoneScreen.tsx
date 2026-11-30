// ================================================================
//  /pay/done — сюда банк возвращает человека после оплаты картой.
//
//  Раньше этого экрана не было: ЮKassa возвращала на /pay/done, роут не
//  находился, и человек оказывался на стартовой заставке. Он заплатил деньги
//  и не узнал, прошёл платёж или нет.
//
//  Банк подтверждает оплату серверу не мгновенно, поэтому статус спрашиваем
//  несколько раз с паузой, а не один раз — и только потом говорим «пока не видно».
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { fetchPaymentStatus } from "../api/boost";
import { getSessionGeneration } from "../api/client";
import { readPendingPayment, forgetPayment } from "../utils/pendingPayment";
import { IconCheck, IconClock, IconWarn } from "../components/Icons";
import { SubHeader } from "./ConsentsScreen";

type State = "checking" | "paid" | "waiting" | "unknown";

/** Сколько раз спросить сервер и с какой паузой: банк отвечает не сразу. */
const TRIES = 5;
const PAUSE_MS = 2000;

export default function PayDoneScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();

  const pending = useRef(readPendingPayment());
  const generation = useRef(getSessionGeneration());
  const mounted = useRef(true);
  const current = useCallback(() => mounted.current && generation.current === getSessionGeneration(), []);
  const [state, setState] = useState<State>(pending.current ? "checking" : "unknown");
  const [tries, setTries] = useState(0);

  const backTo = pending.current?.backTo ?? "/map";

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  /** За что платили — словами, чтобы человек узнал свой платёж. */
  const whatLabel = (() => {
    switch (pending.current?.what) {
      case "boost":
        return appText("за поднятие поездки", "сәфәрҙе күтәреү өсөн");
      case "commission":
        return appText("комиссию", "комиссияны");
      case "debt":
        return appText("задолженность", "бурысты");
      case "trip":
        return appText("за поездку", "сәфәр өсөн");
      case "ad":
        return appText("за размещение", "урынлаштырыу өсөн");
      case "donate":
        return appText("поддержку Юлдаша", "Юлдашҡа ярҙамды");
      default:
        return appText("платёж", "түләүҙе");
    }
  })();

  const check = useCallback(async () => {
    const p = pending.current;
    if (!p || !current()) return;
    try {
      const s = await fetchPaymentStatus(p.paymentId);
      if (!current()) return;
      if (s.status === "succeeded") {
        forgetPayment();
        setState("paid");
        return;
      }
      if (s.status === "canceled") {
        forgetPayment();
        setState("unknown");
        return;
      }
    } catch {
      /* нет сети / сервер молчит — попробуем ещё раз ниже */
    }
    if (current()) setTries((n) => n + 1);
  }, [current]);

  useEffect(() => {
    if (state !== "checking" || !current()) return;
    if (tries === 0) {
      void check();
      return;
    }
    if (tries >= TRIES) {
      setState("waiting");
      return;
    }
    const id = window.setTimeout(() => void check(), PAUSE_MS);
    return () => window.clearTimeout(id);
  }, [state, tries, check, current]);

  // ---- Оплачено ----
  if (state === "paid") {
    return (
      <>
        <SubHeader title={appText("Оплата прошла", "Түләү үтте")} onBack={() => navigate(backTo)} />
        <div className="state" style={{ paddingTop: 40 }}>
          {/* базовый значок уже зелёный (mint) — отдельный модификатор не нужен */}
          <div className="state__icon">
            <IconCheck size={34} />
          </div>
          <h2>{appText("Спасибо, оплата прошла 💚", "Рәхмәт, түләү үтте 💚")}</h2>
          <p>{appText(`Мы получили ${whatLabel}.`, `${whatLabel} алдыҡ.`)}</p>
          <button type="button" className="btn-primary" onClick={() => navigate(backTo, { replace: true })}>
            {appText("Продолжить", "Дауам итергә")}
          </button>
        </div>
      </>
    );
  }

  // ---- Банк ещё не подтвердил ----
  if (state === "waiting") {
    return (
      <>
        <SubHeader title={appText("Проверяем оплату", "Түләүҙе тикшерәбеҙ")} onBack={() => navigate(backTo)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon">
            <IconClock size={34} />
          </div>
          <h2>{appText("Оплата пока не подтверждена", "Түләү әлегә раҫланмаған")}</h2>
          <p>
            {appText(
              "Подтверждение оплаты пока не получено. Проверь статус позже. Если деньги списались, не плати повторно и напиши нам.",
              "Түләү раҫлауы әлегә килмәне. Торошон һуңыраҡ тикшер. Аҡса алынған булһа, ҡабат түләмә һәм беҙгә яҙ."
            )}
          </p>
          <button
            type="button"
            className="btn-primary"
            onClick={() => {
              if (!current()) return;
              setTries(0);
              setState("checking");
            }}
          >
            {appText("Проверить ещё раз", "Тағы тикшерергә")}
          </button>
          <button type="button" className="btn-ghost" onClick={() => navigate(backTo, { replace: true })}>
            {appText("Позже", "Һуңыраҡ")}
          </button>
        </div>
      </>
    );
  }

  // ---- Про этот платёж мы ничего не знаем ----
  if (state === "unknown") {
    return (
      <>
        <SubHeader title={appText("Оплата", "Түләү")} onBack={() => navigate(backTo)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon state__icon--warn">
            <IconWarn size={34} />
          </div>
          <h2>{appText("Оплата пока не подтверждена", "Түләү әлегә раҫланмаған")}</h2>
          <p>
            {appText(
              "Не удалось подтвердить оплату. Проверь квитанцию и операции в банке перед повторной оплатой. Если деньги списались, напиши нам.",
              "Түләүҙе раҫлап булманы. Ҡабат түләгәнсе, квитанцияны һәм банктағы операцияларҙы тикшер. Аҡса алынған булһа, беҙгә яҙ."
            )}
          </p>
          <button type="button" className="btn-primary" onClick={() => navigate(backTo, { replace: true })}>
            {appText("Вернуться", "Кире ҡайтырға")}
          </button>
        </div>
      </>
    );
  }

  // ---- Спрашиваем сервер ----
  return (
    <>
      <SubHeader title={appText("Проверяем оплату", "Түләүҙе тикшерәбеҙ")} onBack={() => navigate(backTo)} />
      <div className="state" style={{ paddingTop: 40 }}>
        <div className="state__icon">
          <IconClock size={34} />
        </div>
        <h2>{appText("Проверяем оплату…", "Түләүҙе тикшерәбеҙ…")}</h2>
        <p>
          {appText(
            "Это занимает пару секунд — не закрывай экран.",
            "Был бер-ике секунд ала — экранды ябма."
          )}
        </p>
      </div>
    </>
  );
}
