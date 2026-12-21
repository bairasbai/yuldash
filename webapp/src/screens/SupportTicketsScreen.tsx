// ================================================================
//  Поддержка Юлдаш → /support (RequireAuth).
//  Список обращений + «Новое обращение» (тема + текст → POST).
//  Бейдж непрочитанного (ждут ответа пользователя). Все состояния.
// ================================================================
import { useCallback, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import {
  createTicket,
  fetchTickets,
  type TicketListItem,
  type TicketThread,
} from "../api/support";
import { formatRelative } from "../utils/format";
import { SubHeader } from "./ConsentsScreen";
import { LoadingList } from "../components/States";
import { IconWarn, IconChat } from "../components/Icons";
import { track } from "../analytics";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  readSupportDraft, subscribeSupportDraft, supportFingerprint, updateSupportDraft, type SupportOwner,
} from "../utils/supportTicketDraft";

type Load = "loading" | "ok" | "error";
type TicketRow = Omit<TicketListItem, "created_at">;

function isTicketRow(value: unknown): value is TicketRow {
  if (!value || typeof value !== "object") return false;
  const ticket = value as Partial<TicketRow>;
  return typeof ticket.id === "number" && Number.isSafeInteger(ticket.id) && ticket.id > 0 &&
    typeof ticket.subject === "string" && (ticket.status === "open" || ticket.status === "closed") &&
    typeof ticket.last_message === "string" && (ticket.last_sender === "user" || ticket.last_sender === "admin") &&
    typeof ticket.unread === "boolean" && typeof ticket.updated_at === "string";
}


