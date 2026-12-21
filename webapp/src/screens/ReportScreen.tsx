// ================================================================
//  Пожаловаться → /report (RequireAuth). Форма жалобы на попутчика:
//  выбор кого (из тех, с кем была поездка — GET /reportable-users, или
//  предзаполнено ?user=&name= из профиля/поездки) + категория (§9,
//  закрытый перечень) + описание → POST /reports. Анонимно: цель не
//  видит автора. Опционально сразу заблокировать. Спасибо-состояние.
//  Все состояния; мягкая деградация 404/405 (до мержа release).
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { fetchDriverPublic } from "../api/driver";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { useLang } from "../i18n/lang";
import {
  blockUser,
  fetchReportableUsers,
  sendReport,
  type ReportableUser,
  type ReportCategory,
  type ReportCreated,
} from "../api/safety";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import { LoadingList, ErrorState } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconCheck, IconShield, IconCar } from "../components/Icons";
import { track } from "../analytics";

type Status = "loading" | "error" | "form" | "sent";

type ReportContext = { kind: "list" } | { kind: "user" | "booking" | "order"; id: number };
type ReportOwner = { userId: number; generation: string };
type ReportPhase = "ready" | "sending" | "unknown" | "sent";
type ReportDraft = {
  targetId: number | null;
  category: ReportCategory | null;
  reason: string;
  alsoBlock: boolean;
};

function readContext(params: URLSearchParams): ReportContext | null {
  if (params.has("booking") && params.has("order")) return null;
  const kind = params.has("booking") ? "booking" : params.has("order") ? "order" : params.has("user") ? "user" : null;
  if (!kind) return { kind: "list" };
  const values = params.getAll(kind);
  const value = values[0];
  if (values.length !== 1 || !value || !/^[1-9]\d*$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) ? { kind, id } : null;
}

const REPORT_STATUSES = new Set(["new", "reviewing", "resolved", "rejected"]);

function confirmsReport(reply: ReportCreated, category: ReportCategory): boolean {
  return !!reply && Number.isSafeInteger(reply.id) && reply.id > 0
    && reply.category === category && REPORT_STATUSES.has(reply.status)
    && typeof reply.created_at === "string" && Number.isFinite(Date.parse(reply.created_at));
}

function confirmsBlock(reply: unknown, owner: ReportOwner, target: number): boolean {
  return !!reply && typeof reply === "object" && "user_id" in reply && "blocked_user_id" in reply
    && reply.user_id === owner.userId && reply.blocked_user_id === target;
}

export default function ReportScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const { user, status } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const owner = useMemo(() => ({ userId: user?.id ?? 0, generation }), [user?.id, generation]);
  const { key } = useLocation();
  const [params] = useSearchParams();
  const context = readContext(params);

  if (status !== "authed" || !isAccountSession(owner)) return null;
  if (!context) {
    return (
      <>
        <SubHeader title={appText("Пожаловаться", "Зарланырға")} onBack={() => navigate(-1)} />
        <p className="danger-zone__err" role="alert">
          {appText(
            "Ссылка на жалобу недействительна. Открой форму из поездки или профиля.",
            "Зарланыу һылтанмаһы дөрөҫ түгел. Форманы сәфәрҙән йәки профилдән ас."
          )}
        </p>
      </>
    );
  }
  const id = context.kind === "list" ? null : context.id;
  return <ReportForm key={JSON.stringify([owner.userId, owner.generation, key, context.kind, id])}
    owner={owner} kind={context.kind} id={id} />;
}

