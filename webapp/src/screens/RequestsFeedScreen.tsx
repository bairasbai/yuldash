// ================================================================
//  Лента заявок пассажиров для водителя (GET /requests/feed).
//  Отклик на заявку (POST /requests/{id}/respond) — цена + комментарий.
//  Водительская зона, но по контракту requests.py — доступна вошедшим.
// ================================================================
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { useAuth } from "../auth/AuthProvider";
import { getFeatures, useFeatures } from "../features";
import { isRideCategoryOpen } from "../featureRules";
import AlertDialog from "../components/AlertDialog";
import { ApiError, getSessionGeneration, isAccountSession, API_BASE } from "../api/client";
import {
  fetchRequestsFeed,
  fetchMyResponses,
  withdrawResponse,
  respondToRequest,
  fetchChildRestraintOffer,
  type ChildRestraintOfferPreview,
  type RequestFeedItem,
} from "../api/requests";
import { fetchDriverRides } from "../api/driver";
import { requestPassengerAvatar } from "../utils/requestPassengerAvatar";
import { serverDate } from "../utils/serverTime";
import { LoadingList, ErrorState } from "../components/States";
import { useSheetExit } from "../components/useSheetExit";
import { SubHeader } from "./ConsentsScreen";
import { IconRequest } from "../components/Icons";
import { RequestFeedIcon, type RequestFeedIconName } from "../components/RequestFeedIcon";
import { RequestFeedPassengerAvatar } from "../components/RequestFeedPassengerAvatar";
import { AmenityIcon } from "../components/amenityIcons";
import { BookingSegmentNote } from "../components/PickupStopChoice";
import { dayMonthClock, formatWhen, parseWholeRubles, pluralRu, rideshareFareLabel, routeCityNames } from "../utils/format";
import { useScrollMemory } from "../utils/useScrollMemory";
import { track } from "../analytics";
import PartialFeedNotice from "../components/PartialFeedNotice";
import { BookingChildRestraintSummary } from "../components/BookingChildRestraint";
import { RestraintOfferStatus, useRestraintOfferCapability } from "../components/RequestChildRestraint";
import { validChildRestraintCount } from "../utils/childRestraint";
import RequestWheelchairNotice from "../components/RequestWheelchairNotice";
import { requestNeedsWheelchairVehicle, requestWheelchairLabels } from "../utils/requestWheelchair";

const PREF_LABEL: Record<string, [string, string]> = {
  women: ["Только женщины", "Тик ҡатын-ҡыҙ"],
  child: ["Детское кресло", "Балалар ултырғысы"],
  pets: ["С животным", "Хайуан менән"],
  wheelchair: ["Коляска", "Коляска"],
  baggage: ["Багаж", "Йөк"],
  nosmoke: ["Без курения", "Тәмәке тартмаҫҡа"],
  ac: ["Кондиционер", "Кондиционер"],
};

const CATEGORIES: Record<string, [string, string]> = {
  urgent: ["Срочно", "Ашығыс"],
  hospital: ["В больницу", "Дауаханаға"],
  parcel: ["Посылка", "Бандероль"],
  cargo: ["Груз", "Йөк"],
};

/** По сколько заявок добавляем за раз («Показать ещё»). */
const PAGE = 30;
type FeedFilter = "all" | "along" | "today";

type Withdrawal = {
  item: RequestFeedItem;
  responseId: number;
  userId: number;
  owner: string;
  controller?: AbortController;
};

function validRequestId(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value > 0 && value <= 2_147_483_647;
}

