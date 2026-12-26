// ================================================================
//  Тред обращения → /support/:id (RequireAuth).
//  Сообщения пузырями (user справа, поддержка слева). Ввод + отправка,
//  «Закрыть обращение». Закрытый — можно снова написать (бэк
//  переоткрывает). Все состояния: загрузка / ошибка / 404.
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import {
  closeTicket,
  fetchTicket,
  sendTicketMessage,
  type TicketThread,
} from "../api/support";
import { formatRelative } from "../utils/format";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { supportFingerprint, type SupportOwner } from "../utils/supportTicketDraft";
import { SubHeader } from "./ConsentsScreen";
import { IconArrow } from "../components/Icons";
import { YuChat, YuSupport } from "../components/BrandIcons";

type Load = "loading" | "ok" | "error" | "missing";
type Thread = Pick<TicketThread, "id" | "subject" | "status" | "messages">;
type View = { state: Load; thread: Thread | null };
type Command = "send" | "close";
type Notice = "sendUnknown" | "closeUnknown" | "sendDeclined" | "closeDeclined";

function checkedThread(value: unknown, id: number): Thread | null {
  if (!value || typeof value !== "object") return null;
  const thread = value as Partial<Thread>;
  if (thread.id !== id || typeof thread.subject !== "string" ||
      (thread.status !== "open" && thread.status !== "closed") || !Array.isArray(thread.messages)) return null;

  const ids = new Set<number>();
  for (const message of thread.messages) {
    if (!message || !Number.isSafeInteger(message.id) || message.id <= 0 || ids.has(message.id) ||
        (message.sender !== "user" && message.sender !== "admin") ||
        typeof message.body !== "string" || typeof message.created_at !== "string") return null;
    ids.add(message.id);
  }
  return { id, subject: thread.subject, status: thread.status, messages: thread.messages };
}

