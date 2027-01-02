import { CHILD_RESTRAINT_TYPE, CHILD_RESTRAINT_TITLE } from "../utils/childRestraint";
// ================================================================
//  Разбор споров → /admin/incidents (RequireAdmin).
//  GET /admin/incidents?status= + POST /admin/incidents/{id}/resolve.
//  Зеркало Android AdminIncidentsScreen.kt: четыре состояния чипами с подсказкой,
//  карточка с цветной полосой состояния, две версии рядом (кнопка звонка 48),
//  апелляция и решение блоками, «Принять решение» → карточка решения как диалог:
//  «Что решаем», «Кто виноват», пауза в днях, объяснение для обеих сторон.
//
//  Обе версии рядом, телефоны сторон (чтобы позвонить и разобраться
//  по-человечески) и решение с обязательным объяснением: «наказали
//  и не сказали за что» — худшее, что можно сделать с человеком,
//  который вёз соседа.
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { useAuth } from "../auth/AuthProvider";
import { ApiError, API_BASE, getAccountSession, isOwnApiUrl } from "../api/client";
import {
  resolveIncident,
  type AdminIncident,
} from "../api/admin";
import { TAXI_PAYMENT_DISPUTE_TITLE, TAXI_PAYMENT_DISPUTE_TYPE, type DetourContext } from "../api/incidents";
import type { DetourDutyQueue, DetourDutySession } from "../api/detourDuty";
import { SubHeader } from "./ConsentsScreen";
import { AdminSecurePhoto } from "./AdminCarPhotoScreen";
import { RideCardSkeleton, ErrorState, EmptyStateCard } from "../components/States";
import { NearbyChip } from "../components/adminUi";
import { AdminDetourDuty } from "../components/AdminDetourDuty";
import { AdminDetourQueues, loadIncidents, useAdminDetourDuty } from "../components/AdminDetourQueues";
import { detourDutyActive } from "../components/DetourDutyStatus";
import { SettingSwitchRow } from "../components/cabinetUi";
import { IconCheck, IconClock, IconPhone, IconShield, IconUsers, IconWarn } from "../components/Icons";
import { dayMonthClock, formatWhen } from "../utils/format";
import {
  LATE_DISRUPTION_DESCRIPTION,
  LATE_DISRUPTION_RESOLUTIONS,
  LATE_DISRUPTION_TITLE,
  LATE_DISRUPTION_TYPE,
  lateDisruptionAppealSuffix,
  lateDisruptionResolutionLabel,
} from "../utils/lateDisruption";

import { DETOUR_CONFIRMED, DETOUR_TITLE, DETOUR_TYPE, detourOwnerOutcomeLabel, detourResolutionLabel } from "../utils/detourIncident";
import {
  TAXI_BOARDING_NO_TRIP, TAXI_BOARDING_RESOLUTIONS, TAXI_BOARDING_RESTORE, TAXI_BOARDING_TITLE, TAXI_BOARDING_TYPE,
  taxiBoardingResolutionLabel,
} from "../utils/taxiBoardingIncident";
const DETOUR_RESOLUTIONS = [
  { key: DETOUR_CONFIRMED, fault: "respondent", ru: "Подтвердить нарушение", ba: "Ҡағиҙә боҙолоуын раҫларға" },
  { key: "dismissed", fault: "none", ru: "Нарушение не подтвердилось", ba: "Ҡағиҙә боҙолоуы раҫланманы" },
] as const;
const CALL_REVIEW_TYPE = "control_call_review";
const CALL_REVIEW_RESOLUTIONS = [
  { key: "boarded", ru: "Пассажир сел", ba: "Юлсы ултырҙы" },
  { key: "not_boarded", ru: "Пассажир не сел", ba: "Юлсы ултырманы" },
] as const;
const DETOUR_EMERGENCIES: Record<string, [string, string]> = {
  detour_emergency_accident: ["ДТП", "Юл фажиғәһе"],
  detour_emergency_breakdown: ["Поломка", "Ватылыу"],
  detour_emergency_impassable_road: ["Проезд закрыт", "Юл ябыҡ"],
};

function reviewRevision(incident: AdminIncident): number | null {
  if (incident.type === TAXI_BOARDING_TYPE) return incident.taxi_boarding_revision ?? null;
  if (incident.type === CALL_REVIEW_TYPE) return incident.control_call_review_revision ?? null;
  if (incident.type === CHILD_RESTRAINT_TYPE) return incident.child_restraint_revision ?? null;
  return (incident.type === DETOUR_TYPE ? incident.detour_revision : incident.disruption_revision) ?? null;
}

type State = "loading" | "error" | "ready";
/**
 * Вкладки те же, что в приложении. «Апелляции» отдельно не для порядка:
 * человек не согласен с уже принятым решением, и такой спор надо перечитать,
 * а не искать его среди сотни решённых. «Все» — только в вебе.
 */
type Filter = "under_review" | "awaiting_response" | "appealed" | "resolved" | "all";

