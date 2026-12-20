package com.yuldash.app

// «Мои предзаказы» — такси «на время» (scheduled). Список моих будущих заказов:
//   • route + время подачи + обратный отсчёт («через 2 ч 10 мин» / «время подошло»);
//   • «Начать поиск сейчас» (activate → обычный экран поиска) и «Отменить».
// Сервер может активировать предзаказ, даже когда приложение закрыто. Экран подхватывает
// подтверждённый поиск из истории и не выдаёт наступление времени за начало поиска.
// Все состояния: загрузка, пусто, ошибка+повтор, busy-guard и подтверждение отмены.

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Schedule
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.confirmTaxiPrice
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.ScheduledOrdersDto
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlin.coroutines.coroutineContext

@Composable
internal fun ScheduledOrdersScreen(onBack: () -> Unit, onActivated: () -> Unit) {
    val scope = rememberCoroutineScope()
    val session = ApiClient.sessionChanges.collectAsState().value
    var data by remember(session) { mutableStateOf(ScheduledOrdersDto(emptyList(), emptyList())) }
    var loading by remember(session) { mutableStateOf(true) }
    var stale by remember(session) { mutableStateOf(false) }
    var reload by remember(session) { mutableStateOf(0) }
    var busyId by remember(session) { mutableStateOf(0) }
    var actionNote by remember(session) { mutableStateOf<Pair<Int, String>?>(null) }
    var resumePollAt by remember(session) { mutableStateOf(0L) }
    var cancelTarget by remember(session) { mutableStateOf<InstantOrderDto?>(null) }
    val actionError = appText(
        "Не получилось. Проверь интернет и повтори.",
        "Булманы. Интернетты тикшереп ҡабатла.",
    )

    suspend fun refresh(generation: Long) {
        if (generation != ApiClient.queueSessionGeneration()) return
        val scheduled = ApiClient.getScheduledOrders(generation)
        coroutineContext.ensureActive()
        if (generation != ApiClient.queueSessionGeneration()) return
        val loaded = scheduled.getOrNull()
        val recent = loaded?.let {
            ApiClient.getMyInstantOrders(limit = 5, expectedGeneration = generation, activeFirst = true)
        }
        coroutineContext.ensureActive()
        if (generation != ApiClient.queueSessionGeneration()) return
        if ((scheduled.exceptionOrNull() as? ApiException)?.status == 401 ||
            (recent?.exceptionOrNull() as? ApiException)?.status == 401
        ) {
            data = ScheduledOrdersDto(emptyList(), emptyList())
            actionNote = null
            cancelTarget = null
            stale = false
        } else if (loaded != null) {
            val already = recent?.getOrNull()?.filter {
                shouldShowActivatedScheduled(it.status, it.scheduledAt, it.waitUntil)
            }
            data = mergeScheduledOrders(loaded, already, data.activated)
            if (loaded.scheduled.none { it.id == actionNote?.first && it.priceConsent == null }) actionNote = null
            stale = already == null
        } else {
            stale = true
        }
        loading = false
    }

    // Одна цепочка запросов для загрузки, повтора и опроса; новый запуск отменяет старый.
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(lifecycleOwner, session, reload, busyId) {
        if (busyId != 0) return@LaunchedEffect
        val generation = session
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            delay((resumePollAt - android.os.SystemClock.elapsedRealtime()).coerceAtLeast(0L))
            while (isActive) {
                refresh(generation)
                delay(30_000)
            }
        }
    }

    // «Часы» для обратного отсчёта: обновляются раз в 30с (перерисовка меток «через …»).
    // В фоне стоят: считать метки для невидимого экрана незачем, а при возврате время
    // берётся заново из системных часов — отсчёт сразу правильный.
    var nowMs by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(lifecycleOwner) {
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) { nowMs = System.currentTimeMillis(); delay(30_000) }
        }
    }

    fun refreshNow() {
        if (busyId != 0 || loading) return
        resumePollAt = 0L
        loading = true
        reload++
    }

    val pendingNote = appText("Поиск машины пока не подтверждён.", "Машина эҙләү әлегә раҫланмаған.")
    val checkConsent = taxiConsentCheckMessage()
    fun confirm(snapshot: InstantOrderDto) {
        fun current() = ApiClient.isCurrentSession(session) && !stale && snapshot.priceConsent != null &&
            data.scheduled.any { it.id == snapshot.id && it.priceConsent == snapshot.priceConsent }
        if (busyId != 0 || !current() || cancelTarget != null) return
        actionNote = null
        busyId = snapshot.id
        scope.launch {
            try {
                if (!current()) return@launch
                val result = confirmTaxiPrice(snapshot, session)
                if (!isActive || !current()) return@launch
                result.onSuccess { updated ->
                    if (updated.status == "scheduled") {
                        data = data.copy(scheduled = data.scheduled.map { if (it.id == updated.id) updated else it })
                    } else if (updated.isSearching || updated.isActive) onActivated()
                }.onFailure {
                    stale = true
                    actionNote = snapshot.id to checkConsent
                }
            } finally {
                resumePollAt = 0L
                busyId = 0
                reload++
            }
        }
    }
    fun activate(id: Int) {
        if (busyId != 0 || !ApiClient.isCurrentSession(session)) return
        if (data.scheduled.none { it.id == id && it.priceConsent == null }) return
        actionNote = null
        busyId = id
        scope.launch {
            val generation = session
            val result = ApiClient.activateScheduledOrder(id, generation)
            if (!isActive || !ApiClient.isCurrentSession(generation)) return@launch
            // GET списка тоже запускает поиск. После отказа даём маршруту время восстановиться.
            if (result.getOrNull()?.status == "scheduled" ||
                result.exceptionOrNull()?.let { !shouldRefreshAfterActivationFailure(it) } == true
            ) resumePollAt = android.os.SystemClock.elapsedRealtime() + 30_000L
            busyId = 0
            result.onSuccess {
                if (it.priceConsent != null && it.status == "scheduled") {
                    data = data.copy(scheduled = data.scheduled.map { row -> if (row.id == id) it else row })
                    resumePollAt = 0L
                } else if (it.status == "scheduled") actionNote = id to pendingNote
                else onActivated()
            }.onFailure { actionNote = id to serverSaid(it, actionError) }
        }
    }
    fun cancel(id: Int) {
        if (busyId != 0 || !ApiClient.isCurrentSession(session)) return
        actionNote = null
        busyId = id
        scope.launch {
            val generation = session
            val result = ApiClient.cancelScheduledOrder(id, generation)
            if (!isActive || !ApiClient.isCurrentSession(generation)) return@launch
            resumePollAt = 0L
            result
                .onSuccess {
                    data = data.copy(scheduled = data.scheduled.filterNot { it.id == id })
                }
                .onFailure {
                    actionNote = id to serverSaid(it, actionError)
                }
            busyId = 0
        }
    }

    Scaffold(
        containerColor = CanonBg,
        topBar = { ScreenTopBar(appText("Мои предзаказы", "Минең алдан заказдар"), onBack) },
    ) { padding ->
        AppPullRefresh(
            refreshing = loading && (data.scheduled.isNotEmpty() || data.activated.isNotEmpty()),
            onRefresh = ::refreshNow,
            modifier = Modifier.padding(padding),
        ) {
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
            contentPadding = PaddingValues(top = 8.dp, bottom = 24.dp),
        ) {
            // Связь пропала, а на экране тикает обратный отсчёт — предупреждаем прямо, а не молчим.
            if (stale && (data.scheduled.isNotEmpty() || data.activated.isNotEmpty())) {
                item {
                    AppNoticeCard(
                        text = appText(
                            "Не удалось обновить — время могло измениться. Потяни вниз.",
                            "Яңырта алманыҡ — ваҡыт үҙгәргән булыуы мөмкин. Аҫҡа тарт.",
                        ),
                    )
                }
            }
            item {
                MobilityScreenIntro(
                    mode = MobilityMode.Taxi,
                    title = appText("Такси к нужному времени", "Кәрәкле ваҡытҡа такси"),
                    subtitle = appText(
                        "Здесь можно проверить или отменить предзаказ.",
                        "Алдан заказды бында тикшерергә йәки кире алырға мөмкин.",
                    ),
                    badge = appText("Предзаказ", "Алдан заказ"),
                )
            }

            when {
                loading && data.scheduled.isEmpty() && data.activated.isEmpty() -> item {
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) { repeat(2) { SkeletonCard(lines = 3) } }
                }
                // Ошибка — это ошибка, а не «пусто»: у неё свой вид (AppErrorState), иначе человек
                // читает сбой сети как «предзаказов нет» и заказывает такси второй раз.
                stale && data.scheduled.isEmpty() && data.activated.isEmpty() -> item {
                    AppErrorState(
                        onRetry = ::refreshNow,
                        title = appText("Не удалось загрузить предзаказы", "Алдан заказдарҙы йөкләп булманы"),
                        text = appText("Проверь интернет и повтори", "Интернетты тикшереп ҡабатла"),
                    )
                }
                data.scheduled.isEmpty() && data.activated.isEmpty() -> item {
                    EmptyStateCard(
                        title = appText("Пока предзаказов нет", "Әлегә алдан заказ юҡ"),
                        text = appText("Закажи такси «на время» — в экране заказа выбери «На время».",
                            "Такси «ваҡытҡа» заказ ит — заказ экранында «Ваҡытҡа» һайла."),
                        icon = Icons.Default.Schedule,
                    )
                }
                else -> {
                    // «Пора ехать» — активированные ко времени (сервер уже перевёл в поиск).
                    if (data.activated.isNotEmpty()) {
                        item {
                            Text(if (stale) appText("Статус уточняется", "Статус асыҡлана") else appText("Пора ехать", "Барыр ваҡыт"), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                        }
                        items(data.activated, key = { "act-${it.id}" }) { order ->
                            ActivatedOrderCard(order = order, stale = stale, onOpen = onActivated)
                        }
                    }
                    if (data.scheduled.isNotEmpty()) {
                        item {
                            Text(appText("Предзаказы", "Алдан заказдар"), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp,
                                modifier = Modifier.padding(top = if (data.activated.isNotEmpty()) 4.dp else 0.dp))
                        }
                        items(data.scheduled, key = { it.id }) { order ->
                            ScheduledOrderCard(
                                order = order,
                                nowMs = nowMs,
                                busy = busyId == order.id,
                                actionNote = actionNote?.takeIf { it.first == order.id }?.second,
                                anyBusy = busyId != 0,
                                onActivate = { activate(order.id) },
                                consentEnabled = !stale,
                                onConsent = { confirm(order) },
                                onCancel = { cancelTarget = order },
                            )
                        }
                    }
                    item {
                        InfoCard(
                            appText("Можно закрыть приложение", "Ҡушымтаны ябырға мөмкин"),
                            appText(
                                "Ближе к поездке открой Юлдаш и проверь, начался ли поиск машины.",
                                "Сәфәр алдынан Юлдашты ас һәм машина эҙләү башланғанмы, тикшер.",
                            ),
                            Icons.Default.Info,
                        )
                    }
                }
            }
        }
        }
    }

    cancelTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { if (busyId == 0) cancelTarget = null },
            containerColor = CanonSurface,
            title = {
                Text(
                    appText("Отменить предзаказ?", "Алдан заказды кире алырғамы?"),
                    color = CanonText,
                    fontWeight = FontWeight.Bold,
                )
            },
            text = {
                Text(
                    appText(
                        "Поиск машины в назначенное время не начнётся.",
                        "Билдәләнгән ваҡытта машина эҙләү башланмаясаҡ.",
                    ),
                    color = CanonMuted,
                    fontSize = 14.sp,
                    lineHeight = 20.sp,
                )
            },
            confirmButton = {
                TextButton(
                    enabled = busyId == 0,
                    onClick = {
                        cancelTarget = null
                        cancel(target.id)
                    },
                ) {
                    Text(appText("Отменить заказ", "Заказды кире алыу"), color = CanonRed, fontWeight = FontWeight.Bold)
                }
            },
            dismissButton = {
                TextButton(enabled = busyId == 0, onClick = { cancelTarget = null }) {
                    Text(appText("Оставить", "Ҡалдырыу"), color = CanonMuted)
                }
            },
        )
    }
}

