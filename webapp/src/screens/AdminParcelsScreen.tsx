// ================================================================
//  Доставки посылок → /admin/parcels (RequireAdmin).
//  GET /admin/parcels — все заявки (контроль/поддержка) + плашка дохода
//  (собрано ₽ по доставленным + число доставленных). Активные — сверху.
//  Приватное (телефон получателя + код вручения) доступно админу для поддержки/споров.
//  Двуязычно, все состояния, тач-цели ≥48px.
// ================================================================
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import {
  fetchAdminParcels,
  releaseParcelCourier,
  adminCancelParcel,
  type AdminParcelsResponse,
  type ParcelsStatement,
} from "../api/admin";
import { ApiError, apiCommand, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import type { Parcel, ParcelCourierExpense, ParcelCourierExpenseReview } from "../api/parcels";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton } from "../components/States";
import { AdminFilterChips, AdminIntro, ListedEmpty, ListedError } from "../components/adminUi";
import { sizeLabel, StatusPillParcel } from "../components/parcelUi";
import { kopExactLabel } from "../utils/format";
import { IconBox, IconCheck, IconPin, IconProfile, IconWallet } from "../components/Icons";

type State = "loading" | "error" | "ready";
type CloseStatus = "returned" | "delivered" | "canceled";
type Account = NonNullable<ReturnType<typeof getAccountSession>>;
type CloseAttempt = {
  owner: Account;
  request: AbortController;
  reason: string;
  phase: "posting" | "unknown" | "checking" | "closed";
  observed?: Parcel["status"];
  problem?: "missing" | "error";
};

function isFinished(status: string) {
  return ["delivered", "canceled", "cancelled", "returned"].includes(status);
}

function readParcelStatus(value: unknown): Parcel["status"] | null {
  switch (value) {
    case "created":
    case "accepted":
    case "in_transit":
    case "returning":
    case "delivered":
    case "returned":
    case "canceled":
      return value;
    case "cancelled":
      return "canceled";
    default:
      return null;
  }
}

const FILTERS: { key: string; ru: string; ba: string }[] = [
  { key: "active", ru: "Активные", ba: "Әүҙем" },
  { key: "delivered", ru: "Доставлены", ba: "Тапшырылған" },
  { key: "canceled", ru: "Отменены", ba: "Кире алынған" },
  { key: "", ru: "Все", ba: "Барыһы" },
];

const ACTIVE_STATUSES = ["created", "accepted", "in_transit"];

/** Порядок сортировки: активные (в движении) сверху, затем завершённые/отменённые. */
function sortWeight(status: string): number {
  const i = ACTIVE_STATUSES.indexOf(status);
  if (i >= 0) return i; // 0..2 — активные по стадии
  if (status === "delivered") return 3;
  return 4; // canceled и прочее
}

export default function AdminParcelsScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminParcelsSession key={generation} generation={generation} />;
}

