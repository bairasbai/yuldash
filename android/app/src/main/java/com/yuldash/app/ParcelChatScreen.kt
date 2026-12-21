package com.yuldash.app

// Чат доставки: отправитель ↔ курьер. Живой WebSocket (/ws/parcel/{id}/chat) + REST-история и фолбэк.
// Зеркало чата такси-заказа (InstantChatScreen) — та же механика: оптимистичная отправка,
// авто-реконнект, честные состояния загрузки и ошибки, read-only после закрытия доставки.
//
// Зачем экран вообще: до него по посылке можно было только позвонить. А половина вопросов
// доставки в селе — это одна фраза: «оставь у соседей», «я на работе до шести», «звони, домофон
// не работает». Звонок для этого слишком тяжёлый, и он не оставляет следа, если потом спор.

import android.widget.Toast
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ChatSocket
import com.yuldash.app.data.MessageDto
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** Статусы, после которых сервер новых сообщений не принимает: чат становится «только чтение». */
private val PARCEL_CHAT_CLOSED_STATUSES = setOf("delivered", "canceled", "cancelled", "returned")

internal class ParcelChatHistory {
    private enum class Delivery { REST, SOCKET, REST_CONFIRMED }
    private data class Pending(val message: MessageDto, val afterId: Int, var delivery: Delivery)

    class Read(internal val restConfirmedAtStart: Set<Int>) {
        internal val arrived = mutableMapOf<Int, MessageDto>()
    }

    private var confirmed = emptyList<MessageDto>()
    private val pending = linkedMapOf<Int, Pending>()
    private val seenIds = mutableSetOf<Int>()
    private var highestId = 0
    private var nextTempId = -2
    private var currentRead: Read? = null
    private var followUp = false

    var messages by mutableStateOf<List<MessageDto>>(emptyList())
        private set

    fun beginRead(requireFresh: Boolean): Read? {
        if (currentRead != null) {
            if (requireFresh) followUp = true
            return null
        }
        return Read(pending.filterValues { it.delivery == Delivery.REST_CONFIRMED }.keys)
            .also { currentRead = it }
    }

    /** null — устаревшее чтение, true — нужен один новый запрос. */
    fun finishRead(read: Read, snapshot: List<MessageDto>?): Boolean? {
        if (currentRead !== read) return null
        currentRead = null
        if (snapshot != null) {
            val rows = snapshot.filter { it.id > 0 }.associateBy { it.id }.toMutableMap()
            for ((id, message) in read.arrived) rows.putIfAbsent(id, message)
            confirmed = rows.values.sortedBy { it.id }
            for (id in rows.keys) rememberId(id)
            for (id in read.restConfirmedAtStart) pending.remove(id)
            publish()
        }
        return followUp.also { followUp = false }
    }

    fun enqueue(text: String, userId: Int): Int {
        val id = nextTempId--
        pending[id] = Pending(MessageDto(id, text, userId), highestId, Delivery.REST)
        publish()
        return id
    }

    fun markSocket(id: Int) {
        pending[id]?.delivery = Delivery.SOCKET
    }

    fun markRestConfirmed(id: Int) {
        val item = pending[id] ?: return
        if (item.delivery == Delivery.REST) item.delivery = Delivery.REST_CONFIRMED
    }

    fun failRest(id: Int) {
        if (pending[id]?.delivery == Delivery.REST) removePending(id)
    }

    fun rejectSocket(id: Int): String? {
        if (pending[id]?.delivery != Delivery.SOCKET) return null
        return removePending(id)?.text
    }

    fun acceptSocket(message: MessageDto, userId: Int) {
        // Строка, уже полученная в истории, не подтверждает другую исходящую попытку.
        if (message.id <= 0 || !rememberId(message.id)) return

        if (message.senderId == userId) {
            // В кадре нет ID попытки. Эхо можно сопоставить с отправкой через
            // сокет только без конкурирующего REST-сообщения с тем же текстом.
            val matching = pending.values.filter { it.message.text == message.text }
            if (matching.none { it.delivery != Delivery.SOCKET }) {
                val echo = matching.firstOrNull { message.id > it.afterId }
                if (echo != null) pending.remove(echo.message.id)
            }
        }
        currentRead?.arrived?.put(message.id, message)
        confirmed = (confirmed + message).sortedBy { it.id }
        publish()
    }

    fun clearRead() {
        currentRead = null
        followUp = false
    }

    private fun rememberId(id: Int): Boolean {
        highestId = maxOf(highestId, id)
        return seenIds.add(id)
    }

    private fun removePending(id: Int): MessageDto? =
        pending.remove(id)?.message?.also { publish() }

