// ================================================================
//  Чат по посылке: отправитель ↔ курьер. RequireAuth →
//  /parcel-chat/:parcelId (зеркало chat.py: /parcels/{id}/messages
//  + WS /ws/parcel/{id}/chat). Зеркало Android ParcelChatScreen.kt.
//
//  До этого у посылки была ТОЛЬКО кнопка «позвонить»: договориться
//  письменно — где оставить, кому отдать, когда будут дома — было
//  нечем, а на ходу за рулём никто не звонит.
//
//  После вручения/возврата/отмены чат остаётся на чтение, но не
//  на запись — история спора никуда не девается.
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchParcelMessages,
  sendParcelMessageRest,
  openParcelChat,
  type ChatMessage,
} from "../api/chat";
import { fetchMyParcels, fetchCarrying, type Parcel } from "../api/parcels";
import { SubHeader } from "./ConsentsScreen";
import { ErrorState } from "../components/States";
import { ChatPhotoButton, ChatMessageBody } from "../components/ChatPhoto";
import { ChatVoiceButton, VoiceBubble } from "../components/ChatVoice";
import { IconArrow } from "../components/Icons";
import { YuChat } from "../components/BrandIcons";
import { ChatFlagPlate, ChatSafetyDisclaimer } from "../components/ChatSafety";

/** Готовые фразы под доставку — один тап вместо набора на ходу. */
function ParcelQuickReplies({ onPick }: { onPick: (t: string) => void }) {
  const { appText } = useLang();
  const items = [
    appText("Выезжаю", "Сығам"),
    appText("Забрал посылку", "Аҫылманы алдым"),
    appText("Буду через 15 минут", "15 минуттан булам"),
    appText("Я на месте", "Мин урында"),
    appText("Спасибо!", "Рәхмәт!"),
  ];
  return (
    <div className="quick-replies chip-scroll">
      {items.map((t) => (
        <button key={t} type="button" className="chip" onClick={() => onPick(t)}>
          {t}
        </button>
      ))}
    </div>
  );
}

type MessageSource = "rest" | "socket";
type HistoryState = "loading" | "ready" | "error" | "waiting" | "denied";
type ChatOwner = { userId: number; generation: string };
type ChatRoom = {
  controller: AbortController;
  socket: ReturnType<typeof openParcelChat> | null;
  read: Map<number, ChatMessage> | null;
  seen: Set<number>;
  unavailable: boolean;
  readOnly: boolean;
};

function isParcelMessage(message: ChatMessage, id: number, source: MessageSource): boolean {
  if (!message || !Number.isSafeInteger(message.id) || message.id <= 0
    || !Number.isSafeInteger(message.sender_id) || message.sender_id <= 0
    || typeof message.text !== "string"
    || (message.voice_url != null && typeof message.voice_url !== "string")) return false;
  if ("parcel_id" in message) return message.parcel_id === id;
  return source === "socket";
}

const CLOSED_DELIVERY = new Set(["delivered", "canceled", "returned"]);

export default function ParcelChatScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const { user, status } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const { parcelId } = useParams();
  const id = /^[1-9]\d*$/.test(parcelId ?? "") ? Number(parcelId) : NaN;
  const owner = useMemo(() => ({ generation, userId: user?.id ?? -1 }), [generation, user?.id]);

  if (status !== "authed" || !isAccountSession(owner)) return null;
  if (!Number.isSafeInteger(id)) {
    return (
      <>
        <SubHeader title={appText("Чат по посылке", "Аҫылма чаты")} onBack={() => navigate(-1)} />
        <p className="chat__empty" role="alert">
          {appText("Чат недоступен.", "Яҙышыу мөмкин түгел.")}
        </p>
      </>
    );
  }
  return <ParcelChatRoom key={JSON.stringify([owner.generation, owner.userId, id])} id={id} owner={owner} />;
}