internal fun shouldShowActivatedScheduled(status: String, scheduledAt: String?, waitUntil: String?): Boolean {
    if (scheduledAt.isNullOrBlank() || status == "scheduled") return false
    val terminal = status == "done" || status == "cancelled" || status == "expired"
    val waitingQueue = !waitUntil.isNullOrBlank() && status != "done" && status != "cancelled"
    return !terminal || waitingQueue
}

// ---------- Карточка предзаказа (ждёт своего времени) ----------
@Composable
private fun ScheduledOrderCard(
    order: InstantOrderDto,
    nowMs: Long,
    busy: Boolean,
    actionNote: String?,
    anyBusy: Boolean,
    onActivate: () -> Unit,
    consentEnabled: Boolean,
    onConsent: () -> Unit,
    onCancel: () -> Unit,
) {
    val minutes = scheduledMinutesUntil(order.scheduledAt, nowMs)
    val near = minutes != null && minutes in 1L..5L
    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = CanonSurface),
        shape = CanonCardShape,
        elevation = CardDefaults.cardElevation(defaultElevation = CanonDepth.card),
        border = if (near) BorderStroke(1.5.dp, CanonGreen2) else null,
    ) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            RouteLine(order)
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Icon(Icons.Default.Schedule, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(18.dp))
                Text(order.scheduledAt?.let { formatDepart(it) } ?: "—", color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                Spacer(Modifier.weight(1f))
                CountdownChip(minutes)
            }
            if (actionNote != null) {
                Text(actionNote, color = CanonText)
            } else if (minutes == 0L && order.priceConsent == null) {
                Text(appText("Поиск машины пока не подтверждён.", "Машина эҙләү әлегә раҫланмаған."), color = CanonMuted)
            }
            if (order.priceConsent != null) {
                TaxiPriceConsentBlock(order.priceConsent, busy, consentEnabled && !anyBusy, onConsent)
            } else if (order.priceEstimate > 0) {
                val total = formatTaxiKop(order.passengerPayKop)
                Text(appText("К оплате $total", "Түләүгә $total"),
                    color = CanonMuted, fontSize = 14.sp)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (order.priceConsent == null) AppButton(
                    text = appText("Начать поиск сейчас", "Хәҙер эҙләргә"),
                    onClick = onActivate,
                    enabled = !anyBusy,
                    loading = busy,
                    style = AppButtonStyle.Primary,
                    fillWidth = false,
                    modifier = Modifier.weight(1f),
                )
                AppButton(
                    text = appText("Отменить", "Кире алыу"),
                    onClick = onCancel,
                    enabled = !anyBusy,
                    style = AppButtonStyle.Secondary,
                    fillWidth = false,
                    modifier = Modifier.weight(1f),
                )
            }
        }
    }
}

