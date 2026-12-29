// ================================================================
//  Отклики на мою заявку (GET /requests/{id}/responses).
//  Пассажир видит предложения водителей и принимает одно
//  (POST /responses/{id}/accept → booking_id) → активная поездка.
//  Плюс мэтчинг: «Подходящие поездки» (GET /match/rides?request_id=)
//  — готовые поездки по маршруту заявки, тап → бронь (RideSheet).
//  Плюс «Редактировать» → /requests/{id}/edit (форма с префиллом).
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  fetchRequestResponses,
  fetchMyRequests,
  isResponseBookingId,
  fetchMatchRides,
  acceptResponse,
  counterOffer,
  declineResponse,
  parseBargainHistory,
  type ResponseItem,
} from "../api/requests";
import type { Ride } from "../api/rides";
import RideCard from "../components/RideCard";
import RideSheet from "../components/RideSheet";
import { canAcceptRestraintOffer, ResponseRestraintPromise, RestraintOfferStatus, useRestraintOfferCapability } from "../components/RequestChildRestraint";
import BargainTrail from "../components/BargainTrail";
import ResponseRouteNote from "../components/ResponseRouteNote";
import { LoadingList, ErrorState } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconStar, IconCheck, IconClock, IconPencil, IconBolt } from "../components/Icons";
import { priceLabel } from "../utils/format";
import { track } from "../analytics";
import PartialFeedNotice from "../components/PartialFeedNotice";
import RequestTravelerForm from "../components/RequestTravelerForm";
import RequestWheelchairNotice from "../components/RequestWheelchairNotice";
import { requestNeedsWheelchairVehicle, wheelchairUnavailableText } from "../utils/requestWheelchair";