function ReportForm({ owner, kind, id }: {
  owner: ReportOwner;
  kind: ReportContext["kind"];
  id: number | null;
}) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const bookingId = kind === "booking" ? id : null;
  const orderId = kind === "order" ? id : null;
  const prefillId = kind === "user" ? id : null;
  const hasContext = kind === "booking" || kind === "order";
  const [status, setStatus] = useState<Status>(kind === "list" ? "loading" : "form");
  const [people, setPeople] = useState<ReportableUser[]>([]);
  const [prefillName, setPrefillName] = useState("");
  const [draft, setDraft] = useState<ReportDraft>({
    targetId: prefillId, category: null, reason: "", alsoBlock: false,
  });
  const latestDraft = useRef(draft);
  const { targetId, category, reason, alsoBlock } = draft;
  const [shownReadFailure, setShownReadFailure] = useState<symbol | null>(null);
  const readFailure = useRef<symbol | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [blockStatus, setBlockStatus] = useState<"none" | "sending" | "unknown">("none");
  const room = useRef<AbortController | null>(null);
  const read = useRef<AbortController | null>(null);
  const phase = useRef<ReportPhase>("ready");

  const current = useCallback((controller: AbortController) =>
    room.current === controller && !controller.signal.aborted && isAccountSession(owner), [owner]);

  useLayoutEffect(() => {
    const controller = new AbortController();
    room.current = controller;
    return () => {
      room.current = null;
      controller.abort();
      read.current?.abort();
    };
  }, []);

  const categories: { key: ReportCategory; label: string }[] = useMemo(
    () => [
      { key: "rude", label: appText("Грубость", "Ҡупаллыҡ") },
      { key: "dangerous_driving", label: appText("Опасное вождение", "Хәүефле йөрөтөү") },
      { key: "safety_threat", label: appText("Угроза безопасности", "Именлеккә ҡурҡыныс") },
      { key: "price_fraud", label: appText("Обман с ценой", "Хаҡ менән алдау") },
      { key: "no_show", label: appText("Не приехал", "Килмәне") },
      { key: "dirty_car", label: appText("Грязная машина", "Бысраҡ машина") },
      { key: "late", label: appText("Опоздание", "Һуңланы") },
      { key: "other", label: appText("Другое", "Башҡа") },
    ],
    [appText]
  );

  const load = useCallback(async () => {
    const controller = room.current;
    if (!controller || !current(controller) || kind !== "list" || phase.current !== "ready") return;
    readFailure.current = null;
    setShownReadFailure(null);
    read.current?.abort();
    const list = new AbortController();
    read.current = list;
    const active = () => current(controller) && !list.signal.aborted && read.current === list
      && phase.current === "ready";
    setStatus("loading");
    try {
      const rows = await fetchReportableUsers(list.signal, owner.generation);
      if (!active()) return;
      if (!Array.isArray(rows) || !rows.every(person => person && Number.isSafeInteger(person.id)
        && person.id > 0 && typeof person.name === "string")) throw new Error("Invalid report recipients");
      setPeople(rows);
      setStatus("form");
    } catch (error) {
      if (!active()) return;
      if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
        setPeople([]);
        setStatus("form");
      } else {
        const failure = Symbol("report recipients");
        readFailure.current = failure;
        setShownReadFailure(failure);
        setStatus("error");
      }
    } finally {
      if (read.current === list) read.current = null;
    }
  }, [current, kind, owner.generation]);

  useEffect(() => {
    if (kind === "list") {
      void load();
      return;
    }
    const controller = room.current;
    if (!controller || prefillId == null || !current(controller)) return;
    void fetchDriverPublic(prefillId, controller.signal).then(driver => {
      if (current(controller) && driver?.id === prefillId && typeof driver.name === "string") {
        setPrefillName(driver.name.trim());
      }
    }).catch(() => {
      // The link still permits reporting. A verified name is needed only to offer blocking.
    });
  }, [current, kind, load, prefillId]);

  const selectedFromList = kind === "list" && people.some(person => person.id === targetId);
  const canBlock = targetId !== null && (selectedFromList || (prefillId !== null && prefillName !== ""));
  const canSend = category !== null && (hasContext || prefillId !== null || selectedFromList)
    && !submitting && !uncertain;
  const locked = submitting || uncertain;

  function editDraft(change: Partial<ReportDraft>) {
    if (phase.current !== "ready" || latestDraft.current.targetId !== targetId) return;
    const next = { ...latestDraft.current, ...change };
    latestDraft.current = next;
    setDraft(next);
  }

  function changeTarget(raw: string) {
    if (latestDraft.current !== draft) return;
    const choice = Number(raw);
    editDraft({ targetId: people.find(person => person.id === choice)?.id ?? null, alsoBlock: false });
  }

  async function submit() {
    const controller = room.current;
    if (!controller || !current(controller) || phase.current !== "ready" || latestDraft.current !== draft
      || !canSend || !category) return;
    const target = hasContext ? null : targetId;
    const blockTarget = alsoBlock && canBlock ? target : null;
    const body = { target_user_id: target, category, reason, booking_id: bookingId, order_id: orderId };
    let wireStarted = false;
    phase.current = "sending";
    setSubmitting(true);
    setError(null);
    try {
      const reply = await sendReport(body, {
        generation: owner.generation,
        signal: controller.signal,
        beforePost() {
          if (!current(controller) || phase.current !== "sending" || latestDraft.current !== draft) {
            throw new Error("Report draft changed");
          }
          wireStarted = true;
        },
      });
      if (!current(controller)) return;
      if (!confirmsReport(reply, category)) throw new Error("Unconfirmed report response");
    } catch (failure) {
      if (!current(controller)) return;
      const knownRefusal = failure instanceof ApiError && failure.status >= 400 && failure.status < 500
        && failure.status !== 408;
      if (wireStarted && !knownRefusal) {
        phase.current = "unknown";
        setUncertain(true);
        setError(appText("Не удалось подтвердить отправку. Черновик остался здесь.",
          "Ебәрелеүен раҫлап булманы. Ҡаралама бында ҡалды."));
      } else {
        phase.current = "ready";
        // A fresh render owns the retry, even when the visible draft is unchanged.
        editDraft({});
        setError(appText("Не получилось отправить жалобу. Проверь связь и попробуй ещё раз.",
          "Зарланыуҙы ебәреп булманы. Бәйләнеште тикшереп, ҡабат ҡара."));
      }
      setSubmitting(false);
      return;
    }

    phase.current = "sent";
    setSubmitting(false);
    setStatus("sent");
    try {
      track("report_create");
    } catch {
      // An analytics failure must not replace the confirmed result.
    }
    if (blockTarget == null || !current(controller)) return;
    setBlockStatus("sending");
    try {
      const result = await blockUser(blockTarget, {
        generation: owner.generation,
        signal: controller.signal,
        beforePost() {
          if (!current(controller) || phase.current !== "sent" || latestDraft.current !== draft) {
            throw new Error("Report consent changed");
          }
        },
      });
      if (current(controller)) {
        setBlockStatus(confirmsBlock(result, owner, blockTarget) ? "none" : "unknown");
      }
    } catch {
      if (current(controller)) setBlockStatus("unknown");
    }
  }

  // --- Спасибо-состояние ---
  if (status === "sent") {
    return (
      <>
        <SubHeader
          title={appText("Жалоба отправлена", "Зарланыу ебәрелде")}
          onBack={() => navigate("/settings")}
        />
        <div className="state state--big state--ok">
          <div className="state__icon"><IconShield size={34} /></div>
          <h2>{appText("Спасибо, что сказал", "Әйткәнең өсөн рәхмәт")}</h2>
          <p>
            {appText(
              "Мы разберёмся по-человечески. Жалоба анонимна — попутчик не узнает, кто её оставил.",
              "Кешеләрсә хәл итәбеҙ. Зарланыу аноним — юлдаш кем яҙғанын белмәй."
            )}
          </p>
          {blockStatus === "sending" && (
            <p role="status">{appText("Блокируем пользователя…", "Ҡулланыусыны блоклайбыҙ…")}</p>
          )}
          {blockStatus === "unknown" && (
            <p role="status">{appText(
              "Не удалось подтвердить блокировку. Проверь чёрный список в настройках.",
              "Блоклауҙы раҫлап булманы. Көйләүҙәрҙә ҡара исемлекте тикшер."
            )}</p>
          )}
          <button type="button" className="btn-primary" onClick={() => navigate("/settings")}>
            {appText("Готово", "Әҙер")}
          </button>
        </div>
      </>
    );
  }

  return (
    <>
      <SubHeader
        title={appText("Пожаловаться", "Зарланырға")}
        subtitle={appText("Анонимно и по-соседски", "Аноним һәм күршеләрсә")}
        onBack={() => navigate(-1)}
      />

      {status === "loading" && <LoadingList count={2} />}
      {status === "error" && <ErrorState onRetry={() => {
        if (shownReadFailure && readFailure.current === shownReadFailure) void load();
      }} />}

      {status === "form" && (
        <div className="form">
          {/* На кого жалоба */}
          {prefillId !== null ? (
            <div className="report-target">
              <span className="report-target__label">{appText("На кого", "Кемгә")}</span>
              <span className="report-target__name">{prefillName || appText("Водитель", "Йөрөтөүсе")}</span>
            </div>
          ) : hasContext ? (
            <div className="report-target">
              <span className="report-target__label">{appText("На кого", "Кемгә")}</span>
              <span className="report-target__name">
                {appText("Второй участник поездки", "Сәфәрҙең икенсе яғы")}
              </span>
            </div>
          ) : people.length === 0 ? (
            <div className="state" style={{ paddingTop: 8 }}>
              <div className="state__icon"><IconCar size={34} /></div>
              <h2>{appText("Пока не на кого жаловаться", "Хәҙергә зарланырға кем юҡ")}</h2>
              <p>
                {appText(
                  "Пожаловаться можно на попутчика, с которым уже была поездка. Как проедете вместе — здесь появится выбор.",
                  "Бергә сәфәр булған юлдашҡа зарланырға мөмкин. Бергә барғас — бында һайлау сыға."
                )}
              </p>
            </div>
          ) : (
            <label className="field">
              <span className="field__label">{appText("На кого жалоба", "Кемгә зарланыу")}</span>
              <select
                className="field__input"
                value={targetId ?? ""}
                disabled={locked}
                onChange={(e) => changeTarget(e.target.value)}
              >
                <option value="">{appText("Выбери попутчика", "Юлдашты һайла")}</option>
                {people.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
          )}

          {/* Категория и описание показываем, когда есть кому адресовать жалобу */}
          {(prefillId || hasContext || people.length > 0) && (
            <>
              <span className="field__label" style={{ marginTop: 4 }}>
                {appText("Что случилось", "Ни булды")}
              </span>
              <div className="opt-grid">
                {categories.map((c) => (
                  <button
                    key={c.key}
                    type="button"
                    className={"opt-chip" + (category === c.key ? " is-active" : "")}
                    disabled={locked}
                    onClick={() => editDraft({ category: c.key })}
                    aria-pressed={category === c.key}
                  >
                    {category === c.key && <IconCheck size={16} />}
                    {c.label}
                  </button>
                ))}
              </div>

              <label className="field">
                <span className="field__label">{appText("Опиши подробнее", "Тулыраҡ яҙ")}</span>
                <textarea
                  className="field__input field__area"
                  value={reason}
                  disabled={locked}
                  onChange={(e) => editDraft({ reason: e.target.value.slice(0, 1000) })}
                  placeholder={appText(
                    "Расскажи, что произошло — это поможет разобраться.",
                    "Ни булғанын яҙ — был хәл итергә ярҙам итә."
                  )}
                  rows={4}
                />
                <span className="field__hint">
                  {appText(
                    "Без оскорблений — просто по фактам. Жалоба анонимна.",
                    "Мыҫҡыллауһыҙ — тик факттар буйынса. Зарланыу аноним."
                  )}
                </span>
              </label>

              {canBlock && (
                <label className="list-row list-row--check">
                  <div className="list-row__main">
                    <div className="list-row__title">{appText("Заблокировать тоже", "Шулай уҡ блокларға")}</div>
                    <div className="list-row__sub">
                      {appText("Не показывать друг другу поездки", "Сәфәрҙәрҙе бер-береңә күрһәтмәҫкә")}
                    </div>
                  </div>
                  <input
                    type="checkbox"
                    className="checkbox"
                    checked={alsoBlock}
                    disabled={locked}
                    onChange={(e) => {
                      if (latestDraft.current === draft) editDraft({ alsoBlock: e.target.checked });
                    }}
                    aria-label={appText("Заблокировать тоже", "Шулай уҡ блокларға")}
                  />
                </label>
              )}

              {error && <div className="danger-zone__err" role="alert">{error}</div>}

              <button type="button" className="btn-primary" disabled={!canSend} onClick={() => void submit()}>
                {submitting
                  ? appText("Отправляем…", "Ебәрәбеҙ…")
                  : appText("Отправить жалобу", "Зарланыуҙы ебәрергә")}
              </button>
            </>
          )}
        </div>
      )}
    </>
  );
}
