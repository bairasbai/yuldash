import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import { createReplacementSupport, fetchReplacementRides, type ReplacementRideChoice } from "../api/rideshareReplacement";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { serverDate } from "../utils/serverTime";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { ErrorState } from "./States";

const pickupTimeInUfa = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Asia/Yekaterinburg", day: "2-digit", month: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

export default function RideshareReplacement({ bookingId }: { bookingId: number }) {
  const { isAuthed, user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  if (!isAuthed || !user || !isAccountSession({ generation, userId: user.id })) return null;

  return <ReplacementSearch key={`${generation}:${user.id}:${bookingId}`}
    bookingId={bookingId} generation={generation} userId={user.id} />;
}

function ReplacementSearch({ bookingId, generation, userId }: { bookingId: number; generation: string; userId: number }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Awaited<ReturnType<typeof fetchReplacementRides>> | "error" | null>(null);
  const [ticketId, setTicketId] = useState<number | null>(null);
  const [supportStatus, setSupportStatus] = useState<"idle" | "sending" | "error">("idle");
  const supportRequest = useRef<AbortController | null>(null);

  useEffect(() => {
    const owner = { generation, userId };
    if (!isAccountSession(owner)) return;
    const controller = new AbortController();
    const current = () => !controller.signal.aborted && isAccountSession(owner);
    fetchReplacementRides(bookingId, owner, controller.signal).then(response => {
      if (!current()) return;
      setResult(response);
      if (response.support_ticket_id != null) setTicketId(response.support_ticket_id);
    }).catch(() => {
      if (current()) setResult("error");
    });
    return () => controller.abort();
  }, [bookingId, generation, userId, attempt]);

  useEffect(() => {
    const refresh = () => setAttempt(previous => previous + 1);
    window.addEventListener("online", refresh);
    return () => {
      window.removeEventListener("online", refresh);
      supportRequest.current?.abort();
    };
  }, []);

  const owner = { generation, userId };
  if (!isAccountSession(owner)) return null;
  if (result !== "error" && result?.state === "unavailable" && ticketId === null && supportStatus === "idle") return null;
  const unknownPickup = result !== "error" && result?.state === "unknown_pickup";
  const empty = result !== "error" && result?.state === "ready" && result.items.length === 0;
  const showCreateSupport = supportStatus !== "idle" || ((empty || unknownPickup) && result.can_create_support_ticket === true);

  function refreshResults() {
    setResult(null);
    setAttempt(previous => previous + 1);
  }

  async function requestSupport() {
    if (!showCreateSupport || ticketId !== null || supportRequest.current || !isAccountSession(owner)) return;
    const controller = new AbortController();
    supportRequest.current = controller;
    setSupportStatus("sending");
    const current = () => !controller.signal.aborted && isAccountSession(owner);
    try {
      const id = await createReplacementSupport(bookingId, owner, controller.signal);
      if (!current()) return;
      setTicketId(id);
      setSupportStatus("idle");
    } catch (error) {
      if (!current()) return;
      if (error instanceof ApiError && error.status === 409 && error.code === "replacement_support_unavailable") {
        setSupportStatus("idle");
        refreshResults();
      } else {
        setSupportStatus("error");
      }
    } finally {
      if (supportRequest.current === controller) supportRequest.current = null;
    }
  }

  return (
    <section className="trip__routecard" aria-label={appText("Поиск замены", "Алмаш сәфәр эҙләү")}>
      {result === null && <p role="status">{appText("Ищем подходящие поездки…", "Уңайлы сәфәрҙәр эҙләйбеҙ…")}</p>}
      {result === "error" && <ErrorState title={appText("Не удалось загрузить варианты", "Варианттарҙы йөкләп булманы")}
        onRetry={refreshResults} />}
      {unknownPickup && <p role="status">{appText(
        "Не удалось определить время посадки. Можно поискать поездку вручную.",
        "Ултырыу ваҡытын билдәләп булманы. Сәфәрҙе үҙең эҙләп ҡарай алаһың.",
      )}</p>}
      {empty && <p role="status">{appText("Подходящих машин сейчас нет", "Әле уңайлы машиналар юҡ")}</p>}
      {unknownPickup && <Link className="list-row" to="/rides/feed">{appText("К поиску поездок", "Сәфәрҙәр эҙләүгә")}</Link>}
      {ticketId !== null && <button type="button" className="list-row" onClick={() => {
        if (isAccountSession(owner)) navigate(`/support/${ticketId}`);
      }}>{appText(`Открыть обращение №${ticketId}`, `№${ticketId} мөрәжәғәтте асыу`)}</button>}
      {ticketId === null && showCreateSupport && <>
        {supportStatus === "error" && <p role="status" className="notice">{appText(
          "Не удалось создать обращение. Попробуй ещё раз.", "Мөрәжәғәт булдырып булманы. Тағы бер тапҡыр ҡара.",
        )}</p>}
        <button type="button" className="btn-primary" disabled={supportStatus === "sending"} onClick={requestSupport}>
          {supportStatus === "sending" ? appText("Создаём обращение…", "Мөрәжәғәт булдырабыҙ…") :
            supportStatus === "error" ? appText("Повторить отправку", "Ебәреүҙе ҡабатларға") :
              appText("Создать обращение", "Мөрәжәғәт булдырыу")}
        </button>
      </>}
      {ticketId === null && !showCreateSupport && (empty || unknownPickup || result === "error") &&
        <Link className="list-row" to="/support">{appText("Написать в поддержку", "Ярҙәм хеҙмәтенә яҙырға")}</Link>}
      {result !== "error" && result?.state === "ready" && result.items.length > 0 && <>
        <h2 className="list-row__title">{appText("Подходящие поездки", "Уңайлы сәфәрҙәр")}</h2>
        {result.items.map(ride => {
          const pickup = serverDate(ride.pickup_at);
          const replacementRide: ReplacementRideChoice = {
            owner: generation, rideId: ride.ride_id, seats: result.seats,
            fromCity: ride.from_city, toCity: ride.to_city, pickupStop: ride.pickup_stop, dropoffStop: ride.dropoff_stop,
          };
          return <Link key={ride.ride_id} className="list-row" to={`/rides/${ride.ride_id}`} state={{ replacementRide }}
            onClick={event => { if (!isAccountSession(owner)) event.preventDefault(); }}>
            <div className="list-row__main">
              <div className="list-row__title">{ride.from_city} → {ride.to_city}</div>
              {pickup && <div className="list-row__sub">
                {appText("Посадка", "Ултырыу")} <time dateTime={ride.pickup_at}>{pickupTimeInUfa.format(pickup)}</time>{" "}
                {appText("по Уфе", "Өфө буйынса")}
              </div>}
            </div>
          </Link>;
        })}
      </>}
    </section>
  );
}
