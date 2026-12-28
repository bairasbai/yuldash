// ================================================================
//  Чат такси-заказа (пассажир ↔ водитель). RequireAuth →
//  /taxi-chat/:orderId (зеркало chat.py: /instant/orders/{id}/messages
//  + WS /ws/instant/{id}/chat).
//
//  Писать можно в активном заказе (accepted..onboard); после
//  завершения — только чтение, кроме окна связи по забытой вещи.
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchOrderMessages,
  sendOrderMessageRest,
  openOrderChat,
  uploadChatPhoto,
  IMG_PREFIX,
  type ChatMessage,
} from "../api/chat";
import { fetchInstantOrder, isUnlocked, type InstantOrder } from "../api/instant";
import { serverDate } from "../utils/serverTime";
import { uploadVoice } from "../api/voice";
import { SubHeader } from "./ConsentsScreen";
import { ChatPhotoButton, ChatMessageBody } from "../components/ChatPhoto";
import { ChatVoiceButton, VoiceBubble } from "../components/ChatVoice";
import { IconArrow } from "../components/Icons";
import { YuChat } from "../components/BrandIcons";
import QuickReplies from "../components/QuickReplies";
import { ChatFlagPlate, ChatSafetyDisclaimer } from "../components/ChatSafety";

type ChatOwner = { generation: string; userId: number };
type HistoryState = "loading" | "ready" | "error" | "waiting" | "denied";
type ChatRoom = {
  controller: AbortController;
  socket: ReturnType<typeof openOrderChat> | null;
  read: Map<number, ChatMessage> | null;
  seenIds: Set<number>;
  order: InstantOrder | null;
  request: AbortController | null;
  revision: number;
  waiting: boolean;
  denied: boolean;
};

function writable(order: InstantOrder, owner: ChatOwner): boolean {
  if (!order.driver_id || (order.role === "driver" && order.driver_id !== owner.userId)) return false;
  return isUnlocked(order.status) || (order.status === "done" &&
    (serverDate(order.lost_item_until)?.getTime() ?? 0) > Date.now());
}

function isMessageShape(value: ChatMessage): boolean {
  return !!value && Number.isSafeInteger(value.id) && value.id > 0
    && Number.isSafeInteger(value.sender_id) && value.sender_id > 0
    && typeof value.text === "string"
    && (value.voice_url == null || typeof value.voice_url === "string");
}

function isRestOrderMessage(value: ChatMessage, id: number): boolean {
  return isMessageShape(value) && "order_id" in value && value.order_id === id;
}

const byMessageId = (a: ChatMessage, b: ChatMessage) => a.id - b.id;

export default function InstantChatScreen() {
  const { user, status } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const { orderId } = useParams();
  const id = /^[1-9]\d*$/.test(orderId ?? "") ? Number(orderId) : NaN;
  const owner = useMemo(() => ({ generation, userId: user?.id ?? 0 }), [generation, user?.id]);

  if (status !== "authed" || !isAccountSession(owner)) return null;
  if (!Number.isSafeInteger(id)) return <UnavailableChat />;
  return <OrderChat key={JSON.stringify([generation, owner.userId, id])} id={id} owner={owner} />;
}

function UnavailableChat() {
  const { appText } = useLang();
  const navigate = useNavigate();

  return (
    <>
      <SubHeader title={appText("Чат заказа", "Заказ чаты")} onBack={() => navigate(-1)} />
      <p className="chat__empty" role="alert">
        {appText("Чат недоступен.", "Яҙышыу мөмкин түгел.")}
      </p>
    </>
  );
}

