import { CHILD_RESTRAINT_TYPE, CHILD_RESTRAINT_TITLE } from "../utils/childRestraint";
// ================================================================
//  «Центр справедливости» — GET /me/standing + GET /incidents/mine.
//  Зеркало Android FairnessScreens.kt (часть FairnessCenter).
//
//  Один экран отвечает на два вопроса, которые человек задаёт после
//  плохой поездки: «что теперь со мной?» (надёжность, страйки,
//  пауза) и «что с моим спором?» (чей сейчас ход).
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchMyIncidents,
  fetchStanding,
  type Incident,
  type Standing,
} from "../api/incidents";
import { fetchMyRestrictions } from "../api/safety";
import { ErrorState, LoadingList } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconCheck, IconChevron, IconShield, IconWarn } from "../components/Icons";
import { formatWhen } from "../utils/format";
import { LATE_DISRUPTION_TITLE, LATE_DISRUPTION_TYPE } from "../utils/lateDisruption";
import { DETOUR_TITLE, DETOUR_TYPE, canRespondToDetour, detourKindLabel } from "../utils/detourIncident";

type ReadState<T> = { status: "loading" | "error" | "needs-refresh" } | { status: "ready"; value: T };
type FairnessOwner = NonNullable<ReturnType<typeof getAccountSession>>;
type FairnessUser = NonNullable<ReturnType<typeof useAuth>["user"]>;

function matchingOwner(userId: number): FairnessOwner | null {
  const owner = getAccountSession();
  return owner?.userId === userId ? owner : null;
}

function useFairnessRead<T>(
  read: (signal: AbortSignal) => Promise<T>,
  valid: (value: T) => boolean,
  owner: FairnessOwner | null,
  ownsScreen: (scope: FairnessOwner) => boolean,
) {
  const [snapshot, setSnapshot] = useState<{ owner: FairnessOwner | null; state: ReadState<T> }>(
    () => ({ owner, state: { status: "loading" } }),
  );
  const [mountOwner] = useState(owner);
  const lastOwner = useRef(owner);
  const active = useRef<AbortController | null>(null);

  const cancel = useCallback(() => {
    active.current?.abort();
    active.current = null;
  }, []);

  useLayoutEffect(() => {
    if (lastOwner.current === owner) return;
    lastOwner.current = owner;
    cancel();
    setSnapshot({ owner, state: { status: "needs-refresh" } });
  }, [owner, cancel]);

  const load = useCallback((scope: FairnessOwner | null) => {
    if (!scope || !ownsScreen(scope) || active.current) return;

    const request = new AbortController();
    active.current = request;
    const current = () => ownsScreen(scope) && active.current === request && !request.signal.aborted;
    setSnapshot({ owner: scope, state: { status: "loading" } });

    async function run() {
      try {
        const value = await read(request.signal);
        if (current()) {
          setSnapshot({ owner: scope, state: valid(value) ? { status: "ready", value } : { status: "error" } });
        }
      } catch {
        if (current()) setSnapshot({ owner: scope, state: { status: "error" } });
      } finally {
        if (active.current === request) active.current = null;
      }
    }
    void run();
  }, [ownsScreen, read, valid]);

  useEffect(() => {
    load(mountOwner);
    return cancel;
  }, [cancel, load, mountOwner]);

  const state = snapshot.owner === owner ? snapshot.state : { status: "needs-refresh" } as const;
  return { state, retry: () => load(owner) };
}

function validStanding(value: Standing): boolean {
  return value != null && typeof value.can_act === "boolean" && Number.isFinite(value.reliability);
}

function validRestrictions(value: Awaited<ReturnType<typeof fetchMyRestrictions>>): boolean {
  return Array.isArray(value?.items ?? value?.restrictions);
}

/** Подпись состояния спора — одинаковая на всех экранах. */
export function incidentStatusLabel(
  status: string,
  appText: (ru: string, ba: string) => string
): string {
  switch (status) {
    case "awaiting_response":
      return appText("Ждём объяснения", "Аңлатма көтәбеҙ");
    case "under_review":
      return appText("На разборе", "Ҡарала");
    case "appealed":
      return appText("Подана апелляция", "Ялыу бирелгән");
    case "resolved":
      return appText("Решение принято", "Ҡарар ҡабул ителде");
    case "closed":
      return appText("Закрыт миром", "Тыныслыҡ менән ябылды");
    default:
      return appText("Открыт", "Асыҡ");
  }
}