export default function RequestsFeedScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [status, setStatus] = useState<"loading" | "error" | "ready">("loading");

  // Позиция в ленте заявок переживает переход к заявке и обратно.
  useScrollMemory("requests", status === "ready");
  const [items, setItems] = useState<RequestFeedItem[]>([]);
  const [partial, setPartial] = useState(false);
  /** Сколько заявок показано сейчас — растёт по кнопке «Показать ещё». */
  const [shown, setShown] = useState(PAGE);
  const [respondTo, setRespondTo] = useState<RequestFeedItem | null>(null);
  const selectedRequest = respondTo && items.find(item => item.id === respondTo.id);
  const features = useFeatures();
  const [filter, setFilter] = useState<FeedFilter>("all");
  const onRoute = filter === "along";
  const [hasOwnRides, setHasOwnRides] = useState<boolean | null>(null);
  const generation = getSessionGeneration();
  const { user } = useAuth();
  const owner = JSON.stringify([generation, user?.id, user?.role]);
  const feedOwner = useRef<string | null>(null);
  const activeWithdrawal = useRef<Withdrawal | null>(null);
  const [withdrawal, setWithdrawal] = useState<Withdrawal | null>(null);
  const [withdrawing, setWithdrawing] = useState(false);
  const [withdrawError, setWithdrawError] = useState("");
  const [notice, setNotice] = useState<{ owner: string; message: string } | null>(null);
  const loading = useRef<AbortController | null>(null);
  const mounted = useRef(true);

  const load = useCallback(() => {
    loading.current?.abort();
    feedOwner.current = null;
    activeWithdrawal.current?.controller?.abort();
    activeWithdrawal.current = null;
    setWithdrawal(null); setWithdrawError(""); setWithdrawing(false);
    const ac = new AbortController(); loading.current = ac;
    const signal = ac.signal;
    setStatus("loading");
    setItems([]); setPartial(false); setHasOwnRides(null); setShown(PAGE); setRespondTo(null);
    fetchRequestsFeed(signal, onRoute)
      .then((list) => {
        if (!mounted.current || signal.aborted || generation !== getSessionGeneration()) return;
        feedOwner.current = owner;
        setItems(list.items);
        setPartial(list.partial);
        setStatus("ready");
        if (onRoute && !list.partial && list.items.length === 0) {
          fetchDriverRides("active", signal).then(rides => {
            if (mounted.current && !signal.aborted && generation === getSessionGeneration()) {
              // Older active-list responses omit status, as on Android.
              setHasOwnRides(rides.some(ride => (ride.status || "active") === "active"));
            }
          }).catch(() => {}); // An unavailable list cannot establish that the driver has no rides.
        }
      })
      .catch((e) => {
        if (!mounted.current || signal.aborted || generation !== getSessionGeneration() || e?.name === "AbortError") return;
        setStatus("error");
      });
  }, [onRoute, generation, owner]);

  useEffect(() => {
    mounted.current = true;
    setNotice(null);
    load();
    return () => {
      mounted.current = false;
      loading.current?.abort();
      activeWithdrawal.current?.controller?.abort();
      activeWithdrawal.current = null;
      feedOwner.current = null;
    };
  }, [load]);

  function openWithdrawal(item: RequestFeedItem) {
    if (!mounted.current || generation !== getSessionGeneration() || owner !== feedOwner.current ||
        activeWithdrawal.current || item.responded !== true || !validRequestId(item.id) || !validRequestId(item.my_response_id) ||
        !user || !isAccountSession({ generation, userId: user.id })) return;
    const target = { item, responseId: item.my_response_id, userId: user.id, owner };
    activeWithdrawal.current = target;
    setWithdrawal(target); setWithdrawError(""); setNotice(null);
  }

  function dismissWithdrawal(target: Withdrawal) {
    if (activeWithdrawal.current !== target || target.controller) return;
    activeWithdrawal.current = null;
    setWithdrawal(null); setWithdrawError("");
  }

  async function confirmWithdrawal(target: Withdrawal) {
    const account = { generation, userId: target.userId };
    const current = () => mounted.current && activeWithdrawal.current === target &&
      target.owner === feedOwner.current && isAccountSession(account);
    if (!current() || target.controller) return;
    const ac = new AbortController();
    const access = { ...account, isCurrent: current };
    target.controller = ac;
    setWithdrawing(true); setWithdrawError("");
    const withdrawn = appText("Отклик отозван", "Яуап кире алынды");
    const accepted = appText("Пассажир уже принял отклик — отозвать нельзя.", "Пассажир яуапты ҡабул иткән — кире алып булмай.");
    function finish(message: string) {
      load();
      setNotice({ owner, message });
    }
    try {
      try {
        const result = await withdrawResponse(target.responseId, ac.signal, access);
        if (!current()) return;
        if (result?.ok === true) { finish(withdrawn); return; }
      } catch (error) {
        if (!current()) return;
        if (error instanceof ApiError && error.status === 409) {
          const message = error.code === "response_already_accepted" ? accepted :
            error.message || appText("Состояние изменилось — обнови экран.", "Хәл үҙгәргән — экранды яңырт.");
          finish(message); return;
        }
        if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 408) {
          if (error.status === 401) {
            setWithdrawError(appText("Сессия истекла. Войди заново.", "Сессия бөттө. Яңынан ин."));
            return;
          }
          setWithdrawError(error.message || appText("Не удалось отозвать. Проверь сеть и повтори.", "Кире алып булманы. Сетте тикшереп ҡабатла."));
          return;
        }
      }

      // A lost reply may follow a committed DELETE. Only the driver's exact stored response can settle it.
      const history = await fetchMyResponses(ac.signal, access).catch(() => null);
      if (!current()) return;
      const validList = Array.isArray(history) && history.every(row =>
        row !== null && typeof row === "object" && !Array.isArray(row));
      const matches = validList ? history.filter(row => row.id === target.responseId) : [];
      const row = matches.length === 1 && matches[0].request_id === target.item.id ? matches[0] : null;
      if (row?.status === "withdrawn") { finish(withdrawn); return; }
      if (row?.status === "accepted") { finish(accepted); return; }
      setWithdrawError(appText("Не удалось подтвердить отзыв. Проверь сеть и повтори.", "Яуаптың кире алыныуын раҫлап булманы. Сетте тикшереп ҡабатла."));
    } finally {
      if (current()) { target.controller = undefined; setWithdrawing(false); }
    }
  }

  function selectFilter(next: FeedFilter) {
    setFilter(next);
    setShown(PAGE);
  }
  const today = new Date().toDateString();
  const visibleItems = filter === "today"
    ? items.filter(item => serverDate(item.desired_at)?.toDateString() === today)
    : onRoute ? items.filter(item => item.matched_ride_id != null) : items;

  function emptyMessage(): [string, string] {
    if (items.length > 0) return [
      appText("Подходящих заявок нет", "Ярашлы заявкалар юҡ"),
      appText("Попробуй другой фильтр.", "Башҡа фильтрҙы һайлап ҡара."),
    ];
    if (!onRoute) return [
      appText("Заявок пока нет", "Әлегә заявкалар юҡ"),
      appText("Здесь появятся заявки пассажиров.", "Бында пассажир заявкалары күренер"),
    ];
    if (hasOwnRides === false) return [
      appText("Нет опубликованных рейсов", "Баҫтырылған сәфәрҙәр юҡ"),
      appText("Опубликуй рейс или выбери все заявки для отдельной поездки.", "Сәфәр баҫтыр йәки айырым сәфәр өсөн бөтә заявкаларҙы һайла."),
    ];
    return [
      appText("По твоим маршрутам заявок пока нет", "Һинең юлдарың буйынса әлегә заявкалар юҡ"),
      appText("Проверяем опубликованные остановки, день и свободные места. Можно выбрать все заявки.", "Баҫтырылған туҡталыштарҙы, көндө һәм буш урындарҙы тикшерәбеҙ. Бөтә заявкаларҙы һайларға була."),
    ];
  }
  const [emptyTitle, emptyDetail] = emptyMessage();

  return (
    <>
      <SubHeader
        title={appText("Заявки пассажиров", "Пассажир заявкалары")}
        subtitle={appText("Отзовись — предложи свою цену", "Яуап бир — хаҡыңды тәҡдим ит")}
        onBack={() => navigate(-1)}
      />

      <p className="sheet__note">{onRoute
        ? appText("Посадка и высадка идут по порядку остановок твоего рейса.", "Ултырыу һәм төшөү һинең сәфәр туҡталыштары тәртибендә.")
        : appText("Сначала — те, кто действительно по пути.", "Тәүҙә — ысынлап юл ыңғайында булғандар.")}</p>
      <div className="afilter-row" role="group" aria-label={appText("Фильтр заявок", "Заявкалар фильтры")}>
        {([
          ["all", appText("Все", "Бөтәһе")],
          ["along", appText("По пути", "Юл ыңғайында")],
          ["today", appText("Сегодня", "Бөгөн")],
        ] as const).map(([value, label]) => (
          <button key={value} type="button" className={"afilter" + (filter === value ? " is-on" : "")}
            aria-pressed={filter === value} onClick={() => selectFilter(value)}>
            {label}
          </button>
        ))}
      </div>

      {notice?.owner === owner && <p className="notice" role="status">{notice.message}</p>}
      {status === "loading" && <LoadingList count={4} />}
      {status === "error" && <ErrorState onRetry={load}
        title={appText("Не удалось загрузить заявки. Проверь сеть.", "Заявкаларҙы йөкләп булманы. Сетте тикшер.")}
        hint="" retryLabel={appText("Повторить", "Ҡабатлау")} />}
      {status === "ready" &&
        (visibleItems.length === 0 ? (
          <div className="state">
            {partial ? <PartialFeedNotice empty /> : (
              <>
                <div className="state__icon"><IconRequest size={34} /></div>
                <h2>{emptyTitle}</h2>
                <p>{emptyDetail}</p>
              </>
            )}
            {filter !== "all" && <button type="button" className="btn-soft" onClick={() => selectFilter("all")}>{appText("Все заявки", "Бөтә заявкалар")}</button>}
          </div>
        ) : (
          <div>
            {/* Сервер отдаёт до 200 заявок. Рисуем частями — иначе дешёвый телефон
                строит две сотни карточек сразу и подвисает. */}
            {visibleItems.slice(0, shown).map((it, i) => {
              const photo = it.passenger_avatar ? requestPassengerAvatar(it.passenger_avatar, API_BASE, window.location.href) : undefined;
              const matched = validRequestId(it.matched_ride_id);
              const rideCities = routeCityNames(it.matched_ride_from_city, it.matched_ride_to_city);
              const rideTime = dayMonthClock(it.matched_ride_depart_at);
              const desiredTime = dayMonthClock(it.desired_at);
              const seats = Math.max(1, it.seats || 1);
              const count = it.passenger_rating_count ?? 0;
              const rating = it.passenger_rating;
              const hasRating = typeof rating === "number" && Number.isFinite(rating) && count > 0;
              const category = it.category ?? "";
              const [categoryRu, categoryBa] = Object.prototype.hasOwnProperty.call(CATEGORIES, category)
                ? CATEGORIES[category] : ["Обычная", "Ғәҙәти"];
              const metrics: { label: string; value: string | number; icon: RequestFeedIconName; description?: string }[] = [
                { label: appText("Мест", "Урын"), value: seats, icon: "EventSeat",
                  description: appText(`${seats} ${pluralRu(seats, "место", "места", "мест")}`, `${seats} урын`) },
                { label: appText("Бюджет", "Бюджет"), value: it.max_price != null && it.max_price > 0
                  ? rideshareFareLabel(it.max_price) : appText("Договоримся", "Килешербеҙ"), icon: "Payments" },
                { label: appText("По прямой", "Тура юлдан"), value: it.distance_km != null && Number.isFinite(it.distance_km)
                  ? `≈ ${it.distance_km.toFixed(it.distance_km < 10 ? 1 : 0)} км` : appText("Не рассчитано", "Иҫәпләнмәгән"), icon: "Route" },
                { label: appText("Категория", "Төр"), value: appText(categoryRu, categoryBa), icon: "Badge" },
              ];
              const prefs = Array.isArray(it.prefs) ? it.prefs.filter(key => Object.prototype.hasOwnProperty.call(PREF_LABEL, key)) : [];
              const wheelchairBlocked = requestNeedsWheelchairVehicle(it);
              if (it.wheelchair_type && !prefs.includes("wheelchair")) prefs.push("wheelchair");
              return <article key={it.id} className="ride-card request-card" style={{ animationDelay: `${Math.min(i, 6) * 40}ms` }}>
                <header className="request-card__head">
                  <h2>{routeCityNames(it.from_city, it.to_city)}</h2>
                  <p>{desiredTime ? <><RequestFeedIcon name="Schedule" size={17} />{desiredTime}</>
                    : appText("Время по договорённости", "Ваҡытты килешеп")}</p>
                  {it.detour_km != null && <span className={"request-card__detour" + (matched ? " is-along" : "")}>
                    <RequestFeedIcon name={matched ? "CheckCircle" : "AltRoute"} size={17} />
                    {matched ? appText(`По пути · крюк ≈ ${it.detour_km} км`, `Юл ыңғайында · урау ≈ ${it.detour_km} км`)
                      : appText(`Крюк ≈ ${it.detour_km} км`, `Урау ≈ ${it.detour_km} км`)}
                  </span>}
                </header>
                {matched && <>
                  <div className="request-card__ride">
                    <strong>{rideCities ? appText(`Рейс: ${rideCities}`, `Сәфәр: ${rideCities}`) : appText("Рейс", "Сәфәр")}</strong>
                    {rideTime && <p>{appText(`Выезд рейса: ${rideTime}`, `Сәфәрҙең юлға сығыуы: ${rideTime}`)}</p>}
                    <BookingSegmentNote pickupStop={it.matched_pickup_stop} dropoffStop={it.matched_dropoff_stop}
                      rideHasStops from={it.matched_ride_from_city?.trim()} to={it.matched_ride_to_city?.trim()}
                      segmentLabel={appText("Участок", "Юл өлөшө")} />
                    <p>{appText("Время посадки уточни в чате.", "Ултырыу ваҡытын чатта асыҡла.")}</p>
                  </div>
                  {it.matched_segment_price != null && <p className="request-card__fare">
                    {appText(`Участок заявки: ${rideshareFareLabel(it.matched_segment_price)} за место`,
                      `Заявка участкаһы: бер урын ${rideshareFareLabel(it.matched_segment_price)}`)}
                  </p>}
                </>}
                <div className="request-card__metrics">
                  {metrics.map(({ label, value, icon, description }) => (
                    <div className="request-card__metric" key={label} role="group" aria-label={description ?? label}>
                      <RequestFeedIcon name={icon} size={20} /><strong>{value}</strong><span>{label}</span>
                    </div>
                  ))}
                </div>
                <div className="request-card__passenger">
                  <RequestFeedPassengerAvatar key={photo} src={photo} name={it.passenger_name || ""} />
                  <div className="request-card__name"><strong>{it.passenger_name}</strong>
                    <span>{hasRating
                      ? `★ ${rating.toFixed(1)} · ` + appText(`${count} ${pluralRu(count, "оценка", "оценки", "оценок")}`, `${count} баһа`)
                      : appText("Новый пассажир", "Яңы пассажир")}</span>
                  </div>
                  {it.passenger_verified === true && <span className="request-card__verified">
                    <RequestFeedIcon name="Verified" size={16} />{appText("Проверен", "Тикшерелгән")}
                  </span>}
                </div>
                {it.comment?.trim() && <p className="request-card__comment">{it.comment}</p>}
                {prefs.length > 0 && <div className="request-card__prefs">
                  {prefs.map(key => <span className="badge badge--mint" key={key}>
                    {key === "nosmoke" ? <RequestFeedIcon name="SmokeFree" size={14} />
                      : <AmenityIcon amenity={key === "wheelchair" ? "accessible" : key} size={14} />}
                    {appText(...(key === "wheelchair" && it.wheelchair_type
                      ? requestWheelchairLabels[it.wheelchair_type] ?? PREF_LABEL[key] : PREF_LABEL[key]))}
                  </span>)}
                </div>}
                {wheelchairBlocked && <RequestWheelchairNotice />}
                {it.responded === true ? <div className="request-feed__response">
                  <span className="request-feed__sent"><RequestFeedIcon name="CheckCircle" size={18} />{appText("Отклик отправлен", "Яуап ебәрелде")}</span>
                  {validRequestId(it.id) && validRequestId(it.my_response_id) &&
                    <button type="button" className="btn-ghost danger-text" onClick={() => openWithdrawal(it)}>
                      {appText("Отозвать", "Кире алыу")}
                    </button>}
                </div> : !wheelchairBlocked && <button type="button" className="btn-primary request-card__offer" onClick={() => setRespondTo(it)}>
                  {appText("Предложить поездку", "Сәфәр тәҡдим итеү")}
                </button>}
              </article>;
            })}

            {visibleItems.length > shown && (
              <button
                type="button"
                className="btn-soft show-more"
                onClick={() => setShown((n) => n + PAGE)}
              >
                {appText(
                  `Показать ещё · осталось ${visibleItems.length - shown}`,
                  `Тағы күрһәтергә · ${visibleItems.length - shown} ҡалды`
                )}
              </button>
            )}
          </div>
        ))}

      {status === "ready" && partial && visibleItems.length > 0 && <PartialFeedNotice />}

      {withdrawal?.owner === owner && <AlertDialog modal panelClassName="request-withdraw-dialog"
        title={appText("Отозвать отклик?", "Яуапты кире аларғамы?")}
        descriptionId="request-feed-withdraw-description"
        text={appText(`Пассажир больше не увидит твой отклик на «${withdrawal.item.from_city} → ${withdrawal.item.to_city}».`,
          `Пассажир «${withdrawal.item.from_city} → ${withdrawal.item.to_city}» яуабыңды башҡа күрмәйәсәк.`)}
        dismiss={{ label: appText("Оставить", "Ҡалдырыу"), tone: "muted", disabled: withdrawing, onClick: () => dismissWithdrawal(withdrawal) }}
        confirm={{ label: withdrawing ? appText("Отзываем…", "Кире алабыҙ…") : appText("Отозвать", "Кире алыу"),
          tone: "danger", disabled: withdrawing, onClick: () => confirmWithdrawal(withdrawal) }}
        onClose={() => dismissWithdrawal(withdrawal)}
      >
        {withdrawError && <p className="auth__error" role="alert">{withdrawError}</p>}
      </AlertDialog>}
      {selectedRequest && !requestNeedsWheelchairVehicle(selectedRequest) && isRideCategoryOpen(selectedRequest.category, features) && (
        <RespondSheet
          key={`${generation}:${selectedRequest.id}`}
          item={selectedRequest}
          onClose={() => setRespondTo(null)}
          onRefresh={load}
          onDone={(id) => {
            // Шторку не убираем: она уходит сама и по концу движения зовёт onClose.
            setItems((prev) =>
              prev.map((x) =>
                x.id === selectedRequest.id ? { ...x, responded: true, my_response_id: id } : x
              )
            );
          }}
        />
      )}
    </>
  );
}

