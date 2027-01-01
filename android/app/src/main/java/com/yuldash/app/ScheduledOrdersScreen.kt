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
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.coroutines.coroutineContext

@Composable
internal fun ScheduledOrdersScreen(onBack: () -> Unit, onActivated: (Int) -> Unit) {
    val scope = rememberCoroutineScope()
    val session = ApiClient.sessionChanges.collectAsState().value
    var data by remember(session) { mutableStateOf(ScheduledOrdersDto(emptyList(), emptyList())) }
    val shownPending = remember(session) { mutableSetOf<Int>() }
    var unverified by remember(session) { mutableStateOf(emptySet<Int>()) }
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

    fun canChangeSchedule(id: Int) = ApiClient.isCurrentSession(session) && !stale &&
        id !in unverified && data.scheduled.any { it.id == id }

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
            shownPending.clear()
            unverified = emptySet()
            actionNote = null
            cancelTarget = null
            stale = true
        } else if (loaded != null) {
            val already = recent?.getOrNull()
            shownPending.addAll(loaded.scheduled.map { it.id })
            shownPending.addAll(data.activated.filterNot { it.isTerminal && !it.isWaitingQueue }.map { it.id })
            val listed = loaded.scheduled + loaded.activated + already.orEmpty() +
                loaded.closed.filter { it.isOwnScheduledTimeout(ApiClient.myUserId()) }
            val missing = shownPending - listed.mapTo(mutableSetOf()) { it.id }
            val found = coroutineScope {
                missing.take(5).map { id ->
                    async { id to withTimeoutOrNull(4_000L) { ApiClient.getInstantOrder(id, generation, freshRead = true) } }
                }.awaitAll()
            }
            coroutineContext.ensureActive()
            if (generation != ApiClient.queueSessionGeneration()) return
            val verified = found.mapNotNull { (id, response) ->
                response?.getOrNull()?.takeIf { it.id == id && it.role == "passenger" &&
                    !it.scheduledAt.isNullOrBlank() && (it.passengerId == null || it.passengerId == ApiClient.myUserId()) }
            }
            val inaccessible = found.mapNotNull { (id, response) ->
                id.takeIf { (response?.exceptionOrNull() as? ApiException)?.status in setOf(403, 404) }
            }
            val unconfirmed = missing - verified.map { it.id }.toSet() - inaccessible.toSet()
            val history = (already ?: data.activated.filterNot { it.id in inaccessible }) + verified +
                data.activated.filter { it.id in unconfirmed }
            val confirmedSchedule = loaded.scheduled + verified.filter { it.status == "scheduled" }
            val previouslyVisible = data.scheduled.filter { it.id in unconfirmed }
            data = mergeScheduledOrders(loaded.copy(scheduled = confirmedSchedule + previouslyVisible),
                history, data.activated, shownPending, ownerId = ApiClient.myUserId(), recentIsFresh = already != null)
            unverified = unconfirmed
            shownPending.removeAll(inaccessible.toSet())
            shownPending.removeAll(data.activated.filter { it.isTerminal && !it.isWaitingQueue }.map { it.id }.toSet())
            // При недоступности первых заказов следующий опрос всё равно проверит остальные.
            found.forEach { (id, _) ->
                if (id in unconfirmed && shownPending.remove(id)) shownPending.add(id)
            }
            if (data.scheduled.none { it.id == actionNote?.first && it.priceConsent == null }) actionNote = null
            stale = already == null
            cancelTarget = cancelTarget?.takeIf { canChangeSchedule(it.id) }
        } else {
            stale = true
            cancelTarget = null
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

    // Метки обновляются раз в 30с или раньше, если наступает срок проверки заказа.
    // В фоне стоят: считать метки для невидимого экрана незачем, а при возврате время
    // берётся заново из системных часов — отсчёт сразу правильный.
    var nowMs by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(lifecycleOwner, data) {
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                nowMs = System.currentTimeMillis()
                delay(data.nextScheduleTick(nowMs))
            }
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
    fun showResult(updated: InstantOrderDto) {
        if (!updated.isScheduledTimeout) return onActivated(updated.id)
        shownPending.remove(updated.id)
        data = data.withScheduledTimeout(updated)
    }
    fun confirm(snapshot: InstantOrderDto) {
        fun current() = canChangeSchedule(snapshot.id) && snapshot.priceConsent != null &&
            data.scheduled.any { it.id == snapshot.id && it.priceConsent == snapshot.priceConsent }
        if (busyId != 0 || !current() || cancelTarget != null) return
        actionNote = null
        busyId = snapshot.id
        scope.launch {
            try {
                if (!current() || snapshot.needsDeadlineCheck(System.currentTimeMillis())) return@launch
                val result = confirmTaxiPrice(snapshot, session)
                if (!isActive || !current()) return@launch
                result.onSuccess { updated ->
                    if (updated.status == "scheduled") {
                        data = data.copy(scheduled = data.scheduled.map { if (it.id == updated.id) updated else it })
                    } else if (updated.id == snapshot.id) showResult(updated)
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
        if (busyId != 0 || !canChangeSchedule(id)) return
        val snapshot = data.scheduled.firstOrNull { it.id == id && it.priceConsent == null } ?: return
        if (snapshot.needsDeadlineCheck(System.currentTimeMillis())) return refreshNow()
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
                else if (it.id == id) showResult(it)
            }.onFailure { actionNote = id to serverSaid(it, actionError) }
        }
    }
    fun cancel(id: Int) {
        if (busyId != 0 || !canChangeSchedule(id)) return
        if (data.scheduled.first { it.id == id }.needsDeadlineCheck(System.currentTimeMillis())) return refreshNow()
        actionNote = null
        busyId = id
        scope.launch {
            val generation = session
            val result = ApiClient.cancelScheduledOrder(id, generation).mapCatching { cancelled ->
                check(cancelled.status == "cancelled" || cancelled.isScheduledTimeout)
                cancelled
            }
            if (!isActive || !ApiClient.isCurrentSession(generation)) return@launch
            resumePollAt = 0L
            result.onSuccess { updated ->
                if (updated.isScheduledTimeout) return@onSuccess showResult(updated)
                shownPending.remove(id)
                data = data.copy(scheduled = data.scheduled.filterNot { it.id == id })
            }.onFailure { actionNote = id to serverSaid(it, actionError) }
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
            if ((stale || unverified.isNotEmpty()) && (data.scheduled.isNotEmpty() || data.activated.isNotEmpty())) {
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
                            val title = when {
                                stale || unverified.isNotEmpty() -> appText("Статус уточняется", "Статус асыҡлана")
                                data.activated.any { it.isTerminal && !it.isWaitingQueue } ->
                                    appText("Статус предзаказов", "Алдан заказдар торошо")
                                else -> appText("Пора ехать", "Барыр ваҡыт")
                            }
                            Text(title, color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                        }
                        items(data.activated, key = { "act-${it.id}" }) { order ->
                            ActivatedOrderCard(order, stale || order.id in unverified, nowMs) { onActivated(order.id) }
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
                                generation = session,
                                isCurrent = { canChangeSchedule(order.id) && busyId == 0 },
                                nowMs = nowMs,
                                busy = busyId == order.id,
                                actionNote = actionNote?.takeIf { it.first == order.id }?.second,
                                anyBusy = busyId != 0,
                                onActivate = { activate(order.id) },
                                consentEnabled = !stale,
                                verify = if (!canChangeSchedule(order.id) || order.needsDeadlineCheck(nowMs)) ::refreshNow else null,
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

// ---------- Карточка предзаказа (ждёт своего времени) ----------
@Composable
private fun ScheduledOrderCard(
    order: InstantOrderDto,
    generation: Long,
    isCurrent: () -> Boolean,
    nowMs: Long,
    busy: Boolean,
    actionNote: String?,
    anyBusy: Boolean,
    onActivate: () -> Unit,
    consentEnabled: Boolean,
    verify: (() -> Unit)?,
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
            if (!order.needsDeadlineCheck(nowMs)) ScheduledDeadline(order, CanonMuted)
            if (verify != null) {
                AppButton(text = appText("Проверить заказ", "Заказды тикшерергә"),
                    onClick = verify, enabled = !anyBusy, style = AppButtonStyle.Secondary)
                return@Column
            }
            if (order.priceConsent != null) {
                TaxiPriceConsentBlock(order.priceConsent, busy, consentEnabled && !anyBusy, onConsent)
            } else if (order.priceEstimate > 0) {
                val total = formatTaxiKop(order.passengerPayKop)
                Text(appText("К оплате $total", "Түләүгә $total"),
                    color = CanonMuted, fontSize = 14.sp)
            }
            if (order.forOther && !anyBusy) {
                TaxiGuestAccess(order.id, generation, driver = false, isCurrent = isCurrent)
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
private fun ActivatedOrderCard(order: InstantOrderDto, stale: Boolean, nowMs: Long, onOpen: () -> Unit) {
    val closed = order.isScheduledTimeout
    val textColor = if (closed) CanonText else CanonBg
    Card(
        onClick = onOpen,
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = if (closed) CanonSurface else CanonGreen2),
        shape = CanonCardShape,
        elevation = CardDefaults.cardElevation(defaultElevation = CanonDepth.raised),
    ) {
        Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            if (!closed) {
                val a by canonBreath(label = "ready-alpha", from = 0.5f, to = 1f)
                Box(Modifier.size(10.dp).alpha(a).background(CanonBg, CircleShape))
                Spacer(Modifier.width(12.dp))
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                val checking = order.isSearching && order.needsDeadlineCheck(nowMs)
                Text(when {
                    closed -> scheduledTimeoutTitle()
                    stale || checking -> appText("Проверить заказ", "Заказды тикшерергә")
                    order.priceConsent != null -> appText("Проверить новую цену", "Яңы хаҡты тикшерергә")
                    else -> activatedScheduledTitle(order)
                },
                    color = textColor, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                if (closed) Text(scheduledTimeoutBody(), style = CanonBody, color = textColor)
                if (order.isSearching && !checking) ScheduledDeadline(order, textColor)
                Text("${order.fromText.ifBlank { appText("Точка А", "А нөктәһе") }} → ${order.toText.ifBlank { appText("Точка Б", "Б нөктәһе") }}",
                    color = if (closed) textColor else textColor.copy(alpha = 0.9f), fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Spacer(Modifier.width(8.dp))
            Surface(color = if (closed) CanonBg else CanonBg.copy(alpha = 0.10f), shape = RoundedCornerShape(999.dp)) {
                Text(appText("Открыть", "Асыу"), color = textColor, fontSize = 14.sp, fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp))
            }
        }
    }
}

@Composable
internal fun scheduledTimeoutTitle() =
    appText("Время предзаказа прошло", "Алдан заказдың ваҡыты үтте")

@Composable
internal fun scheduledTimeoutBody() = appText(
    "Машина не назначена. Предзаказ закрыт без сбора.",
    "Машина тәғәйенләнмәне. Алдан заказ түләүһеҙ ябылды.",
)

@Composable
internal fun ScheduledDeadline(order: InstantOrderDto, color: androidx.compose.ui.graphics.Color) {
    val deadline = order.scheduledPickupDeadline ?: return
    if (scheduledOrderTime(deadline) == null) return
    val time = formatDepart(deadline)
    val label = if (order.priceConsent != null) {
        appText("Новую цену можно принять до $time", "Яңы хаҡты $time ваҡытына тиклем ҡабул итеп була")
    } else appText("Поиск машины до $time", "Машина эҙләү $time ваҡытына тиклем")
    Text(label, style = CanonBody, color = color)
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
private fun activatedScheduledTitle(order: InstantOrderDto): String = when (order.status) {
    "accepted" -> appText("Водитель едет к тебе", "Йөрөтөүсе һиңә килә")
    "arriving" -> taxiArrivalTitle(order)
    "onboard" -> appText("Поездка началась", "Сәфәр башланды")
    "expired" -> if (order.isWaitingQueue) {
        appText("Ищем машину дальше", "Машинаны эҙләүҙе дауам итәбеҙ")
    } else appText("Поиск завершён", "Эҙләү тамамланды")
    "cancelled" -> appText("Заказ отменён", "Заказ кире алынды")
    "done" -> appText("Поездка завершена", "Сәфәр тамамланды")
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
