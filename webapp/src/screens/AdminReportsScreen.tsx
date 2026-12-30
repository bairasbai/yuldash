// ================================================================
//  Жалобы → /admin/reports (RequireAdmin).
//  GET /admin/reports?status= — очередь жалоб (автора видит только админ).
//  Действия: подтвердить (resolve) / отклонить (reject); «оставить паузу»
//  (keep_pause) для тяжёлых категорий — §9 лестница мер срабатывает на бэке.
//  Меры вручную: пауза/снятие паузы такси цели (quality pause/unpause).
//  Вид — зеркало AdminReportsContent (SecondaryScreens.kt): вводная строка,
//  карточка с рамкой (тяжёлая открытая — красноватой), тег категории и статус
//  в одной строке с датой, «кто → на кого», текст, кнопки разбора, меры.
//  Фильтр по статусу есть только в вебе — оставлен рядом чипами.
// ================================================================
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchAdminReports,
  resolveReport,
  rejectReport,
  qualityPause,
  qualityUnpause,
  type AdminReport,
} from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { AdminFilterChips, AdminIntro, AdminTag, ListedEmpty, ListedError, ListedLoading } from "../components/adminUi";

type ReportQuery = { status: string };
type ReportLoad = { query: ReportQuery; reports: AdminReport[] | null };

const FILTERS: { key: string; ru: string; ba: string }[] = [
  { key: "new", ru: "Новые", ba: "Яңы" },
  { key: "reviewing", ru: "В разборе", ba: "Тикшереүҙә" },
  { key: "resolved", ru: "Подтверждены", ba: "Раҫланған" },
  { key: "rejected", ru: "Отклонены", ba: "Кире ҡағылған" },
  { key: "", ru: "Все", ba: "Барыһы" },
];

/** Категории §9 — те же id и слова, что в перечне жалобы (reportCategoriesAll). */
const CAT_LABEL: Record<string, [string, string]> = {
  rude: ["Нахамил", "Тупаҫланды"],
  kicked_out: ["Высадил в пути", "Юлда төшөрөп ҡалдырҙы"],
  dangerous_driving: ["Опасное вождение", "Хәүефле йөрөтөү"],
  price_fraud: ["Обман с ценой", "Хаҡ менән алдау"],
  dirty_car: ["Грязная машина", "Бысраҡ машина"],
  late: ["Опоздал", "Һуңланы"],
  safety_threat: ["Угроза безопасности", "Хәүефһеҙлеккә янау"],
  no_show: ["Не пришёл к машине", "Машинаға килмәне"],
  damage: ["Испортил машину", "Машинаны боҙҙо"],
  unpaid: ["Не заплатил", "Түләмәне"],
  other: ["Другое", "Башҡа"],
};

/** Тяжёлые категории (⛔ §9): мгновенная пауза такси до разбора. */
const SEVERE = new Set(["safety_threat", "kicked_out", "dangerous_driving"]);

export default function AdminReportsScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminReportsForSession key={generation} generation={generation} />;
}

