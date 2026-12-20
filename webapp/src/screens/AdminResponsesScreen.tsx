// ================================================================
//  Принять отклик за юзера → /admin/responses (RequireAdmin).
//  Админ вводит номер заявки → видит отклики водителей
//  (GET /requests/{id}/responses, админ видит любые) → принимает один
//  ЗА пользователя (POST /responses/{id}/accept) — создаётся поездка+бронь.
// ================================================================
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { adminRequestResponses, adminAcceptResponse, type AdminResponseOwner } from "../api/admin";
import { isResponseBookingId, type ResponseItem } from "../api/requests";
import { SubHeader } from "./ConsentsScreen";
import { AdminIntro, ListedEmpty, ListedLoading, SmallAvatar } from "../components/adminUi";
import { priceLabel } from "../utils/format";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type State = "idle" | "loading" | "error" | "ready";

const pendingByRequest = new Map<string, number | null>();

function pendingKey(userId: number, requestId: number) {
  return `yuldash.admin-pending-response:${userId}:${requestId}`;
}

function readPending(key: string): number | null {
  if (pendingByRequest.has(key)) return pendingByRequest.get(key) ?? null;
  try {
    const id = Number(sessionStorage.getItem(key));
    return Number.isSafeInteger(id) && id > 0 ? id : null;
  } catch {
    return null;
  }
}

function writePending(key: string, responseId: number | null) {
  // Вкладка держит замок до сверки, даже если хранилище недоступно.
  pendingByRequest.set(key, responseId);
  try {
    if (responseId === null) {
      sessionStorage.removeItem(key);
      pendingByRequest.delete(key);
    } else {
      sessionStorage.setItem(key, String(responseId));
    }
  } catch { /* При переходе между экранами работает память этой вкладки. */ }
}

export default function AdminResponsesScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminResponsesForSession key={generation} generation={generation} />;
}

