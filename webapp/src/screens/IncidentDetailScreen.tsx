// ================================================================
//  Карточка спора — GET /incidents/{id} + respond / appeal / withdraw.
//  Зеркало Android FairnessScreens.kt (часть IncidentDetail).
//
//  На экране обе версии рядом: что рассказал заявитель и что ответил
//  обвинённый. Право на защиту — с фото. Решение админа показываем
//  целиком, включая причину: «наказали и не объяснили» — худшее,
//  что можно сделать с человеком, который вёз соседа.
// ================================================================
import { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, API_BASE, getSessionGeneration, isOwnApiUrl } from "../api/client";
import {
  appealIncident,
  fetchIncident,
  respondIncident,
  TAXI_PAYMENT_DISPUTE_TEXT_NOTICE,
  TAXI_PAYMENT_DISPUTE_TITLE,
  TAXI_PAYMENT_DISPUTE_TYPE,
  withdrawIncident,
  type Incident,
} from "../api/incidents";
import { LoadingList } from "../components/States";
import { DetourOwnerAnswer } from "../components/DetourOwnerAnswer";
import { DetourDutyStatus, detourDutyActive } from "../components/DetourDutyStatus";
import { SubHeader } from "./ConsentsScreen";
import { IconCheck, IconHeart, IconShield, IconWarn } from "../components/Icons";
import { formatWhen, rubLabel } from "../utils/format";
import {
  LATE_DISRUPTION_CONFIRMED,
  LATE_DISRUPTION_DESCRIPTION,
  LATE_DISRUPTION_TITLE,
  LATE_DISRUPTION_TYPE,
  lateDisruptionAppealSuffix,
  lateDisruptionResolutionLabel,
} from "../utils/lateDisruption";
import { CHILD_RESTRAINT_TYPE, CHILD_RESTRAINT_TITLE, CHILD_RESTRAINT_EXPLANATION, PROMISED_CHILD_RESTRAINT_EXPLANATION } from "../utils/childRestraint";
import { incidentStatusLabel } from "./FairnessCenterScreen";
import { DETOUR_TITLE, DETOUR_TYPE, canAppealDetour, canRespondToDetour, detourKindLabel, detourOwnerOutcomeLabel, detourResolutionLabel } from "../utils/detourIncident";
import { TAXI_BOARDING_TITLE, TAXI_BOARDING_TYPE, taxiBoardingResolutionLabel } from "../utils/taxiBoardingIncident";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type Status = "loading" | "error" | "ready";
type DetourAction = "respond" | "appeal";
type Sheet = "none" | DetourAction | "peace";

function mayEditDetour(incident: Incident, action: DetourAction) {
  return action === "respond" ? canRespondToDetour(incident) : canAppealDetour(incident);
}

function mayRespondToChildCase(incident: Incident) {
  return incident.type === CHILD_RESTRAINT_TYPE && incident.my_role === "respondent" &&
    ["open", "awaiting_response", "under_review"].includes(incident.status);
}

/** Защищённые фото лежат на нашем сервере: путь → полный адрес. */
/**
 * Фото-доказательство → адрес для <img>. Только свой хост: ссылку в спор
 * кладёт вторая сторона, и подставить туда чужой адрес — способ узнать IP
 * того, кто откроет карточку. Чужой адрес не показываем вовсе.
 */
function evidenceSrc(url: string): string | null {
  if (!url) return null;
  if (url.startsWith("/")) return `${API_BASE}${url}`;
  return isOwnApiUrl(url) ? url : null;
}

export default function IncidentDetailScreen() {
  const { id } = useParams();
  const owner = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <IncidentDetail key={`${owner}:${id}`} incidentId={Number(id)} owner={owner} />;
}