/** Мой ход? Обвинённый ещё не объяснился — значит ждут именно его. */
export function waitsForMe(i: Incident): boolean {
  if (i.type === DETOUR_TYPE) return canRespondToDetour(i) && !i.responded_at;
  return i.status === "awaiting_response" && i.my_role === "respondent";
}

function FairnessRefreshNotice({ message, onRefresh }: { message: string; onRefresh: () => void }) {
  const { appText } = useLang();
  return (
    <div className="act-card">
      <p className="act-card__text" role="status">{message}</p>
      <button type="button" className="btn-soft" aria-label={message} onClick={onRefresh}>
        {appText("Обновить", "Яңыртыу")}
      </button>
    </div>
  );
}

export default function FairnessCenterScreen() {
  const { status, user } = useAuth();
  if (status !== "authed" || !user) return <LoadingList count={2} />;
  return <FairnessCenterForUser key={user.id} user={user} />;
}

function FairnessCenterForUser({ user }: { user: FairnessUser }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const [confirmed, setConfirmed] = useState(() => ({ user, owner: matchingOwner(user.id) }));
  const mounted = useRef(false);
  const owner = confirmed.owner?.generation === generation && isAccountSession(confirmed.owner)
    ? confirmed.owner
    : null;

  const ownsScreen = useCallback((scope: FairnessOwner) => mounted.current && isAccountSession(scope), []);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useLayoutEffect(() => {
    // Смена сохранённых credentials не подтверждает пользователя и не запускает чтения.
    if (confirmed.user === user) return;
    const next = matchingOwner(user.id);
    if (!next || next.generation !== generation) return;

    setConfirmed({ user, owner: confirmed.owner?.generation === generation ? confirmed.owner : next });
  }, [confirmed, generation, user]);

  const standingRead = useFairnessRead(fetchStanding, validStanding, owner, ownsScreen);
  const incidentsRead = useFairnessRead(fetchMyIncidents, Array.isArray, owner, ownsScreen);
  const restrictionsRead = useFairnessRead(fetchMyRestrictions, validRestrictions, owner, ownsScreen);
  const standing = standingRead.state.status === "ready" ? standingRead.state.value : null;
  const incidents = incidentsRead.state.status === "ready" ? incidentsRead.state.value : [];
  const restrictions = restrictionsRead.state.status === "ready" ? restrictionsRead.state.value : null;
  const limits = restrictions?.items ?? restrictions?.restrictions ?? [];
  const supportNote = ru ? restrictions?.support_ru : restrictions?.support_ba;
  const supportLabel = typeof supportNote === "string" ? supportNote.trim() : "";

  const paused = standing ? !standing.can_act : false;
  const hasLimits = limits.length > 0;
  const standingWarning = paused || hasLimits;
  const standingHealthy = standing != null && !standingWarning && restrictionsRead.state.status === "ready";
  const showSupport = paused || hasLimits || restrictionsRead.state.status === "error";
  const waitingForMe = incidents.filter(waitsForMe).length;

  const header = (
    <SubHeader
      title={appText("Центр справедливости", "Ғәҙеллек үҙәге")}
      subtitle={appText("Твоё положение и разборы", "Хәлең һәм бәхәстәр")}
      onBack={() => navigate(-1)}
    />
  );

  if (!owner) return <>{header}<LoadingList count={2} /></>;

  return (
    <>
      {header}

      {standingRead.state.status === "needs-refresh" && (
        <FairnessRefreshNotice
          message={appText("Обнови состояние аккаунта", "Аккаунт хәлен яңырт")}
          onRefresh={standingRead.retry}
        />
      )}
      {standingRead.state.status === "loading" && <LoadingList count={2} />}
      {standingRead.state.status === "error" && (
        <ErrorState
          title={appText("Не получилось загрузить состояние аккаунта", "Аккаунт хәлен йөкләп булманы")}
          hint=""
          onRetry={standingRead.retry}
        />
      )}
      {standing && (
        <>
          {/* Моё положение */}
          <div className={"act-card" + (standingWarning ? " act-card--warn" : standingHealthy ? " act-card--mint" : "")}>
            <div className="act-card__title">
              {standingWarning ? <IconWarn size={18} /> : standingHealthy ? <IconCheck size={18} /> : <IconShield size={18} />}
              {paused
                ? appText("Аккаунт на паузе", "Аккаунт паузала")
                : hasLimits
                  ? appText("Есть ограничения", "Сикләүҙәр бар")
                  : standingHealthy
                    ? appText("Всё в порядке", "Бөтәһе лә тәртиптә")
                    : appText("Состояние аккаунта", "Аккаунт хәле")}
            </div>
            {(paused || standingHealthy) && (
              <p className="act-card__text" style={{ marginBottom: 0 }}>
                {paused
                  ? appText("Новые заказы пока недоступны", "Яңы заказдар әлегә юҡ")
                  : appText("С тобой спокойно ехать", "Һинең менән тыныс барырға")}
                {paused && standing.suspended_until && (
                  <>
                    <br />
                    {appText("До ", "")}
                    {formatWhen(standing.suspended_until, ru)}
                    {appText("", " ҡәҙәр")}
                  </>
                )}
                {paused && standing.suspend_reason && (
                  <>
                    <br />
                    {standing.suspend_reason}
                  </>
                )}
              </p>
            )}
          </div>
        </>
      )}

      {restrictionsRead.state.status === "needs-refresh" && (
        <FairnessRefreshNotice
          message={appText("Обнови ограничения", "Сикләүҙәрҙе яңырт")}
          onRefresh={restrictionsRead.retry}
        />
      )}
      {restrictionsRead.state.status === "loading" && <LoadingList count={1} />}
      {restrictionsRead.state.status === "error" && (
        <ErrorState
          title={appText("Не получилось загрузить ограничения", "Сикләүҙәрҙе йөкләп булманы")}
          hint=""
          onRetry={restrictionsRead.retry}
        />
      )}
      {/* Что именно ограничено и до когда — право знать причину */}
      {limits.map((r) => (
        <div key={r.kind + (r.until ?? "")} className="act-card act-card--warn">
          <div className="act-card__title">
            <IconWarn size={18} /> {ru ? r.title_ru : r.title_ba}
          </div>
          <p className="act-card__text" style={{ marginBottom: 0 }}>
            {ru ? r.note_ru : r.note_ba}
            {r.until && (
              <>
                <br />
                {appText("До ", "")}
                {formatWhen(r.until, ru)}
                {appText("", " ҡәҙәр")}
              </>
            )}
          </p>
        </div>
      ))}

      {/* Дверь для несогласного. Человеку, которому что-то запретили, нужен не только
          список запретов: без этой строки «Справедливость» читается как приговор. */}
      {showSupport && (
        <button
          type="button"
          className="btn-soft"
          style={{ width: "100%" }}
          onClick={() => { if (ownsScreen(owner)) navigate("/support"); }}
        >
          {supportLabel || appText("Написать в поддержку", "Ярдамға яҙырға")}
        </button>
      )}

      {standing && (
        <>
          {/* Надёжность — шкала */}
          <div className="money-total">
            <div className="money-total__label">{appText("Надёжность", "Ышаныслылыҡ")}</div>
            <div className="money-total__value">{standing.reliability}%</div>
            <div className="trust-progress" style={{ marginTop: 10 }}>
              <div
                className="earn-bar__fill"
                style={{ width: `${Math.max(4, Math.min(100, standing.reliability))}%`, height: 8 }}
              />
            </div>
            <div className="money-total__rows">
              <div className="info-row">
                <span className="info-row__k">{appText("Предупреждений", "Иҫкәртеү")}</span>
                <span className="info-row__v">{standing.warnings}</span>
              </div>
              <div className="info-row">
                <span className="info-row__k">{appText("Страйков", "Страйк")}</span>
                <span className="info-row__v">{standing.strikes}</span>
              </div>
              {standing.rating_shield && (
                <div className="info-row">
                  <span className="info-row__k">{appText("Щит рейтинга", "Рейтинг ҡалҡаны")}</span>
                  <span className="info-row__v">
                    <span className="badge badge--mint">
                      <IconShield size={12} /> {appText("Включён", "Ҡабыҙылған")}
                    </span>
                  </span>
                </div>
              )}
            </div>
          </div>
        </>
      )}

      {/* Мои разборы */}
      <h2 className="section-title">{appText("Мои разборы", "Минең бәхәстәр")}</h2>
      {incidentsRead.state.status === "needs-refresh" && (
        <FairnessRefreshNotice
          message={appText("Обнови разборы", "Бәхәстәрҙе яңырт")}
          onRefresh={incidentsRead.retry}
        />
      )}
      {incidentsRead.state.status === "loading" && <LoadingList count={1} />}
      {incidentsRead.state.status === "error" && (
        <ErrorState
          title={appText("Не получилось загрузить разборы", "Бәхәстәрҙе йөкләп булманы")}
          hint=""
          onRetry={incidentsRead.retry}
        />
      )}
      {incidentsRead.state.status === "ready" && (
        <>
          {waitingForMe > 0 && (
            <span className="bargain-turn bargain-turn--mine">
              {appText(`Ждут тебя: ${waitingForMe}`, `Һине көтә: ${waitingForMe}`)}
            </span>
          )}

          {incidents.length === 0 ? (
            <div className="state" style={{ paddingTop: 16 }}>
              <div className="state__icon">
                <IconCheck size={30} />
              </div>
              <h2>{appText("Споров нет", "Бәхәс юҡ")}</h2>
              <p>
                {appText(
                  "И пусть так и будет. Если что-то пойдёт не так — открой разбор с экрана поездки.",
                  "Шулай булһын. Берәй нәмә дөрөҫ бармаһа — сәфәр экранынан бәхәс ас."
                )}
              </p>
              <button type="button" className="btn-soft" onClick={incidentsRead.retry}>
                {appText("Обновить", "Яңыртыу")}
              </button>
            </div>
          ) : (
            <div className="list" style={{ marginTop: 10 }}>
              {incidents.map((i) => {
                const mine = waitsForMe(i);
                const disruption = i.type === LATE_DISRUPTION_TYPE;
                return (
                  <button
                    key={i.id}
                    type="button"
                    className="money-row"
                    style={{ width: "100%", textAlign: "left" }}
                    onClick={() => { if (ownsScreen(owner)) navigate(`/incidents/${i.id}`); }}
                  >
                    <div className="money-row__head">
                      <span className="money-row__route">
                        {i.booking_route || appText("Без маршрута", "Маршрутһыҙ")}
                      </span>
                      <span className={"badge " + (mine ? "badge--gold" : "badge--muted")}>
                        {incidentStatusLabel(i.status, appText)}
                      </span>
                      <span aria-hidden={true} style={{ display: "inline-flex", flexShrink: 0, alignSelf: "center" }}>
                        <IconChevron size={18} />
                      </span>
                    </div>
                    <div className="money-row__date">
                      {i.type === CHILD_RESTRAINT_TYPE ? appText(...CHILD_RESTRAINT_TITLE)
                        : disruption ? appText(...LATE_DISRUPTION_TITLE)
                        : i.type === DETOUR_TYPE
                          ? i.detour_context ? detourKindLabel(i.detour_context.kind, appText) : appText(...DETOUR_TITLE)
                        : i.my_role === "reporter"
                          ? appText(`Ты открыл · ${i.other_name}`, `Һин астың · ${i.other_name}`)
                          : appText(`Открыл ${i.other_name}`, `${i.other_name} асҡан`)}
                      {" · "}
                      {formatWhen(i.created_at, ru)}
                    </div>
                    {mine && (
                      <div className="money-row__foot">
                        <span className="badge badge--gold">
                          {appText(
                            "Твоя очередь: расскажи, как было",
                            "Һинең сират: нисек булғанын һөйлә"
                          )}
                        </span>
                      </div>
                    )}
                  </button>
                );
              })}
            </div>
          )}

          <p className="receipt__foot">
            {appText(
              "Разбор — это две версии одной истории. Мы читаем обе, прежде чем решить.",
              "Бәхәс — бер хәлдең ике версияһы. Ҡарар алдынан икеһен дә уҡыйбыҙ."
            )}
          </p>
        </>
      )}
    </>
  );
}
