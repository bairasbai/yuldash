import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { fetchMyBookings, type MyBooking } from "../api/bookings";
import { fetchDriverRides } from "../api/driver";
import { useAuth } from "../auth/AuthProvider";
import ScreenHeader from "../components/ScreenHeader";
import MyTripCard, { bookingStatusAllowsActiveTrip } from "../components/MyTripCard";
import { LoadingList } from "../components/States";
import PartnerAdCard, { usePartnerAds } from "../components/PartnerAd";
import { IconCar, IconRoute, IconShield, IconSignal } from "../components/Icons";
import { BookingCommandRecovery } from "../components/BookingCommandRecovery";
import PassengerCancellation from "../components/PassengerCancellation";
import { useRefreshOwnBookings } from "../booking/OwnBookingsProvider";
import { repeatRequestRoute } from "../utils/repeatRequestRoute";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type Segment = "active" | "history" | "all";
type ViewState = "loading" | "error" | "ready";

const ACTIVE = new Set(["pending", "confirmed", "onboard"]);
const HISTORY = new Set(["done", "cancelled"]);

type ReadScope = { authStatus: ReturnType<typeof useAuth>["status"]; generation: string; userId: number | null };
type BookingRead = { scope: ReadScope; state: ViewState; rows: MyBooking[] };

function repeatPlace(stop: string | null | undefined, city: string, hasStops: boolean | undefined): string {
  if (stop === "" || (stop == null && hasStops === false)) return typeof city === "string" ? city.trim() : "";
  return typeof stop === "string" ? stop.trim() : "";
}

/**
 * Вкладка «Поездки» — зеркало Android RidesScreen («Мои поездки»).
 *
 * Здесь только БРОНИ — то, куда человек едет сам. Опубликованные им маршруты живут в кабинете
 * водителя, и пустой экран обязан уметь туда отправить. Лента попуток рядом — на вкладке
 * «Карта», как в приложении; по прямой ссылке она осталась на /rides/feed.
 */
