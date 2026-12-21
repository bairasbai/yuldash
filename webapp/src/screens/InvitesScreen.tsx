import { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { useAuth } from "../auth/AuthProvider";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { fetchReferral, redeemReferral, type ReferralMe } from "../api/referral";
import { LoadingList, ErrorState } from "../components/States";
import { IconCopy, IconGift, IconShare } from "../components/Icons";
import { SubHeader } from "./ConsentsScreen";
import InviteCircle from "../components/InviteCircle";
import { fetchMyTrust } from "../api/trust";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type ReferralOwner = NonNullable<ReturnType<typeof getAccountSession>>;
type ReadPurpose = "initial" | "confirmed" | "verify";
type RedeemStatus = "idle" | "applying" | "confirmed" | "unknown";
type ClipboardAttempt = { code: string; timer?: number };
type ClipboardFeedback = { code: string; kind: "copied" | "copyError" | "shareError" };

/**
 * Инвайты «позови своего» (реальный backend: GET /referral/me, POST /referral/redeem).
 * Свой код (копировать/поделиться), сколько людей пришло, накоплённые бонусы,
 * и поле «ввести чужой код». 1 бонус = 1 бесплатное поднятие поездки.
 */
export default function InvitesScreen() {
  const { status, user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const owner = getAccountSession();
  if (status !== "authed" || !owner || owner.generation !== generation || owner.userId !== user?.id) return null;
  return <InvitesForAccount key={generation + ":" + owner.userId} owner={owner} />;
}

function validSummary(summary: ReferralMe | null | undefined): summary is ReferralMe {
  return !!summary && (typeof summary.code === "string" || summary.code === null) && typeof summary.redeemed === "boolean" &&
    Number.isSafeInteger(summary.invited) && summary.invited >= 0 &&
    Number.isSafeInteger(summary.credits) && summary.credits >= 0;
}

function InvitesForAccount({ owner: account }: { owner: ReferralOwner }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [owner] = useState(() => account);
  const lifetime = useRef<AbortController | null>(null);
  const activeRead = useRef<AbortController | null>(null);
  const latestSummary = useRef<ReferralMe | null>(null);
  const [data, setData] = useState<ReferralMe | null>(null);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [canInvite, setCanInvite] = useState(false);

  const [redeem, setRedeem] = useState("");
  const redeemLock = useRef<RedeemStatus>("idle");
  const [redeemStatus, setRedeemStatus] = useState<RedeemStatus>("idle");
  const [redeemError, setRedeemError] = useState<string | null>(null);
  const [verification, setVerification] = useState<"idle" | "checking" | "error">("idle");

  const clipboard = useRef<ClipboardAttempt | null>(null);
  const [copyFeedback, setCopyFeedback] = useState<ClipboardFeedback | null>(null);
  const ownsScreen = useCallback(() => lifetime.current?.signal.aborted === false && isAccountSession(owner), [owner]);
  const putSummary = useCallback((summary: ReferralMe) => {
    latestSummary.current = summary;
    setData(summary);
  }, []);

  const load = useCallback(async (purpose: ReadPurpose) => {
    const knownCode = latestSummary.current?.code;
    // GET создаёт свой код, если его ещё нет. Сверяем только уже виденный код.
    if (!ownsScreen() || (purpose !== "initial" && !knownCode?.trim())) return;
    if (purpose === "initial" && latestSummary.current) return;
    if (purpose === "verify" && (activeRead.current || latestSummary.current?.redeemed || redeemLock.current !== "unknown")) return;
    const read = new AbortController();
    activeRead.current?.abort();
    activeRead.current = read;
    const current = () => ownsScreen() && activeRead.current === read && !read.signal.aborted &&
      (purpose === "initial" || latestSummary.current?.code === knownCode);

    if (purpose === "initial") setState("loading");
    if (purpose === "verify") setVerification("checking");
    try {
      const summary = await fetchReferral(read.signal, {
        owner, allowAttempt: async () => current(), oneShot: purpose === "verify",
      });
      if (!current()) return;
      if (!validSummary(summary) || (purpose !== "initial" && summary.code !== knownCode)) {
        throw new Error("Invalid referral summary");
      }
      if (purpose !== "confirmed" || summary.redeemed) putSummary({ ...summary, code: summary.code ?? "" });
      if (purpose === "initial") setState("ready");
      if (purpose === "verify") setVerification("idle");
    } catch {
      if (!current()) return;
      if (purpose === "initial") setState("error");
      if (purpose === "verify") setVerification("error");
    } finally {
      if (activeRead.current === read) activeRead.current = null;
    }
  }, [owner, ownsScreen, putSummary]);

  const retire = useCallback(() => {
    lifetime.current?.abort();
    lifetime.current = null;
    activeRead.current?.abort();
    activeRead.current = null;
    window.clearTimeout(clipboard.current?.timer);
    clipboard.current = null;
  }, []);

  useLayoutEffect(() => {
    if (!isAccountSession(owner)) return;
    const mounted = new AbortController();
    lifetime.current = mounted;
    void load("initial");
    // Может ли человек звать своих. Решает сервер (L2+).
    void fetchMyTrust(mounted.signal)
      .then(trust => {
        if (ownsScreen() && !mounted.signal.aborted) setCanInvite(trust.can_invite === true);
      })
      .catch(() => {});
    return retire;
  }, [owner, load, ownsScreen, retire]);

  const shareText = (code: string) =>
    appText(
      `Я в Юлдаше — попутки между своими по Башкортостану. Мой код: ${code}. Введи его в приложении — получим бонусы. https://yulbash.ru`,
      `Мин Юлдашта — Башҡортостан буйлап үҙебеҙ араһында юлдаштар. Кодым: ${code}. Ҡушымтала индер — бонус алырбыҙ. https://yulbash.ru`
    );

  function beginClipboard(code: string): ClipboardAttempt | null {
    if (!ownsScreen() || !code.trim() || latestSummary.current?.code !== code) return null;
    window.clearTimeout(clipboard.current?.timer);
    const attempt = { code };
    clipboard.current = attempt;
    setCopyFeedback(null);
    return attempt;
  }

  function currentClipboard(attempt: ClipboardAttempt) {
    return ownsScreen() && clipboard.current === attempt && latestSummary.current?.code === attempt.code;
  }

  async function copyCode(value: string, attempt: ClipboardAttempt) {
    if (!currentClipboard(attempt)) return;
    try {
      await navigator.clipboard.writeText(value);
      if (!currentClipboard(attempt)) return;
      setCopyFeedback({ code: attempt.code, kind: "copied" });
      attempt.timer = window.setTimeout(() => {
        if (currentClipboard(attempt)) setCopyFeedback(null);
      }, 1600);
    } catch {
      if (currentClipboard(attempt)) setCopyFeedback({ code: attempt.code, kind: "copyError" });
    }
  }

  async function shareCode(code: string) {
    const attempt = beginClipboard(code);
    if (!attempt) return;
    const share = { title: "Юлдаш", text: shareText(code) };
    try {
      if (navigator.share && navigator.canShare?.(share) !== false) {
        await navigator.share(share);
        return;
      }
    } catch (error) {
      if (!currentClipboard(attempt) || (error instanceof DOMException && error.name === "AbortError")) return;
      if (!(error instanceof DOMException) || error.name !== "NotSupportedError") {
        setCopyFeedback({ code, kind: "shareError" });
        return;
      }
    }
    await copyCode(share.text, attempt);
  }

  function updateRedeem(next: RedeemStatus) {
    redeemLock.current = next;
    setRedeemStatus(next);
  }

  async function onRedeem() {
    const code = redeem.trim().toUpperCase();
    const summary = latestSummary.current;
    const mounted = lifetime.current;
    if (!code || !mounted || !summary || summary.redeemed || !ownsScreen() || redeemLock.current !== "idle") return;
    updateRedeem("applying");
    setRedeemError(null);
    const current = () => ownsScreen() && !mounted.signal.aborted && redeemLock.current === "applying";

    try {
      const reply = await redeemReferral(code, owner, mounted.signal, async () => current());
      if (!current()) return;
      if (reply?.ok !== true || !Number.isSafeInteger(reply.credits) || reply.credits < 0) {
        updateRedeem("unknown");
        return;
      }
      putSummary({ ...summary, credits: reply.credits, redeemed: true });
      updateRedeem("confirmed");
      setRedeem("");
      void load("confirmed");
    } catch (error) {
      if (!current()) return;
      if (error instanceof ApiError && (error.status === 400 || error.status === 422)) {
        setRedeemError(error.message || appText("Не получилось. Проверь код.", "Булманы. Кодты тикшер."));
        updateRedeem("idle");
      } else {
        updateRedeem("unknown");
      }
    }
  }

  function goBack() {
    if (!ownsScreen()) return;
    retire();
    // BrowserRouter starts a direct visit at index 0 and increments it on push.
    const index = window.history.state?.idx;
    if (Number.isSafeInteger(index) && index > 0) navigate(-1);
    else navigate("/profile", { replace: true });
  }

  if (!isAccountSession(owner)) return null;
  const feedback = copyFeedback?.code === data?.code ? copyFeedback?.kind : null;

  return (
    <>
      <SubHeader
        title={appText("Позови своего", "Үҙеңдекеләрҙе саҡыр")}
        subtitle={appText("Пригласи соседа — бонус обоим", "Күршеңде саҡыр — икәүгә лә бонус")}
        onBack={goBack}
      />

      {state === "loading" && <LoadingList count={3} />}
      {state === "error" && <ErrorState onRetry={() => void load("initial")} />}
      {state === "ready" && data && (
        <>
          <div className="invite-card">
            <div className="invite-card__gift">
              <IconGift size={26} />
            </div>
            <div className="invite-card__label">
              {appText("Твой код приглашения", "Саҡырыу кодың")}
            </div>
            <div className="invite-card__code">{data.code}</div>

            <div className="invite-card__actions">
              <button type="button" className="btn-soft" disabled={!data.code.trim()} onClick={() => {
                const attempt = beginClipboard(data.code);
                if (attempt) void copyCode(data.code, attempt);
              }}>
                <IconCopy size={18} />
                <span aria-live="polite">
                  {feedback === "copied" ? appText("Скопировано", "Күсерелде") : appText("Копировать", "Күсереү")}
                </span>
              </button>
              <button type="button" className="btn-primary invite-share" disabled={!data.code.trim()} onClick={() => void shareCode(data.code)}>
                <IconShare size={18} />
                {appText("Поделиться", "Бүлешеү")}
              </button>
            </div>
            {(feedback === "copyError" || feedback === "shareError") && (
              <div className="invite-redeem__msg" role="alert">
                {feedback === "copyError"
                  ? appText("Не получилось скопировать код.", "Кодты күсереп булманы.")
                  : appText("Не получилось поделиться кодом.", "Код менән бүлешеп булманы.")}
              </div>
            )}
          </div>

          <div className="invite-stats">
            <div className="invite-stat">
              <b>{data.invited}</b>
              <span>{appText("позвал", "саҡырҙың")}</span>
            </div>
            <div className="invite-stat">
              <b>{data.credits}</b>
              <span>{appText("бонусов", "бонус")}</span>
            </div>
          </div>
          <p className="invite-hint">
            {appText(
              "1 бонус = 1 бесплатное поднятие поездки. Пришёл сосед по коду — бонус получаете оба.",
              "1 бонус = 1 бушлай сәфәр күтәреү. Күрше код буйынса килде — икәүегеҙ ҙә бонус ала."
            )}
          </p>

          {!data.redeemed && redeemStatus !== "unknown" && (
            <div className="invite-redeem">
              <div className="invite-redeem__title">
                {appText("Есть код друга?", "Дуҫтың коды бармы?")}
              </div>
              <div className="invite-redeem__row">
                <input
                  className="auth__name"
                  type="text"
                  maxLength={12}
                  disabled={redeemStatus === "applying"}
                  placeholder={appText("Введи код", "Кодты индер")}
                  value={redeem}
                  onChange={(e) => {
                    if (!ownsScreen() || redeemLock.current !== "idle") return;
                    setRedeem(e.target.value.toUpperCase().replace(/\s/g, ""));
                    setRedeemError(null);
                  }}
                  aria-label={appText("Код друга", "Дуҫ коды")}
                />
                <button
                  type="button"
                  className="btn-primary"
                  onClick={onRedeem}
                  disabled={redeemStatus === "applying" || redeem.trim().length === 0}
                >
                  {redeemStatus === "applying" ? appText("…", "…") : appText("Применить", "Ҡулланыу")}
                </button>
              </div>
              {redeemError && <div className="invite-redeem__msg" role="alert">{redeemError}</div>}
            </div>
          )}
          {redeemStatus === "unknown" && (
            <div className="invite-redeem">
              <div className="invite-redeem__msg" role="alert">
                {appText("Не удалось подтвердить применение этого кода.", "Был кодтың ҡулланылыуын раҫлап булманы.")}
              </div>
              {data.redeemed ? (
                <p className="invite-redeem__msg" role="status">
                  {appText("В профиле уже есть применённый код.", "Профилдә ҡулланылған код бар инде.")}
                </p>
              ) : data.code.trim() && (
                <>
                  <button type="button" className="btn-soft" disabled={verification === "checking"}
                    onClick={() => void load("verify")}>
                    {verification === "checking"
                      ? appText("Проверяем…", "Тикшерәбеҙ…")
                      : appText("Проверить статус", "Торошон тикшереү")}
                  </button>
                  {verification === "error" && (
                    <p role="status" className="invite-redeem__msg">
                      {appText("Не удалось проверить статус.", "Торошон тикшереп булманы.")}
                    </p>
                  )}
                </>
              )}
            </div>
          )}
          {data.redeemed && redeemStatus !== "unknown" && (
            <div className="invite-redeem__msg ok" role="status">
              {redeemStatus === "confirmed"
                ? appText("Код друга применён.", "Дуҫ коды ҡулланылды.")
                : appText("Ты уже ввёл код друга. Спасибо!", "Дуҫ кодын индергәнһең инде. Рәхмәт!")}
            </div>
          )}

          {/* Круг своих — отдельная от бонусов вещь: поручительство, а не скидка.
              Право звать даёт сервер (L2+), поэтому спрашиваем его, а не гадаем. */}
          <InviteCircle canInvite={canInvite} />
        </>
      )}
    </>
  );
}
