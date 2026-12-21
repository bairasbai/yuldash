import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { getSessionGeneration } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { cancelRequest, fetchMatchRides, fetchMyRequests, type PartialFeed, type RideRequestRow } from "../api/requests";
import type { Ride } from "../api/rides";
import { useLang } from "../i18n/lang";
import { IconCalendar, IconChat, IconChevron, IconPencil, IconProfile, IconRequest, IconTrash, IconWallet } from "../components/Icons";
import RideCard from "../components/RideCard";
import RideSheet from "../components/RideSheet";
import ScreenHeader from "../components/ScreenHeader";
import { ErrorState, LoadingList } from "../components/States";
import { useSheetExit } from "../components/useSheetExit";
import { formatWhen, pluralRu } from "../utils/format";
import PartialFeedNotice from "../components/PartialFeedNotice";

type ViewState = "loading" | "error" | "ready";

type ReadView = { state: ViewState };
type RequestReadScope = {
  generation: string;
  controller: AbortController | null;
  view: ReadView | null;
};

function useRequestRead<T>(read: (signal: AbortSignal) => Promise<T>, accept: (data: T) => void) {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const scopeRef = useRef<RequestReadScope | null>(null);
  const [view, setView] = useState<ReadView>({ state: "loading" });

  const load = useCallback(async (scope: RequestReadScope) => {
    if (scopeRef.current !== scope || scope.generation !== getSessionGeneration()) return;
    scope.controller?.abort();
    const controller = new AbortController();
    scope.controller = controller;

    const current = () => scopeRef.current === scope && scope.controller === controller
      && !controller.signal.aborted && scope.generation === getSessionGeneration();
    const publish = (state: ViewState) => {
      const next = { state };
      scope.view = next;
      setView(next);
    };

    publish("loading");
    try {
      const result = await read(controller.signal);
      if (!current()) return;
      accept(result);
      publish("ready");
    } catch {
      if (current()) publish("error");
    } finally {
      if (scope.controller === controller) scope.controller = null;
    }
  }, [accept, read]);

  useLayoutEffect(() => {
    const scope: RequestReadScope = { generation, controller: null, view: null };
    scopeRef.current = scope;
    void load(scope);
    return () => {
      if (scopeRef.current === scope) scopeRef.current = null;
      scope.controller?.abort();
    };
  }, [generation, load]);

  function retry() {
    const scope = scopeRef.current;
    if (scope?.view === view && view.state !== "loading" && scope.generation === getSessionGeneration()) {
      void load(scope);
    }
  }

  return { state: view.state, retry };
}

const STATUS: Record<string, [string, string, string]> = {
  // В Android пилюля статуса всегда мятная (RequestSummaryCard: Surface(CanonMint)).
  active: ["Активна", "Әүҙем", "badge--mint"],
  matched: ["Водитель найден", "Йөрөтөүсе табылды", "badge--mint"],
  cancelled: ["Отменена", "Кире алынды", "badge--mint"],
};

