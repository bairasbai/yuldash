// ================================================================
//  Обращения в поддержку → /admin/support (RequireAdmin).
//  GET  /admin/support/tickets?status=open|closed|all
//  GET  /admin/support/tickets/{id}
//  POST /admin/support/tickets/{id}/reply  — ответ уходит пушем человеку
//  POST /admin/support/tickets/{id}/close
//
//  Для такси и доставки поддержка — последняя инстанция при любой проблеме,
//  и тишина в ответ читается как «им всё равно». Поэтому отвечать нужно
//  отовсюду, а не только с телефона.
// ================================================================
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import {
  fetchAdminTickets,
  fetchAdminTicket,
  replyAdminTicket,
  closeAdminTicket,
  type AdminTicket,
  type TicketThread,
} from "../api/support";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton } from "../components/States";
import { AdminIntro, ListedEmpty, ListedError, NearbyChip } from "../components/adminUi";
import { IconCheck, IconChat, IconSend } from "../components/Icons";
import { formatWhen } from "../utils/format";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type State = "loading" | "error" | "ready";
type Filter = "open" | "closed" | "all";
type TicketOpening = { id: number; key: number };

export default function AdminSupportScreen() {
  const { user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminSupportForSession key={`${user?.id ?? ""}:${generation}`} generation={generation} />;
}

function AdminSupportForSession({ generation }: { generation: string }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();

  const [state, setState] = useState<State>("loading");
  const [filter, setFilter] = useState<Filter>("open");
  const [reloadKey, setReloadKey] = useState(0);
  const [tickets, setTickets] = useState<AdminTicket[]>([]);
  const [open, setOpen] = useState<{ opening: TicketOpening; thread: TicketThread } | null>(null);
  const selectedOpening = useRef<TicketOpening | null>(null);
  const nextOpeningKey = useRef(0);
  const mounted = useRef(true);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      selectedOpening.current = null;
    };
  }, []);

  useEffect(() => {
    if (!isCurrentSession()) return;
    const controller = new AbortController();
    setState("loading");
    fetchAdminTickets(filter, controller.signal)
      .then((list) => {
        if (controller.signal.aborted || !isCurrentSession()) return;
        setTickets(list);
        setState("ready");
      })
      .catch((e) => {
        if (controller.signal.aborted || e?.name === "AbortError" || !isCurrentSession()) return;
        setState("error");
      });
    return () => controller.abort();
  }, [filter, reloadKey, generation]);

  function isCurrentSession() {
    return mounted.current && generation === getSessionGeneration();
  }

  function isCurrentOpening(opening: TicketOpening) {
    return isCurrentSession() && selectedOpening.current === opening;
  }

  function clearOpening() {
    selectedOpening.current = null;
    setOpen(null);
  }

  async function openTicket(id: number) {
    if (!isCurrentSession()) return;
    const opening = { id, key: ++nextOpeningKey.current };
    selectedOpening.current = opening;
    setOpen(null);
    try {
      const thread = await fetchAdminTicket(id);
      if (isCurrentOpening(opening) && thread.id === id) setOpen({ opening, thread });
    } catch {
      /* не открылось — список остаётся на месте */
    }
  }

  // ---- Открытый тред ----
  if (open) {
    const { opening, thread } = open;
    return (
      <TicketThreadView
        key={opening.key}
        thread={thread}
        isCurrent={() => isCurrentOpening(opening)}
        onBack={() => {
          if (!isCurrentOpening(opening)) return;
          clearOpening();
          setReloadKey((key) => key + 1);
        }}
        onChange={(updated) => {
          if (isCurrentOpening(opening) && updated.id === opening.id) setOpen({ opening, thread: updated });
        }}
      />
    );
  }

  return (
    <>
      <SubHeader title={appText("Обращения", "Мөрәжәғәттәр")} onBack={() => {
        if (!isCurrentSession()) return;
        clearOpening();
        navigate(-1);
      }} />
      <div className="alist">
        <AdminIntro>
          {appText(
            "Человек написал и ждёт ответа. Ответ переоткрывает закрытое обращение — разговор продолжается, а не начинается заново.",
            "Кеше яҙған һәм яуап көтә. Яуап ябылған мөрәжәғәтте ҡабат аса — һөйләшеү дауам итә, яңынан башланмай."
          )}
        </AdminIntro>

        <div className="afilter-row" role="group" aria-label={appText("Фильтр обращений", "Мөрәжәғәт фильтры")}>
          {(
            [
              ["open", appText("Открытые", "Асыҡтар")],
              ["all", appText("Все", "Барыһы")],
              ["closed", appText("Закрытые", "Ябыҡтар")],
            ] as [Filter, string][]
          ).map(([k, label]) => (
            <NearbyChip key={k} icon={<IconChat size={15} />} label={label} active={filter === k} onClick={() => {
              if (k === filter) return;
              clearOpening();
              setFilter(k);
            }} />
          ))}
        </div>

        {state === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {state === "error" && (
          <ListedError message={appText("Не удалось загрузить. Проверь сеть.", "Йөкләп булманы. Селтәрҙе тикшер.")} onRetry={() => setReloadKey((key) => key + 1)} />
        )}

        {state === "ready" && tickets.length === 0 && (
          <ListedEmpty
            title={appText("Обращений нет", "Мөрәжәғәт юҡ")}
            subtitle={appText(
              "Никто не ждёт ответа. Загляни сюда позже — люди пишут не каждый день.",
              "Бер кем яуап көтмәй. Һуңыраҡ кил — кешеләр һәр көн яҙмай."
            )}
          />
        )}

        {state === "ready" &&
          tickets.map((t) => {
            // «Последним написал человек» и есть признак «ждёт нас». Статус open тут мало
            // говорит: открытым остаётся и тикет, где мы уже ответили.
            const waitsUs = t.status === "open" && t.last_sender === "user";
            return (
              <button
                key={t.id}
                type="button"
                className={"acard acard--btn" + (waitsUs ? " acard--waits" : "")}
                onClick={() => void openTicket(t.id)}
              >
                <span className="acard__row">
                  <strong className="acard__title">{t.user_name || appText("Без имени", "Исемһеҙ")}</strong>
                  {waitsUs ? (
                    <span className="atext atext--green">{appText("ждёт ответа", "яуап көтә")}</span>
                  ) : t.status === "closed" ? (
                    <small className="acard__date">{appText("закрыто", "ябылған")}</small>
                  ) : null}
                </span>
                {t.subject && <span className="acard__text">{t.subject}</span>}
                <span className="acard__sub">{t.last_message}</span>
                {t.updated_at && <small className="acard__date">{formatWhen(t.updated_at, ru)}</small>}
              </button>
            );
          })}
      </div>
    </>
  );
}

