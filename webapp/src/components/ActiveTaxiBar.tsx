import { useCallback, useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { fetchInstantOrder, fetchMyOrders, isPassengerOrderSnapshot, type InstantOrder } from "../api/instant";
import { useLang } from "../i18n/lang";
import { getSessionGeneration } from "../api/client";
import { getActiveOrderSnapshot, setActiveTaxiOrder, useActiveTaxiOrder } from "../navSignals";
import { useVisibleInterval } from "../utils/useVisibleInterval";
import { pickupStatus } from "../utils/taxiArrival";
import { IconCar, IconChevron } from "./Icons";

const LIVE_STATUSES = new Set(["accepted", "arriving", "onboard"]);

function isLive(order: InstantOrder): boolean {
  return LIVE_STATUSES.has(order.status);
}

/** Android ActiveTripBar: поездка остаётся перед глазами на пяти главных вкладках. */
export default function ActiveTaxiBar({ visible }: { visible: boolean }) {
  const { status, user } = useAuth();
  const { appText } = useLang();
  const navigate = useNavigate();
  const order = useActiveTaxiOrder();
  const enabled = status === "authed" && user?.role === "passenger";
  const reads = useRef({ issued: 0, applied: 0 });

  const refresh = useCallback(() => {
    if (!enabled) return;
    const sequence = ++reads.current.issued;
    const order = getActiveOrderSnapshot();
    const generation = getSessionGeneration();
    const request = order
      ? fetchInstantOrder(order.id).then((fresh) => {
          if (!isPassengerOrderSnapshot(fresh, user?.id) || fresh.id !== order.id) return undefined;
          return isLive(fresh) ? fresh : null;
        })
      : fetchMyOrders(8, undefined, true).then((rows) => rows.find(isLive) ?? null);
    request.then(fresh => {
      if (fresh === undefined || generation !== getSessionGeneration() ||
          order !== getActiveOrderSnapshot() || sequence <= reads.current.applied) return;
      reads.current.applied = sequence;
      setActiveTaxiOrder(fresh);
    }).catch(() => {
      // Разовый обрыв не скрывает уже известную поездку. Следующий круг перечитает её.
    });
  }, [enabled, user?.id]);

  useEffect(() => {
    if (!enabled) {
      reads.current.applied = reads.current.issued;
      setActiveTaxiOrder(null);
      return;
    }
    refresh();
  }, [enabled, refresh, order?.id]);

  useVisibleInterval(15_000, refresh, enabled);

  if (!visible || !enabled || !order) return null;

  const pickup = pickupStatus(order, appText);
  const phase = pickup?.title ?? (order.status === "onboard" ? appText("в пути", "юлда") : appText("едет", "килә"));
  const eta = !pickup && order.eta_min > 0 ? appText(`${order.eta_min} мин`, `${order.eta_min} мин`) : "";

  return (
    <button
      type="button"
      className="active-taxi-bar"
      onClick={() => navigate("/taxi")}
      aria-label={appText("Открыть текущую поездку", "Әүҙем сәфәрҙе асыу")}
    >
      <span className="active-taxi-bar__icon" aria-hidden><IconCar size={22} /></span>
      <span className="active-taxi-bar__main">
        <strong>{order.driver_name || appText("Водитель", "Йөрөтөүсе")}</strong>
        <small>{phase}{eta ? ` · ${eta}` : ""}</small>
        {pickup?.note && <small>{pickup.note}</small>}
      </span>
      <span className="active-taxi-bar__open">
        {appText("Открыть", "Асырға")} <IconChevron size={18} />
      </span>
    </button>
  );
}
