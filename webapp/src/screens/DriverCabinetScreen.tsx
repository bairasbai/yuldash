import { fetchChildRestraintCapability } from "../api/bookingCommands";
import { CHILD_RESTRAINT_TITLE, validChildRestraintCount } from "../utils/childRestraint";
// ================================================================
//  Кабинет водителя. RequireAuth.
//  • Тумблер «Я на линии» (POST /driver/online)
//  • Плашка статуса проверки (GET /driver/status: docs_status)
//  • Опубликовать поездку → /create-ride
//  • Заявки пассажиров → /requests-feed
//  • Мои поездки / Архив (GET /driver/rides?status=all) — счётчики
//  • Регулярные маршруты (GET/POST/DELETE /driver/schedule)
//  • Ссылки: Мой заработок, Boost, стать таксистом (заглушка волны 4)
// ================================================================
import { confirmSaved, recognizedDriverVerdict } from "../utils/taxiAdmission";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import PriorityCard from "../components/PriorityCard";
import { useLang } from "../i18n/lang";
import { API_BASE, ApiError, getSessionGeneration } from "../api/client";
import { bookingCommandOwner } from "../utils/bookingCommandStore";
import { useDriverBookingDecisions } from "../utils/useDriverBookingDecisions";
import {
  fetchDriverStatus,
  setDriverOnline,
  setDriverGender,
  setTipsSbp,
  fetchRideTips,
  type RideTips,
  fetchDriverRides,
  fetchMySchedules,
  createSchedule,
  deleteSchedule,
  cancelRide,
  completeRide,
  type DriverStatus,
  type DriverSchedule,
} from "../api/driver";
import {
  fetchDriverBookings,
  type DriverBooking,
} from "../api/bookings";
import type { CodriverSummary, Ride } from "../api/rides";
import { LoadingList, ErrorState, EmptyStateCard } from "../components/States";
import RideEditActions from "../components/RideEditActions";
import RideRescheduleAction from "../components/RideRescheduleAction";
import RideSeriesReview from "../components/RideSeriesReview";
import RideDepartureAction from "../components/RideDepartureAction";
import RideCloseBoardingAction from "../components/RideCloseBoardingAction";
import RideCloseDetourRequestsAction from "../components/RideCloseDetourRequestsAction";
import RideSeatReviewAction from "../components/RideSeatReviewAction";
import DriverPassengers from "../components/DriverPassengers";
import RideShareNote from "../components/RideShareNote";
import CodriverInvitations from "../components/CodriverInvitations";
import RideCodriverAction from "../components/RideCodriverAction";
import DeclineBookingButton from "../components/DeclineBookingButton";
import { SeasonalDetourNotice } from "../components/SeasonalDetourNotice";
import { BookingCompositionSummary } from "../components/BookingComposition";
import { BaggageFareAgreement } from "../components/BaggageFareAgreement";
import { DriverChildRestraintStock } from "../components/DriverChildRestraintStock";
import { BookingChildRestraintSummary } from "../components/BookingChildRestraint";
import { BookingSegmentNote } from "../components/PickupStopChoice";
import { SubHeader } from "./ConsentsScreen";
import { useAuth } from "../auth/AuthProvider";
import { DriverPaySettingsCard } from "../components/DriverPaySettingsCard";
import { DriverBankRecipientCard } from "../components/DriverBankRecipientCard";
import { ReturnRideAction, useReturnRideAction } from "../components/ReturnRideAction";
import { BookingTraveler } from "../components/BookingTraveler";
import { useVisibleInterval } from "../utils/useVisibleInterval";
import { useFeatures } from "../features";
import { isOpen } from "../featureRules";
import {
  ArchiveRideRow,
  CabinetMetric,
  SectionHeader,
  SettingSwitchRow,
  SettingsGroup,
  SettingsNavRow,
} from "../components/cabinetUi";
import { formatWhen, priceLabel } from "../utils/format";
import { onboardPassengers, rideCancelOnboardWarning } from "../utils/rideCancelWarning";
import {
  IconArrow,
  IconRides,
  IconRequest,
  IconRocket,
  IconWallet,
  IconCalendar,
  IconTrash,
  IconCheck,
  IconChevron,
  IconCar,
  IconClock,
  IconWarn,
  IconIdCard,
  IconProfile,
  IconReceipt,
  IconShield,
  IconShare,
  IconTrend,
} from "../components/Icons";

type Status = "loading" | "error" | "ready";