export default function RequestResponsesScreen() {
  const { appText, lang } = useLang();
  const restraintCapability = useRestraintOfferCapability();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const { id } = useParams();
  const requestId = Number(id);
  const generation = getSessionGeneration();
  const ownerKey = `${generation}:${requestId}`;
  const owner = useRef(ownerKey); owner.current = ownerKey;
  const mounted = useRef(true);
  const loading = useRef<AbortController | null>(null);
  const acting = useRef<AbortController | null>(null);
  const actionBusy = useRef(false);
  const unconfirmedAction = useRef<{ id: number; status: "accepted" | "declined" } | null>(null);
  const current = () => mounted.current && owner.current === ownerKey && generation === getSessionGeneration();

  const [status, setStatus] = useState<"loading" | "error" | "ready">("loading");
  const [items, setItems] = useState<ResponseItem[]>([]);
  const [requestDetail, setRequestDetail] = useState<"loading" | "error" | "ordinary" | "wheelchair">("loading");
  const [accepting, setAccepting] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [travelerFor, setTravelerFor] = useState<number | null>(null);
  // Мэтчинг: null = блок скрыт (эндпоинта ещё нет / нет доступа), [] = «пока нет совпадений».
  const [matches, setMatches] = useState<Ride[] | null>(null);
  const [matchesPartial, setMatchesPartial] = useState(false);
  const [openedRide, setOpenedRide] = useState<Ride | null>(null);
  // Торг: у какого отклика открыт ввод своей цены и что набрано.
  const [counterFor, setCounterFor] = useState<number | null>(null);
  const [counterPrice, setCounterPrice] = useState("");
  const [bargaining, setBargaining] = useState(false);
  const [declining, setDeclining] = useState(false);
  const busy = accepting !== null || bargaining || declining;
  const wheelchairBlocked = requestDetail === "wheelchair" || items.some(item => item.wheelchair_vehicle_unconfirmed);

  useEffect(() => {
    mounted.current = true;
    unconfirmedAction.current = null;
    setTravelerFor(null);
    setItems([]); setMatches(null); setMatchesPartial(false); setOpenedRide(null); setCounterFor(null); setCounterPrice(""); setError(null); setAccepting(null); setBargaining(false); setDeclining(false);
    return () => { mounted.current = false; loading.current?.abort(); acting.current?.abort(); actionBusy.current = false; };
  }, [ownerKey]);

  const load = useCallback(
    () => {
      loading.current?.abort();
      const ac = new AbortController(); loading.current = ac;
      const signal = ac.signal;
      if (!requestId) {
        setStatus("error");
        return;
      }
      setStatus("loading");
      setRequestDetail("loading");
      fetchRequestResponses(requestId, signal)
        .then(async (list) => {
          if (!current() || signal.aborted) return;
          setItems(list);
          setStatus("ready");
          const pending = unconfirmedAction.current;
          if (pending && list.some(r => r.id === pending.id && r.status === pending.status
            && (pending.status === "declined" || isResponseBookingId(r.accepted_booking_id)))) {
            unconfirmedAction.current = null;
            setError(null);
          }
          if (list.some(row => row.status === "offered" || row.status === "countered" || row.status === "accepted")) {
            setRequestDetail("ordinary");
            return;
          }
          try {
            const request = (await fetchMyRequests(signal)).find(row => row.id === requestId);
            if (!current() || signal.aborted) return;
            setRequestDetail(!request ? "error" : requestNeedsWheelchairVehicle(request) ? "wheelchair" : "ordinary");
          } catch {
            if (current() && !signal.aborted) setRequestDetail("error");
          }
        })
        .catch((e) => {
          if (!current() || signal.aborted || e?.name === "AbortError") return;
          setStatus("error");
        });
    },
    [requestId, generation]
  );

  useEffect(() => {
    load();
    return () => loading.current?.abort();
  }, [load]);

  // Мэтчинг — параллельно откликам. Любая ошибка (404 до деплоя, 403) → блок скрыт.
  useEffect(() => {
    if (!requestId) return;
    const ac = new AbortController();
    fetchMatchRides(requestId, ac.signal)
      .then((rides) => {
        if (!current() || ac.signal.aborted) return;
        setMatches(rides.items);
        setMatchesPartial(rides.partial);
        if (rides.items.length > 0) track("match_shown", { count: rides.items.length });
      })
      .catch(() => { if (current() && !ac.signal.aborted) { setMatches(null); setMatchesPartial(false); } });
    return () => ac.abort();
  }, [requestId, generation]);

  async function accept(response: ResponseItem) {
    if (response.wheelchair_vehicle_unconfirmed) return;
    if ((response.child_seat || response.child_restraint_request != null) &&
        (restraintCapability.state !== "on" || !canAcceptRestraintOffer(response))) return;
    const responseId = response.id;
    if (!current() || actionBusy.current) return;
    actionBusy.current = true;
    unconfirmedAction.current = null;
    const ac = new AbortController(); acting.current = ac;
    setAccepting(responseId);
    setError(null);
    try {
      const res = await acceptResponse(responseId, response.offer_version, ac.signal);
      if (!current() || ac.signal.aborted) return;
      navigate(`/trip/${res.booking_id}`);
    } catch (e) {
      if (!current()) return;
      if (e instanceof ApiError && e.code === "request_wheelchair_vehicle_unconfirmed") {
        setError(appText(...wheelchairUnavailableText));
        load();
        return;
      }
      if (e instanceof ApiError && e.code === "request_traveler_confirmation_required") {
        setTravelerFor(responseId);
        setAccepting(null);
        return;
      }
      // 409 бывает по разным причинам (водитель отозвал, торг закрыт, ход другой стороны, пассажир на паузе…) —
      // человеку нужно слово сервера, а не наша догадка про «рейс изменился». Своя фраза — только если слов нет.
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : e instanceof ApiError && e.status === 409
          ? appText("Рейс изменился или больше не подходит. Обнови отклики и выбери снова.", "Сәфәр үҙгәргән йәки бүтән тап килмәй. Яуаптарҙы яңыртып ҡабат һайла.")
          : appText("Не получилось принять. Попробуй снова.", "Ҡабул итеп булманы. Ҡабат ҡара.") // DRAFT
      );
      setAccepting(null);
      if (!(e instanceof ApiError) || e.status === 0 || e.status === 408 || e.status === 409 || e.status >= 500) {
        unconfirmedAction.current = { id: responseId, status: "accepted" };
        load();
      }
    } finally { if (acting.current === ac) actionBusy.current = false; }
  }

  /** Встречная цена пассажира: «а за 400 поедешь?». Ходят по очереди — сервер решает, чей ход. */
  async function sendCounter(r: ResponseItem) {
    const value = Number(counterPrice);
    if (r.wheelchair_vehicle_unconfirmed || !Number.isFinite(value) || value <= 0 || !current() || actionBusy.current) return;
    actionBusy.current = true;
    unconfirmedAction.current = null;
    const ac = new AbortController(); acting.current = ac;
    setBargaining(true);
    setError(null);
    try {
      await counterOffer(r.id, Math.round(value), "", ac.signal);
      if (!current() || ac.signal.aborted) return;
      setCounterFor(null);
      setCounterPrice("");
      load();
    } catch (e) {
      if (!current()) return;
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось предложить цену.", "Хаҡ тәҡдим итеп булманы.")
      );
      load();
    } finally {
      if (current()) setBargaining(false);
      if (acting.current === ac) actionBusy.current = false;
    }
  }

  /** Отказ от отклика — торг закрывается, водитель получит уведомление. */
  async function refuse(r: ResponseItem) {
    if (!current() || actionBusy.current) return;
    actionBusy.current = true;
    unconfirmedAction.current = null;
    const ac = new AbortController(); acting.current = ac;
    setDeclining(true);
    setError(null);
    try {
      await declineResponse(r.id, ac.signal);
    } catch (e) {
      if (!current() || ac.signal.aborted) return;
      if (!(e instanceof ApiError) || e.status === 0 || e.status === 408 || e.status >= 500) {
        unconfirmedAction.current = { id: r.id, status: "declined" };
      }
      setError(appText("Не получилось отказаться.", "Баш тартып булманы."));
    } finally {
      if (current() && !ac.signal.aborted) { setDeclining(false); load(); }
      if (acting.current === ac) actionBusy.current = false;
    }
  }

  return (
    <>
      <SubHeader
        title={appText("Отклики водителей", "Йөрөтөүселәр яуабы")}
        subtitle={status === "ready" && !wheelchairBlocked && items.some(item => item.status === "offered")
          ? appText("Выбери, с кем поедешь", "Кем менән барырыңды һайла") : undefined}
        onBack={() => navigate(-1)}
      />

      <button
        type="button"
        className="btn-soft"
        style={{ marginTop: 10 }}
        onClick={() => navigate(`/requests/${requestId}/edit`)}
      >
        <IconPencil size={17} /> {appText("Редактировать заявку", "Заявканы үҙгәртеү")}
      </button>

      {(status === "loading" || (status === "ready" && items.length === 0 && requestDetail === "loading")) && <LoadingList count={3} />}
      {(status === "error" || (status === "ready" && requestDetail === "error")) && <ErrorState onRetry={load} />}
      {status === "ready" && items.length > 0 && requestDetail === "wheelchair" && <RequestWheelchairNotice />}
      {status === "ready" &&
        (items.length === 0 ? (requestDetail === "wheelchair" || requestDetail === "ordinary") && (
          <div className="state">
            <div className="state__icon"><IconClock size={34} /></div>
            <h2>{appText("Пока нет откликов", "Әле яуап юҡ")}</h2>
            {wheelchairBlocked ? <RequestWheelchairNotice /> : (
              <p>{appText("Водители ещё думают. Мы сообщим, как только кто-то предложит поездку.", "Йөрөтөүселәр уйлай әле. Кемдер тәҡдим итһә, хәбәр итәбеҙ.")}</p>
            )}
          </div>
        ) : (
          <div className="list">
            {items.map((r) => {
              const isAccepted = r.status === "accepted";
              const bookingId = r.accepted_booking_id;
              const canOpenBooking = isResponseBookingId(bookingId);
              const wheelchairBlocked = r.wheelchair_vehicle_unconfirmed === true;
              const isOffered = r.status === "offered" || (wheelchairBlocked && r.status === "countered");
              return (
                <div key={r.id} className="offer-card">
                  <div className="offer-card__top">
                    <span className="ride-card__avatar" aria-hidden>
                      {(r.driver_name || "?").trim().charAt(0).toUpperCase()}
                    </span>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div className="ride-card__driver-name">{r.driver_name}</div>
                      <div className="ride-card__driver-sub">
                        <IconStar size={13} />{" "}
                        {r.driver_rating != null
                          ? r.driver_rating.toFixed(1)
                          : appText("новый", "яңы")}
                      </div>
                    </div>
                    <div className="ride-card__price">
                      {priceLabel(r.current_price || r.price, ru)}
                    </div>
                  </div>
                  {r.comment && <p className="offer-card__comment">{r.comment}</p>}

                  {/* Торг: дорожка ходов + чей сейчас ход. Один ход — дорожка не рисуется. */}
                  <ResponseRouteNote response={r} />
                  <ResponseRestraintPromise response={r} />
                  {(r.child_seat || r.child_restraint_request != null) && <RestraintOfferStatus capability={restraintCapability} />}
                  <BargainTrail
                    history={parseBargainHistory(r.bargain_history)}
                    mine="passenger"
                    rounds={isOffered && !wheelchairBlocked ? r.bargain_rounds : undefined}
                  />
                  {isOffered && (wheelchairBlocked ? <RequestWheelchairNotice /> : (
                    <span
                      className={"bargain-turn" + (r.can_accept || r.can_counter ? " bargain-turn--mine" : "")}
                    >
                      {r.can_confirm_traveler ? (
                        appText("Подтверди, кто едет", "Кем барғанын раҫла")
                      ) : r.can_accept || r.can_counter ? (
                        <>
                          <IconBolt size={14} /> {appText("Твой ход", "Һинең сират")}
                        </>
                      ) : (
                        appText("Ход водителя — ждём ответа", "Йөрөтөүсе сираты — яуап көтәбеҙ")
                      )}
                    </span>
                  ))}

                  {isAccepted ? (
                    <div className="offer-card__accepted">
                      <IconCheck size={18} /> {appText("Принят", "Ҡабул ителгән")}
                      {(canOpenBooking || (!wheelchairBlocked && r.can_confirm_traveler)) && <button type="button" className="btn-soft" disabled={busy} onClick={() => {
                        if (!current() || actionBusy.current) return;
                        if (canOpenBooking) navigate(`/trip/${bookingId}`);
                        else setTravelerFor(r.id);
                      }}>
                        {appText("Открыть бронь", "Бронде асыу")}
                      </button>}
                    </div>
                  ) : !isOffered ? (
                    <p className="bargain-turn">
                      {r.status === "declined"
                        ? appText("Торг закрыт: по цене не сошлись", "Һатыулашыу ябыҡ: хаҡ буйынса килешмәнек")
                        : r.status === "withdrawn"
                        ? appText("Отклик отозван", "Яуап кире алынды")
                        : r.status === "expired"
                        ? appText("Заявка закрылась — человек уже уехал", "Заявка ябылған — кеше киткән инде")
                        : appText("Отклик закрыт", "Яуап ябылған")}
                    </p>
                  ) : wheelchairBlocked ? null : counterFor === r.id ? (
                    <div style={{ marginTop: 12 }}>
                      <label className="field">
                        <span className="field__label">{appText("Твоя цена, ₽", "Һинең хаҡ, һ")}</span>
                        <input
                          className="field__input"
                          type="number"
                          inputMode="numeric"
                          min={0}
                          value={counterPrice}
                          onChange={(e) => setCounterPrice(e.target.value)}
                          placeholder={String(r.current_price || r.price)}
                        />
                      </label>
                      <div className="act-card__actions" style={{ marginTop: 10 }}>
                        <button
                          type="button"
                          className="btn-primary"
                          onClick={() => sendCounter(r)}
                          disabled={busy || !counterPrice}
                        >
                          {bargaining
                            ? appText("Отправляем…", "Ебәрәбеҙ…")
                            : appText("Предложить", "Тәҡдим итеү")}
                        </button>
                        <button
                          type="button"
                          className="btn-ghost"
                          disabled={busy}
                          onClick={() => {
                            setCounterFor(null);
                            setCounterPrice("");
                          }}
                        >
                          {appText("Отмена", "Баш тартыу")}
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="act-card__actions" style={{ marginTop: 12 }}>
                      <button
                        type="button"
                        className="btn-primary"
                        onClick={() => r.can_confirm_traveler ? setTravelerFor(r.id) : accept(r)}
                        disabled={busy || (!r.can_accept && !r.can_confirm_traveler) ||
                          ((r.child_seat || r.child_restraint_request != null) &&
                            (restraintCapability.state !== "on" || !canAcceptRestraintOffer(r)))}
                      >
                        {accepting === r.id
                          ? appText("Принимаем…", "Ҡабул итәбеҙ…")
                          : appText("Поехать с ним", "Уның менән барырға")}
                      </button>
                      {r.can_counter && (
                        <button
                          type="button"
                          className="btn-soft"
                          disabled={busy}
                          onClick={() => {
                            if (!current() || actionBusy.current) return;
                            setCounterFor(r.id);
                            setCounterPrice(String(r.current_price || r.price));
                            setError(null);
                          }}
                        >
                          {appText("Своя цена", "Үҙ хаҡым")}
                        </button>
                      )}
                    </div>
                  )}

                  {!wheelchairBlocked && travelerFor === r.id && <RequestTravelerForm key={`${ownerKey}:${r.id}`}
                    responseId={r.id} generation={generation} onClose={() => setTravelerFor(null)}
                    onAccepted={(bookingId) => { if (current()) navigate(`/trip/${bookingId}`); }} />}

                  {isOffered && (wheelchairBlocked || counterFor !== r.id) && (
                    <button
                      type="button"
                      className="link-btn"
                      style={{ marginTop: 8 }}
                      disabled={busy}
                      onClick={() => refuse(r)}
                    >
                      {appText("Отказаться", "Баш тартыу")}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        ))}

      {error && <div className="auth__error" role="alert">{error}</div>}

      {/* Мэтчинг: готовые поездки по маршруту заявки. Эндпоинта нет/ошибка → блок скрыт. */}
      {status === "ready" && requestDetail === "ordinary" && !wheelchairBlocked && matches !== null && (
        <>
          <h2 className="section-title">
            {appText("Подходящие поездки", "Тап килгән сәфәрҙәр")}
          </h2>
          {matches.length === 0 ? !matchesPartial && (
            <div className="state" style={{ paddingTop: 8 }}>
              <div className="state__icon">
                <IconClock size={30} />
              </div>
              <p>
                {appText(
                  "Пока нет совпадений — как появятся, покажем.",
                  "Әлегә тап килгәне юҡ — булыу менән күрһәтербеҙ."
                )}
              </p>
            </div>
          ) : (
            <div className="list">
              {matches.map((r, i) => (
                <button
                  key={r.id}
                  type="button"
                  className="ride-card-btn"
                  onClick={() => setOpenedRide(r)}
                >
                  <RideCard ride={r} index={i} />
                </button>
              ))}
            </div>
          )}
          {matchesPartial && <PartialFeedNotice empty={matches.length === 0} />}
        </>
      )}

      {/* Шторка поездки — тап по совпадению → бронь (как на витрине). */}
      {openedRide && <RideSheet ride={openedRide} onClose={() => setOpenedRide(null)} />}
    </>
  );
}
