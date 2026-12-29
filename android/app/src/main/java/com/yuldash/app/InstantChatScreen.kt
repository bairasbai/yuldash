package com.yuldash.app

// Чат такси-заказа (B7b-1): живой WebSocket (/ws/instant/{id}/chat) + REST-история/фолбэк.
// Переиспользует чистую ленту ChatContent (RidesRequestsChatScreens) — та же механика, что
// в чате брони: оптимистичная отправка, авто-реконнект, честные состояния загрузки/ошибки.
// После завершения пишут только участники с действующим сроком поиска забытой вещи.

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
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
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
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.ChatSocket
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.serverDeadlineMs
import com.yuldash.app.data.MessageDto
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal data class TaxiChatAccess(
    val role: String, val driverId: Int?, val assignment: Int, val active: Boolean, val untilMs: Long?,
) {
    fun writable(now: Long) = driverId != null && (active || (untilMs != null && now < untilMs))
}

internal fun InstantOrderDto.chatAccess(target: Int, user: Int): TaxiChatAccess? {
    if (user <= 0 || id != target || reassigns < 0 || (!isActive && status != "done" && status != "cancelled")) return null
    when (role) {
        "driver" -> if (driverId != user) return null
        "passenger" -> if (passengerId != null && passengerId != user) return null
        else -> return null
    }
    return TaxiChatAccess(role, driverId, reassigns, isActive,
        if (status == "done") serverDeadlineMs(lostItemUntil) else null)
}

@Composable
internal fun InstantChatScreen(orderId: Int, onBack: () -> Unit) {
    val owner = remember { ApiClient.queueSessionGeneration() }
    val session by ApiClient.sessionChanges.collectAsState()
    if (session != owner || !ApiClient.isCurrentSession(owner)) return
    key(owner, orderId) { TaxiOrderChat(orderId, owner, onBack) }
}