function ParcelChatRoom({ id, owner }: { id: number; owner: ChatOwner }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const myId = owner.userId;
  const [parcel, setParcel] = useState<Parcel | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [live, setLive] = useState(false);
  const [attachNote, setAttachNote] = useState("");
  const [history, setHistory] = useState<HistoryState>("loading");
  const endRef = useRef<HTMLDivElement | null>(null);
  const roomRef = useRef<ChatRoom | null>(null);

  const owns = useCallback((room: ChatRoom) =>
    roomRef.current === room && !room.controller.signal.aborted && isAccountSession(owner), [owner]);

  const append = useCallback((room: ChatRoom, message: ChatMessage, source: MessageSource) => {
    if (!owns(room) || room.unavailable || !isParcelMessage(message, id, source) || room.seen.has(message.id)) return;
    room.seen.add(message.id);
    room.read?.set(message.id, message);
    setMessages(previous => [...previous, message].sort((left, right) => left.id - right.id));
  }, [id, owns]);

  const readHistory = useCallback(async (room: ChatRoom, initial = false) => {
    if (!owns(room) || room.unavailable || room.read) return;
    const arrivals = new Map<number, ChatMessage>();
    room.read = arrivals;
    try {
      const snapshot = await fetchParcelMessages(id, room.controller.signal);
      if (!owns(room) || room.unavailable) return;
      if (!Array.isArray(snapshot) || !snapshot.every(message => isParcelMessage(message, id, "rest"))) {
        throw new Error("Invalid parcel chat history");
      }
      // The latest snapshot controls visibility. Keep only arrivals received while it was pending.
      const rows = new Map(snapshot.map(message => [message.id, message]));
      for (const [key, message] of arrivals) {
        if (!rows.has(key)) rows.set(key, message);
      }
      for (const key of rows.keys()) room.seen.add(key);
      setMessages([...rows.values()].sort((left, right) => left.id - right.id));
      setHistory("ready");
    } catch (error) {
      if (!owns(room) || room.unavailable) return;
      if (error instanceof ApiError && [403, 404, 409].includes(error.status)) {
        room.unavailable = true;
        room.socket?.close();
        room.socket = null;
        setLive(false);
        setMessages([]);
        setParcel(null);
        setText("");
        setAttachNote("");
        setHistory(error.status === 409 ? "waiting" : "denied");
      } else if (initial) {
        setHistory("error");
      }
    } finally {
      if (room.read === arrivals) room.read = null;
    }
  }, [id, owns]);

  useLayoutEffect(() => {
    const room: ChatRoom = {
      controller: new AbortController(), socket: null, read: null, seen: new Set(),
      unavailable: false, readOnly: false,
    };
    roomRef.current = room;
    return () => {
      roomRef.current = null;
      room.controller.abort();
      room.socket?.close();
    };
  }, []);

  useEffect(() => {
    const room = roomRef.current;
    if (!room || !owns(room)) return;
    const { signal } = room.controller;
    void Promise.allSettled([fetchMyParcels(signal), fetchCarrying(signal)]).then(results => {
      if (!owns(room) || room.unavailable) return;
      // An older courier delivery can be absent from the active list. History has its own access check.
      const match = results.flatMap(result => result.status === "fulfilled" ? result.value : []).find(item => item.id === id);
      room.readOnly = !!match && CLOSED_DELIVERY.has(String(match.status));
      setParcel(match ?? null);
    });
    void readHistory(room, true);
    room.socket = openParcelChat(id, {
      onMessage: message => append(room, message, "socket"),
      onOpen: () => { if (owns(room) && !room.unavailable) setLive(true); },
      onClose: () => { if (owns(room) && !room.unavailable) setLive(false); },
      onError: () => { if (owns(room) && !room.unavailable) setLive(false); },
    });
  }, [append, id, owns, readHistory]);

  useEffect(() => {
    const room = roomRef.current;
    if (!room || live || history !== "ready") return;
    const poll = window.setInterval(() => { void readHistory(room); }, 7000);
    return () => window.clearInterval(poll);
  }, [history, live, readHistory]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const readOnly = !!parcel && CLOSED_DELIVERY.has(String(parcel.status));
  const iAmSender = parcel?.sender_id === myId;
  const peer = parcel
    ? iAmSender
      ? parcel.courier?.name || appText("Курьер", "Курьер")
      : appText("Отправитель", "Ебәреүсе")
    : appText("Посылка", "Аҫылма");

  function writable(room: ChatRoom | null): room is ChatRoom {
    return !!room && owns(room) && !room.unavailable && !room.readOnly && history === "ready";
  }

  async function sendText(body: string) {
    const room = roomRef.current;
    if (!body || !writable(room)) return;
    if (room.socket?.send(body)) return;
    try {
      const message = await sendParcelMessageRest(id, body);
      append(room, message, "rest");
    } catch (error) {
      if (error instanceof ApiError && writable(room)) setText(current => current || body);
    }
  }

  async function sendVoice(voiceUrl: string) {
    const room = roomRef.current;
    if (!writable(room)) return;
    try {
      const message = await sendParcelMessageRest(id, "", voiceUrl);
      append(room, message, "rest");
    } catch {
      if (writable(room)) setAttachNote(
        appText("Голосовое не ушло. Запиши ещё раз.", "Тауыш китмәне. Тағы яҙып ҡара.")
      );
    }
  }

  function attachmentProblem(problem: string) {
    if (writable(roomRef.current)) setAttachNote(problem);
  }

  async function send() {
    const body = text.trim();
    if (!body || !writable(roomRef.current)) return;
    setText("");
    await sendText(body);
  }

  return (
    <>
      <SubHeader
        title={appText("Чат по посылке", "Аҫылма чаты")}
        subtitle={
          parcel ? `${parcel.from_city} → ${parcel.to_city} · ${peer}` : peer
        }
        onBack={() => navigate(-1)}
      />

      {history === "error" ? (
        <ErrorState onRetry={() => {
          const room = roomRef.current;
          if (!room || !owns(room) || room.read) return;
          setHistory("loading");
          void readHistory(room, true);
        }} />
      ) : history === "denied" ? (
        <p className="chat__empty" role="alert">
          {appText("Чат недоступен.", "Яҙышыу мөмкин түгел.")}
        </p>
      ) : history === "waiting" ? (
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon">
            <YuChat size={36} />
          </div>
          <h2>{appText("Чат откроется, когда посылку возьмут", "Аҫылманы алғас чат асыла")}</h2>
          <p>
            {appText(
              "Как только попутчик или курьер примет доставку — здесь можно будет списаться.",
              "Юлдаш йәки курьер илтеүҙе алғас — бында яҙышып була."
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
                {appText(
                  "Напиши первым — где забрать, кому отдать, когда будут дома.",
                  "Беренсе булып яҙ — ҡайҙан алырға, кемгә бирергә, ҡасан өйҙә булалар."
                )}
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
              {appText(
                "Доставка закрыта — переписка осталась только для чтения.",
                "Илтеү ябылған — чат тик уҡыу өсөн."
              )}
            </div>
          ) : history === "ready" && (
            <>
              {attachNote && (
                <div className="chat__queued" role="status">
                  {attachNote}
                </div>
              )}
              <ParcelQuickReplies onPick={(t) => void sendText(t)} />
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
                <ChatPhotoButton onReady={(t) => void sendText(t)} onProblem={attachmentProblem} />
                <ChatVoiceButton onSend={(u) => void sendVoice(u)} onProblem={attachmentProblem} />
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
