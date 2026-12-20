// ================================================================
//  Одна очередь модерации → /admin/moderation (RequireAdmin).
//  Зеркало Android AdminModerationScreen.kt.
//
//  Смысл: «что я ещё не смотрел» одним списком — бизнесы на проверке
//  и купоны без решения. Порядок задаёт сервер: задержанные
//  автопроверкой (их не видят люди) → с жалобами → просто новые.
// ================================================================
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  approveCoupon,
  blockCoupon,
  fetchModerationQueue,
  type AdminCoupon,
  type AdminPartner,
} from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton } from "../components/States";
import { AdminIntro, ListedEmpty, ListedError } from "../components/adminUi";

type State = "loading" | "error" | "unavailable" | "forbidden" | "ready";

export default function AdminModerationScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminModerationQueue key={generation} generation={generation} />;
}

function AdminModerationQueue({ generation }: { generation: string }) {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [state, setState] = useState<State>("loading");
  const [partners, setPartners] = useState<AdminPartner[]>([]);
  const [coupons, setCoupons] = useState<AdminCoupon[]>([]);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionUnconfirmed, setActionUnconfirmed] = useState(false);
  const [rejectFor, setRejectFor] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const activeRead = useRef<{ controller: AbortController; generation: string } | null>(null);
  const activeAction = useRef<symbol | null>(null);

  const load = useCallback(async () => {
    activeRead.current?.controller.abort();
    const controller = new AbortController();
    if (generation !== getSessionGeneration()) return;
    const { signal } = controller;
    activeRead.current = { controller, generation };
    const isCurrent = () => !signal.aborted && generation === getSessionGeneration();
    setState("loading");
    try {
      const q = await fetchModerationQueue(100, signal);
      if (!isCurrent()) return;
      if (!Array.isArray(q?.partners) || !Array.isArray(q?.coupons)) {
        setState("error");
        return;
      }
      setPartners(q.partners);
      setCoupons(q.coupons);
      setRejectFor((current) => q.coupons.some((coupon) => `c${coupon.id}` === current) ? current : null);
      setState("ready");
    } catch (e) {
      if (!isCurrent() || (e instanceof Error && e.name === "AbortError")) return;
      const status = e instanceof ApiError ? e.status : 0;
      setState(status === 404 ? "unavailable" : status === 403 ? "forbidden" : "error");
    }
  }, [generation]);

  useEffect(() => {
    void load();
    return () => {
      activeRead.current?.controller.abort();
      activeRead.current = null;
      activeAction.current = null;
    };
  }, [load]);

  async function act(id: number, expectedReview: "approved" | "blocked", fn: () => Promise<AdminCoupon>) {
    const key = "c" + id;
    const read = activeRead.current;
    if (state !== "ready" || activeAction.current || !read ||
      read.controller.signal.aborted || read.generation !== generation || generation !== getSessionGeneration()) return;
    const operation = Symbol(key);
    activeAction.current = operation;
    const isCurrent = () => activeAction.current === operation && generation === getSessionGeneration();
    setBusyId(key);
    setActionUnconfirmed(false);
    try {
      const confirmed = await fn().then((coupon) => coupon?.id === id && coupon.review === expectedReview, () => false);
      if (!isCurrent()) return;
      if (confirmed && rejectFor === key) {
        setRejectFor(null);
        setReason("");
      }
      if (!confirmed) {
        setActionUnconfirmed(true);
      }
      // При потере ответа сверяем очередь: прежнее решение могло сохраниться.
      await load();
    } finally {
      if (activeAction.current === operation) {
        if (isCurrent()) setBusyId(null);
        activeAction.current = null;
      }
    }
  }

  const total = partners.length + coupons.length;
  const readError = state === "unavailable"
    ? appText("Очередь сейчас недоступна. Попробуй ещё раз.", "Сиратты әлегә асып булмай. Ҡабатлап ҡара.")
    : state === "forbidden"
      ? appText("Доступ к очереди ограничен.", "Сиратҡа инеү сикләнгән.")
      : undefined;
  const actionError = actionUnconfirmed
    ? appText("Не удалось подтвердить действие. Проверь очередь перед повтором.",
        "Ғәмәлде раҫлап булманы. Ҡабатлау алдынан сиратты тикшер.")
    : undefined;
  const queueError = [actionError, readError].filter(Boolean).join(" ") || undefined;

  /** Метка автопроверки → слово, понятное человеку. */
  function flagLabel(flag: string): string {
    if (flag === "contact") return appText("телефон или ссылка", "телефон йәки һылтанма");
    if (flag === "abuse") return appText("резкие слова", "ҡаты һүҙҙәр");
    if (flag === "warn") return appText("похоже на развод", "алдау һымаҡ");
    return appText("метка проверки", "тикшереү билдәһе");
  }

  /** Почему купон в очереди — человеческим языком, а не кодом состояния. */
  function reviewReason(c: AdminCoupon): { tone: string; text: string } {
    if (c.review === "held")
      return {
        tone: "red",
        text: appText(`Задержан проверкой (${flagLabel(c.review_flag)}) — людям не виден`, `Тикшереү тотто (${flagLabel(c.review_flag)}) — кешеләргә күренмәй`),
      };
    if (c.reports_count > 0)
      return {
        tone: "warn",
        text: appText(`Жалоб: ${c.reports_count} — люди говорят, что тут что-то не так`, `Зар: ${c.reports_count} — кешеләр ниҙер дөрөҫ түгел ти`),
      };
    return { tone: "green", text: appText("Виден людям, но ты его ещё не смотрел", "Кешеләргә күренә, әммә һин ҡарамағанһың") };
  }

  return (
    <>
      <SubHeader title={appText("Модерация", "Тикшереү")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>
          {appText(
            "Всё, что ещё не смотрел. Сверху — то, что ждёт тебя: задержанное проверкой и то, на что пожаловались. Ниже — уже видное людям, но не проверенное.",
            "Һин ҡарамағандың бөтәһе. Өҫтә — һине көткәне: тикшереү тотҡаны һәм зарланғаны. Аҫта — кешеләргә күренә, әммә тикшерелмәгәне."
          )}
        </AdminIntro>

        {/* Бизнесы одобряются на своём экране — здесь только плашка-счётчик с переходом, как в приложении. */}
        {state === "ready" && partners.length > 0 && (
          <div className="queue-section">
            <strong>
              {appText(`Бизнесы ждут первого одобрения: ${partners.length}`, `Бизнестар беренсе раҫлауҙы көтә: ${partners.length}`)}
            </strong>
            <button type="button" className="btn-ghost queue-section__go" onClick={() => navigate("/admin/partners")}>
              {appText("Открыть список бизнесов", "Бизнестар исемлеген асыу")}
            </button>
          </div>
        )}

        {state === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {state !== "loading" && state !== "ready" &&
          <ListedError message={queueError} onRetry={() => void load()} />}
        {(state === "loading" || state === "ready") && actionError && (
          <p className="dl-hint" role="alert">{actionError}</p>
        )}

        {state === "ready" && total === 0 && (
          <ListedEmpty
            title={appText("Всё проверено", "Бөтәһе тикшерелгән")}
            subtitle={appText("Новые купоны и бизнесы появятся здесь сами.", "Яңы купондар һәм бизнестар бында үҙҙәре күренер.")}
          />
        )}

        {state === "ready" &&
          coupons.map((c, i) => {
            const key = `c${c.id}`;
            const why = reviewReason(c);
            return (
              <article key={key} className="acard" aria-busy={busyId === key}
                style={{ animationDelay: `calc(var(--cascade-in) * ${Math.min(i, 6)})` }}>
                <span className={`atag atag--${why.tone} atag--wrap`}>{why.text}</span>
                <strong className="acard__title">{c.title}</strong>
                {c.discount_text && <span className="atext atext--green acard__caption">{c.discount_text}</span>}
                {c.description && <span className="acard__sub">{c.description}</span>}
                {/* Название бизнеса и город — данные, а не надпись: переводить нечего. */}
                <span className="acard__sub">{c.partner_name} · {c.city}</span>

                {rejectFor === key ? (
                  /* Снятие купона: причину обязательно — её увидит владелец бизнеса и сможет поправить. */
                  <div className="settings-confirm settings-confirm--card">
                    <strong>{appText("Снять купон", "Купонды алыу")}</strong>
                    <span>
                      {appText(
                        "Напиши причину — её увидит владелец бизнеса и сможет поправить текст.",
                        "Сәбәбен яҙ — уны бизнес хужаһы күрер һәм текстты төҙәтә алыр."
                      )}
                    </span>
                    <label className="field">
                      <input
                        className="field__input"
                        value={reason}
                        onChange={(e) => setReason(e.target.value.slice(0, 500))}
                        disabled={busyId !== null}
                        placeholder={appText("Например: скидки на деле нет", "Мәҫәлән: ташлама ысынында юҡ")}
                        autoFocus
                      />
                    </label>
                    <div className="settings-confirm__row">
                      <button
                        type="button"
                        className="btn-ghost settings-confirm__muted"
                        disabled={busyId !== null}
                        onClick={() => {
                          setRejectFor(null);
                          setReason("");
                        }}
                      >
                        {appText("Отмена", "Кире ҡағыу")}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost settings-confirm__danger"
                        onClick={() => act(c.id, "blocked", () => blockCoupon(c.id, reason.trim()))}
                        disabled={busyId !== null || !reason.trim()}
                      >
                        {appText("Снять", "Алыу")}
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="acard__actions">
                    <button type="button" className="abtn abtn--tiny" onClick={() => act(c.id, "approved", () => approveCoupon(c.id))} disabled={busyId !== null}>
                      {appText("Всё в порядке", "Бөтәһе яҡшы")}
                    </button>
                    <button
                      type="button"
                      className="abtn abtn--tiny abtn--outline abtn--red"
                      onClick={() => {
                        setRejectFor(key);
                        setReason("");
                      }}
                      disabled={busyId !== null}
                    >
                      {appText("Снять", "Алыу")}
                    </button>
                  </div>
                )}
              </article>
            );
          })}
      </div>
    </>
  );
}
