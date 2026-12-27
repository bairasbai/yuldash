// ================================================================
//  «Поддержать Юлдаш 🌱» → /support-yuldash (RequireAuth).
//  Зеркало Android SupportBoostScreen (верхняя половина).
//
//  Поддержка ДОБРОВОЛЬНАЯ и никак не влияет на поездки: ни на цену,
//  ни на очередь, ни на то, как быстро приедет машина. Говорим об этом
//  прямо — иначе «поддержи» читается как скрытая плата за проезд.
//
//  Деньги идут платформе, а не водителю: его заработок не меняется.
// ================================================================
import { useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import {
  supportDonate,
  SUPPORT_PRESETS_RUB,
  SUPPORT_MIN_RUB,
  SUPPORT_MAX_RUB,
  type SupportResult,
} from "../api/support-donate";
import { SubHeader } from "./ConsentsScreen";
import SbpPay from "../components/SbpPay";
import { IconHeart } from "../components/Icons";
import { rememberPayment } from "../utils/pendingPayment";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type Submission = "idle" | "sending" | "handoff" | "unknown";

function isPaymentLink(value: unknown): value is string {
  if (typeof value !== "string" || /[\s\\]/u.test(value)) return false;
  const authority = /^https:\/\/([^/?#]+)/i.exec(value)?.[1];
  if (!authority || authority.includes("@")) return false;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !!url.hostname && !url.username && !url.password;
  } catch {
    return false;
  }
}

export default function SupportYuldashScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [owner] = useState(getAccountSession);
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const mounted = useRef(false);
  const attempt = useRef<{ waiting: boolean } | null>(null);
  const ownsSession = owner !== null && generation === owner.generation && isAccountSession(owner);
  const current = () => mounted.current && owner !== null && isAccountSession(owner);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, [generation]);

  const [amount, setAmount] = useState<number>(SUPPORT_PRESETS_RUB[0]);
  const [custom, setCustom] = useState("");
  const [submission, setSubmission] = useState<Submission>("idle");
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SupportResult | null>(null);

  const customNum = Number(custom.replace(/\D/g, ""));
  const effective = custom.trim() ? customNum : amount;
  const valid = effective >= SUPPORT_MIN_RUB && effective <= SUPPORT_MAX_RUB;

  const locked = submission !== "idle";
  const feedback = submission === "unknown"
    ? appText(
        "Не удалось подтвердить начало оплаты. Проверь операцию в приложении банка.",
        "Түләү башланыуын раҫлап булманы. Банк ҡушымтаһында операцияны тикшер."
      )
    : error;

  function leave() {
    if (attempt.current?.waiting) {
      attempt.current = { waiting: false };
      setSubmission("unknown");
    }
    navigate(-1);
  }

  async function pay() {
    if (!valid || !current() || attempt.current) return;
    const intent = { waiting: true };
    attempt.current = intent;
    setSubmission("sending");
    setError(null);

    try {
      const r = await supportDonate(effective);
      if (!current() || attempt.current !== intent) return;
      intent.waiting = false;

      if (r && Number.isSafeInteger(r.payment_id) && r.payment_id > 0) {
        if (r.method === "yookassa" && r.status === "pending" && isPaymentLink(r.confirmation_url)) {
          setSubmission("handoff");
          rememberPayment(r.payment_id, "donate", "/support-yuldash");
          window.location.href = r.confirmation_url;
          return;
        }
        if (r.method === "yookassa" && r.status === "succeeded") {
          setResult(r);
          return;
        }
        if (r.method === "sbp_manual" && r.status === "pending" && typeof r.payee?.phone === "string" &&
            (r.payee.bank == null || typeof r.payee.bank === "string") &&
            (r.payee.name == null || typeof r.payee.name === "string") &&
            (r.amount == null || (Number.isSafeInteger(r.amount) && r.amount > 0))) {
          setResult(r);
          return;
        }
      }
      setSubmission("unknown");
    } catch (e) {
      if (!current() || attempt.current !== intent) return;
      intent.waiting = false;
      const priorInvoicePending = e instanceof ApiError && e.status === 409 && e.code === "prior_invoice_pending";
      if (e instanceof ApiError && (e.status === 400 || e.status === 422 || priorInvoicePending)) {
        attempt.current = null;
        setError(e.message || (priorInvoicePending
          ? appText("Проверь прежний платёж перед новой оплатой.", "Яңы түләү алдынан элекке түләүҙе тикшер.")
          : appText("Проверь сумму и попробуй ещё раз.", "Сумманы тикшереп, тағы ҡара.")));
        setSubmission("idle");
        return;
      }
      setSubmission("unknown");
    }
  }

  if (!ownsSession) return null;

  // ---- Оплачено сразу (dev/mock или карта прошла) ----
  if (result?.status === "succeeded") {
    return (
      <>
        <SubHeader title={appText("Спасибо 🌿", "Рәхмәт 🌿")} onBack={() => navigate("/profile")} />
        <div className="state" style={{ paddingTop: 32 }}>
          <div className="state__icon"><IconHeart size={34} /></div>
          <h2>{appText("Поддержка принята", "Ярҙам ҡабул ителде")}</h2>
          <p>
            {appText(
              "Спасибо! Деньги идут на серверы, карты и SMS — то, без чего Юлдаш не работает.",
              "Рәхмәт! Аҡса серверҙарға, карталарға һәм SMS-ҡа китә — Юлдаш шуларһыҙ эшләмәй."
            )}
          </p>
          <button type="button" className="btn-primary" onClick={() => navigate("/profile")}>
            {appText("В профиль", "Профилгә")}
          </button>
        </div>
      </>
    );
  }

  // ---- СБП «на доверии»: реквизиты перевода ----
  if (result?.status === "pending" && result.method === "sbp_manual" && result.payee) {
    return (
      <>
        <SubHeader title={appText("Ждём перевод", "Күсереүҙе көтәбеҙ")} onBack={() => navigate("/profile")} />
        <div className="pay-sbp">
          <SbpPay
            phone={result.payee.phone}
            bank={result.payee.bank}
            name={result.payee.name}
            amountRub={result.amount ?? effective}
            canAct={current}
          />
          <p className="pay-sbp__hint">
            {appText(
              "Когда админ увидит перевод — поддержка засчитается.",
              "Админ күсереүҙе күргәс — ярҙам иҫәпләнә."
            )}
          </p>
          <button type="button" className="btn-primary submit-btn" onClick={() => navigate("/profile")}>
            {appText("Готово", "Әҙер")}
          </button>
          <p className="receipt__foot">
            {appText(
              "Спасибо! Деньги идут на серверы, карты и SMS.",
              "Рәхмәт! Аҡса серверҙарға, карталарға һәм SMS-ҡа китә."
            )}
          </p>
        </div>
      </>
    );
  }

  return (
    <>
      <SubHeader
        title={appText("Поддержать Юлдаш 🌱", "Юлдашҡа ярҙам итеү 🌱")}
        subtitle={appText("Серверы, карты, SMS и поддержка", "Серверҙар, карталар, SMS һәм ярҙам")}
        onBack={leave}
      />

      <div className="act-card act-card--mint">
        <div className="act-card__title">{appText("Добровольная поддержка", "Ирекле ярҙам")}</div>
        <p className="act-card__text" style={{ marginBottom: 0 }}>
          {appText(
            "Помогает оплачивать серверы, карты, SMS и поддержку. На поездки это не влияет: цена, очередь и время подачи остаются прежними.",
            "Серверҙарҙы, карталарҙы, SMS һәм ярҙам хеҙмәтен түләргә ярҙам итә. Сәфәрҙәргә тәьҫир итмәй: хаҡ та, сират та, килеү ваҡыты ла үҙгәрмәй."
          )}
        </p>
      </div>

      <div className="chips" style={{ marginTop: 14 }}>
        {SUPPORT_PRESETS_RUB.map((p) => (
          <button
            key={p}
            type="button"
            className={"chip" + (!custom.trim() && amount === p ? " chip--on" : "")}
            disabled={locked}
            onClick={() => {
              if (attempt.current || !current()) return;
              setAmount(p);
              setCustom("");
            }}
          >
            {p} ₽
          </button>
        ))}
      </div>

      <label className="field" style={{ marginTop: 12 }}>
        <span className="field__label">{appText("Своя сумма", "Үҙеңдең сумма")}</span>
        <input
          className="field__input"
          type="text"
          inputMode="numeric"
          value={custom}
          disabled={locked}
          onChange={(e) => { if (!attempt.current && current()) setCustom(e.target.value); }}
          placeholder={appText("Например, 200", "Мәҫәлән, 200")}
          aria-label={appText("Сумма, ₽", "Сумма, ₽")}
        />
        <span className="field__hint">
          {appText(
            `От ${SUPPORT_MIN_RUB} до ${SUPPORT_MAX_RUB.toLocaleString("ru-RU")} ₽`,
            `${SUPPORT_MIN_RUB}-дан ${SUPPORT_MAX_RUB.toLocaleString("ru-RU")} ₽-ҡа тиклем`
          )}
        </span>
      </label>

      {feedback && <div className="auth__error" role="alert">{feedback}</div>}

      <button
        type="button"
        className="btn-primary submit-btn"
        style={{ marginTop: 14 }}
        onClick={pay}
        disabled={!valid || locked}
      >
        {submission === "sending"
          ? appText("Отправляем…", "Ебәрәбеҙ…")
          : submission === "handoff"
            ? appText("Переходим к оплате…", "Түләүгә күсәбеҙ…")
            : valid
              ? appText(`Поддержать на ${effective} ₽`, `${effective} ₽ менән ярҙам итеү`)
              : appText("Поддержать", "Ярҙам итеү")}
      </button>

      <button type="button" className="btn-soft" style={{ marginTop: 10 }} onClick={leave}>
        {appText("Не сейчас", "Хәҙер түгел")}
      </button>
    </>
  );
}