const WD_RU = ["", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const WD_BA = ["", "Дш", "Сш", "Шр", "Кс", "Йм", "Шб", "Йк"];

/** Плашка статуса модерации водителя. */
function VerifyBanner({ docs }: { docs: string }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  if (docs === "verified") {
    return (
      <div className="consents__status" style={{ marginTop: 12 }}>
        <IconCheck size={16} /> {appText("Ты проверенный водитель", "Һин тикшерелгән йөрөтөүсе")}
      </div>
    );
  }
  const map: Record<string, { Icon: (p: { size?: number }) => JSX.Element; ru: string; ba: string; cta: boolean }> = {
    pending: {
      Icon: IconClock,
      ru: "Документы на проверке. Обычно это занимает недолго.",
      ba: "Документтар тикшереүҙә. Ғәҙәттә оҙаҡ түгел.",
      cta: false,
    },
    rejected: {
      Icon: IconWarn,
      ru: "Проверка не пройдена. Проверь фото и отправь снова.",
      ba: "Тикшереү үтмәне. Фотоны ҡара һәм ҡабат ебәр.",
      cta: true,
    },
    none: {
      Icon: IconIdCard,
      ru: "Чтобы возить пассажиров, пройди проверку водителя.",
      ba: "Юлаусы йөрөтөр өсөн водитель тикшереүен үт.",
      cta: true,
    },
  };
  const m = map[docs] ?? map.none;
  return (
    <button
      type="button"
      className={"trust-cta" + (m.cta ? "" : " is-static")}
      onClick={() => m.cta && navigate("/verify-driver")}
      disabled={!m.cta}
      style={{ marginTop: 12 }}
    >
      <span className="trust-cta__emoji"><m.Icon size={22} /></span>
      <span className="trust-cta__text">{appText(m.ru, m.ba)}</span>
      {m.cta && <IconChevron size={20} />}
    </button>
  );
}

export default function DriverCabinetScreen() {
  const { appText, lang } = useLang();
  const { user } = useAuth();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const returnRide = useReturnRideAction();
  // Такси выключено на сервере (`/config/features`) — без линии, приоритета, поездок такси и
  // готовности к работе, как в Android (taxiOn, ProfileScreen.kt). Анкета таксиста и сроки
  // документов остаются: набор идёт и до запуска.
  const features = useFeatures();
  const taxiOn = isOpen("taxi", features);
  const codriverOn = features.rides && features.rideshare_codriver;

  const [status, setStatus] = useState<Status>("loading");
  const [driver, setDriver] = useState<DriverStatus | null>(null);
  const [womanBusy, setWomanBusy] = useState(false);

  /**
   * Заявить/снять «женщина за рулём». Снимаем в пустое значение, а не в «male»:
   * пол — добровольное поле, и передумать человек может без объяснений.
   */
  async function toggleWoman() {
    if (!driver || womanBusy) return;
    const next = driver.gender === "female" ? "" : "female";
    setWomanBusy(true);
    setDriver({ ...driver, gender: next }); // оптимистично
    try {
      const st = await setDriverGender(next);
      setDriver(st);
    } catch {
      setDriver({ ...driver, gender: driver.gender }); // откат
    } finally {
      setWomanBusy(false);
    }
  }
  const [rides, setRides] = useState<Ride[]>([]);
  const updateCodriver = useCallback((rideId: number, codriver: CodriverSummary | null) => {
    setRides(list => list.map(ride => ride.id === rideId && (ride.codriver ?? null) !== codriver ? { ...ride, codriver } : ride));
  }, []);
  const ridesRequest = useRef(0);
  const [schedules, setSchedules] = useState<DriverSchedule[]>([]);
  const [finishing, setFinishing] = useState<number | null>(null);
  const [finishNote, setFinishNote] = useState("");
  // Заявки и пассажиры в машине из последнего ответа этого входа.
  const [cabinetBookings, setCabinetBookings] = useState<{
    generation: string; pending: DriverBooking[]; onboard: DriverBooking[];
  }>();
  const [passengersReload, setPassengersReload] = useState(0);

  /** Завершить рейс целиком (POST /rides/{id}/complete) — закрывает все брони разом. */
  async function finishRide(rideId: number) {
    if (finishing) return;
    setFinishing(rideId);
    setFinishNote("");
    try {
      await completeRide(rideId);
      setRides((prev) => prev.map((x) => (x.id === rideId ? { ...x, status: "done" } : x)));
      setPassengersReload((n) => n + 1);
    } catch (e) {
      setFinishNote(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось завершить. Проверь сеть.", "Тамамлап булманы. Селтәрҙе тикшер.")
      );
    } finally {
      setFinishing(null);
    }
  }

  const generation = getSessionGeneration();
  const pending = cabinetBookings?.generation === generation ? cabinetBookings.pending : [];
  const onboard = cabinetBookings?.generation === generation ? cabinetBookings.onboard : [];
  const [recipientRevision, setRecipientRevision] = useState(0);
  const recipientChanged = useCallback(() => { setRecipientRevision((version) => version + 1); }, []);
  const userId = user?.id;
  const accountCreatedAt = user?.created_at;
  const decisionOwner = useMemo(() => bookingCommandOwner(
    userId === undefined ? null : { id: userId, created_at: accountCreatedAt }, generation,
  ), [userId, accountCreatedAt, generation]);
  const decisions = useDriverBookingDecisions(decisionOwner, () => setPassengersReload(n => n + 1));

  /**
   * Снять рейс целиком (POST /rides/{id}/cancel).
   *
   * Раньше этого в вебе не было вообще: сломалась машина — и снять поездку с сайта нечем,
   * а пассажиры выходят к дороге (аудит сценариев 30.08, P0). Спрашиваем подтверждение и
   * называем число людей, которых это касается: отмена за час до выезда — не то же самое,
   * что отмена за сутки, и человек должен это понимать до нажатия.
   */
  async function dropRide(r: Ride, onCancelled?: () => void) {
    if (finishing) return;
    // RS-02 А: занятое — из серверного seats_booked (правда живых броней), а не «всего − остаток».
    const занято = Math.max(r.seats_booked ?? ((r.seats_total ?? 0) - (r.seats_left ?? 0)), 0);
    const вопрос = занято > 0
      ? appText(
          `Снять поездку? Забронировано мест: ${занято}. Пассажирам придёт уведомление.`,
          `Сәфәрҙе алырғамы? Бронләнгән урындар: ${занято}. Юлсыларға хәбәр китә.`
        )
      : r.has_bookings ? appText("Снять поездку? Участники заявок получат уведомление.",
                                 "Сәфәрҙе алырғамы? Заявкала ҡатнашыусылар хәбәр аласаҡ.")
      : appText("Снять поездку? Её больше не будет видно в ленте.",
                "Сәфәрҙе алырғамы? Ул таҫмала күренмәйәсәк.");
    // Кто-то уже в машине (решение 23.10.2026): довёз — «Завершить рейс»; снимает — им и близким придёт весть.
    const вМашине = onboardPassengers(r.id, onboard);
    if (!window.confirm(вМашине > 0 ? `${вопрос}\n\n${rideCancelOnboardWarning(вМашине, appText)}` : вопрос)) return;
    setFinishing(r.id);
    setFinishNote("");
    try {
      await cancelRide(r.id);
      setRides((prev) => prev.map((x) => (x.id === r.id ? { ...x, status: "cancelled" } : x)));
      setPassengersReload((n) => n + 1);
      onCancelled?.();
    } catch (e) {
      setFinishNote(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось снять поездку. Проверь сеть.",
                    "Сәфәрҙе алып булманы. Селтәрҙе тикшер.")
      );
    } finally {
      setFinishing(null);
    }
  }

  function cancelRideButton(ride: Ride, onCancelled?: () => void) {
    return (
      <button type="button" className="driver-ride__outlined is-danger"
        onClick={() => void dropRide(ride, onCancelled)} disabled={finishing === ride.id}>
        {appText("Снять поездку", "Сәфәрҙе алыу")}
      </button>
    );
  }

  function rescheduleAction(ride: Ride, onSaved?: () => void) {
    return <RideRescheduleAction ride={ride} onChanged={next => {
      setRides(prev => prev.map(item => item.id === ride.id ? {
        ...item, depart_at: next.depart_at, stop_boarding_minutes: next.stop_boarding_minutes,
        terms_version: next.terms_version, can_reschedule: next.can_reschedule,
      } : item));
      setPassengersReload(value => value + 1);
      onSaved?.();
    }} />;
  }

  function editRideActions(ride: Ride, onSaved?: () => void) {
    return <RideEditActions ride={ride} editOnly onChanged={next => {
      if (!next) return;
      setRides(prev => prev.map(item => item.id === ride.id ? {
        ...next, series_managed: item.series_managed, has_bookings: item.has_bookings,
      } : item));
      setPassengersReload(value => value + 1);
      onSaved?.();
    }} />;
  }

  async function shareRide(rideId: number) {
    const link = `${API_BASE}/r/${rideId}${ru ? "" : "?lang=ba"}`;
    // The public card checks visibility before showing any trip details.
    const text = `${appText("Поездка в Юлдаше", "Юлдашта сәфәр")}\n${link}`;
    if (navigator.share) {
      try {
        await navigator.share({ title: "Юлдаш", text });
        return;
      } catch {
        /* отменил — не ошибка */
      }
    }
    try {
      await navigator.clipboard.writeText(text);
      setFinishNote(appText("Ссылка скопирована", "Һылтанма күсерелде"));
      window.setTimeout(() => setFinishNote(""), 1600);
    } catch {
      /* буфер недоступен — молчим, экран цел */
    }
  }

  const [onlineBusy, setOnlineBusy] = useState(false);
  const [onlineError, setOnlineError] = useState("");
  const onlineMutation = useRef(false);

  // После ответа на бронь или изменения рейса обновляем пассажиров и число мест,
  // не перезагружая кабинет: выбранные, но не отправленные оценки остаются на месте.
  const pendingRequest = useRef(0);
  const loadPending = useCallback((signal?: AbortSignal) => {
    const request = ++pendingRequest.current;
    fetchDriverBookings(signal)
      .then((rows) => {
        if (signal?.aborted || request !== pendingRequest.current || generation !== getSessionGeneration()) return;
        setCabinetBookings({
          generation,
          pending: rows.filter((b) => b.status === "pending"),
          onboard: rows.filter((b) => b.status === "onboard"),
        });
      })
      .catch(() => { /* Сохраняем последний ответ до свежего чтения. */ });
  }, [generation]);

  useEffect(() => {
    if (passengersReload === 0) return;
    const ac = new AbortController();
    const request = ++ridesRequest.current;
    loadPending(ac.signal);
    fetchDriverRides("all", ac.signal)
      .then((rows) => {
        if (!ac.signal.aborted && request === ridesRequest.current) setRides(rows);
      })
      .catch(() => { /* При ошибке сохраняем последний полученный список поездок. */ });
    return () => ac.abort();
  }, [loadPending, passengersReload]);

  const load = useCallback((signal?: AbortSignal) => {
    const request = ++ridesRequest.current;
    setStatus("loading");
    // Статус и поездки — на проде есть; расписание может появиться после мержа release (мягко).
    Promise.all([
      fetchDriverStatus(signal),
      fetchDriverRides("all", signal).catch(() => null),
    ])
      .then(([st, rd]) => {
        if (signal?.aborted) return;
        setDriver(st);
        if (rd && request === ridesRequest.current) setRides(rd);
        setStatus("ready");
      })
      .catch((e) => {
        if (signal?.aborted || e?.name === "AbortError") return;
        setStatus("error");
      });
    fetchMySchedules(signal)
      .then(setSchedules)
      .catch(() => setSchedules([])); // 404 до релиза → без расписания
    // Ждущие брони — мягко: не смогли получить, кабинет всё равно работает.
    loadPending(signal);
  }, [loadPending]);

  useEffect(() => {
    const ac = new AbortController();
    load(ac.signal);
    return () => ac.abort();
  }, [load]);
  async function toggleOnline() {
    const isCurrent = () => generation === getSessionGeneration();
    if (!driver || onlineMutation.current || !isCurrent()) return;
    const next = !driver.online;
    onlineMutation.current = true;
    setOnlineBusy(true);
    setOnlineError("");
    try {
      await confirmSaved(
        () => setDriverOnline(next, generation),
        () => fetchDriverStatus(undefined, generation),
        value => value?.online === next,
        isCurrent,
      );
      if (isCurrent()) setDriver(previous => previous && { ...previous, online: next });
    } catch (error) {
      if (isCurrent()) {
        setOnlineError(error instanceof ApiError && error.message ? error.message :
          appText("Не удалось изменить статус. Попробуй ещё раз.", "Статусты үҙгәртеп булманы. Ҡабат ҡара."));
      }
    } finally {
      onlineMutation.current = false;
      if (isCurrent()) setOnlineBusy(false);
    }
  }

  const activeRides = useMemo(
    () => rides.filter((r) => !r.status || r.status === "active"),
    [rides]
  );
  useVisibleInterval(10000, loadPending, activeRides.length > 0 || pending.length > 0 || onboard.length > 0);

  const stockRidesAvailable = !!decisionOwner && activeRides.some(ride =>
    ride.driver_id === decisionOwner.userId && ride.direct_booking_policy_v52 === true && !ride.has_departed && !ride.boarding_closed);
  const [stockCapabilityAttempt, setStockCapabilityAttempt] = useState(0);
  const [stockCapability, setStockCapability] = useState<{ generation: string; state: "enabled" | "disabled" | "error" }>();
  useEffect(() => {
    if (!stockRidesAvailable) return;
    const controller = new AbortController();
    const update = (state: NonNullable<typeof stockCapability>["state"]) => {
      if (!controller.signal.aborted && generation === getSessionGeneration()) setStockCapability({ generation, state });
    };
    void fetchChildRestraintCapability(controller.signal).then(capability =>
      update(capability.driver ? "enabled" : "disabled"), () => update("error"));
    return () => controller.abort();
  }, [generation, stockCapabilityAttempt, stockRidesAvailable]);
  const stockStatus = stockCapability?.generation === generation ? stockCapability.state : undefined;

  const doneRides = useMemo(() => rides.filter((r) => r.status === "done"), [rides]);
  const archive = useMemo(
    () => rides.filter((r) => r.status === "done" || r.status === "cancelled" || r.status === "expired"),
    [rides]
  );
  const passengersServed = useMemo(
    () => doneRides.reduce((sum, r) => sum + Math.max(0, r.seats_total - r.seats_left), 0),
    [doneRides]
  );
  const freeSeats = useMemo(() => activeRides.reduce((sum, r) => sum + (r.boarding_closed ? 0 : Math.max(0, r.seats_left)), 0), [activeRides]);
  const ratingText = user?.rating != null ? user.rating.toFixed(1) : "—";

  const decisionRecovery = (decisions.loadError || decisions.pending.length > 0 || decisions.note) ? (
    <>
      {decisions.loadError && (
        <div className="act-card">
          <p role="status">{appText("Не удалось открыть сохранённые решения.", "Һаҡланған ҡарарҙарҙы асып булманы.")}</p>
          <button type="button" className="btn-ghost" disabled={decisions.busy} onClick={decisions.retryLoad}>
            {appText("Повторить проверку", "Тикшереүҙе ҡабатлау")}
          </button>
        </div>
      )}
      {decisions.pending.map(decision => (
        <div className="act-card" key={decision.key}>
          <p>
            {decision.action === "child_restraint_refusal" ? appText(...CHILD_RESTRAINT_TITLE)
              : decision.action === "confirm_child_restraint" ? appText("Подтверждение кресла", "Ултырғысты раҫлау")
              : decision.action === "confirm_baggage_surcharge" ? appText("Подтверждение багажа и заявки", "Йөктө һәм заявканы раҫлау")
              : decision.action === "confirm" || decision.action === "confirm_assisted"
              ? appText("Подтверждение брони", "Бронды раҫлау")
              : appText("Отклонение брони", "Бронды кире ҡағыу")} №{decision.bookingId}
          </p>
          <div className="act-card__actions">
            <button type="button" className="btn-ghost" disabled={decisions.busy} onClick={() => void decisions.check(decision)}>
              {appText("Проверить запрос", "Һорауҙы тикшереү")}
            </button>
            <button type="button" className="btn-ghost" disabled={decisions.busy} onClick={() => void decisions.repeat(decision)}>
              {appText("Повторить тот же запрос", "Шул уҡ һорауҙы ҡабатлау")}
            </button>
            <button type="button" className="btn-ghost" disabled={decisions.busy} onClick={() => void decisions.check(decision, true)}>
              {appText("Закрыть запрос", "Һорауҙы ябыу")}
            </button>
          </div>
        </div>
      ))}
      {decisions.note && <p role="status" className="taxi-note">{decisions.note}</p>}
    </>
  ) : null;

  return (
    <>
      <SubHeader title={appText("Кабинет водителя", "Йөрөтөүсе кабинеты")} onBack={() => navigate(-1)} />

      {status === "loading" && <LoadingList count={2} />}
      {status === "error" && <ErrorState onRetry={() => load()} />}

      {user && <CodriverInvitations key={`${user.id}:${generation}`} owner={{ userId: user.id, generation }} open={codriverOn} />}
      {(status !== "ready" || !driver) && decisionRecovery && <div className="cabinet">{decisionRecovery}</div>}

      {status === "ready" && driver && (
        <div className="cabinet">
          {/* Порядок блоков — как в Android DriverCabinetContent: заголовок, проверка, «на линии»,
              тумблеры, метрики, мои маршруты, брони, пассажиры, приоритет, архив, регулярные, разделы. */}
          <div className="cabinet__intro">
            <h2>{appText("Маршруты и проверка", "Маршруттар һәм тикшереү")}</h2>
            <p>{appText("Публикуй поездки, проходи проверку и поднимай маршрут выше.", "Сәфәр баҫтыр, тикшереү үт һәм маршрутты өҫкә күтәр.")}</p>
          </div>
          {/* Сайт шлёт точку на весь рейс (Д2) — видно сразу, без прокрутки. */}
          <RideShareNote />
          <VerifyBanner docs={recognizedDriverVerdict(driver)} />
          {user && <DriverPaySettingsCard key={user.id + ":" + generation} userId={user.id} generation={generation}
            recipientRevision={recipientRevision} />}
          {user && <DriverBankRecipientCard key={"bank:" + user.id + ":" + generation} userId={user.id} generation={generation}
            onRecipientChanged={recipientChanged} />}

          {taxiOn && (
            <SettingsGroup>
              <SettingSwitchRow
                icon={<IconCar size={24} />}
                title={appText("Я на линии", "Мин эштә")}
                subtitle={
                  driver.online
                    ? appText("Пассажиры видят, что ты сейчас на линии", "Пассажирҙар һинең линияла икәнеңде күрә")
                    : appText("Включи, когда готов везти", "Йөрөтөргә әҙер булғас ҡабыҙ")
                }
                checked={driver.online}
                onChange={() => void toggleOnline()}
                disabled={onlineBusy}
              />
              {onlineError && <p className="docs-notice is-error" role="alert">{onlineError}</p>}
            </SettingsGroup>
          )}

          {/* «Я — женщина за рулём». Заявка, а не подтверждение: бейдж и женские
              заказы такси включает модератор по фото прав. Без этого тумблера на
              сайте фильтр «только женщина» некому было наполнять — женщина-водитель
              просто не могла о себе заявить. */}
          <SettingsGroup>
            <SettingSwitchRow
              icon={<IconProfile size={24} />}
              title={appText("Я — женщина за рулём", "Мин — рулдә ҡатын-ҡыҙ")}
              subtitle={
                driver.gender === "female"
                  ? appText(
                      "Бейдж включит модератор, сверив с фото прав. Так фильтр «только женщины» остаётся настоящим.",
                      "Билдәне модератор права фотоһы менән сағыштырып ҡабыҙа. Шулай «тик ҡатын-ҡыҙ» фильтры ысын булып ҡала."
                    )
                  : appText(
                      "По желанию: пассажирки увидят бейдж и смогут заказать такси только к женщине за рулём",
                      "Теләк буйынса: пассажир ҡатын-ҡыҙҙар билдәне күрер һәм тик ҡатын-ҡыҙ йөрөтөүсегә такси заказлай алыр"
                    )
              }
              checked={driver.gender === "female"}
              onChange={() => void toggleWoman()}
              disabled={womanBusy}
            />
          </SettingsGroup>

          {/* Денежные чаевые — по желанию. Без номера пассажир вообще не увидит
              такой возможности: телефон водителя до его согласия наружу не идёт. */}
          <TipsSbpRow />

          <div className="cab-metrics">
            <CabinetMetric label={appText("Мои маршруты", "Минең маршруттар")} value={String(activeRides.length)} />
            <CabinetMetric label={appText("Свободно", "Буш")} value={String(freeSeats)} />
            <CabinetMetric label={appText("Рейтинг", "Рейтинг")} value={ratingText} />
          </div>

          {stockRidesAvailable && stockStatus === "error" && <div className="act-card">
            <p role="status">{appText("Не удалось проверить доступность настройки кресел.", "Ултырғыстарҙы көйләү мөмкинлеген тикшереп булманы.")}</p>
            <button type="button" className="btn-ghost" onClick={() => {
              setStockCapability(undefined);
              setStockCapabilityAttempt(attempt => attempt + 1);
            }}>{appText("Повторить проверку", "Ҡабат тикшерергә")}</button>
          </div>}
          {activeRides.length === 0 ? (
            <EmptyStateCard
              icon={<IconCar size={30} />}
              title={appText("Твоих маршрутов пока нет", "Һинең маршруттар әлегә юҡ")}
              text={appText("Опубликуй поездку, чтобы пассажиры могли откликнуться.", "Пассажирҙар яуап бирһен өсөн сәфәр баҫтыр.")}
              action={appText("Опубликовать маршрут", "Маршрут баҫтырыу")}
              onAction={() => navigate("/create-ride")}
            />
          ) : (
            activeRides.filter((ride, index) => index < 12 || ride.series_managed).map((r, i) => {
              // RS-02 А: занятое — из серверного seats_booked (правда живых броней).
              const taken = Math.max(0, r.seats_booked ?? (r.seats_total - r.seats_left));
              // Загрузка по участкам: точки маршрута и свободные места по звеньям.
              const stops = (r.waypoints ?? "").split("|").map((s) => s.trim()).filter(Boolean);
              const points = [r.from_city, ...stops, r.to_city];
              const legs = r.seats_by_leg ?? [];
              return (
                <div key={r.id} className="driver-ride">
                  <article className="my-trip-card" style={{ animationDelay: `${Math.min(i, 8) * 40}ms` }}>
                    <div className="my-trip-card__head">
                      <span className="my-trip-card__tile" aria-hidden><IconCar size={24} /></span>
                      <div className="my-trip-card__main">
                        <h3 className="my-trip-card__route">{r.from_city} → {r.to_city}</h3>
                        <span className="my-trip-card__status is-mint">
                          <IconShield size={15} /> {appText("Опубликована", "Баҫтырылды")}
                        </span>
                        <span className="my-trip-card__meta"><IconClock size={16} /> {formatWhen(r.depart_at, ru)}</span>
                        <span className="my-trip-card__meta">
                          <IconProfile size={16} />{" "}
                          {stops.length > 0
                            ? appText(`Всего забронировано мест: ${taken}`, `Бөтәһе бронләнгән урын: ${taken}`)
                            : appText(`${taken} из ${r.seats_total} занято`, `${r.seats_total}-нән ${taken} банд`)} · {priceLabel(r.price, ru)}
                        </span>
                        {/* RS-02 А: загрузка по участкам — «Сибай → Ургаза: занято 3 из 3» (без имён). */}
                        {stops.length > 0 && legs.length === points.length - 1 && (
                          <span className="my-trip-card__meta" style={{ display: "block" }}>
                            {legs.map((free, i) => (
                              <div key={i}>
                                {appText(`${points[i]} → ${points[i + 1]}: занято ${Math.max(0, r.seats_total - free)} из ${r.seats_total}`,
                                         `${points[i]} → ${points[i + 1]}: ${r.seats_total} урындан ${Math.max(0, r.seats_total - free)} билдәле`)}
                              </div>
                            ))}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="my-trip-card__actions">
                      <button type="button" className="my-trip-card__primary" onClick={() => navigate("/boost", { state: { rideId: r.id } })}>
                        {appText("Поднять", "Күтәреү")}
                      </button>
                      <button type="button" className="my-trip-card__tonal" onClick={() => navigate("/create-ride")}>
                        {appText("Новый маршрут", "Яңы маршрут")}
                      </button>
                    </div>
                  </article>
                  {/* Управление рейсом — завершить (пассажирам «оцените») или снять (сломалась
                      машина, заболел, передумал). Раньше человеку с сайта оставалось только не приехать. */}
                  <div className="driver-ride__row">
                    <ReturnRideAction rideId={r.id} controls={returnRide} />
                    <button type="button" className="driver-ride__outlined" onClick={() => finishRide(r.id)} disabled={finishing === r.id}>
                      {finishing === r.id ? appText("Завершаем…", "Тамамлайбыҙ…") : appText("Завершить рейс", "Рейсты тамамлау")}
                    </button>
                    {!r.series_managed && cancelRideButton(r)}
                  </div>
                  <RideCloseBoardingAction ride={r} onClosed={() => {
                    setRides(prev => prev.map(item => item.id === r.id ? { ...item, boarding_closed: true } : item));
                  }} />
                  <RideCloseDetourRequestsAction ride={r} />
                  {user && <RideCodriverAction ride={r} owner={{ userId: user.id, generation }} open={codriverOn} onRoster={updateCodriver} />}
                  <RideSeatReviewAction ride={r} />
                  {stockStatus === "enabled" && decisionOwner && r.direct_booking_policy_v52 === true && (
                    <DriverChildRestraintStock key={`${generation}:${r.id}`} ride={r} owner={decisionOwner}
                      onChanged={(stock, termsVersion) => {
                        ++ridesRequest.current;
                        setRides(prev => prev.map(item => item.id === r.id && (item.terms_version ?? 0) <= termsVersion ? {
                          ...item, child_restraint_stock: stock, terms_version: termsVersion,
                          ...(stock !== null && { child_seat: stock.seats + stock.boosters > 0 }),
                        } : item));
                        setPassengersReload(value => value + 1);
                      }} />
                  )}
                  {!r.series_managed && rescheduleAction(r)}
                  {user && <RideDepartureAction key={JSON.stringify([generation, user.id, r.id])} ride={r} owner={{ userId: user.id, generation }} onRecorded={() => {
                    setRides(prev => prev.map(item => item.id === r.id ? { ...item, has_departed: true } : item));
                    setPassengersReload(value => value + 1);
                  }} />}
                  {r.series_managed ? (
                    <RideSeriesReview ride={r} owner={decisionOwner}>
                      {(selected, close) => (
                        <>
                          <div className="driver-ride__row">{cancelRideButton(selected, close)}</div>
                          {rescheduleAction(selected, close)}
                          {editRideActions(selected, close)}
                        </>
                      )}
                    </RideSeriesReview>
                  ) : editRideActions(r)}
                  <div className="driver-ride__row">
                    <button type="button" className="driver-ride__ghost" onClick={() => void shareRide(r.id)}>
                      <IconShare size={18} /> {appText("Поделиться", "Бүлешеү")}
                    </button>
                  </div>
                  {/* Поездка висит без броней — сервер знает почему: нет фото, не пройдена
                      проверка, цена выше средней. Подсказка, а не упрёк: всё хорошо — блока нет. */}
                  {r.seats_left === r.seats_total && <RideTipsRow rideId={r.id} />}
                </div>
              );
            })
          )}

          {decisionRecovery}

          {/* Брони, которые ждут ответа. Пока водитель молчит, человек сидит и не знает,
              поедет он или нет — это самое срочное, что есть в кабинете. */}
          {pending.length > 0 && (
            <>
              <SectionHeader
                title={appText("Ждут твоего ответа", "Яуабыңды көтәләр")}
                subtitle={appText("Подтверди — и пассажир увидит телефон и место встречи", "Раҫла — пассажир телефонды һәм осрашыу урынын күрер")}
              />
              {pending.map((b) => (
                <div key={b.booking_id} className="act-card">
                  <div className="act-card__title">
                    <IconRides size={18} /> {b.route}
                  </div>
                  <BookingTraveler name={b.traveler_name} bookedBy={b.passenger_name} deadline={b.travelerNameDeadline} />
                  {(!b.traveler_name || b.passenger_rating != null) && <p className="act-card__text" style={{ margin: "6px 0 10px" }}>
                    {!b.traveler_name && (b.passenger_name || appText("Пассажир", "Юлаусы"))}
                    {b.passenger_rating != null && `${b.traveler_name ? "" : " · "}★ ${b.passenger_rating.toFixed(1)}`}
                  </p>}
                  {/* Просьба о переднем месте — до решения: водитель знает, кого куда посадит. */}
                   <BookingSegmentNote pickupStop={b.pickup_stop} dropoffStop={b.dropoff_stop} rideHasStops={b.ride_has_stops}
                     from={b.from_city} to={b.to_city} pausedMeetingPoints={b.paused_points} />
                  <BookingCompositionSummary seats={b.seats ?? 0} travelerCount={b.traveler_count} baggageSeats={b.baggage_seats} />
                  <BookingChildRestraintSummary mode={b.child_restraint_mode} status={b.status}
                    request={b.child_restraint_request} confirmed={b.child_restraint_confirmed} />
                  {b.manual_request_expires_at && (
                    <p className="act-card__text">
                      {appText("Подтверди до", "Раҫлау ваҡыты")} {formatWhen(b.manual_request_expires_at, ru)}
                    </p>
                  )}
                  {b.large_baggage && <p className="act-card__text">{appText("Крупный багаж", "Ҙур багаж")}</p>}
                  {b.baggage_surcharge_requested === true && <BaggageFareAgreement
                    key={JSON.stringify([decisionOwner?.generation, b.booking_id, passengersReload])} bookingId={b.booking_id}
                    owner={decisionOwner} role="driver" phase="pending"
                    blocked={Boolean(b.paused_points?.length) || decisions.busy ||
                      decisions.pending.some(decision => decision.bookingId === b.booking_id)}
                    onConfirmCapacity={version => decisions.answer(b.booking_id, "confirm_baggage_surcharge", version)} />}
                  {b.route_detour && <p className="act-card__text">{appText("Нужен заезд с маршрута", "Юлдан ситкә инеү кәрәк")}</p>}
                  {b.boarding_assistance && (
                    <p className="act-card__text">{appText("Нужна помощь при посадке", "Ултырырға ярҙам кәрәк")}</p>
                  )}
                  {/* RS-03 А: точное место есть — до подтверждения виден только этот факт. */}
                  {b.paused_points?.map(kind => <SeasonalDetourNotice key={kind} kind={kind} />)}
                  {b.meeting_point_set && !b.paused_points?.length && (
                    <p className="act-card__text" style={{ margin: "0 0 10px" }}>
                      <span className="badge badge--mint">
                        {appText("Место указано — откроется после подтверждения", "Урын күрһәтелгән — раҫлағандан һуң асыла")}
                      </span>
                    </p>
                  )}
                  {b.front_seat && (
                    <p className="act-card__text" style={{ margin: "0 0 10px" }}>
                      <span className="badge badge--mint">
                        {appText("Просит переднее место", "Алғы урынды һорай")}
                      </span>
                    </p>
                  )}
                  <div className="act-card__actions">
                    {b.baggage_surcharge_requested !== true && !b.paused_points?.length && (
                      b.child_restraint_mode === "driver" ? (
                      <button type="button" className="btn-primary"
                        disabled={decisions.busy || decisions.pending.some(decision => decision.bookingId === b.booking_id) ||
                          !validChildRestraintCount(b.child_restraint_request) ||
                          b.child_restraint_request.seats + b.child_restraint_request.boosters <= 0 ||
                          b.child_restraint_terms_version == null || !Number.isSafeInteger(b.child_restraint_terms_version) ||
                          b.child_restraint_terms_version < 0}
                        onClick={() => {
                          if (b.child_restraint_terms_version == null) return;
                          void decisions.answer(b.booking_id, "confirm_child_restraint", {
                            termsVersion: b.child_restraint_terms_version, boardingAssistance: b.boarding_assistance === true,
                          });
                        }}>
                        {b.boarding_assistance
                          ? appText("Кресло/бустер есть, помогу при посадке", "Ултырғыс йәки бустер бар, ултырырға ярҙам итермен")
                          : appText("Кресло/бустер есть, подтверждаю", "Ултырғыс йәки бустер бар, раҫлайым")}
                      </button>
                    ) : <button type="button" className="btn-primary"
                      disabled={decisions.busy || decisions.pending.some(decision => decision.bookingId === b.booking_id)}
                      onClick={() => void decisions.answer(b.booking_id, b.boarding_assistance ? "confirm_assisted" : "confirm")}>
                      {b.boarding_assistance
                        ? appText("Подтвердить и помочь", "Раҫлау һәм ярҙам итеү")
                        : appText("Подтвердить", "Раҫлау")}
                    </button>)}
                    {/* Сперва «Отклонить бронь?» — одним касанием отказ больше не уходит (приёмка 18.10, п.6). */}
                    <DeclineBookingButton
                      passengerName={b.passenger_name}
                      disabled={decisions.busy || decisions.pending.some(decision => decision.bookingId === b.booking_id)}
                      onDecline={() => void decisions.answer(b.booking_id, "decline")}
                    />
                  </div>
                </div>
              ))}
            </>
          )}
          {finishNote && <p className="taxi-note">{finishNote}</p>}

          {/* Кто едет со мной: «Открыть поездку» (экран поездки водителя), неявка; оценка — после рейса. */}
          <DriverPassengers onOpenTrip={(bookingId) => navigate(`/trip/${bookingId}`)} reloadKey={passengersReload} />

          {/* ⭐ Приоритет: кому заказ падает первым и за что. Показываем целиком —
              скрытый приоритет человек читает как «заказы раздают по блату». Это про заказы
              такси: такси выключено — блока нет (Android: PrioritySection только при taxiOn). */}
          {taxiOn && <PriorityCard />}

          <SectionHeader title={appText("Архив", "Архив")} subtitle={appText("Что уже проехал", "Нимә үтелгән")} />
          <div className="cab-metrics">
            <CabinetMetric label={appText("Рейсов сделано", "Рейс эшләнде")} value={String(doneRides.length)} />
            <CabinetMetric label={appText("Пассажиров отвезено", "Пассажир йөрөтөлдө")} value={String(passengersServed)} />
          </div>
          {archive.length === 0 ? (
            <EmptyStateCard
              icon={<IconCheck size={30} />}
              title={appText("Архив пока пуст", "Архив әлегә буш")}
              text={appText("Завершённые и отменённые рейсы будут здесь.", "Тамамланған һәм кире ҡағылған рейстар бында булыр.")}
            />
          ) : (
            <div className="archive-list">
              {archive.slice(0, 12).map((r) => (
                <div key={r.id}>
                  <ArchiveRideRow
                    from={r.from_city}
                    to={r.to_city}
                    when={formatWhen(r.depart_at, ru)}
                    status={r.status ?? "done"}
                    price={r.price}
                  />
                  <div className="driver-ride__row">
                    <ReturnRideAction rideId={r.id} controls={returnRide} />
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Регулярные маршруты */}
          <ScheduleSection schedules={schedules} onChange={setSchedules} wd={ru ? WD_RU : WD_BA} />

          <SettingsGroup>
            <SettingsNavRow
              icon={<IconTrend size={24} />}
              title={appText("Мой заработок", "Минең табыш")}
              subtitle={appText("Заработок по неделям, месяцам и дням", "Аҙна, ай һәм көн буйынса табыш")}
              onClick={() => navigate("/earnings")}
            />
            {taxiOn && (
              <SettingsNavRow
                icon={<IconReceipt size={24} />}
                title={appText("Мои поездки такси", "Такси сәфәрҙәрем")}
                subtitle={appText("Цена, комиссия и сколько осталось тебе", "Хаҡ, комиссия һәм һиңә күпме ҡалды")}
                onClick={() => navigate("/taxi-rides")}
              />
            )}
            <SettingsNavRow
              icon={<IconWallet size={24} />}
              title={appText("Кошелёк", "Янсыҡ")}
              subtitle={appText("Баланс и история операций", "Баланс һәм операциялар тарихы")}
              onClick={() => navigate("/wallet")}
            />
          </SettingsGroup>

          <SettingsGroup>
            <SettingsNavRow
              icon={<IconRequest size={24} />}
              title={appText("Заявки пассажиров", "Пассажир заявкалары")}
              subtitle={appText("Откликнуться и предложить поездку", "Яуап биреп сәфәр тәҡдим итеү")}
              onClick={() => navigate("/requests-feed")}
            />
            <SettingsNavRow
              icon={<IconRequest size={24} />}
              title={appText("Мои отклики", "Минең яуаптарым")}
              subtitle={appText("Торг о цене: принять встречную или предложить свою", "Хаҡ буйынса һатыулашыу: ҡаршы хаҡты ҡабул итеү йәки үҙеңдекен тәҡдим итеү")}
              onClick={() => navigate("/my-responses")}
            />
            <SettingsNavRow
              icon={<IconRides size={24} />}
              title={appText("Создать поездку", "Сәфәр булдырыу")}
              subtitle={appText("Маршрут, места, цена и время", "Маршрут, урын, хаҡ һәм ваҡыт")}
              onClick={() => navigate("/create-ride")}
            />
            <SettingsNavRow
              icon={<IconIdCard size={24} />}
              title={appText("Проверка водителя", "Йөрөтөүсене тикшереү")}
              subtitle={appText("Права, машина, фото и госномер", "Права, машина, фото һәм номер")}
              onClick={() => navigate("/verify-driver")}
            />
            <SettingsNavRow
              icon={<IconShield size={24} />}
              title={appText("Документы и сроки", "Документтар һәм ваҡыттар")}
              subtitle={appText("ОСАГО, разрешение, техосмотр — продлить без новой заявки", "ОСАГО, рөхсәт, техник ҡарау — яңы заявкаһыҙ оҙайтыу")}
              onClick={() => navigate("/taxi-docs")}
            />
            {taxiOn && (
              <SettingsNavRow
                icon={<IconCheck size={24} />}
                title={appText("Готовность к работе", "Эшкә әҙерлек")}
                subtitle={appText("Отметить перед выходом на линию: самочувствие, машина", "Линияға сығыр алдынан билдәләү: һаулыҡ, машина")}
                onClick={() => navigate("/pretrip")}
              />
            )}
            <SettingsNavRow
              icon={<IconRocket size={24} />}
              title={appText("Поднять маршрут", "Маршрутты күтәреү")}
              subtitle={appText("Показать выше в списке поездок", "Сәфәрҙәр исемлегендә өҫтәрәк күрһәтеү")}
              onClick={() => navigate("/boost")}
            />
          </SettingsGroup>

          {/* Есть только в вебе: линия такси, заявка таксиста, классы машины. Той же группой,
              чтобы дороги не пропали при выравнивании с приложением. */}
          <SettingsGroup>
            {taxiOn && (
              <SettingsNavRow
                icon={<IconCar size={24} />}
                title={appText("Я на линии (такси)", "Мин линияла (такси)")}
                subtitle={appText("Принимать быстрые заказы", "Тиҙ заказдар ҡабул итеү")}
                onClick={() => navigate("/taxi-drive")}
              />
            )}
            <SettingsNavRow
              icon={<IconRides size={24} />}
              title={appText("Стать таксистом Юлдаша", "Юлдаш таксисы булыу")}
              subtitle={appText("Заявка по 580-ФЗ: разрешение и документы", "580-ФЗ буйынса заявка: рөхсәт һәм документтар")}
              onClick={() => navigate("/taxi-onboarding")}
            />
            {taxiOn && (
              <SettingsNavRow
                icon={<IconCar size={24} />}
                title={appText("Что я вожу", "Нимә йөрөтәм")}
                subtitle={appText("Класс машины и опции салона", "Машина класы һәм салон опциялары")}
                onClick={() => navigate("/taxi-classes")}
              />
            )}
          </SettingsGroup>
        </div>
      )}
    </>
  );
}

// ----------------------------- Регулярные маршруты -----------------------------
function ScheduleSection({
  schedules,
  onChange,
  wd,
}: {
  schedules: DriverSchedule[];
  onChange: (s: DriverSchedule[]) => void;
  wd: string[];
}) {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [days, setDays] = useState<Set<number>>(new Set());
  const [time, setTime] = useState("08:00");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canAdd = from.trim() && to.trim() && days.size > 0 && time && !busy;

  async function add() {
    if (!canAdd) return;
    setBusy(true);
    setError(null);
    try {
      const row = await createSchedule({
        from_city: from.trim(),
        to_city: to.trim(),
        weekdays: [...days].sort((a, b) => a - b).join(","),
        time,
      });
      onChange([row, ...schedules]);
      setFrom("");
      setTo("");
      setDays(new Set());
      setTime("08:00");
      setOpen(false);
    } catch (e) {
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось сохранить.", "Һаҡларға булманы.") // DRAFT
      );
    } finally {
      setBusy(false);
    }
  }

  async function remove(id: number) {
    const prev = schedules;
    onChange(schedules.filter((s) => s.id !== id)); // оптимистично
    try {
      await deleteSchedule(id);
    } catch {
      onChange(prev); // откат
    }
  }

  function daysLabel(csv: string): string {
    return csv
      .split(",")
      .map((d) => wd[parseInt(d, 10)] ?? "")
      .filter(Boolean)
      .join(" ");
  }

  return (
    <>
      <SectionHeader
        title={appText("Регулярные маршруты", "Даими маршруттар")}
        subtitle={appText("Ездишь по расписанию — пассажиры подпишутся заранее", "Расписание буйынса йөрөһәң — пассажирҙар алдан яҙылыр")}
      />

      {schedules.length > 0 && (
        <div className="list">
          {schedules.map((s) => (
            <div key={s.id} className="list-row">
              <div className="list-row__main">
                <div className="repeat-route">
                  <span>{s.from_city}</span>
                  <span className="repeat-route__arrow"><IconArrow size={18} /></span>
                  <span>{s.to_city}</span>
                </div>
                <div className="list-row__sub">
                  {daysLabel(s.weekdays)} · {s.time}
                </div>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={() => remove(s.id)}
                aria-label={appText("Удалить маршрут", "Маршрутты бетереү")}
              >
                <IconTrash size={20} />
              </button>
            </div>
          ))}
        </div>
      )}

      {!open ? (
        <button type="button" className="btn-soft" style={{ marginTop: 12 }} onClick={() => setOpen(true)}>
          <IconCalendar size={18} /> {appText("Добавить регулярный маршрут", "Даими маршрут өҫтәү")}
        </button>
      ) : (
        <div className="more-body" style={{ marginTop: 12 }}>
          <div className="field-row">
            <label className="field" style={{ flex: 1 }}>
              <span className="field__label">{appText("Откуда", "Ҡайҙан")}</span>
              <input className="field__input" value={from} onChange={(e) => setFrom(e.target.value)} autoComplete="off" />
            </label>
            <label className="field" style={{ flex: 1 }}>
              <span className="field__label">{appText("Куда", "Ҡайҙа")}</span>
              <input className="field__input" value={to} onChange={(e) => setTo(e.target.value)} autoComplete="off" />
            </label>
          </div>

          <span className="field__label" style={{ marginTop: 10 }}>{appText("Дни недели", "Аҙна көндәре")}</span>
          <div className="weekday-row">
            {[1, 2, 3, 4, 5, 6, 7].map((d) => (
              <button
                key={d}
                type="button"
                className={"weekday-chip" + (days.has(d) ? " is-active" : "")}
                onClick={() =>
                  setDays((prev) => {
                    const n = new Set(prev);
                    n.has(d) ? n.delete(d) : n.add(d);
                    return n;
                  })
                }
              >
                {wd[d]}
              </button>
            ))}
          </div>

          <label className="field" style={{ marginTop: 10 }}>
            <span className="field__label">{appText("Время выезда", "Сығыу ваҡыты")}</span>
            <input className="field__input" type="time" value={time} onChange={(e) => setTime(e.target.value)} />
          </label>

          {error && <div className="auth__error">{error}</div>}

          <div className="field-row" style={{ marginTop: 12 }}>
            <button type="button" className="btn-ghost" style={{ flex: 1 }} onClick={() => setOpen(false)}>
              {appText("Отмена", "Баш тартыу")}
            </button>
            <button type="button" className="btn-primary" style={{ flex: 1 }} onClick={add} disabled={!canAdd}>
              {busy ? (
                appText("Сохраняем…", "Һаҡлайбыҙ…")
              ) : (
                <>
                  <IconCheck size={18} /> {appText("Добавить", "Өҫтәргә")}
                </>
              )}
            </button>
          </div>
        </div>
      )}
    </>
  );
}

// ----------------------------- Денежные чаевые (по желанию) -----------------------------
/**
 * Водитель оставляет номер СБП — и только тогда пассажир после поездки увидит
 * возможность поблагодарить деньгами. Без номера этой кнопки у пассажира нет
 * вовсе: телефон водителя до его согласия наружу не идёт.
 *
 * Выключить так же просто: пустое поле — и номер стирается.
 */
function TipsSbpRow() {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  const [sbp, setSbp] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await setTipsSbp(sbp.trim());
      setSbp(r.tips_sbp);
      setSaved(true);
      window.setTimeout(() => setSaved(false), 2000);
      if (!r.accepting) setOpen(false);
    } catch (e) {
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось сохранить. Проверь номер.", "Һаҡлап булманы. Номерҙы тикшер.")
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <SettingsGroup>
      <SettingSwitchRow
        icon={<IconWallet size={24} />}
        title={appText("Принимать чаевые", "Сәйлек алыу")}
        subtitle={
          open
            ? appText("Оставь номер СБП — пассажир сможет поблагодарить деньгами.", "СБП номерын ҡалдыр — юлаусы аҡса менән рәхмәт әйтә алыр.")
            : appText("По желанию. Номер увидит только пассажир после поездки.", "Теләк буйынса. Номерҙы тик юлаусы сәфәрҙән һуң күрә.")
        }
        checked={open}
        onChange={setOpen}
      />
      {open && (
        <div className="settings-group__body">
          <label className="field dl-field">
            <span className="field__label">{appText("Номер СБП", "СБП номеры")}</span>
            <input
              className="field__input"
              type="tel"
              autoComplete="tel"
              value={sbp}
              onChange={(e) => setSbp(e.target.value)}
              placeholder="+7"
            />
            <span className="field__hint">
              {appText(
                "Номер увидит только пассажир и только после завершённой поездки. Пустое поле — выключить.",
                "Номерҙы тик юлаусы, тик тамамланған сәфәрҙән һуң күрә. Буш ҡыр — һүндереү."
              )}
            </span>
          </label>
          {error && <div className="auth__error">{error}</div>}
          <button type="button" className="btn-soft" onClick={() => void save()} disabled={busy}>
            {saved ? <IconCheck size={18} /> : null}
            {busy ? appText("Сохраняем…", "Һаҡлайбыҙ…") : appText("Сохранить номер", "Номерҙы һаҡлау")}
          </button>
        </div>
      )}
    </SettingsGroup>
  );
}

// ----------------------------- «Как получить больше заявок» -----------------------------
/**
 * Поездка опубликована, а броней нет. Причина обычно бытовая: нет фото профиля,
 * не пройдена проверка, цена выше средней по маршруту, нет пары слов о поездке.
 *
 * Сервер это считает и отдаёт добрыми словами. Показываем только когда есть что
 * сказать: «всё хорошо» отдельной плашкой не пишем — она быстро перестаёт читаться.
 */
function RideTipsRow({ rideId }: { rideId: number }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const [tips, setTips] = useState<RideTips | null>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const ac = new AbortController();
    fetchRideTips(rideId, ac.signal)
      .then(setTips)
      .catch(() => setTips(null)); // 404 / нет ручки → блока нет
    return () => ac.abort();
  }, [rideId]);

  if (!tips || tips.all_good || tips.tips.length === 0) return null;

  return (
    <div className="ride-tips">
      <button type="button" className="ride-tips__head" onClick={() => setOpen((v) => !v)}>
        {appText(
          `Как получить больше заявок · ${tips.tips.length}`,
          `Күберәк заявка алыу юлы · ${tips.tips.length}`
        )}
      </button>
      {open && (
        <ul className="ride-tips__list">
          {tips.tips.map((t) => (
            <li key={t.code}>{ru ? t.ru : t.ba}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