function AdminParcelsSession({ generation }: { generation: string }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();

  // Фильтр по состоянию есть только в вебе (в приложении — один список, активные сверху).
  const [filter, setFilter] = useState<string>("active");
  const [state, setState] = useState<State>("loading");
  const [parcels, setParcels] = useState<Parcel[]>([]);
  const [statement, setStatement] = useState<ParcelsStatement | null>(null);
  const [closeById, setCloseById] = useState(() => new Map<number, CloseAttempt>());
  const closeAttempts = useRef(new Map<number, CloseAttempt>());
  const currentParcels = useRef<Parcel[]>([]);
  const listRequest = useRef<AbortController | null>(null);
  const mounted = useRef(false);
  const live = useCallback(() => mounted.current && generation === getSessionGeneration(), [generation]);

  const load = useCallback(() => {
    if (!live()) return;
    listRequest.current?.abort();
    const request = new AbortController();
    listRequest.current = request;
    const current = () => live() && listRequest.current === request && !request.signal.aborted;
    setState("loading");
    fetchAdminParcels({ limit: 300, signal: request.signal })
      .then((res) => {
        if (!current()) return;
        currentParcels.current = res.parcels;
        setParcels(res.parcels);
        setStatement(res.statement);
        setState("ready");
      })
      .catch((e) => {
        if (!current() || e?.name === "AbortError") return;
        setState("error");
      });
  }, [live]);

  useEffect(() => {
    mounted.current = true;
    load();
    return () => {
      mounted.current = false;
      listRequest.current?.abort();
      closeAttempts.current.forEach(({ request }) => request.abort());
    };
  }, [load]);

  function trackClose(id: number, attempt: CloseAttempt | null) {
    const next = new Map(closeAttempts.current);
    if (attempt) next.set(id, attempt);
    else next.delete(id);
    closeAttempts.current = next;
    setCloseById(next);
  }

  function canAct(id: number) {
    return live() && !closeAttempts.current.has(id) &&
      currentParcels.current.some((row) => row.id === id && !isFinished(row.status));
  }

  function currentClose(id: number, attempt: CloseAttempt) {
    return live() && isAccountSession(attempt.owner) &&
      closeAttempts.current.get(id) === attempt && !attempt.request.signal.aborted;
  }

  async function closeParcel(id: number, status: CloseStatus, reason: string): Promise<boolean> {
    const owner = getAccountSession();
    if (!owner || owner.generation !== generation || !canAct(id)) return false;

    const attempt: CloseAttempt = { owner, reason, request: new AbortController(), phase: "posting" };
    trackClose(id, attempt);
    try {
      const reply = await apiCommand<{ ok?: boolean; status?: string } | null>(
        `/admin/parcels/${id}/close`, owner,
        {
          method: "POST",
          body: JSON.stringify({ status, reason: reason.trim() }),
          signal: attempt.request.signal,
          oneShot: true,
        },
      );
      if (!currentClose(id, attempt)) return false;
      if (reply?.ok === true && reply.status === status) {
        trackClose(id, { ...attempt, phase: "closed", observed: status });
        return true;
      }
    } catch (error) {
      if (!currentClose(id, attempt)) return false;
      if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 408) {
        trackClose(id, null);
        throw error;
      }
    }
    trackClose(id, { ...attempt, phase: "unknown" });
    return false;
  }

  async function checkClose(id: number) {
    const previous = closeAttempts.current.get(id);
    if (previous?.phase !== "unknown" || !currentClose(id, previous)) return;
    if (currentParcels.current.some((row) => row.id === id && isFinished(row.status))) return;

    const attempt: CloseAttempt = {
      ...previous, phase: "checking", request: new AbortController(), observed: undefined, problem: undefined,
    };
    trackClose(id, attempt);
    try {
      const reply = await apiCommand<AdminParcelsResponse | null>("/admin/parcels?limit=300", attempt.owner, {
        method: "GET", signal: attempt.request.signal, oneShot: true,
      });
      if (!currentClose(id, attempt)) return;
      if (!Array.isArray(reply?.parcels)) {
        trackClose(id, { ...attempt, phase: "unknown", problem: "error" });
        return;
      }
      const row = reply.parcels.find((item) => item?.id === id);
      if (!row) {
        trackClose(id, { ...attempt, phase: "unknown", problem: "missing" });
        return;
      }
      const observed = readParcelStatus(row.status);
      if (!observed) {
        trackClose(id, { ...attempt, phase: "unknown", problem: "error" });
        return;
      }
      trackClose(id, { ...attempt, observed, phase: isFinished(observed) ? "closed" : "unknown" });
    } catch {
      if (currentClose(id, attempt)) trackClose(id, { ...attempt, phase: "unknown", problem: "error" });
    }
  }

  const shown = useMemo(() => {
    let rows = parcels;
    if (filter === "active") rows = rows.filter((p) => ACTIVE_STATUSES.includes(p.status));
    else if (filter) rows = rows.filter((p) => p.status === filter);
    return [...rows].sort((a, b) => sortWeight(a.status) - sortWeight(b.status) || b.id - a.id);
  }, [parcels, filter]);

  return (
    <>
      <SubHeader title={appText("Посылки", "Бандеролдәр")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>
          {appText(
            "Все доставки посылок и собранный сбор Юлдаша. Видно только администратору.",
            "Бөтә бандероль илтеүҙәре һәм йыйылған Юлдаш сборы. Тик админға күренә."
          )}
        </AdminIntro>

        {/* ParcelStatementCard: три разных числа, и каждое означает ровно то, что написано. */}
        {statement && (
          <div className="pstatement">
            <div className="pstatement__head">
              <span className="pstatement__icon" aria-hidden><IconWallet size={26} /></span>
              <span className="pstatement__text">
                <small>{appText("Курьеры оплатили", "Курьерҙар түләне")}</small>
                <b>{kopExactLabel(statement.collected_fee_kop)}</b>
                <span>{appText(`Доставлено посылок: ${statement.delivered_count}`, `Тапшырылған бандеролдәр: ${statement.delivered_count}`)}</span>
              </span>
            </div>
            {((statement.owed_commission_kop ?? 0) > 0 || (statement.unbilled_fee_kop ?? 0) > 0) && (
              <>
                <hr className="pstatement__rule" />
                {(statement.owed_commission_kop ?? 0) > 0 && (
                  <div className="pstatement__row">
                    <span className="pstatement__label">
                      <strong>{appText("Ждём от курьеров", "Курьерҙарҙан көтәбеҙ")}</strong>
                      <small>{appText("начислено, ещё не оплачено", "иҫәпләнгән, әле түләнмәгән")}</small>
                    </span>
                    <b className="atext--warn">{kopExactLabel(statement.owed_commission_kop ?? 0)}</b>
                  </div>
                )}
                {(statement.unbilled_fee_kop ?? 0) > 0 && (
                  <div className="pstatement__row">
                    <span className="pstatement__label">
                      <strong>{appText("Сбор «по пути»", "«Юл ыңғайы» йыйымы")}</strong>
                      <small>{appText("выставить некому — это не выручка", "талап итер кеше юҡ — был килем түгел")}</small>
                    </span>
                    <b className="atext--muted">{kopExactLabel(statement.unbilled_fee_kop ?? 0)}</b>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        <AdminFilterChips
          label={appText("Фильтр посылок", "Бандероль фильтры")}
          options={FILTERS.map((f) => ({ key: f.key, label: appText(f.ru, f.ba) }))}
          value={filter}
          onChange={setFilter}
        />

        {state === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {state === "error" && <ListedError onRetry={() => load()} />}

        {state === "ready" && shown.length === 0 && (
          <ListedEmpty
            icon={<IconBox size={34} />}
            title={appText("Пока нет посылок", "Әлегә бандеролдәр юҡ")}
            subtitle={appText("Здесь появятся все отправленные посылки.", "Бында бөтә ебәрелгән бандеролдәр күренер.")}
          />
        )}

        {state === "ready" && shown.map((p, i) => (
          <ParcelAdminCard
            key={p.id}
            parcel={p}
            ru={ru}
            index={i}
            closeAttempt={closeById.get(p.id)}
            canAct={() => canAct(p.id)}
            onClose={(status, reason) => closeParcel(p.id, status, reason)}
            onCheckClose={() => void checkClose(p.id)}
            onReleased={load}
          />
        ))}
      </div>
    </>
  );
}

type ActionKind = "cancel" | "release" | "close";

function ParcelAdminCard({
  parcel: p,
  ru,
  index,
  closeAttempt,
  canAct,
  onClose,
  onCheckClose,
  onReleased,
}: {
  parcel: Parcel;
  ru: boolean;
  index: number;
  closeAttempt?: CloseAttempt;
  canAct: () => boolean;
  onClose: (status: CloseStatus, reason: string) => Promise<boolean>;
  onCheckClose: () => void;
  onReleased: () => void;
}) {
  const { appText } = useLang();
  /** Рычаги админа для зависшей доставки: три честных выхода, все с причиной для сторон. */
  const [action, setAction] = useState<ActionKind | null>(null);
  const [closeStatus, setCloseStatus] = useState<CloseStatus>("returned");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const status = isFinished(p.status) ? p.status : closeAttempt?.observed ?? p.status;
  const finished = isFinished(status);
  const canRelease = status === "accepted" && (p.courier_id ?? p.courier?.id) != null &&
    p.can_release_courier !== false;
  const delivered = p.status === "delivered" && status === "delivered" && p.delivered_at
    ? p.delivered_at.slice(0, 10) : "";
  const showCheck = closeAttempt && closeAttempt.phase !== "posting";

  function open(kind: ActionKind) {
    if (!canAct()) return;
    setAction(kind);
    if (kind === "close") setCloseStatus("returned");
    setReason("");
    setErr("");
  }
  async function confirm() {
    if (busy || !action || !canAct() || (action === "release" && !canRelease)) return;
    setBusy(true);
    setErr("");
    try {
      if (action === "cancel") await adminCancelParcel(p.id, reason.trim());
      else if (action === "release") await releaseParcelCourier(p.id, reason.trim());
      else if (!(await onClose(closeStatus, reason))) return;
      setAction(null);
      setReason("");
      onReleased();
    } catch (e) {
      setErr(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.")
      );
    } finally {
      setBusy(false);
    }
  }

  const title =
    action === "cancel"
      ? appText("Отменить доставку", "Илтеүҙе кире алыу")
      : action === "release"
        ? appText("Снять курьера", "Курьерҙы алыу")
        : appText("Закрыть доставку", "Илтеүҙе ябыу");
  const hint =
    action === "cancel"
      ? appText("Обе стороны получат причину. Комиссию за неоказанную услугу не берём.", "Ике яҡ та сәбәбен ала. Күрһәтелмәгән хеҙмәт өсөн комиссия алмайбыҙ.")
      : action === "release"
        ? appText("Посылка вернётся в общий список — её сможет взять другой курьер.", "Бандероль дөйөм исемлеккә ҡайта — уны башҡа курьер ала ала.")
        : appText(
            "Когда разобрались вне приложения. При «вернулась» и «отменена» комиссия обнуляется.",
            "Ҡулланманан тыш хәл ителгәс. «Ҡайтты» һәм «кире алынды» осрағында комиссия юҡҡа сыға."
          );

  return (
    <article className="acard" style={{ animationDelay: `calc(var(--cascade-in) * ${Math.min(index, 6)})` }}>
      <div className="acard__row">
        <span className="acard__route acard__grow">
          <IconPin size={16} />
          <strong>{p.from_city || "—"}</strong>
          <span>→</span>
          <strong>{p.to_city || "—"}</strong>
        </span>
        <StatusPillParcel status={status} />
      </div>
      <span className="acard__sub">{sizeLabel(p.size, ru) + (p.description ? `  ·  ${p.description}` : "")}</span>
      <div className="acard__row">
        <span className="acard__text acard__iconline acard__grow">
          <IconProfile size={15} /> {appText("Получатель: ", "Алыусы: ") + (p.receiver_name || "—")}
        </span>
        {p.courier_service_price_kop == null && p.price_kop > 0 &&
          <b className="acard__amount--green acard__caption">{kopExactLabel(p.price_kop)}</b>}
      </div>
      {p.courier_service_price_kop != null && (
        <div className="info-list">
          <AdminMoneyLine label={appText("Цена для отправителя", "Ебәреүсе өсөн хаҡ")} kop={p.price_kop} />
          {p.courier_service_price_kop !== p.price_kop && (
            <AdminMoneyLine label={appText("Стоимость услуги", "Хеҙмәт хаҡы")} kop={p.courier_service_price_kop} />
          )}
        </div>
      )}
      {p.courier_expense_review && <AdminCourierExpenses review={p.courier_expense_review} />}
      {/* Есть только в вебе: приватное для поддержки — телефон получателя и код вручения. */}
      {(p.receiver_phone || p.confirm_code) && (
        <small className="acard__date">
          {p.receiver_phone ? appText("Телефон: ", "Телефон: ") + p.receiver_phone : ""}
          {p.receiver_phone && p.confirm_code ? "  ·  " : ""}
          {p.confirm_code ? appText("Код вручения: ", "Тапшырыу коды: ") + p.confirm_code : ""}
        </small>
      )}
      {(p.courier || p.courier_id) && (
        <span className="acard__sub acard__iconline">
          <IconBox size={15} /> {appText("Курьер: ", "Курьер: ") + (p.courier?.name || `#${p.courier?.id ?? p.courier_id}`)}
        </span>
      )}
      {delivered && (
        <span className="atext atext--green acard__iconline">
          <IconCheck size={15} /> {appText(`Доставлена ${delivered}`, `${delivered} тапшырылды`)}
        </span>
      )}

      {err && <div className="auth__error">{err}</div>}

      {closeAttempt && showCheck && (
        <div className="settings-confirm settings-confirm--card">
          {closeAttempt.observed && (
            <strong>{appText("Текущий статус доставки", "Илтеүҙең хәҙерге торошо")}</strong>
          )}
          {!finished && (
            <>
              <span role="status">
                {appText(
                  "Закрытие пока не подтверждено. Проверь текущий статус.",
                  "Ябыу әле раҫланманы. Хәҙерге торошон тикшер.",
                )}
              </span>
              {closeAttempt.problem === "missing" && (
                <span>{appText("Посылка не найдена в загруженном списке.", "Бандероль йөкләнгән исемлектә юҡ.")}</span>
              )}
              {closeAttempt.problem === "error" && (
                <span>{appText("Не получилось проверить статус.", "Торошон тикшереп булманы.")}</span>
              )}
              {closeAttempt.reason.trim() && (
                <span>{appText("Причина: ", "Сәбәбе: ")}{closeAttempt.reason}</span>
              )}
              <button
                type="button"
                className="btn-ghost"
                onClick={onCheckClose}
                disabled={closeAttempt.phase === "checking"}
              >
                {appText("Проверить статус", "Торошон тикшереү")}
              </button>
            </>
          )}
        </div>
      )}

      {/* Рычаги — только пока доставка живая: закрытую трогать нечего. */}
      {!finished && !closeAttempt && action === null && (
        <>
          {canRelease && (
            <div className="acard__actions">
              <button type="button" className="btn-soft" onClick={() => open("release")}>
                {appText("Снять курьера", "Курьерҙы алыу")}
              </button>
            </div>
          )}
          <div className="acard__actions">
            <button type="button" className="btn-danger" onClick={() => open("cancel")}>
              {appText("Отменить", "Кире алыу")}
            </button>
          </div>
          <button type="button" className="abtn abtn--text abtn--muted" onClick={() => open("close")}>
            {appText("Закрыть вручную", "Ҡулдан ябыу")}
          </button>
        </>
      )}

      {!finished && !showCheck && action !== null && (action !== "release" || canRelease) && (
        /* AdminParcelActionDialog — в вебе карточкой внутри. */
        <div className="settings-confirm settings-confirm--card">
          <strong>{title}</strong>
          <span>{hint}</span>
          {action === "close" && (
            <div className="inc-resolve__choices" role="radiogroup">
              {(
                [
                  ["returned", appText("Вернулась отправителю", "Ебәреүсегә ҡайтты")],
                  ["delivered", appText("Всё-таки доставлена", "Барыбер тапшырылған")],
                  ["canceled", appText("Отменена", "Кире алынған")],
                ] as ["returned" | "delivered" | "canceled", string][]
              ).map(([k, label]) => (
                <button key={k} type="button" role="radio" aria-checked={closeStatus === k} disabled={busy} className={"choice-row choice-row--sm" + (closeStatus === k ? " is-on" : "")} onClick={() => setCloseStatus(k)}>
                  {closeStatus === k ? <IconCheck size={18} /> : <IconPin size={18} />} {label}
                </button>
              ))}
            </div>
          )}
          <label className="field">
            <span className="field__label">{appText("Причина (её увидят стороны)", "Сәбәбе (яҡтар күрәсәк)")}</span>
            <textarea className="field__input field__area" rows={2} value={reason} disabled={busy && action === "close"} onChange={(e) => setReason(e.target.value.slice(0, 200))} autoFocus />
          </label>
          <div className="settings-confirm__row">
            <button type="button" className="btn-ghost settings-confirm__muted" onClick={() => setAction(null)} disabled={busy}>
              {appText("Отмена", "Кире алыу")}
            </button>
            <button type="button" className="btn-ghost inc-resolve__save" onClick={confirm} disabled={busy}>
              {busy ? appText("…", "…") : appText("Подтвердить", "Раҫлау")}
            </button>
          </div>
        </div>
      )}
    </article>
  );
}

function AdminCourierExpenses({ review }: { review: ParcelCourierExpenseReview }) {
  const { appText } = useLang();

  function details(expense: ParcelCourierExpense, current: boolean) {
    const courier = expense.courier_id == null
      ? appText("Курьер неизвестен", "Курьер билдәһеҙ")
      : current
        ? appText("Текущий курьер", "Әлеге курьер") + " #" + expense.courier_id
        : appText("Прежний курьер", "Элекке курьер") + " #" + expense.courier_id;
    return (
      <>
        <div className="info-row"><strong className="acard__text">{courier}</strong></div>
        <AdminMoneyLine label={appText("Подача", "Килеү")} kop={expense.pickup_fee_kop} />
        <AdminMoneyLine
          label={appText("Учтённое ожидание", "Иҫәпләнгән көтөү")}
          kop={expense.waiting_sender_kop + expense.waiting_receiver_kop}
        />
        {expense.open_waiting_kop != null && expense.open_waiting_kop > 0 && (
          <AdminMoneyLine
            label={appText("Ожидание к моменту снятия", "Алыу мәленә көтөү")}
            kop={expense.open_waiting_kop}
          />
        )}
      </>
    );
  }

  return (
    <details className="acard__text">
      <summary className="btn-soft">{appText("Расходы курьеров", "Курьерҙарҙың сығымдары")}</summary>
      {review.released.map((expense) => (
        <div className="info-list" key={expense.id}>{details(expense, false)}</div>
      ))}
      {review.current && <div className="info-list">{details(review.current, true)}</div>}
    </details>
  );
}

function AdminMoneyLine({ label, kop }: { label: string; kop: number }) {
  return (
    <div className="info-row detour-fare-row">
      <span className="info-row__k">{label}</span>
      <span className="info-row__v">{kopExactLabel(kop)}</span>
    </div>
  );
}