@Composable
private fun TaxiOrderChat(orderId: Int, owner: Long, onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val myId = remember { ApiClient.myUserId() ?: -1 }
    fun current() = scope.isActive && ApiClient.isCurrentSession(owner)

    var messages by remember(orderId) { mutableStateOf<List<MessageDto>>(emptyList()) }
    var input by remember(orderId) { mutableStateOf("") }
    var sending by remember(orderId) { mutableStateOf(false) }
    var historyLoading by remember(orderId) { mutableStateOf(true) }
    var historyError by remember(orderId) { mutableStateOf(false) }
    var historyTick by remember(orderId) { mutableStateOf(0) }
    var wsConnected by remember(orderId) { mutableStateOf(false) }
    var tempSeq by remember(orderId) { mutableStateOf(-2) }
    var access by remember { mutableStateOf<TaxiChatAccess?>(null) }
    var verified by remember { mutableStateOf(false) }
    var revision by remember { mutableStateOf(0) }
    val capturedRevision = revision
    var orderRead by remember { mutableStateOf(0) }
    var historyRead by remember { mutableStateOf(0) }
    val grant = access
    val role = grant?.role
    var expired by remember(grant) { mutableStateOf(false) }
    fun maySend() = current() && verified && !expired && revision == capturedRevision &&
        grant != null && access === grant && grant.writable(System.currentTimeMillis())
    LaunchedEffect(grant) {
        val until = grant?.untilMs ?: return@LaunchedEffect
        val now = System.currentTimeMillis()
        if (until > now) delay(until - now)
        if (access === grant) {
            expired = true
            messages = messages.filter { it.id > 0 }
            input = ""
        }
    }
    val readOnly = !maySend()

    val sendFailMsg = appText("Сообщение не отправлено. Повтори.", "Хәбәр ебәрелмәне. Ҡабатла.")
    val tooFastMsg = appText("Слишком быстро. Подожди минуту и продолжи.",
                             "Артыҡ тиҙ. Бер минут көт тә дауам ит.")

    fun deny() {
        orderRead++
        revision++
        access = null
        verified = false
        historyRead++
        messages = emptyList()
        input = ""
        historyError = true
        historyLoading = false
    }

    // Предотвращаем публикацию прежнего назначения и запоздавшего разрешения на запись.
    suspend fun refreshOrder(): Boolean {
        val read = ++orderRead
        val result = ApiClient.getInstantOrder(orderId, owner, freshRead = true)
        if (!current() || read != orderRead) return false
        val next = result.getOrNull()?.chatAccess(orderId, myId)
        if (next == null) {
            val status = (result.exceptionOrNull() as? ApiException)?.status
            if (result.isSuccess || status == 401 || status == 403 || status == 404) deny()
            else {
                revision++
                historyRead++
                verified = false
                historyError = true
                historyLoading = false
            }
            return false
        }
        val old = access
        if (old != next) {
            if (old == null || old.driverId != next.driverId || old.role != next.role || old.assignment != next.assignment) {
                messages = emptyList()
            } else messages = messages.filter { it.id > 0 }
            historyRead++
            input = ""
            access = next
        }
        verified = true
        return true
    }

    suspend fun loadHistory() {
        val room = access ?: return
        if (!current()) return
        val read = ++historyRead
        val result = ApiClient.getOrderMessages(orderId, owner)
        if (!current() || read != historyRead || access !== room) return
        if ((result.exceptionOrNull() as? ApiException)?.status in setOf(401, 403, 404)) {
            deny()
            return
        }
        result.onSuccess { messages = it }
        historyError = result.isFailure
        historyLoading = false
    }

    // На возврате в чат проверяем сразу. Даже после done вторая сторона может открыть окно связи.
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(orderId, lifecycleOwner, historyTick) {
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            try {
                var first = true
                while (isActive && current()) {
                    val previous = access
                    if (refreshOrder() && (first || previous !== access || !wsConnected || historyError)) loadHistory()
                    first = false
                    delay(15_000)
                }
            } finally {
                verified = false
                revision++
                orderRead++
                historyRead++
            }
        }
    }

    // Realtime: WS чата заказа. Эхо своего сообщения заменяет оптимистичное (как в чате брони).
    val chatSocket = remember(grant, readOnly, capturedRevision) {
        if (readOnly) return@remember null
        ChatSocket.forOrder(
            orderId, expectedGeneration = owner,
            onMessage = { inc ->
                scope.launch {
                    if (!maySend()) return@launch
                    val optIdx = messages.indexOfFirst { it.id < 0 && it.senderId == inc.senderId && it.text == inc.text }
                    val dto = MessageDto(inc.id, inc.text, inc.senderId, flag = inc.flag, fromAdmin = inc.fromAdmin)
                    messages = when {
                        optIdx >= 0 -> messages.toMutableList().also { it[optIdx] = dto }
                        inc.id > 0 && messages.any { it.id == inc.id } -> messages
                        else -> messages + dto
                    }
                }
            },
            onConnected = { connected -> scope.launch { if (maySend()) wsConnected = connected } },
            // Сервер не принял сообщение (слишком быстрый поток). Убираем его с экрана и
            // возвращаем текст в поле ввода — иначе оно висело бы как отправленное, а на
            // самом деле не ушло никуда.
            onRejected = { tempId, _ ->
                scope.launch {
                    if (!maySend()) return@launch
                    val lost = messages.firstOrNull { it.id == tempId }
                    messages = messages.filter { it.id != tempId }
                    if (lost != null && input.isBlank()) input = lost.text
                    Toast.makeText(context, tooFastMsg, Toast.LENGTH_SHORT).show()
                }
            },
        )
    }
    DisposableEffect(chatSocket) {
        chatSocket?.connect()
        onDispose {
            chatSocket?.close()
            wsConnected = false
        }
    }
    LaunchedEffect(wsConnected) {
        if (wsConnected && maySend()) loadHistory()
    }

    fun send() {
        val text = input.trim()
        if (text.isEmpty() || sending || !maySend()) return
        sending = true
        scope.launch {
            try {
                if (!refreshOrder() || !maySend()) return@launch
                val tempId = tempSeq--
                messages = messages + MessageDto(tempId, text, myId)
                input = ""
                if (wsConnected && chatSocket?.send(text, tempId, canSend = ::maySend) == true) return@launch
                if (!maySend()) {
                    messages = messages.filter { it.id != tempId }
                    return@launch
                }
                val result = ApiClient.sendOrderMessage(orderId, text, owner, ::maySend)
                if (!current() || access !== grant || revision != capturedRevision) return@launch
                val error = result.exceptionOrNull()
                if (error == null) loadHistory()
                else {
                    messages = messages.filter { it.id != tempId }
                    if ((error as? ApiException)?.status in setOf(401, 403, 404)) deny()
                    else {
                        if (maySend()) input = text
                        if ((error as? ApiException)?.status == 409) {
                            verified = false
                            revision++
                            orderRead++
                        }
                        Toast.makeText(context, serverSaid(error, sendFailMsg), Toast.LENGTH_LONG).show()
                    }
                }
            } finally {
                sending = false
            }
        }
    }

    Scaffold(
        containerColor = CanonBg,
        topBar = {
            ScreenTopBar(
                if (role == "driver") appText("Чат с пассажиром", "Пассажир менән чат")
                else appText("Чат с водителем", "Йөрөтөүсе менән чат"),
                onBack,
            )
        },
    ) { padding ->
        // Строку ввода к низу прибивает ChatContent (ChatLayout): отступ под навигацию/клавиатуру
        // даёт он сам. Отступ Scaffold гасим как уже выданный — иначе снизу их было бы два и над
        // клавиатурой висела бы щель высотой с навигационную полосу.
        Column(Modifier.padding(padding).consumeWindowInsets(padding).fillMaxSize()) {
            // WS восстанавливается → сообщения уходят по REST, честно показываем (не ошибка).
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
            // Поездка завершена → чат только для чтения (сервер новые сообщения не примет).
            AnimatedVisibility(visible = readOnly && !historyLoading && verified && grant != null) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp)
                        .background(CanonSurface, RoundedCornerShape(14.dp)).padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(Icons.Default.Lock, contentDescription = null, tint = CanonMuted, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(8.dp))
                    Text(
                        appText("Поездка завершена — чат доступен только для чтения", "Сәфәр тамамланды — чат уҡыу өсөн генә"),
                        color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                    )
                }
            }
            when {
                historyError && messages.isEmpty() -> Box(Modifier.fillMaxSize().padding(16.dp), contentAlignment = Alignment.Center) {
                    EmptyStateCard(
                        title = appText("Не удалось загрузить чат", "Чатты йөкләп булманы"),
                        text = appText("Проверь интернет и повтори", "Интернетты тикшереп ҡабатла"),
                        icon = Icons.Default.Refresh,
                        action = appText("Повторить", "Ҡабатлау"),
                        onAction = { historyTick++ },
                    )
                }
                else -> ChatContent(
                    messages = messages,
                    input = input,
                    sending = sending || readOnly,   // read-only: поле «заморожено», отправка выключена
                    loading = historyLoading,
                    myId = myId,
                    onInputChange = { if (maySend()) input = it },
                    onSend = { send() },
                    modifier = Modifier.fillMaxSize(),
                )
            }
        }
    }
}
