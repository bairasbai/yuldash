// ================================================================
//  Модерация отзывов → /admin/reviews (RequireAdmin).
//  Две вкладки:
//   • «О поездках» — текстовые отзывы водителей/пассажиров (Rating.text):
//       GET /admin/ratings/pending, POST /admin/ratings/{id}/publish {published}
//   • «О приложении» — отзывы для лендинга (AppReview):
//       GET /admin/reviews/pending, POST /admin/reviews/{id}/publish {published}
//  Опубликовать = одобрить к показу. Двуязычно, все состояния, тач-цели ≥48px.
// ================================================================
import { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration, getToken } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchPendingRatings,
  publishRating,
  excludeRating,
  fetchPendingAppReviews,
  publishAppReview,
  type PendingRating,
  type PendingAppReview,
} from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton, ErrorState, EmptyStateCard } from "../components/States";
import { formatWhen } from "../utils/format";
import { IconCheck, IconInfo, IconShield, IconStar, IconWarn } from "../components/Icons";
import { YuStar } from "../components/BrandIcons";

type Tab = "rides" | "app";
type QueueScope = { kind: Tab; controller: AbortController | null };
type QueueRead = { scope: QueueScope; controller: AbortController };
type QueueRows = { kind: "rides"; rows: PendingRating[] } | { kind: "app"; rows: PendingAppReview[] };
type QueueView = QueueRead & ({ phase: "loading" | "error" } | { phase: "ready"; results: QueueRows });
type ReviewAction = { id: number; phase: "pending" } | { id: number; phase: "error"; msg?: string };

/** Пять звёзд (RatingStars): закрашенные — CanonStar, пустые — muted, чтобы оценка читалась сразу. */
function RatingStars({ n, size = 20 }: { n: number; size?: number }) {
  const { appText } = useLang();
  const c = Math.max(0, Math.min(5, n));
  return (
    <span className="rstars" aria-label={appText(`${c} из 5`, `5-тән ${c}`)}>
      {Array.from({ length: 5 }).map((_, k) => (
        <span key={k} className={k < c ? "rstars__on" : "rstars__off"}>
          <IconStar size={size} />
        </span>
      ))}
    </span>
  );
}

/** Звёзды отзыва о приложении: только закрашенные, золотые 16 (AdminReviewsContent). */
function GoldStars({ n }: { n: number }) {
  const { appText } = useLang();
  const c = Math.max(0, Math.min(5, n));
  return (
    <span className="rstars rstars--gold" aria-label={appText(`${c} из 5`, `5-тән ${c}`)}>
      {Array.from({ length: c }).map((_, k) => (
        <YuStar key={k} size={16} className="amenity-ic" />
      ))}
    </span>
  );
}

export default function AdminReviewsScreen({ initialTab = "rides" }: { initialTab?: Tab }) {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminReviewQueues key={generation} tab={initialTab} generation={generation} />;
}

