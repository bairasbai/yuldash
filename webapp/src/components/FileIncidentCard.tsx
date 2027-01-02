// ================================================================
//  «Открыть разбор» — зеркало FileIncidentDialog (FairnessScreens.kt): тип спора
//  из перечня incidentTypesRide, описание, «Открыть разбор». Выбрал тип — список
//  сворачивается в одну строку. Карточка встраивается в экран (чек, отмена).
// ================================================================
import { useLayoutEffect, useRef, useState } from "react";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { createIncident, fetchTaxiPaymentDispute, TAXI_PAYMENT_DISPUTE_TEXT_NOTICE, TAXI_PAYMENT_DISPUTE_TITLE, TAXI_PAYMENT_DISPUTE_TYPE, type Incident, type TaxiPaymentDisputeSummary } from "../api/incidents";
import { IconCheck, IconFlag } from "./Icons";

/** Типы спора по поездке — перечень incidentTypesRide (FairnessScreens.kt). */
export const INCIDENT_TYPES: { key: string; ru: string; ba: string }[] = [
  { key: "rude", ru: "Нагрубили", ba: "Ҡупал һөйләште" },
  { key: "unsafe", ru: "Опасная езда", ba: "Хәүефле йөрөтөү" },
  { key: "non_payment", ru: "Не заплатили", ba: "Түләмәнеләр" },
  { key: "overcharge", ru: "Взяли больше договорённого", ba: "Килешкәндән артыҡ алдылар" },
  { key: "route_detour", ru: "Повезли не той дорогой", ba: "Икенсе юлдан алып барҙылар" },
  { key: "passenger_no_show", ru: "Пассажир не вышел", ba: "Юлаусы сыҡманы" },
  { key: "driver_no_show", ru: "Водитель не приехал", ba: "Йөрөтөүсе килмәне" },
  { key: "harassment", ru: "Приставания, угрозы", ba: "Бәйләнеү, янау" },
  { key: "rules_violation", ru: "Нарушение правил", ba: "Ҡағиҙәләрҙе боҙоу" },
];

const OVERBOOKING = {
  key: "rideshare_overbooking", ru: "Не хватило места по подтверждённой брони", ba: "Раҫланған бронь буйынса урын етмәне",
};