export default function SupportTicketScreen() {
  const { id: rawId } = useParams();
  const number = Number(rawId);
  const id = rawId && /^[1-9]\d*$/.test(rawId) && Number.isSafeInteger(number) ? number : null;
  const { status, user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const userId = status === "authed" ? user?.id : undefined;
  const owner = useMemo(() => userId != null ? { userId, generation } : null, [userId, generation]);
  return <SupportTicketContent key={generation + ":" + userId + ":" + id} id={id} owner={owner} />;
}

function SupportTicketContent({ id, owner }: { id: number | null; owner: SupportOwner | null }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const mounted = useRef<AbortController | null>(null);
  const reading = useRef<AbortController | null>(null);
  const command = useRef<{ epoch: number } | null>(null);
  const commandEpoch = useRef(0);
  const [renderedCommandEpoch, setRenderedCommandEpoch] = useState(0);
  const currentView = useRef<View>({ state: id === null ? "missing" : "loading", thread: null });
  const [view, setView] = useState(currentView.current);
  const { state, thread } = view;
  const currentDraft = useRef({ text: "", revision: 0 });
  const [draft, setDraft] = useState(currentDraft.current);
  const { text } = draft;
  const [busy, setBusy] = useState<Command | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const unknownReplies = useRef(new Set<string>());
  const fingerprintUnavailable = useRef(false);
  const [unknownWithoutFingerprint, setUnknownWithoutFingerprint] = useState(false);
  const [blockedRevision, setBlockedRevision] = useState<number | null>(null);
  const commandNeedsRead = useRef(false);
  const [waitingCommandCheck, setWaitingCommandCheck] = useState(false);
  const endRef = useRef<HTMLDivElement | null>(null);

  const live = useCallback(() =>
    mounted.current !== null && !mounted.current.signal.aborted && owner !== null && isAccountSession(owner), [owner]);
  const publish = useCallback((next: View) => {
    currentView.current = next;
    setView(next);
  }, []);
  const stopRead = useCallback(() => {
    const old = reading.current;
    reading.current = null;
    old?.abort();
  }, []);

  const load = useCallback((quiet = false) => {
    if (id === null || !owner || !live() || command.current || reading.current) return;
    if (quiet && (currentView.current.state !== "ok" || commandNeedsRead.current)) return;
    stopRead();
    const controller = new AbortController();
    reading.current = controller;
    const ownsRead = () => live() && reading.current === controller && !controller.signal.aborted;
    if (!quiet && currentView.current.state !== "ok") publish({ state: "loading", thread: null });
    fetchTicket(id, controller.signal, owner, async () => ownsRead())
      .then(value => {
        if (!ownsRead()) return;
        const next = checkedThread(value, id);
        if (!next) {
          if (!quiet) publish({ state: "error", thread: null });
          return;
        }
        if (!quiet && commandNeedsRead.current) {
          commandNeedsRead.current = false;
          setWaitingCommandCheck(false);
          setNotice(previous => previous === "closeUnknown" ? null : previous);
        }
        publish({ state: "ok", thread: next });
      })
      .catch(error => {
        if (!ownsRead()) return;
        if (error instanceof ApiError && error.status === 404) publish({ state: "missing", thread: null });
        else if (!quiet) publish({ state: "error", thread: null });
      })
      .finally(() => {
        if (reading.current === controller) reading.current = null;
      });
  }, [id, owner, live, publish, stopRead]);

  useLayoutEffect(() => {
    const lifetime = new AbortController();
    mounted.current = lifetime;
    load();
    return () => {
      mounted.current = null;
      lifetime.abort();
      stopRead();
    };
  }, [load, stopRead]);

  useEffect(() => {
    if (state !== "ok" || id === null) return;
    const timer = window.setInterval(() => load(true), 8000);
    return () => window.clearInterval(timer);
  }, [state, id, load]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [thread?.messages.length]);

  function replaceText(text: string) {
    const next = { text, revision: currentDraft.current.revision + 1 };
    currentDraft.current = next;
    setDraft(next);
  }

  function changeText(text: string) {
    if (!live() || currentView.current.state !== "ok" || currentDraft.current !== draft) return;
    replaceText(text);
  }

  function manualRead() {
    if (currentView.current === view) load();
  }

  async function write(kind: Command) {
    const source = currentView.current;
    const typed = currentDraft.current;
    const lifetime = mounted.current;
    const sending = kind === "send";
    const body = typed.text.trim();
    if (id === null || !owner || !lifetime || !live() || command.current || commandNeedsRead.current ||
        renderedCommandEpoch !== commandEpoch.current || !source.thread || view !== source || source.state !== "ok") return;
    if (sending && (draft !== typed || !body || blockedRevision === typed.revision || fingerprintUnavailable.current)) return;
    if (!sending && source.thread.status !== "open") return;

    const attempt = { epoch: renderedCommandEpoch };
    command.current = attempt;
    stopRead();
    setBusy(kind);
    setNotice(null);
    const ours = () => live() && mounted.current === lifetime && command.current === attempt &&
      commandEpoch.current === attempt.epoch;
    const canSend = () => ours() && currentView.current === source && (!sending || currentDraft.current === typed);
    let fingerprint: string | undefined;
    let reachedWire = false;

    function unknown() {
      commandNeedsRead.current = true;
      setWaitingCommandCheck(true);
      if (sending) {
        if (fingerprint) unknownReplies.current.add(fingerprint);
        else {
          fingerprintUnavailable.current = true;
          setUnknownWithoutFingerprint(true);
        }
        setBlockedRevision(typed.revision);
        setNotice("sendUnknown");
      } else {
        setNotice("closeUnknown");
      }
    }

    try {
      if (sending) fingerprint = await supportFingerprint("", body);
      if (!canSend()) return;
      if (sending && unknownReplies.current.size && (!fingerprint || unknownReplies.current.has(fingerprint))) {
        setBlockedRevision(typed.revision);
        setNotice("sendUnknown");
        return;
      }

      const options = {
        generation: owner.generation, signal: lifetime.signal,
        beforePost: () => {
          if (!canSend()) throw new DOMException("Support thread changed", "AbortError");
          reachedWire = true;
        },
      };
      const response = sending ? await sendTicketMessage(id, body, options) : await closeTicket(id, options);
      if (!ours()) return;
      const exact = checkedThread(response, id);
      if (!exact) { unknown(); return; }
      if (sending) {
        const previousIds = new Set(source.thread.messages.map(message => message.id));
        if (!exact.messages.some(message => message.sender === "user" && message.body === body && !previousIds.has(message.id))) {
          unknown();
          return;
        }
        if (currentDraft.current === typed) replaceText("");
      } else if (exact.status !== "closed") {
        unknown();
        return;
      }
      publish({ state: "ok", thread: exact });
    } catch (error) {
      if (!ours() || !reachedWire) return;
      if (error instanceof ApiError && error.status === 404) publish({ state: "missing", thread: null });
      else if (error instanceof ApiError && [401, 403, 422, 429].includes(error.status)) {
        setNotice(sending ? "sendDeclined" : "closeDeclined");
      } else unknown();
    } finally {
      if (ours()) {
        commandEpoch.current += 1;
        command.current = null;
        setRenderedCommandEpoch(commandEpoch.current);
        setBusy(null);
      }
    }
  }


  if (state === "missing") {
    return (
      <>
        <SubHeader
          title={appText("Обращение", "Мөрәжәғәт")}
          onBack={() => navigate("/support")}
        />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon">
            <YuChat size={36} />
          </div>
          <h2>{appText("Обращение не найдено", "Мөрәжәғәт табылманы")}</h2>
          <p>{appText("Возможно, оно было удалено.", "Бәлки, ул юйылған.")}</p>
          <button type="button" className="btn-primary" onClick={() => navigate("/support")}>
            {appText("К списку обращений", "Мөрәжәғәттәр исемлегенә")}
          </button>
        </div>
      </>
    );
  }

  if (state === "error") {
    return (
      <>
        <SubHeader title={appText("Обращение", "Мөрәжәғәт")} onBack={() => navigate(-1)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon state__icon--warn">
            <YuSupport size={34} />
          </div>
          <h2>{appText("Не удалось загрузить", "Йөкләп булманы")}</h2>
          <p>{appText("Проверь соединение и попробуй снова.", "Бәйләнеште тикшереп, ҡабат ҡара.")}</p>
          <button type="button" className="btn-primary" onClick={manualRead}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      </>
    );
  }

  const closed = thread?.status === "closed";

  return (
    <>
      <SubHeader
        title={thread?.subject || appText("Обращение", "Мөрәжәғәт")}
        subtitle={
          closed
            ? appText("Закрыто · можно написать снова", "Ябылған · ҡабат яҙып була")
            : appText("Поддержка Юлдаш", "Юлдаш ярҙамы")
        }
        onBack={() => navigate("/support")}
      />

      {state === "loading" ? (
        <div className="center-fill" role="status" aria-live="polite">
          <div className="spinner" aria-hidden />
          <p>{appText("Загружаем…", "Йөкләйбеҙ…")}</p>
        </div>
      ) : (
        <div className="chat chat--full">
          <div className="chat__body">
            {thread && thread.messages.length === 0 && (
              <p className="chat__empty">
                {appText("Здесь появится переписка с поддержкой.", "Бында ярҙам менән яҙышыу күренәсәк.")}
              </p>
            )}
            {thread?.messages.map((m) => {
              const mine = m.sender === "user";
              return (
                <div key={m.id} className={"bubble" + (mine ? " bubble--mine" : "")}>
                  {m.sender === "admin" && (
                    <span className="bubble__admin">{appText("Поддержка", "Ярҙам")}</span>
                  )}
                  {m.body}
                  <span className="bubble__time">{formatRelative(m.created_at, ru)}</span>
                </div>
              );
            })}
            <div ref={endRef} />
          </div>

          {!closed && thread && thread.messages.length > 0 && (
            <button type="button" className="link-btn support-close" onClick={() => void write("close")} disabled={busy !== null || waitingCommandCheck}>
              {busy === "close"
                ? appText("Закрываем…", "Ябабыҙ…")
                : appText("Закрыть обращение", "Мөрәжәғәтте ябырға")}
            </button>
          )}

          {notice && (
            <div className="auth__error">
              <p role="alert">{
                notice === "sendUnknown" ? appText("Отправка не подтверждена.", "Ебәреү раҫланманы.") :
                notice === "closeUnknown" ? appText("Закрытие не подтверждено.", "Ябыу раҫланманы.") :
                notice === "sendDeclined" ? appText("Не удалось отправить сообщение.", "Хәбәрҙе ебәреп булманы.") :
                appText("Не удалось закрыть обращение.", "Мөрәжәғәтте ябып булманы.")
              }</p>
              {(notice === "sendUnknown" || notice === "closeUnknown") && (
                <button type="button" className="btn-soft" onClick={manualRead} disabled={busy !== null}>
                  {appText("Проверить переписку", "Хатлашыуҙы тикшерергә")}
                </button>
              )}
            </div>
          )}


          <div className="chat__input">
            <input
              value={text}
              onChange={(e) => changeText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void write("send");
              }}
              placeholder={
                closed
                  ? appText("Написать снова…", "Ҡабат яҙырға…")
                  : appText("Сообщение…", "Хәбәр…")
              }
              aria-label={appText("Сообщение", "Хәбәр")}
            />
            <button
              type="button"
              onClick={() => void write("send")}
              disabled={busy !== null || waitingCommandCheck || !text.trim() || blockedRevision === draft.revision || unknownWithoutFingerprint}
              aria-label={appText("Отправить", "Ебәреү")}
            >
              <IconArrow size={20} />
            </button>
          </div>
        </div>
      )}
    </>
  );
}
