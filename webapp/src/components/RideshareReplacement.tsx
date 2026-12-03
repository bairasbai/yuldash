import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getSessionGeneration, isAccountSession } from "../api/client";
import { fetchReplacementRides, type ReplacementRideChoice } from "../api/rideshareReplacement";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { serverDate } from "../utils/serverTime";
import { ErrorState } from "./States";

const pickupTimeInUfa = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Asia/Yekaterinburg", day: "2-digit", month: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

export default function RideshareReplacement({ bookingId }: { bookingId: number }) {
  const { isAuthed, user } = useAuth();
  const generation = getSessionGeneration();
  if (!isAuthed || !user || !isAccountSession({ generation, userId: user.id })) return null;

  return <ReplacementSearch key={`${generation}:${user.id}:${bookingId}`}
    bookingId={bookingId} generation={generation} userId={user.id} />;
}

function ReplacementSearch({ bookingId, generation, userId }: { bookingId: number; generation: string; userId: number }) {
  const { appText } = useLang();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Awaited<ReturnType<typeof fetchReplacementRides>> | "error" | null>(null);

  useEffect(() => {
    const owner = { generation, userId };
    if (!isAccountSession(owner)) return;
    const controller = new AbortController();
    const current = () => !controller.signal.aborted && isAccountSession(owner);
    fetchReplacementRides(bookingId, owner, controller.signal).then(response => {
      if (current()) setResult(response);
    }).catch(() => {
      if (current()) setResult("error");
    });
    return () => controller.abort();
  }, [bookingId, generation, userId, attempt]);

  const owner = { generation, userId };
  if (!isAccountSession(owner) || (result !== "error" && result?.state === "unavailable")) return null;
  const unknownPickup = result !== "error" && result?.state === "unknown_pickup";
  const empty = result !== "error" && result?.state === "ready" && result.items.length === 0;

  return (
    <section className="trip__routecard" aria-label={appText("Поиск замены", "Алмаш сәфәр эҙләү")}>
      {result === null && <p role="status">{appText("Ищем подходящие поездки…", "Уңайлы сәфәрҙәр эҙләйбеҙ…")}</p>}
      {result === "error" && <ErrorState title={appText("Не удалось загрузить варианты", "Варианттарҙы йөкләп булманы")}
        onRetry={() => { setResult(null); setAttempt(previous => previous + 1); }} />}
      {unknownPickup && <p role="status">{appText(
        "Не удалось определить время посадки. Можно поискать поездку вручную.",
        "Ултырыу ваҡытын билдәләп булманы. Сәфәрҙе үҙең эҙләп ҡарай алаһың.",
      )}</p>}
      {empty && <p role="status">{appText("Подходящих машин сейчас нет", "Әле уңайлы машиналар юҡ")}</p>}
      {unknownPickup && <Link className="list-row" to="/rides/feed">{appText("К поиску поездок", "Сәфәрҙәр эҙләүгә")}</Link>}
      {(empty || unknownPickup || result === "error") &&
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
