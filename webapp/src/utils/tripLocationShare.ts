// ================================================================
//  Точка водителя с сайта → тот же канал, что у Android: WS /ws/trip/{id}/location.
//  Зеркало Android TripLocationService.kt + LocationSocket.kt (паритет 16.10.2026).
//
//  Раньше водитель с сайта точку не отправлял вовсе: пассажир и мама по ссылке видели
//  машину, только если водитель ехал с приложением.
//
//  Личные данные (AGENTS.md §7, §8):
//   • Публикацию разрешает только живое действие водителя в этой вкладке (rideLocationShare).
//     Открытие активной поездки и разрешение ОС сами не начинают передачу.
//   • Кому и когда точку показывать, решает СЕРВЕР (`visibility.trip_is_live`: после «Выехал»
//     или за час до выезда). Клиент своих правил показа не придумывает — только отправляет.
//   • Координаты не пишем ни в журнал (console), ни в аналитику — только в канал поездки.
//   • Без места экран не падает: состояние «закрыт доступ» с подсказкой и «Повторить».
//   • Передачу держит поездка или кабинет водителя в этой вкладке; холодное открытие страницы
//     не восстанавливает разрешение (фоновой службы, как в Android, у сайта нет).
//
//  Здесь только логика с подставными зависимостями (геолокация, сокет, часы), без React —
//  её исполняет набор `tests/driver-location-share-test.mjs`.
// ================================================================

/** Что видит водитель под кнопками статуса. */
export type ShareState =
  | "resolving" // отправка приостановлена: проверяем собственные брони и новый канал
  | "asking" // браузер спрашивает доступ / ищет первую точку
  | "sharing" // точка уходит в канал поездки
  | "reconnecting" // точка есть, а связи с сервером нет — переподключаемся
  | "poor-quality" // точность плохая; ждём подтверждения качества следующей точки
  | "denied" // доступ к месту закрыт
  | "unavailable" // место не определяется (выключен GPS, нет сигнала)
  | "unsupported" // браузер не умеет геолокацию
  | "ended"; // поездка закончилась на сервере — больше не шлём

/** Не чаще раза в 7 секунд — как Android (TripLocationService.MIN_INTERVAL_MS). */
export const SEND_EVERY_MS = 7000;
/** «Поездка ещё не активна» — мягкий повтор раз в 15 с, не больше 40 раз (LocationSocket.kt). */
export const SOFT_RETRY_MS = 15_000;
export const MAX_SOFT_RETRIES = 40;
/** Обрыв связи — повтор с паузой 1, 2, 4… но не реже раза в 30 с (LocationSocket.kt). */
export const MAX_RECONNECT_MS = 30_000;
const MAX_ACCURACY_METRES = 300;
const MAX_LOCATION_SEQ = 2 ** 31 - 1;

/**
 * Водитель в пути — пора просить место. Только водитель и только живая бронь:
 * «Выехал» / «Подъезжаю» уже отмечены или пассажир сам нажал «Я сел».
 */
export function driverInTransit(
  role: string | null | undefined,
  status: string | null | undefined,
  phase: string | null | undefined
): boolean {
  if (role !== "driver") return false;
  if (status === "onboard") return true;
  return status === "confirmed" && (phase === "departed" || phase === "arriving");
}

/** Адрес канала точки — тот же, что у Android LocationSocket. */
export function tripLocationUrl(wsBase: string, bookingId: number): string {
  return `${wsBase}/ws/trip/${bookingId}/location`;
}

type LocationFix = { lat: number; lng: number; bearing: number | null; accuracy: number };

/** Кадр точки с точностью и номером для ответа сервера. */
export function locationFrame({ lat, lng, bearing, accuracy }: LocationFix, nowMs: number, seq: number): string {
  const frame: { type: "loc"; lat: number; lng: number; ts: number; accuracy: number; seq: number; bearing?: number } = {
    type: "loc",
    lat,
    lng,
    ts: Math.floor(nowMs / 1000),
    accuracy,
    seq,
  };
  if (typeof bearing === "number" && Number.isFinite(bearing)) frame.bearing = bearing;
  return JSON.stringify(frame);
}