// ----------------------------- Один тред -----------------------------
/** Тред: тема 19 Bold, сообщения карточками (наши — на подложке попутки), поле ответа, «Ответить» и «Закрыть». */
function TicketThreadView({
  thread,
  isCurrent,
  onBack,
  onChange,
}: {
  thread: TicketThread;
  isCurrent: () => boolean;
  onBack: () => void;
  onChange: (t: TicketThread) => void;
}) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const [text, setText] = useState("");
  const draftRevision = useRef(0);
  const changingThread = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function send() {
    const t = text.trim();
    if (!t || changingThread.current || !isCurrent()) return;
    changingThread.current = true;
    const revision = draftRevision.current;
    setBusy(true);
    setError(null);
    try {
      const updated = await replyAdminTicket(thread.id, t);
      if (!isCurrent()) return;
      if (updated.id !== thread.id) throw new TypeError("Invalid support ticket response");
      onChange(updated);
      if (draftRevision.current === revision) setText("");
    } catch (e) {
      if (!isCurrent()) return;
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не отправилось. Проверь сеть.", "Ебәрелмәне. Селтәрҙе тикшер.")
      );
    } finally {
      changingThread.current = false;
      if (isCurrent()) setBusy(false);
    }
  }

  async function close() {
    if (changingThread.current || !isCurrent()) return;
    changingThread.current = true;
    setBusy(true);
    try {
      const updated = await closeAdminTicket(thread.id);
      if (isCurrent()) onChange(updated);
    } catch {
      /* уже закрыт — не беда */
    } finally {
      changingThread.current = false;
      if (isCurrent()) setBusy(false);
    }
  }

  return (
    <>
      <SubHeader title={appText("Обращение", "Мөрәжәғәт")} onBack={onBack} />
      <div className="alist">
        <h2 className="athread__subject">{thread.subject || appText("Без темы", "Темаһыҙ")}</h2>
        {thread.messages.map((m) => {
          const mine = m.sender === "admin";
          return (
            <div key={m.id} className={"amsg" + (mine ? " amsg--mine" : "")}>
              <small className="amsg__who">{mine ? appText("Поддержка", "Ярҙам хеҙмәте") : appText("Человек", "Кеше")}</small>
              <p>{m.body}</p>
              {m.created_at && <small className="acard__date">{formatWhen(m.created_at, ru)}</small>}
            </div>
          );
        })}

        {error && <div className="auth__error">{error}</div>}

        <textarea
          className="field__input field__area"
          value={text}
          onChange={(e) => {
            draftRevision.current += 1;
            setText(e.target.value.slice(0, 4000));
          }}
          placeholder={appText("Ответ человеку", "Кешегә яуап")}
          aria-label={appText("Ответ", "Яуап")}
          rows={3}
        />
        <div className="acard__actions">
          <button type="button" className="abtn abtn--48" onClick={() => void send()} disabled={busy || !text.trim()}>
            <IconSend size={18} /> {appText("Ответить", "Яуап биреү")}
          </button>
          <button type="button" className="abtn abtn--48 abtn--outline" onClick={close} disabled={busy || thread.status === "closed"}>
            <IconCheck size={18} /> {appText("Закрыть", "Ябыу")}
          </button>
        </div>
        <small className="acard__date">
          {appText(
            "Закрытие не запрещает человеку написать снова: его ответ откроет обращение обратно.",
            "Ябыу кешегә ҡабат яҙырға ҡамасауламай: уның яуабы мөрәжәғәтте кире аса."
          )}
        </small>
      </div>
    </>
  );
}
