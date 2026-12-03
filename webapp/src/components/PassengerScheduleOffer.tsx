import { useState } from "react";
import { answerBookingSchedule, type BookingScheduleOffer } from "../api/bookings";
import { ApiError, getSessionGeneration } from "../api/client";
import { useLang } from "../i18n/lang";
import { serverDate } from "../utils/serverTime";

const local = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Asia/Yekaterinburg", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
});

function formatSchedule(iso: string): string {
  const date = serverDate(iso);
  return date ? local.format(date) : "—";
}

export default function PassengerScheduleOffer({ id, offer, onChanged }: {
  id: number; offer: BookingScheduleOffer; onChanged: () => void;
}) {
  const { appText } = useLang();
  const generation = getSessionGeneration();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function answer(accept: boolean) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await answerBookingSchedule(id, offer.version, accept, generation);
      if (generation === getSessionGeneration()) onChanged();
    } catch (cause) {
      if (generation !== getSessionGeneration()) return;
      if (cause instanceof ApiError && cause.status === 409) onChanged();
      setError(cause instanceof ApiError && cause.message ? cause.message :
        appText("Не получилось отправить ответ. Попробуй ещё раз.", "Яуапты ебәреп булманы. Ҡабатлап ҡара."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="act-card">
      <div className="act-card__title">{appText("Водитель перенёс выезд", "Йөрөтөүсе сығыу ваҡытын үҙгәртте")}</div>
      <p className="act-card__text">{appText("Выезд по Уфе", "Өфө буйынса сығыу ваҡыты")} ·{" "}
        {formatSchedule(offer.agreed_depart_at)} → {formatSchedule(offer.new_depart_at)}</p>
      <p className="act-card__text">{appText("Новая посадка по Уфе", "Өфө буйынса яңы ултырыу ваҡыты")} ·{" "}
        {formatSchedule(offer.new_pickup_at)}</p>
      <p className="sheet__note">
        {offer.holds_seat ? appText("Если не ответишь до нового времени посадки, бронь отменится без штрафа и неявки.",
                 "Яңы ултырыу ваҡытына тиклем яуап бирмәһәң, бронь штрафһыҙ һәм килмәү билдәһенән тыш кире алынасаҡ.")
          : appText(`Ответь до ${formatSchedule(offer.reply_until)} по Уфе. Заявка пока не занимает место.`,
                    `Өфө ваҡыты менән ${formatSchedule(offer.reply_until)} тиклем яуап бир. Заявка әлегә урын алмай.`)}
      </p>
      {error && <p className="notice" role="alert">{error}</p>}
      <div className="act-card__actions">
        <button type="button" className="btn-primary" onClick={() => void answer(true)} disabled={busy}>
          {appText("Согласен", "Ризамын")}
        </button>
        <button type="button" className="btn-soft" onClick={() => void answer(false)} disabled={busy}>
          {appText("Отменить бесплатно", "Бушлай кире алыу")}
        </button>
      </div>
    </div>
  );
}
