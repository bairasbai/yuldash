// ================================================================
//  Промокод (promo.py). RequireAuth.
//  Ввод кода друга/акции → POST /promo/apply → результат/бонус.
//  Показываем уже применённый код (GET /promo/mine). Один код на жизнь.
//  Отказ ввести код ничего не ломает — попутка остаётся бесплатной.
//  Появится на проде после мержа release → мягкая деградация.
// ================================================================
import { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { applyPromo, fetchPromoMine, type PromoApplyResult, type PromoMine } from "../api/promo";
import { LoadingList } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconGift, IconCheck, IconWarn } from "../components/Icons";
import { track } from "../analytics";

type Status = "loading" | "error" | "soon" | "ready";
type Activation =
  | { phase: "sending" | "unknown"; code: string }
  | { phase: "confirmed"; code: string; ru: string; ba: string };
type PromoSession = {
  owner: NonNullable<ReturnType<typeof getAccountSession>>;
  lifetime: AbortController;
  reading: AbortController | null;
  activation: Activation | null;
  status: Status;
  hasPromo: boolean;
};

export default function PromoCodeScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const auth = useAuth();
  const userId = auth.status === "authed" ? auth.user?.id : undefined;
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const screen = useRef<PromoSession | null>(null);
  const [status, setStatus] = useState<Status>("loading");
  const [mine, setMine] = useState<PromoMine | null>(null);
  const [activation, setActivation] = useState<Activation | null>(null);
  const [checking, setChecking] = useState(false);
  const [readError, setReadError] = useState(false);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);

  const ownsScreen = useCallback((view: PromoSession) =>
    screen.current === view && !view.lifetime.signal.aborted && isAccountSession(view.owner), []);

  const load = useCallback(async (view: PromoSession, afterActivation = false) => {
    if (!ownsScreen(view)) return;
    view.reading?.abort();
    const reading = new AbortController();
    view.reading = reading;
    const isCurrent = () => ownsScreen(view) && view.reading === reading && !reading.signal.aborted;
    const updateStatus = (next: Status) => {
      view.status = next;
      setStatus(next);
    };
    if (afterActivation) {
      setChecking(true);
      setReadError(false);
    } else {
      updateStatus("loading");
    }

    try {
      const summary = await fetchPromoMine(view.owner, {
        signal: reading.signal,
        allowAttempt: async () => isCurrent(),
      });
      if (!isCurrent()) return;
      const action = view.activation;
      if (afterActivation && (!summary.promo || (action?.phase === "confirmed" && summary.promo.code !== action.code))) {
        setReadError(true);
        return;
      }
      view.hasPromo = summary.promo !== null;
      if (afterActivation && action?.phase === "unknown") {
        view.activation = null;
        setActivation(null);
      }
      setMine(summary);
      updateStatus("ready");
    } catch (failure) {
      if (!isCurrent()) return;
      if (afterActivation) setReadError(true);
      else updateStatus(failure instanceof ApiError && [404, 405].includes(failure.status) ? "soon" : "error");
    } finally {
      if (isCurrent()) {
        view.reading = null;
        if (afterActivation) setChecking(false);
      }
    }
  }, [ownsScreen]);

  useLayoutEffect(() => {
    setStatus("loading");
    setMine(null);
    setActivation(null);
    setCode("");
    setError(null);
    setChecking(false);
    setReadError(false);
    const owner = getAccountSession();
    if (!owner || owner.userId !== userId || owner.generation !== generation || !isAccountSession(owner)) return;

    const view: PromoSession = {
      owner,
      lifetime: new AbortController(),
      reading: null,
      activation: null,
      status: "loading",
      hasPromo: false,
    };
    screen.current = view;
    void load(view);
    return () => {
      screen.current = null;
      view.lifetime.abort();
      view.reading?.abort();
    };
  }, [userId, generation, load]);

  const renderedView = screen.current;
  const belongsToView = renderedView?.owner.userId === userId && renderedView?.owner.generation === generation;
  const visibleStatus = belongsToView ? status : "loading";
  const applied = mine?.promo ?? null;
  const busy = activation?.phase === "sending";

  async function onApply() {
    const value = code.trim().toUpperCase();
    const view = renderedView;
    if (!value || !view || !belongsToView || view.status !== "ready" || view.hasPromo ||
        view.activation || !ownsScreen(view)) return;

    const started: Activation = { phase: "sending", code: value };
    const isCurrent = () => ownsScreen(view) && view.activation === started;
    const markUnknown = () => {
      view.activation = { phase: "unknown", code: value };
      setActivation(view.activation);
    };
    view.activation = started;
    setActivation(started);
    setError(null);

    let response: PromoApplyResult;
    try {
      response = await applyPromo(view.owner, value, {
        signal: view.lifetime.signal,
        allowAttempt: async () => isCurrent(),
      });
    } catch (failure) {
      if (!isCurrent()) return;
      if (failure instanceof ApiError && failure.code !== "command_scope_changed" &&
          [400, 403, 404, 409, 422].includes(failure.status)) {
        view.activation = null;
        setActivation(null);
        setError(failure.message || appText("Не получилось. Проверь код.", "Булманы. Кодты тикшер."));
      } else {
        markUnknown();
      }
      return;
    }
    if (!isCurrent()) return;
    if (response?.ok !== true || typeof response.message_ru !== "string" || !response.message_ru.trim() ||
        typeof response.message_ba !== "string" || !response.message_ba.trim()) {
      markUnknown();
      return;
    }

    view.activation = { phase: "confirmed", code: value, ru: response.message_ru, ba: response.message_ba };
    setActivation(view.activation);
    setCode("");
    void load(view, true);
    try {
      track("promo_apply");
    } catch {
      // Подтверждение уже получено. Аналитика не влияет на результат.
    }
  }

  function retryLoad(afterActivation = false) {
    const view = renderedView;
    if (!view || !belongsToView || !ownsScreen(view) || view.reading) return;
    const phase = view.activation?.phase;
    const canRetry = afterActivation
      ? !view.hasPromo && (phase === "unknown" || phase === "confirmed")
      : view.status === "error";
    if (canRetry) void load(view, afterActivation);
  }

  return (
    <>
      <SubHeader
        title={appText("Промокод", "Промокод")}
        subtitle={appText("Код друга или акции — и тебе бонус", "Дуҫ йәки акция коды — һиңә бонус")}
        onBack={() => navigate(-1)}
      />

      {visibleStatus === "loading" && <LoadingList count={2} />}

      {visibleStatus === "soon" && (
        <div className="state" style={{ paddingTop: 28 }}>
          <div className="state__icon"><IconGift size={34} /></div>
          <h2>{appText("Промокоды скоро", "Промокодтар тиҙҙән")}</h2>
          <p>{appText("Раздел включится после ближайшего обновления.", "Был бүлек яҡын яңыртыуҙан һуң эшләй башлар.")}</p>
        </div>
      )}

      {visibleStatus === "error" && (
        <div className="state" style={{ paddingTop: 28 }}>
          <div className="state__icon state__icon--warn"><IconWarn size={34} /></div>
          <h2>{appText("Не получилось загрузить", "Йөкләргә булманы")}</h2>
          <button type="button" className="btn-primary" onClick={() => retryLoad()}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}

      {visibleStatus === "ready" && (
        <>
          {activation?.phase === "confirmed" && (
            <div className="invite-redeem__msg ok" role="status">{appText(activation.ru, activation.ba)}</div>
          )}
          {activation?.phase === "unknown" && (
            <div className="invite-redeem__msg" role="alert">
              {appText("Не удалось подтвердить активацию. Проверь промокод в аккаунте.", "Әүҙемләштереүҙе раҫлап булманы. Аккаунттағы промокодты тикшер.")}
            </div>
          )}
          {(activation?.phase === "unknown" || readError || checking) && (
            <div className="invite-redeem">
              {readError && (
                <p className="invite-hint" role="status">
                  {appText("Сведения об активации пока недоступны.", "Әүҙемләштереү тураһында мәғлүмәт әлегә юҡ.")}
                </p>
              )}
              <button type="button" className="btn-soft" disabled={checking} onClick={() => retryLoad(true)}>
                {checking ? appText("Проверяем…", "Тикшерәбеҙ…") : appText("Проверить промокод", "Промокодты тикшереү")}
              </button>
            </div>
          )}

          {applied ? (
            <div className="promo-applied">
              <div className="promo-applied__gift">
                <IconCheck size={26} />
              </div>
              <div className="promo-applied__label">
                {appText("Промокод активирован", "Промокод әүҙем")}
              </div>
              <div className="promo-applied__code">{applied.code}</div>
              {applied.title && (
                <div className="promo-applied__title">{applied.title}</div>
              )}
              {applied.kind === "boost" && applied.perk_value > 0 && (
                <div className="promo-applied__perk">
                  {appText(
                    `+${applied.perk_value} бесплатных поднятий поездки`,
                    `+${applied.perk_value} бушлай сәфәр күтәреү`
                  )}
                </div>
              )}
              {/* Что теперь делать — ничего. Это и надо сказать: иначе человек
                  ищет, куда ещё нажать, а скидка ждёт следующего заказа сама. */}
              {(mine?.discount_kop ?? 0) > 0 && (
                <div className="promo-applied__discount">
                  {mine?.discount_used_order_id ? (
                    appText(
                      `Скидка ${Math.round((mine.discount_kop ?? 0) / 100)} ₽ уже использована — она пошла на прошлый заказ такси.`,
                      `${Math.round((mine.discount_kop ?? 0) / 100)} ₽ ташлама ҡулланылған — ул үткән такси заказына китте.`
                    )
                  ) : mine?.discount_available ? (
                    <>
                      <b>{appText("Вводить больше ничего не нужно", "Башҡа бер нәмә лә индерергә кәрәкмәй")}</b>
                      <p>
                        {appText(
                          `Скидка ${Math.round((mine.discount_kop ?? 0) / 100)} ₽ сработает сама при следующем заказе такси — ты увидишь её в цене ещё до кнопки «Вызвать».`,
                          `${Math.round((mine.discount_kop ?? 0) / 100)} ₽ ташлама киләһе такси заказында үҙе эшләй — уны «Саҡырыу» төймәһенә тиклем үк хаҡта күрәһең.`
                        )}
                      </p>
                    </>
                  ) : (
                    appText(
                      "Срок скидки вышел или акцию закрыли. Промокод остаётся за тобой.",
                      "Ташлама ваҡыты үтте йәки акция ябылды. Промокод һинеке булып ҡала."
                    )
                  )}
                </div>
              )}

              <p className="invite-hint" style={{ marginTop: 12 }}>
                {appText(
                  "Один промокод на всю жизнь аккаунта — этот уже применён.",
                  "Аккаунтҡа бер промокод — был инде ҡулланылған."
                )}
              </p>
            </div>
          ) : activation?.phase !== "confirmed" && activation?.phase !== "unknown" ? (
            <div className="invite-redeem" style={{ marginTop: 16 }}>
              <div className="invite-card__gift" style={{ margin: "0 auto 12px" }}>
                <IconGift size={26} />
              </div>
              <div className="invite-redeem__title" style={{ textAlign: "center" }}>
                {appText("Введи промокод", "Промокодты индер")}
              </div>
              <div className="invite-redeem__row">
                <input
                  className="auth__name"
                  type="text"
                  maxLength={32}
                  placeholder={appText("Например, DRUG2026", "Мәҫәлән, DRUG2026")}
                  value={code}
                  disabled={busy}
                  onChange={(e) => {
                    if (!renderedView || !ownsScreen(renderedView)) return;
                    setCode(e.target.value.toUpperCase().replace(/\s/g, ""));
                    setError(null);
                  }}
                  aria-label={appText("Промокод", "Промокод")}
                />
                <button
                  type="button"
                  className="btn-primary"
                  onClick={onApply}
                  disabled={busy || code.trim().length === 0}
                >
                  {busy ? appText("…", "…") : appText("Применить", "Ҡулланыу")}
                </button>
              </div>
              {error && <div className="invite-redeem__msg" role="alert">{error}</div>}
              <p className="invite-hint" style={{ marginTop: 14 }}>
                {appText(
                  "Промокод — это подарок, а не плата. Не вводить код — попутки всё равно бесплатные.",
                  "Промокод — бүләк, түләү түгел. Код индермәһәң дә, юлдаштар барыбер бушлай."
                )}
              </p>
            </div>
          ) : null}
        </>
      )}
    </>
  );
}
