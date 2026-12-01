// ================================================================
//  Чат такси-заказа (пассажир ↔ водитель). RequireAuth →
//  /taxi-chat/:orderId (зеркало chat.py: /instant/orders/{id}/messages
//  + WS /ws/instant/{id}/chat).
//
//  Писать можно в активном заказе (accepted..onboard); после
//  завершения/отмены — только чтение истории.
// ================================================================
import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  fetchOrderMessages,
  sendOrderMessageRest,
  openOrderChat,
} from "../api/chat";
import { fetchInstantOrder, isUnlocked, type InstantOrder } from "../api/instant";
import { useRecentChatHistory } from "../utils/useRecentChatHistory";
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
  const generation = getSessionGeneration();
  return <InstantChat key={`${generation}:${myId}:${id}`} id={id} myId={myId} generation={generation} />;
}

function InstantChat({ id, myId, generation }: { id: number; myId: number; generation: string }) {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [order, setOrder] = useState<InstantOrder | null>(null);
  const { messages, upsert, loadHistory } = useRecentChatHistory(generation);
  const [text, setText] = useState("");
  const [live, setLive] = useState(false);
  /** Вложение (голосовое или фото) не ушло — говорим об этом человеку. */
  const [attachNote, setAttachNote] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [noChat, setNoChat] = useState(false); // чат ещё не открыт (до accept)
  const endRef = useRef<HTMLDivElement | null>(null);
  const chatRef = useRef<ReturnType<typeof openOrderChat> | null>(null);

  // Заголовок: имя собеседника из заказа. Отменяем при уходе с экрана —
  // иначе ответ прилетает в размонтированный компонент.
  useEffect(() => {
    if (!id) return;
    const ac = new AbortController();
    fetchInstantOrder(id, ac.signal)
      .then(setOrder)
      .catch(() => {});
    return () => ac.abort();
  }, [id]);

  // История + WS.
  useEffect(() => {
    if (!id) return;
    let alive = true;
    const ac = new AbortController();
    loadHistory((signal) => fetchOrderMessages(id, signal), ac.signal)
      .then(() => {
        if (alive) setLoaded(true);
      })
      .catch((e) => {
        if (!alive) return;
        // 409 = чат ещё не открыт (до accept) / история закрыта.
        if (e instanceof ApiError && e.status === 409) setNoChat(true);
        setLoaded(true);
      });

    const chat = openOrderChat(id, {
      onMessage: (message) => { if (alive) upsert(message); },
      onOpen: () => setLive(true),
      onClose: () => setLive(false),
      onError: () => setLive(false),
    });
    chatRef.current = chat;
    return () => {
      alive = false;
      ac.abort();
      chat.close();
      chatRef.current = null;
    };
  }, [id, loadHistory, upsert]);

  // Поллинг-фолбэк без живого WS.
  useEffect(() => {
    if (live || !loaded || noChat) return;
    const ac = new AbortController();
    const iv = window.setInterval(() => {
      loadHistory((signal) => fetchOrderMessages(id, signal), ac.signal).catch(() => {});
    }, 7000);
    return () => {
      window.clearInterval(iv);
      ac.abort();
    };
  }, [live, loaded, noChat, id, loadHistory]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const readOnly = order ? !isUnlocked(order.status) : false;
  const peer =
    order?.role === "driver"
      ? order?.passenger_name || appText("Пассажир", "Юлаусы")
      : order?.driver_name || appText("Водитель", "Йөрөтөүсе");

  // Общая отправка (поле ввода и быстрые ответы): живой сокет, фолбэк — REST.
  async function sendText(t: string) {
    if (!t) return;
    const sentLive = chatRef.current?.send(t);
    if (!sentLive) {
      try {
        const m = await sendOrderMessageRest(id, t);
        upsert(m);
      } catch (e) {
        if (e instanceof ApiError) setText(t);
      }
    }
  }

  /** Голос уходит по REST: сокет передаёт только текст, а ссылку надо положить в поле. */
  async function sendVoice(voiceUrl: string) {
    try {
      const m = await sendOrderMessageRest(id, "", voiceUrl);
      upsert(m);
    } catch {
      // Запись ушла на сервер, а сообщение с ней — нет. Человек уверен, что
      // его услышали, поэтому молчать здесь нельзя.
      setAttachNote(
        appText("Голосовое не ушло. Запиши ещё раз.", "Тауыш китмәне. Тағы яҙып ҡара.")
      );
    }
  }

  async function send() {
    const t = text.trim();
    if (!t) return;
    setText("");
    await sendText(t);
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
          {readOnly ? (
            <div className="chat__readonly">
              {appText("Поездка завершена — чат доступен только для чтения.", "Сәфәр тамамланды — чат тик уҡыу өсөн.")}
            </div>
          ) : (
            <>
              {/* Быстрые ответы — один тап отправляет готовую фразу */}
              {attachNote && (
                <div className="chat__queued" role="status">
                  {attachNote}
                </div>
              )}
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
