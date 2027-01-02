// ================================================================
//  Чек за поездку на такси (GET /instant/orders/{id}/receipt).
//  Зеркало Android TaxiReceiptScreen.kt: шапка «Детали поездки» с «Поделиться»,
//  документ (печать «Поездка завершена», сумма крупно, способ оплаты, разбивка,
//  «Итого», маршрут, дата · км, водитель + «Заказ №»), звёзды оценки, «Ещё можно»:
//  «рәхмәт» (пассажир), «Наличные получил» (водитель), поделиться, забытая вещь,
//  «Проблема с поездкой» → сообщить о нарушении или открыть разбор.
//
//  Телефонов в чеке нет — только факт, маршрут, сумма и оплата.
// ================================================================
import { fetchReceiptAfterRating } from "../utils/useTaxiRating";
import TaxiReceiptRating from "../components/TaxiReceiptRating";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { useLang } from "../i18n/lang";
import TaxiGuestAccessCard from "../components/TaxiGuestAccessCard";
import { TAXI_EARLY_EXIT_COMPLETED } from "../components/TaxiEarlyExit";
import { ApiError, getSessionGeneration } from "../api/client";
import { fetchTaxiPaymentDispute, type TaxiPaymentDisputeSummary } from "../api/incidents";
import { incidentStatusLabel } from "./FairnessCenterScreen";
import {
  markCashReceived,
  reportLostItem,
  type TaxiReceipt,
} from "../api/instant";
import { thankOrder, fetchOrderTip, type TipInfo } from "../api/family";
import FileIncidentCard from "../components/FileIncidentCard";
import { RideCardSkeleton, ErrorState } from "../components/States";
import SbpPay from "../components/SbpPay";
import PayTripCard from "../components/PayTripCard";
import RouteTimeline from "../components/RouteTimeline";
import {
  IconChat,
  IconCheck,
  IconChevron,
  IconClock,
  IconFlag,
  IconHeart,
  IconSearch,
  IconShare,
  IconShield,
  IconWallet,
  IconWarn,
} from "../components/Icons";
import { formatWhen, kopExactLabel, payMethodLabel } from "../utils/format";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type State =
  | { kind: "loading" }
  | { kind: "error" }
  | { kind: "soft"; reason: "notyet" | "pending" }
  | { kind: "ready"; r: TaxiReceipt };

/** Строка счёта: слева за что (muted), справа сколько (Bold, цвет причины); ниже — подсказка. */
function Line({ label, value, tone = "text", hint }: { label: string; value: string; tone?: "text" | "warn" | "green" | "red"; hint?: string }) {
  return (
    <div className="rcpt__line">
      <div className="rcpt__line-row">
        <span>{label}</span>
        <b className={"rcpt__val rcpt__val--" + tone}>{value}</b>
      </div>
      {hint && <small>{hint}</small>}
    </div>
  );
}

/** TaxiReceiptActionRow: карточка 68 с мятным кругом, заголовок semibold, подпись, шеврон. */
function ActionRow({
  icon,
  title,
  text,
  onClick,
  busy = false,
  enabled = true,
  showFullText = false,
}: {
  icon: JSX.Element;
  title: string;
  text: string;
  onClick: () => void;
  busy?: boolean;
  enabled?: boolean;
  showFullText?: boolean;
}) {
  const { appText } = useLang();
  return (
    <button type="button" className={"rcpt-act" + (enabled ? "" : " is-off")} onClick={onClick} disabled={!enabled || busy}>
      <span className="rcpt-act__icon" aria-hidden>{icon}</span>
      <span className="rcpt-act__text">
        <strong>{title}</strong>
        <small style={showFullText ? { display: "block" } : undefined}>{busy ? appText("Подожди…", "Көт…") : text}</small>
      </span>
      <span className="rcpt-act__chev" aria-hidden><IconChevron size={20} /></span>
    </button>
  );
}

export default function TaxiReceiptScreen() {
  const { orderId } = useParams();
  const owner = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <Receipt key={`${owner}:${orderId}`} id={Number(orderId)} owner={owner} />;
}

