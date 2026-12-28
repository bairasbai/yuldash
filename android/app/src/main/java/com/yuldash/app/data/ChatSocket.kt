package com.yuldash.app.data

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.coroutines.resume
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/**
 * Realtime-чат по WebSocket (wss://yulbash.ru/ws/bookings/{id}).
 * Токен шлём ПЕРВЫМ сообщением {type:auth,token}, НЕ в URL (query-string утекает в логи прокси).
 * Сервер сохраняет сообщение и рассылает всем подключённым (включая отправителя).
 * REST остаётся для истории; WS — для живой доставки.
 *
 * Авто-реконнект с экспоненциальной задержкой: при обрыве (сеть/сон/рестарт сервера) сам
 * переподключается (раньше после любого обрыва живой приём вставал до перезахода на экран).
 * НЕ реконнектит при явном close() и при терминальных кодах (отказ авторизации) — иначе вечный цикл.
 */
class ChatSocket(
    private val bookingId: Int,
    private val onMessage: (Incoming) -> Unit,
    private val onConnected: (Boolean) -> Unit = {},
    // Чат такси-заказа (B7b-1) живёт на другом пути (/ws/instant/{id}/chat) — тот же протокол.
    // null → прежний booking-чат (/ws/bookings/{bookingId}); поведение старых вызовов не меняется.
    private val path: String? = null,
    // Сервер отказался принять сообщение (например, слишком быстрый поток — потолок пушей).
    // Без этого сигнала сообщение висело бы на экране как отправленное: эхо не придёт никогда,
    // и человек узнал бы об отказе только когда сообщение пропадёт при обновлении истории.
    private val onRejected: (tempId: Int, reason: String) -> Unit = { _, _ -> },
    expectedGeneration: Long = ApiClient.queueSessionGeneration(),
    private val onRejectedDetailed: (Int, String, Int, String) -> Unit = { _, _, _, _ -> },
    private val onHistoryChanged: () -> Unit = {},
    private val onContinuityLost: () -> Unit = {},
    private val onReceipt: (List<ReceiptEvent>) -> Unit = {},
) {
    data class Incoming(
        val id: Int, val senderId: Int, val text: String, val timestamp: String,
        val flag: String = "",           // анти-фишинг (B8-6): "warn" → плашка получателю
        val fromAdmin: Boolean = false,  // официальность (B8-9): бейдж «Юлдаш ✓»
        val requestId: String = "",
        val deleted: Boolean = false, val edited: Boolean = false, val voiceUrl: String? = null,
        val hiddenForMe: Boolean = false,
    )
    data class ReceiptEvent(val messageId: Int, val userId: Int, val delivered: Boolean, val read: Boolean)
    private class ReceiptWaiter(
        val requested: Set<Int>,
        val finish: (BookingChatReceiptPage?) -> Unit,
    )
    private var receiptWaiter: ReceiptWaiter? = null
    private var receiptTimeoutConnection = -1L

    private var ws: WebSocket? = null
    @Volatile private var closed = false   // выставлен из UI-потока в close(), читается из ws-потока
    @Volatile private var attempt = 0
    private val ownerSession = expectedGeneration
    private var connection = 0L // guarded by this monitor; callbacks from replaced sockets are stale
    // Текущее соединение дошло до onOpen (канал жил). Разрыв живого канала — потеря непрерывности;
    // неудачная попытка подключиться — нет: начатое чтение не устарело; пришедшее до успеха владелец дочитает по onConnected(false).
    private var live = false // guarded by this monitor

    // Сеть вернулась → мгновенный реконнект (не ждём backoff-таймер). Держим как поле:
    // NetworkMonitor хранит слушателей через WeakReference, ссылку не даём собрать GC.
    private val netListener = NetworkMonitor.Listener {
        if (!closed) { attempt = 0; openSocket() }
    }

    companion object {
        private const val MAX_DELAY_SEC = 30L

        /** Чат такси-заказа (B7b-1): тот же сокет-протокол, путь /ws/instant/{orderId}/chat. */
        fun forOrder(
            orderId: Int,
            onMessage: (Incoming) -> Unit,
            onConnected: (Boolean) -> Unit = {},
            expectedGeneration: Long = ApiClient.queueSessionGeneration(),
            onRejected: (tempId: Int, reason: String) -> Unit = { _, _ -> },
        ) = ChatSocket(orderId, onMessage, onConnected,
                       path = "/ws/instant/$orderId/chat", onRejected = onRejected, expectedGeneration = expectedGeneration)

        /**
         * Чат доставки: отправитель ↔ курьер. Тот же протокол, путь /ws/parcel/{parcelId}/chat.
         *
         * Зачем отдельный канал: до него по посылке можно было только позвонить. «Оставь у соседей»,
         * «домофон не работает, звони», «я на работе до шести» — вещи, которые в селе решаются
         * одной фразой, а без чата превращаются в звонок или в потерянную посылку.
         */
        fun forParcel(
            parcelId: Int,
            onMessage: (Incoming) -> Unit,
            onConnected: (Boolean) -> Unit = {},
            onRejected: (tempId: Int, reason: String) -> Unit = { _, _ -> },
        ) = ChatSocket(parcelId, onMessage, onConnected,
                       path = "/ws/parcel/$parcelId/chat", onRejected = onRejected)

        // ОДИН клиент на всё приложение: пул соединений и пул потоков переиспользуются.
        private val client: OkHttpClient by lazy {
            OkHttpClient.Builder()
                .pingInterval(20, TimeUnit.SECONDS)   // keep-alive, чтобы соединение не засыпало
                .build()
        }
        // Один демон-планировщик на процесс для отложенных реконнектов всех чатов.
        private val scheduler: ScheduledExecutorService by lazy {
            Executors.newSingleThreadScheduledExecutor { r ->
                Thread(r, "chat-ws-reconnect").apply { isDaemon = true }
            }
        }
    }

    @Synchronized fun connect() {
        if (!ApiClient.isCurrentSession(ownerSession)) return
        closed = false
        attempt = 0
        NetworkMonitor.subscribe(netListener)
        openSocket()
    }

    @Synchronized
    private fun openSocket() {
        if (closed || !ApiClient.isCurrentSession(ownerSession)) return
        if (live) { live = false; ApiClient.runIfCurrentSession(ownerSession) { onContinuityLost() } }
        val currentConnection = ++connection
        finishReceipt(null)
        var authenticatedToken: String? = null // guarded by this monitor; the token actually sent on this connection
        // Закрываем предыдущий сокет ПЕРЕД созданием нового: при гонке reconnect↔connect иначе оставались
        // бы два живых WS на один канал → дубли сообщений. Код 4999 (терминальный диапазон) → его onClosed
        // НЕ запустит реконнект (без churn). @Synchronized сериализует параллельные openSocket.
        ws?.close(4999, "replaced")
        val url = "${ApiClient.wsBase()}${path ?: "/ws/bookings/$bookingId"}"   // токен НЕ в URL — шлём первым сообщением
        ws = client.newWebSocket(
            Request.Builder().url(url).build(),
            object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    synchronized(this@ChatSocket) {
                        if (closed || connection != currentConnection || !ApiClient.runIfCurrentSession(ownerSession) {
                            // Refresh keeps the owner generation but can replace the token during HTTP upgrade.
                            val token = requireNotNull(ApiClient.currentToken())
                            webSocket.send(JSONObject().put("type", "auth").put("token", token).toString())
                            authenticatedToken = token
                            attempt = 0
                            live = true
                            onConnected(true)
                        }) webSocket.close(1000, null)
                    }
                }
                override fun onMessage(webSocket: WebSocket, text: String) {
                    synchronized(this@ChatSocket) {
                        if (closed || connection != currentConnection) return
                        ApiClient.runIfCurrentSession(ownerSession) {
                            runCatching {
                                val o = JSONObject(text)
                                if (o.optString("type") == "message" || o.optString("type") == "hidden_ack") {
                                    val hidden = o.optString("type") == "hidden_ack"
                                    if (hidden && (o.opt("hidden_for_me") != true || o.optInt("id") <= 0 ||
                                        o.opt("id") !is Number || o.optDouble("id") != o.optInt("id").toDouble() ||
                                        o.opt("sender_id") !is Number || o.optDouble("sender_id") != o.optInt("sender_id").toDouble() ||
                                        o.optInt("sender_id") != ApiClient.myUserId() || o.optString("request_id").isBlank())) return@runIfCurrentSession
                                    onMessage(Incoming(
                                        id = o.optInt("id"), senderId = o.optInt("sender_id"),
                                        text = o.optString("text"), timestamp = o.optString("timestamp"),
                                        flag = o.optString("flag"), fromAdmin = o.optBoolean("from_admin"),
                                        requestId = o.optString("request_id"),
                                        deleted = o.optBoolean("deleted"), edited = o.optBoolean("edited"),
                                        voiceUrl = o.optString("voice_url").takeIf { it.isNotBlank() },
                                        hiddenForMe = hidden,
                                    ))
                                } else if (o.optString("type") == "history_changed") {
                                    onHistoryChanged()
                                } else if (o.optString("type") == "receipt" && path == null) {
                                    val rows = o.getJSONArray("items")
                                    val changes = List(rows.length()) { index ->
                                        val row = rows.getJSONObject(index)
                                        ReceiptEvent(row.getInt("message_id"), row.getInt("user_id"),
                                            row.getBoolean("delivered"), row.getBoolean("read"))
                                    }.filter { it.messageId > 0 && it.userId > 0 }
                                    if (changes.isNotEmpty()) onReceipt(changes)
                                } else if (o.optString("type") == "receipt_ack" && path == null) {
                                    receiptWaiter?.let { waiter ->
                                        val page = parseBookingChatReceiptPage(o)
                                        if (page.items.all { it.messageId in waiter.requested }) finishReceipt(page)
                                    }
                                } else if (o.optString("type") == "rejected") {
                                    // Rejection belongs only to this connection and login.
                                    onRejected(o.optInt("temp_id"), o.optString("reason"))
                                    onRejectedDetailed(o.optInt("temp_id"), o.optString("request_id"),
                                        o.optInt("status_code", 503), o.optString("reason"))
                                }
                            }
                        }
                    }
                }
                override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                    // Отвечаем на серверный graceful-close (в т.ч. 1008 «не участник»/«битый токен»): без этого
                    // onClosed может не прийти → onFailure → долбёжка реконнекта даже при терминальном отказе.
                    webSocket.close(code, null)
                }
                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    synchronized(this@ChatSocket) {
                        if (closed || connection != currentConnection) return
                        ws = null
                        finishReceipt(null)
                        if (!ApiClient.isCurrentSession(ownerSession)) { close(); return }
                        val wasLive = live; live = false
                        ApiClient.runIfCurrentSession(ownerSession) { if (wasLive) onContinuityLost(); onConnected(false) }
                        // The callback may synchronously open a replacement connection.
                        if (closed || connection != currentConnection) return
                        // Policy/custom failures are terminal; other closures retry with backoff.
                        // A refused older token can recover once with credentials already refreshed by REST.
                        val refreshedCredentials = code == 1008 && authenticatedToken != null &&
                            ApiClient.currentToken() != authenticatedToken
                        if (refreshedCredentials || (code != 1008 && code !in 4000..4999)) scheduleReconnect()
                    }
                }
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    synchronized(this@ChatSocket) {
                        if (closed || connection != currentConnection) return
                        ws = null
                        finishReceipt(null)
                        if (!ApiClient.isCurrentSession(ownerSession)) { close(); return }
                        val wasLive = live; live = false
                        ApiClient.runIfCurrentSession(ownerSession) { if (wasLive) onContinuityLost(); onConnected(false) }
                        if (closed || connection != currentConnection) return
                        scheduleReconnect()
                    }
                }
            },
        )
    }

    @Synchronized private fun scheduleReconnect() {
        // M3: пока экран чата открыт (владелец не звал close() → closed=false) — НЕ сдаёмся.
        // Раньше после ~10 попыток (≈3 мин) живой приём вставал до перезахода на экран; на трассе без связи это часто.
        // close() (onDispose экрана) ставит closed=true → бесконечного цикла нет. Backoff с 30с-cap сохранён.
        if (closed || !ApiClient.isCurrentSession(ownerSession)) return
        attempt++
        // 1,2,4,8,16,30,30… секунд (cap 30) — не флудим сервер при долгом обрыве.
        val delay = minOf(MAX_DELAY_SEC, 1L shl minOf(attempt - 1, 5))
        val scheduledConnection = connection
        scheduler.schedule({ synchronized(this) {
            if (!closed && connection == scheduledConnection) openSocket()
        } }, delay, TimeUnit.SECONDS)
    }

    /** Отправить текст. Сервер сохранит и разошлёт (вернётся и нам). true — ушло. */
    /**
     * Отправить сообщение. `tempId` — номер «оптимистичного» сообщения на экране: сервер вернёт
     * его обратно, если откажется принять (см. onRejected). Сервер поле игнорирует, если не знает.
     */
    @Synchronized fun send(text: String, tempId: Int = 0, requestId: String? = null, canSend: () -> Boolean = { true }): Boolean {
        if (closed) return false
        var sent = false
        ApiClient.runIfCurrentSession(ownerSession) {
            val frame = JSONObject().put("type", "message").put("text", text).put("temp_id", tempId)
            if (requestId != null) frame.put("request_id", requestId)
            sent = canSend() && (ws?.send(frame.toString()) ?: false)
        }
        return sent
    }

    @Synchronized fun close() {
        closed = true   // глушит запланированные и будущие реконнекты
        live = false
        connection++
        finishReceipt(null)
        NetworkMonitor.unsubscribe(netListener)   // отписка обязательна — не будим мёртвый канал, не течём
        ws?.close(1000, null)
        ws = null
        // НЕ глушим executor общего клиента — он живёт на весь процесс и нужен другим чатам.
    }

    /** One receipt batch per connection awaits the server's explicit acknowledgement. */
    internal suspend fun sendReceipt(delivered: Set<Int>, read: Set<Int>): BookingChatReceiptPage? =
        withTimeoutOrNull(3_500L) {
            suspendCancellableCoroutine { continuation ->
                synchronized(this@ChatSocket) {
                    val socket = ws
                    if (path != null || closed || !live || socket == null || receiptWaiter != null ||
                        receiptTimeoutConnection == connection || !ApiClient.isCurrentSession(ownerSession)
                    ) {
                        continuation.resume(null)
                        return@synchronized
                    }
                    val frame = bookingChatReceiptBody(delivered, read).put("type", "receipt")
                    val waiter = ReceiptWaiter(delivered + read) { result ->
                        if (continuation.isActive) continuation.resume(result)
                    }
                    receiptWaiter = waiter
                    continuation.invokeOnCancellation {
                        synchronized(this@ChatSocket) {
                            if (receiptWaiter === waiter) {
                                receiptWaiter = null
                                receiptTimeoutConnection = connection
                            }
                        }
                    }
                    if (receiptWaiter !== waiter) return@synchronized
                    if (!ApiClient.runIfCurrentSession(ownerSession) {
                            if (!socket.send(frame.toString())) finishReceipt(null)
                        }) finishReceipt(null)
                }
            }
        }

    private fun finishReceipt(page: BookingChatReceiptPage?) {
        val waiter = receiptWaiter
        receiptWaiter = null
        waiter?.finish?.invoke(page)
    }
}
