// ================================================================
//  Чат такси-заказа (пассажир ↔ водитель). RequireAuth →
//  /taxi-chat/:orderId (зеркало chat.py: /instant/orders/{id}/messages
//  + WS /ws/instant/{id}/chat).
//
//  Запись: активный заказ либо открытое окно «Забыл вещь?».
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { ApiError } from "../api/client";
import {
  fetchOrderMessages,
  sendOrderMessageRest,
  openOrderChat,
  type ChatMessage,
} from "../api/chat";
import { fetchInstantOrder, type InstantOrder } from "../api/instant";
import { taxiChatCanWrite, taxiChatDeadline } from "../utils/taxiChatWriteWindow";
import { SubHeader } from "./ConsentsScreen";
import { ChatPhotoButton, ChatMessageBody } from "../components/ChatPhoto";
import { ChatVoiceButton, VoiceBubble } from "../components/ChatVoice";
import { IconArrow } from "../components/Icons";
import { YuChat } from "../components/BrandIcons";
import QuickReplies from "../components/QuickReplies";
import { ChatFlagPlate, ChatSafetyDisclaimer } from "../components/ChatSafety";

export default function InstantChatScreen() {
  const { user } = useAuth();
  const { orderId } = useParams();
  const id = Number(orderId);
  const myId = user?.id ?? -1;
  return <InstantChat key={`${myId}:${id}`} id={id} myId={myId} />;
}

