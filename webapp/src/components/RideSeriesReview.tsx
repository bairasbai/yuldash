import { useEffect, useRef, useState, type ReactNode } from "react";
import { fetchRideSeriesReview } from "../api/rideSeries";
import type { Ride } from "../api/rides";
import { useLang } from "../i18n/lang";
import { isCurrentBookingOwner, type BookingCommandOwner } from "../utils/bookingCommandStore";
import { serverDate, serverMs } from "../utils/serverTime";

const ufaDate = new Intl.DateTimeFormat("ru-RU", {
  day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit",
  hourCycle: "h23", timeZone: "Asia/Yekaterinburg",
});

export function rideSeriesDateLabel(value: string): string {
  const date = serverDate(value);
  return date ? ufaDate.format(date) : "";
}

type Review =
  | { status: "loading" | "error"; owner: BookingCommandOwner }
  | { status: "ready"; owner: BookingCommandOwner; rides: Ride[] };

type Props = {
  ride: Ride;
  owner: BookingCommandOwner | null;
  children: (ride: Ride, close: () => void) => ReactNode;
};

export default function RideSeriesReview({ ride, owner, children }: Props) {
  const { appText } = useLang();
  const [review, setReview] = useState<Review | null>(null);
  const [chosen, setChosen] = useState<Ride | null>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), [ride.id, owner]);

  const active = review?.owner === owner && owner !== null && isCurrentBookingOwner(owner) ? review : null;
  const selected = active?.status === "ready" ? active.rides.find(row => row.id === ride.id) : undefined;
  const canProceed = selected !== undefined && selected.terms_version === ride.terms_version &&
    serverMs(selected.depart_at) === serverMs(ride.depart_at) &&
    selected.seats_booked === ride.seats_booked && selected.has_bookings === ride.has_bookings;

  function close() {
    request.current?.abort();
    setReview(null);
    setChosen(null);
  }

  async function load() {
    if (!owner || !isCurrentBookingOwner(owner)) return;
    request.current?.abort();
    const ac = new AbortController();
    request.current = ac;
    setChosen(null);
    setReview({ status: "loading", owner });
    try {
      const rides = await fetchRideSeriesReview(ride.id, owner, ac.signal);
      if (!ac.signal.aborted && isCurrentBookingOwner(owner)) setReview({ status: "ready", owner, rides });
    } catch {
      if (!ac.signal.aborted && isCurrentBookingOwner(owner)) setReview({ status: "error", owner });
    }
  }

  if (!ride.series_managed) return <>{children(ride, () => {})}</>;
  if (!active) return (
    <button type="button" className="driver-ride__outlined driver-ride__outlined--wide"
      disabled={!owner} onClick={() => void load()}>
      {appText("Изменить рейс серии", "Теҙмәләге сәфәрҙе үҙгәртеү")}
    </button>
  );

  return (
    <section className="act-card" aria-label={appText("Будущие даты серии", "Теҙмәләге алдағы көндәр")}>
      <h4 className="act-card__title">{appText("Будущие даты серии", "Теҙмәләге алдағы көндәр")}</h4>
      {active.status === "loading" && <p role="status">{appText("Загружаем даты…", "Көндәрҙе тейәйбеҙ…")}</p>}
      {active.status === "error" && (
        <>
          <p role="alert">{appText("Не получилось загрузить даты.", "Көндәрҙе тейәп булманы.")}</p>
          <button type="button" className="btn-soft" onClick={() => void load()}>{appText("Повторить", "Ҡабатлау")}</button>
        </>
      )}
      {active.status === "ready" && (active.rides.length === 0 ? (
        <p>{appText("Будущих рейсов в этой серии нет.", "Был теҙмәлә алдағы сәфәрҙәр юҡ.")}</p>
      ) : (
        <>
          <p className="sheet__note">{appText("Время выезда по Уфе", "Өфө буйынса сығыу ваҡыты")}</p>
          <ul>
            {active.rides.map(row => {
              const label = rideSeriesDateLabel(row.depart_at);
              return (
                <li key={row.id}>
                  {row.id === ride.id
                    ? <strong>{appText(`${label} · выбранный рейс`, `${label} · һайланған сәфәр`)}</strong>
                    : label}
                  {" · "}{row.has_bookings ? appText("Есть брони", "Брондәр бар") : appText("Без броней", "Брондәр юҡ")}
                </li>
              );
            })}
          </ul>
          <p className="sheet__note">{canProceed ? appText(
            "Для другой даты открой её карточку в кабинете.",
            "Башҡа көн өсөн кабинетта уның карточкаһын ас.",
          ) : appText(
            "Данные выбранного рейса изменились. Обнови кабинет.",
            "Һайланған сәфәр мәғлүмәттәре үҙгәрҙе. Кабинетты яңырт.",
          )}</p>
          {chosen && canProceed && chosen === selected
            ? children(chosen, close)
            : canProceed && (
              <button type="button" className="btn-primary" onClick={() => {
                if (selected && owner && isCurrentBookingOwner(owner)) setChosen(selected);
              }}>{appText("Продолжить для этого рейса", "Ошо сәфәр өсөн дауам итеү")}</button>
            )}
        </>
      ))}
      <button type="button" className="btn-soft" onClick={close}>{appText("Назад", "Артҡа")}</button>
    </section>
  );
}