function AdminReviewQueues({ tab, generation }: { tab: Tab; generation: string }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();

  const [view, setView] = useState<QueueView | null>(null);
  const [actions, setActions] = useState<Partial<Record<Tab, ReviewAction>>>({});
  const activeScope = useRef<QueueScope | null>(null);
  const pending = useRef<Partial<Record<Tab, number>>>({});
  const excludedRatings = useRef(new Set<number>());

  const ownsScope = useCallback((scope: QueueScope) => (
    activeScope.current === scope && generation === getSessionGeneration() && Boolean(getToken())
  ), [generation]);
  const ownsRead = useCallback((read: QueueRead) => (
    ownsScope(read.scope) && read.scope.controller === read.controller && !read.controller.signal.aborted
  ), [ownsScope]);

  const readQueue = useCallback(async (scope: QueueScope) => {
    if (!ownsScope(scope)) return;
    scope.controller?.abort();
    const controller = new AbortController();
    scope.controller = controller;
    const read = { scope, controller };
    const { signal } = controller;
    setView({ ...read, phase: "loading" });
    try {
      const results: QueueRows = scope.kind === "rides"
        ? { kind: "rides", rows: (await fetchPendingRatings(signal)).filter(r => !excludedRatings.current.has(r.id)) }
        : { kind: "app", rows: await fetchPendingAppReviews(signal) };
      if (ownsRead(read)) setView({ ...read, phase: "ready", results });
    } catch (error) {
      if (ownsRead(read) && (error as Error | null)?.name !== "AbortError") setView({ ...read, phase: "error" });
    }
  }, [ownsRead, ownsScope]);

  useLayoutEffect(() => {
    const scope: QueueScope = { kind: tab, controller: null };
    activeScope.current = scope;
    void readQueue(scope);
    return () => {
      activeScope.current = null;
      scope.controller?.abort();
    };
  }, [readQueue, tab]);

  function retry() {
    if (view?.phase === "error" && ownsRead(view)) void readQueue(view.scope);
  }

  async function moderate(id: number, command: "publish" | "shield") {
    if (view?.phase !== "ready" || !ownsRead(view) || pending.current[tab] !== undefined) return;
    const kind = view.scope.kind;
    if (command === "shield" && kind !== "rides") return;
    pending.current[kind] = id;
    const setAction = (action: ReviewAction | undefined) => setActions(prev => ({ ...prev, [kind]: action }));
    const currentScope = () => {
      const scope = activeScope.current;
      return scope && ownsScope(scope) ? scope : null;
    };
    setAction({ id, phase: "pending" });
    try {
      if (command === "shield") {
        const result: unknown = await excludeRating(id, true);
        if (!result || typeof result !== "object" || !("id" in result) || result.id !== id ||
            !("excluded" in result) || result.excluded !== true) {
          throw new Error("Unexpected rating exclusion response");
        }
      } else if (kind === "app") {
        await publishAppReview(id, true);
      } else {
        await publishRating(id, true);
      }

      const scope = currentScope();
      if (!scope) return;
      setAction(undefined);
      if (command === "shield") {
        // Снятая оценка может остаться в серверной очереди текстов.
        excludedRatings.current.add(id);
        setView(prev => prev?.phase === "ready" && prev.results.kind === "rides"
          ? { ...prev, results: { kind: "rides", rows: prev.results.rows.filter(row => row.id !== id) } }
          : prev);
      } else if (scope.kind === kind) {
        void readQueue(scope);
      }
    } catch (error) {
      if (currentScope()) {
        setAction({ id, phase: "error", msg: error instanceof ApiError ? error.message : undefined });
      }
    } finally {
      delete pending.current[kind];
    }
  }

  const currentView = view?.scope.kind === tab ? view : null;
  const state = currentView?.phase ?? "loading";
  const results = currentView?.phase === "ready" ? currentView.results : null;
  const rides = results?.kind === "rides" ? results.rows : [];
  const apps = results?.kind === "app" ? results.rows : [];
  const action = actions[tab];
  const busyId = action?.phase === "pending" ? action.id : null;
  const rowError = action?.phase === "error" ? action : null;
  const errorText = rowError?.msg || appText("Не получилось. Попробуй ещё раз.", "Булманы. Ҡабат ҡара."); // DRAFT

  // ---- /admin/reviews — отзывы о приложении (AdminReviewsScreen.kt) ----
  if (tab === "app") {
    return (
      <>
        <SubHeader title={appText("Модерация отзывов", "Фекерҙәрҙе модерациялау")} onBack={() => navigate(-1)} />
        <div className="alist">
          {state === "loading" && (
            <>
              <RideCardSkeleton />
              <RideCardSkeleton />
            </>
          )}
          {state === "error" && <ErrorState onRetry={retry} />}
          {state === "ready" && apps.length === 0 && (
            <EmptyStateCard
              icon={<IconCheck size={48} />}
              title={appText("Новых отзывов нет", "Яңы фекерҙәр юҡ")}
              text={appText("Всё разобрано", "Барыһы ла ҡаралған")}
            />
          )}
          {state === "ready" &&
            apps.map((r) => (
              <article key={r.id} className="areview">
                <GoldStars n={r.stars} />
                <p className="areview__quote">«{r.text}»</p>
                <span className="areview__who">
                  {[r.name, r.city].filter(Boolean).join(", ") || appText("Аноним", "Аноним")}
                </span>
                {rowError?.id === r.id && <div className="auth__error">{errorText}</div>}
                <button type="button" className="areview__ok" onClick={() => void moderate(r.id, "publish")} disabled={busyId !== null}>
                  {busyId === r.id ? appText("…", "…") : appText("Одобрить для сайта", "Сайт өсөн раҫларға")}
                </button>
              </article>
            ))}
        </div>
      </>
    );
  }

  // ---- /admin/ratings — текстовые отзывы о поездках (AdminRatingsScreen.kt) ----
  return (
    <>
      <SubHeader title={appText("Отзывы на модерации", "Модерациялағы фекерҙәр")} onBack={() => navigate(-1)} />
      <div className="alist">
        {/* Правила модерации — один раз вверху, а не абзацем на каждой карточке. */}
        <div className="rules-note">
          <span className="rules-note__icon" aria-hidden><IconInfo size={20} /></span>
          <span className="rules-note__text">
            <strong>
              {rides.length > 0
                ? appText(`На модерации: ${rides.length}`, `Модерацияла: ${rides.length}`)
                : appText("Как работает модерация", "Модерация нисек эшләй")}
            </strong>
            <span>
              {appText(
                "Звёзды учитываются сразу, текст появляется в профиле только после твоего одобрения. Не одобряешь — просто пропусти: текст останется скрытым.",
                "Йондоҙҙар шунда уҡ иҫәпләнә, текст профилдә тик һин раҫлағас күренә. Раҫламайһыңмы — үтеп кит: текст йәшерен ҡала."
              )}
            </span>
          </span>
        </div>

        {state === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {state === "error" && <ErrorState onRetry={retry} />}
        {state === "ready" && rides.length === 0 && (
          <EmptyStateCard
            icon={<IconCheck size={36} />}
            title={appText("Всё разобрано", "Бөтәһе лә ҡаралған")}
            text={appText("Новых отзывов на модерации нет.", "Модерацияла яңы фекерҙәр юҡ.")}
          />
        )}

        {state === "ready" &&
          rides.map((r, i) => {
            const stars = Math.max(0, Math.min(5, r.stars));
            const angry = stars >= 1 && stars <= 2; // жалоба: смотреть внимательнее
            return (
              <article key={r.id} className="rating-card" style={{ animationDelay: `calc(var(--cascade-in) * ${Math.min(i, 6)})` }}>
                <div className="rating-card__head">
                  <span className={"rating-card__mood" + (angry ? " is-angry" : "")} aria-label={appText(`Оценка ${stars} из 5`, `Баһа: ${stars}, 5-тән`)}>
                    {angry ? <IconWarn size={20} /> : <IconStar size={20} />}
                  </span>
                  <span className="rating-card__meta">
                    <RatingStars n={stars} />
                    {/* Кто → о ком: без этого решение «публиковать» принималось вслепую. */}
                    <strong>{r.ratee ? appText(`${r.author} → о ${r.ratee}`, `${r.author} → ${r.ratee} тураһында`) : r.author}</strong>
                    <small>{formatWhen(r.created_at, ru)}</small>
                  </span>
                </div>
                {/* Сам отзыв — то единственное, ради чего открыли карточку. */}
                <p className="rating-card__text">{r.text || appText("Текста нет — только звёзды.", "Текст юҡ — тик йондоҙҙар.")}</p>
                {rowError?.id === r.id && <div className="auth__error">{errorText}</div>}
                <button type="button" className="btn-primary rating-card__publish" onClick={() => void moderate(r.id, "publish")} disabled={busyId !== null}>
                  {busyId === r.id ? appText("…", "…") : <><IconCheck size={20} /> {appText("Опубликовать в профиле", "Профилдә баҫтырыу")}</>}
                </button>
                {/* Кнопки «скрыть» нет намеренно: неодобренный текст и так не виден никому. */}
                <button type="button" className="rating-card__shield" onClick={() => void moderate(r.id, "shield")} disabled={busyId !== null}>
                  <IconShield size={16} /> {appText("Оценка мстительная — снять из рейтинга", "Баһа үс алыу өсөн — рейтингтан алыу")}
                </button>
              </article>
            );
          })}
      </div>
    </>
  );
}