function InstantChat({ id, myId }: { id: number; myId: number }) {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [order, setOrder] = useState<InstantOrder | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [live, setLive] = useState(false);
  /** Вложение (голосовое или фото) не ушло — говорим об этом человеку. */
  const [attachNote, setAttachNote] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [noChat, setNoChat] = useState(false); // чат ещё не открыт (до accept)
  const endRef = useRef<HTMLDivElement | null>(null);
  const chatRef = useRef<ReturnType<typeof openOrderChat> | null>(null);
  const restSending = useRef(false);
  const deadline = taxiChatDeadline(order?.status, order?.lost_item_until);
  const [deadlineTick, setDeadlineTick] = useState(0);
  useEffect(() => {
    if (deadline === null) return;
    const remaining = deadline - Date.now();
    if (remaining <= 0) return;
    const timer = window.setTimeout(() => setDeadlineTick((value) => value + 1), Math.min(remaining, 15_000));
    return () => window.clearTimeout(timer);
  }, [deadline, deadlineTick]);

  const upsert = useCallback((m: ChatMessage) => {
    setMessages((prev) => (prev.some((x) => x.id === m.id) ? prev : [...prev, m]));
  }, []);

  // Обновляем и завершённый заказ: окно может открыть второй участник.
  useEffect(() => {
    if (!id) return;
    const ac = new AbortController();
    let timer: number | undefined;
    async function refresh() {
      try {
        const next = await fetchInstantOrder(id, ac.signal);
        if (ac.signal.aborted) return;
        setOrder(next);
        if (next.status !== "done" && !taxiChatCanWrite(next.status, null, 0)) return;
      } catch {
        if (ac.signal.aborted) return;
      }
      timer = window.setTimeout(refresh, 15_000);
    }
    void refresh();
    return () => {
      ac.abort();
      window.clearTimeout(timer);
    };
  }, [id]);

  // История + WS.
  useEffect(() => {
    if (!id) return;
    let alive = true;
    fetchOrderMessages(id)
      .then((list) => {
        if (alive) {
          setMessages(list);
          setLoaded(true);
        }
      })
      .catch((e) => {
        if (!alive) return;
        // 409 = чат ещё не открыт (до accept) / история закрыта.
        if (e instanceof ApiError && e.status === 409) setNoChat(true);
        setLoaded(true);
      });

    const chat = openOrderChat(id, {
      onMessage: upsert,
      onOpen: () => setLive(true),
      onClose: () => setLive(false),
      onError: () => setLive(false),
    });
    chatRef.current = chat;
    return () => {
      alive = false;
      chat.close();
      chatRef.current = null;
    };
  }, [id, upsert]);

  // Поллинг-фолбэк без живого WS.
  useEffect(() => {
    if (live || !loaded || noChat) return;
    const iv = window.setInterval(() => {
      fetchOrderMessages(id)
        .then(setMessages)
        .catch(() => {});
    }, 7000);
    return () => window.clearInterval(iv);
  }, [live, loaded, noChat, id]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const canWrite = () => taxiChatCanWrite(order?.status, deadline, Date.now());
  const readOnly = !canWrite();
  const lostItemChat = order?.status === "done";
  const unconfirmedMessage = appText(
    "Не удалось подтвердить отправку. Проверь историю.",
    "Ебәреүҙе раҫлап булманы. Яҙышыу тарихын тикшер.",
  );
  const peer =
    order?.role === "driver"
      ? order?.passenger_name || appText("Пассажир", "Юлаусы")
      : order?.driver_name || appText("Водитель", "Йөрөтөүсе");

  // Общая отправка (поле ввода и быстрые ответы): живой сокет, фолбэк — REST.
  async function sendText(t: string, fromInput = false) {
    if (!t || !canWrite() || restSending.current) return;
    if (fromInput) setText("");
    const sentLive = !lostItemChat && chatRef.current?.send(t);
    if (sentLive) return;
    restSending.current = true;
    try {
      const m = await sendOrderMessageRest(id, t);
      setAttachNote("");
      upsert(m);
    } catch {
      setText((draft) => draft || t);
      setAttachNote(unconfirmedMessage);
    } finally {
      restSending.current = false;
    }
  }

  /** Голос уходит по REST: сокет передаёт только текст. */
  async function sendVoice(voiceUrl: string) {
    if (!canWrite() || restSending.current) {
      setAttachNote(unconfirmedMessage);
      return;
    }
    restSending.current = true;
    try {
      const m = await sendOrderMessageRest(id, "", voiceUrl);
      setAttachNote("");
      upsert(m);
    } catch {
      setAttachNote(unconfirmedMessage);
    } finally {
      restSending.current = false;
    }
  }

  async function send() {
    await sendText(text.trim(), true);
  }

  return (
    <>
      <SubHeader
        title={appText("Чат заказа", "Заказ чаты")}
        subtitle={peer}
        onBack={() => navigate(-1)}
      />

      {noChat ? (
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon">
            <YuChat size={36} />
          </div>
          <h2>{appText("Чат откроется после принятия", "Чат ҡабул иткәс асыла")}</h2>
          <p>
            {appText(
              "Как только водитель примет заказ — здесь можно будет списаться.",
              "Йөрөтөүсе заказды алғас — бында яҙышып була."
            )}
          </p>
        </div>
      ) : (
        <div className="chat chat--full">
          <div className="chat__body">
            <ChatSafetyDisclaimer />
            {!loaded && (
              <div className="chat__loading" aria-live="polite">
                <span className="skeleton chat__skeleton" />
                <span className="skeleton chat__skeleton chat__skeleton--mine" />
                <span className="skeleton chat__skeleton" />
              </div>
            )}
            {loaded && messages.length === 0 && (
              <p className="chat__empty">
                {appText("Напиши первым — обсудите детали подачи.", "Беренсе булып яҙ — килеү тәфсиләтен һөйләшегеҙ.")}
              </p>
            )}
            {messages.map((m) => {
              const mine = m.sender_id === myId;
              return (
                <div key={m.id} className={"msg" + (mine ? " msg--mine" : "")}>
                  <div className={"bubble" + (mine ? " bubble--mine" : "")}>
                    {m.from_admin && <span className="bubble__admin">Юлдаш ✓</span>}
                    {m.voice_url ? <VoiceBubble url={m.voice_url} /> : <ChatMessageBody text={m.text} />}
                  </div>
                  <ChatFlagPlate flag={m.flag} mine={mine} />
                </div>
              );
            })}
            <div ref={endRef} />
          </div>
          {attachNote && (
            <div className="chat__queued" role="status">{attachNote}</div>
          )}
          {readOnly ? order && (
            <div className="chat__readonly">
              {appText("Поездка завершена — чат доступен только для чтения.", "Сәфәр тамамланды — чат тик уҡыу өсөн.")}
            </div>
          ) : (
            <>
              {/* Быстрые ответы — один тап отправляет готовую фразу */}
              <QuickReplies onPick={(t) => void sendText(t)} />
              <div className="chat__input">
              <input
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") send();
                }}
                placeholder={appText("Сообщение…", "Хат…")}
          maxLength={4000}
                aria-label={appText("Сообщение", "Хәбәр")}
              />
              <ChatPhotoButton onReady={(t) => void sendText(t)} onProblem={setAttachNote} />
                <ChatVoiceButton onSend={(u) => void sendVoice(u)} onProblem={setAttachNote} />
          <button type="button" onClick={send} aria-label={appText("Отправить", "Ебәреү")}>
                <IconArrow size={20} />
              </button>
              </div>
            </>
          )}
        </div>
      )}
    </>
  );
}
