// ================================================================
//  Пульс такси → /admin/taxi-pulse (RequireAdmin).
//  GET /admin/taxi/pulse — живая сводка: на линии / активные заказы / счётчики дня /
//  средний подбор / анти-фрод / воронка «смотрят цену → заказывают» / разбивка по городам.
//  Сводка и жалобы на цену (GET /admin/price-complaints) обновляются раз в 30 сек независимо.
//  Без Redis presence = 0 (панель честно показывает, не падает). Двуязычно, все состояния.
// ================================================================
import { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { fetchTaxiPulse, fetchPriceComplaints, type TaxiPulse, type TaxiFunnel, type PriceComplaint } from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { EmptyStateCard, RideCardSkeleton } from "../components/States";
import { AdminIntro, AdminTag, ListedError, ListedLoading } from "../components/adminUi";
import { IconCar, IconPin } from "../components/Icons";

const REFRESH_MS = 30_000;
const REQUEST_TIMEOUT_MS = 20_000;

type ReadError = "connection" | "access" | "timeout";

type PulseFeed<T> = {
  snapshot: { value: T; receivedAt: Date } | null;
  pending: boolean;
  error: ReadError | null;
};

function usePulseFeed<T>(read: (signal: AbortSignal) => Promise<T>, generation: string) {
  const [feed, setFeed] = useState<PulseFeed<T>>({ snapshot: null, pending: true, error: null });
  const active = useRef<{ controller: AbortController; deadline: ReturnType<typeof setTimeout> } | null>(null);

  const load = useCallback(() => {
    if (active.current || !generation || generation !== getSessionGeneration()) return;
    const controller = new AbortController();
    setFeed((previous) => ({ ...previous, pending: true }));

    function stop(): boolean {
      if (active.current?.controller !== controller) return false;
      clearTimeout(active.current.deadline);
      active.current = null;
      return generation === getSessionGeneration();
    }

    function fail(error: ReadError) {
      if (!stop()) return;
      setFeed((previous) => ({
        snapshot: error === "connection" ? previous.snapshot : null,
        pending: false,
        error,
      }));
    }

    const deadline = setTimeout(() => {
      controller.abort();
      // The body of a refusal can still be pending at the deadline.
      fail("timeout");
    }, REQUEST_TIMEOUT_MS);
    active.current = { controller, deadline };
    void read(controller.signal).then((value) => {
      if (stop()) setFeed({ snapshot: { value, receivedAt: new Date() }, pending: false, error: null });
    }, (error: unknown) => {
      const accessLost = error instanceof ApiError && (error.status === 401 || error.status === 403);
      fail(accessLost ? "access" : "connection");
    });
  }, [generation, read]);

  useLayoutEffect(() => {
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => {
      clearInterval(timer);
      const request = active.current;
      active.current = null;
      if (request) {
        clearTimeout(request.deadline);
        request.controller.abort();
      }
    };
  }, [load]);

  return { ...feed, load };
}

const pulseCounts = [
  "drivers_online", "orders_active", "orders_today", "done_today",
  "cancelled_today", "no_show_today", "gps_suspects_today", "contact_then_cancel_today",
] as const;

function validFunnel(funnel: TaxiFunnel): boolean {
  return [funnel.window_days, funnel.views_today, funnel.orders_today, funnel.views_period, funnel.orders_period]
    .every(Number.isFinite)
    && (funnel.percent_today === null || Number.isFinite(funnel.percent_today))
    && (funnel.percent_period === null || Number.isFinite(funnel.percent_period))
    && Array.isArray(funnel.by_day)
    && funnel.by_day.every((day) => day && typeof day.day === "string"
      && Number.isFinite(day.views) && Number.isFinite(day.orders));
}

async function readTaxiPulse(signal: AbortSignal): Promise<TaxiPulse> {
  const result = await fetchTaxiPulse(signal);
  if (!Array.isArray(result?.by_city)
    || !pulseCounts.every((name) => Number.isFinite(result[name]))
    || (result.avg_search_sec_today !== null && !Number.isFinite(result.avg_search_sec_today))
    || !result.by_city.every((city) => city && typeof city.city === "string"
      && Number.isFinite(city.online) && Number.isFinite(city.active))
    || (result.funnel != null && !validFunnel(result.funnel))) {
    throw new Error("Invalid taxi pulse response");
  }
  return result;
}

async function readPulseComplaints(signal: AbortSignal): Promise<PriceComplaint[]> {
  const result = await fetchPriceComplaints(50, signal);
  if (!Array.isArray(result?.items) || !result.items.every((item) => item
    && Number.isSafeInteger(item.id) && Number.isFinite(item.price)
    && typeof item.reason === "string" && typeof item.comment === "string")) {
    throw new Error("Invalid price complaint list");
  }
  return result.items;
}

/** «26.5» → «27%». Доля процента в такой метрике — шум, а не точность. */
const pct = (v: number | null): string => (v == null ? "—" : `${Math.round(v)}%`);

/** Средний подбор: до 100с — секундами, дальше — минутами (панель читается с одного взгляда). */
function formatSearchSec(sec: number, appText: (ru: string, ba: string) => string): string {
  return sec < 100 ? `${Math.trunc(sec)} ${appText("с", "с")}` : `${Math.trunc(sec / 60)} ${appText("мин", "мин")}`;
}

/** Строки расчёта приходят объектом или JSON. Показываем конечные ненулевые суммы обоих знаков. */
function breakdownText(b: PriceComplaint["breakdown"]): string {
  const lines = typeof b === "string" ? safeParse(b) : b;
  if (!lines || typeof lines !== "object" || Array.isArray(lines)) return "";
  return Object.entries(lines)
    .filter(([, value]) => {
      if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return false;
      const amount = Number(value);
      return Number.isFinite(amount) && amount !== 0;
    })
    .map(([key, value]) => `${key}: ${value}`)
    .join(" · ");
}

function safeParse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/** Плитка цифры: крупное значение + спокойная подпись; акцентные — мятная подложка. */
function PulseTile({ value, label, accent = false, step = 0 }: { value: string; label: string; accent?: boolean; step?: number }) {
  return (
    <div className={"pulse-tile" + (accent ? " is-accent" : "")} style={{ animationDelay: `calc(var(--cascade-in) * ${step})` }}>
      <b>{value}</b>
      <span>{label}</span>
    </div>
  );
}

/** «● 3 на линии» — компактная пара точка-цифра-подпись в строке города. */
function PulseDotStat({ count, label, tone }: { count: number; label: string; tone: "green" | "taxi" }) {
  return (
    <span className={"pulse-dot pulse-dot--" + tone}>
      <i aria-hidden />
      <b>{count}</b>
      <small>{label}</small>
    </span>
  );
}

/**
 * Воронка «смотрят цену → заказывают». Главная цифра для правки тарифа: без неё падение
 * заказов после надбавки выглядит как «людей мало», а не как «дорого».
 * Проценты — number | null: null значит «никто не смотрел», и это НЕ 0%.
 */
function PulseFunnelCard({ f }: { f: TaxiFunnel }) {
  const { appText } = useLang();
  const days = [...f.by_day].reverse();
  const top = Math.max(...f.by_day.map((x) => x.views), 1);
  return (
    <div className="acard acard--tight pulse-funnel">
      <div className="acard__row">
        <strong className="acard__title acard__grow">{appText("Смотрят цену → заказывают", "Хаҡты ҡарайҙар → заказ бирәләр")}</strong>
        <b className="pulse-funnel__pct">{pct(f.percent_today)}</b>
      </div>
      <small className="acard__date">
        {f.views_today === 0
          ? appText("Сегодня цену ещё никто не смотрел", "Бөгөн хаҡты әле бер кем ҡараманы")
          : appText(
              `Сегодня: ${f.orders_today} из ${f.views_today} заказали`,
              `Бөгөн: ${f.views_today} кешенән ${f.orders_today} заказ бирҙе`
            )}
      </small>
      {f.views_period > 0 && (
        <>
          <small className="acard__date">
            {appText(
              `За ${f.window_days} дней: ${pct(f.percent_period)} · ${f.orders_period} из ${f.views_period}`,
              `${f.window_days} көнгә: ${pct(f.percent_period)} · ${f.views_period} кешенән ${f.orders_period}`
            )}
          </small>
          {/* Столбики по дням, старые слева: высота — просмотры, залитая часть снизу — заказы. */}
          <div className="funnel-bars">
            {days.map((d) => (
              <div key={d.day} className="funnel-bar">
                <div className="funnel-bar__track">
                  <div className="funnel-bar__views" style={{ height: `${(d.views / top) * 100}%` }}>
                    <div className="funnel-bar__orders" style={{ height: d.views ? `${(d.orders / d.views) * 100}%` : "0%" }} />
                  </div>
                </div>
                <span>{d.day.slice(-2)}</span>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

/** Одна жалоба на цену: сумма, причина словами и то, что человек дописал сам. */
export function PriceComplaintCard({ c, detailed = false }: { c: PriceComplaint; detailed?: boolean }) {
  const { appText } = useLang();
  const reason =
    c.reason === "expensive_for_distance"
      ? appText("дорого для такого расстояния", "был ара өсөн ҡиммәт")
      : c.reason === "was_cheaper"
        ? appText("минуту назад было дешевле", "бер минут элек арзаныраҡ ине")
        : c.reason === "line_unclear"
          ? appText("не понял строку в счёте", "иҫәптәге юлды аңламаған")
          : appText("другое", "башҡа");
  const breakdown = breakdownText(c.breakdown);
  return (
    <article className="acard acard--tight">
      <div className="acard__row">
        <strong className="acard__title">{c.price} ₽</strong>
        <small className="acard__date acard__grow">{reason}</small>
        {detailed && c.handled && <AdminTag tone="green">{appText("Разобрано", "Ҡаралған")}</AdminTag>}
      </div>
      {/* На отдельном веб-экране видно и очередь (такси/доставка), и номер заказа. */}
      {detailed && (
        <small className="acard__date">
          {c.kind === "courier" ? appText("Доставка", "Илтеү") : appText("Такси", "Такси")}
          {c.order_id ? ` · ${appText("заказ", "заказ")} #${c.order_id}` : ""}
        </small>
      )}
      {c.comment && <small className="acard__micro">{c.comment}</small>}
      {breakdown && <small className="acard__date">{breakdown}</small>}
    </article>
  );
}

export default function AdminTaxiPulseScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <TaxiPulseForSession key={generation} generation={generation} />;
}

function TaxiPulseForSession({ generation }: { generation: string }) {
  const { appText, lang } = useLang();
  const navigate = useNavigate();
  const pulse = usePulseFeed(readTaxiPulse, generation);
  const complaints = usePulseFeed(readPulseComplaints, generation);
  const p = pulse.snapshot?.value;
  const receivedAt = pulse.snapshot?.receivedAt;
  const complaintItems = complaints.snapshot?.value;
  const pulseError = pulse.error === "access"
    ? appText("Доступ к сводке ограничен.", "Сводкаға инеү сикләнгән.")
    : p
      ? appText("Не удалось обновить сводку. Показаны последние данные.", "Сводканы яңыртып булманы. Һуңғы мәғлүмәт күрһәтелә.")
      : appText("Не удалось загрузить сводку.", "Сводканы йөкләп булманы.");
  const complaintsError = complaints.error === "access"
    ? appText("Доступ к списку жалоб ограничен.", "Зарҙар исемлегенә инеү сикләнгән.")
    : complaintItems
      ? appText("Не удалось обновить жалобы. Показан последний список.", "Зарҙарҙы яңыртып булманы. Һуңғы исемлек күрһәтелә.")
      : appText("Не удалось загрузить жалобы.", "Зарҙарҙы йөкләп булманы.");
  const timeFormat = new Intl.DateTimeFormat(lang === "ba" ? "ba-RU" : "ru-RU", {
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });

  return (
    <>
      <SubHeader title={appText("Пульс такси", "Такси пульсы")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>{appText("Живая сводка: обновляется каждые 30 секунд.", "Йәнле күҙәтеү: һәр 30 секунд һайын яңыра.")}</AdminIntro>

        {pulse.pending && !p && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {pulse.error && (pulse.pending
          ? <AdminIntro>{pulseError}</AdminIntro>
          : <ListedError message={pulseError} onRetry={pulse.load} />)}
        {receivedAt && (
          <AdminIntro>
            {appText("Обновлено", "Яңыртылды")} <time dateTime={receivedAt.toISOString()}>{timeFormat.format(receivedAt)}</time>
          </AdminIntro>
        )}

        {p && (
          <>
            <div className="pulse-row">
              <PulseTile value={String(p.drivers_online)} label={appText("на линии", "линияла")} accent />
              <PulseTile value={String(p.orders_active)} label={appText("активных заказов", "актив заказ")} accent />
            </div>
            <div className="pulse-row">
              <PulseTile value={String(p.orders_today)} label={appText("заказов сегодня", "бөгөн заказ")} step={1} />
              <PulseTile value={String(p.done_today)} label={appText("завершено", "тамамланды")} step={1} />
            </div>
            <div className="pulse-row">
              <PulseTile value={String(p.cancelled_today)} label={appText("отмен", "кире алыу")} step={2} />
              <PulseTile value={String(p.no_show_today)} label={appText("не вышли", "сыҡманы")} step={2} />
              <PulseTile
                value={p.avg_search_sec_today != null ? formatSearchSec(p.avg_search_sec_today, appText) : "—"}
                label={appText("средний подбор", "уртаса эҙләү")}
                step={2}
              />
            </div>
            {/* Есть только в вебе: анти-фрод счётчики дня — той же плиткой, чтобы не потерять. */}
            <div className="pulse-row">
              <PulseTile value={String(p.gps_suspects_today)} label={appText("GPS-подозрения", "GPS-шик")} step={3} />
              <PulseTile value={String(p.contact_then_cancel_today)} label={appText("контакт → отмена", "контакт → кире")} step={3} />
            </div>

            {p.funnel && <PulseFunnelCard f={p.funnel} />}

            <strong className="acard__title">{appText("По городам", "Ҡалалар буйынса")}</strong>
            {p.by_city.length === 0 ? (
              <EmptyStateCard
                icon={<IconCar size={34} />}
                title={appText("Пока тихо", "Әлегә тыныс")}
                text={appText("Нет водителей на линии и активных заказов", "Линияла йөрөтөүселәр һәм актив заказдар юҡ")}
              />
            ) : (
              p.by_city.map((c) => (
                <div key={c.city} className="pulse-city">
                  <span className="pulse-city__pin" aria-hidden><IconPin size={18} /></span>
                  <strong>{c.city}</strong>
                  <PulseDotStat count={c.online} label={appText("на линии", "линияла")} tone="green" />
                  <PulseDotStat count={c.active} label={appText("заказы", "заказдар")} tone="taxi" />
                </div>
              ))
            )}
          </>
        )}

        <strong className="acard__title">{appText("Не согласны с ценой", "Хаҡ менән килешмәйҙәр")}</strong>
        {complaints.pending && !complaintItems && <ListedLoading />}
        {complaints.error && (complaints.pending
          ? <AdminIntro>{complaintsError}</AdminIntro>
          : <ListedError message={complaintsError} onRetry={complaints.load} />)}
        {complaintItems?.length === 0 && (
          <AdminIntro>{appText("Жалоб нет", "Зарҙар юҡ")}</AdminIntro>
        )}
        {complaintItems?.map((c) => <PriceComplaintCard key={c.id} c={c} />)}
      </div>
    </>
  );
}
