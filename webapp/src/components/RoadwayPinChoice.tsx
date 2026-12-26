import { useEffect, useRef, useState } from "react";
import { ApiError, getSessionGeneration } from "../api/client";
import { lookupRoadwayPin, quoteRoadwayPin, type RoadwayBooking, type RoadwayLookup,
  type RoadwayPoint, type RoadwayQuote, type RoadwayRole } from "../api/roadwayPin";
import { useLang } from "../i18n/lang";
import { bookingRefusalMessage } from "../utils/bookingCommandLabels";
import { formatWhen, rideshareFareLabel } from "../utils/format";
import YandexMap, { type GeoPoint } from "./YandexMap";

const roles: readonly RoadwayRole[] = ["pickup", "dropoff"];

export function RoadwayPinChoice({
  owner, rideId, disabled, onQuote,
}: {
  owner: { generation: string; userId: number };
  rideId: number;
  disabled: boolean;
  onQuote: (quote: RoadwayQuote | null) => void;
}) {
  const { appText, lang } = useLang();
  const [mapRole, setMapRole] = useState<RoadwayRole | null>(null);
  const [hasPin, setHasPin] = useState(false);
  const [catalog, setCatalog] = useState<RoadwayLookup | null>(null);
  const [stops, setStops] = useState<Partial<Record<RoadwayRole, RoadwayPoint[]>>>({});
  const [selection, setSelection] = useState<Partial<Record<RoadwayRole, RoadwayPoint>>>({});
  const [message, setMessage] = useState("");
  const [pending, setPending] = useState<"lookup" | "quote" | null>(null);
  const [reviewed, setReviewed] = useState(false);
  const pin = useRef<GeoPoint>();
  const mapSession = useRef(0);
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);

  function act(next: "lookup" | "quote", load: (signal: AbortSignal) => Promise<void>) {
    if (disabled || request.current || owner.generation !== getSessionGeneration()) return;
    const controller = new AbortController();
    const active = () => !controller.signal.aborted && owner.generation === getSessionGeneration();
    request.current = controller;
    setPending(next);
    setMessage("");
    setReviewed(false);
    onQuote(null);
    void load(controller.signal).catch(error => {
      if (!active()) return;
      const code = error instanceof ApiError ? error.code : null;
      if (code === "roadway_pin_catalog_changed" || code === "roadway_pin_terms_changed") {
        setCatalog(null);
        setStops({});
        setSelection({});
      }
      setMessage(code?.startsWith("roadway_pin_") ? bookingRefusalMessage(appText, code)
        : appText("Не удалось проверить точки. Попробуй ещё раз.", "Нөктәләрҙе тикшереп булманы. Ҡабатлап ҡара."));
    }).finally(() => {
      if (request.current === controller) request.current = undefined;
      if (active()) setPending(null);
    });
  }

  function clearReview() {
    setMessage("");
    setReviewed(false);
    onQuote(null);
  }

  function openMap(role: RoadwayRole) {
    clearReview();
    pin.current = undefined;
    mapSession.current++;
    setHasPin(false);
    setMapRole(role);
    setSelection(current => ({ ...current, [role]: undefined }));
    setStops(current => ({ ...current, [role]: undefined }));
  }

  function lookup() {
    const role = mapRole;
    const point = pin.current;
    if (!role || !point) return;
    act("lookup", async signal => {
      const result = await lookupRoadwayPin(owner, rideId, role, point, signal);
      if (signal.aborted || owner.generation !== getSessionGeneration()) return;
      if (result.stops.length === 0) {
        setMessage(bookingRefusalMessage(appText, "roadway_pin_no_stops"));
        return;
      }
      const sameVersions = result.catalog_version === catalog?.catalog_version &&
        result.ride_terms_version === catalog.ride_terms_version;
      setCatalog(result);
      setStops(current => ({ ...(sameVersions && current), [role]: result.stops }));
      if (!sameVersions) setSelection({});
      pin.current = undefined;
      mapSession.current++;
      setHasPin(false);
      setMapRole(null);
    });
    pin.current = undefined;
    setHasPin(false);
  }

  function quote() {
    if (!catalog || !selection.pickup || !selection.dropoff || mapRole) return;
    const { catalog_version, ride_terms_version } = catalog;
    const pickup_id = selection.pickup.id;
    const dropoff_id = selection.dropoff.id;
    act("quote", async signal => {
      const result = await quoteRoadwayPin(owner, rideId, { catalog_version, ride_terms_version, pickup_id, dropoff_id }, signal);
      if (signal.aborted || owner.generation !== getSessionGeneration()) return;
      setReviewed(true);
      onQuote(result);
    });
  }

  const mapKey = mapSession.current;
  const blocked = disabled || pending !== null;
  const validPair = selection.pickup && selection.dropoff && selection.pickup.id !== selection.dropoff.id &&
    (selection.pickup.kind === "roadway_stop" || selection.dropoff.kind === "roadway_stop");

  return <section className="card">
    <h2>{appText("Безопасная точка на трассе", "Трассалағы хәүефһеҙ нөктә")}</h2>
    {roles.map(role => {
      const pickup = role === "pickup";
      const options = [...(stops[role] ?? []), ...(catalog?.anchors ?? [])];
      return <div key={role}>
        <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={blocked}
          aria-expanded={mapRole === role} onClick={() => openMap(role)}>
          {pickup ? appText("Поиск точки посадки на карте", "Ултырыу нөктәһен картала эҙләү")
            : appText("Поиск точки высадки на карте", "Төшөү нөктәһен картала эҙләү")}
        </button>
        {options.length > 0 && <label className="field">
          <span className="field__label">{pickup ? appText("Посадка", "Ултырыу") : appText("Высадка", "Төшөү")}</span>
          <select className="field__input" style={{ minHeight: 48 }} value={selection[role]?.id ?? ""} disabled={blocked}
            onChange={event => {
              const selected = options.find(point => point.id === event.currentTarget.value);
              clearReview();
              setSelection(current => ({ ...current, [role]: selected }));
            }}>
            <option value="">{appText("Выбери точку", "Нөктәне һайла")}</option>
            {options.map(point => <option key={point.id} value={point.id}>
              {lang === "ba" ? point.name_ba : point.name_ru}
              {point.scheduled_at ? ` · ${formatWhen(point.scheduled_at, lang !== "ba")}` : ""}
            </option>)}
          </select>
        </label>}
      </div>;
    })}
    {mapRole !== null && <>
      <p className="sheet__note">{appText("Передвинь карту. Пин в центре укажет, где искать безопасную точку.",
        "Картаны күсер. Уртаһындағы тамға хәүефһеҙ нөктәне ҡайҙа эҙләргә икәнен күрһәтер.")}</p>
      <YandexMap key={mapKey} height={260} onCenterChange={point => {
        if (mapSession.current !== mapKey || request.current) return;
        pin.current = point;
        setHasPin(true);
      }} />
      <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={blocked || !hasPin} onClick={lookup}>
        {appText("Найти проверенные точки", "Тикшерелгән нөктәләрҙе табыу")}
      </button>
      <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={blocked} onClick={() => {
        pin.current = undefined;
        mapSession.current++;
        setHasPin(false);
        setMapRole(null);
      }}>
        {appText("Закрыть карту", "Картаны ябыу")}
      </button>
    </>}
    {catalog && !mapRole && !reviewed && <button type="button" className="btn-ghost" style={{ minHeight: 48 }}
      disabled={blocked || !validPair} onClick={quote}>
      {appText("Проверить точки и цену", "Нөктәләрҙе һәм хаҡты тикшереү")}
    </button>}
    {catalog && !mapRole && selection.pickup && selection.dropoff && !validPair && <p className="sheet__note" role="status">
      {selection.pickup.id === selection.dropoff.id
        ? appText("Выбери разные точки посадки и высадки.", "Ултырыу һәм төшөү өсөн төрлө нөктәләрҙе һайла.")
        : appText("Выбери хотя бы одну проверенную точку на трассе.", "Трассалағы кәмендә бер тикшерелгән нөктәне һайла.")}
    </p>}
    {pending && <p role="status">{pending === "lookup" ? appText("Ищем проверенные точки…", "Тикшерелгән нөктәләрҙе эҙләйбеҙ…")
      : appText("Проверяем точки и цену…", "Нөктәләрҙе һәм хаҡты тикшерәбеҙ…")}</p>}
    {message && <p role="alert" className="sheet__note">{message}</p>}
  </section>;
}

export function RoadwayBookingSummary({ booking, pausedPoints }: { booking: RoadwayBooking; pausedPoints?: readonly string[] }) {
  const { appText, lang } = useLang();
  return <div className="sheet__note">
    {roles.map(role => {
      if (pausedPoints?.includes(role)) return null;
      const point = booking[role];
      return <p key={role}>
        {role === "pickup" ? appText("Посадка", "Ултырыу") : appText("Высадка", "Төшөү")}
        {" · "}{lang === "ba" ? point.name_ba : point.name_ru}
        {point.scheduled_at && <>{" · "}{formatWhen(point.scheduled_at, lang !== "ba")}</>}
      </p>;
    })}
    <p>{appText("Цена за место", "Бер урын хаҡы")}{" · "}{rideshareFareLabel(booking.price_rub)}</p>
    <p>{appText("Доплата за точку", "Нөктә өсөн өҫтәмә хаҡ")}{" · "}{rideshareFareLabel(booking.surcharge_rub)}</p>
    <p>{appText("Дополнительное расстояние", "Өҫтәмә ара")}{" · "}{booking.extra_m.replace(".", ",")}{" м"}</p>
  </div>;
}