// ---------- Карточка «Пора ехать» (уже активирован ко времени) ----------
@Composable
private fun ActivatedOrderCard(order: InstantOrderDto, stale: Boolean, onOpen: () -> Unit) {
    // Общий темп дыхания (CanonMotion.PULSE). При выключенных анимациях точка просто горит —
    // карточка «пора ехать» остаётся заметной.
    val a by canonBreath(label = "ready-alpha", from = 0.5f, to = 1f)
    Card(
        onClick = onOpen,
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = CanonGreen2),
        shape = CanonCardShape,
        elevation = CardDefaults.cardElevation(defaultElevation = CanonDepth.raised),
    ) {
        Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(10.dp).alpha(a).background(CanonBg, CircleShape))
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(when {
                    stale -> appText("Проверить заказ", "Заказды тикшерергә")
                    order.priceConsent != null -> appText("Проверить новую цену", "Яңы хаҡты тикшерергә")
                    else -> activatedScheduledTitle(order.status)
                },
                    color = CanonBg, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                Text("${order.fromText.ifBlank { appText("Точка А", "А нөктәһе") }} → ${order.toText.ifBlank { appText("Точка Б", "Б нөктәһе") }}",
                    color = CanonBg.copy(alpha = 0.9f), fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Spacer(Modifier.width(8.dp))
            Surface(color = CanonBg.copy(alpha = 0.22f), shape = RoundedCornerShape(999.dp)) {
                Text(appText("Открыть", "Асыу"), color = CanonBg, fontSize = 14.sp, fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp))
            }
        }
    }
}