export default function SupportTicketsScreen() {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const { status, user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const userId = status === "authed" ? user?.id : undefined;
  const scope = useMemo(() => userId == null ? null : { userId, generation }, [userId, generation]);
  const mounted = useRef<SupportOwner | null>(null);
  const latestRead = useRef<AbortController | null>(null);
  const [list, setList] = useState<{ owner: SupportOwner; request: AbortController; state: Load; items: TicketRow[] }>();
  const state = list && list.owner === scope ? list.state : "loading";
  const items = list && list.owner === scope ? list.items : [];
  const draft = useSyncExternalStore(subscribeSupportDraft, () => readSupportDraft(scope));
  const { composing, subject, body, declined } = draft;
  const sending = draft.attempt !== null;
  const uncertain = draft.unknown.size > 0 || draft.unknownWithoutFingerprint;
  const blocked = draft.blockedRevision === draft.revision || draft.unknownWithoutFingerprint;
  const ownsView = useCallback(
    () => scope != null && mounted.current === scope && isAccountSession(scope),
    [scope],
  );

  const load = useCallback(() => {
    if (!scope || !ownsView()) return;
    latestRead.current?.abort();
    const controller = new AbortController();
    latestRead.current = controller;
    const ownsRead = () => ownsView() && latestRead.current === controller && !controller.signal.aborted;
    setList({ owner: scope, request: controller, state: "loading", items: [] });
    fetchTickets(controller.signal, scope.generation)
      .then((result) => {
        if (!ownsRead()) return;
        const rows: unknown = result?.items;
        if (Array.isArray(rows) && rows.every(isTicketRow)) {
          setList({ owner: scope, request: controller, state: "ok", items: rows });
        } else {
          setList({ owner: scope, request: controller, state: "error", items: [] });
        }
      })
      .catch(() => {
        if (ownsRead()) setList({ owner: scope, request: controller, state: "error", items: [] });
      });
  }, [ownsView, scope]);

  useLayoutEffect(() => {
    mounted.current = scope;
    return () => { mounted.current = null; };
  }, [scope]);

  useLayoutEffect(() => {
    load();
    return () => latestRead.current?.abort();
  }, [load, draft.listRevision]);

  function showCompose(open: boolean) {
    if (!scope || !ownsView()) return;
    updateSupportDraft(scope, current =>
      current.attempt || current.composeEpoch !== draft.composeEpoch || current.composing === open
        ? current
        : { ...current, composing: open, composeEpoch: current.composeEpoch + 1, declined: false });
  }

  function edit(field: "subject" | "body", value: string) {
    if (!scope || !ownsView()) return;
    updateSupportDraft(scope, current =>
      current.composing && current.composeEpoch === draft.composeEpoch && current[field] !== value
        ? { ...current, [field]: value, revision: current.revision + 1, declined: false }
        : current);
  }

  async function submit() {
    if (!scope || !ownsView()) return;
    const source = readSupportDraft(scope);
    const subject = source.subject.trim();
    const body = source.body.trim();
    if (!draft.composing || !source.composing || source.attempt || !body ||
        source.composeEpoch !== draft.composeEpoch || source.revision !== draft.revision ||
        source.blockedRevision === source.revision || source.unknownWithoutFingerprint) return;

    const attempt = { revision: source.revision, composeEpoch: source.composeEpoch };
    updateSupportDraft(scope, current => ({ ...current, attempt, declined: false }));
    const canStart = () => {
      const current = readSupportDraft(scope);
      return ownsView() && current.attempt === attempt && current.composing &&
        current.composeEpoch === attempt.composeEpoch && current.revision === attempt.revision;
    };
    const finish = (change: (current: ReturnType<typeof readSupportDraft>) => ReturnType<typeof readSupportDraft>) =>
      updateSupportDraft(scope, current => current.attempt === attempt ? change(current) : current);
    const unlock = () => finish(current => ({ ...current, attempt: null }));

    const fingerprint = await supportFingerprint(subject, body);
    if (!canStart()) { unlock(); return; }
    const unknown = readSupportDraft(scope).unknown;
    if (unknown.size > 0 && (!fingerprint || unknown.has(fingerprint))) {
      finish(current => ({ ...current, attempt: null, blockedRevision: current.revision }));
      return;
    }

    const rememberUnknown = () => finish(current => ({
      ...current,
      attempt: null,
      blockedRevision: attempt.revision,
      unknown: fingerprint ? new Set([...current.unknown, fingerprint]) : current.unknown,
      unknownWithoutFingerprint: current.unknownWithoutFingerprint || !fingerprint,
    }));
    let reachedWire = false;
    let ticket: TicketThread;
    try {
      ticket = await createTicket(subject, body, {
        generation: scope.generation,
        beforePost: () => {
          if (!canStart()) throw new DOMException("Support draft changed", "AbortError");
          reachedWire = true;
        },
      });
    } catch (error) {
      if (!reachedWire) unlock();
      else if (error instanceof ApiError && [401, 403, 422, 429].includes(error.status)) {
        finish(current => ({ ...current, attempt: null, declined: true }));
      } else rememberUnknown();
      return;
    }

    if (!ticket || !Number.isSafeInteger(ticket.id) || ticket.id <= 0 || ticket.subject !== subject ||
        !Array.isArray(ticket.messages) || ticket.messages[0]?.sender !== "user" || ticket.messages[0].body !== body) {
      rememberUnknown();
      return;
    }
    const current = readSupportDraft(scope);
    if (current.attempt !== attempt) return;
    const exactRevision = current.composeEpoch === attempt.composeEpoch && current.revision === attempt.revision;
    const openThread = exactRevision && ownsView();
    finish(draft => ({
      ...draft, attempt: null, declined: false,
      listRevision: draft.listRevision + (openThread ? 0 : 1),
      ...(exactRevision ? {
        composing: false, composeEpoch: draft.composeEpoch + 1, subject: "", body: "", revision: draft.revision + 1,
      } : {}),
    }));
    if (ownsView()) {
      try { track("support_ticket_create"); }
      catch { /* An analytics failure does not change a confirmed ticket. */ }
      if (openThread) navigate("/support/" + ticket.id);
    }
  }


  return (
    <>
      <SubHeader
        title={appText("Поддержка Юлдаш", "Юлдаш ярҙамы")}
        subtitle={appText("Мы рядом и поможем", "Беҙ янда, ярҙам итәбеҙ")}
        onBack={() => { if (ownsView()) navigate(-1); }}
      />

      {!composing && (
        <button
          type="button"
          className="btn-primary support-new"
          onClick={() => showCompose(true)}
        >
          {appText("Новое обращение", "Яңы мөрәжәғәт")}
        </button>
      )}

      {composing && (
        <div className="support-compose">
          <label className="field">
            <span className="field__label">{appText("Тема (по желанию)", "Тема (теләһәң)")}</span>
            <input
              className="field__input"
              value={subject}
              onChange={(e) => edit("subject", e.target.value)}
              maxLength={200}
              placeholder={appText("Например: оплата поездки", "Мәҫәлән: сәфәр түләүе")}
            />
          </label>
          <label className="field">
            <span className="field__label">{appText("Опиши вопрос", "Һорауыңды яҙ")}</span>
            <textarea
              className="field__input field__area"
              value={body}
              onChange={(e) => edit("body", e.target.value)}
              rows={4}
              maxLength={4000}
              placeholder={appText(
                "Расскажи, что случилось — мы во всём разберёмся.",
                "Ни булғанын яҙ — беҙ барыһын асыҡлайбыҙ."
              )}
            />
          </label>

          {uncertain && (
            <div className="auth__error">
              <p role="alert">{appText(
                "Не удалось подтвердить отправку. Проверь список обращений.",
                "Ебәреүҙе раҫлап булманы. Мөрәжәғәттәр исемлеген тикшер.",
              )}</p>
              <button type="button" className="btn-soft" onClick={load}>
                {appText("Обновить список", "Исемлекте яңыртырға")}
              </button>
            </div>
          )}
          {declined && <div className="auth__error" role="alert">
            {appText("Не получилось отправить. Попробуй ещё раз.", "Ебәреп булманы. Тағы ла ҡабатла.")}
          </div>}

          <div className="support-compose__actions">
            <button
              type="button"
              className="btn-soft"
              onClick={() => showCompose(false)}
              disabled={sending}
            >
              {appText("Отмена", "Баш тартыу")}
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={submit}
              disabled={body.trim().length < 1 || sending || blocked}
            >
              {sending
                ? appText("Отправляем…", "Ебәрәбеҙ…")
                : appText("Отправить", "Ебәреү")}
            </button>
          </div>
        </div>
      )}

      {state === "loading" && <LoadingList count={3} />}

      {state === "error" && (
        <div className="state" role="alert">
          <div className="state__icon state__icon--warn"><IconWarn size={34} /></div>
          <h2>{appText("Не удалось загрузить", "Йөкләп булманы")}</h2>
          <p>{appText("Проверь соединение и попробуй снова.", "Бәйләнеште тикшереп, ҡабат ҡара.")}</p>
          <button type="button" className="btn-primary" onClick={load}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}

      {state === "ok" && items.length === 0 && !composing && (
        <div className="state">
          <div className="state__icon"><IconChat size={34} /></div>
          <h2>{appText("Пока нет обращений", "Әлегә мөрәжәғәт юҡ")}</h2>
          <p>
            {appText(
              "Есть вопрос или что-то не работает? Напиши — ответим по-человечески.",
              "Һорауың бармы йәки эшләмәйме? Яҙ — кешеләрсә яуап бирәбеҙ."
            )}
          </p>
        </div>
      )}

      {state === "ok" && items.length > 0 && (
        <div className="support-list">
          {items.map((t) => (
            <button
              key={t.id}
              type="button"
              className="support-row"
              onClick={() => {
                if (ownsView() && list && list.request === latestRead.current && !list.request.signal.aborted) {
                  navigate("/support/" + t.id);
                }
              }}
            >
              <div className="support-row__main">
                <div className="support-row__top">
                  <span className="support-row__subject">
                    {t.subject || appText("Обращение", "Мөрәжәғәт")}
                  </span>
                  {t.status === "closed" ? (
                    <span className="badge badge--muted">{appText("Закрыто", "Ябылған")}</span>
                  ) : (
                    <span className="badge badge--mint">{appText("Открыто", "Асыҡ")}</span>
                  )}
                </div>
                <div className="support-row__last">
                  {t.last_sender === "admin" && (
                    <b>{appText("Поддержка: ", "Ярҙам: ")}</b>
                  )}
                  {t.last_message || appText("Нет сообщений", "Хәбәр юҡ")}
                </div>
                <div className="support-row__meta">{formatRelative(t.updated_at, ru)}</div>
              </div>
              {t.unread && <span className="notif-dot" aria-hidden />}
            </button>
          ))}
        </div>
      )}
    </>
  );
}
