// ================================================================
//  Чат поездки на отдельной странице: /trip/:id/chat (зеркало Android Screen.TripChat).
//
//  Жалоба, с которой всё началось: строка ввода стояла посреди экрана. Чат был куском
//  длинной страницы поездки — при двух сообщениях поле висело сразу под ними, при сорока
//  уезжало за край. Здесь, как в мессенджерах: лента на всю высоту прижата к низу
//  (новое — внизу), строка ввода прибита к нижнему краю и поднимается вместе с экранной
//  клавиатурой (visualViewport), отступ снизу один — safe-area, без двойных.
//
//  Логика чата перенесена из ActiveTripScreen 1:1 (WS → REST, очередь без сети, правка и
//  удаление, голос, фото, быстрые фразы, дисклеймер безопасности). Новое здесь только
//  каркас: шапка, лента с «к новым», состояния загрузки/пусто/ошибка, «соединение
//  восстанавливается» и непрочитанные (utils/tripChat.js).
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type RefObject } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { fetchBookingDetails, type BookingDetails } from "../api/bookings";
import { chatMediaRetrySupported, newChatMediaKey, uploadBookingChatMedia } from "../api/chatMedia";
import {
  fetchChatMessagePage,
  sendMessageRest,
  openBookingChat,
  editMessage,
  deleteMessage,
  IMG_PREFIX,
  type ChatMessage,
} from "../api/chat";
import { ChatFlagPlate, ChatSafetyDisclaimer } from "../components/ChatSafety";
import QuickReplies from "../components/QuickReplies";
import { ChatPhotoButton, ChatMessageBody } from "../components/ChatPhoto";
import { ChatVoiceButton, VoiceBubble } from "../components/ChatVoice";
import { IconArrow, IconCar, IconCheck, IconCheckDouble, IconChevron, IconWarn } from "../components/Icons";
import {
  acknowledgeMessage, createOutboxId, enqueue, flushOutbox, isPermanentRejection, outboxCount, subscribeOutbox, watchOutbox,
} from "../utils/outbox";
import { completedContactsVisible, useCompletedContactExpiry } from "../utils/completedBookingPrivacy";
import { sosPath } from "../utils/sosLink";
import { useChatReceipts } from "../utils/useChatReceipts";
import { SubHeader } from "./ConsentsScreen";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { subscribeTripPassChanges } from "../utils/tripPassStore";
import {
  NO_MARK,
  getSeen,
  isNearBottom,
  newestId,
  setSeen,
  unreadCount,
  viewportBox,
} from "../utils/tripChat.js";

/** «1 сообщение ждёт» / «2 сообщения ждут» / «5 сообщений ждут». */
function queuedWordRu(n: number): string {
  const m10 = n % 10;
  const m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return "сообщение ждёт";
  if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return "сообщения ждут";
  return "сообщений ждут";
}

/**
 * Рамка чата = то, что человек реально видит. Когда на телефоне выезжает клавиатура,
 * visualViewport становится ниже окна: рамка садится ровно на видимую часть, и строка
 * ввода оказывается над клавиатурой, а не под ней. `data-kb` — клавиатура открыта
 * (тогда отступ под «домой»-полоску не нужен: её закрывает клавиатура).
 * Пишем прямо в элемент, а не в state: на iOS visualViewport шлёт события при каждом
 * движении пальца, перерисовывать на это весь чат незачем.
 */
function useViewportFrame(ref: RefObject<HTMLElement>) {
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const vv = window.visualViewport;
    const apply = () => {
      const zoom = Number.parseFloat(getComputedStyle(document.documentElement).zoom);
      // Щипок-зум меняет высоту visualViewport — это не клавиатура, рамку не трогаем.
      if (!vv || vv.scale > 1.01) {
        el.style.removeProperty("--tchat-top");
        if (Number.isFinite(zoom) && zoom > 0 && zoom !== 1) {
          const frame = viewportBox(window.innerHeight, window.innerHeight, 0, zoom);
          el.style.setProperty("--tchat-h", `${frame.height}px`);
        } else {
          el.style.removeProperty("--tchat-h");
        }
        el.dataset.kb = "0";
        return;
      }
      const box = viewportBox(window.innerHeight, vv.height, vv.offsetTop, zoom);
      el.style.setProperty("--tchat-top", `${box.top}px`);
      el.style.setProperty("--tchat-h", `${box.height}px`);
      el.dataset.kb = box.keyboardOpen ? "1" : "0";
    };
    apply();
    vv?.addEventListener("resize", apply);
    vv?.addEventListener("scroll", apply);
    window.addEventListener("resize", apply);
    return () => {
      vv?.removeEventListener("resize", apply);
      vv?.removeEventListener("scroll", apply);
      window.removeEventListener("resize", apply);
    };
  }, [ref]);
}