function AdminReportsForSession({ generation }: { generation: string }) {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [query, setQuery] = useState<ReportQuery>({ status: "new" });
  const [result, setResult] = useState<ReportLoad | null>(null);
  const selected = useRef(query);
  const activeRead = useRef<AbortController | null>(null);
  const mounted = useRef(true);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  function reload(status = selected.current.status) {
    if (!mounted.current || !generation || generation !== getSessionGeneration()) return;
    const next = { status };
    selected.current = next;
    activeRead.current?.abort();
    setQuery(next);
  }

  useEffect(() => {
    if (!generation || generation !== getSessionGeneration() || selected.current !== query) return;
    const controller = new AbortController();
    activeRead.current = controller;
    const { signal } = controller;
    const current = () => activeRead.current === controller && !signal.aborted &&
      selected.current === query && generation === getSessionGeneration();

    fetchAdminReports({ status: query.status || undefined, signal })
      .then((reports) => {
        if (current()) setResult({ query, reports });
      })
      .catch((error) => {
        if (current() && error?.name !== "AbortError") setResult({ query, reports: null });
      });

    return () => controller.abort();
  }, [generation, query]);

  const visible = result?.query === query ? result : null;
  const reports = visible?.reports;
  const isCurrentCard = () => mounted.current && selected.current === query && generation === getSessionGeneration();

  return (
    <>
      <SubHeader title={appText("Жалобы", "Ялыуҙар")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>
          {appText(
            "Жалобы пользователей. Подтверди или отклони — лестница наказаний дальше считается сама. Автора видишь только ты.",
            "Ҡулланыусы ялыуҙары. Раҫла йәки кире ҡаҡ — язалар баҫҡысы артабан үҙе иҫәпләнә. Авторҙы тик һин күрәһең."
          )}
        </AdminIntro>

        <AdminFilterChips
          label={appText("Фильтр жалоб", "Ялыу фильтры")}
          options={FILTERS.map((f) => ({ key: f.key, label: appText(f.ru, f.ba) }))}
          value={query.status}
          onChange={(status) => {
            if (selected.current.status !== status) reload(status);
          }}
        />

        {!visible && <ListedLoading />}
        {reports === null && <ListedError onRetry={() => {
          if (selected.current === query) reload();
        }} />}

        {reports?.length === 0 && (
          <ListedEmpty
            title={appText("Жалоб нет", "Ялыу юҡ")}
            subtitle={appText("Хороший знак — пользователи довольны.", "Яҡшы билдә — ҡулланыусылар риза.")}
          />
        )}

        {reports?.map((r) => <ReportCard key={r.id} report={r} onDecision={reload} isCurrent={isCurrentCard} />)}
      </div>
    </>
  );
}

function ReportCard({ report, onDecision, isCurrent }: {
  report: AdminReport; onDecision: () => void; isCurrent: () => boolean;
}) {
  const { appText } = useLang();
  const [busy, setBusy] = useState<null | "resolve" | "reject" | "pause" | "unpause">(null);
  const [error, setError] = useState<string | null>(null);
  const [pauseMsg, setPauseMsg] = useState<string | null>(null);

  const open = report.status === "new" || report.status === "reviewing";
  const severe = SEVERE.has(report.category);
  const cat = CAT_LABEL[report.category] ?? CAT_LABEL.other;
  const [stLabel, stTone] =
    report.status === "resolved"
      ? [appText("Подтверждена", "Раҫланған"), "green"]
      : report.status === "rejected"
        ? [appText("Отклонена", "Кире ҡағылған"), "muted"]
        : report.status === "reviewing"
          ? [appText("В разборе", "Тикшереүҙә"), "warn"]
          : [appText("Новая", "Яңы"), "warn"];

  async function act(kind: "resolve" | "reject", keepPause = false) {
    if (busy || !isCurrent()) return;
    setBusy(kind);
    setError(null);
    try {
      await (kind === "resolve"
        ? resolveReport(report.id, { keep_pause: keepPause })
        : rejectReport(report.id));
      onDecision();
    } catch (e) {
      if (!isCurrent()) return;
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось. Попробуй ещё раз.", "Булманы. Ҡабат ҡара.") // DRAFT
      );
    } finally {
      if (isCurrent()) setBusy(null);
    }
  }

  async function pause(on: boolean) {
    if (busy || !isCurrent()) return;
    setBusy(on ? "pause" : "unpause");
    setError(null);
    setPauseMsg(null);
    try {
      if (on) {
        await qualityPause(report.target_user_id, 72);
        if (!isCurrent()) return;
        setPauseMsg(appText("Ручная пауза установлена. Попутка работает.", "Ҡулдан пауза ҡуйылды. Юлдаш эшләй.")); // DRAFT
      } else {
        const remaining = await qualityUnpause(report.target_user_id);
        if (!isCurrent()) return;
        setPauseMsg(remaining.taxi_paused_until
          ? appText("Ручная пауза снята. Другие ограничения ещё действуют.", "Ҡулдан ҡуйылған пауза алынды. Башҡа сикләүҙәр әле ғәмәлдә.") // DRAFT
          : appText("Ручная пауза снята.", "Ҡулдан ҡуйылған пауза алынды.")); // DRAFT
      }
    } catch (e) {
      if (!isCurrent()) return;
      setError(
        e instanceof ApiError && e.status === 404
          ? appText("У пользователя нет профиля водителя.", "Ҡулланыусының йөрөтөүсе профиле юҡ.") // DRAFT
          : appText("Не получилось изменить паузу.", "Паузаны үҙгәртеп булманы.") // DRAFT
      );
    } finally {
      if (isCurrent()) setBusy(null);
    }
  }

  return (
    <article className={"acard acard--tight" + (severe && open ? " acard--severe" : "")}>
      <div className="acard__row">
        <AdminTag tone={severe ? "red" : "green"}>{appText(cat[0], cat[1])}</AdminTag>
        <span className={`atext atext--${stTone}`}>{stLabel}</span>
        <span className="acard__spacer" />
        {report.created_at.length >= 10 && <small className="acard__date">{report.created_at.slice(0, 10)}</small>}
      </div>
      <strong className="acard__title">{report.reporter_name}  →  {report.target_name}</strong>
      {report.target_phone && (
        <a className="acard__sub acard__link" href={`tel:${report.target_phone}`}>
          {report.target_phone}
        </a>
      )}
      <p className="acard__text">{report.reason || appText("без деталей", "ентекһеҙ")}</p>
      {report.resolution && (
        <span className="acard__sub">{appText("Решение: ", "Ҡарар: ") + report.resolution}</span>
      )}

      {error && <div className="auth__error">{error}</div>}
      {pauseMsg && <span className="acard__sub">{pauseMsg}</span>}

      {open && (
        <>
          <div className="acard__actions">
            <button type="button" className="abtn" onClick={() => act("resolve")} disabled={busy !== null}>
              {busy === "resolve" ? appText("…", "…") : appText("Подтвердить", "Раҫлау")}
            </button>
            <button
              type="button"
              className="abtn abtn--outline abtn--red"
              onClick={() => act("reject")}
              disabled={busy !== null}
            >
              {busy === "reject" ? appText("…", "…") : appText("Отклонить", "Кире ҡағыу")}
            </button>
          </div>
          {/* ⛔ Тяжёлая: пауза стоит «до разбора» — можно подтвердить, ОСТАВИВ паузу. */}
          {severe && (
            <button
              type="button"
              className="abtn abtn--text abtn--warn"
              onClick={() => act("resolve", true)}
              disabled={busy !== null}
            >
              {appText("Подтвердить и оставить паузу такси", "Раҫлап такси паузаһын ҡалдырыу")}
            </button>
          )}
        </>
      )}

      {/* Ручные меры по цели — доступны всегда (в т.ч. после разбора). */}
      {report.target_user_id > 0 && (
        <div className="acard__actions">
          <button type="button" className="abtn abtn--text abtn--warn abtn--small" onClick={() => pause(true)} disabled={busy !== null}>
            {busy === "pause" ? appText("…", "…") : appText("⏸ Пауза такси 72ч", "⏸ Такси паузаһы 72сәғ")}
          </button>
          <button type="button" className="abtn abtn--text abtn--small" onClick={() => pause(false)} disabled={busy !== null}>
            {busy === "unpause" ? appText("…", "…") : appText("▶ Снять ручную паузу", "▶ Ҡулдан ҡуйылған паузаны алыу")}
          </button>
        </div>
      )}
    </article>
  );
}
