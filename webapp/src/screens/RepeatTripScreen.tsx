// ================================================================
//  «Повтор маршрута» — быстрые/недавние маршруты пользователя.
//  Источник: GET /my-routes (из истории броней); фолбэк — недавние
//  точки GET /places/recent. Тап → создаём заявку POST /requests
//  и ведём к откликам. RequireAuth. Все состояния.
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { getFeatures } from "../features";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { fetchMyRoutes } from "../api/discovery";
import { fetchRecentPlaces } from "../api/places";
import { createRequest } from "../api/requests";
import { LoadingList, ErrorState } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconArrow, IconRoute, IconClock } from "../components/Icons";

type Status = "loading" | "error" | "ready";
interface RouteRow {
  from_city: string;
  to_city: string;
  count?: number;
}

interface ScreenScope {
  read: AbortController | null;
  submitting: boolean;
}

export default function RepeatTripScreen() {
  const { status, user } = useAuth();
  if (status !== "authed" || !user) return <LoadingList count={3} />;
  return <AccountRepeatTrip key={user.id} userId={user.id} />;
}

function AccountRepeatTrip({ userId }: { userId: number }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  // Только штатное открытие после проверки профиля может принять новое поколение.
  const [owner] = useState(() => {
    const account = getAccountSession();
    return account?.userId === userId ? account : null;
  });
  const screen = useRef<ScreenScope | null>(null);

  const [status, setStatus] = useState<Status>("loading");
  const [routes, setRoutes] = useState<RouteRow[]>([]);
  const [recentOnly, setRecentOnly] = useState(false);
  const [creating, setCreating] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const ownsScreen = useCallback((scope: ScreenScope) => (
    screen.current === scope && owner !== null && isAccountSession(owner) && getFeatures().rides
  ), [owner]);

  useLayoutEffect(() => {
    if (!owner || generation !== owner.generation || !isAccountSession(owner)) return;
    const scope: ScreenScope = { read: null, submitting: false };
    screen.current = scope;
    return () => {
      screen.current = null;
      scope.read?.abort();
    };
  }, [generation, owner]);

  const load = useCallback(async () => {
    const scope = screen.current;
    if (!scope || !ownsScreen(scope)) return;
    scope.read?.abort();
    const read = new AbortController();
    scope.read = read;
    const current = () => ownsScreen(scope) && scope.read === read && !read.signal.aborted;
    setStatus("loading");
    setError(null);
    try {
      const frequent = await fetchMyRoutes(read.signal).catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 404) return [];
        throw e;
      });
      if (!current()) return;
      if (frequent.length > 0) {
        setRoutes(frequent);
        setRecentOnly(false);
      } else {
        // Пустой список или старый сервер без /my-routes — читаем запасной источник один раз.
        const recent = await fetchRecentPlaces(read.signal).catch((e: unknown) => {
          if (e instanceof ApiError && e.status === 404) return [];
          throw e;
        });
        if (!current()) return;
        setRoutes(recent.filter((r) => r.address).map((r) => ({ from_city: r.address, to_city: "" })));
        setRecentOnly(true);
      }
      setStatus("ready");
    } catch (e) {
      if (current() && !(e instanceof Error && e.name === "AbortError")) setStatus("error");
    }
  }, [ownsScreen]);

  useEffect(() => { void load(); }, [load]);

  function openRequestForm() {
    const scope = screen.current;
    if (scope && !scope.submitting && ownsScreen(scope)) navigate("/request");
  }

  async function repeat(r: RouteRow) {
    const scope = screen.current;
    if (!scope || scope.submitting || !ownsScreen(scope)) return;
    // Недавняя точка без пары городов — ведём в форму заявки.
    if (!r.to_city) {
      navigate("/request");
      return;
    }
    scope.submitting = true;
    setCreating(`${r.from_city}→${r.to_city}`);
    setError(null);
    try {
      const row = await createRequest({
        from_city: r.from_city,
        to_city: r.to_city,
      });
      if (ownsScreen(scope)) navigate(`/requests/${row.id}/responses`);
    } catch (e) {
      if (!ownsScreen(scope)) return;
      scope.submitting = false;
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось создать заявку. Попробуй снова.", "Заявка яһап булманы. Ҡабат ҡара.")
      );
      setCreating(null);
    }
  }

  if (!owner || generation !== owner.generation || !isAccountSession(owner)) return <LoadingList count={3} />;

  return (
    <>
      <SubHeader
        title={appText("Повторить маршрут", "Маршрутты ҡабатлау")}
        subtitle={appText("Поедешь как в прошлый раз — в один тап", "Үткәндәге кеүек — бер баҫыуҙа")}
        onBack={() => navigate(-1)}
      />

      {status === "loading" && <LoadingList count={3} />}
      {status === "error" && <ErrorState onRetry={load} />}

      {status === "ready" &&
        (routes.length === 0 ? (
          <div className="state">
            <div className="state__icon"><IconRoute size={34} /></div>
            <h2>{appText("Пока нет маршрутов", "Әле маршруттар юҡ")}</h2>
            <p>
              {appText(
                "Как только съездишь — маршрут появится здесь для быстрого повтора.",
                "Сәфәр ҡылғас — маршрут тиҙ ҡабатлау өсөн бында күренәсәк."
              )}
            </p>
            <button type="button" className="btn-primary" onClick={openRequestForm}>
              {appText("Создать заявку", "Заявка ҡалдыр")}
            </button>
          </div>
        ) : (
          <div className="list">
            {routes.map((r) => {
              const key = `${r.from_city}→${r.to_city}`;
              return (
                <button
                  key={key}
                  type="button"
                  className="list-row list-row--link"
                  onClick={() => repeat(r)}
                  disabled={creating != null}
                >
                  <span className="list-row__icon">
                    {recentOnly ? <IconClock size={22} /> : <IconRoute size={22} />}
                  </span>
                  <div className="list-row__main">
                    <div className="repeat-route">
                      <span>{r.from_city}</span>
                      {r.to_city && (
                        <>
                          <span className="repeat-route__arrow">
                            <IconArrow size={18} />
                          </span>
                          <span>{r.to_city}</span>
                        </>
                      )}
                    </div>
                    <div className="list-row__sub">
                      {creating === key
                        ? appText("Создаём заявку…", "Заявка яһайбыҙ…")
                        : r.count && r.count > 1
                        ? appText(`Ездил ${r.count} раз`, `${r.count} тапҡыр барҙың`)
                        : appText("Повторить поездку", "Сәфәрҙе ҡабатларға")}
                    </div>
                  </div>
                </button>
              );
            })}
            {error && <div className="auth__error" role="alert">{error}</div>}
          </div>
        ))}
    </>
  );
}
