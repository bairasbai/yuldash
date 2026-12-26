// ================================================================
//  «Мой заработок» водителя (GET /driver/earnings?period=week|month|all).
//  Плитки заработано ₽ / поездок + разбивка по дням с барами.
//  Суммы — в РУБЛЯХ (debt.py::driver_earnings), не копейки.
//  Нули для новичка. Приватная история доступна через RequireAuth.
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchDriverEarnings,
  type DriverEarnings,
  type EarningsPeriod,
} from "../api/driver";
import { LoadingList, ErrorState, EmptyStateCard } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { EarnPeriodChips, MoneyDayRow, MoneyLine, MoneySectionHeader, MoneyTotalsCard } from "../components/moneyUi";
import { IconCalendar, IconCar, IconClockCal } from "../components/Icons";

import { pluralRu } from "../utils/format";
type ReadResult =
  | { status: "loading" }
  | { status: "error"; request: AbortController }
  | { status: "ready"; data: DriverEarnings };

export default function DriverEarningsScreen() {
  const { status, user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const owner = getAccountSession();
  if (status !== "authed" || !owner || owner.userId !== user?.id || owner.generation !== generation) {
    return <LoadingList count={2} />;
  }
  return <DriverEarningsForAccount key={`${owner.userId}:${generation}`} userId={owner.userId} generation={generation} />;
}

function DriverEarningsForAccount({ generation, userId }: { generation: string; userId: number }) {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [selection, setSelection] = useState<{ period: EarningsPeriod }>({ period: "week" });
  const { period } = selection;
  const currentPeriod = useRef<EarningsPeriod>("week");
  const [result, setResult] = useState<ReadResult>({ status: "loading" });
  const pending = useRef<AbortController | null>(null);

  const cancelRead = useCallback(() => {
    pending.current?.abort();
    pending.current = null;
  }, []);

  // При уходе погасить сохранённый Retry до пассивной очистки эффекта.
  useLayoutEffect(() => cancelRead, [cancelRead]);

  const load = useCallback(async (requestedPeriod: EarningsPeriod) => {
    const owner = { generation, userId };
    if (currentPeriod.current !== requestedPeriod || !isAccountSession(owner)) return;

    cancelRead();
    const request = new AbortController();
    pending.current = request;
    setResult({ status: "loading" });
    const isCurrent = () => pending.current === request && !request.signal.aborted && isAccountSession(owner);

    try {
      const data = await fetchDriverEarnings(requestedPeriod, request.signal);
      if (!isCurrent()) return;
      if (data?.period !== requestedPeriod) {
        setResult({ status: "error", request });
        return;
      }
      setResult({ status: "ready", data });
    } catch {
      if (isCurrent()) setResult({ status: "error", request });
    }
  }, [cancelRead, generation, userId]);

  useEffect(() => {
    void load(selection.period);
    return cancelRead;
  }, [cancelRead, load, selection]);

  function selectPeriod(nextPeriod: EarningsPeriod) {
    if (currentPeriod.current === nextPeriod) return;
    currentPeriod.current = nextPeriod;
    cancelRead();
    setResult({ status: "loading" });
    // Новое чтение нужно и при быстром возврате к тому же периоду до следующего рендера.
    setSelection({ period: nextPeriod });
  }

  const data = result.status === "ready" ? result.data : null;
  const maxSum = data ? Math.max(1, ...data.by_day.map((d) => d.sum)) : 1;
  /** "2026-07-14" → "14.07", как shortDay в приложении; неожиданный формат — как есть. */
  const shortDay = (iso: string) => (iso.length >= 10 && iso[4] === "-" && iso[7] === "-" ? `${iso.slice(8, 10)}.${iso.slice(5, 7)}` : iso);
  const tripsWord = (n: number) => pluralRu(n, "поездка", "поездки", "поездок");
  const fmt = (n: number) => n.toLocaleString("ru-RU");

  return (
    <>
      <SubHeader title={appText("Мой заработок", "Минең табыш")} onBack={() => navigate(-1)} />
      <div className="cabinet">
        {/* Период — чипами с иконками, как EarnPeriodChip в приложении. */}
        <EarnPeriodChips
          period={period}
          onSelect={selectPeriod}
          items={[
            { key: "week", label: appText("Неделя", "Аҙна"), icon: <IconCalendar size={16} /> },
            { key: "month", label: appText("Месяц", "Ай"), icon: <IconCalendar size={16} /> },
            { key: "all", label: appText("Всё время", "Бөтә ваҡыт"), icon: <IconClockCal size={16} /> },
          ]}
        />

        {result.status === "loading" && <LoadingList count={2} />}
        {result.status === "error" && (
          <ErrorState onRetry={() => {
            if (pending.current === result.request) void load(period);
          }} />
        )}

        {data && (
          <>
            <MoneyTotalsCard label={appText("Заработано", "Табыш")} value={`${fmt(data.total)} ₽`}>
              <MoneyLine icon={<IconCar size={16} />} label={appText("Поездок", "Сәфәр")} value={fmt(data.trips)} />
            </MoneyTotalsCard>

            {data.by_day.length === 0 ? (
              <EmptyStateCard
                icon={<IconCar size={30} />}
                title={appText("Пока нет завершённых поездок", "Тамамланған сәфәрҙәр әлегә юҡ")}
                text={appText(
                  "Заверши первую поездку — и заработок появится здесь.",
                  "Беренсе сәфәрҙе тамамла — табыш бында күренер."
                )}
              />
            ) : (
              <>
                <MoneySectionHeader
                  title={appText("По дням", "Көндәр буйынса")}
                  caption={appText("Сумма и число поездок за каждый день.", "Һәр көн өсөн сумма һәм сәфәр һаны.")}
                />
                <div className="money-days">
                  {data.by_day.map((d, i) => (
                    <MoneyDayRow
                      key={d.date}
                      index={i}
                      date={shortDay(d.date)}
                      value={`${fmt(d.sum)} ₽`}
                      fraction={d.sum / maxSum}
                      caption={appText(`${d.trips} ${tripsWord(d.trips)}`, `${d.trips} сәфәр`)}
                    />
                  ))}
                </div>
              </>
            )}
            <p className="dl-hint">
              {appText(
                "Суммы — по фактической цене завершённых заказов. Комиссия платформы — отдельно.",
                "Суммалар — тамамланған заказдарҙың факт хаҡы буйынса. Платформа комиссияһы — айырым."
              )}
            </p>
          </>
        )}
      </div>
    </>
  );
}