export default function FileIncidentCard({
  respondentId,
  respondentName,
  orderId,
  bookingId,
  initialType = "",
  allowOverbooking = false,
  paymentDispute = false,
  hideNonPayment = false,
  owner,
  onCancel,
  onFiled,
  onExistingPaymentDispute,
  onError,
}: {
  respondentId: number;
  respondentName: string;
  /** Тип, с которого начать (например, «Пассажир не вышел» по брони «в пути»). */
  initialType?: string;
  allowOverbooking?: boolean;
  paymentDispute?: boolean;
  hideNonPayment?: boolean;
  owner?: string;
  onCancel: () => void;
  onFiled: (incident: Incident) => void;
  onExistingPaymentDispute?: (dispute: TaxiPaymentDisputeSummary, notice: string) => void;
  /** Ошибку показывает экран — там же, где остальные сообщения. */
  onError: (text: string) => void;
} & (
  /** Контекст спора — ровно один: такси-заказ или бронь попутки (без него сервер ответит 400). */
  { orderId: number; bookingId?: never } | { bookingId: number; orderId?: never }
)) {
  const { appText } = useLang();
  const [selectedType, setType] = useState(initialType);
  const type = paymentDispute ? TAXI_PAYMENT_DISPUTE_TYPE : selectedType;
  const [typesOpen, setTypesOpen] = useState(!initialType);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const scope = useRef<AbortController | null>(null);
  const sending = useRef(false);

  useLayoutEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    return () => controller.abort();
  }, [orderId, bookingId, owner]);

  async function file() {
    const signal = scope.current?.signal;
    const canAct = () => signal && !signal.aborted && (owner == null || owner === getSessionGeneration());
    if (!signal || !canAct() || sending.current || !type || !text.trim() || (hideNonPayment && type === "non_payment")) return;
    sending.current = true;
    setBusy(true);
    setError("");
    try {
      const incident = await createIncident({
        respondent_id: respondentId,
        type,
        description: text.trim(),
        ...(orderId != null ? { order_id: orderId } : { booking_id: bookingId }),
      }, { signal, _generation: owner });
      if (!canAct()) return;
      if (paymentDispute && (!Number.isSafeInteger(incident?.id) || incident.id < 1)) {
        throw new Error("Missing payment dispute ID");
      }
      onFiled(incident);
    } catch (e) {
      if (!canAct()) return;
      const message = e instanceof ApiError && e.message
        ? e.message
        : appText("Не получилось открыть разбор. Проверь сеть.", "Ҡарауҙы асып булманы. Селтәрҙе тикшер.");
      if (paymentDispute && orderId != null && onExistingPaymentDispute &&
        e instanceof ApiError && e.status === 409 && e.code === "taxi_payment_dispute_changed") {
        const existing = await fetchTaxiPaymentDispute(orderId, owner, signal).catch(() => null);
        if (!canAct()) return;
        if (existing) {
          onExistingPaymentDispute(existing, message);
          return;
        }
      }
      if (paymentDispute) setError(message);
      else onError(message);
    } finally {
      sending.current = false;
      if (canAct()) setBusy(false);
    }
  }

  const standardTypes = hideNonPayment ? INCIDENT_TYPES.filter((item) => item.key !== "non_payment") : INCIDENT_TYPES;
  const types = allowOverbooking && bookingId != null ? [...standardTypes, OVERBOOKING] : standardTypes;
  const showTypes = typesOpen || (hideNonPayment && type === "non_payment");
  const who = respondentName.trim() || appText("участника поездки", "сәфәрҙә ҡатнашыусыны");
  return (
    <div className="settings-confirm settings-confirm--card settings-confirm--plain">
      <strong>{paymentDispute ? appText(...TAXI_PAYMENT_DISPUTE_TITLE) : appText("Открыть разбор", "Ҡарауҙы асыу")}</strong>
      <span>
        {paymentDispute ? appText(...TAXI_PAYMENT_DISPUTE_TEXT_NOTICE) : appText(
          `Мы позовём ${who} объясниться и решим по-соседски. Решение объясним вам обоим.`,
          `${who} кешене аңлатырға саҡырабыҙ һәм күршеләрсә хәл итәбеҙ. Ҡарарҙы икегеҙгә лә аңлатабыҙ.`
        )}
      </span>
      {!paymentDispute && <><strong className="acard__title">{appText("Что случилось?", "Нимә булды?")}</strong>
      <div className="inc-resolve__choices" role="radiogroup">
        {(showTypes ? types : types.filter((t) => t.key === type)).map((t) => (
          <button
            key={t.key}
            type="button"
            role="radio"
            aria-checked={type === t.key}
            className={"choice-row choice-row--sm" + (type === t.key ? " is-on" : "")}
            onClick={() => {
              if (showTypes) {
                setType(t.key);
                setTypesOpen(false);
              } else setTypesOpen(true);
            }}
          >
            {type === t.key ? <IconCheck size={18} /> : <IconFlag size={18} />} {appText(t.ru, t.ba)}
          </button>
        ))}
        {!showTypes && <small className="acard__date">{appText("Нажми, чтобы выбрать другое", "Башҡаһын һайлар өсөн баҫ")}</small>}
      </div></>}
      <label className="field">
        <span className="field__label">{appText("Как было", "Нисек булды")}</span>
        <textarea className="field__input field__area" rows={3} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} />
      </label>
      {error && <p className="auth__error" role="alert">{error}</p>}
      <div className="settings-confirm__row">
        <button type="button" className="btn-ghost settings-confirm__muted" onClick={onCancel} disabled={busy}>
          {appText("Отмена", "Кире алыу")}
        </button>
        <button type="button" className="btn-ghost inc-resolve__save" onClick={() => void file()} disabled={busy || !type || !text.trim() || (hideNonPayment && type === "non_payment")}>
          {busy ? appText("…", "…") : appText("Открыть разбор", "Ҡарауҙы асыу")}
        </button>
      </div>
    </div>
  );
}
