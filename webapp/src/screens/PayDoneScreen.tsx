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
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { fetchPaymentStatus } from "../api/boost";
import { getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { forgetPayment, isPendingPaymentCurrent, readPendingPayment } from "../utils/pendingPayment";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { IconCheck, IconClock, IconWarn } from "../components/Icons";
import { SubHeader } from "./ConsentsScreen";

type State = "checking" | "paid" | "waiting" | "unknown";

/** Сколько раз спросить сервер и с какой паузой: банк отвечает не сразу. */
const TRIES = 5;
const PAUSE_MS = 2000;

export default function PayDoneScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();

  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const [intent] = useState(() => ({ payment: readPendingPayment(), owner: getAccountSession() }));
  const ownsIntent = intent.owner != null && generation === intent.owner.generation && isAccountSession(intent.owner);
  const pending = ownsIntent ? intent.payment : null;
  const [pollState, setState] = useState<State>(pending ? "checking" : "unknown");
  const [tries, setTries] = useState(0);
  const latestRead = useRef<AbortController | null>(null);
  const activeLifetime = useRef<object | null>(null);
  const state = ownsIntent ? pollState : "unknown";

  useLayoutEffect(() => {
    activeLifetime.current = {};
    return () => {
      activeLifetime.current = null;
      latestRead.current?.abort();
      latestRead.current = null;
    };
  }, [generation]);

  const backTo = pending?.backTo ?? "/map";

  /** За что платили — словами, чтобы человек узнал свой платёж. */
  const whatLabel = (() => {
    switch (pending?.what) {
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

  const check = useCallback(async (lifetime: object) => {
    const { payment, owner } = intent;
    if (activeLifetime.current !== lifetime || !payment || !owner || !isAccountSession(owner)) return;
    if (!isPendingPaymentCurrent(payment)) {
      setState("unknown");
      return;
    }

    latestRead.current?.abort();
    const controller = new AbortController();
    latestRead.current = controller;
    const { signal } = controller;
    const current = () => activeLifetime.current === lifetime && !signal.aborted &&
      latestRead.current === controller && isAccountSession(owner);

    try {
      const result = await fetchPaymentStatus(payment.paymentId, signal);
      if (!current()) return;
      if (result.payment_id === payment.paymentId &&
        (result.status === "succeeded" || result.status === "canceled")) {
        const matched = forgetPayment(payment);
        setState(matched && result.status === "succeeded" ? "paid" : "unknown");
        return;
      }
    } catch {
      /* нет сети / сервер молчит — попробуем ещё раз ниже */
    }
    if (current()) setTries((n) => n + 1);
  }, [intent]);

  useEffect(() => {
    const lifetime = activeLifetime.current;
    if (!lifetime || state !== "checking") return;
    if (tries === 0) {
      void check(lifetime);
      return;
    }
    if (tries >= TRIES) {
      setState("waiting");
      return;
    }
    const id = window.setTimeout(() => void check(lifetime), PAUSE_MS);
    return () => window.clearTimeout(id);
  }, [state, tries, check]);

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

  const unconfirmedTitle = appText("Не удалось подтвердить статус платежа", "Түләү торошон раҫлап булманы");
  const unconfirmedHelp = appText(
    "Проверь операцию в приложении банка. Если нужна помощь, напиши в поддержку.",
    "Банк ҡушымтаһында операцияны тикшер. Ярҙам кәрәкһә, ярҙам хеҙмәтенә яҙ."
  );

  // ---- Сервер ещё не подтвердил статус ----
  if (state === "waiting") {
    return (
      <>
        <SubHeader title={appText("Проверяем оплату", "Түләүҙе тикшерәбеҙ")} onBack={() => navigate(backTo)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon">
            <IconClock size={34} />
          </div>
          <h2>{unconfirmedTitle}</h2>
          <p>{unconfirmedHelp}</p>
          <button
            type="button"
            className="btn-primary"
            onClick={() => {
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
          <h2>{unconfirmedTitle}</h2>
          <p>{unconfirmedHelp}</p>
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
