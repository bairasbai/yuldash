import { useEffect, useRef, useState } from "react";
import { ApiError, isAccountSession } from "../api/client";
import { prepareRideDeparture, readRideDeparturePreparation, type RideDeparturePreparation } from "../api/detourDeparturePreparation";
import { recordRideDeparture, type Ride } from "../api/rides";
import { useLang } from "../i18n/lang";
import type { TripPassOwner } from "../utils/tripPass";
import { useVisibleInterval } from "../utils/useVisibleInterval";

export default function RideDepartureAction({ ride, owner, onRecorded }: { ride: Ride; owner: TripPassOwner; onRecorded: () => void }) {
  const { appText } = useLang();
  const [review, setReview] = useState(false);
  const [preparation, setPreparation] = useState<RideDeparturePreparation | null>();
  const [busy, setBusy] = useState<"read" | "prepare" | "depart">();
  const [error, setError] = useState<"read" | "prepare" | "depart">();
  const [departureError, setDepartureError] = useState("");
  const request = useRef<AbortController | null>(null);
  const requiresPreparation = preparation?.state === "preparation_required";
  const awaitingChoices = preparation?.state === "passenger_choice_pending";
  useEffect(() => () => request.current?.abort(), []);
  useVisibleInterval(10000, () => void run("read", true), review && awaitingChoices && !ride.has_departed);

  async function run(action: "read" | "prepare" | "depart", background = false) {
    if (request.current || !isAccountSession(owner) || ride.has_departed || !ride.direct_booking_policy_v52) return;
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    const current = () => !signal.aborted && isAccountSession(owner);
    if (!background) setBusy(action);
    if (!background) setError(undefined);

    async function check() {
      try {
        const fresh = await readRideDeparturePreparation(ride.id, owner, signal);
        if (current()) {
          setPreparation(fresh);
          setError(undefined);
        }
        return fresh;
      } catch {
        if (current()) {
          if (!background) setPreparation(undefined);
          setError("read");
        }
      }
    }

    try {
      if (action === "read") await check();
      else if (action === "prepare") {
        const fresh = await prepareRideDeparture(ride.id, owner, signal);
        if (current()) setPreparation(fresh);
      } else {
        await recordRideDeparture(ride.id, owner, signal);
        if (current()) {
          setReview(false);
          onRecorded();
        }
      }
    } catch (failure) {
      if (!current()) return;
      if (action === "prepare") {
        const fresh = await check();
        if (current() && fresh?.state === "preparation_required") setError("prepare");
      } else if (failure instanceof ApiError && (failure.code === "detour_departure_preparation_required" ||
          failure.code === "detour_departure_passenger_choice_pending")) {
        await check();
      } else {
        setDepartureError(failure instanceof ApiError ? failure.message : "");
        setError("depart");
      }
    } finally {
      if (request.current === controller) request.current = null;
      if (current()) setBusy(undefined);
    }
  }

  if (!ride.direct_booking_policy_v52 || !isAccountSession(owner)) return null;
  if (ride.has_departed) return <p className="list-row__sub">{appText("Рейс выехал", "Рейс юлға сыҡты")}</p>;

  const errorText = error === "read" ? appText("Не получилось проверить условия выезда.", "Юлға сығыу шарттарын тикшереп булманы.")
    : error === "prepare" ? appText("Не получилось подготовить выезд. Повтори попытку.", "Юлға сығыуҙы әҙерләп булманы. Ҡабатлап ҡара.")
    : departureError || appText("Не получилось отметить выезд. Проверь сеть и повтори.", "Юлға сығыуҙы билдәләп булманы. Селтәрҙе тикшер ҙә ҡабатла.");

  return review ? <div className="act-card">
    {(requiresPreparation || awaitingChoices) &&
      <p className="act-card__title">{appText("Ранний выезд", "Иртә юлға сығыу")}</p>}
    {busy === "read" && <p className="act-card__text" role="status">{appText("Проверяем условия выезда…", "Юлға сығыу шарттарын тикшерәбеҙ…")}</p>}
    {requiresPreparation && <p className="act-card__text">{appText(
      "Для заезда не набралось нужное число пассажиров. Дай пассажирам выбрать, как поехать.",
      "Өҫтәмә инеү өсөн кәрәкле һанда юлсы йыйылманы. Юлсыларға нисек барыуҙы һайларға мөмкинлек бир.",
    )}</p>}
    {awaitingChoices && <p className="act-card__text" role="status">{appText(
      "Ждём выбор пассажиров по согласованному заезду.",
      "Килешелгән өҫтәмә инеү буйынса юлсыларҙың һайлауын көтәбеҙ.",
    )}</p>}
    {preparation !== undefined && !requiresPreparation && !awaitingChoices && <>
      <p className="act-card__title">{appText("Рейс уже выехал?", "Рейс юлға сыҡтымы?")}</p>
      <p className="act-card__text">{appText("Все заявки, которые ждут подтверждения, закроются.",
                                           "Раҫлауҙы көткән бөтә заявкалар ябыласаҡ.")}</p>
    </>}
    {error && <p className="auth__error" role="alert">{errorText}</p>}
    <div className="act-card__actions">
      {requiresPreparation && <button type="button" className="btn-primary" disabled={!!busy} onClick={() => void run("prepare")}>
        {busy === "prepare" ? appText("Готовим выезд…", "Юлға сығыуҙы әҙерләйбеҙ…")
          : appText("Подготовить ранний выезд", "Иртә юлға сығыуҙы әҙерләргә")}
      </button>}
      {(awaitingChoices || (preparation === undefined && error === "read")) &&
        <button type="button" className="btn-ghost" disabled={!!busy} onClick={() => void run("read")}>
          {appText("Проверить ещё раз", "Тағы бер тикшерергә")}
        </button>}
      {preparation !== undefined && !requiresPreparation && !awaitingChoices &&
        <button type="button" className="btn-primary" disabled={!!busy} onClick={() => void run("depart")}>
          {busy === "depart" ? appText("Отмечаем…", "Билдәләйбеҙ…") : appText("Подтвердить выезд", "Юлға сығыуҙы раҫлау")}
        </button>}
      <button type="button" className="btn-ghost" disabled={!!busy} onClick={() => {
        request.current?.abort();
        request.current = null;
        setPreparation(undefined);
        setReview(false);
        setError(undefined);
      }}>
        {appText("Ещё стоим", "Әле торабыҙ")}
      </button>
    </div>
  </div> : <button type="button" className="driver-ride__outlined" onClick={() => {
    setReview(true);
    void run("read");
  }}>
    {appText("Отметить выезд", "Юлға сығыуҙы билдәләү")}
  </button>;
}