@Composable
private fun RouteLine(order: InstantOrderDto) {
    MobilityRouteTimeline(
        from = order.fromText.ifBlank { appText("Точка А", "А нөктәһе") },
        to = order.toText.ifBlank { appText("Точка Б", "Б нөктәһе") },
        compact = true,
    )
}

@Composable
private fun activatedScheduledTitle(status: String): String = when (status) {
    "accepted", "arriving" -> appText("Водитель едет к тебе", "Йөрөтөүсе һиңә килә")
    "onboard" -> appText("Поездка началась", "Сәфәр башланды")
    else -> appText("Пора ехать — ищем машину", "Барыр ваҡыт — машина эҙләйбеҙ")
}

@Composable
private fun CountdownChip(minutes: Long?) {
    val label = when {
        minutes == null -> appText("на время", "ваҡытҡа")
        minutes == 0L -> appText("Время подошло", "Ваҡыт етте")
        minutes < 60 -> appText("через $minutes мин", "$minutes мин эсендә")
        else -> {
            val h = minutes / 60; val m = minutes % 60
            if (m == 0L) appText("через $h ч", "$h сәғәт эсендә")
            else appText("через $h ч $m мин", "$h сәғәт $m мин эсендә")
        }
    }
    Surface(
        color = CanonBg,
        shape = RoundedCornerShape(999.dp),
        border = BorderStroke(1.dp, CanonBorder),
    ) {
        Text(label, color = CanonMuted, fontSize = 12.sp, fontWeight = FontWeight.Bold,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp))
    }
}