const FILTERS: Filter[] = ["under_review", "awaiting_response", "appealed", "resolved", "all"];

/** Иконка вкладки по смыслу: щит — разбор, часы — ожидание, сигнал — апелляция, галочка — архив. */
function tabIcon(key: Filter, size: number) {
  if (key === "under_review") return <IconShield size={size} />;
  if (key === "awaiting_response") return <IconClock size={size} />;
  if (key === "appealed") return <IconWarn size={size} />;
  if (key === "resolved") return <IconCheck size={size} />;
  return <IconUsers size={size} />;
}

/** Человеческое название типа спора — тот же перечень, что в приложении (FairnessScreens.kt). */
const TYPE_LABEL: Record<string, [string, string]> = {
  rude: ["Нагрубили", "Ҡупал һөйләште"],
  unsafe: ["Опасная езда", "Хәүефле йөрөтөү"],
  non_payment: ["Не заплатили", "Түләмәнеләр"],
  overcharge: ["Взяли больше договорённого", "Килешкәндән артыҡ алдылар"],
  [CALL_REVIEW_TYPE]: ["Сверка звонка и посадки", "Шылтыратыуҙы һәм ултырыуҙы тикшереү"],
  route_detour: ["Повезли не той дорогой", "Икенсе юлдан алып барҙылар"],
  passenger_no_show: ["Пассажир не вышел", "Юлаусы сыҡманы"],
  driver_no_show: ["Водитель не приехал", "Йөрөтөүсе килмәне"],
  harassment: ["Приставания, угрозы", "Бәйләнеү, янау"],
  rules_violation: ["Нарушение правил", "Ҡағиҙәләрҙе боҙоу"],
  rideshare_overbooking: ["Не хватило места по подтверждённой брони", "Раҫланған бронь буйынса урын етмәне"],
  parcel_damage: ["Посылку повредили", "Бандеролде боҙғандар"],
  parcel_lost: ["Посылка пропала", "Бандероль юғалған"],
  parcel_delay: ["Сильно опоздали", "Бик һуңланылар"],
  recipient_absent: ["Получателя не было", "Алыусы юҡ ине"],
  wrong_contents: ["Внутри не то", "Эсендә башҡа нәмә"],
};

/** Исходы разбора (resolutionOptions): страйк и пауза — наказания. */
const RESOLUTIONS: { key: string; ru: string; ba: string; strike: boolean }[] = [
  { key: "dismissed", ru: "Не подтвердилось", ba: "Раҫланманы", strike: false },
  { key: "mutual_resolved", ru: "Договорились", ba: "Килештеләр", strike: false },
  { key: "warning", ru: "Предупреждение", ba: "Иҫкәртеү", strike: false },
  { key: "strike", ru: "Страйк", ba: "Страйк", strike: true },
  { key: "suspend", ru: "Пауза аккаунта", ba: "Аккаунт паузаһы", strike: true },
];

const PAYMENT_DISPUTE_RESOLUTIONS = [
  { key: "none", ru: "Дать ответ", ba: "Яуап бирергә" },
  { key: "dismissed", ru: "Не подтвердилось", ba: "Раҫланманы" },
];

function canResolvePaymentDispute(incident: AdminIncident) {
  return incident.status === "awaiting_response" || incident.status === "under_review";
}

const FAULTS: { key: string; ru: string; ba: string }[] = [
  { key: "respondent", ru: "Вторая сторона", ba: "Икенсе яҡ" },
  { key: "reporter", ru: "Заявитель", ba: "Ялыусы" },
  { key: "both", ru: "Оба", ba: "Икеһе лә" },
  { key: "none", ru: "Никто", ba: "Бер кем дә" },
  { key: "unclear", ru: "Не ясно", ba: "Асыҡ түгел" },
];

const PUNISHED = new Set(["warning", "strike", "suspend", "ban"]);

/**
 * Фото-доказательство → адрес для <img>. Только свой хост: ссылку в спор
 * кладёт вторая сторона, и подставить туда чужой адрес — способ узнать IP
 * того, кто откроет карточку. Чужой адрес не показываем вовсе.
 */
function evidenceSrc(url: string): string | null {
  if (!url || url.startsWith("//")) return null;
  const target = url.startsWith("/") ? `${API_BASE}${url}` : url;
  return isOwnApiUrl(target) ? target : null;
}

