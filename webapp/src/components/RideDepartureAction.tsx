import { useState } from "react";
import { ApiError } from "../api/client";
import { recordRideDeparture, type Ride } from "../api/rides";
import { useLang } from "../i18n/lang";

export default function RideDepartureAction({ ride, onRecorded }: { ride: Ride; onRecorded: () => void }) {
  const { appText } = useLang();
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!ride.direct_booking_policy_v52) return null;
  if (ride.has_departed) return <p className="list-row__sub">{appText("Рейс выехал", "Рейс юлға сыҡты")}</p>;

  async function depart() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await recordRideDeparture(ride.id);
      setReview(false);
      onRecorded();
    } catch (failure) {
      setError(failure instanceof ApiError && failure.message ? failure.message
        : appText("Не получилось отметить выезд. Проверь сеть и повтори.", "Юлға сығыуҙы билдәләп булманы. Селтәрҙе тикшер ҙә ҡабатла."));
    } finally {
      setBusy(false);
    }
  }

  return review ? <div className="act-card">
    <p className="act-card__title">{appText("Рейс уже выехал?", "Рейс юлға сыҡтымы?")}</p>
    <p className="act-card__text">{appText("Все заявки, которые ждут подтверждения, закроются.",
                                         "Раҫлауҙы көткән бөтә заявкалар ябыласаҡ.")}</p>
    {error && <p className="auth__error" role="alert">{error}</p>}
    <div className="act-card__actions">
      <button type="button" className="btn-primary" disabled={busy} onClick={() => void depart()}>
        {busy ? appText("Отмечаем…", "Билдәләйбеҙ…") : appText("Подтвердить выезд", "Юлға сығыуҙы раҫлау")}
      </button>
      <button type="button" className="btn-ghost" disabled={busy} onClick={() => { setReview(false); setError(""); }}>
        {appText("Ещё стоим", "Әле торабыҙ")}
      </button>
    </div>
  </div> : <button type="button" className="driver-ride__outlined" onClick={() => setReview(true)}>
    {appText("Отметить выезд", "Юлға сығыуҙы билдәләү")}
  </button>;
}