/** Страница: адрес, вход, шапка из данных поездки, «Назад». Сам чат — в TripChat ниже. */
export default function TripChatScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const location = useLocation();
  const { user } = useAuth();
  const { id } = useParams();
  const bookingId = Number(id);
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);

  const ownerId = user?.id;
  const [header, setHeader] = useState<{ generation: string; details: BookingDetails } | null>(null);
  const [refused, setRefused] = useState<{ bookingId: number; generation: string; ownerId?: number } | null>(null);
  const authority = useRef({ bookingId, generation, ownerId, details: null as BookingDetails | null });
  if (authority.current.bookingId !== bookingId || authority.current.generation !== generation || authority.current.ownerId !== ownerId) {
    authority.current = { bookingId, generation, ownerId, details: null };
  }
  useEffect(() => {
    if (!bookingId) return;
    let stopped = false;
    let request: AbortController | null = null;
    const current = () => !stopped && generation === getSessionGeneration() &&
      authority.current.bookingId === bookingId && authority.current.generation === generation && authority.current.ownerId === ownerId;
    const publish = (details: BookingDetails | null) => {
      authority.current.details = details;
      setHeader(details ? { generation, details } : null);
    };
    publish(null);
    const revoke = () => {
      const pending = request;
      request = null;
      pending?.abort();
      publish(null);
      setRefused({ bookingId, generation, ownerId });
    };

    const refresh = async () => {
      if (!current() || request) return;
      const controller = new AbortController();
      request = controller;
      try {
        const details = await fetchBookingDetails(bookingId, controller.signal);
        if (!current() || request !== controller || controller.signal.aborted) return;
        const valid = details.booking_id === bookingId && (details.role === "driver" || details.role === "passenger");
        publish(valid ? details : null);
        if (valid) setRefused(null);
      } catch (error) {
        if (current() && request === controller && !controller.signal.aborted &&
          error instanceof ApiError && [401, 403, 404, 409].includes(error.status)) revoke();
      } finally {
        if (request === controller) request = null;
      }
    };
    const unsubscribe = subscribeTripPassChanges(refusal => {
      if (!current() || refusal?.bookingId !== bookingId || refusal.generation !== generation ||
        refusal.userId !== ownerId || refusal.accessRevision === authority.current.details?.accessRevision) return;
      revoke();
    });
    void refresh();
    const tick = () => { if (globalThis.document?.visibilityState !== "hidden") void refresh(); };
    const timer = globalThis.window?.setInterval(tick, 12_000);
    globalThis.window?.addEventListener("online", tick);
    globalThis.document?.addEventListener("visibilitychange", tick);
    return () => {
      stopped = true;
      request?.abort();
      unsubscribe();
      if (timer !== undefined) globalThis.window?.clearInterval(timer);
      globalThis.window?.removeEventListener("online", tick);
      globalThis.document?.removeEventListener("visibilitychange", tick);
    };
  }, [bookingId, generation, ownerId]);

  const details = header?.generation === generation && header.details.booking_id === bookingId ? header.details : null;
  const peer =
    details == null
      ? ""
      : details.role === "driver"
        // Имя пассажира — как в шапке чата приложения (приёмка попутки 24.10.2026: сайт писал «Пассажир»).
        ? details.passenger_name?.trim() || appText("Пассажир", "Юлсы")
        : details.driver_name || appText("Водитель", "Йөрөтөүсе");
  const completed = details?.status === "done";
  const deadline = completed ? details.completedContactDeadline : undefined;
  useCompletedContactExpiry([deadline]);
  const allowWrite = () => {
    const known = authority.current;
    if (known.bookingId !== bookingId || known.generation !== generation || known.ownerId !== ownerId ||
      generation !== getSessionGeneration()) return false;
    const details = known.details;
    return details?.status != null && details.status !== "cancelled" &&
      (details.status !== "done" || completedContactsVisible(details.completedContactDeadline));
  };
  const route = details ? `${details.from_city} → ${details.to_city}` : "";

  // «Назад»: пришли изнутри приложения — на шаг назад (поездка или список чатов);
  // открыли ссылкой из пуша — истории нет, ведём на страницу поездки.
  const cameFromApp = location.key !== "default";
  const fromTrip = (location.state as { fromTrip?: boolean } | null)?.fromTrip === true;
  function goBack() {
    if (cameFromApp) navigate(-1);
    else navigate(`/trip/${bookingId}`, { replace: true });
  }
  function openTrip() {
    // Из поездки пришли — возвращаемся в ту же запись, а не плодим круг «поездка ↔ чат».
    if (fromTrip && cameFromApp) navigate(-1);
    else navigate(`/trip/${bookingId}`, { replace: true });
  }

  if (refused?.bookingId === bookingId && refused.generation === generation && refused.ownerId === ownerId) {
    return (
      <div className="tchat">
        <SubHeader title={appText("Чат поездки", "Сәфәр чаты")} onBack={goBack} />
        <section className="tchat__main">
          <div className="chat__queued tchat__strip" role="alert">
            {appText("Переписка недоступна.", "Яҙышыу мөмкин түгел.")}
          </div>
        </section>
      </div>
    );
  }
  return (
    <TripChat
      key={`${generation}:${bookingId}`}
      bookingId={bookingId}
      myId={user?.id ?? -1}
      peer={peer}
      route={route}
      allowWrite={allowWrite}
      onBack={goBack}
      onOpenTrip={openTrip}
      onSos={() => navigate(sosPath(bookingId))}
    />
  );
}

interface TripChatProps {
  bookingId: number;
  myId: number;
  peer?: string;
  route?: string;
  allowWrite?: () => boolean;
  onBack?: () => void;
  onOpenTrip?: () => void;
  onSos?: () => void;
}

