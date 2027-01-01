// ================================================================
//  «Мои отклики» (водитель) — GET /responses/mine + торг о цене.
//  Зеркало Android DriverResponsesScreen.kt.
//
//  Водитель откликался на заявку и дальше не видел ничего: пассажир
//  мог ответить встречной ценой, а узнать об этом можно было только
//  из пуша — пропустил уведомление, потерял поездку.
//
//  Порядок в карточке жёсткий (читается на ходу, одной рукой):
//  состояние → цена на столе → комментарий → как шёл торг → действия.
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  acceptResponse,
  consentToRequestTraveler,
  counterOffer,
  declineResponse,
  fetchMyResponses,
  getRequestTravelerOffer,
  isResponseBookingId,
  parseBargainHistory,
  type ResponseItem,
} from "../api/requests";
import { LoadingList } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconBolt, IconCheck, IconRequest, IconTrash } from "../components/Icons";
import { priceLabel } from "../utils/format";
import BargainTrail from "../components/BargainTrail";
import { ResponseRestraintPromise } from "../components/RequestChildRestraint";
import ResponseRouteNote from "../components/ResponseRouteNote";
import { track } from "../analytics";
import RequestWheelchairNotice from "../components/RequestWheelchairNotice";
import { wheelchairUnavailableText } from "../utils/requestWheelchair";

type Status = "loading" | "error" | "soon" | "ready";
type ActionError = { message: string; pending?: { responseId: number; status: "accepted" | "declined" } };