function AdminResponsesForSession({ generation }: { generation: string }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const signInAgain = appText("Нужно войти заново.", "Яңынан инергә кәрәк.");
  const navigate = useNavigate();
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  const [reqId, setReqId] = useState("");
  const [state, setState] = useState<State>("idle");
  const [error, setError] = useState<string | null>(null);
  const [items, setItems] = useState<ResponseItem[]>([]);
  const [loadedId, setLoadedId] = useState<number | null>(null);
  const [loadedBy, setLoadedBy] = useState<AbortController | null>(null);

  const [acceptingId, setAcceptingId] = useState<number | null>(null);
  const [pendingId, setPendingId] = useState<number | null>(null);
  const [accepted, setAccepted] = useState<{ bookingId: number | null; fromPost: boolean } | null>(null);

  function begin() {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    return controller;
  }

  function current(owner: AdminResponseOwner, controller: AbortController) {
    return active.current === controller && !controller.signal.aborted && isAccountSession(owner);
  }

  async function load(id = Number(reqId.trim()), actionError: string | null = null) {
    const owner = getAccountSession();
    if (!owner || owner.generation !== generation || !Number.isSafeInteger(id) || id <= 0) return;
    const controller = begin();
    const key = pendingKey(owner.userId, id);
    const pendingResponseId = readPending(key);
    setState("loading");
    setError(actionError);
    setLoadedId(id);
    setAcceptingId(null);
    setAccepted(null);
    setPendingId(pendingResponseId);
    try {
      const list = await adminRequestResponses(id, owner, controller.signal, pendingResponseId !== null);
      if (!current(owner, controller)) return;
      const confirmed = pendingResponseId === null ? undefined : list.find((item) =>
        item.request_id === id && item.id === pendingResponseId && item.status === "accepted",
      );
      if (confirmed) {
        writePending(key, null);
        setPendingId(null);
        setAccepted({ bookingId: isResponseBookingId(confirmed.accepted_booking_id) ? confirmed.accepted_booking_id : null, fromPost: false });
      }
      setItems(list);
      setLoadedBy(controller);
      setState("ready");
    } catch (e) {
      if (!current(owner, controller)) return;
      const loadError = e instanceof ApiError && e.status === 401
        ? signInAgain
        : e instanceof ApiError && e.status === 404
        ? appText("Заявка не найдена.", "Заявка табылманы.") // DRAFT
        : e instanceof ApiError && e.message
        ? e.message
        : appText("Не получилось загрузить отклики.", "Яуаптарҙы йөкләп булманы."); // DRAFT
      setError(actionError ? actionError + " " + loadError : loadError);
      setState("error");
    }
  }

  async function accept(item: ResponseItem) {
    const owner = getAccountSession();
    if (!owner || owner.generation !== generation || !loadedBy || !current(owner, loadedBy) ||
        loadedId === null || (item.request_id !== undefined && item.request_id !== loadedId) ||
        item.status !== "offered" || alreadyAccepted) return;
    const key = pendingKey(owner.userId, loadedId);
    if (readPending(key) !== null) return;
    const offerVersion = item.offer_version;
    if (typeof offerVersion !== "string" || !/^[0-9a-f]{32}$/.test(offerVersion)) {
      setError(appText("Обнови отклики и проверь условия.", "Яуаптарҙы яңырт та шарттарҙы тикшер.")); // DRAFT
      return;
    }
    const controller = begin();
    writePending(key, item.id);
    setPendingId(item.id);
    setAcceptingId(item.id);
    setError(null);
    try {
      const result = await adminAcceptResponse(item.id, offerVersion, owner, controller.signal);
      if (!current(owner, controller)) return;
      writePending(key, null);
      setPendingId(null);
      setAccepted({ bookingId: result.booking_id, fromPost: true });
      setItems((list) => list.map((row) => row.id === item.id ? { ...row, status: "accepted" } : row));
    } catch (e) {
      if (!current(owner, controller)) return;
      if (e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 408) {
        writePending(key, null);
        setPendingId(null);
        const reason = e.message || appText("Не получилось принять отклик.", "Яуапты ҡабул итеп булманы."); // DRAFT
        if (e.status === 409) {
          await load(loadedId, reason);
        } else if (e.status === 401) {
          setState("error");
          setError(signInAgain);
        } else {
          setLoadedBy(controller);
          setError(reason);
        }
      } else {
        await load(loadedId);
      }
    } finally {
      if (current(owner, controller)) setAcceptingId(null);
    }
  }

  const alreadyAccepted = items.some((it) => it.status === "accepted");

  return (
    <>
      <SubHeader title={appText("Отклики по заявке", "Заявка буйынса яуаптар")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>
          {appText(
            "Из Telegram-уведомления возьми № заявки. Открой отклики и прими за пользователя после звонка.",
            "Telegram хәбәренән заявка № ал. Шылтыратҡас яуаптарҙы ас, ҡулланыусы өсөн ҡабул ит."
          )}
        </AdminIntro>

        {/* Поле № заявки и «Открыть» в один ряд, как в приложении. */}
        <div className="alookup">
          <label className="field">
            <span className="field__label">{appText("№ заявки", "Заявка №")}</span>
            <input
              className="field__input"
              type="number"
              inputMode="numeric"
              value={reqId}
              onChange={(e) => setReqId(e.target.value.replace(/\D/g, "").slice(0, 8))}
              onKeyDown={(e) => e.key === "Enter" && load()}
              placeholder="123"
            />
          </label>
          <button type="button" className="abtn" onClick={() => load()} disabled={!reqId.trim() || state === "loading"}>
            {state === "loading" ? appText("…", "…") : appText("Открыть", "Асыу")}
          </button>
        </div>

        {error && <div className="auth__error">{error}</div>}

        {state === "loading" && <ListedLoading />}

        {pendingId !== null && acceptingId === null && (
          <div role="status">
            <p className="dl-hint">
              {appText("Приём отклика пока не подтверждён.", "Яуаптың ҡабул ителеүе әлегә раҫланмаған.")}
            </p>
            {loadedId !== null && (
              <button type="button" className="abtn" disabled={state === "loading"} onClick={() => load(loadedId)}>
                {appText("Проверить статус", "Торошон тикшер")}
              </button>
            )}
          </div>
        )}

        {accepted && (
          <p className="dl-hint" role="status">
            {accepted.fromPost
              ? appText(
                `Поездка создана (бронь #${accepted.bookingId}). Перезвони пассажиру и водителю.`,
                `Сәфәр булдырылды (бронь #${accepted.bookingId}). Пассажирға һәм йөрөтөүсегә шылтырат.`
              )
              : accepted.bookingId === null
              ? appText("Отклик принят.", "Яуап ҡабул ителде.")
              : appText(`Отклик принят (бронь #${accepted.bookingId}).`, `Яуап ҡабул ителде (бронь #${accepted.bookingId}).`)}
          </p>
        )}

        {state === "ready" && items.length === 0 && (
          <ListedEmpty
            title={appText("Откликов нет или заявка не найдена", "Яуап юҡ йәки заявка табылманы")}
            subtitle={appText(
              `На заявку #${loadedId} водители ещё не откликнулись.`,
              `#${loadedId} заявкаға йөрөтөүселәр әле яуап бирмәне.`
            )}
          />
        )}

        {state === "ready" &&
          items.map((it) => {
            const isAccepted = it.status === "accepted";
            return (
              <article key={it.id} className="acard">
                <div className="acard__row">
                  <SmallAvatar src={it.driver_avatar} name={it.driver_name} size={42} />
                  <strong className="acard__title">{it.driver_name}</strong>
                  {it.driver_rating != null && <span className="acard__sub">★ {it.driver_rating}</span>}
                  <span className="acard__spacer" />
                  {(it.current_price || it.price) > 0 && <b className="acard__amount acard__amount--green">{priceLabel(it.current_price || it.price, ru)}</b>}
                </div>
                {it.comment && <span className="acard__sub">{it.comment}</span>}
                {isAccepted ? (
                  <span className="atext atext--green">{appText("Принято", "Ҡабул ителде")}</span>
                ) : (
                  <button
                    type="button"
                    className="abtn"
                    onClick={() => accept(it)}
                    disabled={pendingId !== null || it.status !== "offered" || alreadyAccepted}
                  >
                    {acceptingId === it.id
                      ? appText("Принимаем…", "Ҡабул итәбеҙ…")
                      : appText("Принять за пользователя", "Ҡулланыусы өсөн ҡабул итеү")}
                  </button>
                )}
              </article>
            );
          })}
      </div>
    </>
  );
}