export default function MyRidesScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const { status: authStatus, user, retrySession } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const userId = user?.id ?? null;
  const scope = useMemo(() => ({ authStatus, generation, userId }), [authStatus, generation, userId]);
  const mountedScope = useRef<ReadScope | null>(null);
  const latestRead = useRef<AbortController | null>(null);
  const published = useRef<BookingRead | null>(null);
  const refreshOwnBookings = useRefreshOwnBookings();
  const [segment, setSegment] = useState<Segment>("active");
  const [snapshot, setSnapshot] = useState<BookingRead | null>(null);
  const state = snapshot?.scope === scope ? snapshot.state : "loading";
  const bookings = snapshot?.scope === scope ? snapshot.rows : [];
  const [driverCount, setDriverCount] = useState<{ scope: ReadScope; count: number }>();
  const myDriverRides = driverCount?.scope === scope ? driverCount.count : 0;
  const ads = usePartnerAds("ridesList");
  const inlineAd = ads[0];

  const isCurrent = useCallback(() =>
    mountedScope.current === scope && getSessionGeneration() === generation, [scope, generation]);

  const load = useCallback(() => {
    if (!isCurrent()) return;
    latestRead.current?.abort();
    latestRead.current = null;

    const publish = (state: ViewState, rows: MyBooking[] = []) => {
      const next = { scope, state, rows };
      published.current = next;
      setSnapshot(next);
    };
    if (authStatus !== "authed") {
      publish(authStatus === "guest" ? "ready" : authStatus === "loading" ? "loading" : "error");
      return;
    }

    const owner = getAccountSession();
    if (!owner || owner.generation !== generation || owner.userId !== userId || !isAccountSession(owner)) {
      publish("loading");
      return;
    }
    const controller = new AbortController();
    latestRead.current = controller;
    const ownsRead = () => isCurrent() && latestRead.current === controller && !controller.signal.aborted && isAccountSession(owner);
    publish("loading");
    fetchMyBookings(controller.signal)
      .then((rows) => {
        if (ownsRead()) publish("ready", rows);
      })
      .catch((error) => {
        if (!ownsRead() || error?.name === "AbortError") return;
        publish(error instanceof ApiError && error.status === 401 ? "ready" : "error");
      });
  }, [authStatus, generation, isCurrent, scope, userId]);

  useLayoutEffect(() => {
    mountedScope.current = scope;
    load();
    return () => {
      mountedScope.current = null;
      published.current = null;
      latestRead.current?.abort();
    };
  }, [load, scope]);

  // Сколько у человека своих маршрутов — спрашиваем только когда броней нет.
  useEffect(() => {
    if (state !== "ready" || bookings.length > 0 || authStatus !== "authed") return;
    const owner = getAccountSession();
    if (!owner || owner.generation !== generation || owner.userId !== userId || !isAccountSession(owner)) return;
    const controller = new AbortController();
    const showCount = (count: number) => {
      if (isCurrent() && !controller.signal.aborted && isAccountSession(owner)) setDriverCount({ scope, count });
    };
    fetchDriverRides("active", controller.signal)
      .then((rides) => showCount(rides.length))
      .catch(() => showCount(0));
    return () => controller.abort();
  }, [state, bookings.length, authStatus, scope, isCurrent, generation, userId]);

  const currentRow = () => isCurrent() && snapshot?.state === "ready" && published.current === snapshot;


  const segments: { key: Segment; label: string }[] = [
    { key: "active", label: appText("Активные", "Актив") },
    { key: "history", label: appText("История", "Тарих") },
    { key: "all", label: appText("Все", "Бөтәһе") },
  ];
  const visible = bookings.filter((b) =>
    segment === "history" ? HISTORY.has(b.status) : segment === "all" ? true : ACTIVE.has(b.status)
  );

  return (
    <>
      <ScreenHeader title={appText("Мои поездки", "Минең сәфәрҙәр")} />
      <BookingCommandRecovery />
      <PassengerCancellation onChanged={() => {
        if (!isCurrent()) return;
        refreshOwnBookings();
        load();
      }} />

      <div className="segmented" role="tablist" aria-label={appText("Какие поездки показать", "Ниндәй сәфәрҙәрҙе күрһәтергә")}>
        {segments.map((s) => (
          <button
            key={s.key}
            type="button"
            role="tab"
            aria-selected={segment === s.key}
            className={"segmented__item" + (segment === s.key ? " is-selected" : "")}
            onClick={() => setSegment(s.key)}
          >
            {s.label}
          </button>
        ))}
      </div>

      {state === "loading" && <LoadingList count={3} />}

      {state === "error" && (
        <div className="state" role="alert">
          <div className="state__icon state__icon--danger"><IconSignal size={30} /></div>
          <h2>{appText("Не удалось загрузить поездки", "Сәфәрҙәрҙе йөкләп булманы")}</h2>
          <p>{appText("Проверь интернет и повтори", "Интернетты тикшереп ҡабатла")}</p>
          <button type="button" className="btn-primary my-rides__action" onClick={() => authStatus === "unavailable" ? retrySession() : load()}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}

      {state === "ready" && visible.length === 0 && (
        <>
          {/* Здесь только брони — говорим правду и, если маршруты есть, отправляем туда, где они лежат. */}
          <div className="state">
            <div className="state__icon"><IconRoute size={30} /></div>
            <h2>{segment === "history"
              ? appText("В истории пока нет поездок", "Тарихта әлегә сәфәрҙәр юҡ")
              : appText("Ты пока никуда не едешь", "Әлегә бер ҡайҙа ла бармайһың")}</h2>
            <p>{segment === "history"
              ? appText("Здесь появятся завершённые и отменённые поездки.", "Бында тамамланған һәм кире алынған сәфәрҙәр күренәсәк.")
              : appText(
                  "Здесь появятся поездки, на которые ты забронировал место.",
                  "Бында һин урын алған сәфәрҙәр күренәсәк."
                )}</p>
            <button type="button" className="btn-primary my-rides__action" onClick={() => navigate("/request")}>
              {appText("Создать заявку", "Заявка булдырыу")}
            </button>
          </div>
          {myDriverRides > 0 && (
            <div className="state">
              <div className="state__icon"><IconCar size={30} /></div>
              <h2>{appText("Твои маршруты — в кабинете водителя", "Һинең маршруттар — йөрөтөүсе кабинетында")}</h2>
              <p>
                {appText(
                  `Опубликованных маршрутов: ${myDriverRides}. Там же брони пассажиров и «поднять».`,
                  `Баҫтырылған маршруттар: ${myDriverRides}. Пассажир брондары ла, «күтәреү» ҙә шунда.`
                )}
              </p>
              <button type="button" className="btn-primary my-rides__action" onClick={() => navigate("/driver")}>
                {appText("Кабинет водителя", "Йөрөтөүсе кабинеты")}
              </button>
            </div>
          )}
        </>
      )}

      {state === "ready" && visible.length > 0 && (
        <div className="my-rides-list">
          {visible.map((b, i) => {
            const history = HISTORY.has(b.status);
            const canOpenReceipt = b.status === "done" && b.id > 0;
            const opensActiveTrip = bookingStatusAllowsActiveTrip(b.status);
            return (
              <MyTripCard
                key={b.id}
                booking={b}
                index={i}
                primaryAction={
                  history
                    ? appText("Повторить маршрут", "Маршрутты ҡабатлау")
                    : opensActiveTrip
                      ? appText("Открыть поездку", "Сәфәрҙе асыу")
                      : appText("Подробнее", "Ентекле")
                }
                secondaryAction={canOpenReceipt ? appText("Квитанция", "Квитанция") : history ? "" : opensActiveTrip ? appText("Чат", "Чат") : appText("Написать", "Яҙыу")}
                onPrimary={() => {
                  if (!currentRow()) return;
                  if (history) {
                    const owner = getAccountSession();
                    if (!owner || owner.generation !== generation || owner.userId !== userId || !isAccountSession(owner)) return;
                    const from = repeatPlace(b.pickup_stop, b.from_city, b.ride_has_stops);
                    const to = repeatPlace(b.dropoff_stop, b.to_city, b.ride_has_stops);
                    const marker = repeatRequestRoute.stage(owner, from, to);
                    navigate("/request", { state: { repeatRequestMarker: marker } });
                  } else if (opensActiveTrip) navigate(`/trip/${b.id}`);
                  else navigate(`/booking/${b.id}`);
                }}
                onSecondary={() => {
                  if (!currentRow()) return;
                  if (canOpenReceipt) navigate(`/receipt/${b.id}`);
                  else if (opensActiveTrip) navigate(`/trip/${b.id}/chat`);
                  else navigate("/chat");
                }}
              />
            );
          })}
          {inlineAd && <PartnerAdCard ad={inlineAd} label={appText("Совет партнёра", "Партнёр кәңәше")} />}
        </div>
      )}

      {/* InfoCard Android: «Поездки защищены системой Юлдаш» — внизу вкладки, всегда. */}
      <div className="info-card">
        <span className="info-card__icon" aria-hidden><IconShield size={22} /></span>
        <span className="info-card__main">
          <strong>{appText("Поездки защищены системой Юлдаш", "Сәфәрҙәр Юлдаш системаһы менән һаҡлана")}</strong>
          <small>{appText("Мы бережём твою безопасность", "Беҙ һинең хәүефһеҙлегеңде һаҡлайбыҙ")}</small>
        </span>
      </div>
    </>
  );
}