function Receipt({ id, owner }: { id: number; owner: string }) {
  const { appText, lang, t } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const { state: navigation } = useLocation();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [thanked, setThanked] = useState(false);
  const [busy, setBusy] = useState<"cash" | "lost" | "thanks" | "dispute" | null>(null);
  const [lostOpened, setLostOpened] = useState(false);
  const [errText, setErrText] = useState("");
  const [successText, setSuccessText] = useState("");
  const [problem, setProblem] = useState<"none" | "choice" | "dispute" | "payment">(
    navigation?.generation === owner && navigation.disputeOrderId === id ? "choice" : "none",
  );
  const [disputeFiled, setDisputeFiled] = useState(false);
  const [paymentDispute, setPaymentDispute] = useState<TaxiPaymentDisputeSummary | null | "loading" | "error" | "unavailable">("loading");
  const [paymentDisputeNotice, setPaymentDisputeNotice] = useState("");
  const [disputeRetry, setDisputeRetry] = useState(0);
  // Чем поблагодарить: тёплое «рәхмәт» всегда, деньги — только если водитель
  // сам их включил. null = сервер ещё не ответил или чаевые выключены.
  const [tip, setTip] = useState<TipInfo | null>(null);
  const mounted = useRef(false);
  const receiptRequest = useRef<AbortController | null>(null);
  const currentReceipt = useCallback(() => mounted.current && owner === getSessionGeneration(), [owner]);

  const load = useCallback(
    () => {
      if (!currentReceipt()) return;
      receiptRequest.current?.abort();
      if (!id) {
        setState({ kind: "error" });
        return;
      }
      const controller = new AbortController();
      receiptRequest.current = controller;
      const currentRequest = () => currentReceipt() && !controller.signal.aborted;
      setState({ kind: "loading" });
      fetchReceiptAfterRating(id, owner, controller.signal)
        .then((r) => {
          if (!currentRequest()) return;
          if (!r || r.order_id !== id || !Number.isSafeInteger(r.amount_kop) || r.amount_kop < 0) {
            setState({ kind: "error" });
            return;
          }
          setState({ kind: "ready", r });
        })
        .catch((e) => {
          if (!currentRequest() || e?.name === "AbortError") return;
          if (e instanceof ApiError) {
            if (e.status === 409) return setState({ kind: "soft", reason: "pending" });
            if (e.status === 404) return setState({ kind: "soft", reason: "notyet" });
          }
          setState({ kind: "error" });
        });
    },
    [currentReceipt, id, owner]
  );

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      receiptRequest.current?.abort();
    };
  }, []);
  useEffect(() => { load(); }, [load]);

  // Чаевые — отдельным запросом и только пассажиру (водителю сервер отвечает 403):
  // их отсутствие не должно ломать чек.
  const role = state.kind === "ready" ? state.r.role : null;
  useEffect(() => {
    if (!currentReceipt() || (role !== "passenger" && role !== "driver")) return;
    const controller = new AbortController();
    const canPublish = () => currentReceipt() && !controller.signal.aborted;
    setPaymentDispute("loading");
    fetchTaxiPaymentDispute(id, owner, controller.signal)
      .then((dispute) => { if (canPublish()) setPaymentDispute(dispute); })
      .catch((error: unknown) => {
        if (canPublish()) setPaymentDispute(error instanceof ApiError && error.status === 404 ? "unavailable" : "error");
      });
    return () => controller.abort();
  }, [currentReceipt, disputeRetry, id, owner, role]);

  useEffect(() => {
    if (!id || role !== "passenger") return;
    const ac = new AbortController();
    fetchOrderTip(id, ac.signal)
      .then((t) => {
        if (!currentReceipt() || ac.signal.aborted) return;
        setTip(t);
        if (t.already_thanked) setThanked(true);
      })
      .catch(() => { if (currentReceipt() && !ac.signal.aborted) setTip(null); });
    return () => ac.abort();
  }, [currentReceipt, id, role]);

  const fail = (e: unknown, fallback: string) => setErrText(e instanceof ApiError && e.message ? e.message : fallback);
  const netFail = appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.");

  /**
   * «Рәхмәт» — это НЕ оценка. Раньше кнопка ставила пятёрку: она подменяла
   * мнение человека (сказать спасибо можно и после тройки) и портила рейтинг
   * водителя чужими баллами. У сервера для этого своя ручка — тёплый жест
   * без цифр, идемпотентный.
   */
  async function sayThanks() {
    if (!currentReceipt() || busy || thanked) return;
    setBusy("thanks");
    try {
      await thankOrder(id);
      setThanked(true);
      setErrText("");
      setSuccessText(appText("Спасибо передано водителю", "Рәхмәт йөрөтөүсегә тапшырылды"));
    } catch (e) {
      fail(e, netFail);
    } finally {
      setBusy(null);
    }
  }

  async function cashReceived() {
    if (!currentReceipt() || busy) return;
    setBusy("cash");
    try {
      await markCashReceived(id);
      setErrText("");
      load(); // перечитываем — статус оплаты меняет весь блок
    } catch (e) {
      fail(e, netFail);
    } finally {
      setBusy(null);
    }
  }

  async function lostItem(r: TaxiReceipt) {
    if (!currentReceipt()) return;
    if (lostOpened) {
      navigate(`/taxi-chat/${r.order_id}`);
      return;
    }
    if (busy) return;
    setBusy("lost");
    try {
      await reportLostItem(id);
      if (!currentReceipt()) return;
      setLostOpened(true);
      setErrText("");
      navigate(`/taxi-chat/${r.order_id}`);
    } catch (e) {
      fail(e, netFail);
    } finally {
      setBusy(null);
    }
  }

  function shareText(r: TaxiReceipt): string {
    return [
      appText("Юлдаш · Чек за поездку", "Юлдаш · Сәфәр чегы"),
      appText(`Заказ № ${r.order_id}`, `Заказ № ${r.order_id}`),
      `${r.from_text || "—"} → ${r.to_text || "—"}`,
      formatWhen(r.done_at, ru),
      `${appText("Сумма", "Сумма")}: ${kopExactLabel(r.amount_kop)} · ${payMethodLabel(r.payment_method, ru)}`,
      ...(r.driver_name ? [`${appText("Водитель", "Йөрөтөүсе")}: ${r.driver_name}`] : []),
    ].join("\n");
  }

  function shareReceipt(r: TaxiReceipt) {
    if (!currentReceipt()) return;
    const text = shareText(r);
    if (navigator.share) {
      navigator.share({ title: appText("Юлдаш · Чек за поездку", "Юлдаш · Сәфәр чегы"), text }).catch(() => {});
    } else {
      navigator.clipboard?.writeText(text).then(
        () => setSuccessText(appText("Чек скопирован", "Чек күсерелде")),
        () => {}
      );
    }
  }

  const r = state.kind === "ready" ? state.r : null;
  const isDriver = r?.role === "driver";
  const breakdown = r?.early_finish_reason === "breakdown";
  const distanceText = r && r.distance_km != null && r.distance_km > 0 ? `${r.distance_km.toFixed(1).replace(".", ",")} ${appText("км", "км")}` : "";
  const meta = r ? [r.done_at ? formatWhen(r.done_at, ru) : "", distanceText].filter(Boolean).join("  ·  ") : "";
  const feeLabel = r?.driver_fee_percent != null ? (Number.isInteger(r.driver_fee_percent) ? String(r.driver_fee_percent) : r.driver_fee_percent.toFixed(1)) : "";
  const weatherLabel =
    r?.weather_kind === "ice"
      ? appText("Гололёд на дороге", "Юлда быҙлауыҡ")
      : r?.weather_kind === "blizzard"
        ? appText("Метель по пути", "Юлда буран")
        : r?.weather_kind === "snow"
          ? appText("Сильный снегопад", "Көслө ҡар яуа")
          : r?.weather_kind === "frost"
            ? appText("Сильный мороз", "Ҡаты һыуыҡ")
            : appText("Тяжёлая дорога", "Ауыр юл");

  return (
    <>
      {/* Шапка: «Детали поездки» по центру, справа «Поделиться» (гаснет, пока чека нет). */}
      <header className="screen-header screen-header--sub rcpt-head">
        <div className="screen-header__row">
          <button type="button" className="subheader__back" onClick={() => navigate(-1)} aria-label={appText("Назад", "Артҡа")}>
            <span style={{ display: "inline-flex", transform: "rotate(180deg)" }}>
              <IconChevron size={22} />
            </span>
          </button>
          <div style={{ flex: 1 }}>
            <h1>{appText("Детали поездки", "Сәфәр ентеклектәре")}</h1>
          </div>
          <button type="button" className="subheader__back" onClick={() => r && shareReceipt(r)} disabled={!r} aria-label={appText("Поделиться чеком", "Чек менән бүлешеү")}>
            <IconShare size={22} />
          </button>
        </div>
      </header>

      <div className="alist">
        {state.kind === "loading" && (
          <>
            <div className="rcpt-skel skeleton" aria-hidden />
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {state.kind === "error" && <ErrorState onRetry={() => load()} />}

        {state.kind === "soft" && (
          /* 409: поездка ещё не завершена — спокойный текст без тревоги. */
          <div className="rcpt-pending">
            <span className="rcpt-pending__icon" aria-hidden><IconClock size={28} /></span>
            <strong>{state.reason === "pending" ? appText("Чек ещё не готов", "Чек әҙер түгел") : appText("Чек скоро появится", "Чек тиҙҙән күренәсәк")}</strong>
            <span>
              {state.reason === "pending"
                ? appText("Он появится после завершения поездки. Хорошей дороги!", "Ул сәфәр тамамланғас барлыҡҡа килер. Юлың уң булһын!")
                : appText("Мы включим чеки за такси с ближайшим обновлением сервиса.", "Такси чектарын яҡын яңыртыуҙа тоташтырабыҙ.")}
            </span>
            <button type="button" className="btn-soft" onClick={load}>{t("retry")}</button>
          </div>
        )}

        {r && (
          <>
            {/* ─── Документ ─── */}
            <section className="rcpt">
              <span className="rcpt__stamp">
                <IconCheck size={18} /> {appText("Поездка завершена", "Сәфәр тамамланды")}
              </span>
              {breakdown && <p>{appText(
                "Поездка завершена досрочно. Машина сломалась.",
                "Сәфәр иртәрәк тамамланды. Машина ватылды.",
              )}</p>}
              {r.early_finish_reason === "passenger_request" && <p>{appText(...TAXI_EARLY_EXIT_COMPLETED)}</p>}
              <b className="rcpt__amount">{kopExactLabel(r.amount_kop)}</b>
              <span className="rcpt__pay">
                {payMethodLabel(r.payment_method, ru)}
                {r.paid ? appText(" · Оплачено", " · Түләнгән") : ""}
              </span>

              <hr className="rcpt__hair" />
              {/* Из чего сложилась сумма. Пассажиру комиссию НЕ показываем — он платит водителю напрямую. */}
              {(r.ride_price ?? 0) > 0 && (
                <div className="rcpt__lines">
                  <Line label={appText("Поездка", "Сәфәр")} value={`${(r.ride_base_price || r.ride_price) ?? 0} ₽`} />
                  {(r.surge_rub ?? 0) > 0 && <Line label={appText("Наценка за спрос", "Ихтыяж өҫтәмәһе")} value={`+${r.surge_rub} ₽`} tone="warn" />}
                  {(r.pickup_fee_kop ?? 0) > 0 && (
                    <Line
                      label={appText(`Дорога водителя к тебе, ~${Math.round(r.pickup_km ?? 0)} км`, `Йөрөтөүсенең һиңә тиклем юлы, ~${Math.round(r.pickup_km ?? 0)} км`)}
                      value={"+" + kopExactLabel(r.pickup_fee_kop ?? 0)}
                      tone="green"
                      hint={r.pickup_enroute ? appText("Водителю было по пути", "Йөрөтөүсегә юл ыңғайы ине") : appText("Уходит водителю целиком", "Тулыһынса йөрөтөүсегә бара")}
                    />
                  )}
                  {(r.weather_fee_kop ?? 0) > 0 && (
                    <Line label={weatherLabel} value={"+" + kopExactLabel(r.weather_fee_kop ?? 0)} tone="green" hint={appText("Уходит водителю целиком", "Тулыһынса йөрөтөүсегә бара")} />
                  )}
                  {(r.options_fee_kop ?? 0) > 0 && (
                    <Line label={appText("Кресло и опции", "Ултырғыс һәм өҫтәмәләр")} value={"+" + kopExactLabel(r.options_fee_kop ?? 0)} tone="green" hint={appText("Уходит водителю целиком", "Тулыһынса йөрөтөүсегә бара")} />
                  )}
                  {r.promo_discount_kop > 0 && (
                    <Line
                      label={appText("Скидка Юлдаша", "Юлдаш ташламаһы")}
                      value={"−" + kopExactLabel(r.promo_discount_kop)}
                      tone="green"
                      hint={appText("Водитель получил полную сумму — скидку оплатил Юлдаш", "Йөрөтөүсе тулы сумманы алды — ташламаны Юлдаш түләне")}
                    />
                  )}
                  {isDriver && (r.driver_gross_kop ?? 0) > 0 && (
                    <>
                      <hr className="rcpt__sep" />
                      <Line label={appText("До вычета комиссии", "Комиссия тотолғанға тиклем")} value={kopExactLabel(r.driver_gross_kop ?? 0)} />
                      <Line
                        label={appText(`Комиссия Юлдаша ${feeLabel}%`, `Юлдаш комиссияһы ${feeLabel}%`)}
                        value={"−" + kopExactLabel(r.driver_fee_kop ?? 0)}
                        tone="red"
                        hint={
                          (r.commission_free_kop ?? 0) > 0
                            ? appText(
                                `С ${kopExactLabel(r.commission_free_kop ?? 0)} комиссию не берём — это твой бензин и кресло`,
                                `${kopExactLabel(r.commission_free_kop ?? 0)} суммаһынан комиссия алмайбыҙ — был һинең бензин һәм ултырғыс`
                              )
                            : undefined
                        }
                      />
                      <Line label={appText("Чистыми тебе", "Һиңә таҙа килем")} value={kopExactLabel(r.driver_net_kop ?? 0)} tone="green" />
                    </>
                  )}
                </div>
              )}
              {r.waiting_fee_kop > 0 && <Line label={appText("Ожидание", "Көтөү")} value={kopExactLabel(r.waiting_fee_kop)} tone="warn" />}
              <div className="rcpt__total">
                <span>{appText("Итого", "Бөтәһе")}</span>
                <b>{kopExactLabel(r.amount_kop)}</b>
              </div>

              <hr className="rcpt__hair" />
              <RouteTimeline from={r.from_text || appText("Точка отправления", "Китеү нөктәһе")} to={r.to_text || appText("Точка назначения", "Барыу нөктәһе")} compact />
              <hr className="rcpt__hair" />

              {meta && <span className="rcpt__meta">{meta}</span>}
              {r.driver_name && (
                <div className="rcpt__driver">
                  <strong>{r.driver_name}</strong>
                  {r.driver_verified && <span className="rcpt__verified" aria-label={appText("Водитель проверен", "Йөрөтөүсе тикшерелгән")}><IconCheck size={17} /></span>}
                  <span className="acard__spacer" />
                  <small>{appText(`Заказ № ${r.order_id}`, `Заказ № ${r.order_id}`)}</small>
                </div>
              )}
              <small className="rcpt__note">{appText("Деньги идут напрямую водителю — Юлдаш их не держит.", "Аҡса туранан-тура йөрөтөүсегә бара — Юлдаш уны тотмай.")}</small>
            </section>

            {/* ─── Оценка второй стороны ─── */}
            {owner === getSessionGeneration() && <TaxiReceiptRating receipt={r} owner={owner} />}
            {owner === getSessionGeneration() && r.role === "passenger" && r.for_other &&
              <TaxiGuestAccessCard orderId={r.order_id} closed />}

            {/* ─── Ещё можно ─── */}
            <strong className="rcpt-more">{appText("Ещё можно", "Тағы мөмкин")}</strong>

            {!isDriver && (
              <ActionRow
                icon={thanked ? <IconCheck size={20} /> : <IconHeart size={20} />}
                title={thanked ? appText("«Рәхмәт» сказан", "Рәхмәт әйтелде") : appText("Сказать «рәхмәт»", "Рәхмәт әйтеү")}
                text={thanked ? appText("Водитель получил твоё спасибо", "Йөрөтөүсе һинең рәхмәтеңде алды") : appText("Тёплое спасибо водителю — без денег", "Йөрөтөүсегә йылы рәхмәт — аҡсаһыҙ")}
                busy={busy === "thanks"}
                enabled={!thanked}
                onClick={sayThanks}
              />
            )}
            {/* Есть только в вебе: деньгами — если водитель сам включил чаевые и оставил номер. */}
            {!isDriver && tip?.money && (
              <div className="pcard">
                <strong className="pcard__title">{appText("Можно и деньгами — по желанию", "Аҡса менән дә була — теләк буйынса")}</strong>
                <SbpPay phone={tip.money.sbp} name={tip.money.name} />
              </div>
            )}

            {isDriver && !r.paid && (
              /* Без этой кнопки заказ навсегда «не оплачен», если пассажир вышел и закрыл приложение. */
              <div className="pcard">
                <div className="rcpt-cash__head">
                  <span className="rcpt-cash__icon" aria-hidden><IconWallet size={20} /></span>
                  <span className="acard__stack acard__grow">
                    <strong className="pcab__name">{appText("Оплата не отмечена", "Түләү билдәләнмәгән")}</strong>
                    <span className="acard__sub">
                      {appText(
                        "Если деньги на руках — отметь. Так поездка закроется честно, а в отчёте не будет дыры.",
                        "Аҡса ҡулда булһа — билдәлә. Шунда сәфәр намыҫлы ябыла, отчётта тишек ҡалмай."
                      )}
                    </span>
                  </span>
                </div>
                <button type="button" className="btn-primary pform__submit" onClick={cashReceived} disabled={busy === "cash"}>
                  <IconWallet size={20} /> {busy === "cash" ? appText("Отмечаем…", "Билдәләйбеҙ…") : appText("Наличные получил", "Аҡсаны алдым")}
                </button>
              </div>
            )}

            <ActionRow icon={<IconShare size={20} />} title={appText("Поделиться чеком", "Чек менән бүлешеү")} text={appText("Отправить маршрут и сумму поездки", "Сәфәр юлын һәм суммаһын ебәреү")} onClick={() => shareReceipt(r)} />

            {/* Забытая вещь — обеим сторонам: чат снова открыт на 48 часов. */}
            <ActionRow
              icon={lostOpened ? <IconChat size={20} /> : <IconSearch size={20} />}
              title={lostOpened ? appText("Открыть чат поездки", "Сәфәр чатын асыу") : appText("Забыл вещь?", "Әйбер оноттоңмо?")}
              text={lostOpened ? appText("Чат открыт на 48 часов", "Чат 48 сәғәткә асылды") : appText("Связаться по этой поездке", "Был сәфәр буйынса бәйләнешеү")}
              busy={busy === "lost"}
              onClick={() => void lostItem(r)}
            />

            {breakdown && r.role === "passenger" && (
              <ActionRow
                icon={<IconClock size={20} />}
                title={appText("Новый заказ", "Яңы заказ")}
                text={appText("Проверить маршрут и цену", "Маршрутты һәм хаҡты тикшерергә")}
                onClick={() => {
                  if (currentReceipt()) navigate("/taxi", { state: { generation: owner, breakdownOrderId: r.order_id } });
                }}
              />
            )}

            {paymentDispute !== "unavailable" && ((r.counterparty_id ?? 0) > 0 || paymentDispute) && <ActionRow
              icon={<IconShield size={20} />}
              title={paymentDispute && typeof paymentDispute === "object"
                ? appText("Разбор оплаты", "Түләүҙе тикшереү")
                : appText("Оспорить оплату", "Түләү буйынса бәхәс асырға")}
              text={paymentDispute === "error"
                ? appText("Не получилось проверить разбор. Повторить", "Ҡарауҙы тикшереп булманы. Ҡабатларға")
                : paymentDispute && typeof paymentDispute === "object"
                  ? paymentDisputeNotice || incidentStatusLabel(paymentDispute.status, appText)
                  : paymentDispute === "loading"
                    ? appText("Загружаем разбор…", "Тикшереүҙе йөкләйбеҙ…")
                    : appText("Рассказать, что случилось", "Нимә булғанын һөйләргә")}
              busy={paymentDispute === "loading"}
              showFullText={Boolean(paymentDisputeNotice)}
              enabled={paymentDispute !== null || (r.counterparty_id ?? 0) > 0}
              onClick={() => {
                if (!currentReceipt()) return;
                if (paymentDispute === "error") {
                  setPaymentDispute("loading");
                  setDisputeRetry((value) => value + 1);
                } else if (paymentDispute && typeof paymentDispute === "object") {
                  setPaymentDisputeNotice("");
                  navigate(`/incidents/${paymentDispute.id}`);
                } else if (paymentDispute === null) {
                  setProblem("payment");
                }
              }}
            />}

            {problem === "payment" && paymentDispute === null && (r.counterparty_id ?? 0) > 0 && (
              <FileIncidentCard
                respondentId={r.counterparty_id ?? 0}
                respondentName={r.counterparty_name ?? ""}
                orderId={r.order_id}
                owner={owner}
                paymentDispute
                onCancel={() => setProblem("none")}
                onFiled={(incident) => {
                  if (!currentReceipt()) return;
                  setPaymentDispute({ id: incident.id, status: incident.status });
                  setProblem("none");
                  navigate(`/incidents/${incident.id}`);
                }}
                onExistingPaymentDispute={(dispute, notice) => {
                  if (!currentReceipt()) return;
                  setPaymentDispute(dispute);
                  setPaymentDisputeNotice(notice);
                  setProblem("none");
                }}
                onError={setErrText}
              />
            )}

            <ActionRow
              icon={<IconWarn size={20} />}
              title={breakdown
                ? appText("Оспорить итог", "Йомғаҡҡа ҡаршы сығырға")
                : appText("Проблема с поездкой", "Сәфәр менән проблема")}
              text={disputeFiled ? appText("Разбор уже открыт", "Ҡарау асылған") : appText("Сообщить или открыть разбор", "Хәбәр итеү йәки ҡарау асыу")}
              onClick={() => setProblem("choice")}
            />

            {problem === "choice" && (
              /* «Что случилось?» — две дороги: анонимная жалоба или двусторонний разбор. */
              <div className="settings-confirm settings-confirm--card settings-confirm--plain">
                <strong>{appText("Что случилось?", "Нимә булды?")}</strong>
                <ActionRow
                  icon={<IconFlag size={20} />}
                  title={appText("Сообщить о нарушении", "Боҙоу тураһында хәбәр итеү")}
                  text={appText("Анонимно, проверит человек", "Аноним, кеше тикшерәсәк")}
                  onClick={() => navigate(`/report?order=${r.order_id}`)}
                />
                {(r.counterparty_id ?? 0) > 0 && (
                  <ActionRow
                    icon={<IconShield size={20} />}
                    title={appText("Открыть разбор", "Ҡарауҙы асыу")}
                    text={appText("Выслушаем обе стороны", "Ике яҡты ла тыңлаясаҡбыҙ")}
                    onClick={() => setProblem("dispute")}
                  />
                )}
                <div className="settings-confirm__row">
                  <button type="button" className="btn-ghost" onClick={() => setProblem("none")}>
                    {appText("Закрыть", "Ябыу")}
                  </button>
                </div>
              </div>
            )}

            {problem === "dispute" && (r.counterparty_id ?? 0) > 0 && (
              <FileIncidentCard
                respondentId={r.counterparty_id ?? 0}
                respondentName={r.counterparty_name ?? ""}
                orderId={r.order_id}
                owner={owner}
                hideNonPayment={typeof paymentDispute === "object"}
                onCancel={() => setProblem("none")}
                onFiled={() => {
                  setDisputeFiled(true);
                  setProblem("none");
                  setErrText("");
                  setSuccessText(appText("Разбор открыт. Мы сообщим о решении.", "Ҡарау асылды. Ҡарар тураһында хәбәр итербеҙ."));
                }}
                onError={(text) => setErrText(text)}
              />
            )}

            {/* Пассажир может завершить оплату прямо из чека, если закрыл финальный экран. */}
            {!isDriver && !r.paid && (
              <PayTripCard kind="order" id={id} amountLabel={kopExactLabel(r.amount_kop)} canAct={currentReceipt} onPaid={load} />
            )}

            {successText && <p className="rcpt-msg rcpt-msg--ok">{successText}</p>}
            {errText && <p className="rcpt-msg rcpt-msg--err">{errText}</p>}
          </>
        )}
      </div>
    </>
  );
}