    private fun publish() {
        messages = confirmed + pending.values.map { it.message }
    }
}

/**
 * Чат по конкретной посылке.
 *
 * @param parcelId      посылка, о которой говорим
 * @param peerIsCourier true = я отправитель и пишу курьеру; false = я курьер и пишу отправителю.
 *                      Роль знает вызывающая карточка — лишний запрос к серверу тут не нужен.
 * @param parcelStatus  статус посылки на момент открытия: по нему решаем, можно ли ещё писать.
 */
@Composable
internal fun ParcelChatScreen(
    parcelId: Int,
    peerIsCourier: Boolean,
    parcelStatus: String,
    onBack: () -> Unit,
) {
    val generation by ApiClient.sessionChanges.collectAsState()
    key(parcelId, generation) {
        ParcelChatForSession(parcelId, peerIsCourier, parcelStatus, generation, onBack)
    }
}

@Composable
private fun ParcelChatForSession(
    parcelId: Int,
    peerIsCourier: Boolean,
    parcelStatus: String,
    generation: Long,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val myId = remember { ApiClient.myUserId() ?: -1 }
    val history = remember { ParcelChatHistory() }

    var attached by remember { mutableStateOf(false) }
    var input by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    var historyLoading by remember { mutableStateOf(true) }
    var historyError by remember { mutableStateOf(false) }
    var wsConnected by remember { mutableStateOf(false) }
    var wasEverConnected by remember { mutableStateOf(false) }

    var liveStatus by remember { mutableStateOf(parcelStatus) }
    val statusOwner = LocalLifecycleOwner.current
    LaunchedEffect(peerIsCourier, statusOwner) {
        statusOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                delay(20_000)
                if (!attached || !ApiClient.isCurrentSession(generation)) break
                // Статус берём из прежнего списка, отдельного запроса к посылке нет.
                val list = if (peerIsCourier) ApiClient.getMyParcels() else ApiClient.getCarryingParcels()
                ApiClient.runIfCurrentSession(generation) {
                    if (attached) list.getOrNull()?.firstOrNull { it.id == parcelId }?.let { liveStatus = it.status }
                }
                if (liveStatus in PARCEL_CHAT_CLOSED_STATUSES) break
            }
        }
    }

    val readOnly = liveStatus in PARCEL_CHAT_CLOSED_STATUSES
    val sendFailMsg = appText("Сообщение не отправлено. Повтори.", "Хәбәр ебәрелмәне. Ҡабатла.")
    val tooFastMsg = appText("Слишком быстро. Подожди минуту и продолжи.",
                             "Артыҡ тиҙ. Бер минут көт тә дауам ит.")

    fun loadHistory(showProgress: Boolean = false, requireFresh: Boolean = false) {
        ApiClient.runIfCurrentSession(generation) launchRead@{
            if (!attached || !scope.isActive) return@launchRead
            val read = history.beginRead(requireFresh) ?: return@launchRead
            if (showProgress) {
                historyLoading = true
                historyError = false
            }
            scope.launch(start = CoroutineStart.UNDISPATCHED) {
                val result: Result<List<MessageDto>> = try {
                    ApiClient.getParcelMessages(parcelId)
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (error: Exception) {
                    Result.failure(error)
                }
                ensureActive()
                var followUp = false
                ApiClient.runIfCurrentSession(generation) publishRead@{
                    if (!attached) return@publishRead
                    followUp = history.finishRead(read, result.getOrNull()) ?: return@publishRead
                    historyLoading = false
                    if (result.isSuccess || showProgress) historyError = result.isFailure
                }
                if (followUp) loadHistory()
            }
        }
    }

    val chatSocket = remember {
        ChatSocket.forParcel(
            parcelId,
            onMessage = { inc ->
                scope.launch {
                    ApiClient.runIfCurrentSession(generation) {
                        if (attached) history.acceptSocket(MessageDto(
                            id = inc.id, text = inc.text, senderId = inc.senderId, voiceUrl = inc.voiceUrl,
                            deleted = inc.deleted, edited = inc.edited, flag = inc.flag, fromAdmin = inc.fromAdmin,
                            createdAt = inc.timestamp,
                        ), myId)
                    }
                }
            },
            onConnected = { connected ->
                scope.launch {
                    var reconnect = false
                    ApiClient.runIfCurrentSession(generation) {
                        if (attached) {
                            reconnect = connected && wasEverConnected
                            if (connected) wasEverConnected = true
                            wsConnected = connected
                        }
                    }
                    if (reconnect) loadHistory(requireFresh = true)
                }
            },
            onRejected = { tempId, _ ->
                scope.launch {
                    ApiClient.runIfCurrentSession(generation) reject@{
                        if (!attached) return@reject
                        val lost = history.rejectSocket(tempId) ?: return@reject
                        if (input.isBlank()) input = lost
                        Toast.makeText(context, tooFastMsg, Toast.LENGTH_SHORT).show()
                    }
                }
            },
        )
    }

    DisposableEffect(chatSocket) {
        attached = true
        if (ApiClient.isCurrentSession(generation)) chatSocket.connect()
        onDispose {
            attached = false
            history.clearRead()
            chatSocket.close()
        }
    }
    LaunchedEffect(Unit) { loadHistory(showProgress = true) }

    fun send() {
        val text = input.trim()
        var tempId: Int? = null
        ApiClient.runIfCurrentSession(generation) {
            if (attached && text.isNotEmpty() && !sending && liveStatus !in PARCEL_CHAT_CLOSED_STATUSES) {
                tempId = history.enqueue(text, myId)
                input = ""
            }
        }
        val id = tempId ?: return
        if (wsConnected && ApiClient.isCurrentSession(generation) && chatSocket.send(text, id)) {
            ApiClient.runIfCurrentSession(generation) { if (attached) history.markSocket(id) }
            return
        }
        ApiClient.runIfCurrentSession(generation) post@{
            if (!attached || !scope.isActive) return@post
            sending = true
            scope.launch(start = CoroutineStart.UNDISPATCHED) {
                val result = ApiClient.sendParcelMessage(parcelId, text)
                ensureActive()
                var refresh = false
                ApiClient.runIfCurrentSession(generation) publishSend@{
                    if (!attached) return@publishSend
                    result.onSuccess {
                        history.markRestConfirmed(id)
                        refresh = true
                    }.onFailure {
                        history.failRest(id)
                        if (input.isBlank()) input = text
                        Toast.makeText(context, serverSaid(it, sendFailMsg), Toast.LENGTH_LONG).show()
                    }
                    sending = false
                }
                if (refresh) loadHistory(requireFresh = true)
            }
        }
    }

    val messages = history.messages

    Scaffold(
        containerColor = CanonBg,
        topBar = {
            ScreenTopBar(
                if (peerIsCourier) appText("Чат с курьером", "Курьер менән чат")
                else appText("Чат с отправителем", "Ебәреүсе менән чат"),
                onBack,
            )
        },
    ) { padding ->
        // Строку ввода к низу прибивает ChatContent (ChatLayout) и сам даёт отступ под навигацию и
        // клавиатуру. Отступ Scaffold гасим как выданный — иначе снизу их было бы два.
        Column(Modifier.padding(padding).consumeWindowInsets(padding).fillMaxSize()) {
            // WS восстанавливается → сообщения уходят по REST, честно показываем (это не ошибка).
            AnimatedVisibility(visible = !wsConnected && !readOnly && !historyLoading) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp)
                        .background(CanonMint, RoundedCornerShape(14.dp)).padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    CircularProgressIndicator(modifier = Modifier.size(14.dp), strokeWidth = 2.dp, color = CanonGreen2)
                    Spacer(Modifier.width(8.dp))
                    Text(appText("Соединение восстанавливается…", "Бәйләнеш тергеҙелә…"), color = CanonGreen2, fontSize = 14.sp)
                }
            }
            AnimatedVisibility(visible = readOnly) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp)
                        .background(CanonSurface, RoundedCornerShape(14.dp)).padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(Icons.Default.Lock, contentDescription = null, tint = CanonMuted, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(8.dp))
                    Text(
                        appText(
                            "Доставка закрыта — переписка осталась только для чтения",
                            "Илтеү ябылды — яҙышыу уҡыу өсөн генә ҡалды",
                        ),
                        color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                    )
                }
            }
            when {
                historyError && messages.isEmpty() -> Box(
                    Modifier.fillMaxSize().padding(16.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    EmptyStateCard(
                        title = appText("Не удалось загрузить чат", "Чатты йөкләп булманы"),
                        text = appText("Проверь интернет и повтори", "Интернетты тикшереп ҡабатла"),
                        icon = Icons.Default.Refresh,
                        action = appText("Повторить", "Ҡабатлау"),
                        onAction = { loadHistory(showProgress = true) },
                    )
                }
                else -> ChatContent(
                    messages = messages,
                    input = input,
                    sending = sending || readOnly,   // read-only: поле «заморожено», отправка выключена
                    loading = historyLoading,
                    myId = myId,
                    onInputChange = { input = it },
                    onSend = { send() },
                    modifier = Modifier.fillMaxSize(),
                )
            }
        }
    }
}
