// ================================================================
//  Карточка «Чат по поездке» на странице поездки (зеркало Android TripChatCard).
//
//  Сама переписка живёт на отдельной странице /trip/:id/chat. Здесь — только вход в неё:
//  последнее сообщение и бейдж «новых». Карточка и кнопка «Написать» открывают чат.
//
//  Число новых берём у сервера. Для старого режима остаётся локальная метка.
//  Свежее подтягиваем редким опросом, пока экран виден, — сокет карточке не нужен.
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { fetchConversations, fetchMessages, IMG_PREFIX, type ChatMessage } from "../api/chat";
import { YuChat } from "./BrandIcons";
import { IconChevron } from "./Icons";
import { useVisibleInterval } from "../utils/useVisibleInterval";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { NO_MARK, getSeen, lastVisible, newestId, previewKind, setSeen, unreadCount } from "../utils/tripChat.js";

type TripChatCardProps = {
  bookingId: number;
  myId: number;
  onOpen: () => void;
};

export default function TripChatCard(props: TripChatCardProps) {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <TripChatPreview key={`${generation}:${props.bookingId}`} generation={generation} {...props} />;
}

function TripChatPreview({ bookingId, myId, onOpen, generation }: TripChatCardProps & { generation: string }) {
  const { appText } = useLang();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [seenId, setSeenId] = useState<number>(() => getSeen(generation, bookingId));
  // null допускает локальный счёт для старого формата, undefined означает сбой или ожидание.
  const [serverUnread, setServerUnread] = useState<number | null>();
  const request = useRef<AbortController | null>(null);
  const historyFailed = useRef(false);

  const refresh = useCallback(() => {
    if (!bookingId || generation !== getSessionGeneration()) return;
    if (historyFailed.current) setServerUnread(undefined);
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const active = () => !controller.signal.aborted && generation === getSessionGeneration();
    fetchMessages(bookingId, controller.signal)
      .then((list) => {
        if (!active()) return;
        historyFailed.current = false;
        setMessages(list);
        setState("ready");
        // Первый показ: уже загруженная история считается прочитанной.
        if (getSeen(generation, bookingId) === NO_MARK) {
          setSeenId(setSeen(generation, bookingId, newestId(list)));
        }
      })
      .catch(() => {
        if (!active()) return;
        historyFailed.current = true;
        setState("error");
      });
    void fetchConversations(controller.signal).then(rows => {
      if (!active()) return;
      const conversation = rows.find(row => row.booking_id === bookingId);
      setServerUnread(conversation ? conversation.unread ?? null : undefined);
    }).catch((error) => {
      if (active()) setServerUnread(error instanceof ApiError && error.status === 404 ? null : undefined);
    });
  }, [bookingId, generation]);

  useLayoutEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    refresh();
  }, [refresh]);

  useVisibleInterval(10000, refresh, !!bookingId);

  let unread = 0;
  if (state === "ready") {
    unread = serverUnread === null ? unreadCount(messages, seenId, myId) : serverUnread ?? 0;
  }
  const last = lastVisible(messages);
  const prev = previewKind(last, IMG_PREFIX);

  let preview: string;
  if (state === "loading") preview = appText("Загружаем переписку…", "Хәбәрҙәрҙе йөкләйбеҙ…");
  else if (state === "error") preview = appText("Не удалось загрузить чат", "Чатты йөкләп булманы");
  else if (prev.kind === "none") preview = appText("Пока нет сообщений. Напиши первым", "Әлегә хәбәрҙәр юҡ. Беренсе булып яҙ");
  else {
    const body =
      prev.kind === "deleted"
        ? appText("Сообщение удалено", "Хәбәр юйылды")
        : prev.kind === "voice"
          ? appText("🎤 Голосовое", "🎤 Тауыш")
          : prev.kind === "photo"
            ? appText("📷 Фото", "📷 Фотоһүрәт")
            : prev.text;
    preview = last && last.sender_id === myId ? `${appText("Ты", "Һин")}: ${body}` : body;
  }

  return (
    <div className="tchat-card">
      <button
        type="button"
        className="tchat-card__main"
        onClick={onOpen}
        aria-label={
          unread > 0
            ? appText(`Чат по поездке, новых сообщений: ${unread}`, `Сәфәр буйынса чат, яңы хәбәрҙәр: ${unread}`)
            : appText("Чат по поездке", "Сәфәр буйынса чат")
        }
      >
        <span className="tchat-card__icon" aria-hidden>
          <YuChat size={26} />
        </span>
        <span className="tchat-card__text">
          <span className="tchat-card__title">{appText("Чат по поездке", "Сәфәр буйынса чат")}</span>
          <span className={"tchat-card__preview" + (unread > 0 ? " is-unread" : "")}>{preview}</span>
        </span>
        {unread > 0 && (
          <span className="tchat__badge" aria-hidden>
            {unread > 99 ? "99+" : unread}
          </span>
        )}
        <span className="tchat-card__go" aria-hidden>
          <IconChevron size={20} />
        </span>
      </button>
      <button type="button" className="btn-soft tchat-card__write" onClick={onOpen}>
        {appText("Написать", "Яҙыу")}
      </button>
    </div>
  );
}