/** Минимум того, что нужно от navigator.geolocation (легко подделать в наборе). */
export interface GeoLike {
  watchPosition(
    ok: (p: { coords: { latitude: number; longitude: number; heading?: number | null; accuracy?: number } }) => void,
    fail: (e: { code: number }) => void,
    opts?: { enableHighAccuracy?: boolean; maximumAge?: number; timeout?: number }
  ): number;
  clearWatch(id: number): void;
}

/** Минимум того, что нужно от WebSocket. */
export interface SocketLike {
  readonly readyState: number;
  onopen: ((ev: unknown) => void) | null;
  onclose: ((ev: { code: number; reason: string }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
  onmessage: ((ev: unknown) => void) | null;
  send(data: string): void;
  close(code?: number, reason?: string): void;
}

export interface ShareDeps {
  /** `navigator.geolocation` или null, если браузер не умеет. */
  geolocation: GeoLike | null;
  /** Открыть сокет канала точки (`new WebSocket(tripLocationUrl(...))`). */
  openSocket: () => SocketLike;
  /** Токен для первого кадра {type:"auth"} — как в чате, не в адресе. */
  token: () => string | null;
  now: () => number;
  setTimer: (fn: () => void, ms: number) => unknown;
  clearTimer: (t: unknown) => void;
  onState: (s: ShareState) => void;
  /** Сессия та же (не вышли и не сменили аккаунт)? Иначе — тихо останавливаемся. */
  isCurrent?: () => boolean;
  /**
   * Сервер отверг ключ входа: тихо обновить его тем же общим полётом, что у запросов после 401.
   * true — ключ уже другой; false — обновление отказано (вход отозван); исключение — нет сети.
   */
  refreshToken?: (rejected: string) => Promise<boolean>;
  /** Подписка на «сеть вернулась» (`window` «online»); возвращает отписку. */
  subscribeOnline?: (fn: () => void) => () => void;
  /**
   * Отправка кончилась насовсем и почему (Д2, отправка на весь рейс — rideLocationShare.ts): «trip» — сервер
   * закрыл канал брони (завершена, отменена, неявка, блок, не наша), «auth» — входа больше нет или ключ
   * отозван, «gave-up» — бронь так и не стала активной. Состояние на экране — то же «ended».
   */
  onEnd?: (why: ShareEnd) => void;
  /** Можно ли слать точку прямо сейчас (Д2: срок несущей брони, потолок рейса). false — точку не шлём. */
  allowSend?: () => boolean;
  /** Отказ геодоступа отзывает право вкладки; повторная выдача ОС его не восстанавливает. */
  onPermissionDenied?: () => void;
}

export type ShareEnd = "trip" | "auth" | "gave-up" | "boarding-corrected";

export interface ShareHandle {
  /** Остановить всё: слежение за местом, сокет, таймеры. Повторный вызов безопасен. */
  stop(): void;
  /** «Повторить» после отказа или «место не определяется» — спросить заново. */
  retry(): void;
}

const OPEN = 1; // WebSocket.OPEN — без глобального WebSocket в наборе проверок

/**
 * Начать отправку точки водителя. Сокет открываем только когда есть первая точка:
 * отказ в доступе к месту не должен оставлять за собой пустое соединение.
 */
export function startDriverLocationShare(deps: ShareDeps): ShareHandle {
  let stopped = false;
  let watchId: number | null = null;
  let socket: SocketLike | null = null;
  let authed = false;
  let timer: unknown = null;
  /** Отложенная отправка последней точки: сдвиг пришёл раньше 7 с — уйдёт, когда они пройдут. */
  let trail: unknown = null;
  let attempt = 0;
  let softAttempt = 0;
  /** Повторы после отказа в ключе — отдельная лестница: её не сбрасывает открытие соединения,
   *  после которого сервер тут же снова отказал. Сбрасывается, когда точки снова пошли. */
  let tokenAttempt = 0;
  /** Ключ, который сервер отверг: с ним больше не подключаемся — ждём обновлённый. */
  let rejectedToken: string | null = null;
  /** Чего ждёт назначенный повтор: обрыва сети, подтверждения брони или нового ключа. */
  let waiting: "net" | "soft" | "token" | null = null;
  let authedAt = 0;
  let lastSentAt = Number.NEGATIVE_INFINITY;
  let last: LocationFix | null = null;
  let seq = 0;
  let pendingQuality: { seq: number; fix: LocationFix } | null = null;
  let poorQuality = false;
  let watchGeneration = 0;
  let state: ShareState | null = null;

  const current = () => !stopped && (deps.isCurrent ? deps.isCurrent() : true);
  const setState = (s: ShareState) => {
    if (poorQuality && (s === "asking" || s === "sharing" || s === "reconnecting" || s === "unavailable")) {
      s = "poor-quality";
    }
    if (state === s) return;
    state = s;
    deps.onState(s);
  };

  function clearWatch() {
    watchGeneration++;
    if (watchId !== null && deps.geolocation) deps.geolocation.clearWatch(watchId);
    watchId = null;
  }

  function clearTimerIfAny() {
    if (timer !== null) deps.clearTimer(timer);
    timer = null;
    clearTrail();
  }

  function clearTrail() {
    if (trail !== null) deps.clearTimer(trail);
    trail = null;
  }

  function rejectFix(rejected = last) {
    // Ответ относится к отправленному замеру. Более новый может ждать конца паузы.
    if (last === rejected) {
      last = null;
      clearTrail();
    }
    pendingQuality = null;
    poorQuality = true;
    setState("poor-quality");
  }

  function closeSocket() {
    const s = socket;
    socket = null;
    authed = false;
    pendingQuality = null;
    if (!s) return;
    s.onopen = s.onclose = s.onerror = s.onmessage = null;
    try {
      s.close(1000);
    } catch {
      /* уже закрыт — нечего закрывать */
    }
  }

  function halt(final?: ShareState) {
    last = null;
    clearWatch();
    clearTimerIfAny();
    closeSocket();
    if (final) setState(final);
  }

  /** Насовсем: слежение за местом снято, соединение закрыто, повторов не будет. */
  function retire(final?: ShareState) {
    halt(final);
    stopped = true;
    unsubscribeOnline?.();
  }

  /** Конец с причиной: экран видит «ended», отправка на весь рейс — почему (Д2). */
  function end(why: ShareEnd) {
    if (stopped) return;
    retire("ended");
    deps.onEnd?.(why);
  }

  const ladder = (n: number) => Math.min(MAX_RECONNECT_MS, 1000 * 2 ** Math.min(n - 1, 5));

  /**
   * Ключ входа отвергнут. Обычно он просто истёк (живёт 12 ч), и сайт берёт новый тихо — точка
   * обязана пойти снова, иначе пассажир и близкие молча теряют машину (приёмка PR155). Отозван
   * по-настоящему («Выйти со всех устройств») — обновление откажет, и тогда это конец. Как Android
   * ChatSocket: отвергнутый ключ повторно не шлём, подключаемся только с уже другим.
   */
  function waitForFreshToken() {
    const rejected = rejectedToken;
    tokenAttempt++;
    setState("reconnecting");
    waiting = "token";
    schedule(ladder(tokenAttempt));
    if (!rejected || !deps.refreshToken) return;
    deps.refreshToken(rejected).then(
      (fresh) => {
        if (!fresh && current() && deps.token() === rejected) end("auth");
      },
      () => {
        /* нет сети — обновим на следующем шаге лестницы */
      }
    );
  }

  /**
   * Отправить последнюю точку, если сокет готов и прошло ≥ 7 с. Раньше срока — не теряем её,
   * а откладываем до конца паузы: машина остановилась у подъезда сразу после прошлого кадра —
   * пассажир всё равно увидит, где она стоит, а не место в 100 метрах позади.
   */
  function flush(force = false) {
    if (!current()) {
      retire();
      return;
    }
    if (!last || !socket || !authed || socket.readyState !== OPEN) return;
    // Срок несущей брони вышел или потолок рейса (Д2): точку не шлём — отправка на рейс сама решит, что дальше.
    if (deps.allowSend && !deps.allowSend()) return;
    const now = deps.now();
    if (!force && now - lastSentAt < SEND_EVERY_MS) {
      if (trail === null) {
        trail = deps.setTimer(() => {
          trail = null;
          flush();
        }, SEND_EVERY_MS - (now - lastSentAt));
      }
      return;
    }
    clearTrail();
    try {
      seq = seq % MAX_LOCATION_SEQ + 1;
      socket.send(locationFrame(last, now, seq));
      pendingQuality = { seq, fix: last };
      lastSentAt = now;
      // Соединение пережило проверку ключа и шлёт дальше — лестница отказов в ключе с нуля.
      if (now - authedAt >= SEND_EVERY_MS) tokenAttempt = 0;
    } catch {
      /* сокет закрывается прямо сейчас — onclose переподключит, точку отправим следующей */
    }
  }

  function schedule(ms: number) {
    clearTimerIfAny();
    timer = deps.setTimer(() => {
      timer = null;
      waiting = null;
      if (current()) connect();
      else retire();
    }, ms);
  }

  function connect() {
    if (!current()) {
      retire();
      return;
    }
    if (socket || (deps.allowSend && !deps.allowSend())) return;
    // Нет ключа входа — соединение не открываем вовсе (Android LocationSocket: currentToken() ?: return):
    // без первого кадра {type:"auth"} точка ушла бы на сервер от неизвестно кого.
    const token = deps.token();
    if (!token) {
      end("auth");
      return;
    }
    if (token === rejectedToken) {
      // Ключ ещё не обновился, а сервер его уже отверг — соединение не открываем, ждём новый.
      waitForFreshToken();
      return;
    }
    let s: SocketLike;
    try {
      s = deps.openSocket();
    } catch {
      // Сокет не создался (нет сети на уровне браузера) — пробуем позже, как при обрыве.
      attempt++;
      setState("reconnecting");
      waiting = "net";
      schedule(ladder(attempt));
      return;
    }
    socket = s;
    s.onopen = () => {
      if (socket !== s) return;
      if (!current() || (deps.allowSend && !deps.allowSend())) {
        retire();
        return;
      }
      s.send(JSON.stringify({ type: "auth", token }));
      authed = true;
      authedAt = deps.now();
      attempt = 0;
      setState("sharing");
      flush(!poorQuality);
    };
    s.onmessage = (event) => {
      if (socket !== s || !authed || !current()) return;
      softAttempt = 0;
      const raw = (event as { data?: unknown } | null)?.data;
      const pending = pendingQuality;
      if (typeof raw !== "string" || pending === null) return;
      let reply: { type?: unknown; seq?: unknown; accepted?: unknown } | null;
      try { reply = JSON.parse(raw); } catch { return; }
      if (reply?.type !== "location_quality" || reply.seq !== pending.seq ||
          typeof reply.accepted !== "boolean" || (deps.allowSend && !deps.allowSend())) return;
      pendingQuality = null;
      if (reply.accepted) {
        poorQuality = false;
        setState("sharing");
      } else rejectFix(pending.fix);
    };
    s.onerror = () => {
      /* за ошибкой всегда следует onclose — переподключение там */
    };
    s.onclose = (ev) => {
      if (socket !== s) return;
      socket = null;
      authed = false;
      pendingQuality = null;
      if (!current()) {
        retire();
        return;
      }
      const reason = String(ev?.reason ?? "");
      if (ev?.code === 1008 && reason === "Boarding corrected") {
        end("boarding-corrected");
        return;
      }
      if (ev?.code === 1008 && /not active/i.test(reason)) {
        // Бронь ещё не подтверждена — подождём, но не вечно (Android: ~10 минут).
        if (softAttempt >= MAX_SOFT_RETRIES) {
          end("gave-up");
          return;
        }
        softAttempt++;
        setState("reconnecting");
        waiting = "soft";
        schedule(SOFT_RETRY_MS);
        return;
      }
      if (ev?.code === 1008 && /token/i.test(reason)) {
        // «Invalid token» / «Token revoked»: ключ истёк или отозван — см. waitForFreshToken.
        rejectedToken = token;
        waitForFreshToken();
        return;
      }
      if (ev?.code === 1008 || (ev?.code >= 4000 && ev?.code <= 4999)) {
        // Отказ сервера — конец, как в Android LocationSocket: поездка закончилась («Trip ended»),
        // бронь не наша («Forbidden»), доступ закрыт блокировкой («Access ended»). Повторять
        // бессмысленно: точка больше не уходит, слежение за местом снято.
        end("trip");
        return;
      }
      attempt++;
      setState("reconnecting");
      waiting = "net";
      schedule(ladder(attempt));
    };
  }

  function begin() {
    if (!current() || (deps.allowSend && !deps.allowSend())) return;
    if (!deps.geolocation) {
      setState("unsupported");
      return;
    }
    setState("asking");
    const watch = ++watchGeneration;
    watchId = deps.geolocation.watchPosition(
      (p) => {
        if (watch !== watchGeneration) return;
        if (!current() || (deps.allowSend && !deps.allowSend())) {
          // Вышли из аккаунта или сменили его — слежение за местом снимаем сразу, а не «молчим».
          retire();
          return;
        }
        const { heading, accuracy } = p.coords;
        if (typeof accuracy !== "number" || !Number.isFinite(accuracy) || accuracy < 0 || accuracy > MAX_ACCURACY_METRES) {
          rejectFix();
          return;
        }
        last = {
          lat: p.coords.latitude,
          lng: p.coords.longitude,
          bearing: typeof heading === "number" && Number.isFinite(heading) ? heading : null,
          accuracy,
        };
        // Соединения нет и повтор уже назначен — ждём его: новая точка GPS паузу 1-2-4…30 с
        // не обходит (раньше каждая точка открывала соединение раз в секунду).
        if (!socket) {
          if (timer === null) connect();
        } else flush();
        if (state === "unavailable") setState(authed ? "sharing" : "asking");
      },
      (e) => {
        if (watch !== watchGeneration) return;
        if (!current()) {
          retire();
          return;
        }
        if (e?.code === 1) {
          // Доступ закрыт: точку не шлём, соединение не держим. Экран живёт дальше.
          halt("denied");
          deps.onPermissionDenied?.();
          return;
        }
        // Нет сигнала / не успели — следим дальше; если точки ещё не было, говорим об этом.
        if (!last) setState("unavailable");
      },
      { enableHighAccuracy: true, maximumAge: 10_000, timeout: 20_000 }
    );
  }

  // Сеть вернулась — не ждём следующего шага лестницы (до 30 с), подключаемся сразу, как Android
  // по NetworkMonitor. Мягкий повтор «бронь ещё не подтверждена» сеть не ускоряет.
  const unsubscribeOnline = deps.subscribeOnline?.(() => {
    if (!current() || socket || timer === null || (waiting !== "net" && waiting !== "token")) return;
    attempt = 0;
    tokenAttempt = 0;
    clearTimerIfAny();
    waiting = null;
    connect();
  });

  begin();

  return {
    stop() {
      stopped = true;
      halt();
      unsubscribeOnline?.();
    },
    retry() {
      if (stopped) return;
      halt();
      poorQuality = false;
      attempt = 0;
      softAttempt = 0;
      state = null;
      begin();
    },
  };
}
