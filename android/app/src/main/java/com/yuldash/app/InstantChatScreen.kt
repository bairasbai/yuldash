package com.yuldash.app

// Чат такси-заказа (B7b-1): живой WebSocket (/ws/instant/{id}/chat) + REST-история/фолбэк.
// Переиспользует чистую ленту ChatContent (RidesRequestsChatScreens) — та же механика, что
// в чате брони: оптимистичная отправка, авто-реконнект, честные состояния загрузки/ошибки.
// После поездки писать можно только пока сервер держит открытым окно «Забыл вещь?».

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
import androidx.compose.runtime.getValue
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
import com.yuldash.app.data.ChatSocket
import com.yuldash.app.data.MessageDto
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Composable
internal fun InstantChatScreen(orderId: Int, onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val myId = remember { ApiClient.myUserId() ?: -1 }

    var messages by remember(orderId) { mutableStateOf<List<MessageDto>>(emptyList()) }
    var input by remember(orderId) { mutableStateOf("") }
    var sending by remember(orderId) { mutableStateOf(false) }
    var historyLoading by remember(orderId) { mutableStateOf(true) }
    var historyError by remember(orderId) { mutableStateOf(false) }
    var historyTick by remember(orderId) { mutableStateOf(0) }
    var wsConnected by remember(orderId) { mutableStateOf(false) }
    var tempSeq by remember(orderId) { mutableStateOf(-2) }
    // Роль/статус заказа: заголовок («с водителем»/«с пассажиром») + read-only после завершения.
    var role by remember(orderId) { mutableStateOf("") }
    var orderStatus by remember(orderId) { mutableStateOf("") }
    var lostItemUntil by remember(orderId) { mutableStateOf<String?>(null) }
    val deadline = remember(orderStatus, lostItemUntil) { taxiChatDeadline(orderStatus, lostItemUntil) }
    var windowClock by remember(orderId, deadline) { mutableStateOf(System.currentTimeMillis()) }
    val readOnly = !taxiChatCanWrite(orderStatus, deadline, windowClock)
    LaunchedEffect(orderId, deadline) {
        val end = deadline ?: return@LaunchedEffect
        while (true) {
            windowClock = System.currentTimeMillis()
            if (windowClock >= end) break
            delay((end - windowClock).coerceAtMost(15_000))
        }
    }

    suspend fun refreshOrder() {
        ApiClient.getInstantOrder(orderId).onSuccess {
            role = it.role
            orderStatus = it.status
            lostItemUntil = it.lostItemUntil
        }
    }

    val sendFailMsg = appText("Сообщение не отправлено. Повтори.", "Хәбәр ебәрелмәне. Ҡабатла.")
    val tooFastMsg = appText("Слишком быстро. Подожди минуту и продолжи.",
                             "Артыҡ тиҙ. Бер минут көт тә дауам ит.")

    // История + статус заказа (REST). Повтор — по кнопке «Повторить» (historyTick).
    LaunchedEffect(orderId, historyTick) {
        historyLoading = true
        historyError = false
        refreshOrder()
        ApiClient.getOrderMessages(orderId)
            .onSuccess { messages = it }
            .onFailure { historyError = true }
        historyLoading = false
    }
    // Заказ мог завершиться, пока чат открыт → мягкий опрос статуса раз в ~15с (баннер read-only).
    // В фоне цикл стоит (repeatOnLifecycle RESUMED), как остальные опросы приложения: свёрнутый
    // чат дёргал сервер каждые 15 секунд и жёг батарею, хотя показывать результат было некому.
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(orderId, lifecycleOwner) {
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                delay(15_000)
                refreshOrder()
                // Для done вторая сторона ещё может открыть окно «Забыл вещь».
                if (orderStatus == "cancelled" || orderStatus == "expired") break
            }
        }
    }

    // Realtime: WS чата заказа. Эхо своего сообщения заменяет оптимистичное (как в чате брони).
    val chatSocket = remember(orderId) {
        ChatSocket.forOrder(
            orderId,
            onMessage = { inc ->
                scope.launch {
                    val optIdx = messages.indexOfFirst { it.id < 0 && it.senderId == myId && it.text == inc.text }
                    val dto = MessageDto(inc.id, inc.text, inc.senderId, flag = inc.flag, fromAdmin = inc.fromAdmin)
                    messages = when {
                        optIdx >= 0 -> messages.toMutableList().also { it[optIdx] = dto }
                        inc.id > 0 && messages.any { it.id == inc.id } -> messages
                        else -> messages + dto
                    }
                }
            },
            onConnected = { wsConnected = it },
            // Сервер отклонил сообщение. Убираем его с экрана и
            // возвращаем текст в поле ввода — иначе оно висело бы как отправленное, а на
            // самом деле не ушло никуда.
            onRejected = { tempId, reason ->
                scope.launch {
                    val lost = messages.firstOrNull { it.id == tempId }
                    messages = messages.filter { it.id != tempId }
                    if (lost != null && input.isBlank()) input = lost.text
                    val notice = if (reason == "read_only") {
                        refreshOrder()
                        appText("Чат доступен только для чтения", "Чат уҡыу өсөн генә")
                    } else tooFastMsg
                    Toast.makeText(context, notice, Toast.LENGTH_SHORT).show()
                }
            },
        )
    }
    DisposableEffect(orderId) {
        chatSocket.connect()
        onDispose { chatSocket.close() }
    }
    // После реконнекта дотягиваем пропущенное по REST (живой приём стоял, пока сокет был мёртв).
    var wasEverConnected by remember(orderId) { mutableStateOf(false) }
    LaunchedEffect(wsConnected) {
        if (wsConnected) {
            if (wasEverConnected) ApiClient.getOrderMessages(orderId).onSuccess { messages = it }
            wasEverConnected = true
        }
    }

    // Чат мог открыться, пока экран уже был открыт и сокет был отклонён сервером.
    LaunchedEffect(orderId, wsConnected, readOnly, orderStatus, lifecycleOwner) {
        if (wsConnected || readOnly || orderStatus != "done") return@LaunchedEffect
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                ApiClient.getOrderMessages(orderId).onSuccess { messages = it }
                delay(7_000)
            }
        }
    }

    fun send() {
        val text = input.trim()
        if (text.isEmpty() || sending || !taxiChatCanWrite(orderStatus, deadline, System.currentTimeMillis())) return
        val lostItemChat = orderStatus == "done"
        val tempId = tempSeq
        tempSeq -= 1
        if (!lostItemChat) {
            messages = messages + MessageDto(tempId, text, myId)
            input = ""
        }
        val viaWs = !lostItemChat && wsConnected && chatSocket.send(text, tempId)
        if (viaWs) return   // эхо WS заменит оптимистичное настоящим
        sending = true
        scope.launch {
            ApiClient.sendOrderMessage(orderId, text)
                .onSuccess {
                    if (lostItemChat) input = ""
                    ApiClient.getOrderMessages(orderId).onSuccess { messages = it }
                }
                .onFailure {
                    messages = messages.filter { it.id != tempId }   // честно: не ушло — не показываем
                    if (input.isBlank()) input = text
                    if (lostItemChat) {
                        Toast.makeText(context, appText(
                            "Не удалось подтвердить отправку. Проверь историю.",
                            "Ебәреүҙе раҫлап булманы. Яҙышыу тарихын тикшер.",
                        ), Toast.LENGTH_LONG).show()
                        refreshOrder()
                    } else {
                        Toast.makeText(context, serverSaid(it, sendFailMsg), Toast.LENGTH_LONG).show()
                    }
                }
            sending = false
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
            AnimatedVisibility(visible = !wsConnected && !readOnly && !historyLoading && orderStatus != "done") {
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
            AnimatedVisibility(visible = readOnly && (orderStatus == "done" || orderStatus == "cancelled" || orderStatus == "expired")) {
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
                    onInputChange = { input = it },
                    onSend = { send() },
                    modifier = Modifier.fillMaxSize(),
                )
            }
        }
    }
}