function OrderChat({ id, owner }: { id: number; owner: ChatOwner }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [order, setOrder] = useState<InstantOrder | null>(null);
  const [revision, setRevision] = useState(0);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [live, setLive] = useState(false);
  const [attachNote, setAttachNote] = useState("");
  const [history, setHistory] = useState<HistoryState>("loading");
  const [orderError, setOrderError] = useState(false);
  const endRef = useRef<HTMLDivElement | null>(null);
  const roomRef = useRef<ChatRoom | null>(null);
  const draft = useRef({ text: "", revision: 0, sending: false });

  useLayoutEffect(() => {
    const room: ChatRoom = {
      controller: new AbortController(),
      socket: null,
      read: null,
      seenIds: new Set(),
      order: null,
      request: null,
      revision: 0,
      waiting: false,
      denied: false,
    };
    roomRef.current = room;
    return () => {
      roomRef.current = null;
      room.request?.abort();
      room.controller.abort();
      room.socket?.close();
    };
  }, []);

  const owns = useCallback((room: ChatRoom): boolean =>
    roomRef.current === room && !room.controller.signal.aborted && isAccountSession(owner), [owner]);

  const mayWrite = (room: ChatRoom) => owns(room) && room.revision === revision &&
    !room.denied && !room.waiting && !!room.order && writable(room.order, owner);

  const deny = useCallback((room: ChatRoom) => {
    room.denied = true;
    room.request?.abort();
    room.socket?.close();
    room.socket = null;
    setLive(false);
    setOrder(null);
    setMessages([]);
    setHistory("denied");
  }, []);

  const publishLive = useCallback((room: ChatRoom, m: ChatMessage) => {
    if (!owns(room) || room.denied || room.waiting || !isMessageShape(m)
      || ("order_id" in m && m.order_id !== id)) return;
    if (room.seenIds.has(m.id)) return;
    room.seenIds.add(m.id);
    room.read?.set(m.id, m);
    setMessages((prev) => [...prev, m].sort(byMessageId));
  }, [id, owns]);

  const readHistory = useCallback(async (room: ChatRoom, first = false) => {
    if (!owns(room) || room.denied || room.waiting || room.read) return;
    const arrived = new Map<number, ChatMessage>();
    room.read = arrived;
    try {
      const list = await fetchOrderMessages(id, room.controller.signal, owner);
      if (!owns(room) || room.denied || room.read !== arrived) return;
      if (!Array.isArray(list) || !list.every((m) => isRestOrderMessage(m, id))) {
        throw new Error("Invalid taxi chat history");
      }
      // The snapshot wins for rows it contains. Live arrivals during this read
      // can be newer than the snapshot, including acknowledged REST writes.
      const rows = new Map(list.map((m) => [m.id, m]));
      for (const [key, message] of arrived) {
        if (!rows.has(key)) rows.set(key, message);
      }
      // A later wire duplicate must not resurrect a row omitted by a fresh snapshot.
      for (const key of rows.keys()) room.seenIds.add(key);
      setMessages([...rows.values()].sort(byMessageId));
      setHistory("ready");
    } catch (error) {
      if (!owns(room) || room.denied || room.read !== arrived) return;
      if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
        deny(room);
      } else if (error instanceof ApiError && error.status === 409) {
        room.waiting = true;
        setMessages([]);
        setHistory("waiting");
      } else if (first) {
        setHistory("error");
      }
    } finally {
      if (room.read === arrived) room.read = null;
    }
  }, [deny, id, owner, owns]);

  const refreshOrder = useCallback(async (room: ChatRoom) => {
    if (!owns(room) || room.denied) return;
    room.request?.abort();
    const request = new AbortController();
    room.request = request;
    const current = () => owns(room) && !room.denied && request === room.request;
    try {
      const data = await fetchInstantOrder(id, request.signal, owner.generation);
      if (!current()) return;
      if (data?.id !== id || (data.role !== "driver" && data.role !== "passenger")) {
        setOrderError(true);
        return;
      }
      const prev = room.order;
      if (data.role === "driver" && data.driver_id !== owner.userId) return deny(room);
      if (prev && (data.reassigns ?? 0) < (prev.reassigns ?? 0)) return;
      const reassigned = prev && (prev.driver_id !== data.driver_id ||
        prev.role !== data.role || (prev.reassigns ?? 0) !== (data.reassigns ?? 0));
      if (prev && (reassigned || isUnlocked(prev.status) !== isUnlocked(data.status) ||
          (prev.lost_item_until ?? null) !== (data.lost_item_until ?? null))) {
        // Same order id can have a different recipient. Retire captured callbacks too.
        setRevision(++room.revision);
        draft.current = { text: "", revision: draft.current.revision + 1, sending: false };
        setText("");
        setAttachNote("");
        room.socket?.close();
        room.socket = null;
        setLive(false);
      }
      room.order = data;
      setOrder(data);
      setOrderError(false);
      if (reassigned || (room.waiting && isUnlocked(data.status))) {
        room.waiting = false;
        room.read = null;
        setMessages([]);
        setHistory("loading");
        void readHistory(room, true);
      }
      return true;
    } catch (error) {
      if (!current()) return;
      if (error instanceof ApiError && (error.status === 403 || error.status === 404)) deny(room);
      else setOrderError(true);
    } finally {
      if (room.request === request) room.request = null;
    }
  }, [deny, id, owner, owns, readHistory]);

  useEffect(() => {
    const room = roomRef.current;
    if (!room || !owns(room)) return;
    void refreshOrder(room);

    void readHistory(room, true);
    try {
      const connectedRevision = room.revision;
      const setConnection = (connected: boolean) => {
        if (!owns(room) || room.denied || room.revision !== connectedRevision) return;
        setLive(connected);
        if (!connected) void refreshOrder(room);
      };
      room.socket = openOrderChat(id, {
        onMessage: (m) => { if (room.revision === connectedRevision) publishLive(room, m); },
        onOpen: () => setConnection(true),
        onClose: () => setConnection(false),
        onError: () => setConnection(false),
      }, { owner, signal: room.controller.signal });
    } catch {
      // The usual read-only history refresh also works without WebSocket.
    }
  }, [id, owner, owns, publishLive, readHistory, refreshOrder]);

  useEffect(() => {
    const room = roomRef.current;
    if (!room || history === "denied") return;
    const timer = window.setInterval(() => {
      if (!room.request) void refreshOrder(room);
      if (!live && (history === "ready" || history === "error")) void readHistory(room);
    }, 7000);
    return () => window.clearInterval(timer);
  }, [live, history, readHistory, refreshOrder]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const readOnly = !!order && !writable(order, owner);
  const canSend = !!order && !readOnly;
  const peer =
    order?.role === "driver"
      ? order.passenger_name || appText("Пассажир", "Юлаусы")
      : order?.driver_name || appText("Водитель", "Йөрөтөүсе");

  async function deliver(room: ChatRoom, body: string, voiceUrl?: string): Promise<boolean> {
    if (!mayWrite(room) || (!body && !voiceUrl)) return false;
    // The assignment can change between ticks, including during a media upload.
    if (!await refreshOrder(room)) throw new Error("Taxi chat order not confirmed");
    if (!mayWrite(room)) return false;
    // A native send only queues a frame. Never replay it after close/error.
    if (!voiceUrl && room.socket?.send(body)) return true;
    const message = await sendOrderMessageRest(id, body, voiceUrl, {
      owner,
      signal: room.controller.signal,
      beforePost: () => {
        if (!mayWrite(room)) throw new Error("Taxi chat scope changed");
      },
    }).catch(error => {
      if (mayWrite(room) && error instanceof ApiError) {
        if (error.status === 403 || error.status === 404) deny(room);
        else if (error.status === 409) void refreshOrder(room);
      }
      throw error;
    });
    if (!mayWrite(room)) return false;
    if (!isRestOrderMessage(message, id) || message.sender_id !== owner.userId
      || message.text !== body || (voiceUrl && message.voice_url !== voiceUrl)) {
      throw new Error("Invalid taxi chat write confirmation");
    }
    publishLive(room, message);
    return true;
  }

  function setCurrentDraft(value: string) {
    const room = roomRef.current;
    if (!room || !mayWrite(room)) return;
    draft.current.text = value;
    draft.current.revision++;
    setText(value);
  }

  const reportSendFailure = (room: ChatRoom) => {
    if (mayWrite(room)) setAttachNote(appText("Не удалось подтвердить отправку сообщения.", "Хәбәрҙең ебәрелеүен раҫлап булманы."));
  };

  const renderedRevision = draft.current.revision;

  async function send() {
    const room = roomRef.current;
    const current = draft.current;
    if (!room || !mayWrite(room) || current.revision !== renderedRevision || current.sending || !text.trim()) return;
    const draftRevision = current.revision;
    current.sending = true;
    setAttachNote("");
    try {
      if (await deliver(room, text.trim()) && mayWrite(room) && current.revision === draftRevision) setCurrentDraft("");
    } catch {
      reportSendFailure(room);
    } finally {
      current.sending = false;
    }
  }

  async function pickQuickReply(body: string) {
    const room = roomRef.current;
    if (!room || !mayWrite(room)) return;
    setAttachNote("");
    try { await deliver(room, body); } catch { reportSendFailure(room); }
  }

  function showAttachmentProblem(note: string) {
    const room = roomRef.current;
    if (room && mayWrite(room)) setAttachNote(note);
  }

  async function attachPhoto(file: File) {
    const room = roomRef.current;
    if (!room || !mayWrite(room)) return;
    const { url } = await uploadChatPhoto(file, room.controller.signal);
    if (!mayWrite(room)) return;
    if (!url) throw new Error("Missing taxi chat photo URL");
    await deliver(room, IMG_PREFIX + url);
  }

  async function attachVoice(blob: Blob, filename: string) {
    const room = roomRef.current;
    if (!room || !mayWrite(room)) return;
    const { url } = await uploadVoice(blob, filename, room.controller.signal, owner.generation);
    if (!mayWrite(room)) return;
    if (!url) throw new Error("Missing taxi chat voice URL");
    await deliver(room, "", url);
  }

  if (history === "denied") return <UnavailableChat />;

  return (
    <>
      <SubHeader
        title={appText("Чат заказа", "Заказ чаты")}
        subtitle={peer}
        onBack={() => navigate(-1)}
      />

      {history === "waiting" ? (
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
            {history === "loading" && (
              <div className="chat__loading" aria-live="polite">
                <span className="skeleton chat__skeleton" />
                <span className="skeleton chat__skeleton chat__skeleton--mine" />
                <span className="skeleton chat__skeleton" />
              </div>
            )}
            {history === "ready" && messages.length === 0 && (
              <p className="chat__empty">
                {appText("Напиши первым — обсудите детали подачи.", "Беренсе булып яҙ — килеү тәфсиләтен һөйләшегеҙ.")}
              </p>
            )}
            {history === "error" && (
              <div className="chat__empty" role="alert">
                <p>{appText("Не получилось загрузить сообщения.", "Хәбәрҙәрҙе тейәп булманы.")}</p>
                <button
                  type="button"
                  className="btn-soft tchat__retry"
                  onClick={() => {
                    const room = roomRef.current;
                    if (room) void readHistory(room, true);
                  }}
                >
                  {appText("Повторить", "Ҡабатлау")}
                </button>
              </div>
            )}
            {messages.map((m) => {
              const mine = m.sender_id === owner.userId;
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
          ) : canSend ? (
            <>
              {attachNote && (
                <div className="chat__queued" role="status">
                  {attachNote}
                </div>
              )}
              <QuickReplies onPick={(body) => void pickQuickReply(body)} />
              <div key={revision} className="chat__input">
                <input
                  value={text}
                  onChange={(e) => setCurrentDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void send();
                  }}
                  placeholder={appText("Сообщение…", "Хат…")}
                  maxLength={4000}
                  aria-label={appText("Сообщение", "Хәбәр")}
                />
                <ChatPhotoButton onAttachment={attachPhoto} onProblem={showAttachmentProblem} />
                <ChatVoiceButton onAttachment={attachVoice} onProblem={showAttachmentProblem} />
                <button type="button" onClick={send} aria-label={appText("Отправить", "Ебәреү")}>
                  <IconArrow size={20} />
                </button>
              </div>
            </>
          ) : orderError ? (
            <p className="chat__empty" role="status">
              {appText("Не получилось проверить заказ. Открой чат снова.", "Заказды тикшереп булманы. Яҙышыуҙы ҡабат ас.")}
            </p>
          ) : null}
        </div>
      )}
    </>
  );
}
