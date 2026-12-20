import { useEffect, useRef, useState } from "react";
import { ApiError, getSessionGeneration } from "../api/client";
import { fetchTaxiReceipt, type TaxiReceipt } from "../api/instant";
import { pendingTaxiRating, saveTaxiRating } from "../utils/useTaxiRating";
import { useLang } from "../i18n/lang";
import { IconStar } from "./Icons";

function canRateReceipt(r: TaxiReceipt) {
  if (r.role === "passenger") return r.can_rate === undefined || r.can_rate === true;
  return r.role === "driver" && r.for_other === false && r.can_rate === true;
}

export default function TaxiReceiptRating({ receipt, owner }: { receipt: TaxiReceipt; owner: string }) {
  const [pending] = useState(() => pendingTaxiRating(receipt.order_id));
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  const canAct = () => alive.current && owner === getSessionGeneration();
  const { appText, t } = useLang();
  const [stars, setStars] = useState(receipt.my_stars ?? 0);
  const [allowed, setAllowed] = useState(canRateReceipt(receipt));
  const [checking, setChecking] = useState(!!pending);
  const [pendingStar, setPendingStar] = useState<number | null>(null);
  const [rateErr, setRateErr] = useState("");
  const [unconfirmed, setUnconfirmed] = useState<{ value: number; error: string } | null>(null);
  const inFlight = useRef(false);

  async function readRating(value: number, error: string) {
    try {
      const next = await fetchTaxiReceipt(receipt.order_id);
      if (!canAct()) return;
      if (next.order_id !== receipt.order_id || next.role !== receipt.role || next.my_stars === undefined) {
        throw new Error("Invalid taxi rating readback");
      }
      setStars(next.my_stars);
      setAllowed(canRateReceipt(next));
      setUnconfirmed(null);
      setRateErr(next.my_stars === value ? "" : error);
    } catch {
      if (!canAct()) return;
      setUnconfirmed({ value, error });
      setRateErr(error);
    }
  }

  useEffect(() => {
    if (!pending) return;
    let live = true;
    void pending.then(async value => {
      if (!live || !canAct()) return;
      await readRating(value, appText("Не получилось подтвердить оценку.", "Баһаны раҫлап булманы."));
      if (live && canAct()) setChecking(false);
    });
    return () => { live = false; };
  }, [pending]);

  async function rate(value: number, previousError?: string) {
    if (!canAct() || checking || inFlight.current || ((!allowed || unconfirmed) && previousError === undefined)) return;
    inFlight.current = true;
    setPendingStar(value);
    try {
      if (previousError !== undefined) {
        await readRating(value, previousError);
      } else {
        await saveTaxiRating(receipt.order_id, value);
        if (!canAct()) return;
        setStars(value);
        setRateErr("");
      }
    } catch (e) {
      if (!canAct()) return;
      const error = e instanceof ApiError && e.message ? e.message : appText("Не получилось сохранить оценку.", "Баһаны һаҡлап булманы.");
      if (!(e instanceof ApiError) || e.status === 0 || e.status >= 500) {
        await readRating(value, error);
      } else {
        setRateErr(error);
      }
    } finally {
      inFlight.current = false;
      if (canAct()) setPendingStar(null);
    }
  }

  if (!allowed || !canRateReceipt(receipt)) return null;
  const busy = checking || pendingStar !== null;
  const shownStars = pendingStar ?? stars;
  return (
    <div className="rcpt-rate">
      <span>{receipt.role === "driver" ? appText("Оценить пассажира", "Пассажирҙы баһалау") : appText("Оценить водителя", "Йөрөтөүсене баһалау")}</span>
      <div className="rcpt-rate__stars" role="radiogroup">
        {[1, 2, 3, 4, 5].map((value) => (
          <button
            key={value}
            type="button"
            role="radio"
            aria-checked={shownStars === value}
            aria-label={String(value)}
            className={"rcpt-rate__star" + (value <= shownStars ? " is-on" : "")}
            disabled={!allowed || busy || unconfirmed !== null}
            onClick={() => void rate(value)}
          >
            <IconStar size={34} />
          </button>
        ))}
      </div>
      {checking && <small role="status">{appText("Проверяем оценку…", "Баһаны тикшерәбеҙ…")}</small>}
      {allowed && stars > 0 && !busy && !rateErr && <small className="rcpt-rate__ok">{appText("Твоя оценка сохранена", "Һинең баһаң һаҡланды")}</small>}
      {rateErr && <small className="rcpt-rate__err" role="alert">{rateErr}</small>}
      {unconfirmed && (
        <button type="button" className="btn-ghost" disabled={busy}
          onClick={() => void rate(unconfirmed.value, unconfirmed.error)}>
          {t("retry")}
        </button>
      )}
    </div>
  );
}