// ---------- Разбор времени подачи (ISO) ----------
/** Положительное время округляем вверх; 0 означает, что время подошло. */
internal fun scheduledMinutesUntil(iso: String?, nowMs: Long): Long? {
    val remaining = (parseIsoMs(iso) ?: return null) - nowMs
    return if (remaining <= 0L) 0L else (remaining - 1L) / 60_000L + 1L
}
/** ISO → epoch ms. Явное смещение сохраняем; время с сервера без зоны означает UTC. */
private fun parseIsoMs(iso: String?): Long? {
    if (iso.isNullOrBlank()) return null
    return try {
        java.time.Instant.parse(iso).toEpochMilli()
    } catch (_: Exception) {
        try {
            java.time.OffsetDateTime.parse(iso).toInstant().toEpochMilli()
        } catch (_: Exception) {
            try {
                java.time.LocalDateTime.parse(iso)
                    .toInstant(java.time.ZoneOffset.UTC).toEpochMilli()
            } catch (_: Exception) {
                null
            }
        }
    }
}

internal fun shouldRefreshAfterActivationFailure(error: Throwable): Boolean =
    error !is ApiException || error.status != 409 || error.detailCode != "scheduled_return_unavailable"

internal fun mergeScheduledOrders(
    loaded: ScheduledOrdersDto,
    recent: List<InstantOrderDto>?,
    previous: List<InstantOrderDto>,
): ScheduledOrdersDto {
    val seen = loaded.scheduled.mapTo(mutableSetOf()) { it.id }
    return loaded.copy(activated = (loaded.activated + (recent ?: previous)).filter { seen.add(it.id) })
}
