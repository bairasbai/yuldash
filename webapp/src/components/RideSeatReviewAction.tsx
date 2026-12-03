import { useState } from "react";
import { ApiError, getSessionGeneration } from "../api/client";
import { confirmRideSeatReview, fetchRide, type Ride, type RideSeatReview } from "../api/rides";
import { useLang } from "../i18n/lang";

export default function RideSeatReviewAction({ ride }: { ride: Ride }) {
  const { appText } = useLang();
  const generation = getSessionGeneration();
  const [update, setUpdate] = useState<{
    id: number;
    source: Ride["seat_review"];
    review: RideSeatReview | null;
    generation: string;
  }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const review = update && update.id === ride.id && update.source === ride.seat_review && update.generation === generation
    ? update.review : ride.seat_review;

  if (!review || ride.boarding_closed || ride.has_departed) return null;
  const shown = review;

  async function confirm() {
    if (busy) return;
    setBusy(true);
    setError("");
    const current = (next: RideSeatReview | null) => {
      if (generation === getSessionGeneration()) setUpdate({ id: ride.id, source: ride.seat_review, review: next, generation });
    };
    try {
      current(await confirmRideSeatReview(ride.id, shown.terms_version));
    } catch (failure) {
      if (generation !== getSessionGeneration()) return;
      setError(failure instanceof ApiError && failure.message ? failure.message
        : appText("Не получилось подтвердить места. Повтори.", "Урындарҙы раҫлап булманы. Ҡабатла."));
      if (failure instanceof ApiError && failure.status === 409) {
        const refreshed = await fetchRide(ride.id).catch(() => null);
        if (refreshed) current(refreshed.seat_review ?? null);
      }
    } finally {
      setBusy(false);
    }
  }

  return <div>
    <p className="list-row__sub">{appText("Свободных мест на всём маршруте — " + shown.seats,
      "Бөтә маршрут буйынса буш урындар — " + shown.seats)}</p>
    {shown.confirmed
      ? <p className="list-row__sub">{appText("Число мест подтверждено", "Урындар һаны раҫланды")}</p>
      : <button type="button" className="driver-ride__outlined" disabled={busy} onClick={() => void confirm()}>
        {busy ? appText("Подтверждаем…", "Раҫлайбыҙ…") : appText("Подтвердить число мест", "Урындар һанын раҫлау")}
      </button>}
    {error && <p className="auth__error" role="alert">{error}</p>}
  </div>;
}