/** Автоподбор поездок под заявку: те же состояния и открытие карточки, что в Android. */
function MatchingRidesSection({ requestId }: { requestId: number }) {
  const { appText } = useLang();
  const [rides, setRides] = useState<Ride[]>([]);
  const [partial, setPartial] = useState(false);
  const [openedRide, setOpenedRide] = useState<Ride | null>(null);

  const read = useCallback((signal: AbortSignal) => fetchMatchRides(requestId, signal), [requestId]);
  const accept = useCallback((rows: PartialFeed<Ride>) => {
    if (!Array.isArray(rows?.items) || typeof rows.partial !== "boolean") throw new Error("Invalid matching rides");
    setRides(rows.items);
    setPartial(rows.partial);
  }, []);
  const { state, retry } = useRequestRead(read, accept);

  return (
    <section className="my-request-matches" aria-label={appText("Подходящие поездки", "Тап килгән сәфәрҙәр")}>
      <h3>{appText("Подходящие поездки", "Тап килгән сәфәрҙәр")}</h3>
      {state === "loading" && (
        <div className="my-request-matches__status" role="status">
          <span className="mini-spinner" aria-hidden />
          {appText("Ищем совпадения…", "Тап килгәндәрҙе эҙләйбеҙ…")}
        </div>
      )}
      {state === "error" && (
        <div className="my-request-matches__status" role="alert">
          <span>{appText("Не удалось загрузить.", "Йөкләп булманы.")}</span>
          <button type="button" className="my-request-matches__retry" onClick={retry}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}
      {state === "ready" && rides.length === 0 && !partial && (
        <p className="my-request-matches__empty">
          {appText(
            "Пока нет совпадений — как появятся, покажем.",
            "Әлегә тап килгәне юҡ — булыу менән күрһәтербеҙ."
          )}
        </p>
      )}
      {state === "ready" && rides.length > 0 && (
        <div className="my-request-matches__list">
          {rides.map((ride, index) => (
            <button
              key={ride.id}
              type="button"
              className="ride-card-btn"
              onClick={() => setOpenedRide(ride)}
            >
              <RideCard ride={ride} index={index} />
            </button>
          ))}
        </div>
      )}
      {state === "ready" && partial && (
        <>
          <PartialFeedNotice empty={rides.length === 0} />
          <button type="button" className="my-request-matches__retry" onClick={retry}>
            {appText("Повторить поиск", "Эҙләүҙе ҡабатлау")}
          </button>
        </>
      )}
      {openedRide && <RideSheet ride={openedRide} onClose={() => setOpenedRide(null)} />}
    </section>
  );
}

/** Главная вкладка «Заявка»: список, отклики, правка и отмена — как MyRequestsScreen Android. */
export default function MyRequestsScreen() {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const [requests, setRequests] = useState<RideRequestRow[]>([]);
  const [cancelTarget, setCancelTarget] = useState<RideRequestRow | null>(null);
  const returnFocusRef = useRef<{ trigger: HTMLButtonElement; fallback: HTMLButtonElement | null } | null>(null);

  const accept = useCallback((rows: RideRequestRow[]) => {
    if (!Array.isArray(rows)) throw new Error("Invalid request list");
    setRequests(rows);
  }, []);
  const { state, retry } = useRequestRead(fetchMyRequests, accept);

  useEffect(() => {
    if (cancelTarget || !returnFocusRef.current) return;
    const { trigger, fallback } = returnFocusRef.current;
    returnFocusRef.current = null;
    // После отмены прежняя кнопка исчезает. Фокус остаётся на действиях этой заявки.
    if (trigger.isConnected) trigger.focus();
    else if (fallback?.isConnected) fallback.focus();
  }, [cancelTarget]);

  return (
    <>
      <ScreenHeader title={appText("Мои заявки", "Минең заявкалар")} />

      {state === "loading" && <LoadingList count={3} />}
      {state === "error" && (
        <ErrorState
          title={appText("Не удалось загрузить заявки", "Заявкаларҙы йөкләп булманы")}
          onRetry={retry}
        />
      )}

      {state === "ready" && requests.length === 0 && (
        <div className="state request-empty">
          <div className="state__icon"><IconRequest size={34} /></div>
          <h2>{appText("Заявок пока нет", "Әлегә заявкалар юҡ")}</h2>
          <p>{appText("Создай заявку — водители увидят её и откликнутся.", "Заявка булдыр — йөрөтөүселәр уны күреп яуап бирер.")}</p>
          <button type="button" className="btn-primary" onClick={() => navigate("/request")}>
            {appText("Создать заявку", "Заявка булдырыу")}
          </button>
        </div>
      )}

      {state === "ready" && requests.length > 0 && (
        <div className="my-requests-list">
          {requests.map((request, index) => {
            const status = STATUS[request.status] ?? [request.status, request.status, "badge--muted"];
            const active = request.status === "active";
            return (
              <article
                key={request.id}
                className="my-request-card"
                style={{ animationDelay: `${Math.min(index, 8) * 40}ms` }}
              >
                <div className="my-request-card__head">
                  <span className="my-request-card__icon" aria-hidden><IconRequest size={24} /></span>
                  <div className="my-request-card__main">
                    <div className="my-request-card__title-row">
                      <h3 className="my-request-card__route">{request.from_city} → {request.to_city}</h3>
                      <span className={`badge ${status[2]}`}>{appText(status[0], status[1])}</span>
                    </div>
                    <span className="my-request-card__meta"><IconCalendar size={16} /> {formatWhen(request.desired_at, ru)}</span>
                    {request.comment && <span className="my-request-card__meta"><IconRequest size={16} /> {request.comment}</span>}
                    <span className="my-request-card__meta">
                      <IconWallet size={16} />{" "}
                      {request.max_price
                        ? appText(`${request.max_price} ₽ предлагаю`, `${request.max_price} ₽ тәҡдим итәм`)
                        : appText("цена договорная", "хаҡ килешеү буйынса")}
                    </span>
                    <span className="my-request-card__meta">
                      <IconProfile size={16} /> {appText(`${request.seats} ${pluralRu(request.seats, "место", "места", "мест")}`, `${request.seats} урын`)}
                    </span>
                  </div>
                </div>
                <div className="my-request-card__actions">
                  <button type="button" className="btn-soft my-request-card__responses" onClick={() => navigate(`/requests/${request.id}/responses`)}>
                    <IconChat size={20} />
                    <span>{appText("Посмотреть отклики", "Яуаптарҙы ҡарау")}</span>
                    <IconChevron size={20} />
                  </button>
                  {active && (
                    <div className="icon-row">
                      <button
                        type="button"
                        className="btn-ghost icon-label-btn"
                        onClick={() => navigate(`/requests/${request.id}/edit`)}
                      >
                        <IconPencil size={18} /> {appText("Редактировать", "Үҙгәртеү")}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost icon-label-btn danger-text"
                        onClick={(event) => {
                          const trigger = event.currentTarget;
                          const fallback = trigger.closest(".my-request-card__actions")
                            ?.querySelector<HTMLButtonElement>(".my-request-card__responses") ?? null;
                          returnFocusRef.current = { trigger, fallback };
                          setCancelTarget(request);
                        }}
                      >
                        <IconTrash size={18} /> {appText("Отменить заявку", "Заявканы кире алыу")}
                      </button>
                    </div>
                  )}
                </div>
                <MatchingRidesSection requestId={request.id} />
              </article>
            );
          })}
          <button type="button" className="btn-primary my-requests-create" onClick={() => navigate("/request")}>
            <IconRequest size={20} /> {appText("Создать новую", "Яңыһын булдырыу")}
          </button>
        </div>
      )}

      {cancelTarget && (
        <CancelRequestSheet
          request={cancelTarget}
          onCancelled={(updated) => setRequests((rows) => rows.map((row) => (row.id === updated.id ? updated : row)))}
          onClose={() => setCancelTarget(null)}
        />
      )}
    </>
  );
}

/**
 * Нижняя шторка «Отменить заявку?». «Оставить», Esc, тап по затемнению и успешная отмена уводят её
 * вниз (useSheetExit); `onClose` убирает шторку со страницы, когда она ушла. Пока отмена идёт на
 * сервер, шторку не закрыть; во время ухода кнопки заперты — отмена из уходящей шторки не уходит.
 */
export function CancelRequestSheet({
  request,
  onCancelled,
  onClose,
}: {
  request: RideRequestRow;
  /** Сервер отменил заявку — обнови список. */
  onCancelled: (updated: RideRequestRow) => void;
  /** Шторка уже уехала — убери её со страницы. */
  onClose: () => void;
}) {
  const { appText } = useLang();
  const [cancelling, setCancelling] = useState(false);
  const [cancelError, setCancelError] = useState("");
  const keepRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLElement>(null);
  // Фокус при открытии — на безопасную «Оставить»; Esc и затемнение не закрывают, пока отмена в пути.
  const exit = useSheetExit(onClose, dialogRef, { initialFocus: keepRef, canClose: () => !cancelling });

  function closeDialog() {
    if (cancelling) return;
    exit.close();
  }

  async function confirmCancel() {
    if (cancelling || exit.leaving) return;
    setCancelling(true);
    setCancelError("");
    try {
      const updated = await cancelRequest(request.id);
      onCancelled(updated);
      // Отменили — шторка уходит, кнопка до конца остаётся «Отменяем…» (cancelling не сбрасываем).
      exit.close();
    } catch {
      setCancelError(appText("Не получилось отменить. Проверь связь и повтори.", "Кире алып булманы. Бәйләнеште тикшереп ҡабатла."));
      setCancelling(false);
    }
  }

  return exit.portal(
    <div className={exit.backdropClass} onClick={closeDialog}>
      <section
        ref={dialogRef}
        className="sheet"
        {...exit.dialogProps}
        aria-labelledby={exit.titleId}
        onClick={(event) => event.stopPropagation()}
        onAnimationEnd={exit.onAnimationEnd}
      >
        <h2 className="sheet__title" id={exit.titleId}>
          {appText("Отменить заявку?", "Заявканы кире алабыҙмы?")}
        </h2>
        <p className="sheet__comment">
          {appText("Водители больше не увидят её. Это действие нельзя отменить.", "Йөрөтөүселәр уны күрмәҫ. Быны кире ҡайтарып булмай.")}
        </p>
        {cancelError && <div className="notice" role="alert">{cancelError}</div>}
        <div className="sheet__actions">
          <button ref={keepRef} type="button" className="btn-ghost" disabled={cancelling || exit.leaving} onClick={closeDialog}>
            {appText("Оставить", "Ҡалдырыу")}
          </button>
          <button type="button" className="btn-danger" disabled={cancelling || exit.leaving} onClick={() => void confirmCancel()}>
            {cancelling ? appText("Отменяем…", "Кире алабыҙ…") : appText("Отменить заявку", "Кире алыу")}
          </button>
        </div>
      </section>
    </div>
  );
}