/** Версия одной стороны: кто, кнопка звонка 48, текст (или «Пока без объяснения» жёлтым), фото. */
function SideBlock({ who, phone, text, photos, generation }: {
  who: string; phone: string; text: string; photos: string[]; generation: string;
}) {
  const { appText } = useLang();
  const srcs = photos.map(evidenceSrc).filter((u): u is string => !!u);
  return (
    <div className="inc-side">
      <div className="inc-side__head">
        <strong>{who}</strong>
        {phone && (
          <a className="inc-side__call" href={`tel:${phone}`} aria-label={appText("Позвонить — ", "Шылтыратыу — ") + who}>
            <IconPhone size={20} />
          </a>
        )}
      </div>
      {text ? (
        <p className="inc-side__text">{text}</p>
      ) : (
        <span className="inc-side__wait">
          <IconClock size={16} /> {appText("Пока без объяснения", "Әлегә аңлатмаһыҙ")}
        </span>
      )}
      {srcs.length > 0 && (
        <>
          <span className="inc-side__photos">{appText(`Фото: ${srcs.length}`, `Фотолар: ${srcs.length}`)}</span>
          <div className="doc-photos">
            {srcs.map((u, n) => (
              <AdminSecurePhoto
                key={u}
                url={u}
                alt={appText(`Фото ${n + 1}`, `Фото ${n + 1}`)}
                generation={generation}
                linkClassName="doc-photos__item"
                imageClassName="doc-photo"
                placeholderClassName="adoc-none"
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}

/** ChoiceRow: строка-радио 48, выбранная — мятная с зелёной рамкой и жирной надписью. */
function DetourContextRows({ context }: { context: DetourContext }) {
  const { appText } = useLang();
  const reported = context.driver_reported_emergency && DETOUR_EMERGENCIES[context.driver_reported_emergency];
  const noMark = appText("Нет отметки", "Билдә юҡ");
  const fields = [
    [appText("Заезд", "Өҫтәмә инеү"), context.kind === "pickup"
      ? appText("Для посадки", "Ултырыу өсөн")
      : appText("Для высадки", "Төшөү өсөн")],
    [appText("Версия соглашения", "Килешеү версияһы"), context.proposal_version],
    [appText("Заезд согласован", "Өҫтәмә инеү килешелгән"), dayMonthClock(context.agreed_at) || noMark],
    [appText("Фактический выезд", "Ысынлап юлға сығыу"), dayMonthClock(context.departed_at) || noMark],
    [appText("Посадка отмечена", "Ултырыу билдәләнгән"), dayMonthClock(context.boarded_at) || noMark],
    [appText("Отмена", "Кире алыу"), dayMonthClock(context.cancelled_at) || noMark],
    [appText("Завершение", "Тамамлау"), dayMonthClock(context.completed_at) || noMark],
    [appText("Пассажир подтвердил заезд", "Пассажир өҫтәмә инеүҙе раҫланы"),
      dayMonthClock(context.passenger_confirmed_at) || noMark],
    [appText("Причина со слов водителя", "Йөрөтөүсе һүҙҙәре буйынса сәбәп"),
      reported ? appText(...reported) : noMark],
  ];
  return fields.map(([label, value]) => (
    <div className="info-row" key={label}>
      <span className="info-row__k">{label}</span>
      <span className="info-row__v">{value}</span>
    </div>
  ));
}

function ChoiceRow({ label, selected, onClick }: { label: string; selected: boolean; onClick: () => void }) {
  return (
    <button type="button" role="radio" aria-checked={selected} className={"choice-row" + (selected ? " is-on" : "")} onClick={onClick}>
      <span className="choice-row__dot" aria-hidden />
      {label}
    </button>
  );
}

export default function AdminIncidentsScreen() {
  const { user } = useAuth();
  const owner = getAccountSession();
  if (!owner || owner.userId !== user?.id) return <ErrorState onRetry={() => window.location.reload()} />;
  return <AdminIncidents key={owner.generation} owner={owner} />;
}

function AdminIncidents({ owner }: { owner: DetourDutySession }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();

  const [filter, setFilter] = useState<Filter>("under_review");
  const [state, setState] = useState<State>("loading");
  const [rows, setRows] = useState<AdminIncident[]>([]);
  const duty = useAdminDetourDuty(filter, setRows);
  const dutyQueue = duty.queue;
  const [openFor, setOpenFor] = useState<{ id: number; revision: number | null } | null>(null);
  const [resolution, setResolution] = useState("");
  const [fault, setFault] = useState("respondent");
  const [note, setNote] = useState("");
  const [days, setDays] = useState("3");
  const [shield, setShield] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const busyAction = useRef(false);
  const [err, setErr] = useState("");
  const [staleDecision, setStaleDecision] = useState(false);

  const load = useCallback((f: Filter, queue?: DetourDutyQueue, signal?: AbortSignal) => {
    setState("loading");
    loadIncidents(f, queue, signal)
      .then((list) => {
        if (signal?.aborted) return;
        setRows(list);
        setState("ready");
      })
      .catch((e) => {
        if (signal?.aborted || e?.name === "AbortError") return;
        if (e instanceof ApiError && e.status === 404) {
          setRows([]);
          setState("ready");
        } else setState("error");
      });
  }, []);

  useEffect(() => {
    const ac = new AbortController();
    load(filter, dutyQueue, ac.signal);
    return () => ac.abort();
  }, [load, filter, dutyQueue]);

  function beginAction(id: number): boolean {
    if (busyAction.current) return false;
    busyAction.current = true;
    setBusyId(id);
    return true;
  }

  function endAction() {
    busyAction.current = false;
    setBusyId(null);
  }

  function typeLabel(t: string): string {
    if (t === TAXI_PAYMENT_DISPUTE_TYPE) return appText(...TAXI_PAYMENT_DISPUTE_TITLE);
    if (t === TAXI_BOARDING_TYPE) return appText(...TAXI_BOARDING_TITLE);
    if (t === CHILD_RESTRAINT_TYPE) return appText(...CHILD_RESTRAINT_TITLE);
    if (t === DETOUR_TYPE) return appText(...DETOUR_TITLE);
    const l = TYPE_LABEL[t];
    return l ? appText(l[0], l[1]) : appText("Спор", "Бәхәс");
  }

  function tabLabel(k: Filter): string {
    if (k === "under_review") return appText("На разборе", "Ҡарала");
    if (k === "awaiting_response") return appText("Ждут ответа", "Яуап көтә");
    if (k === "appealed") return appText("Апелляции", "Ялыуҙар");
    if (k === "resolved") return appText("Решённые", "Хәл ителгән");
    return appText("Все", "Барыһы");
  }

  /** Одна строка про то, что вообще лежит в этой вкладке — чтобы не гадать спросонья. */
  function tabHint(k: Filter): string {
    if (k === "under_review") return appText("Споры, по которым нужно принять решение.", "Ҡарар ҡабул итәһе бәхәстәр.");
    if (k === "awaiting_response") return appText("Ждём объяснения второй стороны.", "Икенсе яҡтың аңлатмаһын көтәбеҙ.");
    if (k === "appealed") return appText("Человек не согласен с решением — перечитай.", "Кеше ҡарар менән килешмәй — ҡабат уҡы.");
    if (k === "resolved") return appText("Архив: решения, которые уже приняты.", "Архив: ҡабул ителгән ҡарарҙар.");
    return appText("Все споры подряд, без фильтра.", "Бөтә бәхәстәр ҙә, фильтрһыҙ.");
  }

  function resolutionLabel(key: string): string {
    const r = RESOLUTIONS.find((x) => x.key === key) ?? CALL_REVIEW_RESOLUTIONS.find((x) => x.key === key);
    if (r) return appText(r.ru, r.ba);
    if (key === "ban") return appText("Блокировка", "Блоклау");
    return appText("Решение принято", "Ҡарар ҡабул ителде");
  }

  /** Тон карточки: живая апелляция и тяжёлое — красное, ждущее разбора — жёлтое, закрытое — мятное. */
  function tone(i: AdminIncident): { cls: string; icon: JSX.Element; word: string } {
    if (i.status === "appealed" || i.appeal_status === "requested")
      return { cls: "is-danger", icon: <IconWarn size={20} />, word: appText("Апелляция", "Ялыу") };
    if (i.status === "resolved" || i.status === "closed") return { cls: "is-ok", icon: <IconCheck size={20} />, word: "" };
    if (i.severe) return { cls: "is-danger", icon: <IconWarn size={20} />, word: appText("Срочно", "Ашығыс") };
    return { cls: "is-warn", icon: <IconShield size={20} />, word: "" };
  }

  function openResolve(i: AdminIncident) {
    const paymentDispute = i.type === TAXI_PAYMENT_DISPUTE_TYPE;
    setOpenFor({ id: i.id, revision: reviewRevision(i) });
    setStaleDecision(false);
    setResolution(paymentDispute ? "none" : "");
    setFault(paymentDispute ? "none" : "respondent");
    setNote("");
    setDays("3");
    setShield(false);
    setErr("");
  }

  async function decide(i: AdminIncident) {
    const detour = i.type === DETOUR_TYPE;
    const callReview = i.type === CALL_REVIEW_TYPE;
    const taxiBoarding = i.type === TAXI_BOARDING_TYPE;
    const paymentDispute = i.type === TAXI_PAYMENT_DISPUTE_TYPE;
    const childRestraint = i.type === CHILD_RESTRAINT_TYPE;
    const reviewed = detour || i.type === LATE_DISRUPTION_TYPE;
    const noteText = note.trim();
    const revision = openFor?.revision;
    if (busyId !== null || openFor?.id !== i.id || !noteText) return;
    const reviewChoice = detour ? detourChoice : lateDisruptionChoice;
    const versionedDecision = callReview || taxiBoarding;
    const decision = paymentDispute
      ? canResolvePaymentDispute(i) && PAYMENT_DISPUTE_RESOLUTIONS.some((choice) => choice.key === resolution) && {
        resolution, fault: "none", note: noteText,
      }
      : taxiBoarding
      ? i.status === "under_review" && taxiBoardingChoice && revision != null && !staleDecision &&
        revision === reviewRevision(i) && (i.taxi_boarding_motion_detected === false || taxiBoardingChoice.key !== TAXI_BOARDING_RESTORE) && {
          resolution: taxiBoardingChoice.key, fault: "none", note: noteText, expected_boarding_revision: revision,
        }
      : callReview
      ? i.status === "under_review" && callReviewChoice && revision != null && !staleDecision && revision === reviewRevision(i) && {
          resolution: callReviewChoice.key, fault: "none", note: noteText,
          expected_control_call_review_revision: revision,
        }
      : reviewed
      ? reviewChoice && revision != null && !staleDecision && revision === reviewRevision(i) && {
          resolution: reviewChoice.key,
          fault: reviewChoice.fault,
          note: noteText,
          ...(detour ? { expected_detour_revision: revision } : { expected_disruption_revision: revision }),
        }
      : childRestraint ? revision != null && !staleDecision && revision === reviewRevision(i) &&
        ["dismissed", "warning", "strike"].includes(resolution) && {
          resolution, fault: resolution === "dismissed" ? "none" : "respondent", note: noteText,
          expected_child_restraint_revision: revision,
        } : chosen && !conflict && {
          resolution,
          fault,
          note: noteText,
          strike: chosen.strike,
          suspend_days: resolution === "suspend" ? Math.max(1, Number(days) || 3) : null,
          shield,
        };
    if (!decision || !beginAction(i.id)) return;
    setErr("");
    try {
      const result = await resolveIncident(i.id, decision);
      if (versionedDecision && (result?.id !== i.id || result.status !== "resolved" || result.resolution !== decision.resolution)) {
        setStaleDecision(true);
        return;
      }
      setOpenFor(null);
      setNote("");
      setShield(false);
      if (versionedDecision) {
        // The response has the decision fields. The list row also has the admin-only party details.
        setRows(rows => rows.flatMap(row => {
          if (row.id !== i.id) return [row];
          if (filter !== "all") return [];
          return [{ ...row, status: result.status, resolution: result.resolution, resolution_note: result.resolution_note,
            fault: result.fault, updated_at: result.updated_at, resolved_at: result.resolved_at }];
        }));
      } else load(filter, dutyQueue);
    } catch (e) {
      const status = e instanceof ApiError ? e.status : 0;
      if (((reviewed || versionedDecision || childRestraint) && status === 409) || (versionedDecision && (status === 0 || status >= 500))) {
        setStaleDecision(true);
      }
      setErr(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось сохранить решение. Проверь сеть.", "Ҡарарҙы һаҡлап булманы. Селтәрҙе тикшер.")
      );
    } finally {
      endAction();
    }
  }

  const chosen = RESOLUTIONS.find((r) => r.key === resolution);
  const lateDisruptionChoice = LATE_DISRUPTION_RESOLUTIONS.find((r) => r.key === resolution);
  const detourChoice = DETOUR_RESOLUTIONS.find((r) => r.key === resolution);
  const callReviewChoice = CALL_REVIEW_RESOLUTIONS.find((r) => r.key === resolution);
  const taxiBoardingChoice = TAXI_BOARDING_RESOLUTIONS.find((r) => r.key === resolution);
  // Сервер отвергнет «виноват заявитель» вместе с наказанием — предупреждаем ДО отправки.
  const conflict = fault === "reporter" && !!chosen && ["warning", "strike", "suspend"].includes(chosen.key);

  return (
    <>
      <SubHeader title={appText("Разбор споров", "Бәхәстәрҙе ҡарау")} onBack={() => navigate(-1)} />
      <div className="alist">
        {/* Четыре состояния спора — одной строкой, а не сеткой 2×2: взгляд идёт слева направо. */}
        <div className="afilter-row" role="group" aria-label={appText("Состояние спора", "Бәхәс хәле")}>
          {FILTERS.map((k) => (
            <NearbyChip key={k} icon={tabIcon(k, 15)} label={tabLabel(k)} active={!dutyQueue && filter === k}
              disabled={busyId !== null} onClick={() => {
                duty.select(undefined);
                setFilter(k);
              }} />
          ))}
        </div>
        <AdminDetourQueues queue={dutyQueue} busy={busyId !== null} select={duty.select} />
        {!dutyQueue && (
          <p key={filter} className="inc-hint">
            {tabIcon(filter, 16)} {tabHint(filter)}
          </p>
        )}
        {duty.status && <p className="inc-hint" role="status">{duty.status}</p>}

        {state === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {state === "error" && <ErrorState onRetry={() => load(filter, dutyQueue)} />}
        {state === "ready" && rows.length === 0 && (
          <EmptyStateCard
            icon={<IconUsers size={36} />}
            title={appText("Здесь пусто", "Бында буш")}
            text={dutyQueue
              ? appText("В этой очереди пока нет разборов заездов.", "Был сиратта өҫтәмә инеүҙәр буйынса тикшереүҙәр әлегә юҡ.")
              : appText("Споров в этом состоянии сейчас нет.", "Был хәлдәге бәхәстәр әлегә юҡ.")}
          />
        )}

        {state === "ready" &&
          rows.map((i, idx) => {
            const t = tone(i);
            const liveAppeal = i.status === "appealed" || i.appeal_status === "requested";
            const punished = PUNISHED.has(i.resolution) || i.resolution === DETOUR_CONFIRMED;
            const disruption = i.type === LATE_DISRUPTION_TYPE;
            const detour = i.type === DETOUR_TYPE;
            const callReview = i.type === CALL_REVIEW_TYPE;
            const taxiBoarding = i.type === TAXI_BOARDING_TYPE;
            const paymentDispute = i.type === TAXI_PAYMENT_DISPUTE_TYPE;
            const childRestraint = i.type === CHILD_RESTRAINT_TYPE;
            const reviewed = disruption || detour;
            const canResolve = paymentDispute ? canResolvePaymentDispute(i)
              : callReview || taxiBoarding ? i.status === "under_review" : detour
              ? i.status === "under_review" || i.status === "appealed"
              : i.status !== "closed" && !((disruption || childRestraint) && i.status === "resolved");
            const needsRevision = reviewed || callReview || taxiBoarding || childRestraint;
            const requiresReload = staleDecision || (needsRevision && (openFor?.revision == null || openFor.revision !== reviewRevision(i)));
            const reviewChoice = detour ? detourChoice : lateDisruptionChoice;
            const choices = paymentDispute ? PAYMENT_DISPUTE_RESOLUTIONS : taxiBoarding
              ? TAXI_BOARDING_RESOLUTIONS.filter(row => i.taxi_boarding_motion_detected === false || row.key !== TAXI_BOARDING_RESTORE)
              : callReview ? CALL_REVIEW_RESOLUTIONS : detour ? DETOUR_RESOLUTIONS : disruption ? LATE_DISRUPTION_RESOLUTIONS
              : childRestraint ? RESOLUTIONS.filter(row => ["dismissed", "warning", "strike"].includes(row.key)) : RESOLUTIONS;
            const canSave = busyId === null && !!note.trim() &&
              (paymentDispute ? canResolve && choices.some(row => row.key === resolution)
                : taxiBoarding ? !!taxiBoardingChoice && choices.some(row => row.key === resolution) && !requiresReload
                : callReview ? !!callReviewChoice && !requiresReload : reviewed ? !!reviewChoice && !requiresReload : childRestraint
                ? !requiresReload && ["dismissed", "warning", "strike"].includes(resolution) : !!chosen && !conflict);
            const showSanctions = !reviewed && !callReview && !taxiBoarding && !childRestraint && !paymentDispute;
            const cancelledAt = disruption ? dayMonthClock(i.disruption_at) : "";
            const plannedPickup = disruption ? dayMonthClock(i.disruption_pickup_at) : "";
            const respondent = (disruption ? appText("Водитель: ", "Йөрөтөүсе: ") : appText("Вторая сторона: ", "Икенсе яҡ: ")) + i.respondent_name;
            return (
              <article key={i.id} className="inc-card" style={{ animationDelay: `calc(var(--cascade-in) * ${Math.min(idx, 6)})` }}>
                {/* Полоса состояния: суть спора и его вес видно раньше, чем прочитал текст. */}
                <div className={"inc-card__strip " + t.cls}>
                  {t.icon}
                  <strong>{disruption ? appText(...LATE_DISRUPTION_TITLE) : typeLabel(i.type)}</strong>
                  {t.word && <small>{t.word}</small>}
                </div>
                <div className="inc-card__body">
                  <span className="acard__sub">
                    #{i.id} · {i.booking_route || appText("Без маршрута", "Маршрутһыҙ")} · {formatWhen(i.created_at, ru)}
                  </span>
                  {taxiBoarding && i.taxi_boarding_motion_detected === true && (
                    <p>{appText("После посадки обнаружено движение", "Ултырғандан һуң хәрәкәт теркәлгән")}</p>
                  )}

                  {cancelledAt && (
                    <div className="info-row">
                      <span className="info-row__k">{appText("Отмена", "Кире алыу")}</span>
                      <span className="info-row__v">{cancelledAt}</span>
                    </div>
                  )}
                  {plannedPickup && (
                    <div className="info-row">
                      <span className="info-row__k">{appText("Посадка по плану", "План буйынса ултырыу")}</span>
                      <span className="info-row__v">{plannedPickup}</span>
                    </div>
                  )}

                  {detour && i.detour_context && <DetourContextRows context={i.detour_context} />}
                  {detour && i.detour_owner_answer && <div className="info-row">
                    <span className="info-row__k">{appText("Ответ заказчика", "Заказ биреүсенең яуабы")}</span>
                    <span className="info-row__v">
                      {detourOwnerOutcomeLabel(i.detour_owner_answer.outcome, appText)}
                      {dayMonthClock(i.detour_owner_answer.responded_at) && <> · {dayMonthClock(i.detour_owner_answer.responded_at)}</>}
                    </span>
                  </div>}
                  {detour && i.detour_followup && i.detour_followup_admin && detourDutyActive(i.status) && (
                    <AdminDetourDuty incident={i} owner={owner} draft={duty.drafts[i.id]} busy={busyId !== null}
                      onDraftChange={(draft) => duty.setDraft(i.id, draft)}
                      begin={() => beginAction(i.id)} end={endAction} onSaved={duty.saved} onVerified={duty.verified} />
                  )}
                  {disruption ? (
                    <SideBlock
                      who={appText("Зафиксировано Юлдашем", "Юлдаш теркәгән")}
                      phone=""
                      text={i.description || appText(...LATE_DISRUPTION_DESCRIPTION)}
                      photos={i.evidence_urls} generation={owner.generation}
                    />
                  ) : (
                    <SideBlock who={appText("Заявитель: ", "Ялыусы: ") + i.reporter_name} phone={i.reporter_phone} text={i.description} photos={i.evidence_urls} generation={owner.generation} />
                  )}
                  <SideBlock who={respondent} phone={i.respondent_phone} text={i.respondent_statement} photos={i.respondent_evidence_urls} generation={owner.generation} />

                  {i.appeal_text && (
                    /* Красная только ЖИВАЯ апелляция. Разобранная — обычный блок истории. */
                    <div className={"inc-appeal" + (liveAppeal ? " is-live" : "")}>
                      <small>
                        {appText("Апелляция", "Ялыу")}
                        {reviewed
                          ? lateDisruptionAppealSuffix(i.appeal_status, appText)
                          : i.appeal_status === "accepted" ? appText(" · принята", " · ҡабул ителгән") : i.appeal_status === "rejected" ? appText(" · отклонена", " · кире ҡағылған") : ""}
                      </small>
                      <p>{i.appeal_text}</p>
                    </div>
                  )}

                  {i.resolution && (
                    /* Спор закрыт — карточка спокойная, но само НАКАЗАНИЕ не должно выглядеть как «всё хорошо». */
                    <div className={"inc-resolution" + (punished ? " is-punished" : "")}>
                      <small>
                        {punished ? <IconWarn size={16} /> : <IconCheck size={16} />}{" "}
                        {disruption ? lateDisruptionResolutionLabel(i.resolution, appText)
                          : detour ? detourResolutionLabel(i.resolution, appText)
                          : taxiBoarding ? taxiBoardingResolutionLabel(i.resolution, appText) : resolutionLabel(i.resolution)}
                      </small>
                      {i.resolution_note && <p>{i.resolution_note}</p>}
                    </div>
                  )}

                  {canResolve && openFor?.id !== i.id && (
                    <button
                      type="button"
                      className={i.status === "resolved" ? "btn-soft" : "btn-primary inc-card__act"}
                      onClick={() => openResolve(i)}
                      disabled={busyId !== null}
                    >
                      <IconCheck size={20} />{" "}
                      {i.status === "resolved" ? appText("Пересмотреть решение", "Ҡарарҙы ҡабат ҡарау") : appText("Принять решение", "Ҡарар ҡабул итеү")}
                    </button>
                  )}

                  {canResolve && openFor?.id === i.id && (
                    /* ResolveIncidentDialog — в вебе карточкой под спором, содержимое то же. */
                    <div className="inc-resolve">
                      <h3>{appText(`Решение по спору #${i.id}`, `#${i.id} бәхәс буйынса ҡарар`)}</h3>
                      {/* Кто есть кто — иначе «Вторая сторона» ниже это просто слово без лица. */}
                      <div className="inc-resolve__who">
                        {!disruption && <span>{appText("Заявитель: ", "Ялыусы: ") + i.reporter_name}</span>}
                        <span>{respondent}</span>
                      </div>
                      <strong className="inc-resolve__label">{appText("Что решаем", "Нимә хәл итәбеҙ")}</strong>
                      <div className="inc-resolve__choices" role="radiogroup" aria-label={appText("Что решаем", "Нимә хәл итәбеҙ")}>
                        {choices.map((r) => (
                          <ChoiceRow key={r.key} label={appText(r.ru, r.ba)} selected={resolution === r.key} onClick={() => setResolution(r.key)} />
                        ))}
                      </div>
                      {taxiBoarding && resolution === TAXI_BOARDING_NO_TRIP && (
                        <p className="dl-hint">{appText("Если машина уже уехала без пассажира", "Машина пассажирһыҙ киткән булһа")}</p>
                      )}
                      {/* Наказание — не рядовой выбор: говорим вслух, что оно останется в истории человека. */}
                      {showSanctions && chosen?.strike && (
                        <p className="inc-resolve__warn">
                          <IconWarn size={16} />{" "}
                          {appText(
                            "Это наказание: останется в истории и повлияет на доступ к заказам.",
                            "Был яза: тарихта ҡала һәм заказдарға инеүгә тәьҫир итә."
                          )}
                        </p>
                      )}
                      {disruption ? (
                        <p className="dl-hint">
                          {appText(
                            "Учти объяснение водителя. ДТП, поломка или закрытие дороги могут быть уважительной причиной. После двух подтверждённых срывов на разных рейсах за 30 дней публикация новых поездок приостанавливается на 3 дня.",
                            "Йөрөтөүсе аңлатмаһын иҫәпкә ал. Авария, машинаның ватылауы йәки юлдың ябылыуы етди сәбәп була ала. 30 көн эсендә ике айырым сәфәрҙең етди сәбәпһеҙ өҙөлөүе раҫланһа, яңы сәфәрҙәр тураһында иғлан биреү 3 көнгә туҡтатыла."
                          )}
                        </p>
                      ) : showSanctions && (
                        <>
                          <strong className="inc-resolve__label">{appText("Кто виноват", "Кем ғәйепле")}</strong>
                          <div className="inc-resolve__choices" role="radiogroup">
                            {FAULTS.map((f) => (
                              <ChoiceRow key={f.key} label={appText(f.ru, f.ba)} selected={fault === f.key} onClick={() => setFault(f.key)} />
                            ))}
                          </div>
                        </>
                      )}
                      {showSanctions && resolution === "suspend" && (
                        <label className="field">
                          <span className="field__label">{appText("Пауза, дней", "Пауза, көн")}</span>
                          <input
                            className="field__input"
                            inputMode="numeric"
                            value={days}
                            onChange={(e) => setDays(e.target.value.replace(/\D/g, "").slice(0, 3))}
                          />
                        </label>
                      )}
                      {/* Есть только в вебе: щит рейтинга — спорная оценка перестаёт влиять на средний балл. */}
                      {showSanctions && (
                        <div className="acard__switch">
                          <SettingSwitchRow
                            icon={<IconShield size={24} />}
                            title={appText("Щит рейтинга", "Рейтинг ҡалҡаны")}
                            subtitle={appText("Снять спорную оценку со среднего — защита оболганного", "Бәхәсле баһаны уртасанан алыу — ғәйепләнгәнде яҡлау")}
                            checked={shield}
                            onChange={setShield}
                          />
                        </div>
                      )}
                      <label className="field">
                        <span className="field__label">
                          {callReview || taxiBoarding || paymentDispute ? appText("Обязательное пояснение для обеих сторон", "Ике яҡҡа ла мотлаҡ аңлатма")
                            : disruption ? appText("Объяснение для водителя", "Йөрөтөүсе өсөн аңлатма") : appText("Объяснение для обеих сторон", "Ике яҡҡа ла аңлатма")}
                        </span>
                        <textarea
                          className="field__input field__area"
                          rows={3}
                          required={callReview || taxiBoarding || paymentDispute}
                          maxLength={2000}
                          value={note}
                          onChange={(e) => setNote(e.target.value)}
                        />
                      </label>
                      <p className="dl-hint">
                        {disruption
                          ? appText("Водитель увидит это объяснение вместе с решением.", "Йөрөтөүсе был аңлатманы ҡарар менән бергә күрәсәк.")
                          : appText(
                              "Этот текст увидят оба участника — напиши так, чтобы решение было понятно и тому, кто с ним не согласен.",
                              "Был текстты ике ҡатнашыусы ла күрә — килешмәгән кешегә лә аңлайышлы итеп яҙ."
                            )}
                      </p>
                      {showSanctions && conflict && (
                        <p className="inc-resolve__conflict">
                          <IconWarn size={16} />{" "}
                          {appText(
                            "Вина на заявителе — наказание легло бы на обвинённого. Заведи встречный спор, где заявитель будет второй стороной.",
                            "Ғәйеп ялыусыла — яза ғәйепләнеүсегә төшөр ине. Ялыусы икенсе яҡ булған ҡаршы бәхәс ас."
                          )}
                        </p>
                      )}
                      {err && <div className="auth__error" role="alert">{err}</div>}
                      {needsRevision && requiresReload && (
                        <p className="dl-hint">
                          {appText("Обнови разбор и проверь материалы перед решением.", "Ҡарауҙы яңырт һәм ҡарар алдынан материалдарҙы тикшер.")}
                        </p>
                      )}
                      <div className="settings-confirm__row">
                        <button type="button" className="btn-ghost settings-confirm__muted" onClick={() => setOpenFor(null)} disabled={busyId === i.id}>
                          {appText("Отмена", "Кире алыу")}
                        </button>
                        {needsRevision && requiresReload ? (
                          <button type="button" className="btn-ghost inc-resolve__save" disabled={busyId !== null} onClick={() => {
                            setOpenFor(null);
                            load(filter, dutyQueue);
                          }}>
                            {appText("Обновить разбор", "Ҡарауҙы яңыртыу")}
                          </button>
                        ) : (
                          <button type="button" className="btn-ghost inc-resolve__save" onClick={() => decide(i)} disabled={!canSave}>
                            {busyId === i.id ? appText("Сохраняем…", "Һаҡлайбыҙ…") : appText("Сохранить решение", "Ҡарарҙы һаҡлау")}
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              </article>
            );
          })}
      </div>
    </>
  );
}