/** Сам чат: рамка, шапка, лента, низ со строкой ввода и вся логика переписки. */
function TripChat({
  bookingId, myId, peer = "", route = "", allowWrite = () => true, onBack, onOpenTrip, onSos,
}: TripChatProps) {
  const { appText } = useLang();
  const peerInitial = (Array.from(peer.trim())[0] ?? "").toUpperCase();

  const frameRef = useRef<HTMLDivElement | null>(null);
  useViewportFrame(frameRef);

  // Страница чата — отдельный экран: то, что под ней, не должно ползти от прокрутки пальцем.
  useEffect(() => {
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, []);

  // ---- Состояние чата (перенесено из ActiveTripScreen) ----
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [textBusy, setTextBusy] = useState(false);
  const textSending = useRef(false);
  const ownerSession = useRef(getSessionGeneration()).current;
  const writePermission = useRef(allowWrite);
  writePermission.current = allowWrite;
  const writable = allowWrite();
  const canWrite = () => ownerSession === getSessionGeneration() && writePermission.current();
  const voiceScopeRef = useRef({ bookingId, myId, live: true });
  if (voiceScopeRef.current.bookingId !== bookingId || voiceScopeRef.current.myId !== myId) {
    voiceScopeRef.current = { bookingId, myId, live: true };
  }
  const voiceScope = voiceScopeRef.current;
  type VoiceIntent = { owner: string; bookingId: number; voiceUrl: string; key: string; scope: typeof voiceScope; epoch: number; attempted: boolean };
  const voiceIntent = useRef<VoiceIntent | null>(null);
  const voiceSending = useRef<VoiceIntent | null>(null);
  const [pendingVoice, setPendingVoice] = useState<VoiceIntent | null>(null);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [voiceUnknown, setVoiceUnknown] = useState(false);
  type Attachment = {
    scope: typeof voiceScope; blob: Blob; filename: string; voice: boolean; key: string; messageKey: string;
    abort: AbortController; retryV1: boolean | null; url?: string; sending: boolean;
  };
  const attachment = useRef<Attachment | null>(null);
  const [attachmentBusy, setAttachmentBusy] = useState(false);
  const [attachmentRetry, setAttachmentRetry] = useState(false);
  useEffect(() => {
    voiceScope.live = true;
    setPendingVoice(null);
    setVoiceBusy(false);
    setVoiceUnknown(false);
    setAttachmentBusy(false);
    setAttachmentRetry(false);
    return () => {
      voiceScope.live = false;
      if (voiceIntent.current?.scope === voiceScope) voiceIntent.current = null;
      if (voiceSending.current?.scope === voiceScope) voiceSending.current = null;
      if (attachment.current?.scope === voiceScope) {
        attachment.current.abort.abort();
        attachment.current = null;
      }
    };
  }, [voiceScope]);
  type Intent = { id: string; text: string; persisted: boolean; confirmed?: ChatMessage; acknowledgment: Promise<ChatMessage>; confirm: (m: ChatMessage) => void };
  const intentRef = useRef<Intent | null>(null);
  const [live, setLive] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [historyRefreshing, setHistoryRefreshing] = useState(false);
  const chatRef = useRef<ReturnType<typeof openBookingChat> | null>(null);
  const feedRef = useRef<HTMLDivElement | null>(null);
  const [pageVisible, setPageVisible] = useState(() => typeof document !== "undefined" && document.visibilityState === "visible");
  const [olderCursor, setOlderCursor] = useState<number | null>(null);
  const olderAnchor = useRef<{ id: number; top: number } | null>(null);
  const receipts = useChatReceipts({ bookingId, generation: ownerSession, userId: myId }, messages,
    feedRef, pageVisible, loaded && !loadError);
  const refreshReceipts = receipts.refresh;

  /** Правка/удаление: id сообщения, которое сейчас в работе. */
  const [menuId, setMenuId] = useState<number | null>(null);
  const [editId, setEditId] = useState<number | null>(null);
  const [editText, setEditText] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);

  /** Сколько сообщений ждёт сети (плашка «отправим, когда появится связь»). */
  const [queued, setQueued] = useState(() => outboxCount(bookingId, "message"));
  const [queuedRetrying, setQueuedRetrying] = useState(false);
  /** Вложение (голосовое или фото) не ушло — говорим об этом человеку. */
  const [attachNote, setAttachNote] = useState("");
  const [historyActionError, setHistoryActionError] = useState("");

  // All history reads share one pump. A newer signal/receipt invalidates the held
  // snapshot; only an accepted read may suppress rows absent from its start baseline.
  const history = useRef({
    alive: true, lifetime: 0, version: 0, busy: false,
    running: null as Promise<ChatMessage[] | null> | null,
    controller: null as AbortController | null,
    rows: [] as ChatMessage[], hidden: new Set<number>(), suppressed: new Set<number>(),
    authoritative: false, epoch: 0, floor: null as number | null, extend: false,
  }).current;
  const writeMessages = useCallback((rows: ChatMessage[]) => {
    if (!history.alive || ownerSession !== getSessionGeneration()) return;
    history.rows = rows;
    setMessages(rows);
  }, [history, ownerSession]);

  const readHistory = useCallback((invalidate = false): Promise<ChatMessage[] | null> => {
    if (!bookingId || !history.alive || ownerSession !== getSessionGeneration()) return Promise.resolve(null);
    // Empty polling/retry triggers join the current read. Only an actual change
    // can supersede its snapshot; otherwise a slow GET would starve every 7s.
    if (invalidate) history.version++;
    if (history.busy) return history.running ?? Promise.resolve(null);
    history.busy = true; // Commit synchronously before the adapter can yield/reenter.
    setHistoryRefreshing(true);
    const active = () => history.alive && ownerSession === getSessionGeneration();
    const work = (async (): Promise<ChatMessage[] | null> => {
      try {
        while (active()) {
          const version = history.version, lifetime = history.lifetime;
          const baseline = new Set(history.rows.filter(row => row.id > 0).map(row => row.id));
          const controller = new AbortController(); history.controller = controller;
          try {
            let page = await fetchChatMessagePage(bookingId, null, controller.signal);
            const chunks = [page.messages];
            let extend = history.extend;
            while (active() && version === history.version && lifetime === history.lifetime && page.has_more) {
              const before = page.next_before_id;
              if (before === null) throw new Error("Missing chat history cursor");
              const trustedFloor = history.floor !== null && before > history.floor;
              if (!trustedFloor && !extend) break;
              if (!trustedFloor) extend = false;
              page = await fetchChatMessagePage(bookingId, before, controller.signal);
              if (page.next_before_id !== null && page.next_before_id >= before) throw new Error("Invalid chat history cursor");
              chunks.unshift(page.messages);
            }
            if (!active()) return null;
            if (version !== history.version || lifetime !== history.lifetime) continue;
            const list = chunks.flat();
            history.floor = list[0]?.id ?? null;
            history.extend = false;
            setOlderCursor(page.has_more ? page.next_before_id : null);
            const present = new Set(list.map(row => row.id));
            for (const id of baseline) if (!present.has(id)) history.suppressed.add(id);
            const visible = list.filter(row => !history.hidden.has(row.id) && !history.suppressed.has(row.id));
            writeMessages(visible); setLoadError(false); setLoaded(true);
            refreshReceipts();
            return visible;
          } catch {
            if (!active()) return null;
            if (version !== history.version || lifetime !== history.lifetime) continue;
            olderAnchor.current = null;
            history.extend = false;
            setLoadError(true); setLoaded(true); return null;
          } finally {
            if (history.controller === controller) history.controller = null;
          }
        }
        return null;
      } finally {
        history.busy = false; history.running = null;
        if (active()) setHistoryRefreshing(false);
      }
    })();
    history.running = work;
    return work;
  }, [bookingId, history, ownerSession, refreshReceipts, writeMessages]);

  const upsert = useCallback((m: ChatMessage, stableNewVoice = false) => {
    if (!history.alive || ownerSession !== getSessionGeneration()) return;
    if (m.hidden_for_me === true) {
      if (m.sender_id !== myId || !Number.isSafeInteger(m.id) || m.id <= 0 || !m.request_id) return;
      history.hidden.add(m.id); history.version++;
      writeMessages(history.rows.filter(row => row.id !== m.id)); return;
    }
    if (history.hidden.has(m.id) || history.suppressed.has(m.id) || history.rows.some(row => row.id === m.id)) return;
    if ((history.authoritative || (history.epoch > 0 && !stableNewVoice)) && Number.isSafeInteger(m.id) && m.id > 0) {
      // A delayed frame/REST receipt may belong to a row hidden in another own
      // window. ACK/Outbox bookkeeping is separate; the GET alone permits display.
      void readHistory(true); return;
    }
    history.version++;
    writeMessages([...history.rows, m]);
  }, [history, myId, ownerSession, readHistory, writeMessages]);

  /** Сервер вернул обновлённое сообщение — подменяем его на месте, не дёргая всю историю. */
  const replace = useCallback((m: ChatMessage) => {
    if (!history.alive || ownerSession !== getSessionGeneration()) return;
    history.version++;
    if (history.hidden.has(m.id) || history.suppressed.has(m.id)) return;
    // A successful mutation confirms a known visible row even if the following
    // GET fails. Unknown/hidden rows still require authoritative admission.
    writeMessages(history.rows.map(row => row.id === m.id && !(row.deleted && !m.deleted) ? m : row));
    if (history.authoritative) void readHistory();
  }, [history, ownerSession, readHistory, writeMessages]);

  const loadHistory = useCallback(() => { void readHistory(); }, [readHistory]);
  const continuityLost = useCallback(() => {
    if (!history.alive || ownerSession !== getSessionGeneration()) return;
    refreshReceipts(true);
    history.epoch++;
    void readHistory(true);
  }, [history, ownerSession, readHistory, refreshReceipts]);

  useEffect(() => {
    let wasHidden = document.visibilityState === "hidden";
    const visibility = () => {
      if (document.visibilityState === "hidden") { wasHidden = true; continuityLost(); }
      else if (wasHidden) { wasHidden = false; continuityLost(); }
    };
    window.addEventListener("offline", continuityLost);
    window.addEventListener("online", continuityLost);
    document.addEventListener("visibilitychange", visibility);
    return () => {
      window.removeEventListener("offline", continuityLost);
      window.removeEventListener("online", continuityLost);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [continuityLost]);

  // История + WS.
  useEffect(() => {
    if (!bookingId || ownerSession !== getSessionGeneration()) return;
    history.alive = true; history.lifetime++;
    setLoaded(false);
    setLive(false);
    loadHistory();
    const chat = openBookingChat(bookingId, {
      senderId: myId,
      onAcknowledged: (message) => {
        if (ownerSession !== getSessionGeneration() || !message.request_id) return;
        const intent = intentRef.current;
        if (intent?.id === message.request_id) { intent.confirmed = message; intent.confirm(message); }
        // A late ACK can arrive during REST fallback. Cleanup failure never changes delivery success.
        void acknowledgeMessage(bookingId, message.request_id, ownerSession).catch(() => {});
      },
      onMessage: (message) => { upsert(message); refreshReceipts(); },
      onReceipts: (items) => { if (items.length) refreshReceipts(); },
      onHistoryChanged: () => {
        if (!history.alive || ownerSession !== getSessionGeneration()) return;
        history.authoritative = true;
        refreshReceipts(true);
        void readHistory(true);
      },
      onOpen: () => { setLive(true); refreshReceipts(); },
      onClose: () => { continuityLost(); setLive(false); },
      onError: () => { continuityLost(); setLive(false); },
    });
    chatRef.current = chat;
    return () => {
      history.alive = false; history.lifetime++; history.version++;
      history.controller?.abort();
      chat.close();
      chatRef.current = null;
    };
  }, [bookingId, myId, ownerSession, upsert, loadHistory, readHistory, history, continuityLost, refreshReceipts]);

  // Сеть вернулась → досылаем накопленное и забираем историю с сервера (она авторитетная).
  useEffect(() => {
    if (!bookingId || ownerSession !== getSessionGeneration()) return;
    const stop = watchOutbox(() => {
      if (!history.alive || ownerSession !== getSessionGeneration()) return;
      setQueued(outboxCount(bookingId, "message"));
      void readHistory(true);
    }, (bid, receipt) => { if (bid === bookingId) upsert(receipt); });
    const unsub = subscribeOutbox(() => {
      if (history.alive && ownerSession === getSessionGeneration()) setQueued(outboxCount(bookingId, "message"));
    });
    return () => {
      stop();
      unsub();
    };
  }, [bookingId, history, readHistory, ownerSession, upsert]);

  // Поллинг-фолбэк, когда живого WS нет.
  useEffect(() => {
    if (live || !loaded || ownerSession !== getSessionGeneration()) return;
    const iv = window.setInterval(() => {
      loadHistory();
    }, 7000);
    return () => window.clearInterval(iv);
  }, [live, loaded, bookingId, loadHistory, ownerSession]);

  // «Соединение восстанавливается»: показываем, если живой канал молчит дольше пары секунд
  // (пока сокет только подключается — не пугаем).
  const [reconnecting, setReconnecting] = useState(false);
  useEffect(() => {
    if (live || !loaded) {
      setReconnecting(false);
      return;
    }
    const t = window.setTimeout(() => setReconnecting(true), 2000);
    return () => window.clearTimeout(t);
  }, [live, loaded]);

  // ---- Лента: прижата к низу, открывается на последнем, не дёргает при чтении старого ----
  const listRef = useRef<HTMLDivElement | null>(null);
  const stickRef = useRef(true); // человек у нижнего края → новое подтягивает ленту
  const [atBottom, setAtBottom] = useState(true);
  const firstScrollDone = useRef(false);

  const scrollToEnd = useCallback((smooth: boolean) => {
    const el = feedRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  }, []);

  const onFeedScroll = useCallback(() => {
    const el = feedRef.current;
    if (!el) return;
    const near = isNearBottom(el.scrollTop, el.clientHeight, el.scrollHeight);
    stickRef.current = near;
    setAtBottom((prev) => (prev === near ? prev : near));
  }, []);

  function loadOlder() {
    const feed = feedRef.current;
    if (!feed || olderCursor === null || history.extend || historyRefreshing) return;
    const top = feed.getBoundingClientRect().top;
    const anchor = [...feed.querySelectorAll<HTMLElement>("[data-history-id]")]
      .find(node => node.getBoundingClientRect().bottom > top);
    if (anchor) olderAnchor.current = { id: Number(anchor.dataset.historyId), top: anchor.getBoundingClientRect().top };
    stickRef.current = false;
    history.extend = true;
    void readHistory(true);
  }

  useEffect(() => {
    firstScrollDone.current = false;
    stickRef.current = true;
    setAtBottom(true);
  }, [bookingId]);

  useLayoutEffect(() => {
    if (!loaded) return;
    if (!firstScrollDone.current) {
      // Первый показ — сразу на последнем сообщении, без анимации.
      firstScrollDone.current = true;
      stickRef.current = true;
      scrollToEnd(false);
      return;
    }
    const feed = feedRef.current;
    const anchor = olderAnchor.current;
    if (feed && anchor) {
      olderAnchor.current = null;
      const node = feed.querySelector(`[data-history-id="${anchor.id}"]`);
      if (node) feed.scrollTop += node.getBoundingClientRect().top - anchor.top;
      return;
    }
    const last = messages[messages.length - 1];
    // Своё сообщение показываем всегда; чужое — только если человек и так внизу.
    if (stickRef.current || (last && last.sender_id === myId)) {
      stickRef.current = true;
      scrollToEnd(false);
    }
  }, [messages, loaded, myId, scrollToEnd]);

  // Клавиатура выехала, фото догрузилось — высота ленты/списка поменялась: если человек
  // внизу, остаёмся внизу.
  useEffect(() => {
    const feed = feedRef.current;
    const list = listRef.current;
    if (!feed || !list || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      if (stickRef.current) scrollToEnd(false);
    });
    ro.observe(feed);
    ro.observe(list);
    return () => ro.disconnect();
  }, [scrollToEnd]);

  // ---- Непрочитанные: метка живёт в памяти и привязана ко входу (utils/tripChat.js) ----
  const generation = getSessionGeneration();
  const [seenId, setSeenId] = useState<number>(() => getSeen(generation, bookingId));
  useEffect(() => {
    const onVis = () => setPageVisible(document.visibilityState === "visible");
    onVis();
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);
  useEffect(() => {
    setSeenId(getSeen(generation, bookingId));
  }, [generation, bookingId]);
  useEffect(() => {
    if (!loaded || loadError || receipts.unread !== null) return;
    const top = newestId(messages);
    if (seenId === NO_MARK) {
      // Первый показ: уже загруженная история считается прочитанной — лучше не показать
      // бейдж, чем «12 новых» на переписку, которую человек давно прочёл.
      setSeenId(setSeen(generation, bookingId, top));
      return;
    }
    // Прочитано — только то, что человек правда видит: лента внизу, страница на экране.
    if (atBottom && pageVisible && top > seenId) {
      setSeenId(setSeen(generation, bookingId, top));
    }
  }, [loaded, loadError, messages, atBottom, pageVisible, seenId, generation, bookingId, receipts.unread]);
  const unread = receipts.unread ?? unreadCount(messages, seenId, myId);
  const newestOwnMarked = messages.reduce<number | null>((last, message) =>
    message.sender_id === myId && !message.deleted && receipts.items.has(message.id) ? message.id : last, null);

  // ---- Отправка ----
  // Общая отправка (поле ввода и быстрые ответы): живой сокет, фолбэк — REST.
  async function sendText(t: string, attachmentMessageKey?: string): Promise<boolean> {
    if (!t || textSending.current || !canWrite()) return false;
    const currentSession = () => ownerSession === getSessionGeneration();
    textSending.current = true;
    setTextBusy(true);
    setAttachNote("");
    // A manual retry of the rejected draft keeps its original identity. Editing creates a new intent.
    let intent = intentRef.current;
    if (!intent || intent.text !== t || (attachmentMessageKey && intent.id !== attachmentMessageKey)) {
      let confirm!: (m: ChatMessage) => void;
      const acknowledgment = new Promise<ChatMessage>(resolve => { confirm = resolve; });
      intent = { id: attachmentMessageKey ?? createOutboxId(), text: t, persisted: false, acknowledgment, confirm };
      intentRef.current = intent;
    }
    try {
      if (!intent.persisted) {
        try { await enqueue(bookingId, "message", t, intent.id); }
        catch {
          if (!currentSession()) return false;
          if (!attachmentMessageKey) setText(current => current || t);
          setAttachNote(appText("Не получилось отправить. Проверь сеть.", "Ебәреп булманы. Селтәрҙе тикшер."));
          return false;
        }
        if (!currentSession()) return false;
        intent.persisted = true;
      }
      try {
        const currentIntent = intent;
        const discardClosedIntent = async () => {
          await acknowledgeMessage(bookingId, currentIntent.id, ownerSession).catch(() => {});
          if (intentRef.current === currentIntent) intentRef.current = null;
          return false;
        };
        if (!canWrite()) return await discardClosedIntent();
        const liveMessage = await chatRef.current?.send(t, intent.id);
        if (!currentSession()) return false;
        if (!liveMessage && !intent.confirmed && !canWrite()) return await discardClosedIntent();
        const message = liveMessage ?? intent.confirmed ?? await Promise.race([
          sendMessageRest(bookingId, t, undefined, intent.id), intent.acknowledgment,
        ]);
        if (!currentSession()) return false;
        upsert(message);
        intent.confirmed = message;
        // The server already committed: a failed local removal must not restore text/new UUID.
        await acknowledgeMessage(bookingId, intent.id, ownerSession).catch(() => {});
        if (!currentSession()) return false;
        if (intentRef.current === intent) intentRef.current = null;
        return true;
      } catch (error) {
        if (!currentSession()) return false;
        if (intent.confirmed) {
          if (intentRef.current === intent) intentRef.current = null;
          return true;
        }
        if (isPermanentRejection(error)) {
          // Preserve the existing rejection policy; same-screen manual retry retains this UUID.
          try { await acknowledgeMessage(bookingId, intent.id, ownerSession); intent.persisted = false; }
          catch { /* Same durable key remains if cleanup cannot commit. */ }
          if (!currentSession()) return false;
          if (!attachmentMessageKey) setText(current => current || t);
          setAttachNote(appText("Не получилось отправить. Проверь сеть.", "Ебәреп булманы. Селтәрҙе тикшер."));
          return false;
        }
        // No confirmation (network, timeout, 429 or 5xx): the saved action survives restart.
        setQueued(outboxCount(bookingId, "message"));
        if (intentRef.current === intent) intentRef.current = null;
        return true;
      }
    } finally {
      textSending.current = false;
      if (currentSession()) setTextBusy(false);
    }
  }

  async function uploadAttachment(attempt: Attachment) {
    const current = () => attempt.scope.live && voiceScopeRef.current === attempt.scope &&
      attachment.current === attempt && canWrite();
    if (!current() || attempt.sending) return;
    attempt.sending = true;
    setAttachmentBusy(true);
    setAttachmentRetry(false);
    setAttachNote("");
    try {
      if (!attempt.url) {
        attempt.retryV1 ??= await chatMediaRetrySupported(attempt.abort.signal, ownerSession);
        if (!current()) return;
        attempt.url = await uploadBookingChatMedia(attempt.blob, attempt.filename, attempt.voice, attempt.abort.signal,
          ownerSession, attempt.retryV1 ? attempt.key : undefined);
      }
      if (!current()) return;
      if (attempt.voice) await sendVoice(attempt.url);
      else if (!await sendText(IMG_PREFIX + attempt.url, attempt.messageKey)) {
        if (current()) {
          setAttachmentRetry(true);
          setAttachNote(appText("Не удалось подтвердить действие. Проверь связь и повтори.",
            "Ғәмәлде раҫлап булманы. Бәйләнеште тикшереп ҡабатла."));
        }
        return;
      }
      if (current()) attachment.current = null;
    } catch (error) {
      if (!current()) return;
      const retry = attempt.retryV1 !== false && (!(error instanceof ApiError) || error.status === 0 || error.status >= 500 ||
        error.status === 408 || error.status === 429 || error.code === "chat_media_retry_unavailable");
      if (!retry) attachment.current = null;
      setAttachmentRetry(retry);
      setAttachNote(error instanceof ApiError && error.status >= 400 && error.status < 500 ? error.message :
        retry ? appText("Не удалось подтвердить действие. Проверь связь и повтори.",
          "Ғәмәлде раҫлап булманы. Бәйләнеште тикшереп ҡабатла.") :
        attempt.voice ? appText("Не получилось загрузить запись. Проверь сеть и запиши ещё раз.",
          "Яҙманы тейәп булманы. Селтәрҙе тикшереп, тағы яҙып ҡара.") :
        appText("Фото не отправилось. Попробуй ещё раз.", "Фото китмәне. Тағы ҡабатла."));
    } finally {
      attempt.sending = false;
      if (attempt.scope.live && voiceScopeRef.current === attempt.scope && ownerSession === getSessionGeneration()) {
        setAttachmentBusy(false);
      }
    }
  }

  async function attach(blob: Blob, filename: string, voice: boolean) {
    if (!voiceScope.live || voiceScopeRef.current !== voiceScope || attachment.current?.sending || (voice && voiceIntent.current) ||
      !canWrite()) return;
    attachment.current?.abort.abort();
    const attempt: Attachment = { scope: voiceScope, blob, filename, voice, retryV1: null, sending: false,
      key: newChatMediaKey(), messageKey: createOutboxId(), abort: new AbortController() };
    attachment.current = attempt;
    await uploadAttachment(attempt);
  }

  async function retryQueuedMessages() {
    const current = () => history.alive && ownerSession === getSessionGeneration();
    if (!current() || !canWrite() || queued === 0 || queuedRetrying || textSending.current) return;
    setQueuedRetrying(true);
    setAttachNote("");
    try {
      const processed = await flushOutbox({ bookingId, generation: ownerSession });
      if (current() && processed) void readHistory(true);
    } catch {
      if (current()) setAttachNote(appText("Не удалось проверить очередь сообщений. Повтори.",
        "Хәбәрҙәр сиратын тикшереп булманы. Ҡабатла."));
    } finally {
      if (current()) {
        setQueued(outboxCount(bookingId, "message"));
        setQueuedRetrying(false);
      }
    }
  }

  /** Голос уходит по REST: сокет передаёт только текст, а ссылку надо положить в поле. */
  async function sendVoice(voiceUrl: string) {
    const active = () => voiceScope.live && voiceScopeRef.current === voiceScope && ownerSession === getSessionGeneration();
    if (!voiceUrl || !active() || !canWrite() || voiceSending.current) return;
    let intent = voiceIntent.current;
    // Не затираем непроверенную запись новым диктантом. Сначала — подтверждение или уход из чата.
    if (intent && intent.voiceUrl !== voiceUrl) return;
    if (!intent) {
      intent = { owner: ownerSession, bookingId, voiceUrl, key: createOutboxId(), scope: voiceScope, epoch: history.epoch, attempted: false };
      voiceIntent.current = intent; // Ключ и URL живут только в этом экране, до первого POST.
    }
    const pending = intent;
    const firstAttempt = !pending.attempted;
    pending.attempted = true;
    const current = () => active() && voiceIntent.current === pending;
    const confirms = (message: ChatMessage) => Number.isSafeInteger(message.id) && message.id > 0 &&
      message.sender_id === myId && (message.hidden_for_me === true
        ? message.request_id === pending.key : message.voice_url === pending.voiceUrl && !message.deleted);
    const acknowledge = (message: ChatMessage) => {
      if (!current() || !confirms(message)) return false;
      upsert(message, firstAttempt && pending.epoch === history.epoch);
      voiceIntent.current = null;
      setPendingVoice(null);
      setVoiceUnknown(false);
      setAttachNote("");
      return true;
    };
    voiceSending.current = pending;
    setPendingVoice(pending);
    setVoiceBusy(true);
    setVoiceUnknown(false);
    setAttachNote("");
    try {
      const message = await sendMessageRest(pending.bookingId, "", pending.voiceUrl, pending.key, pending.owner);
      if (!current()) return;
      if (!acknowledge(message)) throw new Error("Unconfirmed voice reply");
    } catch {
      if (!current()) return;
      // Ответ мог пропасть ПОСЛЕ сохранения. Голос не входит в текстовую офлайн-очередь.
      setVoiceUnknown(true);
      setAttachNote(appText(
        "Не удалось подтвердить отправку голосового. Проверь связь и повтори отправку.",
        "Тауыштың ебәрелеүен раҫлап булманы. Селтәрҙе тикшереп, ҡабат ебәр.",
      ));
      try {
        const history = await readHistory(true);
        if (!current()) return;
        const confirmed = history?.find(confirms);
        if (confirmed) acknowledge(confirmed);
      } catch { /* Нет подтверждённой истории — исходная запись и ключ ждут ручного повтора. */ }
    } finally {
      if (voiceSending.current === pending) {
        voiceSending.current = null;
        if (active()) setVoiceBusy(false);
      }
    }
  }

  /** Сохранить правку своего сообщения. Пустой текст = отмена, а не «стереть текст». */
  async function saveEdit(msgId: number) {
    if (!history.alive || !canWrite()) return;
    const t = editText.trim();
    if (!t || busyId) {
      setEditId(null);
      return;
    }
    setBusyId(msgId);
    setAttachNote("");
    history.version++;
    try {
      const edited = await editMessage(bookingId, msgId, t);
      if (!history.alive || ownerSession !== getSessionGeneration()) return;
      replace(edited);
      setEditId(null);
    } catch {
      if (!history.alive || ownerSession !== getSessionGeneration()) return;
      // Поле остаётся открытым. Ответ мог потеряться уже после сохранения —
      // результат неизвестен, текст можно явно отправить ещё раз.
      setAttachNote(
        appText("Не удалось подтвердить изменение. Проверь связь и повтори.", "Үҙгәртеүҙе раҫлап булманы. Бәйләнеште тикшереп ҡабатла.")
      );
    } finally {
      if (history.alive && ownerSession === getSessionGeneration()) setBusyId(null);
    }
  }

  /** Удалить: у всех (только своё) или скрыть у себя. */
  async function removeMessage(msgId: number, scope: "all" | "me") {
    if (busyId || !history.alive || ownerSession !== getSessionGeneration() || (scope === "all" && !canWrite())) return;
    setMenuId(null);
    setBusyId(msgId);
    setHistoryActionError("");
    history.version++;
    try {
      const m = await deleteMessage(bookingId, msgId, scope);
      if (!history.alive || ownerSession !== getSessionGeneration()) return;
      // «У себя» сервер не возвращает пустой текст — просто убираем из своего списка.
      if (scope === "me") {
        history.authoritative = true; history.hidden.add(msgId); history.version++;
        writeMessages(history.rows.filter(row => row.id !== msgId));
        void readHistory();
      } else replace(m);
    } catch {
      if (!history.alive || ownerSession !== getSessionGeneration()) return;
      // Сообщение осталось на месте — но человек нажал «удалить» и ждёт,
      // что оно исчезнет. Молчание он прочитает как «кнопка не работает».
      setHistoryActionError(
        appText("Не удалось подтвердить удаление. Проверь связь и повтори.", "Юйыуҙы раҫлап булманы. Бәйләнеште тикшереп ҡабатла.")
      );
    } finally {
      if (history.alive && ownerSession === getSessionGeneration()) setBusyId(null);
    }
  }

  async function send() {
    const t = text.trim();
    if (!t) return;
    const sessionAtStart = getSessionGeneration();
    if (await sendText(t)) {
      if (sessionAtStart === getSessionGeneration()) setText((current) => (current.trim() === t ? "" : current));
    }
  }

  const showJump = !atBottom && messages.length > 0;
  const canRetryAttachment = attachmentRetry && attachment.current?.scope === voiceScope && ownerSession === getSessionGeneration();

  return (
    <div className="tchat" ref={frameRef} data-kb="0">
      {/* Шапка: назад, собеседник и маршрут, к поездке, SOS */}
      <header className="tchat__head">
        <div className="tchat__head-in">
          <button
            type="button"
            className="tchat__iconbtn tchat__back"
            onClick={onBack}
            aria-label={appText("Назад", "Артҡа")}
          >
            <span className="tchat__flip">
              <IconChevron size={22} />
            </span>
          </button>
          {peerInitial && (
            <span className="tchat__avatar" aria-hidden>
              {peerInitial}
            </span>
          )}
          <div className="tchat__who">
            <h1>{peer || appText("Чат по поездке", "Сәфәр буйынса чат")}</h1>
            {route && <p>{route}</p>}
          </div>
          <button
            type="button"
            className="tchat__iconbtn"
            onClick={onOpenTrip}
            aria-label={appText("Открыть поездку", "Сәфәрҙе асыу")}
          >
            <IconCar size={22} />
          </button>
          <button
            type="button"
            className="tchat__iconbtn tchat__sos"
            onClick={onSos}
            aria-label={appText("Экстренный вызов", "Ашығыс саҡырыу")}
          >
            <IconWarn size={22} />
          </button>
        </div>
      </header>

      {/* Лента на всю высоту, прижата к низу */}
      <div className="tchat__main">
        <div className="tchat__feed" ref={feedRef} onScroll={onFeedScroll}>
          <div className="tchat__list" ref={listRef}>
            {!loaded && (
              <div className="chat__loading" aria-live="polite">
                <span className="skeleton chat__skeleton" />
                <span className="skeleton chat__skeleton chat__skeleton--mine" />
                <span className="skeleton chat__skeleton" />
              </div>
            )}
            {loaded && loadError && messages.length === 0 && (
              <div className="chat__empty" role="alert">
                <p>{appText("Не удалось загрузить чат.", "Чатты йөкләп булманы.")}</p>
                <button
                  type="button"
                  className="btn-soft tchat__retry"
                  onClick={() => {
                    setLoaded(false);
                    loadHistory();
                  }}
                >
                  {appText("Повторить", "Ҡабатлау")}
                </button>
              </div>
            )}
            {loaded && !loadError && messages.length === 0 && (
              <p className="chat__empty">
                {writable
                  ? appText("Напиши первым — обсудите детали встречи.", "Беренсе булып яҙ — осрашыуҙы һөйләшегеҙ.")
                  : appText("Сообщений пока нет.", "Әлегә хәбәрҙәр юҡ.")}
              </p>
            )}
            {olderCursor !== null && (
              <button type="button" className="btn-soft tchat__retry" disabled={historyRefreshing} onClick={loadOlder}>
                {appText("Загрузить ранние сообщения", "Элекке хәбәрҙәрҙе йөкләргә")}
              </button>
            )}
            {messages.map((m) => {
              const mine = m.sender_id === myId;
              const receipt = mine ? receipts.items.get(m.id) : undefined;
              const mark = receipt?.peer_read ? "read" : receipt?.peer_delivered ? "delivered" : "sent";
              const label = mark === "read" ? appText("Прочитано", "Уҡылған")
                : mark === "delivered" ? appText("Доставлено", "Еткерелгән")
                  : appText("Отправлено", "Ебәрелгән");
              // Своё текстовое можно поправить, удалить у всех или скрыть у себя.
              // Чужое — только скрыть у себя: чужие слова не наши.
              const canEdit = writable && mine && !m.deleted && !m.voice_url;
              if (m.deleted) {
                return (
                  <div key={m.id} data-history-id={m.id} className={"bubble bubble--gone" + (mine ? " bubble--mine" : "")}>
                    {appText("Сообщение удалено", "Хәбәр юйылды")}
                  </div>
                );
              }
              return (
                <div key={m.id} data-history-id={m.id} data-message-id={!mine ? m.id : undefined} className={"msg" + (mine ? " msg--mine" : "")}>
                  <div className={"bubble" + (mine ? " bubble--mine" : "")}>
                    {m.from_admin && <span className="bubble__admin">Юлдаш ✓</span>}

                    {writable && editId === m.id ? (
                      <div className="bubble__edit">
                        <input
                          value={editText}
                          autoFocus
                          onChange={(e) => setEditText(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") void saveEdit(m.id);
                            if (e.key === "Escape") setEditId(null);
                          }}
                          aria-label={appText("Поправить сообщение", "Хәбәрҙе төҙәтеү")}
                        />
                        <button type="button" onClick={() => void saveEdit(m.id)} disabled={busyId === m.id}>
                          {appText("Сохранить", "Һаҡлау")}
                        </button>
                        <button type="button" onClick={() => setEditId(null)}>
                          {appText("Отмена", "Баш тартыу")}
                        </button>
                      </div>
                    ) : (
                      <>
                        {m.voice_url ? <VoiceBubble url={m.voice_url} /> : <ChatMessageBody text={m.text} />}
                        {m.edited && (
                          <span className="bubble__edited">{appText("изменено", "төҙәтелгән")}</span>
                        )}
                        <button
                          type="button"
                          className="bubble__more"
                          aria-label={appText("Действия с сообщением", "Хәбәр менән эштәр")}
                          onClick={() => setMenuId(menuId === m.id ? null : m.id)}
                        >
                          ⋯
                        </button>
                      </>
                    )}

                    {menuId === m.id && (
                      <div className="bubble__menu" role="menu">
                        {canEdit && (
                          <button
                            type="button"
                            role="menuitem"
                            onClick={() => {
                              setEditText(m.text);
                              setEditId(m.id);
                              setMenuId(null);
                            }}
                          >
                            {appText("Поправить", "Төҙәтергә")}
                          </button>
                        )}
                        {writable && mine && (
                          <button
                            type="button"
                            role="menuitem"
                            className="bubble__menu-danger"
                            onClick={() => void removeMessage(m.id, "all")}
                          >
                            {appText("Удалить у всех", "Барыһынан юйырға")}
                          </button>
                        )}
                        <button type="button" role="menuitem" onClick={() => void removeMessage(m.id, "me")}>
                          {appText("Скрыть у себя", "Үҙемдән йәшерергә")}
                        </button>
                      </div>
                    )}
                  </div>
                  {receipt && (
                    <span className={`bubble__status bubble__status--${mark}`} role="img"
                      aria-label={mark === "read" ? appText("Сообщение прочитано", "Хәбәр уҡылған")
                        : mark === "delivered" ? appText("Сообщение доставлено", "Хәбәр еткерелгән")
                          : appText("Сообщение отправлено", "Хәбәр ебәрелгән")}>
                      {mark === "sent" ? <IconCheck size={16} /> : <IconCheckDouble size={16} />}
                      {m.id === newestOwnMarked && <span aria-hidden>{label}</span>}
                    </span>
                  )}
                  <ChatFlagPlate flag={m.flag} mine={mine} />
                </div>
              );
            })}
          </div>
        </div>

        {/* «К новым»: листаешь старое — лента не дёргается, а кнопка с числом ведёт вниз */}
        {showJump && (
          <button
            type="button"
            className="tchat__jump"
            onClick={() => {
              stickRef.current = true;
              scrollToEnd(true);
            }}
            aria-label={
              unread > 0
                ? appText(`К новым сообщениям: ${unread}`, `Яңы хәбәрҙәргә: ${unread}`)
                : appText("К новым сообщениям", "Яңы хәбәрҙәргә")
            }
          >
            <span className="tchat__jump-ico" aria-hidden>
              <IconChevron size={22} />
            </span>
            {unread > 0 && (
              <span className="tchat__badge" aria-hidden>
                {unread > 99 ? "99+" : unread}
              </span>
            )}
          </button>
        )}
      </div>

      {/* Низ: всегда у нижнего края экрана */}
      <div className="tchat__foot">
        <div className="tchat__foot-in">
          <ChatSafetyDisclaimer />
          {loaded && loadError && messages.length > 0 && (
            <div className="chat__queued tchat__strip" role="alert">
              <p>{appText("Не удалось обновить чат. Проверь связь и повтори.", "Чатты яңыртып булманы. Бәйләнеште тикшереп ҡабатла.")}</p>
              <button type="button" className="btn-soft tchat__retry" disabled={historyRefreshing} onClick={loadHistory}>
                {appText("Повторить", "Ҡабатлау")}
              </button>
            </div>
          )}
          {loaded && historyRefreshing && (
            <div className="chat__queued tchat__strip" role="status">
              {appText("Обновляем переписку…", "Яҙышыуҙы яңыртабыҙ…")}
            </div>
          )}
          {reconnecting && (
            <div className="chat__queued tchat__strip" role="status">
              {appText("Соединение восстанавливается…", "Бәйләнеш тергеҙелә…")}
            </div>
          )}
          {/* Написал на трассе без связи — сообщение не пропало, ждёт сети */}
          {historyActionError && <div className="chat__queued tchat__strip" role="status">{historyActionError}</div>}
          {writable && queued > 0 && (
            <div className="chat__queued tchat__strip" role="status">
              <p>{appText(
                `${queued} ${queuedWordRu(queued)} сети — отправим сами`,
                `${queued} хат селтәрҙе көтә — үҙебеҙ ебәрербеҙ`
              )}</p>
              <button type="button" className="btn-soft tchat__retry" disabled={queuedRetrying || textBusy}
                onClick={() => void retryQueuedMessages()}>
                {queuedRetrying ? appText("Отправляем…", "Ебәрәбеҙ…")
                  : appText("Повторить отправку сообщений", "Хәбәрҙәрҙе ҡабат ебәреү")}
              </button>
            </div>
          )}
          {writable && (attachNote || canRetryAttachment) && (
            <div className="chat__queued tchat__strip tchat__attachment-status" role="status">
              {attachNote && <span>{attachNote}</span>}
              {canRetryAttachment && (
                <button type="button" className="btn-soft tchat__retry" disabled={attachmentBusy}
                  onClick={() => { if (attachment.current) void uploadAttachment(attachment.current); }}>
                  {appText("Повторить", "Ҡабатлау")}
                </button>
              )}
            </div>
          )}
          {writable && voiceUnknown && pendingVoice?.scope === voiceScope && ownerSession === getSessionGeneration() && (
            <button type="button" className="btn-soft tchat__retry" disabled={voiceBusy}
              onClick={() => void sendVoice(pendingVoice.voiceUrl)}>
              {appText("Повторить отправку", "Ҡабат ебәреү")}
            </button>
          )}
          {writable ? (
            <>
              <QuickReplies onPick={(t) => void sendText(t)} />
              <div className="chat__input tchat__input">
                <input
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void send();
                  }}
                  placeholder={appText("Сообщение…", "Хат…")}
                  maxLength={4000}
                  enterKeyHint="send"
                  aria-label={appText("Сообщение", "Хәбәр")}
                />
                <ChatPhotoButton disabled={attachmentBusy}
                  onAttachment={(file) => attach(file, file.name, false)} onProblem={setAttachNote} />
                <ChatVoiceButton bookingId={bookingId} disabled={pendingVoice != null || attachmentBusy}
                  onAttachment={(blob, filename) => attach(blob, filename, true)} onProblem={setAttachNote} />
                <button type="button" onClick={() => void send()} disabled={textBusy} aria-label={appText("Отправить", "Ебәреү")}>
                  <IconArrow size={20} />
                </button>
              </div>
            </>
          ) : (
            <div className="chat__queued tchat__strip" role="status">
              {appText("Переписка доступна для чтения.", "Яҙышыуҙы уҡырға мөмкин.")}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