function IncidentDetail({ incidentId, owner }: { incidentId: number; owner: string }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();

  const [status, setStatus] = useState<Status>("loading");
  const [inc, setInc] = useState<Incident | null>(null);
  const [sheet, setSheet] = useState<Sheet>("none");
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const routeScope = useRef<AbortController | null>(null);
  const [detourForm, setDetourForm] = useState<{ id: number; kind: DetourAction; revision: number | null } | null>(null);
  const [childResponseRevision, setChildResponseRevision] = useState<number | null>(null);
  const detour = inc?.type === DETOUR_TYPE;
  const childRestraint = inc?.type === CHILD_RESTRAINT_TYPE;
  const taxiPaymentDispute = inc?.type === TAXI_PAYMENT_DISPUTE_TYPE;

  function openEditor(kind: DetourAction) {
    const childResponse = kind === "respond" && inc && mayRespondToChildCase(inc);
    setSheet(kind);
    setDraft(childResponse ? inc.respondent_statement : "");
    setErr("");
    setDetourForm(inc && detour ? { id: inc.id, kind, revision: inc.detour_revision ?? null } : null);
    setChildResponseRevision(childResponse ? inc.child_restraint_revision ?? null : null);
  }

  const load = useCallback(
    (signal = routeScope.current?.signal) => {
      if (!incidentId) {
        setStatus("error");
        return;
      }
      setStatus("loading");
      fetchIncident(incidentId, signal, owner)
        .then((i) => {
          if (signal?.aborted || owner !== getSessionGeneration()) return;
          setInc(i);
          setStatus("ready");
        })
        .catch((e) => {
          if (signal?.aborted || owner !== getSessionGeneration() || e?.name === "AbortError") return;
          setStatus("error");
        });
    },
    [incidentId, owner]
  );

  useLayoutEffect(() => {
    const ac = new AbortController();
    routeScope.current = ac;
    setSheet("none");
    setDraft("");
    setErr("");
    setBusy(false);
    setDetourForm(null);
    setChildResponseRevision(null);
    load(ac.signal);
    return () => ac.abort();
  }, [load]);

  function message(error: unknown) {
    return error instanceof ApiError && error.message
      ? error.message
      : appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.");
  }

  async function refreshOwnerAnswer() {
    const signal = routeScope.current?.signal;
    if (!signal || signal.aborted) return;
    try {
      const refreshed = await fetchIncident(incidentId, signal);
      if (!signal.aborted) setInc(refreshed);
    } catch (error) {
      if (!signal.aborted) setErr(message(error));
    }
  }

  async function refreshDetour() {
    const signal = routeScope.current?.signal;
    if (busy || !inc || !detourForm || inc.id !== incidentId || !signal || signal.aborted) return;
    setBusy(true);
    setErr("");
    try {
      const refreshed = await fetchIncident(inc.id, signal);
      if (signal.aborted) return;
      setInc(refreshed);
      if (refreshed.type === DETOUR_TYPE && mayEditDetour(refreshed, detourForm.kind)) {
        setDetourForm({ ...detourForm, revision: refreshed.detour_revision ?? null });
      } else {
        setSheet("none");
        setDraft("");
        setDetourForm(null);
        setErr(appText("Состояние разбора изменилось. Это действие уже недоступно.",
          "Бәхәсте ҡарау хәле үҙгәрҙе. Был ғәмәл башҡарыла алмай."));
      }
    } catch (error) {
      if (!signal.aborted) setErr(message(error));
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function refreshChildResponse() {
    const signal = routeScope.current?.signal;
    if (busy || !inc || inc.id !== incidentId || !signal || signal.aborted) return;
    setBusy(true);
    setErr("");
    try {
      const refreshed = await fetchIncident(inc.id, signal);
      if (signal.aborted) return;
      setInc(refreshed);
      if (mayRespondToChildCase(refreshed)) {
        setChildResponseRevision(refreshed.child_restraint_revision ?? null);
      } else {
        setSheet("none");
        setChildResponseRevision(null);
        setErr(appText("Состояние разбора изменилось. Это действие уже недоступно.",
          "Бәхәсте ҡарау хәле үҙгәрҙе. Был ғәмәл башҡарыла алмай."));
      }
    } catch (error) {
      if (!signal.aborted) setErr(message(error));
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function submit(kind: Sheet) {
    const signal = routeScope.current?.signal;
    const isCurrent = () => !signal?.aborted && owner === getSessionGeneration();
    if (busy || !inc || inc.id !== incidentId || !signal || !isCurrent() ||
      (taxiPaymentDispute && (kind !== "respond" || !canRespond || !draft.trim()))) return;
    const revision = detourForm?.id === inc.id && detourForm.kind === kind ? detourForm.revision : null;
    if (detour && (revision == null || (kind !== "respond" && kind !== "appeal") || !mayEditDetour(inc, kind))) return;
    const childResponse = childRestraint && kind === "respond";
    if (childResponse && (childResponseRevision == null || !mayRespondToChildCase(inc))) return;
    setBusy(true);
    setErr("");
    try {
      const text = draft.trim();
      const updated =
        kind === "respond"
          ? await respondIncident(inc.id, text, [], revision ?? undefined, childResponse ? childResponseRevision ?? undefined : undefined,
            taxiPaymentDispute ? { signal, _generation: owner } : undefined)
          : kind === "appeal"
            ? await appealIncident(inc.id, text, revision ?? undefined)
            : await withdrawIncident(inc.id);
      if (!isCurrent()) return;
      setInc(updated);
      setSheet("none");
      setDraft("");
      setDetourForm(null);
      setChildResponseRevision(null);
    } catch (error) {
      if (!isCurrent()) return;
      if (detourForm && detour && error instanceof ApiError && error.status === 409) {
        setDetourForm({ ...detourForm, revision: null });
      }
      if (childResponse && error instanceof ApiError && error.status === 409) {
        setChildResponseRevision(null);
      }
      setErr(message(error));
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }

  const disruption = inc?.type === LATE_DISRUPTION_TYPE;
  const taxiBoarding = inc?.type === TAXI_BOARDING_TYPE;
  const canRespond = inc && !taxiBoarding && (detour ? canRespondToDetour(inc)
    : childRestraint ? mayRespondToChildCase(inc)
    : inc.my_role === "respondent" && (taxiPaymentDispute
      ? !inc.responded_at && ["awaiting_response", "under_review"].includes(inc.status)
      : inc.status === "awaiting_response"));
  const canPeace =
    inc != null && !taxiBoarding && !taxiPaymentDispute && !disruption && !detour && inc.my_role === "reporter" && ["awaiting_response", "under_review"].includes(inc.status);
  const canAppeal = inc && !taxiBoarding && !taxiPaymentDispute && (detour ? canAppealDetour(inc) : inc.status === "resolved" && !inc.appeal_text &&
    (!disruption || (inc.my_role === "respondent" && !inc.appeal_status && inc.resolution === LATE_DISRUPTION_CONFIRMED)));
  const childResponseSheet = childRestraint && sheet === "respond";
  const refreshNeeded = (detour && detourForm?.revision == null) || (childResponseSheet && childResponseRevision == null);

  return (
    <>
      <SubHeader
        title={status === "ready" && childRestraint ? appText(...CHILD_RESTRAINT_TITLE)
          : status === "ready" && detour ? appText(...DETOUR_TITLE)
          : status === "ready" && disruption ? appText(...LATE_DISRUPTION_TITLE)
          : status === "ready" && taxiBoarding ? appText(...TAXI_BOARDING_TITLE)
          : status === "ready" && taxiPaymentDispute ? appText(...TAXI_PAYMENT_DISPUTE_TITLE)
          : appText("Разбор спора", "Бәхәсте ҡарау")}
        onBack={() => navigate(-1)}
      />

      {status === "loading" && <LoadingList count={2} />}

      {status === "error" && (
        <div className="state" style={{ paddingTop: 32 }}>
          <div className="state__icon state__icon--warn">
            <IconShield size={34} />
          </div>
          <h2>{appText("Не получилось открыть разбор", "Ҡарауҙы асып булманы")}</h2>
          <p>{appText("Проверь сеть и попробуй снова.", "Селтәрҙе тикшереп ҡабат ҡара.")}</p>
          <button type="button" className="btn-primary" onClick={() => load()}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}

      {status === "ready" && childRestraint && <p className="demand__quiet">{inc?.reporter_role === "passenger" ? appText(...PROMISED_CHILD_RESTRAINT_EXPLANATION) : appText(...CHILD_RESTRAINT_EXPLANATION)}</p>}
      {status === "ready" && inc?.id === incidentId && (
        <>
          <div className="act-card">
            <div className="act-card__title">
              {inc.severe ? <IconWarn size={18} /> : <IconShield size={18} />}
              {incidentStatusLabel(inc.status, appText)}
            </div>
            <p className="act-card__text" style={{ marginBottom: 0 }}>
              {!disruption && <>{appText("Вторая сторона: ", "Икенсе яҡ: ")}{inc.other_name} · </>}
              {formatWhen(inc.created_at, ru)}
              {inc.booking_route && (
                <>
                  <br />
                  {inc.booking_route}
                </>
              )}
            </p>
          </div>

          {detour && inc.detour_context && (
            <p className="act-card__text">{detourKindLabel(inc.detour_context.kind, appText)}</p>
          )}
          {detour && inc.detour_owner_answer && <div className="act-card">
            <div className="act-card__title">{appText("Ответ заказчика", "Заказ биреүсенең яуабы")}</div>
            <p className="act-card__text">{detourOwnerOutcomeLabel(inc.detour_owner_answer.outcome, appText)}</p>
          </div>}
          {detour && inc.detour_followup && detourDutyActive(inc.status) && (
            <div className="act-card detour-duty">
              <DetourDutyStatus followup={inc.detour_followup} />
            </div>
          )}

          {/* Версия заявителя */}
          <h2 className="section-title">
            {disruption
              ? appText("Зафиксировано Юлдашем", "Юлдаш теркәгән")
              : inc.my_role === "reporter"
                ? appText("Твоя версия", "Һинең версия")
                : appText(`Версия ${inc.other_name}`, `${inc.other_name} версияһы`)}
          </h2>
          <div className="money-row" style={{ marginTop: 8 }}>
            <p style={{ margin: 0 }}>
              {inc.description || (disruption ? appText(...LATE_DISRUPTION_DESCRIPTION) : appText("Без описания", "Тасуирламаһыҙ"))}
            </p>
            {!taxiPaymentDispute && inc.evidence_urls.filter(evidenceSrc).length > 0 && (
              <div className="doc-photos" style={{ marginTop: 10 }}>
                {inc.evidence_urls.filter(evidenceSrc).map((u, i) => (
                  <a
                    key={u}
                    className="doc-photos__item"
                    href={evidenceSrc(u)!}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <img
                      className="doc-photo"
                      src={evidenceSrc(u)!}
                      alt={appText(
                        `Фото ${i + 1} из ${inc.evidence_urls.filter(evidenceSrc).length} — открыть`,
                        `Фото ${i + 1} / ${inc.evidence_urls.filter(evidenceSrc).length} — асыу`
                      )}
                    />
                  </a>
                ))}
              </div>
            )}
          </div>

          {/* Объяснение обвинённого */}
          {(inc.respondent_statement || (!taxiPaymentDispute && inc.respondent_evidence_urls.filter(evidenceSrc).length > 0)) && (
            <>
              <h2 className="section-title">
                {inc.my_role === "respondent"
                  ? appText("Твоё объяснение", "Һинең аңлатма")
                  : appText(`Объяснение ${inc.other_name}`, `${inc.other_name} аңлатмаһы`)}
              </h2>
              <div className="money-row" style={{ marginTop: 8 }}>
                <p style={{ margin: 0 }}>
                  {inc.respondent_statement || appText("Без описания", "Тасуирламаһыҙ")}
                </p>
                {inc.responded_at && (
                  <div className="money-row__date">{formatWhen(inc.responded_at, ru)}</div>
                )}
                {!taxiPaymentDispute && inc.respondent_evidence_urls.filter(evidenceSrc).length > 0 && (
                  <div className="doc-photos" style={{ marginTop: 10 }}>
                    {inc.respondent_evidence_urls.filter(evidenceSrc).map((u, i) => (
                      <a
                        key={u}
                        className="doc-photos__item"
                        href={evidenceSrc(u)!}
                        target="_blank"
                        rel="noreferrer"
                      >
                        <img
                          className="doc-photo"
                          src={evidenceSrc(u)!}
                          alt={appText(
                            `Фото ${i + 1} из ${inc.respondent_evidence_urls.filter(evidenceSrc).length} — открыть`,
                            `Фото ${i + 1} / ${inc.respondent_evidence_urls.filter(evidenceSrc).length} — асыу`
                          )}
                        />
                      </a>
                    ))}
                  </div>
                )}
              </div>
            </>
          )}

          {/* Решение */}
          {(inc.status === "resolved" || (taxiPaymentDispute && inc.status === "closed" && !!inc.resolution_note?.trim()) ||
            (inc.status === "appealed" && !!inc.resolution?.trim())) && (
            <>
              <h2 className="section-title">{appText("Решение", "Ҡарар")}</h2>
              <div className="act-card act-card--mint">
                {disruption && <div className="act-card__title">{lateDisruptionResolutionLabel(inc.resolution, appText)}</div>}
                {detour && <div className="act-card__title">{detourResolutionLabel(inc.resolution, appText)}</div>}
                {taxiBoarding && <div className="act-card__title">{taxiBoardingResolutionLabel(inc.resolution, appText)}</div>}
                {(!disruption || !!inc.resolution_note) && (
                  <p className="act-card__text" style={{ margin: 0 }}>
                    {inc.resolution_note || appText("Решение принято.", "Ҡарар ҡабул ителде.")}
                  </p>
                )}
                {!disruption && !detour && inc.compensation_kop > 0 && (
                  <div className="info-row" style={{ marginTop: 10 }}>
                    <span className="info-row__k">{appText("Компенсация", "Компенсация")}</span>
                    <span className="info-row__v">{rubLabel(inc.compensation_kop)}</span>
                  </div>
                )}
                {inc.resolved_at && (
                  <div className="money-row__date">
                    {appText("Решено ", "")}
                    {formatWhen(inc.resolved_at, ru)}
                    {appText("", " — хәл ителде")}
                  </div>
                )}
              </div>
            </>
          )}

          {!taxiPaymentDispute && inc.appeal_text && (
            <div className="act-card">
              <div className="act-card__title">
                <IconWarn size={18} /> {appText("Апелляция", "Ялыу")}
                {(disruption || detour) && lateDisruptionAppealSuffix(inc.appeal_status, appText)}
              </div>
              <p className="act-card__text" style={{ marginBottom: 0 }}>
                {inc.appeal_text}
              </p>
            </div>
          )}

          {sheet === "none" && detour && err && <p className="auth__error" role="alert">{err}</p>}

          {/* Действия — по одному экрану за раз, без «стены кнопок» */}
          {sheet === "none" && (
            <>
              {detour && inc.my_role === "reporter" && inc.booking_id !== null && inc.detour_context &&
                <DetourOwnerAnswer key={inc.id} bookingId={inc.booking_id} kind={inc.detour_context.kind} caseId={inc.id}
                  target={inc.status === "under_review" ? inc.detour_owner_answer_target : undefined} onRefresh={refreshOwnerAnswer} />}
              {canRespond && (
                <div className="act-card act-card--warn">
                  <div className="act-card__title">
                    <IconWarn size={18} /> {childRestraint && inc.responded_at
                      ? appText("Объяснение отправлено", "Аңлатма ебәрелде") : appText("Твоя очередь", "Һинең сират")}
                  </div>
                  <p className="act-card__text">
                    {appText(
                      "Расскажи, как было. Твоё объяснение читают до решения — это не формальность.",
                      "Нисек булғанын һөйлә. Аңлатмаңды ҡарар алдынан уҡыйҙар — был формальность түгел."
                    )}
                  </p>
                  <button
                    type="button"
                    className="btn-primary"
                    style={{ width: "100%" }}
                    onClick={() => openEditor("respond")}
                  >
                    {childRestraint && inc.responded_at
                      ? appText("Уточнить объяснение", "Аңлатманы аныҡлау") : appText("Отправить объяснение", "Аңлатманы ебәреү")}
                  </button>
                </div>
              )}

              {canPeace && (
                <div className="act-card">
                  <div className="act-card__title">
                    <IconHeart size={18} /> {appText("Договорились сами?", "Үҙегеҙ килештегеҙме?")}
                  </div>
                  <p className="act-card__text">
                    {childRestraint ? appText(
                      "Сообщи, если договорились. Решение по безопасности примет Юлдаш.",
                      "Килешкән булһағыҙ, хәбәр ит. Хәүефһеҙлек буйынса ҡарарҙы Юлдаш ҡабул итә."
                    ) : appText(
                      "Если вопрос решён между вами — закрой разбор. Никаких последствий для второй стороны не будет.",
                      "Мәсьәлә үҙегеҙ араһында хәл ителһә — бәхәсте яп. Икенсе яҡҡа бер ниндәй ҙә эҙемтә булмаясаҡ."
                    )}
                  </p>
                  <button
                    type="button"
                    className="btn-soft"
                    style={{ width: "100%" }}
                    onClick={() => setSheet("peace")}
                  >
                    {appText("Мы решили миром", "Тыныслыҡ менән хәл иттек")}
                  </button>
                </div>
              )}

              {canAppeal && (
                <div className="act-card">
                  <div className="act-card__title">
                    <IconShield size={18} /> {appText("Не согласен с решением?", "Ҡарар менән килешмәйһеңме?")}
                  </div>
                  <p className="act-card__text">
                    {appText(
                      "Напиши, что, по-твоему, не учли. Разбор посмотрят ещё раз.",
                      "Нимә иҫәпкә алынмағанын яҙ. Бәхәсте тағы бер ҡарайҙар."
                    )}
                  </p>
                  <button
                    type="button"
                    className="btn-soft"
                    style={{ width: "100%" }}
                    onClick={() => openEditor("appeal")}
                  >
                    {appText("Подать апелляцию", "Ялыу бирергә")}
                  </button>
                </div>
              )}
            </>
          )}

          {(sheet === "respond" || sheet === "appeal") && (
            <div className="act-card">
              <div className="act-card__title">
                {sheet === "respond"
                  ? appText("Как было на самом деле", "Ысынында нисек булды")
                  : appText("Что не учли при решении?", "Ҡарарҙа нимә иҫәпкә алынмаған?")}
              </div>
              {taxiPaymentDispute && sheet === "respond" && (
                <p className="act-card__text">{appText(...TAXI_PAYMENT_DISPUTE_TEXT_NOTICE)}</p>
              )}
              <label className="field" style={{ marginTop: 8 }}>
                <textarea
                  className="field__area"
                  rows={5}
                  maxLength={2000}
                  value={draft}
                  disabled={childResponseSheet && busy}
                  onChange={(e) => setDraft(e.target.value)}
                  placeholder={appText("Спокойно и по делу…", "Тыныс һәм эш буйынса…")}
                />
                <span className="field__hint">
                  {appText("До 2000 знаков", "2000 билдәгә тиклем")}
                </span>
              </label>
              {err && <div className="auth__error" role="alert">{err}</div>}
              <div className="act-card__actions">
                {refreshNeeded ? (
                  <button type="button" className="btn-primary" onClick={childResponseSheet ? refreshChildResponse : refreshDetour} disabled={busy}>
                    {appText("Обновить разбор", "Ҡарауҙы яңыртыу")}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn-primary"
                    onClick={() => submit(sheet)}
                    disabled={busy || !draft.trim()}
                  >
                    {busy
                      ? appText("Отправляем…", "Ебәрәбеҙ…")
                      : sheet === "respond" ? appText("Отправить", "Ебәреү") : appText("Подать", "Бирергә")}
                  </button>
                )}
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={(detour || childResponseSheet) && busy}
                  onClick={() => {
                    setSheet("none");
                    setDraft("");
                    setErr("");
                    setDetourForm(null);
                    setChildResponseRevision(null);
                  }}
                >
                  {appText("Отмена", "Баш тартыу")}
                </button>
              </div>
            </div>
          )}

          {sheet === "peace" && (
            <div className="act-card act-card--mint">
              <div className="act-card__title">
                <IconCheck size={18} /> {childRestraint ? appText("Мы решили миром", "Тыныслыҡ менән хәл иттек")
                  : appText("Закрыть спор миром?", "Бәхәсте тыныслыҡ менән ябырғамы?")}
              </div>
              <p className="act-card__text">
                {childRestraint ? appText(
                  "Спасибо. По таким обращениям решение всё равно принимает Юлдаш: речь о безопасности других людей в дороге.",
                  "Рәхмәт. Бындай мөрәжәғәттәр буйынса ҡарарҙы барыбер Юлдаш ҡабул итә: һүҙ юлдағы башҡа кешеләрҙең хәүефһеҙлеге тураһында."
                ) : appText(
                  "Разбор закроется, страйков и предупреждений не будет. Отменить это решение нельзя.",
                  "Бәхәс ябыла, страйк та, иҫкәртеү ҙә булмай. Был ҡарарҙы кире ҡайтарып булмай."
                )}
              </p>
              {err && <div className="auth__error" role="alert">{err}</div>}
              <div className="act-card__actions">
                <button
                  type="button"
                  className="btn-primary"
                  onClick={() => submit("peace")}
                  disabled={busy}
                >
                  {busy ? (childRestraint ? appText("Отправляем…", "Ебәрәбеҙ…") : appText("Закрываем…", "Ябабыҙ…"))
                    : appText("Да, решили миром", "Эйе, килештек")}
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={busy}
                  onClick={() => {
                    setErr("");
                    setSheet("none");
                  }}
                >
                  {appText("Отмена", "Баш тартыу")}
                </button>
              </div>
            </div>
          )}

          <p className="receipt__foot">
            {appText(
              "Телефоны сторон в разборе не показываются — только имена. Связь идёт через поддержку.",
              "Бәхәстә телефондар күрһәтелмәй — исемдәр генә. Бәйләнеш ярҙам аша бара."
            )}
          </p>
        </>
      )}
    </>
  );
}
