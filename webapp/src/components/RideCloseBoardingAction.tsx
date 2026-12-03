import { useState } from "react";
import { ApiError } from "../api/client";
import { closeRideBoarding, type Ride } from "../api/rides";
import { useLang } from "../i18n/lang";

export default function RideCloseBoardingAction({ ride, onClosed }: { ride: Ride; onClosed: () => void }) {
  const { appText } = useLang();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (ride.category === "parcel") return null;
  if (ride.boarding_closed) return <p className="list-row__sub">{appText("Посадка закрыта", "Ултыртыу ябылған")}</p>;
  if (ride.has_departed || ride.status !== "active") return null;

  async function close() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await closeRideBoarding(ride.id);
      onClosed();
    } catch (failure) {
      setError(failure instanceof ApiError && failure.message ? failure.message
        : appText("Не получилось закрыть посадку. Повтори.", "Ултыртыуҙы ябып булманы. Ҡабатла."));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <button type="button" className="driver-ride__outlined" disabled={busy} onClick={() => void close()}>
      {busy ? appText("Закрываем…", "Ябабыҙ…") : appText("Закрыть посадку", "Ултыртыуҙы ябыу")}
    </button>
    {error && <p className="auth__error" role="alert">{error}</p>}
  </>;
}