export default function DriverResponsesScreen() {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const generation = getSessionGeneration();
  const mounted = useRef(true);
  const loading = useRef<AbortController | null>(null);
  const acting = useRef<AbortController | null>(null);
  const inFlight = useRef(false);
  const current = () => mounted.current && generation === getSessionGeneration();

  const [status, setStatus] = useState<Status>("loading");
  const [rows, setRows] = useState<ResponseItem[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [counterFor, setCounterFor] = useState<number | null>(null);
  const [price, setPrice] = useState("");
  const [err, setErr] = useState<ActionError | null>(null);
  const [travelerOffer, setTravelerOffer] = useState<{ responseId: number; version: string; price: number } | null>(null);

  useEffect(() => {
    mounted.current = true; setRows([]); setCounterFor(null); setPrice(""); setErr(null); setBusyId(null);
    setTravelerOffer(null);
    return () => { mounted.current = false; loading.current?.abort(); acting.current?.abort(); inFlight.current = false; };
  }, [generation]);

  const load = useCallback(() => {
    loading.current?.abort(); const ac = new AbortController(); loading.current = ac;
    const signal = ac.signal;
    setStatus("loading");
    fetchMyResponses(signal)
      .then((r) => {
        if (!current() || signal.aborted) return;
        setRows(r);
        setErr(previous => {
          const pending = previous?.pending;
          if (!pending) return previous;
          const saved = r.find(row => row.id === pending.responseId);
          if (saved?.status !== pending.status) return previous;
          return pending.status === "declined" || isResponseBookingId(saved.accepted_booking_id) ? null : previous;
        });
        setStatus("ready");
      })
      .catch((e) => {
        if (!current() || signal.aborted || e?.name === "AbortError") return;
        setStatus(e instanceof ApiError && e.status === 404 ? "soon" : "error");
      });
  }, [generation]);

  useEffect(() => {
    load();
    const refreshOnReturn = () => {
      if (document.visibilityState === "visible" && !inFlight.current) load();
    };
    document.addEventListener("visibilitychange", refreshOnReturn);
    return () => {
      document.removeEventListener("visibilitychange", refreshOnReturn);
      loading.current?.abort();
    };
  }, [load]);

  const myTurn = rows.filter((r) => !r.wheelchair_vehicle_unconfirmed && (r.can_accept || r.can_counter)).length;

  async function accept(r: ResponseItem) {
    if (r.wheelchair_vehicle_unconfirmed || r.child_seat || r.child_restraint_request != null) return;
    if (busyId || inFlight.current || !current()) return;
    inFlight.current = true;
    const ac = new AbortController(); acting.current = ac;
    setBusyId(r.id);
    setErr(null);
    try {
      if (travelerOffer?.responseId === r.id) {
        await consentToRequestTraveler(r.id, travelerOffer.version, generation, ac.signal);
        if (!current() || ac.signal.aborted) return;
        setTravelerOffer(null);
        load();
        return;
      }
      const { booking_id } = await acceptResponse(r.id, r.offer_version, ac.signal);
      if (!current() || ac.signal.aborted) return;
      track("accept_response");
      navigate(`/trip/${booking_id}`);
    } catch (e) {
      if (!current()) return;
      if (e instanceof ApiError && e.code === "request_wheelchair_vehicle_unconfirmed") {
        setTravelerOffer(null);
        setErr({ message: appText(...wheelchairUnavailableText) });
        load();
        return;
      }
      if (e instanceof ApiError && e.code === "request_traveler_confirmation_required") {
        try {
          const offer = await getRequestTravelerOffer(r.id, generation, ac.signal);
          if (!current() || ac.signal.aborted) return;
          if (offer.version && offer.price !== undefined && offer.last_offer_by === "passenger") {
            setTravelerOffer({ responseId: r.id, version: offer.version, price: offer.price });
            return;
          }
        } catch {
          if (!current() || ac.signal.aborted) return;
        }
      }
      setTravelerOffer(null);
      setErr({
        message: e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла."),
        pending: travelerOffer?.responseId === r.id ? undefined : { responseId: r.id, status: "accepted" },
      });
      load();
    } finally {
      if (acting.current === ac) {
        inFlight.current = false;
        if (current()) setBusyId(null);
      }
    }
  }

  async function sendCounter(r: ResponseItem) {
    const value = Number(price);
    if (r.wheelchair_vehicle_unconfirmed || !Number.isFinite(value) || value <= 0 || !current() || inFlight.current) return;
    inFlight.current = true;
    const ac = new AbortController(); acting.current = ac;
    setBusyId(r.id);
    setErr(null);
    try {
      await counterOffer(r.id, Math.round(value), "", ac.signal);
      if (!current() || ac.signal.aborted) return;
      setCounterFor(null);
      setPrice("");
      load();
    } catch (e) {
      if (!current()) return;
      setErr({
        message: e instanceof ApiError && e.message
          ? e.message : appText("Не получилось предложить цену.", "Хаҡ тәҡдим итеп булманы."),
      });
      load();
    } finally {
      if (current()) setBusyId(null);
      if (acting.current === ac) inFlight.current = false;
    }
  }

  async function refuse(r: ResponseItem) {
    const live = r.status === "offered" || (r.wheelchair_vehicle_unconfirmed && r.status === "countered");
    if (!live || inFlight.current || !current()) return;
    inFlight.current = true;
    const ac = new AbortController(); acting.current = ac;
    setBusyId(r.id);
    setErr(null);
    try {
      await declineResponse(r.id, ac.signal);
      if (!current() || ac.signal.aborted) return;
      track("decline_response");
    } catch (e) {
      if (!current() || ac.signal.aborted) return;
      setErr({
        message: e instanceof ApiError && e.message
          ? e.message : appText("Не получилось отказаться от торга.", "Һатыулашыуҙан баш тартып булманы."),
        pending: { responseId: r.id, status: "declined" },
      });
    } finally {
      if (acting.current === ac) inFlight.current = false;
      if (current() && !ac.signal.aborted) {
        setBusyId(null);
        load();
      }
    }
  }

  /** Подпись состояния отклика — первым делом в карточке. */
  function statusPill(r: ResponseItem): { text: string; cls: string } {
    if (r.status === "accepted")
      return { text: appText("Договорились", "Килештек"), cls: "badge--mint" };
    if (r.status === "declined" || r.status === "expired")
      return { text: appText("Не договорились", "Килешмәнек"), cls: "badge--muted" };
    if (r.wheelchair_vehicle_unconfirmed)
      return { text: appText("Отклик отправлен", "Яуап ебәрелде"), cls: "badge--muted" };
    if (r.can_accept || r.can_counter)
      return { text: appText("Твой ход", "Һинең сират"), cls: "badge--gold" };
    return { text: appText("Ждём пассажира", "Юлаусыны көтәбеҙ"), cls: "badge--muted" };
  }

  return (
    <>
      <SubHeader
        title={appText("Мои отклики", "Минең яуаптарым")}
        subtitle={
          myTurn > 0
            ? appText(`Твой ход: ${myTurn}`, `Һинең сират: ${myTurn}`)
            : appText("Торг о цене по заявкам", "Заявкалар буйынса хаҡ һатыулашыуы")
        }
        onBack={() => navigate(-1)}
      />

      {status === "loading" && <LoadingList count={3} />}

      {status === "soon" && (
        <div className="state" style={{ paddingTop: 32 }}>
          <div className="state__icon">
            <IconRequest size={34} />
          </div>
          <h2>{appText("Скоро здесь", "Тиҙҙән бында")}</h2>
          <p>
            {appText(
              "Торг о цене включится с ближайшим обновлением.",
              "Хаҡ һатыулашыуы яҡын яңыртыуҙа тоташа."
            )}
          </p>
        </div>
      )}

      {status === "error" && (
        <div className="state" style={{ paddingTop: 32 }}>
          <div className="state__icon state__icon--warn">
            <IconRequest size={34} />
          </div>
          <h2>{appText("Не получилось загрузить", "Йөкләргә булманы")}</h2>
          <button type="button" className="btn-primary" onClick={() => load()}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}

      {status === "ready" &&
        (rows.length === 0 ? (
          <div className="state" style={{ paddingTop: 32 }}>
            <div className="state__icon">
              <IconRequest size={34} />
            </div>
            <h2>{appText("Откликов пока нет", "Әлегә яуап юҡ")}</h2>
            <p>
              {appText(
                "Открой ленту заявок и предложи свою цену — отклик появится здесь.",
                "Заявкалар тасмаһын ас та үҙ хаҡыңды тәҡдим ит — яуап бында күренер."
              )}
            </p>
            <button type="button" className="btn-primary" onClick={() => navigate("/requests-feed")}>
              {appText("Смотреть заявки", "Заявкаларҙы ҡарау")}
            </button>
          </div>
        ) : (
          <div className="list" style={{ marginTop: 12 }}>
            {rows.map((r) => {
              const pill = statusPill(r);
              const wheelchairBlocked = r.wheelchair_vehicle_unconfirmed === true;
              const live = r.status === "offered" || (wheelchairBlocked && r.status === "countered");
              const bookingId = r.accepted_booking_id;
              const canOpenBooking = r.status === "accepted" && isResponseBookingId(bookingId);
              const onTable = r.current_price > 0 ? r.current_price : r.price;
              const amount = onTable.toLocaleString("ru-RU");
              return (
                <div key={r.id} className="money-row">
                  <div className="money-row__foot" style={{ marginTop: 0 }}>
                    <span className={"badge " + pill.cls}>{pill.text}</span>
                    {r.bargain_rounds > 0 && (
                      <span className="badge badge--muted">
                        {appText(`Ходов: ${r.bargain_rounds}`, `Сират: ${r.bargain_rounds}`)}
                      </span>
                    )}
                  </div>

                  <div className="bargain-price">
                    <span className="bargain-price__label">
                      {appText("Цена на столе", "Өҫтәлдәге хаҡ")}
                    </span>
                    <span className="bargain-price__value">
                      {priceLabel(onTable, ru)}
                    </span>
                  </div>

                  {r.comment && (
                    <p className="money-row__date" style={{ marginTop: 6 }}>
                      {appText("Твой комментарий: ", "Һинең иҫкәрмәң: ")}
                      {r.comment}
                    </p>
                  )}

                  <ResponseRouteNote response={r} />
                  <ResponseRestraintPromise response={r} />
                  {(r.child_seat || r.child_restraint_request != null) && <p role="status">{appText(
                    "Устройства и цену подтверждает владелец заявки. Дождись его решения.",
                    "Ҡулайламаларҙы һәм хаҡты ғариза хужаһы раҫлай. Уның ҡарарын көт.")}</p>}
                  <BargainTrail
                    history={parseBargainHistory(r.bargain_history)}
                    mine="driver"
                    rounds={wheelchairBlocked ? undefined : r.bargain_rounds}
                  />

                  {canOpenBooking && (
                    <button type="button" className="btn-soft" disabled={busyId !== null} onClick={() => { if (current() && !inFlight.current) navigate(`/trip/${bookingId}`); }}>
                      {appText("Открыть бронь", "Бронде асыу")}
                    </button>
                  )}
                  {live && wheelchairBlocked && <RequestWheelchairNotice />}
                  {!wheelchairBlocked && travelerOffer?.responseId === r.id && (
                    <p role="status">{appText("Подтверди встречную цену", "Ҡаршы хаҡты раҫла")} · {priceLabel(travelerOffer.price, ru)}</p>
                  )}
                  {!wheelchairBlocked && r.traveler_waiting_for_owner && (
                    <div>
                      <p role="status">{appText("Ждём подтверждения владельца заявки.", "Ғариза хужаһының раҫлауын көтәбеҙ.")}</p>
                      <button type="button" className="btn-soft" disabled={busyId !== null} onClick={() => { if (!inFlight.current) load(); }}>
                        {appText("Обновить отклики", "Яуаптарҙы яңыртыу")}
                      </button>
                    </div>
                  )}
                  {live && !wheelchairBlocked && !r.traveler_waiting_for_owner && (r.can_accept || r.can_counter) && (
                    <span className="bargain-turn bargain-turn--mine">
                      <IconBolt size={14} /> {appText("Сейчас твой ход", "Хәҙер һинең сират")}
                    </span>
                  )}
                  {live && !wheelchairBlocked && !r.traveler_waiting_for_owner && !r.can_accept && !r.can_counter && (
                    <span className="bargain-turn">
                      {appText("Ход пассажира — ждём ответа", "Юлаусы сираты — яуап көтәбеҙ")}
                    </span>
                  )}

                  {live && !wheelchairBlocked && r.can_counter && counterFor === r.id ? (
                    <div style={{ marginTop: 12 }}>
                      <label className="field">
                        <span className="field__label">{appText("Твоя цена, ₽", "Һинең хаҡ, һ")}</span>
                        <input
                          className="field__input"
                          type="number"
                          inputMode="numeric"
                          min={0}
                          value={price}
                          onChange={(e) => setPrice(e.target.value)}
                          placeholder={String(onTable)}
                        />
                      </label>
                      <div className="act-card__actions" style={{ marginTop: 10 }}>
                        <button
                          type="button"
                          className="btn-primary"
                          onClick={() => sendCounter(r)}
                          disabled={busyId !== null || !price}
                        >
                          {busyId === r.id
                            ? appText("Отправляем…", "Ебәрәбеҙ…")
                            : appText("Предложить", "Тәҡдим итеү")}
                        </button>
                        <button
                          type="button"
                          className="btn-ghost"
                          disabled={busyId !== null}
                          onClick={() => {
                            if (inFlight.current) return;
                            setCounterFor(null);
                            setPrice("");
                          }}
                        >
                          {appText("Отмена", "Баш тартыу")}
                        </button>
                      </div>
                    </div>
                  ) : (
                    live && (
                      <div className="act-card__actions" style={{ marginTop: 12 }}>
                        {!wheelchairBlocked && r.can_accept && (
                          <button
                            type="button"
                            className="btn-primary"
                            onClick={() => accept(r)}
                            disabled={busyId !== null || r.child_seat || r.child_restraint_request != null}
                          >
                            <IconCheck size={16} />{" "}
                            {travelerOffer?.responseId === r.id
                              ? appText("Подтвердить цену", "Хаҡты раҫлау")
                              : appText(`Согласиться на ${amount} ₽`, `${amount} һ менән килешеү`)}
                          </button>
                        )}
                        {!wheelchairBlocked && r.can_counter && (
                          <button
                            type="button"
                            className="btn-soft"
                            disabled={busyId !== null}
                            onClick={() => {
                              if (!current() || inFlight.current) return;
                              setCounterFor(r.id);
                              setPrice(String(onTable));
                              setErr(null);
                            }}
                          >
                            {appText("Своя цена", "Үҙ хаҡым")}
                          </button>
                        )}
                        <button
                          type="button"
                          className="icon-btn"
                          disabled={busyId !== null}
                          onClick={() => refuse(r)}
                          aria-label={appText("Отказаться от торга", "Һатыулашыуҙан баш тартыу")}
                        >
                          <IconTrash size={20} />
                        </button>
                      </div>
                    )
                  )}
                </div>
              );
            })}
          </div>
        ))}

      {err && <p className="taxi-note">{err.message}</p>}

      {status === "ready" && rows.length > 0 && (
        <p className="receipt__foot">
          {appText(
            "Цена на столе — та, по которой создастся поездка. Ходов не больше трёх с каждой стороны.",
            "Өҫтәлдәге хаҡ — сәфәр шуның буйынса төҙөләсәк. Һәр яҡтан өс сираттан артыҡ түгел."
          )}
        </p>
      )}
    </>
  );
}