/**
 * Нижняя шторка отклика. «Отправить отклик» (при успехе), тап по затемнению уводят её вниз
 * (useSheetExit); `onClose` убирает шторку со страницы, когда она ушла. Во время ухода отправка
 * заперта: отклик из уходящей шторки не уходит.
 */
export function RespondSheet({
  item,
  onClose,
  onDone,
  onRefresh,
}: {
  item: RequestFeedItem;
  /** Шторка уже уехала — убери её со страницы. */
  onClose: () => void;
  /** Сервер принял отклик — обнови ленту (шторка уходит сама). */
  onDone: (responseId: number) => void;
  onRefresh?: () => void;
}) {
  const { appText, lang } = useLang();
  const generation = getSessionGeneration();
  const [price, setPrice] = useState("");
  const priceErrorId = useId();
  const offerPrice = price.trim() ? parseWholeRubles(price, 1_000_000) : 0;
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tripChoice, setTripChoice] = useState<"ride" | "separate" | null>(null);
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [wheelchairRejected, setWheelchairRejected] = useState(false);
  const wheelchairBlocked = wheelchairRejected || requestNeedsWheelchairVehicle(item);
  const restraintCapability = useRestraintOfferCapability();
  const restraintRequired = item.child_seat === true || item.child_restraint_request != null;
  const restraintDetails = restraintRequired && validChildRestraintCount(item.child_restraint_request) &&
    item.child_restraint_request.seats + item.child_restraint_request.boosters > 0;
  const restraintScope = JSON.stringify([generation, item.id, tripChoice, item.matched_ride_id, offerPrice, item.child_restraint_request]);
  const [restraintPreview, setRestraintPreview] = useState<{ scope: string; data: ChildRestraintOfferPreview } | null>(null);
  const [restraintConsent, setRestraintConsent] = useState<{ scope: string; version: string } | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const preview = restraintPreview?.scope === restraintScope ? restraintPreview.data : null;
  const restraintAccepted = preview !== null && restraintConsent?.scope === restraintScope && restraintConsent.version === preview.version;
  useEffect(() => {
    const ac = new AbortController();
    setRestraintPreview(null); setRestraintConsent(null); setPreviewError(null);
    if (wheelchairBlocked || !restraintRequired || !restraintDetails || restraintCapability.state !== "on" ||
        tripChoice !== "ride" || !item.matched_ride_id || offerPrice === null) return () => ac.abort();
    fetchChildRestraintOffer(item.id, item.matched_ride_id, offerPrice, ac.signal).then(data => {
      if (ac.signal.aborted || generation !== getSessionGeneration()) return;
      if (data.ride_id !== item.matched_ride_id || data.price !== offerPrice || typeof data.version !== "string" ||
          !data.version || typeof data.vehicle !== "string" || !validChildRestraintCount(data.child_restraint_request) ||
          data.child_restraint_request.seats !== item.child_restraint_request?.seats ||
          data.child_restraint_request.boosters !== item.child_restraint_request?.boosters) throw new Error("Changed restraint offer");
      setRestraintPreview({ scope: restraintScope, data });
    }).catch(e => {
      if (!ac.signal.aborted) setPreviewError(e instanceof ApiError && e.message ? e.message : appText(
        "Не удалось проверить устройства и машину. Повтори проверку.", "Ҡулайламаларҙы һәм машинаны тикшереп булманы. Ҡабат тикшер."));
    });
    return () => ac.abort();
  }, [restraintScope, restraintCapability.state, restraintDetails, restraintRequired, previewAttempt, lang, wheelchairBlocked]);
  const mounted = useRef(true);
  const inFlight = useRef(false);
  const requestAbort = useRef<AbortController | null>(null);
  const identity = useRef(`${generation}:${item.id}`);
  const sheetRef = useRef<HTMLDivElement>(null);
  const exit = useSheetExit(onClose, sheetRef);
  const matched = !!item.matched_ride_id && !!item.matched_ride_from_city && !!item.matched_ride_to_city &&
    !!item.matched_ride_depart_at && !!item.matched_pickup_stop && !!item.matched_dropoff_stop;
  useEffect(() => {
    mounted.current = true;
    const key = `${generation}:${item.id}`;
    if (identity.current !== key) {
      inFlight.current = false;
      identity.current = key; setTripChoice(null); setNeedsRefresh(false); setPrice(""); setComment(""); setError(null); setBusy(false);
      setWheelchairRejected(false);
    }
    return () => { mounted.current = false; requestAbort.current?.abort(); };
  }, [generation, item.id]);

  async function submit() {
    if (wheelchairBlocked || offerPrice === null || exit.leaving || inFlight.current || !mounted.current || generation !== getSessionGeneration() ||
        identity.current !== `${generation}:${item.id}` || !isRideCategoryOpen(item.category, getFeatures())) return;
    if (matched && tripChoice === null) {
      setError(appText("Выбери свой рейс или отдельную поездку.", "Үҙ сәфәреңде йәки айырым сәфәрҙе һайла.")); return;
    }
    if (restraintRequired && (!restraintAccepted || !preview || tripChoice !== "ride" || restraintCapability.state !== "on")) return;
    inFlight.current = true;
    const ac = new AbortController(); requestAbort.current = ac;
    setBusy(true);
    setError(null);
    try {
      const res = await respondToRequest(
        item.id,
        offerPrice,
        comment.trim(),
        matched && tripChoice === "ride" ? item.matched_ride_id! : undefined,
        ac.signal,
        restraintRequired && preview ? { child_restraint_confirmed: true, child_restraint_offer_version: preview.version } : undefined,
      );
      if (!mounted.current || ac.signal.aborted || generation !== getSessionGeneration()) return;
      track("respond_request");
      onDone(res.id);
      inFlight.current = false;
      exit.close(); // кнопка остаётся «Отправляем…» (busy не сбрасываем), пока шторка уходит
    } catch (e) {
      if (!mounted.current || ac.signal.aborted || generation !== getSessionGeneration()) return;
      if (e instanceof ApiError && e.code === "request_wheelchair_vehicle_unconfirmed") {
        setWheelchairRejected(true);
        setNeedsRefresh(true);
        setBusy(false);
        return;
      }
      // 409 бывает по разным причинам (рейс не подходит, заявка закрыта, пассажир на паузе, отклик уже
      // отправлен с другим рейсом) — показываем слово сервера. Выбор рейса не запираем: сервер каждый
      // раз проверяет заново, а «Обновить заявки» даёт свежие данные. Выбор снимаем — выбрать надо осознанно.
      const conflict = e instanceof ApiError && e.status === 409 && tripChoice === "ride";
      if (restraintRequired) { setRestraintConsent(null); setRestraintPreview(null); setPreviewAttempt(value => value + 1); }
      if (conflict) { setNeedsRefresh(true); setTripChoice(null); }
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : conflict
          ? appText("Рейс изменился или больше не подходит. Обнови заявки и выбери снова.", "Сәфәр үҙгәргән йәки бүтән тап килмәй. Заявкаларҙы яңыртып ҡабат һайла.")
          : appText("Не получилось. Попробуй снова.", "Булманы. Ҡабат ҡара.") // DRAFT
      );
      setBusy(false);
    } finally {
      if (requestAbort.current === ac) inFlight.current = false;
    }
  }

  return exit.portal(
    <div className={exit.backdropClass} onClick={exit.close} role="presentation">
      <div
        ref={sheetRef}
        className="sheet"
        onClick={(e) => e.stopPropagation()}
        onAnimationEnd={exit.onAnimationEnd}
        {...exit.dialogProps}
        aria-labelledby={exit.titleId}
      >
        <div className="sheet__grip" aria-hidden />
        <h2 id={exit.titleId} style={{ margin: "0 0 4px", fontSize: "var(--font-heading)", fontWeight: "var(--weight-bold)" }}>
          {appText("Твой отклик", "Яуабың")}
        </h2>
        <p className="sheet__note" style={{ marginTop: 0 }}>
          {item.from_city} → {item.to_city}
        </p>
        {matched && <fieldset disabled={busy} style={{ border: 0, padding: 0, margin: "var(--space-md) 0" }}>
          <legend className="list-row__title">{appText("Как повезёшь пассажира?", "Юлсыны нисек алып бараһың?")}</legend>
          <label className={"list-row list-row--check" + (tripChoice === "ride" ? " list-row--on" : "")} style={{ minHeight: 48 }}>
            <span className="list-row__main" style={{ display: "grid", gap: "var(--space-xs)", minWidth: 0, overflowWrap: "anywhere" }}>
              <span className="list-row__title">{appText("Мой рейс", "Минең сәфәрем")}: {item.matched_ride_from_city} → {item.matched_ride_to_city}</span>
              <span className="list-row__sub">{appText("Выезд рейса", "Сәфәргә сығыу")}: {formatWhen(item.matched_ride_depart_at, lang !== "ba")}</span>
              <span className="list-row__sub">{appText("Участок пассажира", "Юлсының юл өлөшө")}: {item.matched_pickup_stop} → {item.matched_dropoff_stop}</span>
            </span>
            <input type="radio" className="checkbox" name={`respond-trip-${item.id}`} checked={tripChoice === "ride"} onChange={() => { setTripChoice("ride"); setError(null); }} />
          </label>
          <label className={"list-row list-row--check" + (tripChoice === "separate" ? " list-row--on" : "")} style={{ minHeight: 48 }}>
            <span className="list-row__main">{appText("Отдельная поездка", "Айырым сәфәр")}</span>
            <input type="radio" className="checkbox" name={`respond-trip-${item.id}`} checked={tripChoice === "separate"} onChange={() => { setTripChoice("separate"); setError(null); }} />
          </label>
          <p className="sheet__note">{appText("Время посадки уточни в чате.", "Ултырыу ваҡытын чатта асыҡла.")}</p>
        </fieldset>}
        <label className="field" style={{ marginTop: 12 }}>
          <span className="field__label">{appText("Цена, ₽ (необязательно)", "Хаҡ, ₽ (мотлаҡ түгел)")}</span>
          <input
            className="field__input"
            inputMode="numeric"
            value={price}
            onChange={(e) => setPrice(e.target.value)}
            placeholder={appText("например 500", "мәҫәлән 500")}
            aria-invalid={offerPrice === null}
            aria-describedby={offerPrice === null ? priceErrorId : undefined}
          />
        </label>
        {offerPrice === null && (
          <p id={priceErrorId} className="auth__error" role="alert">
            {appText("Введи целую сумму до 1 000 000 ₽.", "Бөтөн сумманы 1 000 000 һумға тиклем индер.")}
          </p>
        )}
        {restraintRequired && <>
          <RestraintOfferStatus capability={restraintCapability} />
          {!restraintDetails && <p role="status">{appText("Тип и количество устройств не указаны. Попроси пассажира уточнить заявку.",
            "Ҡулайламаларҙың төрө һәм һаны күрһәтелмәгән. Юлсынан ғаризаны аныҡлауын һора.")}</p>}
          {(!matched || tripChoice !== "ride") && <p role="status">{appText("Для обещания устройств выбери свой существующий рейс.",
            "Ҡулайламаларҙы вәғәҙә итеү өсөн үҙеңдең булған рейсыңды һайла.")}</p>}
          {restraintDetails && tripChoice === "ride" && restraintCapability.state === "on" && !preview && !previewError &&
            <p role="status">{appText("Проверяем устройства, участок и машину…", "Ҡулайламаларҙы, юл өлөшөн һәм машинаны тикшерәбеҙ…")}</p>}
          {previewError && <div role="alert"><p>{previewError}</p><button type="button" className="btn-ghost"
            disabled={busy} onClick={() => setPreviewAttempt(value => value + 1)}>{appText("Повторить проверку", "Ҡабат тикшерергә")}</button></div>}
          {preview && <fieldset disabled={busy}>
            <BookingChildRestraintSummary mode="driver" request={preview.child_restraint_request} status="selected" />
            <p>{preview.pickup_stop} → {preview.dropoff_stop}</p>
            <p>{appText("Машина", "Машина")}: {preview.vehicle}</p>
            <p>{appText("Цена", "Хаҡ")}: {rideshareFareLabel(preview.price)}</p>
            <label className="list-row list-row--check"><span>{appText("Подтверждаю устройства в этой машине на этом участке",
              "Был машинала ошо юл өлөшөндә ҡулайламалар булыуын раҫлайым")}</span>
              <input type="checkbox" className="checkbox" checked={restraintAccepted} onChange={event =>
                setRestraintConsent(event.target.checked ? { scope: restraintScope, version: preview.version } : null)} /></label>
          </fieldset>}
        </>}
        <label className="field" style={{ marginTop: 12 }}>
          <span className="field__label">{appText("Комментарий", "Аңлатма")}</span>
          <textarea
            className="field__input field__area"
            value={comment}
            maxLength={500}
            onChange={(e) => setComment(e.target.value)}
            placeholder={appText("Могу забрать у дома в 8:00", "Өйҙән 8:00-дә ала алам")}
          />
        </label>
        {error && <div className="auth__error">{error}</div>}
        {wheelchairBlocked && <RequestWheelchairNotice />}
        {needsRefresh && <button type="button" className="btn-soft" onClick={() => { if (!inFlight.current) { if (onRefresh) onRefresh(); else onClose(); } }}>{appText("Обновить заявки", "Заявкаларҙы яңыртыу")}</button>}
        {!wheelchairBlocked && <button type="button" className="btn-primary sheet__cta" onClick={submit} disabled={busy || offerPrice === null || exit.leaving || (matched && tripChoice === null) || (restraintRequired && !restraintAccepted)}>
          {busy ? appText("Отправляем…", "Ебәрәбеҙ…") : appText("Отправить отклик", "Яуап ебәрергә")}
        </button>}
      </div>
    </div>
  );
}
